import sys
import subprocess
import os
import time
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
    """Splits cleaned text into natural speaking units by line/list-item and true sentence boundaries."""
    import re
    if not text:
        return []
    lines = [ln.strip() for ln in re.split(r'\n+', text) if ln.strip()]
    sentences = []
    for line in lines:
        raw_parts = re.split(r'(?<!\d)(?<=[.!?])\s+(?=[A-Z0-9"\'(])', line)
        for part in raw_parts:
            part = part.strip()
            if not part:
                continue
            if len(part) > 180:
                subs = re.split(r'(?<=[,;:])\s+', part)
                for sub in subs:
                    sub = sub.strip()
                    if sub:
                        if sentences and len(sub) < 12:
                            sentences[-1] = f"{sentences[-1]} {sub}".strip()
                        else:
                            sentences.append(sub)
            else:
                if sentences and len(part) < 12 and not sentences[-1].endswith(('.', '!', '?', ':')):
                    sentences[-1] = f"{sentences[-1]} {part}".strip()
                else:
                    sentences.append(part)
    return sentences or ([text.strip()] if text.strip() else [])

def _tts_speed_to_length_scale(tts_speed: str) -> float:
    """Converts percentage speed like '+20%' or '-10%' into Piper length_scale."""
    try:
        s = str(tts_speed or "+0%").strip().replace("%", "")
        pct = float(s)
        factor = max(0.65, min(1.55, 1.0 + (pct / 100.0)))
        return max(0.65, min(1.50, 1.0 / factor))
    except Exception:
        return 0.88

def _build_piper_syn_config(tts_speed: str):
    """Builds Piper SynthesisConfig with consistent volume (no per-chunk gain pumping) and speed."""
    try:
        from piper.config import SynthesisConfig
        return SynthesisConfig(
            length_scale=_tts_speed_to_length_scale(tts_speed),
            normalize_audio=False,
            volume=1.15,
        )
    except Exception:
        return None

def _trim_pcm_silence(arr, sample_rate: int, lead_ms: int = 20, tail_ms: int = 40, thresh: int = 140):
    """Trims excessive leading/trailing near-silence padding from synthesized PCM chunks."""
    import numpy as np
    if arr is None or len(arr) == 0:
        return arr
    active = np.flatnonzero(np.abs(arr) > thresh)
    if len(active) == 0:
        return arr[:min(len(arr), int(sample_rate * 0.04))]
    lead_pad = int(sample_rate * (lead_ms / 1000.0))
    tail_pad = int(sample_rate * (tail_ms / 1000.0))
    start = max(0, int(active[0]) - lead_pad)
    end = min(len(arr), int(active[-1]) + 1 + tail_pad)
    return arr[start:end]

def _strip_markdown_tables(text: str) -> str:
    """Removes Markdown pipe tables and divider rules so TTS never reads table syntax aloud."""
    import re
    if not text:
        return ""
    lines = text.splitlines()
    out = []
    sep_re = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$')
    pipe_row_re = re.compile(r'^\s*\|.*\|\s*$')
    hr_re = re.compile(r'^\s*(?:[-*_]\s*){3,}$')
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if hr_re.match(ln) or sep_re.match(ln):
            i += 1
            continue
        # Detect table block: current line has '|' and either next line is a separator or >=2 pipe-bordered rows follow
        if '|' in ln and (
            (i + 1 < n and sep_re.match(lines[i + 1]))
            or (pipe_row_re.match(ln) and i + 1 < n and pipe_row_re.match(lines[i + 1]))
        ):
            i += 1
            while i < n and ('|' in lines[i] or sep_re.match(lines[i])):
                if not lines[i].strip():
                    break
                i += 1
            continue
        out.append(ln)
        i += 1
    return "\n".join(out)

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
    clean_text = clean_speech_text(text)
    if not clean_text:
        return b""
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
            comm = edge_tts.Communicate(clean_text, voice, rate=speed)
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
            voice_obj = get_piper_voice(voice)
            if voice_obj:
                import wave, io
                import numpy as np
                syn_cfg = _build_piper_syn_config(speed)
                sr = getattr(voice_obj.config, "sample_rate", 22050)
                pause_arr = np.zeros(int(sr * 0.09), dtype=np.int16)
                parts = []
                for sent in _split_into_sentences(clean_text):
                    chunks = list(voice_obj.synthesize(sent, syn_config=syn_cfg)) if syn_cfg else list(voice_obj.synthesize(sent))
                    for ch in chunks:
                        pcm = _trim_pcm_silence(ch.audio_int16_array, sr)
                        if len(pcm) > 0:
                            parts.append(pcm)
                            parts.append(pause_arr)
                if parts:
                    combined = np.concatenate(parts[:-1] if len(parts) > 1 else parts)
                    wav_io = io.BytesIO()
                    with wave.open(wav_io, 'wb') as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(sr)
                        wf.writeframes(combined.tobytes())
                    return wav_io.getvalue()
        except Exception as e:
            print(f"Piper generation error: {e}")
        return b""

_active_speech_streamer = None

def clean_speech_text(text: str) -> str:
    """Sanitizes Markdown, tables, URLs, and paths and adds natural pauses across lists/lines."""
    import re
    if not text:
        return ""
    clean = str(text).replace("\r\n", "\n").replace("\r", "\n").replace("—", "-").replace("–", "-")
    clean = re.sub(r'```[\s\S]*?```', '', clean)
    clean = _strip_markdown_tables(clean)
    clean = re.sub(r'!\[[^\]]*\]\([^\)]*\)', '', clean)
    clean = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', clean)
    # Keep short plain words wrapped in backticks (e.g. `Settings`), drop code/path snippets
    clean = re.sub(
        r'`([^`\n]+)`',
        lambda m: '' if any(ch in m.group(1) for ch in ('/', '\\', '_', '=', '(', ')', '{', '}', ';', '$')) else m.group(1),
        clean,
    )
    clean = re.sub(r'https?://[^\s]+', '', clean)
    clean = re.sub(r'[A-Za-z]:\\[^\s]+', '', clean)
    clean = re.sub(r'(?<![a-zA-Z0-9])/[a-zA-Z0-9_./-]+', '', clean)

    formatted_lines = []
    for raw_line in clean.splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        ln = re.sub(r'^(?:>+|\#{1,6})\s*', '', ln)
        ln = re.sub(r'^(?:[-*+•▪▫◦‣⁃]|\[[ xX]\])\s+', '', ln)
        # Convert "1. Do X" -> "1, Do X" so TTS does not pause heavily on list numbers
        ln = re.sub(r'^(\d{1,3})[.)]\s+', r'\1, ', ln)
        ln = re.sub(r'[*_~`#>]', '', ln)
        ln = re.sub(r'\s+', ' ', ln).strip()
        if not ln or not re.search(r'[a-zA-Z0-9]', ln):
            continue
        # Ensure each list item / heading / line ends with punctuation for natural pitch & pause
        if ln[-1] not in '.!?:;,':
            ln += '.'
        formatted_lines.append(ln)

    return "\n".join(formatted_lines).strip()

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
        import sys
        settings = get_voice_settings()
        tts_voice = settings.get("tts_voice", "piper-model/en_US-lessac-medium.onnx")
        syn_cfg = _build_piper_syn_config(settings.get("tts_speed", "+20%"))
        voice_obj = get_piper_voice(tts_voice)
        sample_rate = getattr(voice_obj.config, "sample_rate", 22050) if voice_obj else 22050
        pause_arr = np.zeros(int(sample_rate * 0.09), dtype=np.int16)
        step = 1024

        def _aborted():
            if self.stop_event.is_set() or _stop_speech_event.is_set() or self.gen_id != _speech_generation_id:
                return True
            if "server" in sys.modules:
                srv = sys.modules["server"]
                if getattr(srv.brain, "abort_flag", False) or not getattr(srv, "is_voice_assistant_active", True):
                    return True
            return False

        out_stream = None
        try:
            if voice_obj:
                try:
                    with noalsaerr():
                        out_stream = sd.OutputStream(samplerate=sample_rate, channels=1, dtype="int16")
                        out_stream.start()
                except Exception:
                    out_stream = None

            while not _aborted():
                try:
                    sentence = self.queue.get(timeout=0.05)
                except Empty:
                    continue
                if sentence is None:
                    break
                if not sentence.strip():
                    continue

                clean = clean_speech_text(sentence)
                if not clean:
                    continue

                if self.on_chunk_start and callable(self.on_chunk_start):
                    try:
                        self.on_chunk_start(clean)
                    except Exception:
                        pass

                if voice_obj:
                    for unit in _split_into_sentences(clean):
                        if _aborted():
                            break
                        audio_np = _synth_piper_pcm(voice_obj, unit, syn_cfg, sample_rate, abort_check=_aborted)
                        if audio_np is None or len(audio_np) == 0 or _aborted():
                            continue
                        global _is_tts_playing
                        _is_tts_playing = True
                        register_spoken_text(unit)
                        if out_stream is not None:
                            for pos in range(0, len(audio_np), step):
                                if _aborted():
                                    return
                                out_stream.write(audio_np[pos:pos + step])
                            if not _aborted():
                                out_stream.write(pause_arr)
                        else:
                            sd.play(audio_np, samplerate=sample_rate)
                            duration_sec = len(audio_np) / float(sample_rate)
                            t0 = time.time()
                            while (time.time() - t0) < duration_sec:
                                if _aborted():
                                    sd.stop()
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
            if out_stream is not None:
                try:
                    out_stream.stop()
                    out_stream.close()
                except Exception:
                    pass
            _is_tts_playing = False
            mark_tts_finished()


def _synth_piper_pcm(voice_obj, text_unit: str, syn_cfg, sample_rate: int, abort_check=None):
    """Synthesizes one sentence/unit into trimmed 16-bit mono PCM."""
    import numpy as np
    chunks = []
    try:
        iterator = voice_obj.synthesize(text_unit, syn_config=syn_cfg) if syn_cfg is not None else voice_obj.synthesize(text_unit)
    except TypeError:
        iterator = voice_obj.synthesize(text_unit)
    for chunk in iterator:
        if abort_check and abort_check():
            return None
        chunks.append(chunk.audio_int16_array)
    if not chunks:
        return None
    arr = np.concatenate(chunks)
    return _trim_pcm_silence(arr, sample_rate)


def speak(text: str):
    """Converts text to speech and plays it with continuous pipelined streaming and steady prosody."""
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
            # Piper TTS Continuous Sentence-Pipelined Streaming Mode
            try:
                voice_obj = get_piper_voice(tts_voice)
                if not voice_obj:
                    speak_os_fallback(clean_text)
                    return

                import sounddevice as sd
                import numpy as np
                import time

                sample_rate = getattr(voice_obj.config, "sample_rate", 22050)
                syn_cfg = _build_piper_syn_config(tts_speed)
                sentences = _split_into_sentences(clean_text)
                if not sentences:
                    return

                def _aborted():
                    if my_gen_id != _speech_generation_id or _stop_speech_event.is_set():
                        return True
                    if "server" in sys.modules and getattr(sys.modules["server"].brain, "abort_flag", False):
                        return True
                    return False

                # Pipeline: synthesize units in background worker, play continuously through one OutputStream
                audio_queue = Queue(maxsize=4)
                synth_done = threading.Event()

                def _synthesize_worker():
                    try:
                        for s in sentences:
                            if _aborted():
                                break
                            arr = _synth_piper_pcm(voice_obj, s, syn_cfg, sample_rate, abort_check=_aborted)
                            if arr is not None and len(arr) > 0 and not _aborted():
                                audio_queue.put(arr)
                    except Exception as e:
                        print(f"[Voice] Sentence synthesis notice: {e}")
                    finally:
                        synth_done.set()

                worker_thread = threading.Thread(target=_synthesize_worker, daemon=True)
                worker_thread.start()

                pause_arr = np.zeros(int(sample_rate * 0.085), dtype=np.int16)
                step = 1024
                out_stream = None
                try:
                    try:
                        with noalsaerr():
                            out_stream = sd.OutputStream(samplerate=sample_rate, channels=1, dtype="int16")
                            out_stream.start()
                    except Exception:
                        out_stream = None

                    while not _aborted():
                        if audio_queue.empty() and synth_done.is_set():
                            break
                        try:
                            audio_np = audio_queue.get(timeout=0.03)
                        except Empty:
                            continue

                        if _aborted():
                            break

                        _is_tts_playing = True
                        if out_stream is not None:
                            for pos in range(0, len(audio_np), step):
                                if _aborted():
                                    break
                                out_stream.write(audio_np[pos:pos + step])
                            if not _aborted() and not (audio_queue.empty() and synth_done.is_set()):
                                out_stream.write(pause_arr)
                        else:
                            sd.stop()
                            sd.play(audio_np, samplerate=sample_rate)
                            duration_sec = len(audio_np) / float(sample_rate)
                            start_time = time.time()
                            while (time.time() - start_time) < duration_sec:
                                if _aborted():
                                    sd.stop()
                                    return
                                time.sleep(0.015)
                            try:
                                sd.wait()
                            except Exception:
                                pass
                finally:
                    if out_stream is not None:
                        try:
                            out_stream.stop()
                            out_stream.close()
                        except Exception:
                            pass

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
    """Warms up Groq client + TLS socket pool and preloads Piper only when offline ONNX TTS is enabled."""
    import threading
    def _loader():
        try:
            get_groq_client()
            warm_groq_connection(force=True)
            settings = get_voice_settings()
            if settings.get("tts_enabled", True):
                tts_voice = settings.get("tts_voice", "piper-model/en_US-lessac-medium.onnx")
                if tts_voice.endswith(".onnx"):
                    get_piper_voice(tts_voice)
        except Exception as e:
            print(f"[Voice] Model preload notice: {e}")
    threading.Thread(target=_loader, daemon=True).start()

_cached_groq_client = None
_cached_groq_key_used = None
_invalid_groq_keys = set()
_cached_input_stream_params = None
_cached_hp_sos = {}
_last_groq_warm_ts = 0.0
_groq_client_lock = threading.Lock()
_groq_warm_lock = threading.Lock()
_last_groq_network_error = False
_last_groq_succeeded = False


def _resolve_groq_api_key() -> str:
    import os
    try:
        settings_key = str(get_voice_settings().get("groq_api_key") or "").strip()
        if settings_key:
            return settings_key
    except Exception:
        pass
    try:
        try:
            from vault import get_credential
        except ImportError:
            from credentials import get_credential
        groq_key = get_credential("GROQ_API_KEY") or os.getenv("GROQ_API_KEY") or ""
    except Exception:
        groq_key = os.getenv("GROQ_API_KEY") or ""
    return groq_key.strip()


def warm_groq_connection(force: bool = False):
    """Pre-opens/refreshes the TLS keep-alive socket to api.groq.com asynchronously."""
    global _last_groq_warm_ts
    import time
    key = _resolve_groq_api_key()
    if not key or key in _invalid_groq_keys:
        return
    now = time.monotonic()
    with _groq_warm_lock:
        if not force and (now - _last_groq_warm_ts) < 40.0:
            return
        _last_groq_warm_ts = now

    def _ping():
        client = get_groq_client()
        if client is None:
            return
        try:
            client.models.list(timeout=2.0)
        except Exception:
            pass

    threading.Thread(target=_ping, daemon=True, name="TiluxGroqWarm").start()


def get_groq_client():
    global _cached_groq_client, _cached_groq_key_used
    groq_key = _resolve_groq_api_key()
    if not groq_key or groq_key in _invalid_groq_keys:
        return None
    if _cached_groq_client is not None and _cached_groq_key_used == groq_key:
        return _cached_groq_client
    with _groq_client_lock:
        groq_key = _resolve_groq_api_key()
        if not groq_key or groq_key in _invalid_groq_keys:
            return None
        if _cached_groq_client is not None and _cached_groq_key_used == groq_key:
            return _cached_groq_client
        try:
            from openai import OpenAI
            _cached_groq_client = OpenAI(
                base_url="https://api.groq.com/openai/v1",
                api_key=groq_key,
                timeout=3.5,
                max_retries=0
            )
            _cached_groq_key_used = groq_key
            return _cached_groq_client
        except Exception as e:
            print(f"[Voice] Groq client init notice: {e}")
            return None


def transcribe_groq_whisper(audio_np, sample_rate: int = 16000) -> str:
    """Ultra-fast Groq LPU Whisper transcription (~100-300ms latency)."""
    global _last_groq_network_error, _last_groq_succeeded, _last_groq_warm_ts, _cached_groq_client, _cached_groq_key_used
    _last_groq_network_error = False
    _last_groq_succeeded = False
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
        _last_groq_warm_ts = time.monotonic()
        _last_groq_succeeded = True
        text = getattr(res, "text", str(res)).strip()
        # Filter hallucinated single periods or generic silence markers
        if text and text not in [".", "..", "...", "you", "Thank you.", "Thank you!"]:
            elapsed = time.time() - t0
            print(f"[Voice] ⚡ Groq LPU Whisper STT ({elapsed:.2f}s): '{text}'")
            return text
        return ""
    except Exception as e:
        err_low = str(e).lower()
        if "401" in err_low or "invalid_api_key" in err_low or "invalid api key" in err_low:
            if _cached_groq_key_used:
                _invalid_groq_keys.add(_cached_groq_key_used)
            _cached_groq_client = None
            _cached_groq_key_used = None
            try:
                import sys
                if "server" in sys.modules and hasattr(sys.modules["server"], "record_system_notice"):
                    sys.modules["server"].record_system_notice(
                        "voice", "warning", "Voice Transcription Fallback Active",
                        "Fast Groq Whisper key returned 401; falling back to Google/local STT until updated."
                    )
            except Exception:
                pass
        if any(k in err_low for k in ("connection", "timed out", "timeout", "name or service", "dns", "resolve")):
            _last_groq_network_error = True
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
    time.sleep(0.015)

    def _select_input_stream_params(force_refresh: bool = False):
        global _cached_input_stream_params
        sd_key = id(sd)
        if not force_refresh and _cached_input_stream_params is not None and _cached_input_stream_params[0] == sd_key:
            return _cached_input_stream_params[1]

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

        resolved = (dev_idx, 16000, 1)
        found = False
        for ch in ([1, 2] if max_ch >= 2 else [1]):
            for cand in candidates:
                try:
                    sd.check_input_settings(device=dev_idx, samplerate=cand, channels=ch, dtype='float32')
                    resolved = (dev_idx, cand, ch)
                    found = True
                    break
                except Exception:
                    continue
            if found:
                break
        _cached_input_stream_params = (sd_key, resolved)
        return resolved

    dev_idx, hw_rate, hw_channels = _select_input_stream_params()
    sample_rate = 16000
    print(f"[Voice] Listening for user speech (recording at {hw_channels}ch {hw_rate}Hz)...")

    audio_buffer = []
    
    chunk_sec = 0.05
    frames_per_chunk = int(hw_rate * chunk_sec) # 50ms chunks for responsive VAD cutoff
    
    SILENCE_DURATION = 0.42     # Trailing silence before cutoff (~420ms natural pause)
    MAX_RECORD_DURATION = 15.0  # Max seconds for a single voice utterance
    INITIAL_TIMEOUT = 25.0      # Stays awake 25s if user hasn't started speaking
    POST_SPEECH_TIMEOUT = 0.95  # Safety cutoff after speech if room has ambient fan noise
    
    max_silence_chunks = int(SILENCE_DURATION / chunk_sec)
    max_chunks = int(MAX_RECORD_DURATION / chunk_sec)
    initial_timeout_chunks = int(INITIAL_TIMEOUT / chunk_sec)
    min_speech_chunks = int(0.20 / chunk_sec) # At least ~200ms sustained speech
    pre_roll_chunks = 2                       # Keep only ~100ms pre-speech roll so dead silence isn't uploaded
    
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

    # Low-Frequency Hum Filter: 160Hz 2nd-order Butterworth high-pass filter (cached per sample rate)
    sos = None
    zi = None
    try:
        import scipy.signal as signal
        sos = _cached_hp_sos.get(hw_rate)
        if sos is None:
            sos = signal.butter(2, 160.0 / (hw_rate / 2.0), btype='high', output='sos')
            _cached_hp_sos[hw_rate] = sos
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
                            warm_groq_connection()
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
            time.sleep(0.20)
            dev_idx, hw_rate, hw_channels = _select_input_stream_params(force_refresh=True)
            frames_per_chunk = int(hw_rate * chunk_sec)
            audio_buffer = []
            rec_state = _record_with_stream()

        if rec_state in ("ABORTED", "TIMEOUT"):
            return ""
                        
        if not has_spoken or not audio_buffer:
            return ""

        # Trim trailing silence tail (keep ~100ms soft tail pad so word endings aren't clipped)
        if silence_chunks_count > 2 and len(audio_buffer) > silence_chunks_count:
            trim_n = silence_chunks_count - 2
            del audio_buffer[-trim_n:]
            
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
        if _last_groq_succeeded:
            return ""

        # 2. Fast Cloud Speech Recognition Fallback (skip when offline/DNS already failed on Groq)
        if not _last_groq_network_error:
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
        else:
            print("[Voice] Network unreachable for cloud STT. Using local Faster-Whisper fallback...")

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


