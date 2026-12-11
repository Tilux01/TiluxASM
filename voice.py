import sys
import subprocess
import os
from ctypes import *
from contextlib import contextmanager

# ALSA Error Hiding Magic (Silences C-level Linux audio driver errors)
ERROR_HANDLER_FUNC = CFUNCTYPE(None, c_char_p, c_int, c_char_p, c_int, c_char_p)
def py_error_handler(filename, line, function, err, fmt):
    pass
c_error_handler = ERROR_HANDLER_FUNC(py_error_handler)

@contextmanager
def noalsaerr():
    try:
        import platform
        if platform.system() == "Linux":
            asound = None
            for lib_name in ("libasound.so.2", "libasound.so"):
                try:
                    asound = cdll.LoadLibrary(lib_name)
                    break
                except Exception:
                    continue
            if asound is not None:
                asound.snd_lib_error_set_handler(c_error_handler)
                try:
                    yield
                finally:
                    asound.snd_lib_error_set_handler(None)
                return
        yield
    except Exception:
        yield

import json
import threading
from queue import Queue, Empty
import asyncio
try:
    import edge_tts
except ImportError:
    edge_tts = None

import collections

_speech_generation_id = 0
_speech_lock = threading.Lock()
_stop_speech_event = threading.Event()
_active_audio_proc = None
_is_tts_playing = False
_last_tts_end_time = 0.0
_last_spoken_phrases = collections.deque(maxlen=15)

def mark_tts_finished():
    """Records the exact wall-clock time that TTS audio finished playback."""
    global _last_tts_end_time, _last_spoken_phrases
    import time
    now = time.time()
    _last_tts_end_time = now
    try:
        updated = collections.deque(maxlen=15)
        for item in list(_last_spoken_phrases):
            if isinstance(item, tuple):
                updated.append((item[0], now))
            else:
                updated.append((str(item), now))
        _last_spoken_phrases = updated
    except Exception:
        pass

def is_speech_active() -> bool:
    """Returns True if TTS is actively playing or synthesizing audio."""
    global _is_tts_playing, _active_speech_streamer
    if _is_tts_playing:
        return True
    if _active_speech_streamer is not None and not _active_speech_streamer.stop_event.is_set():
        return True
    return False

def register_spoken_text(text: str):
    """Registers text that was spoken aloud to guard against microphone acoustic self-hearing."""
    global _last_spoken_phrases
    import re, time
    if not text:
        return
    now = time.time()
    clean = re.sub(r'[^a-zA-Z0-9\s]', '', text.lower()).strip()
    if clean and len(clean) >= 3:
        _last_spoken_phrases.append((clean, now))
        for part in re.split(r'[.!?\n]', text):
            p_clean = re.sub(r'[^a-zA-Z0-9\s]', '', part.lower()).strip()
            if p_clean and len(p_clean) >= 4:
                _last_spoken_phrases.append((p_clean, now))

def _split_into_sentences(text: str) -> list:
    """Splits text into natural sentence-sized chunks for instant streaming speech."""
    import re
    raw_parts = re.split(r'(?<=[.!?\n])\s+', text)
    sentences = []
    for part in raw_parts:
        part = part.strip()
        if not part:
            continue
        if len(part) > 180:
            subs = re.split(r'(?<=[,;:])\s+', part)
            for sub in subs:
                sub = sub.strip()
                if sub:
                    sentences.append(sub)
        else:
            sentences.append(part)
    return sentences or [text]

def resolve_piper_path(voice: str) -> str:
    if not voice:
        voice = "piper-model/en_US-lessac-medium.onnx"
    if os.path.isabs(voice) and os.path.exists(voice):
        return voice
    if os.path.exists(voice):
        return os.path.abspath(voice)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    bundled = os.path.join(base_dir, voice)
    if os.path.exists(bundled):
        return bundled
    user_data = os.environ.get("TILUX_USER_DATA_DIR")
    if user_data:
        cand = os.path.join(user_data, voice)
        if os.path.exists(cand):
            return cand
    res_dir = os.environ.get("TILUX_RESOURCES_DIR")
    if res_dir:
        cand_res = os.path.join(res_dir, voice)
        if os.path.exists(cand_res):
            return cand_res
        cand_res2 = os.path.join(res_dir, "backend", voice)
        if os.path.exists(cand_res2):
            return cand_res2
    parent_dir = os.path.dirname(base_dir)
    parent_cand = os.path.join(parent_dir, voice)
    if os.path.exists(parent_cand):
        return parent_cand
    cache_cand = os.path.join(os.path.expanduser("~/.cache/tilux"), voice)
    if os.path.exists(cache_cand):
        return cache_cand
    return voice

def _generate_audio_sync(text: str, voice: str, speed: str) -> bytes:
    try:
        settings = get_voice_settings()
        default_engine = "edge" if ("Neural" in voice or not voice.endswith(".onnx")) else "piper"
        tts_engine = settings.get("tts_engine", default_engine)
    except Exception:
        tts_engine = "edge" if ("Neural" in voice or not voice.endswith(".onnx")) else "piper"
        
    if tts_engine == "edge" or "Neural" in voice or not voice.endswith(".onnx"):
        if not voice or "piper-model" in voice or voice.endswith(".onnx"):
            voice = "en-US-AriaNeural"
        async def _gen():
            comm = edge_tts.Communicate(text, voice, rate=speed)
            audio_data = b""
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    audio_data += chunk["data"]
            return audio_data
        try:
            return asyncio.run(_gen())
        except Exception as e:
            print(f"[Voice] Edge TTS generation notice: {e}")
            return b""
    else:
        # Piper Offline Mode
        try:
            import platform, subprocess, os, sys
            piper_cmd = [sys.executable, "-m", "piper"]
            if not voice or "Neural" in voice or not voice.endswith(".onnx"):
                voice = "piper-model/en_US-lessac-medium.onnx"
            voice = resolve_piper_path(voice)
            
            if not os.path.exists(voice) and voice.endswith(".onnx"):
                parts = os.path.basename(voice).replace(".onnx", "").split("-")
                if len(parts) >= 3 and parts[0].startswith("en_"):
                    import urllib.request
                    print(f"[Voice] Downloading requested voice model: {voice}...")
                    try:
                        speaker = parts[1]
                        quality = parts[2]
                        base_url = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/{speaker}/{quality}/en_US-{speaker}-{quality}.onnx"
                        target_dir = os.environ.get("TILUX_USER_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
                        if not os.access(target_dir, os.W_OK):
                            target_dir = os.path.expanduser("~/.cache/tilux")
                        save_dir = os.path.join(target_dir, "piper-model")
                        os.makedirs(save_dir, exist_ok=True)
                        dest_file = os.path.join(save_dir, os.path.basename(voice))
                        urllib.request.urlretrieve(base_url, dest_file)
                        urllib.request.urlretrieve(base_url + ".json", dest_file + ".json")
                        voice = dest_file
                        print(f"[Voice] Successfully downloaded {speaker} voice to {voice}!")
                    except Exception as e:
                        print(f"[Voice] Failed to download {voice}: {e}")
                        voice = resolve_piper_path("piper-model/en_US-lessac-medium.onnx")
                
            sup_piper = {}
            if platform.system() == "Windows":
                sup_piper["creationflags"] = 0x08000000
            piper_proc = subprocess.Popen(
                piper_cmd + ["--model", voice, "--output_raw"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                **sup_piper
            )
            out, _ = piper_proc.communicate(input=text.encode('utf-8'))
            
            # Piper outputs raw s16le PCM at 22050Hz. Let's wrap it in a proper WAV header using Python's wave module so the browser can play it easily.
            import wave, io
            wav_io = io.BytesIO()
            with wave.open(wav_io, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(22050)
                wf.writeframes(out)
            return wav_io.getvalue()
        except Exception as e:
            print(f"Piper generation error: {e}")
            return b""

_active_speech_streamer = None

def clean_speech_text(text: str) -> str:
    """Sanitizes Markdown and syntax out of text for spoken speech."""
    import re
    if not text:
        return ""
    clean = text.replace("—", "-").replace("–", "-")
    clean = re.sub(r'!\[.*?\]\(.*?\)', '', clean)
    clean = re.sub(r'\[(.*?)\]\(.*?\)', r'\1', clean)
    clean = re.sub(r'```[\s\S]*?```', '', clean)
    clean = re.sub(r'`[^`]+`', '', clean)
    clean = re.sub(r'https?://[^\s]+', '', clean)
    clean = re.sub(r'(?<![a-zA-Z0-9])/[a-zA-Z0-9_./-]+', '', clean)
    clean = re.sub(r'[*_~`#>]', '', clean).strip()
    return clean

class SpeechStreamer:
    """Streams sentence chunks to Piper TTS with seamless pipelined playback and sub-second latency."""
    def __init__(self, on_chunk_start=None):
        global _active_speech_streamer, _speech_generation_id
        with _speech_lock:
            _speech_generation_id += 1
            self.gen_id = _speech_generation_id
            _stop_speech_event.clear()
            _active_speech_streamer = self

        self.queue = Queue()
        self.on_chunk_start = on_chunk_start
        self.stop_event = threading.Event()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def feed(self, sentence: str):
        if not self.stop_event.is_set() and sentence:
            self.queue.put(sentence.replace("—", "-").replace("–", "-"))

    def finish(self):
        self.queue.put(None)

    def wait(self, timeout: float = 12.0):
        self.worker.join(timeout=timeout)

    def stop(self):
        self.stop_event.set()
        self.queue.put(None)
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass
        mark_tts_finished()

    def _run(self):
        import sounddevice as sd
        import numpy as np
        import time, sys
        settings = get_voice_settings()
        tts_voice = settings.get("tts_voice", "piper-model/en_US-lessac-medium.onnx")
        voice_obj = get_piper_voice(tts_voice)
        sample_rate = getattr(voice_obj.config, "sample_rate", 22050) if voice_obj else 22050

        try:
            while not self.stop_event.is_set() and not _stop_speech_event.is_set() and self.gen_id == _speech_generation_id:
                try:
                    sentence = self.queue.get(timeout=0.05)
                except Empty:
                    continue
                if sentence is None:
                    break
                if not sentence.strip():
                    continue

                if "server" in sys.modules:
                    srv = sys.modules["server"]
                    if getattr(srv.brain, "abort_flag", False) or not getattr(srv, "is_voice_assistant_active", True):
                        break

                clean = clean_speech_text(sentence)
                if not clean:
                    continue

                if self.on_chunk_start and callable(self.on_chunk_start):
                    try:
                        self.on_chunk_start(clean)
                    except Exception:
                        pass

                if voice_obj:
                    chunks = []
                    for chunk in voice_obj.synthesize(clean):
                        if self.stop_event.is_set() or _stop_speech_event.is_set() or self.gen_id != _speech_generation_id:
                            break
                        chunks.append(chunk.audio_int16_bytes)
                    if self.stop_event.is_set() or _stop_speech_event.is_set() or self.gen_id != _speech_generation_id:
                        break
                    if chunks:
                        global _is_tts_playing
                        _is_tts_playing = True
                        register_spoken_text(clean)
                        audio_np = np.frombuffer(b"".join(chunks), dtype=np.int16)
                        sd.play(audio_np, samplerate=sample_rate)
                        duration_sec = len(audio_np) / float(sample_rate)
                        t0 = time.time()
                        while (time.time() - t0) < duration_sec:
                            if self.stop_event.is_set() or _stop_speech_event.is_set() or self.gen_id != _speech_generation_id:
                                sd.stop()
                                _is_tts_playing = False
                                mark_tts_finished()
                                return
                            if "server" in sys.modules:
                                srv = sys.modules["server"]
                                if getattr(srv.brain, "abort_flag", False) or not getattr(srv, "is_voice_assistant_active", True):
                                    sd.stop()
                                    _is_tts_playing = False
                                    mark_tts_finished()
                                    return
                            time.sleep(0.015)
                        try:
                            sd.wait()
                        except Exception:
                            pass
                        mark_tts_finished()
                else:
                    speak_os_fallback(clean)
        finally:
            _is_tts_playing = False
            mark_tts_finished()

def speak(text: str):
    """Converts text to speech and plays it with instantaneous sentence-pipelined streaming and zero lag."""
    global _speech_generation_id, _is_tts_playing
    clean_text = clean_speech_text(text)
    if not clean_text:
        return
    
    register_spoken_text(clean_text)
    
    # Load TTS Settings
    settings = get_voice_settings()
    if not settings.get("tts_enabled", True):
        return # Do not speak if disabled

    # Atomically claim new generation ID and reset stop event
    with _speech_lock:
        _speech_generation_id += 1
        my_gen_id = _speech_generation_id
        _stop_speech_event.clear()
        _is_tts_playing = True

    # Pre-emptively stop previous hardware sound output before playing new turn
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass
        
    try:
        tts_voice = settings.get("tts_voice", "en-US-AriaNeural")
        default_engine = "edge" if ("Neural" in tts_voice or not tts_voice.endswith(".onnx")) else "piper"
        tts_engine = settings.get("tts_engine", default_engine)
        tts_speed = settings.get("tts_speed", "+20%")
        
        if tts_engine == "edge" or "Neural" in tts_voice or not tts_voice.endswith(".onnx"):
            try:
                import edge_tts, asyncio
                async def _stream_edge():
                    global _active_audio_proc
                    comm = edge_tts.Communicate(clean_text, tts_voice, rate=tts_speed)
                    sup_ff = {}
                    if sys.platform == "win32":
                        sup_ff["creationflags"] = 0x08000000
                    p2 = subprocess.Popen(
                        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-i", "-"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        **sup_ff
                    )
                    _active_audio_proc = p2
                    async for chunk in comm.stream():
                        if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                            p2.terminate()
                            break
                        if "server" in sys.modules and getattr(sys.modules["server"].brain, "abort_flag", False):
                            p2.terminate()
                            break
                        if chunk["type"] == "audio":
                            try:
                                p2.stdin.write(chunk["data"])
                                p2.stdin.flush()
                            except Exception:
                                break
                    try:
                        p2.stdin.close()
                        p2.wait()
                    except Exception:
                        pass
                    mark_tts_finished()
                asyncio.run(_stream_edge())
            except Exception as e:
                print(f"[Voice] Edge TTS streaming failed: {e}. Falling back to OS speech...")
                if 'p2' in locals() and p2.poll() is None:
                    try:
                        p2.terminate()
                    except Exception:
                        pass
                speak_os_fallback(clean_text)
                return
        else:
            # Piper TTS Instant Sentence-Pipelined Streaming Mode
            try:
                voice_obj = get_piper_voice(tts_voice)
                if not voice_obj:
                    speak_os_fallback(clean_text)
                    return

                import sounddevice as sd
                import numpy as np
                import time

                sample_rate = getattr(voice_obj.config, "sample_rate", 22050)
                sentences = _split_into_sentences(clean_text)
                if not sentences:
                    return

                # Pipeline: synthesize sentences in background worker, play immediately as each chunk arrives
                audio_queue = Queue(maxsize=3)
                synth_done = threading.Event()

                def _synthesize_worker():
                    try:
                        for s in sentences:
                            if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                                break
                            if "server" in sys.modules and getattr(sys.modules["server"].brain, "abort_flag", False):
                                break
                            chunks = []
                            for chunk in voice_obj.synthesize(s):
                                if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                                    break
                                chunks.append(chunk.audio_int16_bytes)
                            if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                                break
                            if chunks:
                                arr = np.frombuffer(b"".join(chunks), dtype=np.int16)
                                audio_queue.put(arr)
                    except Exception as e:
                        print(f"[Voice] Sentence synthesis notice: {e}")
                    finally:
                        synth_done.set()

                worker_thread = threading.Thread(target=_synthesize_worker, daemon=True)
                worker_thread.start()

                # Immediately play audio chunks as each sentence finishes synthesis (~40ms for 1st sentence)
                while not _stop_speech_event.is_set() and my_gen_id == _speech_generation_id:
                    if audio_queue.empty() and synth_done.is_set():
                        break
                    try:
                        audio_np = audio_queue.get(timeout=0.03)
                    except Empty:
                        continue

                    if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                        sd.stop()
                        break

                    sd.stop()
                    _is_tts_playing = True
                    sd.play(audio_np, samplerate=sample_rate)
                    duration_sec = len(audio_np) / float(sample_rate)
                    start_time = time.time()

                    # High-frequency polling (15ms) for instantaneous abort
                    while (time.time() - start_time) < duration_sec:
                        if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                            sd.stop()
                            return
                        if "server" in sys.modules and getattr(sys.modules["server"].brain, "abort_flag", False):
                            sd.stop()
                            return
                        time.sleep(0.015)
                    try:
                        sd.wait()
                    except Exception:
                        pass

                sd.stop()
                mark_tts_finished()
            except Exception as e:
                print(f"[Voice] Piper TTS error: {e}. Falling back to OS speech...")
                terminate_active_audio()
                speak_os_fallback(clean_text)
            finally:
                _is_tts_playing = False
                mark_tts_finished()
    except Exception as e:
        print(f"[Voice] Speak error: {e}. Falling back to OS speech...")
        terminate_active_audio()
        speak_os_fallback(clean_text)
    finally:
        _is_tts_playing = False
        mark_tts_finished()

def speak_os_fallback(text: str) -> bool:
    """Fallback to native OS speech (spd-say / pyttsx3 / say / SAPI)."""
    if not text or not text.strip():
        return False
    try:
        import platform, subprocess
        sys_name = platform.system()
        if sys_name == "Darwin":
            res = subprocess.run(["say", text], check=False)
            return res.returncode == 0
        elif sys_name == "Linux":
            res = subprocess.run(["spd-say", "-t", "female2", "-r", "10", text], capture_output=True)
            if res.returncode == 0:
                return True
        import pyttsx3
        engine = pyttsx3.init()
        engine.say(text)
        engine.runAndWait()
        return True
    except Exception as e:
        print(f"[Voice] OS speech fallback error: {e}")
        return False
    finally:
        mark_tts_finished()

def generate_audio_buffer(text: str, voice: str, speed: str) -> bytes:
    """Generates TTS audio and returns raw MP3 bytes (no playback)."""
    if not text.strip():
        return b""
    return _generate_audio_sync(text, voice, speed)

def terminate_active_audio():
    """Immediately stops all audio playback, kills sounddevice buffer, and aborts speech threads."""
    global _active_audio_proc, _speech_generation_id, _active_speech_streamer, _is_tts_playing
    _is_tts_playing = False
    mark_tts_finished()
    with _speech_lock:
        _speech_generation_id += 1
        _stop_speech_event.set()

    # 1. Immediately silence hardware sound output in native sounddevice
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:
        pass

    if _active_speech_streamer is not None:
        try:
            _active_speech_streamer.stop()
        except Exception:
            pass
        _active_speech_streamer = None

    # 2. Terminate any active external speech process (ffplay, etc.)
    if _active_audio_proc is not None:
        try:
            _active_audio_proc.kill()
        except Exception:
            pass
        _active_audio_proc = None

    import platform, subprocess
    if platform.system() == "Windows":
        try:
            subprocess.run(["taskkill", "/F", "/IM", "ffplay.exe", "/T"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        except Exception:
            pass
    elif platform.system() == "Darwin":
        subprocess.run("pkill -9 ffplay 2>/dev/null || killall -9 ffplay 2>/dev/null || true", shell=True)
        subprocess.run("pkill -9 say 2>/dev/null || killall -9 say 2>/dev/null || true", shell=True)
    else:
        subprocess.run("pkill -9 ffplay 2>/dev/null || killall -9 ffplay 2>/dev/null || true", shell=True)
        subprocess.run("spd-say -C 2>/dev/null || true", shell=True)
        subprocess.run("pkill -9 spd-say 2>/dev/null || killall -9 spd-say 2>/dev/null || true", shell=True)

def get_voice_settings():
    """Reads settings.json directly from DATA_DIR or BASE_DIR without relying on external module state."""
    settings = {"tts_enabled": True, "tts_voice": "piper-model/en_US-lessac-medium.onnx", "tts_speed": "+20%"}
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    for cfg_path in (os.path.join(data_dir, "settings.json"), os.path.join(base_dir, "settings.json")):
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        settings.update(loaded)
                break
            except Exception:
                pass
    return settings

_cached_piper_voice = None
_cached_piper_model_path = None
_vosk_stt_model = None
_vosk_last_used = 0.0

_VOICE_MODEL_IDLE_TTL = 600.0
_piper_last_used = 0.0
_whisper_last_used = 0.0
_voice_model_lock = threading.Lock()
_voice_reaper_started = False

def unload_idle_voice_models(force: bool = False):
    """Releases cached Piper ONNX, Whisper & Vosk STT models from RAM after prolonged inactivity."""
    global _cached_piper_voice, _cached_piper_model_path, _whisper_model, _vosk_stt_model
    import time
    now = time.monotonic()
    with _voice_model_lock:
        if _cached_piper_voice is not None and (force or (now - _piper_last_used) >= _VOICE_MODEL_IDLE_TTL):
            _cached_piper_voice = None
            _cached_piper_model_path = None
        if _whisper_model is not None and (force or (now - _whisper_last_used) >= _VOICE_MODEL_IDLE_TTL):
            _whisper_model = None
        if _vosk_stt_model is not None and (force or (now - _vosk_last_used) >= _VOICE_MODEL_IDLE_TTL):
            _vosk_stt_model = None

def _ensure_voice_reaper():
    global _voice_reaper_started
    if _voice_reaper_started:
        return
    _voice_reaper_started = True
    import time, threading
    def _reaper():
        while True:
            time.sleep(60.0)
            unload_idle_voice_models(force=False)
    threading.Thread(target=_reaper, daemon=True).start()

def get_piper_voice(model_path: str = None):
    global _cached_piper_voice, _cached_piper_model_path, _piper_last_used
    import time
    _ensure_voice_reaper()
    if model_path is None:
        settings = get_voice_settings()
        model_path = settings.get("tts_voice", "piper-model/en_US-lessac-medium.onnx")

    if not model_path or "Neural" in model_path or not model_path.endswith(".onnx"):
        model_path = "piper-model/en_US-lessac-medium.onnx"

    resolved_path = resolve_piper_path(model_path)
    if not os.path.exists(resolved_path) and model_path.endswith(".onnx"):
        parts = os.path.basename(model_path).replace(".onnx", "").split("-")
        if len(parts) >= 3 and parts[0].startswith("en_"):
            import urllib.request
            print(f"[Voice] Downloading requested voice model: {model_path}...")
            try:
                speaker = parts[1]
                quality = parts[2]
                base_url = f"https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/{speaker}/{quality}/en_US-{speaker}-{quality}.onnx"
                target_dir = os.environ.get("TILUX_USER_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
                if not os.access(target_dir, os.W_OK):
                    target_dir = os.path.expanduser("~/.cache/tilux")
                save_dir = os.path.join(target_dir, "piper-model")
                os.makedirs(save_dir, exist_ok=True)
                dest_file = os.path.join(save_dir, os.path.basename(model_path))
                urllib.request.urlretrieve(base_url, dest_file)
                urllib.request.urlretrieve(base_url + ".json", dest_file + ".json")
                resolved_path = dest_file
                print(f"[Voice] Successfully downloaded {speaker} voice to {resolved_path}!")
            except Exception as e:
                print(f"[Voice] Failed to download {model_path}: {e}")
                resolved_path = resolve_piper_path("piper-model/en_US-lessac-medium.onnx")
        else:
            resolved_path = resolve_piper_path("piper-model/en_US-lessac-medium.onnx")

    with _voice_model_lock:
        _piper_last_used = time.monotonic()
        if _cached_piper_voice is None or _cached_piper_model_path != resolved_path:
            try:
                from piper import PiperVoice
                print(f"[Voice] Loading Piper ONNX voice into RAM ({resolved_path})...")
                _cached_piper_voice = PiperVoice.load(resolved_path)
                _cached_piper_model_path = resolved_path
                print("[Voice] Piper ONNX voice loaded successfully!")
            except Exception as e:
                print(f"[Voice] Error loading in-memory Piper voice: {e}")
                _cached_piper_voice = None
        return _cached_piper_voice

_whisper_model = None

def get_vosk_stt_model():
    """Lazily load and cache offline Vosk model (~40MB) for instant local command transcription."""
    global _vosk_stt_model, _vosk_last_used
    import time
    _ensure_voice_reaper()
    with _voice_model_lock:
        _vosk_last_used = time.monotonic()
        if _vosk_stt_model is None:
            try:
                import wake_word
                from vosk import Model
                model_path = getattr(getattr(wake_word, "wake_engine", None), "model_path", None)
                if not model_path or not os.path.exists(model_path):
                    base_dir = os.path.dirname(os.path.abspath(__file__))
                    for cand in (
                        os.path.join(os.environ.get("TILUX_USER_DATA_DIR") or base_dir, "vosk-model"),
                        os.path.join(base_dir, "vosk-model"),
                        os.path.expanduser("~/.cache/tilux/vosk-model"),
                    ):
                        if os.path.isdir(cand):
                            model_path = cand
                            break
                if model_path and os.path.exists(model_path):
                    _vosk_stt_model = Model(model_path)
            except Exception as e:
                print(f"[Voice] Vosk STT init notice: {e}")
        return _vosk_stt_model


def transcribe_vosk_fast(audio_np, sample_rate: int = 16000) -> str:
    """Fast local offline Vosk speech recognition (~50-120ms, zero network latency)."""
    model = get_vosk_stt_model()
    if not model:
        return ""
    try:
        import numpy as np
        import time
        from vosk import KaldiRecognizer
        t0 = time.time()
        pcm = (np.clip(audio_np, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        rec = KaldiRecognizer(model, sample_rate)
        step = 8000
        for i in range(0, len(pcm), step):
            rec.AcceptWaveform(pcm[i:i + step])
        final_res = json.loads(rec.FinalResult())
        text = str(final_res.get("text") or "").strip()
        if text:
            print(f"[Voice] Fast Offline Vosk STT ({time.time() - t0:.2f}s): '{text}'")
        return text
    except Exception as e:
        print(f"[Voice] Fast Vosk STT notice: {e}")
        return ""


def get_whisper_model():
    global _whisper_model, _whisper_last_used
    import time
    _ensure_voice_reaper()
    with _voice_model_lock:
        _whisper_last_used = time.monotonic()
        if _whisper_model is None:
            try:
                print("[Voice] Loading Whisper AI into RAM (first time only, please wait 2 seconds)...")
                from faster_whisper import WhisperModel
                import os
                _whisper_model = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
            except Exception as e:
                print(f"[Voice] Failed to load Whisper: {e}")
        return _whisper_model

def init_voice_models():
    """Warms up Groq client immediately and preloads Piper only when offline ONNX TTS is enabled."""
    import threading
    def _loader():
        try:
            get_groq_client()
            settings = get_voice_settings()
            if settings.get("tts_enabled", True):
                tts_voice = settings.get("tts_voice", "piper-model/en_US-lessac-medium.onnx")
                if tts_voice.endswith(".onnx"):
                    get_piper_voice(tts_voice)
        except Exception as e:
            print(f"[Voice] Model preload notice: {e}")
    threading.Thread(target=_loader, daemon=True).start()

_cached_groq_client = None

def get_groq_client():
    global _cached_groq_client
    if _cached_groq_client is not None:
        return _cached_groq_client
    import os
    try:
        try:
            from vault import get_credential
        except ImportError:
            from credentials import get_credential
        groq_key = get_credential("GROQ_API_KEY") or os.getenv("GROQ_API_KEY")
    except Exception:
        groq_key = os.getenv("GROQ_API_KEY")
        
    if not groq_key:
        return None
    try:
        from openai import OpenAI
        _cached_groq_client = OpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=groq_key,
            timeout=3.5
        )
        return _cached_groq_client
    except Exception as e:
        print(f"[Voice] Groq client init notice: {e}")
        return None

def transcribe_groq_whisper(audio_np, sample_rate: int = 16000) -> str:
    """Ultra-fast Groq LPU Whisper transcription (~100-300ms latency)."""
    client = get_groq_client()
    if client is None:
        return ""
    try:
        import io, wave, time
        import numpy as np
        
        t0 = time.time()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes((np.clip(audio_np, -1.0, 1.0) * 32767).astype(np.int16).tobytes())
        buf.seek(0)
        buf.name = "audio.wav"

        res = client.audio.transcriptions.create(
            model="whisper-large-v3-turbo",
            file=buf,
            language="en"
        )
        text = getattr(res, "text", str(res)).strip()
        # Filter hallucinated single periods or generic silence markers
        if text and text not in [".", "..", "...", "you", "Thank you.", "Thank you!"]:
            elapsed = time.time() - t0
            print(f"[Voice] ⚡ Groq LPU Whisper STT ({elapsed:.2f}s): '{text}'")
            return text
    except Exception as e:
        print(f"[Voice] Groq Whisper error: {e}")
    return ""

def _filter_echo(text: str) -> str:
    """Verifies that recognized text is NOT an acoustic echo of the assistant's own recent speech."""
    if not text:
        return ""
    import re, time
    norm_transcribed = re.sub(r'[^a-zA-Z0-9\s]', '', text.lower()).strip()
    if not norm_transcribed:
        return ""
    trans_words = set(norm_transcribed.split())
    now = time.time()
    for item in list(_last_spoken_phrases):
        if isinstance(item, tuple):
            sp, sp_time = item
            if (now - sp_time) > 12.0:
                continue # Spoken too long ago to be an acoustic echo
        else:
            sp = str(item)
            
        if not sp:
            continue
        sp_words = set(sp.split())
        # 1. Exact match with recent speech
        if norm_transcribed == sp:
            print(f"[Voice Echo Guard] 🛡️ Filtered self-echo (exact match with recent speech '{sp}'): '{text}'")
            return ""
        # 2. Transcribed text completely contains the recent spoken phrase (e.g. mic picked up whole response)
        if sp in norm_transcribed and len(sp.split()) >= 2:
            print(f"[Voice Echo Guard] 🛡️ Filtered self-echo (contains recent speech '{sp}'): '{text}'")
            return ""
        # 3. Transcribed text is contained in spoken phrase (require >=3 words so common replies like 'yes'/'no' are never blocked)
        if norm_transcribed in sp and len(norm_transcribed.split()) >= 3:
            print(f"[Voice Echo Guard] 🛡️ Filtered self-echo (contained in recent speech '{sp}'): '{text}'")
            return ""
        # 4. High word-set overlap check (> 65%) for multi-word phrases
        if len(trans_words) >= 3 and sp_words:
            overlap = len(trans_words.intersection(sp_words)) / float(len(trans_words))
            if overlap >= 0.65:
                print(f"[Voice Echo Guard] 🛡️ Filtered self-echo ({overlap*100:.0f}% word overlap with '{sp}'): '{text}'")
                return ""
    return text

def listen(on_recording_done=None, in_wake_session: bool = False) -> str:
    """Listens to the microphone using ultra-fast dynamic VAD and returns transcribed text."""
    import time
    # 1. Acoustic Self-Hearing Guard: Wait only if TTS audio is actively playing on speakers
    t_wait_start = time.time()
    while is_speech_active() and (time.time() - t_wait_start) < 5.0:
        time.sleep(0.04)

    # 2. Reverb & sound card DMA output buffer settle guard (only if TTS actually played recently)
    now = time.time()
    if _last_tts_end_time > 0.0:
        since_tts = now - _last_tts_end_time
        if since_tts < 0.35:
            time.sleep(max(0.03, 0.35 - since_tts))
        
    import numpy as np
    import platform
    try:
        from wake_word import ensure_audio_dll_paths
        ensure_audio_dll_paths()
    except Exception:
        pass
    try:
        import sounddevice as sd
    except (ImportError, OSError) as sd_err:
        print(f"[Voice] Audio input library unavailable: {sd_err}")
        return ""

    # Short settle window when switching directly from wake-word stream to capture stream
    time.sleep(0.04)

    def _select_input_stream_params():
        dev_idx = None
        try:
            default_info = sd.query_devices(kind='input')
            def_name = str(default_info.get('name', '')).lower()
            if platform.system() == "Linux" and "monitor" in def_name:
                for idx, dev in enumerate(sd.query_devices()):
                    if int(dev.get("max_input_channels", 0)) > 0 and "monitor" not in str(dev.get("name", "")).lower():
                        dev_idx = idx
                        break
            else:
                dev_idx = default_info.get('index', None)
        except Exception:
            pass

        candidates = [16000, 48000, 44100, 32000, 22050]
        max_ch = 2
        try:
            dev_info = sd.query_devices(dev_idx, kind='input') if dev_idx is not None else sd.query_devices(kind='input')
            preferred = int(dev_info.get('default_samplerate', 48000))
            max_ch = max(1, min(2, int(dev_info.get('max_input_channels', 1))))
            if preferred in candidates and preferred != 16000:
                candidates.remove(preferred)
                candidates.insert(1, preferred)
            elif preferred > 0 and preferred not in candidates:
                candidates.insert(1, preferred)
        except Exception:
            pass

        for ch in ([1, 2] if max_ch >= 2 else [1]):
            for cand in candidates:
                try:
                    sd.check_input_settings(device=dev_idx, samplerate=cand, channels=ch, dtype='float32')
                    return dev_idx, cand, ch
                except Exception:
                    continue
        return dev_idx, 16000, 1

    dev_idx, hw_rate, hw_channels = _select_input_stream_params()
    sample_rate = 16000
    print(f"[Voice] Listening for user speech (recording at {hw_channels}ch {hw_rate}Hz)...")

    audio_buffer = []
    
    chunk_sec = 0.05
    frames_per_chunk = int(hw_rate * chunk_sec) # 50ms chunks for responsive VAD cutoff
    
    SILENCE_DURATION = 0.55     # Trailing silence before cutoff (~550ms natural pause)
    MAX_RECORD_DURATION = 15.0  # Max seconds for a single voice utterance
    INITIAL_TIMEOUT = 25.0      # Stays awake 25s if user hasn't started speaking
    POST_SPEECH_TIMEOUT = 1.35  # Safety cutoff after speech if room has ambient fan noise
    
    max_silence_chunks = int(SILENCE_DURATION / chunk_sec)
    max_chunks = int(MAX_RECORD_DURATION / chunk_sec)
    initial_timeout_chunks = int(INITIAL_TIMEOUT / chunk_sec)
    min_speech_chunks = int(0.20 / chunk_sec) # At least ~200ms sustained speech
    pre_roll_chunks = 4                       # Keep only ~200ms pre-speech roll so dead silence isn't uploaded
    
    silence_chunks_count = 0
    speech_chunks_count = 0
    has_spoken = False
    last_speech_time = None
    peak_speech_rms = 0.001
    
    # Dynamic Adaptive VAD: calibrate against actual room/mic noise floor
    ambient_samples = []
    ambient_floor = 0.006
    dynamic_speech_threshold = 0.010
    dynamic_silence_threshold = 0.006
    is_calibrated = False

    # Low-Frequency Hum Filter: 160Hz 2nd-order Butterworth high-pass filter
    sos = None
    zi = None
    try:
        import scipy.signal as signal
        sos = signal.butter(2, 160.0 / (hw_rate / 2.0), btype='high', output='sos')
        zi = signal.sosfilt_zi(sos)
    except Exception:
        pass
    
    def _record_with_stream():
        nonlocal audio_buffer, has_spoken, silence_chunks_count, speech_chunks_count, last_speech_time, peak_speech_rms
        nonlocal ambient_samples, ambient_floor, dynamic_speech_threshold, dynamic_silence_threshold, is_calibrated
        nonlocal zi
        with noalsaerr():
            with sd.InputStream(device=dev_idx, samplerate=hw_rate, channels=hw_channels, dtype='float32', blocksize=frames_per_chunk) as stream:
                # Discard first capture frame (flushes ADC startup transient)
                try:
                    stream.read(frames_per_chunk)
                except Exception:
                    pass

                for chunk_idx in range(max_chunks):
                    chunk, overflowed = stream.read(frames_per_chunk)
                    if hw_channels > 1 and chunk.ndim > 1:
                        chunk = np.mean(chunk, axis=1).astype(np.float32)
                    else:
                        chunk = np.squeeze(chunk)

                    # Apply 160Hz high-pass filter to strip low-frequency hum/rumble
                    if sos is not None and zi is not None:
                        try:
                            clean_chunk, zi = signal.sosfilt(sos, chunk, zi=zi)
                        except Exception:
                            clean_chunk = chunk
                    else:
                        clean_chunk = chunk

                    audio_buffer.append(clean_chunk)
                    if not has_spoken and len(audio_buffer) > pre_roll_chunks:
                        del audio_buffer[:-pre_roll_chunks]
                    
                    # Immediately exit if user closed popup or aborted
                    import sys
                    if "server" in sys.modules:
                        srv = sys.modules["server"]
                        aborted_by_flag = hasattr(srv, "brain") and getattr(srv.brain, "abort_flag", False)
                        widget_closed = bool(in_wake_session and not getattr(srv, "is_voice_assistant_active", True))
                        if aborted_by_flag or widget_closed:
                            print("[Voice] Recording aborted by user / widget closed.")
                            return "ABORTED"
                    
                    rms = float(np.sqrt(np.mean(clean_chunk**2)))
                    now = time.time()
                    
                    # 1. Calibrate baseline from first 3 ambient chunks
                    if not is_calibrated:
                        ambient_samples.append(rms)
                        if len(ambient_samples) >= 3:
                            ambient_floor = float(np.median(ambient_samples))
                            dynamic_speech_threshold = max(0.008, (ambient_floor * 1.40) + 0.004)
                            dynamic_silence_threshold = max(0.005, (ambient_floor * 1.15) + 0.002)
                            is_calibrated = True
                    
                    # 2. Track speech detection
                    if not has_spoken:
                        if rms >= dynamic_speech_threshold:
                            has_spoken = True
                            speech_chunks_count = 1
                            silence_chunks_count = 0
                            last_speech_time = now
                            peak_speech_rms = rms
                        else:
                            # Adaptively track rising background noise (e.g. laptop fan/AC hum)
                            if rms < 0.025:
                                ambient_floor = (0.90 * ambient_floor) + (0.10 * rms)
                                dynamic_speech_threshold = max(0.008, (ambient_floor * 1.40) + 0.004)
                                dynamic_silence_threshold = max(0.005, (ambient_floor * 1.15) + 0.002)
                    else:
                        peak_speech_rms = max(peak_speech_rms, rms)
                        # A chunk is considered active speech if it exceeds dynamic threshold or is within speech dynamic range
                        is_speech = (rms >= dynamic_silence_threshold and rms >= (peak_speech_rms * 0.35)) or (rms >= dynamic_speech_threshold)
                        if is_speech:
                            speech_chunks_count += 1
                            silence_chunks_count = 0
                            last_speech_time = now
                        else:
                            silence_chunks_count += 1
                            # Transient noise / click rejection:
                            # If we triggered on a brief spike (< min_speech_chunks) and silence immediately resumes for ~400ms,
                            # it was an isolated room blip or echo tail, NOT human speech. Reset and continue waiting!
                            if speech_chunks_count < min_speech_chunks and silence_chunks_count >= 8:
                                has_spoken = False
                                speech_chunks_count = 0
                                silence_chunks_count = 0
                                audio_buffer = audio_buffer[-pre_roll_chunks:]
                            
                    # 3. Cutoff when speech is complete
                    if has_spoken and speech_chunks_count >= min_speech_chunks:
                        # Case A: Sustained silence detected
                        if silence_chunks_count >= max_silence_chunks:
                            print(f"[Voice] Speech ended (silence cutoff after {chunk_idx * chunk_sec:.2f}s). Processing speech.")
                            if on_recording_done:
                                try:
                                    on_recording_done()
                                except Exception:
                                    pass
                            break
                        # Case B: Post-speech safety timer (prevents hanging when mic has persistent hum/fan noise)
                        if last_speech_time and (now - last_speech_time) >= POST_SPEECH_TIMEOUT:
                            print(f"[Voice] Speech ended (post-speech safety cutoff after {chunk_idx * chunk_sec:.2f}s). Processing speech.")
                            if on_recording_done:
                                try:
                                    on_recording_done()
                                except Exception:
                                    pass
                            break
                        
                    # 4. Timeout if user triggered wake word but never spoke
                    if not has_spoken and chunk_idx >= initial_timeout_chunks:
                        print(f"[Voice] Initial timeout: No speech detected within {INITIAL_TIMEOUT:.0f}s.")
                        return "TIMEOUT"
        return "OK"

    try:
        try:
            rec_state = _record_with_stream()
        except Exception as portaudio_err:
            # Re-initialize PortAudio once if driver hadn't released handle yet or device changed
            print(f"[Voice] Audio stream retry after error: {portaudio_err}")
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
            time.sleep(0.25)
            dev_idx, hw_rate, hw_channels = _select_input_stream_params()
            frames_per_chunk = int(hw_rate * chunk_sec)
            audio_buffer = []
            rec_state = _record_with_stream()

        if rec_state in ("ABORTED", "TIMEOUT"):
            return ""
                        
        if not has_spoken or not audio_buffer:
            return ""
            
        audio_np = np.concatenate(audio_buffer)

        # Resample to 16000Hz if recorded at hardware rate (e.g. 48kHz or 44.1kHz)
        if hw_rate != 16000:
            if hw_rate in (32000, 48000):
                factor = hw_rate // 16000
                usable_n = (len(audio_np) // factor) * factor
                if usable_n > 0:
                    audio_np = audio_np[:usable_n].reshape(-1, factor).mean(axis=1).astype(np.float32)
            else:
                target_len = int(round(len(audio_np) * 16000 / hw_rate))
                indices = np.linspace(0, len(audio_np) - 1, target_len)
                audio_np = np.interp(indices, np.arange(len(audio_np)), audio_np).astype(np.float32)

        # Discard audio if total captured length is too short to be speech (< 0.20s)
        if len(audio_np) < int(sample_rate * 0.20):
            print(f"[Voice] Audio segment too brief ({len(audio_np)/sample_rate:.2f}s). Ignoring noise blip.")
            return ""

        # Apply automatic software AGC / normalization to boost quiet speech
        peak_amp = float(np.max(np.abs(audio_np)))
        if peak_amp > 0.005 and peak_amp < 0.40:
            boost_factor = min(3.5, 0.70 / peak_amp)
            audio_np = (audio_np * boost_factor).astype(np.float32)

        # Abort if user cancelled during recording
        import sys
        if "server" in sys.modules:
            srv = sys.modules["server"]
            if hasattr(srv, "brain") and getattr(srv.brain, "abort_flag", False):
                print("[Voice] Transcription cancelled by abort_flag.")
                return ""

        # Hallucination filter for empty audio or trailing noise
        GENERIC_HALLUCINATIONS = {
            ".", "..", "...", "you", "Thank you.", "Thank you!", "Thank you very much.",
            "Bye.", "Goodbye.", "Thank you for watching.", "Thanks for watching!",
            "Subtitles by", "Subscribe", "Please subscribe"
        }

        # 0. Optional Instant Offline Voice Mode (Local Vosk ~100ms, enabled in Settings)
        if get_voice_settings().get("use_fast_offline_stt", False):
            vosk_text = transcribe_vosk_fast(audio_np, sample_rate)
            if vosk_text and vosk_text not in GENERIC_HALLUCINATIONS:
                return _filter_echo(vosk_text)

        # 1. Ultra-Fast Groq Cloud Whisper (~100-300ms on Groq LPUs)
        groq_text = transcribe_groq_whisper(audio_np, sample_rate)
        if groq_text:
            if groq_text in GENERIC_HALLUCINATIONS:
                return ""
            return _filter_echo(groq_text)

        # 2. Fast Cloud Speech Recognition Fallback (Google STT ~350ms)
        try:
            import speech_recognition as sr
            int16_bytes = (np.clip(audio_np, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
            audio_data = sr.AudioData(int16_bytes, sample_rate, 2)
            r = sr.Recognizer()
            try:
                text = r.recognize_google(audio_data, language="en-US").strip()
            except Exception:
                text = r.recognize_google(audio_data, language="en-NG").strip()
            if text and text not in GENERIC_HALLUCINATIONS:
                print(f"[Voice] Google STT transcript: '{text}'")
                return _filter_echo(text)
        except Exception as fast_err:
            print(f"[Voice] Google STT unavailable ({fast_err}). Using Faster-Whisper fallback...")

        # 3. Resilient Offline Fallback (Faster-Whisper on-device CPU, loaded lazily only when needed)
        model = get_whisper_model()
        if not model:
            return ""
        print("[Voice] Faster-Whisper transcribing speech...")
        segments, info = model.transcribe(
            audio_np,
            beam_size=1,
            best_of=1,
            condition_on_previous_text=False,
            vad_filter=False,
            language="en"
        )
        text = " ".join([segment.text for segment in segments]).strip()
        if text in GENERIC_HALLUCINATIONS:
            return ""
        print(f"[Voice] Faster-whisper transcript: '{text}'")
        return _filter_echo(text)
    except Exception as e:
        print(f"[Voice] Microphone/Recognition Error: {e}")
        return ""


