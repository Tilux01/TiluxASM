import queue
import threading
import json
import os
import sys
import time
import platform
from ctypes import CFUNCTYPE, c_char_p, c_int, cdll
from contextlib import contextmanager


def ensure_audio_dll_paths():
    """Register bundled Windows DLL directories so vosk & sounddevice load cleanly under embedded/packaged Python."""
    if platform.system() != "Windows" or not hasattr(os, "add_dll_directory"):
        return
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [base_dir, os.path.join(base_dir, "runtime")]
    try:
        import site
        for sp in (site.getsitepackages() + [site.getusersitepackages()]):
            if not sp:
                continue
            candidates.extend([
                os.path.join(sp, "vosk"),
                os.path.join(sp, "_sounddevice_data", "portaudio-binaries"),
                os.path.join(sp, "sounddevice_data"),
            ])
    except Exception:
        pass
    for d in candidates:
        if d and os.path.isdir(d):
            try:
                os.add_dll_directory(d)
            except Exception:
                pass


_alsa_err_cb = CFUNCTYPE(None, c_char_p, c_int, c_char_p, c_int, c_char_p)(lambda *_: None)


@contextmanager
def suppress_alsa_errors():
    """Silence C-level ALSA stderr probes on Linux even when libasound2-dev symlinks are absent."""
    if platform.system() != "Linux":
        yield
        return
    asound = None
    for lib_name in ("libasound.so.2", "libasound.so"):
        try:
            asound = cdll.LoadLibrary(lib_name)
            break
        except Exception:
            continue
    if asound is None:
        yield
        return
    try:
        asound.snd_lib_error_set_handler(_alsa_err_cb)
        yield
    finally:
        try:
            asound.snd_lib_error_set_handler(None)
        except Exception:
            pass


ensure_audio_dll_paths()
_IMPORT_ERROR = None
try:
    with suppress_alsa_errors():
        import sounddevice as sd
        from vosk import Model, KaldiRecognizer
except (ImportError, OSError) as imp_err:
    sd = None
    Model = None
    KaldiRecognizer = None
    _IMPORT_ERROR = str(imp_err)
    print(f"[WakeWord] Audio backend unavailable ({platform.system()}): {imp_err}")

import re
import difflib

WAKE_REGEX = re.compile(
    r'\b('
    r'hello\s+tilux|'
    r'tilux|tlox|tielux|tealux|tilox|tulux|telux|tuluks|taluks|tiluks|tiluxa|'
    r'(hey|hi|hello|ok|okay|yo|wake\s+up)\s+(tilux|tlox|tilox|tulux|telux|deluxe|assistant|assistants|assistance|assist|looks|locks|lux|lox|alex|lex|lucks|luxe)|'
    r'(to|two|too|the|til|till|tell|tea|tee|tie|ty|t|de|d|day|tia)\s+(looks|locks|lux|lox|luke\'?s|alex|acts|lucks|luxe|lacks)|'
    r'(t|tee|tea|tie)\s+(looks|locks|lux|lox|lucks)|'
    r'still\s+looks|'
    r'they\s+tell\s+(looks|us)|'
    r'hello\s+assistance|hey\s+assistance'
    r')\b',
    re.IGNORECASE
)

# ---- Phonetic safety net -------------------------------------------------
# Vosk's small English model spells "tilux" a dozen different ways depending
# on mic distance, accent and speed. Instead of only trusting a fixed variant
# list, every heard phrase is also reduced to a sound-alike key and scored
# against the wake word. This is what makes a muffled or fast "tilux" land.
_WAKE_TARGET_KEYS = ("tiluks",)   # phonetic key of "tilux" (x -> ks)
_WAKE_TARGET_SKELETON = "tlks"     # consonant skeleton, accepts any vowel spelling
_WAKE_MIN_RATIO = 0.70            # minimum similarity on the phonetic key
_WAKE_MAX_PHRASE_CHARS = 12       # longer windows are never the wake word

# Ordinary English words that sound close to the wake word but are never it.
_FUZZY_STOPWORDS = {
    "talks", "talk", "talked", "talking", "toll", "tolls", "tiles", "tile",
    "tells", "tell", "tales", "tale", "dials", "dial", "toils", "tools",
    "tool", "dollars", "dollar", "dealers", "dallas", "tulsa", "toilets",
    "tulips", "tallest", "tilted", "deleted", "dilates", "talks", "alias",
    "alex", "alexa", "deluxe", "looks", "locks", "look", "looked",
}


def _phonetic_key(text: str) -> str:
    """Reduce a phrase to a sound-alike key tolerant of Vosk spelling errors."""
    w = re.sub(r"[^a-z]", "", (text or "").lower())
    if not w:
        return ""
    w = w.replace("ph", "f").replace("ck", "k").replace("qu", "kw")
    w = w.replace("x", "ks")
    w = re.sub(r"c(?=[eiy])", "s", w)
    w = w.replace("c", "k")
    w = w.replace("z", "s").replace("v", "f").replace("y", "i")
    w = w.replace("th", "t").replace("sh", "s").replace("ch", "k")
    w = w.replace("h", "")
    w = re.sub(r"(.)\1+", r"\1", w)
    return w


def _skeleton(key: str) -> str:
    """Consonant skeleton of a phonetic key (t-l-k-s for 'tilux')."""
    return re.sub(r"[aeiou]", "", key or "")


def _wake_ratio(phrase: str) -> float:
    key = _phonetic_key(phrase)
    if not key:
        return 0.0
    best = 0.0
    for target in _WAKE_TARGET_KEYS:
        ratio = difflib.SequenceMatcher(None, key, target).ratio()
        if ratio > best:
            best = ratio
    return best

class WakeWordEngine:
    def _locate_or_download_model(self) -> str:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        user_data = os.environ.get("TILUX_USER_DATA_DIR")
        res_dir = os.environ.get("TILUX_RESOURCES_DIR")
        
        candidates = [
            "vosk-model",
            os.path.join(base_dir, "vosk-model"),
        ]
        if user_data:
            candidates.insert(0, os.path.join(user_data, "vosk-model"))
        if res_dir:
            candidates.insert(0, os.path.join(res_dir, "vosk-model"))
            candidates.insert(0, os.path.join(res_dir, "backend", "vosk-model"))
        parent_dir = os.path.dirname(base_dir)
        candidates.append(os.path.join(parent_dir, "vosk-model"))
        candidates.append(os.path.join(parent_dir, "backend", "vosk-model"))
        candidates.append(os.path.expanduser("~/.cache/tilux/vosk-model"))
            
        for cand in candidates:
            if cand and os.path.exists(cand) and os.path.isdir(cand) and (os.path.exists(os.path.join(cand, "am")) or os.path.exists(os.path.join(cand, "conf"))):
                print(f"[WakeWord] Found local Vosk model: {cand}")
                return cand
                
        # If model is not found, auto-download in background
        print("[WakeWord] Vosk model not found locally. Auto-downloading offline engine (40MB)...")
        target_dir = user_data if user_data and os.path.exists(user_data) else base_dir
        if not os.access(target_dir, os.W_OK):
            target_dir = os.path.expanduser("~/.cache/tilux")
            os.makedirs(target_dir, exist_ok=True)
            
        zip_path = os.path.join(target_dir, "vosk.zip")
        final_dir = os.path.join(target_dir, "vosk-model")
        vosk_url = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
        
        try:
            import urllib.request
            import zipfile
            import shutil
            urllib.request.urlretrieve(vosk_url, zip_path)
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                zip_ref.extractall(target_dir)
            extracted = os.path.join(target_dir, "vosk-model-small-en-us-0.15")
            if os.path.exists(extracted):
                if os.path.exists(final_dir):
                    shutil.rmtree(final_dir, ignore_errors=True)
                os.rename(extracted, final_dir)
            if os.path.exists(zip_path):
                os.remove(zip_path)
            print(f"[WakeWord] Vosk model downloaded successfully to: {final_dir}")
            return final_dir
        except Exception as e:
            print(f"[WakeWord] Auto-download error: {e}")
            if os.path.exists(zip_path):
                try: os.remove(zip_path)
                except Exception: pass
            return "vosk-model"

    def __init__(self, callback):
        self.callback = callback
        self.is_running = False
        self.is_paused = False
        self.thread = None
        self.q = queue.Queue()
        self.model_path = self._locate_or_download_model()
        self.active_keywords = [
            # direct name + wake prefixes
            "tilux", "tilox", "tlox", "tielux", "tealux", "tulux", "telux", "tuluks", "tiluks", "taluks",
            "hello tilux", "hey tilux", "hi tilux", "ok tilux", "okay tilux", "yo tilux",
            "hello assistance", "hey assistance", "hi assistance", "ok assistance", "okay assistance",
            "assistance", "assistant", "hey assistant", "hello assistant", "hi assistant",
            "ok assistant", "okay assistant",
            # split spellings of the name
            "t lox", "t-lux", "t lux", "t lucks", "t looks", "t locks", "t luxe",
            "tie lux", "tee lux", "tea lux", "tie lox", "tea lox",
            "de luxe", "d lux", "the luxe", "dulux", "de lux",
            # Vosk mishearing bridges
            "to looks", "to locks", "to lux", "to lox", "to lucks", "to luxe",
            "two looks", "two locks", "two lux", "two lox", "two lucks",
            "too looks", "too locks", "too lux", "too lox",
            "the looks", "the locks", "the lux", "the lox", "the alex", "the lucks", "the luxe",
            "til looks", "til locks", "til lux", "til lox",
            "still looks", "it's looks", "tell looks", "it looks",
            "tie looks", "he looks", "haiti looks", "haiti locks", "tie locks",
            "they tell looks", "they tell us",
            "tea locks", "tee locks", "tea looks", "tee looks", "tea lucks", "tee lucks",
            "ty looks", "till acts", "till looks", "till locks", "till lux",
            "hey deluxe", "hi deluxe", "hello deluxe", "hey dulux", "hey the lux",
            "hey looks", "hey locks", "hey lux", "hey lox", "hey lucks",
            "okay looks", "okay lux", "ok looks", "ok lux",
            "telly looks", "telly lux", "tilly looks", "tilly lux", "tilley looks",
            "d looks", "dee looks", "dee lux", "dee locks",
            "t luks", "t look", "t lex", "t lax", "t lix", "two weeks"
        ]

    def check_trigger(self, text: str) -> bool:
        is_trig, _ = self.extract_trigger_and_trailing(text)
        return is_trig

    def _fuzzy_match_end(self, clean: str) -> int:
        """Return the end index of a sound-alike wake word span, or -1."""
        if "t" not in clean:
            return -1  # every wake variant starts with a t sound
        words = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z']+", clean)]
        if not words:
            return -1
        # 2-word windows first: Vosk often splits "tilux" into two tokens
        for size in (2, 1):
            for i in range(0, len(words) - size + 1):
                window = words[i:i + size]
                bare = [w[0].strip("'") for w in window]
                if any(w in _FUZZY_STOPWORDS for w in bare):
                    continue
                phrase = " ".join(bare)
                if len(phrase) < 3 or len(phrase) > _WAKE_MAX_PHRASE_CHARS:
                    continue
                skel = _skeleton(_phonetic_key(phrase))
                if "l" not in skel or not skel.startswith("t"):
                    continue
                # exact consonant skeleton (tulix, tullox, tolaks) or close sound-alike
                if skel == _WAKE_TARGET_SKELETON or _wake_ratio(phrase) >= _WAKE_MIN_RATIO:
                    return window[-1][2]
        return -1

    def extract_trigger_and_trailing(self, text: str):
        if not text:
            return False, ""
        clean = text.lower().strip()
        m = WAKE_REGEX.search(clean)
        if m:
            trailing = clean[m.end():].strip(" ,.:;-")
            if not any(c.isalnum() for c in trailing):
                trailing = ""
            return True, trailing
        for kw in self.active_keywords:
            kw_m = re.search(rf'(?<!\w){re.escape(kw)}(?!\w)', clean)
            if kw_m:
                trailing = clean[kw_m.end():].strip(" ,.:;-")
                if not any(c.isalnum() for c in trailing):
                    trailing = ""
                return True, trailing
        # Phonetic safety net for mishearings no variant list can predict
        end_idx = self._fuzzy_match_end(clean)
        if end_idx > 0:
            trailing = clean[end_idx:].strip(" ,.:;-")
            if not any(c.isalnum() for c in trailing):
                trailing = ""
            return True, trailing
        return False, ""

    def pause(self):
        self.is_paused = True
        
    def resume(self):
        # Clear any stale audio
        while not self.q.empty():
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self.is_paused = False

    def _reinit_portaudio(self):
        """Force PortAudio to re-enumerate OS audio devices after sleep/wake or headset hot-plug."""
        if sd is None:
            return
        try:
            with suppress_alsa_errors():
                sd._terminate()
                sd._initialize()
        except Exception:
            pass

    def _pick_preferred_input_device(self):
        """Return default input device index, skipping Linux PipeWire/Pulse .monitor loopback sinks if real mic exists."""
        if sd is None:
            return None
        try:
            default_info = sd.query_devices(kind="input")
            default_name = str(default_info.get("name", "")).lower()
            if platform.system() != "Linux" or "monitor" not in default_name:
                return default_info.get("index", None)
            # Default on Linux resolved to a monitor sink; find first physical input source
            for idx, dev in enumerate(sd.query_devices()):
                if int(dev.get("max_input_channels", 0)) > 0 and "monitor" not in str(dev.get("name", "")).lower():
                    return idx
            return default_info.get("index", None)
        except Exception:
            return None

    def _get_input_stream_config(self):
        """Find optimal (device, hw_rate, channels, block_size, needs_downsample) across Windows/macOS/Linux drivers."""
        if sd is None:
            return None, 16000, 1, 2000, False

        dev_idx = self._pick_preferred_input_device()
        preferred_rates = [16000, 48000, 44100, 32000, 22050]
        max_ch = 2
        try:
            dev_info = sd.query_devices(dev_idx, kind="input") if dev_idx is not None else sd.query_devices(kind="input")
            hw_default = int(dev_info.get("default_samplerate", 48000))
            max_ch = max(1, min(2, int(dev_info.get("max_input_channels", 1))))
            if hw_default > 0:
                if hw_default in preferred_rates and hw_default != 16000:
                    preferred_rates.remove(hw_default)
                    preferred_rates.insert(1, hw_default)
                elif hw_default not in preferred_rates:
                    preferred_rates.insert(1, hw_default)
        except Exception:
            pass

        channel_order = [1, 2] if max_ch >= 2 else [1]
        with suppress_alsa_errors():
            for ch in channel_order:
                for sr in preferred_rates:
                    try:
                        sd.check_input_settings(device=dev_idx, samplerate=sr, channels=ch, dtype="int16")
                        block_size = max(512, int(sr * 0.125))
                        return dev_idx, sr, ch, block_size, (sr != 16000)
                    except Exception:
                        continue

            # Final fallback: try default device cleanly with 1ch/2ch
            for ch in [1, 2]:
                for sr in [48000, 44100, 16000]:
                    try:
                        sd.check_input_settings(samplerate=sr, channels=ch, dtype="int16")
                        return None, sr, ch, max(512, int(sr * 0.125)), (sr != 16000)
                    except Exception:
                        continue

        return dev_idx, 16000, 1, 2000, False

    def _listen_loop(self):
        if Model is None or sd is None:
            print(f"[WakeWord] Cannot start: audio/Vosk dependencies unavailable ({_IMPORT_ERROR or 'missing sounddevice/vosk'}).")
            return
        if not os.path.exists(self.model_path):
            self.model_path = self._locate_or_download_model()
            if not os.path.exists(self.model_path):
                print("[WakeWord] Vosk model not found on disk.")
                return

        print("[WakeWord] Loading offline Vosk model at 16000Hz...")
        model = Model(self.model_path)
        recognizer = KaldiRecognizer(model, 16000)
        reinit_next_attempt = False

        while self.is_running:
            if self.is_paused:
                time.sleep(0.05)
                continue

            if reinit_next_attempt:
                self._reinit_portaudio()
                reinit_next_attempt = False

            triggered = False
            triggered_trailing = ""
            try:
                dev_idx, hw_rate, hw_channels, block_size, needs_downsample = self._get_input_stream_config()

                def _stream_callback(indata, frames, time_info, status):
                    try:
                        import numpy as np
                        raw_pcm = np.frombuffer(indata, dtype=np.int16)
                        if hw_channels > 1:
                            usable = (len(raw_pcm) // hw_channels) * hw_channels
                            raw_pcm = raw_pcm[:usable].reshape(-1, hw_channels).astype(np.float32).mean(axis=1)
                        else:
                            raw_pcm = raw_pcm.astype(np.float32)

                        if needs_downsample:
                            if hw_rate in (32000, 48000):
                                factor = hw_rate // 16000
                                usable_n = (len(raw_pcm) // factor) * factor
                                if usable_n > 0:
                                    raw_pcm = raw_pcm[:usable_n].reshape(-1, factor).mean(axis=1)
                            else:
                                target_len = max(1, int(round(len(raw_pcm) * 16000 / hw_rate)))
                                indices = np.linspace(0, len(raw_pcm) - 1, target_len)
                                raw_pcm = np.interp(indices, np.arange(len(raw_pcm)), raw_pcm)

                        # Apply gentle digital boost (1.6x) so distant/quiet microphones trigger easily
                        boosted = np.clip(raw_pcm * 1.6, -32768, 32767).astype(np.int16)
                        self.q.put(boosted.tobytes())
                    except Exception:
                        self.q.put(bytes(indata))

                mode_label = f"{hw_channels}ch {hw_rate}Hz" + (" -> 16000Hz" if needs_downsample else " native")
                with suppress_alsa_errors():
                    with sd.RawInputStream(device=dev_idx, samplerate=hw_rate, blocksize=block_size, dtype='int16',
                                           channels=hw_channels, callback=_stream_callback):
                        print(f"[WakeWord] Engine started and listening ({mode_label})...")
                        recognizer.Reset()
                        while self.is_running and not self.is_paused:
                            try:
                                data = self.q.get(timeout=1)
                            except queue.Empty:
                                continue

                            # Guard against assistant self-triggering while audio is playing
                            try:
                                import voice
                                if voice.is_speech_active():
                                    while not self.q.empty():
                                        try:
                                            self.q.get_nowait()
                                        except queue.Empty:
                                            break
                                    recognizer.Reset()
                                    continue
                            except Exception:
                                pass
                            
                            is_final_trig = recognizer.AcceptWaveform(data)
                            if is_final_trig:
                                result = json.loads(recognizer.Result())
                                text = result.get("text", "").lower().strip()
                                if text:
                                    print(f"[WakeWord Heard (Final)]: '{text}'")
                            else:
                                result = json.loads(recognizer.PartialResult())
                                text = result.get("partial", "").lower().strip()
                                
                            if text:
                                is_trig, trailing = self.extract_trigger_and_trailing(text)
                                if is_trig:
                                    # Brief continuation window so one-breath "Hey Tilux <command>" captures cleanly without a 2nd turn
                                    best_trailing = trailing
                                    utterance_finalized = is_final_trig
                                    cont_start = time.time()
                                    last_growth = cont_start
                                    while self.is_running and not self.is_paused:
                                        now_t = time.time()
                                        max_wait = 1.8 if best_trailing else 0.22
                                        idle_wait = 0.42 if best_trailing else 0.18
                                        if (now_t - cont_start) >= max_wait or (now_t - last_growth) >= idle_wait:
                                            break
                                        try:
                                            next_data = self.q.get(timeout=0.08)
                                        except queue.Empty:
                                            continue
                                        if recognizer.AcceptWaveform(next_data):
                                            fin_txt = json.loads(recognizer.Result()).get("text", "").lower().strip()
                                            if fin_txt:
                                                print(f"[WakeWord Heard (Final)]: '{fin_txt}'")
                                                is_t2, ext_tr = self.extract_trigger_and_trailing(fin_txt)
                                                if is_t2:
                                                    cand = ext_tr
                                                elif utterance_finalized:
                                                    cand = f"{best_trailing} {fin_txt}".strip()
                                                else:
                                                    cand = best_trailing
                                                if len(cand) > len(best_trailing):
                                                    best_trailing = cand
                                            utterance_finalized = True
                                            last_growth = time.time()
                                            if best_trailing:
                                                break
                                        else:
                                            part_txt = json.loads(recognizer.PartialResult()).get("partial", "").lower().strip()
                                            if part_txt:
                                                is_t2, ext_tr = self.extract_trigger_and_trailing(part_txt)
                                                cand = ext_tr if is_t2 else (part_txt if utterance_finalized else best_trailing)
                                                if cand and len(cand) > len(best_trailing):
                                                    best_trailing = cand
                                                    last_growth = time.time()

                                    print(f"[WakeWord] Trigger word detected! Trailing command: '{best_trailing}'")
                                    recognizer.Reset()
                                    self.is_paused = True
                                    triggered = True
                                    triggered_trailing = best_trailing
                                    break
            except Exception as stream_err:
                print(f"[WakeWord] Microphone stream notice ({platform.system()}): {stream_err}. Re-initializing audio in 2s...")
                reinit_next_attempt = True
                time.sleep(2.0)
                
            # Safely invoke callback ONLY after the microphone stream is fully closed
            if triggered:
                print(f"[WakeWord] Trigger active! Launching assistant (trailing: '{triggered_trailing}')...")
                try:
                    self.callback(triggered_trailing)
                except TypeError:
                    self.callback()
                
        print("[WakeWord] Engine stopped.")

    def start(self):
        if self.is_running:
            self.is_paused = False
            return
        self.is_paused = False
        self.is_running = True
        self.thread = threading.Thread(target=self._listen_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.is_running = False
        if self.thread:
            self.thread.join(timeout=2)
            
wake_engine = None

def start_wake_word(callback):
    global wake_engine
    if not wake_engine:
        wake_engine = WakeWordEngine(callback)
    wake_engine.start()

def stop_wake_word():
    global wake_engine
    if wake_engine:
        wake_engine.stop()

def pause_wake_word():
    global wake_engine
    if wake_engine:
        wake_engine.pause()

def resume_wake_word():
    global wake_engine
    if wake_engine:
        wake_engine.resume()
