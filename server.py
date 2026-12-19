import os
import sys
import time
import hmac
import re

# Guard headless Windows pythonw.exe / detached daemon launches where stdout/stderr may be None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="ignore")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="ignore")
import html
import hashlib
import secrets
import tempfile
import platform
import subprocess

# Ensure launching via `python server.py` registers module name "server" in sys.modules
sys.modules.setdefault("server", sys.modules[__name__])

# Ensure server directory and executors directory are always first in sys.path
_current_dir = os.path.dirname(os.path.abspath(__file__))
if _current_dir and _current_dir not in sys.path:
    sys.path.insert(0, _current_dir)
_exec_dir = os.path.join(_current_dir, "executors")
if os.path.exists(_exec_dir) and _exec_dir not in sys.path:
    sys.path.insert(0, _exec_dir)
_user_data = os.environ.get("TILUX_USER_DATA_DIR")
if _user_data and os.path.exists(_user_data) and _user_data not in sys.path:
    sys.path.insert(1, _user_data)

if sys.version_info < (3, 11):
    print("\n[CRITICAL ERROR] Tilux ASM requires Python 3.11 or higher to run.")
    print(f"You are currently running Python {sys.version_info.major}.{sys.version_info.minor}.")
    print("Please upgrade your Python installation. The 'browser-use' dependency strictly requires Python >= 3.11.")
    sys.exit(1)

try:
    import flask
    import flask_cors
    import flask_socketio
    import psutil
    import openai
    import dotenv
except ImportError as e:
    req_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    is_packaged_runtime = bool(os.environ.get("TILUX_RESOURCES_DIR"))
    if not is_packaged_runtime and os.path.isfile(req_path):
        print(f"Missing dependency detected: {e}. Auto-installing from requirements.txt...", flush=True)
        res = subprocess.run([sys.executable, "-m", "pip", "install", "-r", req_path])
        if res.returncode == 0:
            print("Dependencies installed successfully. Restarting server...", flush=True)
            os.execv(sys.executable, [sys.executable] + sys.argv)
    print(f"[Server CRITICAL] Missing required Python dependency: {e}", flush=True)
    sys.exit(1)

# Configure Playwright browsers path if compiled with Nuitka
if "__compiled__" in globals():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(base_dir, "playwright_browsers")
try:
    import vault as credentials
except ImportError:
    try:
        import credentials
    except ImportError:
        credentials = None
from flask import Flask, render_template, request, jsonify, send_file, send_from_directory, Response
from flask_cors import CORS
import threading
import logging
import psutil
import subprocess
try:
    from brain import Brain, format_user_facing_error
except Exception as e:
    print(f"[Server CRITICAL] Failed to import Brain: {e}", flush=True)
    import traceback
    traceback.print_exc()
    raise

try:
    from voice import speak, listen, init_voice_models
    from memory import load_memory
    import wake_word
    # Preload voice models into RAM in background so voice response is instantaneous
    init_voice_models()
except Exception as e:
    print(f"[Server CRITICAL] Voice/WakeWord init exception: {e}", flush=True)
    import traceback
    traceback.print_exc()

# Werkzeug logging suppressed to hide background polling spam
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

import json

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TILUX_USER_DATA_DIR") or BASE_DIR
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
USER_PERSONAL_FILE = os.path.join(DATA_DIR, "user_personal.json")
UPLOADS_DIR = os.path.join(DATA_DIR, "static", "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)

DEFAULT_SETTINGS = {
    "tts_enabled": True,
    "wake_word_enabled": True,
    "tts_voice": "en-US-AriaNeural",
    "tts_speed": "+20%",
    "ai_tone": "Professional",
    "setup_complete": True,
    "god_mode": True,
    "api_key": ""
}

def load_settings():
    if not os.path.exists(SETTINGS_FILE):
        cand = os.path.join(BASE_DIR, "settings.json")
        if os.path.exists(cand):
            try:
                import shutil
                shutil.copy2(cand, SETTINGS_FILE)
            except Exception:
                pass
        else:
            try:
                with open(SETTINGS_FILE, "w") as f:
                    json.dump(DEFAULT_SETTINGS, f, indent=4)
            except Exception:
                pass
            return dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, "r") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            if "god_mode" not in loaded:
                loaded["god_mode"] = True
                try:
                    with open(SETTINGS_FILE, "w") as wf:
                        json.dump(loaded, wf, indent=4)
                except Exception:
                    pass
            return loaded
    except Exception:
        pass
    return dict(DEFAULT_SETTINGS)

def save_settings(data):
    if not isinstance(data, dict):
        return
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"[Warning] Could not save settings: {e}")
    try:
        from cloud_bridge import cloud_bridge
        cloud_bridge.sync_settings(HOST_ID, data)
    except Exception:
        pass

app = Flask(__name__)
CORS(app) # Allow cross-origin requests from the Electron app

@app.route("/static/uploads/<path:filename>", methods=["GET"])
def serve_uploaded_asset(filename):
    """Serve uploads/generated media from DATA_DIR first, falling back to BASE_DIR."""
    primary_path = os.path.join(UPLOADS_DIR, filename)
    if os.path.isfile(primary_path):
        return send_from_directory(UPLOADS_DIR, filename)
    fallback_dir = os.path.join(BASE_DIR, "static", "uploads")
    return send_from_directory(fallback_dir, filename)

load_settings()

# SocketIO is initialized further down
brain = Brain()
from history_manager import history_manager

WAKE_WORD_TRIGGERED = False
last_ui_poll_time = 0

WIDGET_STATE = {"main_text": "Listening...", "sub_text": "", "speak_text": "", "speak_id": 0}
WIDGET_CLIENT_CAPS = {"browser_tts": False}
WIDGET_SPEECH_EVENT = threading.Event()

@app.route("/api/widget_capabilities", methods=["POST"])
def widget_capabilities_endpoint():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    global WIDGET_CLIENT_CAPS
    try:
        data = request.json or {}
        WIDGET_CLIENT_CAPS["browser_tts"] = bool(data.get("browser_tts", False))
    except Exception:
        pass
    return jsonify({"status": "ok", "capabilities": WIDGET_CLIENT_CAPS})

@app.route("/api/widget_speech_done", methods=["POST"])
def widget_speech_done_endpoint():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    WIDGET_SPEECH_EVENT.set()
    return jsonify({"status": "ok"})

def _build_widget_state_payload():
    """Build sanitized wake-widget state payload shared by HTTP polling and Socket.IO push."""
    sub = WIDGET_STATE.get("sub_text", "")
    if getattr(brain, "is_processing", False) and WIDGET_STATE.get("main_text") not in ["Listening...", "Speaking..."]:
        b_status = getattr(brain, "current_status", "")
        if b_status:
            sub = b_status

    # Clean process sub_text so user's query or command never echoes
    main_q = (WIDGET_STATE.get("main_text") or "").strip().lower()
    if main_q and main_q not in ["listening...", "speaking...", "transcribing..."] and sub:
        sub_l = sub.lower()
        if main_q in sub_l or (len(main_q) > 8 and any(phrase in sub_l for phrase in [main_q[:15], main_q[-15:]])):
            sub = "Thinking..."
        elif sub_l.startswith("analyzing"):
            sub = "Thinking..."

    return {
        "main_text": WIDGET_STATE.get("main_text", ""),
        "sub_text": sub,
        "thought_text": (getattr(brain, "current_thought", "") or WIDGET_STATE.get("thought_text", "")).replace("—", "-").replace("–", "-"),
        "command_text": getattr(brain, "current_command", "") or WIDGET_STATE.get("command_text", ""),
        "speak_text": WIDGET_STATE.get("speak_text", ""),
        "speak_id": WIDGET_STATE.get("speak_id", 0),
        "is_speaking": WIDGET_STATE.get("is_speaking", False),
        "reply_text": (WIDGET_STATE.get("reply_text") or "").replace("—", "-").replace("–", "-"),
    }


def emit_widget_state():
    """Push current wake-widget state over Socket.IO to connected local widget windows."""
    try:
        socketio.emit("widget_state_update", _build_widget_state_payload(), room="local_ui")
    except Exception:
        pass


@app.route("/api/widget_state", methods=["GET"])
def widget_state_endpoint():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    return jsonify(_build_widget_state_payload())

current_widget_proc = None
OPEN_CHAT_PROMPT = ""

def trigger_open_chat(prompt: str):
    """Signals the frontend client to open the workspace chatbox and execute a heavy task."""
    global OPEN_CHAT_PROMPT
    OPEN_CHAT_PROMPT = prompt
    socketio.emit("open_chat_with_prompt", {"prompt": prompt}, room="paired_clients")

is_voice_assistant_active = False

def _on_wake_word(initial_phrase=""):
    global WAKE_WORD_TRIGGERED, WIDGET_STATE, current_widget_proc, is_voice_assistant_active
    import time
    if is_voice_assistant_active:
        print("[Server] Voice assistant already active, ignoring duplicate trigger.")
        return
    is_voice_assistant_active = True
    print(f"[Server] _on_wake_word triggered by wake engine! (initial_phrase: '{initial_phrase}')")
    WAKE_WORD_TRIGGERED = True
    socketio.emit("wake_word_detected", {"status": "listening"}, room="paired_clients")
    
    # Abort any ongoing AI generation or speech instantly!
    brain.abort_flag = True
    stop_audio_process()
    time.sleep(0.05)
    brain.abort_flag = False
    
    # Clean initial phrase - only consider it a trailing command if it contains real words
    import re
    clean_initial = (initial_phrase or "").strip(" ,.:;-\t\n")
    if not re.search(r'[a-zA-Z0-9]', clean_initial):
        clean_initial = ""
    initial_phrase = clean_initial

    import subprocess
    import threading
    settings = load_settings()
    exe_path = settings.get("frontend_executable", "npm")
    tts_on = bool(settings.get("tts_enabled", True))

    # Generate wake greeting only when voice TTS output is enabled and no trailing command exists
    wake_greeting = ""
    if not initial_phrase and tts_on:
        wake_greeting = brain.generate_wake_acknowledgment()
    
    WIDGET_STATE = {
        "main_text": initial_phrase if initial_phrase else ("Speaking..." if wake_greeting else "Listening..."),
        "sub_text": "Thinking..." if initial_phrase else (wake_greeting if wake_greeting else ""),
        "speak_text": "",
        "speak_id": 0,
        "is_speaking": bool(wake_greeting and not initial_phrase),
        "reply_text": ""
    }
    emit_widget_state()
    
    # Only spawn standalone widget process if the main Electron client is not already active
    widget_spawn_ts = None
    with paired_sids_lock:
        has_local_socket = bool(local_ui_sids)
    is_ui_active = has_local_socket or ((time.time() - last_ui_poll_time) < 10.0)
    if not is_ui_active:
        if current_widget_proc is None or current_widget_proc.poll() is not None:
            is_win = platform.system() == "Windows"
            electron_name = "electron.cmd" if is_win else "electron"
            client_dir = os.path.join(BASE_DIR, "tilux-client")
            electron_bin = os.path.join(client_dir, "node_modules", ".bin", electron_name)
            try:
                if os.path.exists(electron_bin):
                    current_widget_proc = subprocess.Popen([electron_bin, client_dir, "--widget"], shell=is_win)
                    widget_spawn_ts = time.time()
                elif exe_path and exe_path != "npm" and os.path.exists(exe_path):
                    current_widget_proc = subprocess.Popen([exe_path, "--widget"])
                    widget_spawn_ts = time.time()
                elif exe_path == "npm" and os.path.isdir(client_dir):
                    npm_cmd = "npm.cmd" if is_win else "npm"
                    current_widget_proc = subprocess.Popen([npm_cmd, "start", "--", "--widget"], cwd=client_dir, shell=is_win)
                    widget_spawn_ts = time.time()
            except Exception as spawn_err:
                print(f"[Server] Could not spawn standalone widget process: {spawn_err}")
    
    def background_task(my_proc, queued_initial="", spawn_ts=widget_spawn_ts):
        global WIDGET_STATE, is_voice_assistant_active
        import time, re
        brain.abort_flag = False
        try:
            # 1. If no initial phrase was detected, speak quick wake acknowledgment
            if wake_greeting and not queued_initial and is_voice_assistant_active and not brain.abort_flag:
                tts_on = bool(load_settings().get("tts_enabled", True))
                if tts_on:
                    print(f"[Server] Speaking wake acknowledgment: '{wake_greeting}'")
                    WIDGET_STATE["main_text"] = "Speaking..."
                    WIDGET_STATE["sub_text"] = wake_greeting
                    WIDGET_STATE["reply_text"] = wake_greeting
                    WIDGET_STATE["is_speaking"] = True
                    WIDGET_STATE["speak_id"] = time.time()
                    emit_widget_state()

                    try:
                        import voice
                        voice.register_spoken_text(wake_greeting)
                    except Exception:
                        pass
                    t_ack = time.time()
                    speak(wake_greeting)
                    WIDGET_STATE["is_speaking"] = False
                    WIDGET_STATE["reply_text"] = ""
                    WIDGET_STATE["sub_text"] = ""
                    WIDGET_STATE["main_text"] = "Listening..."
                    emit_widget_state()
                    if (time.time() - t_ack) >= 0.25:
                        time.sleep(0.25)
                else:
                    # Voice TTS disabled: skip greeting delay and start listening immediately
                    WIDGET_STATE["is_speaking"] = False
                    WIDGET_STATE["reply_text"] = ""
                    WIDGET_STATE["sub_text"] = ""
                    WIDGET_STATE["main_text"] = "Listening..."
                    emit_widget_state()

            first_turn = True
            awake_session_start = time.time()
            MAX_AWAKE_IDLE_SECONDS = 45.0

            while not brain.abort_flag and is_voice_assistant_active:
                if my_proc and my_proc.poll() is not None:
                    # If spawned Electron exited 0 immediately (< 2.5s), it forwarded --widget to primary Electron via single-instance lock
                    if spawn_ts and (time.time() - spawn_ts) < 2.5 and my_proc.returncode == 0:
                        my_proc = None
                    else:
                        print("[Server] Widget process closed by user. Terminating voice assistant.")
                        break

                if first_turn and queued_initial:
                    text = queued_initial
                    print(f"[Server] Fast-path: executing queued wake command without delay: '{text}'")
                    first_turn = False
                else:
                    first_turn = False
                    WIDGET_STATE["main_text"] = "Listening..."
                    WIDGET_STATE["sub_text"] = ""
                    WIDGET_STATE["is_speaking"] = False
                    emit_widget_state()
                    
                    def on_speech_captured():
                        global WIDGET_STATE
                        WIDGET_STATE["main_text"] = "Transcribing..."
                        WIDGET_STATE["sub_text"] = ""
                        emit_widget_state()
                        print("[Server] User speech captured. Transcribing...")

                    text = listen(on_recording_done=on_speech_captured, in_wake_session=True)
                    print(f"[Server] Voice capture complete. Recognized text: '{text}'")
                
                if brain.abort_flag or not is_voice_assistant_active:
                    break
                    
                if not text:
                    # User was either silent, or a brief room noise/echo blip was ignored
                    elapsed_idle = time.time() - awake_session_start
                    if elapsed_idle < MAX_AWAKE_IDLE_SECONDS and is_voice_assistant_active and not brain.abort_flag:
                        print(f"[Server] No command recognized (idle {elapsed_idle:.1f}s / {MAX_AWAKE_IDLE_SECONDS:.0f}s). Continuing to listen...")
                        WIDGET_STATE["main_text"] = "Listening..."
                        WIDGET_STATE["sub_text"] = ""
                        WIDGET_STATE["is_speaking"] = False
                        emit_widget_state()
                        time.sleep(0.10)
                        continue
                    else:
                        print(f"[Server] Voice session idle timeout reached ({elapsed_idle:.1f}s). Exiting awake loop.")
                        break

                # Valid user speech recognized - reset idle timeout timer for follow-up turns
                awake_session_start = time.time()
                
                # Show user's transcribed question and initial thinking status
                WIDGET_STATE["main_text"] = text
                WIDGET_STATE["sub_text"] = "Thinking..."
                WIDGET_STATE["thought_text"] = ""
                WIDGET_STATE["command_text"] = ""
                WIDGET_STATE["speak_text"] = ""
                WIDGET_STATE["reply_text"] = ""
                WIDGET_STATE["speak_id"] = 0
                WIDGET_STATE["is_speaking"] = False
                emit_widget_state()
                brain.abort_flag = False

                # Billing/quota check before executing wake-word turn
                if not usage_tracker.can_generate():
                    quota_msg = "You have exhausted your free trial credit ($0.20) or wallet balance. Please top up in Tilux ASM."
                    WIDGET_STATE["main_text"] = "Limit Reached"
                    WIDGET_STATE["sub_text"] = quota_msg
                    WIDGET_STATE["reply_text"] = quota_msg
                    WIDGET_STATE["is_speaking"] = True
                    WIDGET_STATE["speak_id"] = time.time()
                    emit_widget_state()
                    speak(quota_msg)
                    WIDGET_STATE["is_speaking"] = False
                    emit_widget_state()
                    break

                # 2. AI Execution (Thinking is completely silent; only final response speaks)
                print(f"[Server] Voice AI processing prompt: '{text}'", flush=True)
                reply_data = brain.process_input(text, [], is_voice=True)
                
                if brain.abort_flag or reply_data.get("aborted") or not is_voice_assistant_active:
                    break
                    
                reply_text = (reply_data.get("reply", "") or "").replace("—", "-").replace("–", "-")
                print(f"[Server] Voice AI reply: '{reply_text}'", flush=True)
                
                # Speak final response (or hold reply visibly if TTS is disabled / short)
                if reply_text and is_voice_assistant_active and not brain.abort_flag:
                    tts_on = bool(load_settings().get("tts_enabled", True))
                    clean_widget_text = re.sub(r'[*_~`#>]', '', reply_text).replace("—", "-").replace("–", "-")
                    WIDGET_STATE["main_text"] = "Speaking..." if tts_on else text
                    WIDGET_STATE["sub_text"] = clean_widget_text
                    WIDGET_STATE["reply_text"] = reply_text
                    WIDGET_STATE["is_speaking"] = tts_on
                    WIDGET_STATE["speak_id"] = time.time()
                    emit_widget_state()
                    
                    t_sp = time.time()
                    speak(reply_text)
                    sp_elapsed = time.time() - t_sp
                    if sp_elapsed < 0.8:
                        # Keep text readable on the wake popup when TTS is muted or unavailable
                        hold_sec = min(5.5, max(2.2, len(clean_widget_text) * 0.045))
                        hold_end = time.time() + hold_sec
                        while time.time() < hold_end and is_voice_assistant_active and not brain.abort_flag:
                            time.sleep(0.1)
                    
                WIDGET_STATE["is_speaking"] = False
                WIDGET_STATE["speak_text"] = ""
                WIDGET_STATE["reply_text"] = ""
                WIDGET_STATE["speak_id"] = 0
                WIDGET_STATE["sub_text"] = ""
                WIDGET_STATE["main_text"] = "Listening..."
                emit_widget_state()

                if reply_data.get("close_voice_assistant", False):
                    print("[Server] Voice assistant close requested by AI.")
                    break

                awake_session_start = time.time()
                time.sleep(0.15)
                WIDGET_STATE["main_text"] = "Listening..."
        finally:
            WIDGET_STATE["main_text"] = ""
            WIDGET_STATE["sub_text"] = ""
            WIDGET_STATE["is_speaking"] = False
            emit_widget_state()
            time.sleep(0.15)
            is_voice_assistant_active = False
            brain.abort_flag = False
            if current_widget_proc and current_widget_proc.poll() is None:
                try:
                    current_widget_proc.terminate()
                except Exception:
                    pass
            import wake_word
            wake_word.resume_wake_word()
                
    try:
        threading.Thread(target=background_task, args=(current_widget_proc, initial_phrase), daemon=True).start()
    except Exception as e:
        print(f"[Server] Error launching background voice thread: {e}")
        is_voice_assistant_active = False
        import wake_word
        wake_word.resume_wake_word()

if load_settings().get("wake_word_enabled", True):
    def _boot_wake_word():
        for attempt in range(3):
            try:
                wake_word.start_wake_word(_on_wake_word)
                return
            except Exception as e:
                print(f"[Server] Notice: Wake word startup attempt {attempt + 1}/3 failed: {e}", flush=True)
                time.sleep(4.0)
    threading.Thread(target=_boot_wake_word, daemon=True).start()

def is_direct_localhost():
    """Returns True ONLY if request comes directly from the local machine, not via remote tunnel or LAN."""
    if request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For") or request.headers.get("X-Real-IP"):
        return False
    remote = request.remote_addr or ""
    return remote in ("127.0.0.1", "::1", "localhost")

def verify_request_auth():
    """Allows direct localhost, or requires valid PAIR_TOKEN for remote/network requests."""
    if is_direct_localhost():
        return True
    req_token = request.headers.get("X-Pair-Token")
    if not req_token and request.is_json:
        payload = request.get_json(silent=True) or {}
        if isinstance(payload, dict):
            req_token = payload.get("token")
    elif not req_token:
        req_token = request.form.get("token") or request.args.get("token")
    return bool(req_token and PAIR_TOKEN and hmac.compare_digest(str(req_token), str(PAIR_TOKEN)))

@app.route("/api/wake_word", methods=["GET", "POST"])
def wake_word_endpoint():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    global WAKE_WORD_TRIGGERED, OPEN_CHAT_PROMPT, last_ui_poll_time
    import time
    last_ui_poll_time = time.time()
    if request.method == "POST":
        data = request.json if request.is_json else {}
        if data and data.get("clear_open_chat"):
            OPEN_CHAT_PROMPT = ""
            return jsonify({"status": "cleared_open_chat"})
        WAKE_WORD_TRIGGERED = False
        return jsonify({"status": "cleared"})
    
    return jsonify({
        "triggered": WAKE_WORD_TRIGGERED,
        "open_chat_prompt": OPEN_CHAT_PROMPT
    })

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/splash")
def splash():
    return render_template("splash.html")

@app.route("/api/status", methods=["GET"])
def get_status():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({
        "status": getattr(brain, "current_status", "Thinking..."),
        "events": getattr(brain, "current_events", []),
        "plan": getattr(brain, "current_plan", []),
        "is_processing": bool(getattr(brain, "is_processing", False)),
        "session_id": getattr(brain, "current_session_id", None)
    })

@app.route("/api/settings", methods=["GET", "POST"])
def manage_settings():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    if request.method == "GET":
        return jsonify(load_settings())
    else:
        new_settings = request.get_json(silent=True)
        if not isinstance(new_settings, dict):
            return jsonify({"error": "Invalid settings payload"}), 400
        merged = load_settings()
        merged.update(new_settings)
        save_settings(merged)
        if merged.get("wake_word_enabled", True):
            wake_word.start_wake_word(_on_wake_word)
        else:
            wake_word.stop_wake_word()
        return jsonify({"status": "success"})

@app.route("/api/restart_server", methods=["POST"])
def restart_server_endpoint():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401

    data = request.json if request.is_json else {}
    restart_app = data.get("restart_app", True)
    
    app_dir = os.path.dirname(os.path.abspath(__file__))
    restart_script = os.path.join(app_dir, "restart_server.py")
    py_exe = sys.executable or "python3"
    current_pid = os.getpid()

    cmd = [py_exe, restart_script, "--kill-pid", str(current_pid), "--app-dir", app_dir]
    if restart_app:
        cmd.append("--restart-app")

    print(f"[Server] Restart requested. Invoking: {' '.join(cmd)}")
    
    try:
        import platform
        if platform.system().lower() == "windows":
            subprocess.Popen(
                cmd,
                cwd=app_dir,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True
            )
        else:
            subprocess.Popen(
                cmd,
                cwd=app_dir,
                start_new_session=True,
                close_fds=True
            )
    except Exception as e:
        print(f"[Server] Error launching restart helper: {e}")
        return jsonify({"error": str(e)}), 500

    def delayed_exit():
        time.sleep(0.4)
        os._exit(0)

    import threading
    threading.Thread(target=delayed_exit, daemon=True).start()
    return jsonify({
        "status": "restarting",
        "message": "Tilux server & main app are restarting. Reconnecting..."
    })

@app.route("/api/clear_user_session", methods=["POST"])
def clear_user_session():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    try:
        for personal_candidate in {USER_PERSONAL_FILE, os.path.join(BASE_DIR, "user_personal.json")}:
            if os.path.exists(personal_candidate):
                try:
                    os.remove(personal_candidate)
                except Exception:
                    pass
        brain.set_user_id(None)
        usage_tracker.set_user_id(None)
        current = load_settings()
        preserved = dict(DEFAULT_SETTINGS)
        for keep_key in ("god_mode", "frontend_executable", "setup_complete", "wake_word_enabled"):
            if keep_key in current:
                preserved[keep_key] = current[keep_key]
        save_settings(preserved)
        return jsonify({
            "status": "success",
            "message": "User profile disconnected",
            "billing": usage_tracker.get_summary(),
            "settings": preserved
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/sync_user_personal", methods=["POST"])
def sync_user_personal():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    try:
        data = request.json or {}
        with open(USER_PERSONAL_FILE, "w") as f:
            json.dump(data, f, indent=4)
        uid = data.get("uid")
        id_token = data.get("idToken")
        summary = None
        if uid:
            brain.set_user_id(uid, id_token=id_token)
            summary = usage_tracker.set_user_id(uid, id_token=id_token)
        else:
            summary = usage_tracker.get_summary()

        user_settings = data.get("settings")
        if user_settings and isinstance(user_settings, dict):
            current = load_settings()
            current.update(user_settings)
            save_settings(current)

        return jsonify({
            "status": "success",
            "billing": summary or usage_tracker.get_summary(),
            "settings": load_settings()
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

def _is_safe_servable_file(resolved_path: str) -> bool:
    """Restrict /api/file to safe uploads, media/temp artifacts, and personal user folders."""
    if not resolved_path:
        return False

    lower_path = resolved_path.lower().replace("\\", "/")
    base_name = os.path.basename(resolved_path).lower()

    path_parts = [p for p in lower_path.split("/") if p]
    if any(part.startswith(".") for part in path_parts):
        return False
    blocked_exact = {
        "pair_token.txt", "host_id.txt", "user_personal.json", "settings.json",
        "chat_sessions.json", "vault.py", "credentials.py", "tilux.db",
        "firebase_config.json", "serviceaccountkey.json"
    }
    if base_name in blocked_exact or base_name.startswith("usage_") or base_name.startswith(".env"):
        return False
    blocked_exts = (".pem", ".key", ".p12", ".pfx", ".kdbx")
    if base_name.endswith(blocked_exts) or "id_rsa" in base_name or "id_ed25519" in base_name or "serviceaccount" in base_name:
        return False

    allowed_roots = [
        os.path.realpath(UPLOADS_DIR),
        os.path.realpath(os.path.join(BASE_DIR, "static", "uploads")),
        os.path.realpath(os.path.join(tempfile.gettempdir(), "tilux_uploads")),
        os.path.realpath(os.path.join(tempfile.gettempdir(), "tilux_artifacts")),
    ]
    home_dir = os.path.expanduser("~")
    for sub in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        sub_path = os.path.join(home_dir, sub)
        if os.path.exists(sub_path):
            allowed_roots.append(os.path.realpath(sub_path))

    for root in allowed_roots:
        try:
            if os.path.commonpath([resolved_path, root]) == root:
                return True
        except ValueError:
            continue

    temp_root = os.path.realpath(tempfile.gettempdir())
    try:
        if os.path.commonpath([resolved_path, temp_root]) == temp_root:
            safe_temp_exts = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp3", ".wav", ".mp4", ".pdf", ".csv", ".txt")
            if base_name.endswith(safe_temp_exts):
                return True
    except ValueError:
        pass
    return False

@app.route("/api/file", methods=["GET"])
def serve_file():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    file_path = request.args.get("path", "").strip()
    if not file_path:
        return jsonify({"error": "No file path provided"}), 400

    if file_path.startswith("file://"):
        file_path = file_path[7:]

    norm_slash = file_path.replace("\\", "/")
    if norm_slash.startswith("/static/uploads/") or norm_slash.startswith("static/uploads/"):
        rel_name = norm_slash.split("static/uploads/", 1)[1].lstrip("/")
        cand_data = os.path.join(UPLOADS_DIR, rel_name)
        cand_base = os.path.join(BASE_DIR, "static", "uploads", rel_name)
        file_path = cand_data if os.path.exists(cand_data) else cand_base
    elif not os.path.isabs(file_path):
        file_path = os.path.abspath(os.path.join(DATA_DIR, file_path))

    resolved = os.path.realpath(file_path)
    if not _is_safe_servable_file(resolved):
        return jsonify({"error": "Forbidden: Access to this path is not permitted."}), 403
    if not os.path.exists(resolved) or not os.path.isfile(resolved):
        return jsonify({"error": "File not found"}), 404

    as_attachment = request.args.get("download", "0") == "1"
    res = send_file(resolved, as_attachment=as_attachment)
    res.headers["Access-Control-Allow-Origin"] = "*"
    res.headers["Bypass-Tunnel-Reminder"] = "true"
    return res

@app.route("/api/install", methods=["GET"])
def install_system():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    def generate():
        yield "data: [INFO] All core AI engines, speech models, and dependencies are pre-bundled and verified.\n\n"
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            flag_file = os.path.join(DATA_DIR, ".setup_complete")
            with open(flag_file, "w") as f:
                f.write("bundled_complete\n")
        except Exception:
            pass

        settings = load_settings()
        settings["setup_complete"] = True
        save_settings(settings)
        yield "data: [INSTALL_COMPLETE]\n\n"

    return Response(generate(), mimetype='text/event-stream')

def stop_audio_process():
    brain.abort_flag = True
    try:
        from voice import terminate_active_audio
        terminate_active_audio()
    except Exception:
        pass
    import platform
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

@app.route("/api/widget_dismiss", methods=["GET", "POST"])
def widget_dismiss():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    global is_voice_assistant_active, WIDGET_STATE, current_widget_proc
    print("[Server] Widget dismissed by user! Terminating voice assistant immediately.")
    is_voice_assistant_active = False
    brain.abort_flag = True
    brain.is_processing = False
    brain.current_status = ""
    brain.current_events = []
    brain.clear_plan()
    WIDGET_STATE["main_text"] = ""
    WIDGET_STATE["sub_text"] = ""
    WIDGET_STATE["is_speaking"] = False
    emit_widget_state()
    stop_audio_process()
    WIDGET_SPEECH_EVENT.set()
    
    if current_widget_proc and current_widget_proc.poll() is None:
        try:
            current_widget_proc.terminate()
        except Exception:
            pass
            
    time.sleep(0.1)
    try:
        import wake_word
        wake_word.resume_wake_word()
    except Exception:
        pass
    return jsonify({"status": "dismissed"})

@app.route("/api/stop", methods=["POST"])
def stop_generation():
    global is_voice_assistant_active, WIDGET_STATE, current_widget_proc
    # Allow localhost stop requests unconditionally
    if not is_direct_localhost() and not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
        
    is_voice_assistant_active = False
    brain.abort_flag = True
    brain.is_processing = False
    brain.current_status = ""
    brain.current_events = []
    brain.clear_plan()
    WIDGET_STATE["main_text"] = ""
    WIDGET_STATE["sub_text"] = ""
    WIDGET_STATE["is_speaking"] = False
    emit_widget_state()
    stop_audio_process()
    WIDGET_SPEECH_EVENT.set()

    if current_widget_proc and current_widget_proc.poll() is None:
        try:
            current_widget_proc.terminate()
        except Exception:
            pass

    # Record Stopped by user in active session history if awaiting AI response
    try:
        active_sid = getattr(brain, "current_session_id", None) or history_manager.current_session_id
        if active_sid:
            sess = history_manager.get_session(active_sid)
            if sess and sess.get("messages") and sess["messages"][-1].get("sender") == "User":
                history_manager.add_message(active_sid, "AI", "Stopped by user.", events=[])
    except Exception as e:
        print(f"[Stop Generation History Error] {e}")

    time.sleep(0.1)
    try:
        import wake_word
        wake_word.resume_wake_word()
    except Exception:
        pass
    return jsonify({"status": "stopped"})




@app.route("/api/history", methods=["GET"])
def get_history():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify(history_manager.list_sessions())

@app.route("/api/history/<session_id>", methods=["GET"])
def get_history_session(session_id):
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    sess = history_manager.get_session(session_id)
    if not sess:
        return jsonify({"error": "Session not found"}), 404
    history_manager.current_session_id = session_id
    brain.load_session_history(sess.get("messages", []))
    return jsonify(sess)

@app.route("/api/history/new", methods=["POST"])
def new_history_session():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    new_id = history_manager.start_new_session()
    brain.clear_history()
    return jsonify({"status": "success", "session_id": new_id})

@app.route("/api/history/<session_id>", methods=["DELETE"])
def delete_history_session(session_id):
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    history_manager.delete_session(session_id)
    brain.clear_history()
    return jsonify({"status": "success"})

@app.route("/api/history/<session_id>/truncate", methods=["POST"])
def truncate_history_session(session_id):
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or request.form or {}
    idx = data.get("index") if data.get("index") is not None else data.get("edit_index")
    if idx is not None:
        try:
            success = history_manager.truncate_session(session_id, int(idx))
            sess = history_manager.get_session(session_id)
            if sess:
                brain.load_session_history(sess.get("messages", []))
            return jsonify({"status": "success" if success else "failed"})
        except Exception as e:
            return jsonify({"error": str(e)}), 400
    return jsonify({"error": "Missing index"}), 400


def sync_brain_session(session_id):
    if not session_id:
        session_id = history_manager.start_new_session()
        brain.clear_history()
    else:
        history_manager.current_session_id = session_id
        sess = history_manager.get_session(session_id)
        if sess:
            brain.load_session_history(sess.get("messages", []))
        else:
            brain.clear_history()
    return session_id

@app.route("/api/chat", methods=["POST"])
def chat():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized: Valid pair token required for remote access."}), 401
    stop_audio_process()
    if request.is_json:
        user_text = (request.json.get("text") or request.json.get("prompt") or request.json.get("message") or "").strip()
        session_id = request.json.get("session_id")
        edit_index = request.json.get("edit_index")
        is_voice = str(request.json.get("is_voice", "")).lower() == "true"
        attachments = []
    else:
        user_text = (request.form.get("text") or request.form.get("prompt") or request.form.get("message") or "").strip()
        session_id = request.form.get("session_id")
        edit_index = request.form.get("edit_index")
        is_voice = str(request.form.get("is_voice", "")).lower() == "true"
        attachments = request.files.getlist("attachments")
        
    if not user_text and not attachments:
        return jsonify({"error": "No input provided"}), 400

    from usage_tracker import usage_tracker
    if not usage_tracker.can_generate():
        record_system_notice("billing", "warning", "Credit Exhausted", "Your $0.20 free trial or wallet balance is empty. Open Wallet to top up.")
        return jsonify({"error": "You've exhausted your free trial credit ($0.20) or your wallet balance is empty. Please click 'Top Up' to add funds and continue using Tilux ASM."}), 402

    if edit_index is not None and str(edit_index).strip() != "" and session_id:
        try:
            history_manager.truncate_session(session_id, int(edit_index))
        except Exception as e:
            print(f"[Truncate Edit Error] {e}")

    session_id = sync_brain_session(session_id)
        
    import os, uuid
    from werkzeug.utils import secure_filename
    from flask import send_from_directory
    uploads_dir = os.path.join(DATA_DIR, "static", "uploads")
    os.makedirs(uploads_dir, exist_ok=True)
    
    saved_files = []
    attachment_urls = []
    for f in attachments:
        if f.filename:
            filename = secure_filename(f.filename)
            unique_name = f"{uuid.uuid4().hex}_{filename}"
            filepath = os.path.join(uploads_dir, unique_name)
            f.save(filepath)
            saved_files.append(filepath)
            attachment_urls.append(f"/static/uploads/{unique_name}")
            
    sid = history_manager.add_message(session_id, "User", user_text, attachments=attachment_urls)

    t_start = time.time()
    try:
        reply_data = brain.process_input(user_text, attachments=saved_files, session_id=sid, is_voice=is_voice)
        _reply_str = str(reply_data.get("reply") or "")
        if _reply_str.startswith(("Tilux AI servers", "Network Error:", "Service Authentication Notice:")):
            _lvl = "warning" if "maintenance" in _reply_str.lower() else "error"
            _ai_status_label = "maintenance" if "maintenance" in _reply_str.lower() else "degraded"
            set_ai_service_health(_ai_status_label)
            record_system_notice("ai_service", _lvl, "AI Service Notice", _reply_str)
        elif not reply_data.get("aborted"):
            set_ai_service_health("operational")
    except Exception as e:
        err_msg = format_user_facing_error(e)
        set_ai_service_health("maintenance" if "maintenance" in err_msg.lower() else "degraded")
        record_system_notice("ai_service", "error", "AI Request Issue", err_msg)
        reply_data = {"reply": err_msg, "events": []}
        
    duration = max(0.1, time.time() - t_start)
    if duration < 60:
        worked_for = f"{duration:.1f}s"
    else:
        mins = int(duration // 60)
        secs = int(duration % 60)
        worked_for = f"{mins}m {secs}s"

    reply_text = reply_data.get("reply", "").replace("—", "-")
    reply_data["reply"] = reply_text
    reply_data["worked_for"] = worked_for
    if "thinking" in reply_data and isinstance(reply_data["thinking"], str):
        reply_data["thinking"] = reply_data["thinking"].replace("—", "-")
        
    history_manager.add_message(sid, "AI", reply_text, events=reply_data.get("events", []), worked_for=worked_for)
    reply_data["session_id"] = sid
    reply_data["billing"] = usage_tracker.get_summary()
    threading.Thread(target=speak, args=(reply_text,), daemon=True).start()
    return jsonify(reply_data)


@app.route("/api/voice_upload", methods=["POST"])
def voice_upload():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized: Valid pair token required."}), 401
    if "audio" not in request.files:
        return jsonify({"error": "No audio file provided"}), 400
        
    stop_audio_process()
    audio_file = request.files["audio"]
    
    import tempfile
    import os
    import wave
    import numpy as np
    import shutil

    suffix = os.path.splitext(audio_file.filename or "")[1].lower() or ".webm"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp_audio:
        audio_file.save(temp_audio.name)
        temp_path = temp_audio.name
        
    wav_path = temp_path.replace(suffix, ".wav") if suffix != ".wav" else temp_path + ".res.wav"
    try:
        # Check if incoming file is already standard PCM WAV (no ffmpeg needed!)
        is_wav = False
        try:
            with wave.open(temp_path, "rb") as test_wav:
                is_wav = True
        except Exception:
            is_wav = False

        audio_array = None
        if is_wav:
            with wave.open(temp_path, "rb") as w:
                n_channels = w.getnchannels()
                sampwidth = w.getsampwidth()
                src_rate = w.getframerate()
                frames = w.readframes(w.getnframes())
                if sampwidth == 2:
                    pcm = np.frombuffer(frames, dtype=np.int16)
                    if n_channels > 1:
                        pcm = pcm[::n_channels]  # Downmix to mono
                    audio_array = pcm.astype(np.float32) / 32768.0
                    if src_rate != 16000:
                        target_len = int(round(len(audio_array) * 16000 / src_rate))
                        audio_array = np.interp(np.linspace(0, len(audio_array) - 1, target_len), np.arange(len(audio_array)), audio_array).astype(np.float32)

        # Fallback to ffmpeg conversion if not PCM WAV
        if audio_array is None:
            ffmpeg_cmd = shutil.which("ffmpeg")
            if not ffmpeg_cmd:
                candidates = [
                    r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
                    r"C:\ffmpeg\bin\ffmpeg.exe",
                    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
                    "/opt/homebrew/bin/ffmpeg",
                    "/usr/local/bin/ffmpeg",
                    "/usr/bin/ffmpeg"
                ]
                for cand in candidates:
                    if os.path.exists(cand):
                        ffmpeg_cmd = cand
                        break

            if ffmpeg_cmd and (shutil.which(ffmpeg_cmd) or os.path.exists(ffmpeg_cmd)):
                try:
                    import subprocess, sys
                    sup = {}
                    if sys.platform == "win32":
                        sup["creationflags"] = 0x08000000
                    subprocess.run([ffmpeg_cmd, "-y", "-i", temp_path, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", wav_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **sup)
                    if os.path.exists(wav_path):
                        with wave.open(wav_path, "rb") as w:
                            frames = w.readframes(w.getnframes())
                            audio_array = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                except (FileNotFoundError, Exception) as ff_e:
                    print(f"[Server] ffmpeg conversion notice: {ff_e}")

            # Fallback to soundfile if available
            if audio_array is None:
                try:
                    import soundfile as sf
                    data, sr = sf.read(temp_path)
                    if data.ndim > 1:
                        data = data.mean(axis=1)
                    if sr != 16000:
                        target_len = int(round(len(data) * 16000 / sr))
                        audio_array = np.interp(np.linspace(0, len(data) - 1, target_len), np.arange(len(data)), data).astype(np.float32)
                    else:
                        audio_array = data.astype(np.float32)
                except Exception:
                    pass

        if audio_array is None:
            return jsonify({"error": "Audio could not be decoded. Please speak into your microphone and try again."}), 400

        # Automatic digital AGC / normalization to boost quiet voice notes
        if audio_array is not None and len(audio_array) > 0:
            peak_val = float(np.max(np.abs(audio_array)))
            if peak_val > 0.005 and peak_val < 0.40:
                boost = min(3.5, 0.70 / peak_val)
                audio_array = (audio_array * boost).astype(np.float32)

        try:
            from voice import get_whisper_model, transcribe_groq_whisper
        except ImportError:
            try:
                from voice import get_whisper_model
            except ImportError:
                def get_whisper_model(): return None
            def transcribe_groq_whisper(*args, **kwargs): return ""
        print("[Server] Transcribing uploaded voice file...")
        
        # 1. Fast Path: Groq LPU Whisper STT (~150-250ms latency, whisper-large-v3-turbo)
        text = transcribe_groq_whisper(audio_array, sample_rate=16000)

        # 2. Free Cloud Fallback: Google Speech Recognition (~300ms)
        if not text:
            try:
                import speech_recognition as sr
                int16_bytes = (np.clip(audio_array, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
                audio_data = sr.AudioData(int16_bytes, 16000, 2)
                r = sr.Recognizer()
                try:
                    text = r.recognize_google(audio_data, language="en-US").strip()
                except Exception:
                    text = r.recognize_google(audio_data, language="en-NG").strip()
                if text:
                    print(f"[Server] Google STT transcribed voice upload: '{text}'")
            except Exception as sr_err:
                print(f"[Server] Google STT fallback notice: {sr_err}")
        
        # 3. Resilient Offline Fallback: Faster-Whisper on CPU with vad_filter
        if not text:
            try:
                model = get_whisper_model()
                if model:
                    print("[Server] Using Faster-Whisper offline fallback for uploaded voice...")
                    segments, info = model.transcribe(
                        audio_array, 
                        beam_size=1, 
                        best_of=1, 
                        condition_on_previous_text=False, 
                        vad_filter=True, 
                        language="en"
                    )
                    text = " ".join([segment.text for segment in segments]).strip()
            except Exception as fw_err:
                print(f"[Server] Faster-Whisper fallback notice: {fw_err}")
                
        print(f"[Server] Uploaded voice transcribed: '{text}'")
        
        if os.path.exists(temp_path):
            os.remove(temp_path)
        if os.path.exists(wav_path) and wav_path != temp_path:
            os.remove(wav_path)
            
        if not text:
            return jsonify({"error": "Did not catch that. Please try again."}), 400
            
        return jsonify({"text": text})
    except Exception as e:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        if os.path.exists(wav_path) and wav_path != temp_path:
            os.remove(wav_path)
        print(f"[Server] Voice upload error: {e}")
        return jsonify({"error": "Could not transcribe audio. Please try again."}), 500

import time

try:
    last_net_io = psutil.net_io_counters()
except Exception:
    last_net_io = None
last_net_time = time.time()
_sys_stats_cache = {"ts": 0.0, "payload": None}
_sys_stats_lock = threading.Lock()

@app.route("/api/system", methods=["GET"])
def get_system_stats():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    global last_net_io, last_net_time

    now_mono = time.monotonic()
    with _sys_stats_lock:
        if _sys_stats_cache["payload"] is not None and (now_mono - _sys_stats_cache["ts"]) < 2.5:
            return jsonify(_sys_stats_cache["payload"])

    try:
        cpu = psutil.cpu_percent(interval=None)
    except Exception:
        cpu = 0.0
    try:
        ram = psutil.virtual_memory().percent
    except Exception:
        ram = 0.0
    try:
        swap = psutil.swap_memory().percent
    except Exception:
        swap = 0.0

    try:
        current_net_io = psutil.net_io_counters()
    except Exception:
        current_net_io = None
    current_time = time.time()
    time_delta = current_time - last_net_time

    if time_delta > 0 and current_net_io is not None and last_net_io is not None:
        download_speed = max(0, (current_net_io.bytes_recv - last_net_io.bytes_recv) / time_delta)
        upload_speed = max(0, (current_net_io.bytes_sent - last_net_io.bytes_sent) / time_delta)
    else:
        download_speed = 0
        upload_speed = 0

    if current_net_io is not None:
        last_net_io = current_net_io
    last_net_time = current_time

    def format_bytes(b):
        if b < 1024: return f"{b:.0f} B/s"
        elif b < 1024**2: return f"{b/1024:.1f} KB/s"
        else: return f"{b/(1024**2):.1f} MB/s"

    top_processes = []
    try:
        procs = []
        for p in psutil.process_iter(['name', 'cpu_percent', 'memory_percent']):
            try:
                info = p.info
                if info and info.get('name'):
                    procs.append(info)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        sorted_procs = sorted(
            procs,
            key=lambda x: (x.get('cpu_percent') or 0.0, x.get('memory_percent') or 0.0),
            reverse=True
        )[:5]
        for p in sorted_procs:
            c = p.get('cpu_percent') or 0.0
            m = p.get('memory_percent') or 0.0
            pname = p.get('name') or 'Unknown'
            if pname.lower().endswith('.exe'):
                pname = pname[:-4]
            top_processes.append({
                "name": pname,
                "cpu": f"{c:.1f}",
                "mem": f"{m:.1f}"
            })
    except Exception:
        top_processes = [{"name": "System", "cpu": "0.0", "mem": "0.0"}]

    payload = {
        "cpu": cpu,
        "ram": ram,
        "swap": swap,
        "download": format_bytes(download_speed),
        "upload": format_bytes(upload_speed),
        "top_processes": top_processes
    }
    with _sys_stats_lock:
        _sys_stats_cache["ts"] = time.monotonic()
        _sys_stats_cache["payload"] = payload
    return jsonify(payload)

@app.route("/api/trigger", methods=["POST"])
def trigger_action():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    action = str(data.get("action", "")).strip()
    if not action:
        return jsonify({"error": "Missing action"}), 400
    try:
        from os_protocols import OSProtocols
    except ImportError:
        from os_protocol import OSProtocols
    if action in ["browser", "Web Search", "web search"]:
        OSProtocols.open_url("https://www.google.com")
    elif action in ["calculator", "Calculator", "calc"]:
        OSProtocols.open_app("calculator")
    elif action in ["music", "Play Music", "play music"]:
        OSProtocols.media_play_pause()
    elif action == "toggle_god_mode":
        state = bool(data.get("state", False))
        settings = load_settings()
        settings["god_mode"] = state
        save_settings(settings)

    return jsonify({"status": "success"})

import socket
import qrcode
import base64
from io import BytesIO
from flask_socketio import SocketIO, emit, join_room

socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode="threading",
    ping_timeout=120,
    ping_interval=25,
    max_http_buffer_size=10000000
)


def _safe_socketio_emit(event: str, payload, **kwargs):
    """Emit a Socket.IO event without letting transient disconnect/transport errors abort brain execution."""
    try:
        socketio.emit(event, payload, **kwargs)
    except Exception:
        pass


import os

HOST_ID_FILE = os.path.join(DATA_DIR, "host_id.txt")
PAIR_TOKEN_FILE = os.path.join(DATA_DIR, "pair_token.txt")
def get_or_create_host_id():
    env_id = os.getenv("TILUX_HOST_ID")
    if env_id:
        return env_id.strip()
    if not os.path.exists(HOST_ID_FILE):
        cand = os.path.join(BASE_DIR, "host_id.txt")
        if os.path.exists(cand):
            try:
                with open(cand, "r") as f:
                    h_id = f.read().strip()
                    if h_id:
                        return h_id
            except Exception:
                pass
    if os.path.exists(HOST_ID_FILE):
        try:
            with open(HOST_ID_FILE, "r") as f:
                h_id = f.read().strip()
                if h_id:
                    return h_id
        except Exception:
            pass
    new_id = "tilux_host_" + os.urandom(6).hex()
    try:
        with open(HOST_ID_FILE, "w") as f:
            f.write(new_id)
    except Exception as e:
        print(f"[Warning] Could not save host ID: {e}")
    return new_id

def get_or_create_pair_token():
    env_token = os.getenv("REMOTE_PAIR_TOKEN")
    if env_token:
        return env_token.strip()
    
    if not os.path.exists(PAIR_TOKEN_FILE):
        cand = os.path.join(BASE_DIR, "pair_token.txt")
        if os.path.exists(cand):
            try:
                with open(cand, "r") as f:
                    token = f.read().strip()
                    if token:
                        return token
            except Exception:
                pass
    if os.path.exists(PAIR_TOKEN_FILE):
        try:
            with open(PAIR_TOKEN_FILE, "r") as f:
                token = f.read().strip()
                if token:
                    return token
        except Exception:
            pass
            
    new_token = "tilux_pair_" + os.urandom(6).hex()
    try:
        with open(PAIR_TOKEN_FILE, "w") as f:
            f.write(new_token)
    except Exception as e:
        print(f"[Warning] Could not save pair token to file: {e}")
    return new_token

HOST_ID = get_or_create_host_id()
PAIR_TOKEN = get_or_create_pair_token()
WAKE_TOKEN = "wake_" + os.urandom(6).hex()

def get_host_info():
    return HOST_ID, PAIR_TOKEN, socket.gethostname() or "Tilux-PC", WAKE_TOKEN

@app.route("/api/host_info", methods=["GET"])
def get_host_info_api():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden: Host info is only accessible locally from this PC."}), 403
    return jsonify({
        "host_id": HOST_ID,
        "pair_token": PAIR_TOKEN,
        "wake_token": WAKE_TOKEN,
        "url": get_public_url(),
        "pc_name": socket.gethostname() or "Tilux-PC"
    })

@app.route("/api/regenerate_pair_token", methods=["POST"])
def regenerate_pair_token():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden"}), 403
    global PAIR_TOKEN
    new_token = "tilux_pair_" + os.urandom(6).hex()
    PAIR_TOKEN = new_token
    try:
        with open(PAIR_TOKEN_FILE, "w") as f:
            f.write(new_token)
    except Exception as e:
        print(f"[Warning] Could not update pair_token.txt: {e}")
    
    pub_url = get_public_url()
    try:
        from cloud_bridge import cloud_bridge
        cloud_bridge.sync_host_state(HOST_ID, PAIR_TOKEN, pub_url, wake_token=WAKE_TOKEN, local_url=get_local_url())
    except Exception:
        pass
    record_system_notice("remote", "info", "Pair Token Reset", "New Pair Token generated. Re-pair remote devices using the updated QR or token.")
    return jsonify({
        "status": "success",
        "host_id": HOST_ID,
        "pair_token": PAIR_TOKEN
    })

_VIRTUAL_IFACE_PREFIXES = (
    "lo", "docker", "veth", "br-", "virbr", "tun", "tap", "tailscale",
    "wg", "vmnet", "vboxnet", "utun", "awdl", "llw", "vethernet", "wsl"
)

def get_local_ip():
    """Return the active physical LAN IPv4 address, avoiding VPN/Docker/WSL virtual interfaces."""
    physical_ips = []
    other_ips = []
    try:
        for iface_name, addrs in psutil.net_if_addrs().items():
            lower_if = (iface_name or "").lower()
            is_virtual = any(p in lower_if for p in _VIRTUAL_IFACE_PREFIXES)
            for addr in addrs:
                if getattr(addr, "family", None) == socket.AF_INET:
                    ip = addr.address
                    if not ip or ip.startswith("127.") or ip.startswith("169.254."):
                        continue
                    if is_virtual:
                        other_ips.append(ip)
                    else:
                        physical_ips.append(ip)
        if physical_ips:
            return physical_ips[0]
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return other_ips[0] if other_ips else "127.0.0.1"

def get_local_url():
    return f"http://{get_local_ip()}:8932"

def get_public_url():
    if os.getenv("TILUX_TUNNEL_URL"):
        return os.getenv("TILUX_TUNNEL_URL")
    return get_local_url()


@app.route("/api/qr_pair", methods=["GET"])
def get_qr_pair():
    if not is_direct_localhost():
        return jsonify({"error": "Forbidden: QR pairing is only accessible locally."}), 403
    ip = get_local_ip()
    public_url = get_public_url()
    local_url = get_local_url()
    
    payload = {
        "host_id": HOST_ID,
        "token": PAIR_TOKEN,
        "url": public_url,
        "local_url": local_url,
        "pc_name": socket.gethostname() or "Tilux-PC"
    }
    
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(json.dumps(payload))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    
    buffered = BytesIO()
    img.save(buffered, format="PNG")
    qr_b64 = base64.b64encode(buffered.getvalue()).decode("utf-8")
    
    return jsonify({
        "qr_image": f"data:image/png;base64,{qr_b64}",
        "host_id": HOST_ID,
        "token": PAIR_TOKEN,
        "url": public_url,
        "local_url": local_url,
        "ip": ip
    })

connected_clients = 0
paired_sids = set()
local_ui_sids = set()
paired_sids_lock = threading.Lock()

def _is_socket_authorized(token_override=None, require_token_if_provided=True):
    if token_override is not None and str(token_override).strip() != "":
        ok = bool(PAIR_TOKEN and hmac.compare_digest(str(token_override), str(PAIR_TOKEN)))
        if ok:
            sid = getattr(request, "sid", None)
            if sid:
                with paired_sids_lock:
                    paired_sids.add(sid)
                join_room("paired_clients")
        return ok
    if require_token_if_provided and token_override is not None and isinstance(token_override, str) and token_override == "":
        # Allow already-paired sockets even if payload omitted a token unless explicitly invalid
        pass
    sid = getattr(request, "sid", None)
    if sid:
        with paired_sids_lock:
            if sid in paired_sids:
                return True
    return False

@socketio.on("connect")
def handle_connect():
    global connected_clients
    sid = getattr(request, "sid", None)
    with paired_sids_lock:
        connected_clients += 1
        if is_direct_localhost() and sid:
            paired_sids.add(sid)
            local_ui_sids.add(sid)
    if is_direct_localhost() and sid:
        join_room("paired_clients")
        join_room("local_ui")
    emit("status", {"message": "Connected to Tilux Remote Gateway"})

@socketio.on("disconnect")
def handle_disconnect():
    global connected_clients
    sid = getattr(request, "sid", None)
    with paired_sids_lock:
        connected_clients = max(0, connected_clients - 1)
        if sid:
            paired_sids.discard(sid)
            local_ui_sids.discard(sid)

@socketio.on("get_widget_state")
def handle_get_widget_state():
    if not is_direct_localhost():
        return
    emit("widget_state_update", _build_widget_state_payload())


@socketio.on("ack_wake_word")
def handle_ack_wake_word(data=None):
    if not is_direct_localhost():
        return
    global WAKE_WORD_TRIGGERED, OPEN_CHAT_PROMPT, last_ui_poll_time
    last_ui_poll_time = time.time()
    if isinstance(data, dict) and data.get("clear_open_chat"):
        OPEN_CHAT_PROMPT = ""
    else:
        WAKE_WORD_TRIGGERED = False

@socketio.on("pair_device")
def handle_pair(data):
    token = data.get("token") if isinstance(data, dict) else data
    sid = getattr(request, "sid", None)
    if token and PAIR_TOKEN and hmac.compare_digest(str(token), str(PAIR_TOKEN)):
        if sid:
            with paired_sids_lock:
                paired_sids.add(sid)
            join_room("paired_clients")
        emit("paired", {"status": "success", "pc_name": socket.gethostname(), "host_id": HOST_ID})
    else:
        if sid:
            with paired_sids_lock:
                paired_sids.discard(sid)
        emit("paired", {"status": "unauthorized"})

@socketio.on("send_prompt")
def handle_remote_prompt(data):
    if not isinstance(data, dict):
        emit("error", {"message": "Invalid payload"})
        return
    prompt_text = data.get("text", "")
    token = data.get("token")
    session_id = data.get("session_id")
    raw_attachments = data.get("attachments", [])
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return

    from usage_tracker import usage_tracker
    if not usage_tracker.can_generate():
        record_system_notice("billing", "warning", "Credit Exhausted", "Your $0.20 free trial or wallet balance is empty. Open Wallet to top up.")
        emit("error", {"message": "You've exhausted your free trial credit ($0.20) or your wallet balance is empty. Please top-up via the desktop app to continue."})
        return

    client_sid = request.sid

    edit_index = data.get("edit_index")
    if edit_index is not None and str(edit_index).strip() != "" and session_id:
        try:
            history_manager.truncate_session(session_id, int(edit_index))
        except Exception as e:
            print(f"[Remote Truncate Error] {e}")

    session_id = sync_brain_session(session_id)
    stop_audio_process()
    brain.abort_flag = False
    sid = history_manager.add_message(session_id, "User", prompt_text)

    def run_task():
        _safe_socketio_emit("agent_status", {"status": "Thinking...", "session_id": sid}, room="paired_clients")
        saved_files = []
        if raw_attachments:
            import uuid, base64, tempfile
            from werkzeug.utils import secure_filename
            temp_dir = os.path.join(tempfile.gettempdir(), "tilux_uploads")
            os.makedirs(temp_dir, exist_ok=True)
            for item in raw_attachments:
                try:
                    raw_name = item.get("name", "file.png") if isinstance(item, dict) else "file.png"
                    safe_name = secure_filename(os.path.basename(str(raw_name))) or "attachment.bin"
                    b64_str = item.get("b64", "") if isinstance(item, dict) else ""
                    if "," in b64_str:
                        b64_str = b64_str.split(",", 1)[1]
                    file_data = base64.b64decode(b64_str)
                    filepath = os.path.join(temp_dir, f"{uuid.uuid4().hex}_{safe_name}")
                    with open(filepath, "wb") as f:
                        f.write(file_data)
                    saved_files.append(filepath)
                except Exception as e:
                    print(f"[Remote Attachment Save Error] {e}")

        t_start = time.time()
        try:
            result = brain.process_input(prompt_text, attachments=saved_files, session_id=sid)
            _r_str = str(result.get("reply") or "")
            if _r_str.startswith(("Tilux AI servers", "Network Error:", "Service Authentication Notice:")):
                _lvl = "warning" if "maintenance" in _r_str.lower() else "error"
                set_ai_service_health("maintenance" if "maintenance" in _r_str.lower() else "degraded")
                record_system_notice("ai_service", _lvl, "Remote AI Notice", _r_str)
            elif not result.get("aborted"):
                set_ai_service_health("operational")
        except Exception as e:
            err_msg = format_user_facing_error(e)
            set_ai_service_health("maintenance" if "maintenance" in err_msg.lower() else "degraded")
            record_system_notice("ai_service", "error", "Remote Task Issue", err_msg)
            result = {"reply": err_msg, "events": []}

        duration = max(0.1, time.time() - t_start)
        if duration < 60:
            worked_for = f"{duration:.1f}s"
        else:
            mins = int(duration // 60)
            secs = int(duration % 60)
            worked_for = f"{mins}m {secs}s"

        reply_text = result.get("reply", "").replace("—", "-")
        result["reply"] = reply_text
        result["worked_for"] = worked_for
        if "thinking" in result and isinstance(result["thinking"], str):
            result["thinking"] = result["thinking"].replace("—", "-")

        history_manager.add_message(sid, "AI", reply_text, events=result.get("events", []), worked_for=worked_for)
        result["session_id"] = sid
        result["requested_by"] = client_sid
        _safe_socketio_emit("agent_reply", result, room="paired_clients")
        _safe_socketio_emit("history_list", history_manager.list_sessions(), room="paired_clients")

    threading.Thread(target=run_task, daemon=True).start()

@socketio.on("stop_task")
def handle_stop_remote_task(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    was_processing = brain.is_processing
    brain.abort_flag = True
    brain.is_processing = False
    brain.current_status = "Idle"
    brain.current_events = []
    brain.clear_plan()
    stop_audio_process()
    if not was_processing:
        emit("agent_reply", {"reply": "Task stopped by user.", "events": []})

@socketio.on("stop_audio")
def handle_stop_remote_audio(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    stop_audio_process()
    emit("status", {"message": "Audio stopped"})

@socketio.on("reboot_pc")
def handle_reboot_pc(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    try:
        sys_name = platform.system().lower()
        if sys_name == "windows":
            subprocess.Popen(["shutdown", "/r", "/t", "5"])
        else:
            subprocess.Popen(["shutdown", "-r", "now"])
        emit("status", {"message": "Reboot command dispatched"})
    except Exception as e:
        emit("error", {"message": f"Reboot failed: {e}"})

@socketio.on("get_history")
def handle_get_history(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    emit("history_list", history_manager.list_sessions())

@socketio.on("load_session")
def handle_load_session(data):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    sess_id = data.get("id") if isinstance(data, dict) else data
    sess = history_manager.get_session(sess_id)
    if sess:
        history_manager.current_session_id = sess_id
        brain.load_session_history(sess.get("messages", []))
        emit("session_loaded", sess)

@socketio.on("new_chat")
def handle_new_chat(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    new_id = history_manager.start_new_session()
    brain.clear_history()
    emit("new_chat_started", {"session_id": new_id})
    socketio.emit("history_list", history_manager.list_sessions(), room="paired_clients")

@socketio.on("delete_session")
def handle_delete_session(data):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    sess_id = data.get("id") if isinstance(data, dict) else data
    history_manager.delete_session(sess_id)
    socketio.emit("history_list", history_manager.list_sessions(), room="paired_clients")

@socketio.on("save_owner_name")
def handle_save_owner_name(data):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    first_name = data.get("first_name", "")
    last_name = data.get("last_name", "")
    if first_name:
        fact = f"The owner's name is {first_name} {last_name}. Do NOT call them human, you MUST always call them by their first name ({first_name})."
        from memory import save_to_memory
        save_to_memory(fact)
        print(f"[Brain] Registered Owner Name: {first_name}")

@app.route("/api/kill_audio", methods=["POST"])
def kill_audio():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    stop_audio_process()
    return jsonify({"status": "success"})

from voice import generate_audio_buffer
from flask import send_file
import io

@app.route("/api/tts", methods=["POST"])
def api_tts():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    data = request.get_json() or {}
    text = data.get("text", "")
    voice = data.get("voiceName", "en-US-AriaNeural")
    speed = data.get("speed", "+20%")
    
    if not text:
        return jsonify({"error": "No text provided"}), 400
        
    audio_bytes = generate_audio_buffer(text, voice, speed)
    if not audio_bytes:
        return jsonify({"error": "Failed to generate TTS audio"}), 500
        
    return send_file(io.BytesIO(audio_bytes), mimetype="audio/mpeg")

def on_brain_event_update(events, status, session_id=None):
    global WIDGET_STATE
    if is_voice_assistant_active:
        if status:
            WIDGET_STATE["sub_text"] = status
        cmd = getattr(brain, "current_command", "")
        if cmd:
            WIDGET_STATE["command_text"] = cmd
        th = getattr(brain, "current_thought", "")
        if th:
            WIDGET_STATE["thought_text"] = th.replace("—", "-").replace("–", "-")
        emit_widget_state()
    _safe_socketio_emit("agent_events", {"events": events, "status": status, "session_id": session_id}, room="paired_clients")


def on_brain_token_stream(text, delta, session_id=None):
    _safe_socketio_emit("agent_token", {"text": text, "delta": delta, "session_id": session_id}, room="paired_clients")


def on_brain_plan_update(steps, session_id=None):
    _safe_socketio_emit("agent_plan", {"steps": steps or [], "session_id": session_id}, room="paired_clients")


brain.on_event_update = on_brain_event_update
brain.on_token_stream = on_brain_token_stream
brain.on_plan_update = on_brain_plan_update


from cloud_bridge import cloud_bridge

from usage_tracker import usage_tracker

@app.route("/api/firebase_config", methods=["GET"])
def get_firebase_config():
    return jsonify({
        "apiKey": "AIzaSyAQ1ffdL36D8Bw3xA4fOj1boPJlqhPR4p4",
        "authDomain": "tiluxasm.firebaseapp.com",
        "databaseURL": "https://tiluxasm-default-rtdb.firebaseio.com",
        "projectId": "tiluxasm",
        "storageBucket": "tiluxasm.firebasestorage.app",
        "messagingSenderId": "686558431377",
        "appId": "1:686558431377:web:64786056989860a2039730",
        "measurementId": "G-Q7Y0B754HX"
    })

def _sanitize_otp_email_key(email: str) -> str:
    import re
    return re.sub(r'[^a-z0-9]', '_', (email or '').lower())

_PENDING_OTPS = {}
_PENDING_OTPS_LOCK = threading.Lock()
OTP_TTL_SECONDS = 600
OTP_COOLDOWN_SECONDS = 30
OTP_MAX_ATTEMPTS = 5

def _hash_otp_code(salt: str, code: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode("utf-8")).hexdigest()

@app.route("/api/auth/send_otp", methods=["POST"])
def auth_send_otp():
    if not is_direct_localhost():
        return jsonify({"success": False, "error": "Forbidden"}), 403
    try:
        data = request.json or {}
        email = data.get("email", "").strip().lower()
        purpose = data.get("purpose", "signup")
        if not email or "@" not in email:
            return jsonify({"success": False, "error": "Invalid email address."}), 400

        # 1. Forward to Proxy Server First (remote cloud serverless dispatch)
        proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
        try:
            import urllib.request
            p_req = urllib.request.Request(
                f"{proxy_url}/api/v1/auth/send_otp",
                data=json.dumps({"email": email, "purpose": purpose}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(p_req, timeout=12) as p_resp:
                p_data = json.loads(p_resp.read().decode("utf-8"))
                if p_data.get("success"):
                    p_data.pop("otp", None)
                    print(f"[Tilux OTP Server] Dispatched OTP to {email} via tilux-proxy successfully.")
                    return jsonify(p_data), 200
        except Exception as proxy_err:
            print(f"[OTP Proxy Notice] {proxy_err}, falling back to local dispatch")

        # 2. Local Fallback: Require configured SMTP credentials, store hashed OTP in memory only
        smtp_user = ((credentials.get_credential("EMAIL_USER") if credentials and hasattr(credentials, 'get_credential') else None) or os.environ.get("EMAIL_USER") or os.environ.get("SMTP_USER") or "").strip()
        smtp_pass = ((credentials.get_credential("EMAIL_PASS") if credentials and hasattr(credentials, 'get_credential') else None) or os.environ.get("EMAIL_PASS") or os.environ.get("SMTP_PASS") or "").replace(" ", "").strip()
        if not smtp_user or not smtp_pass:
            return jsonify({
                "success": False,
                "error": "Email verification service is not configured. Set EMAIL_USER and EMAIL_PASS in vault or environment."
            }), 503

        now = int(time.time())
        with _PENDING_OTPS_LOCK:
            existing = _PENDING_OTPS.get(email)
            if existing and (now - existing["created_at"]) < OTP_COOLDOWN_SECONDS:
                wait_s = OTP_COOLDOWN_SECONDS - (now - existing["created_at"])
                return jsonify({
                    "success": False,
                    "error": f"Please wait {wait_s} seconds before requesting another verification code."
                }), 429

            otp = f"{secrets.randbelow(900000) + 100000:06d}"
            salt = secrets.token_hex(16)
            _PENDING_OTPS[email] = {
                "salt": salt,
                "hash": _hash_otp_code(salt, otp),
                "purpose": purpose,
                "created_at": now,
                "expires_at": now + OTP_TTL_SECONDS,
                "attempts": 0
            }

        try:
            import smtplib
            from email.mime.text import MIMEText
            action_str = "Account Registration" if purpose == "signup" else "Sign In"
            msg = MIMEText(f"Your Tilux ASM {action_str} verification code is: {otp}. It expires in 10 minutes.")
            msg["Subject"] = f"{otp} is your Tilux ASM verification code"
            msg["From"] = f"Tilux ASM <{smtp_user}>"
            msg["To"] = email
            with smtplib.SMTP("smtp.gmail.com", 587, timeout=15) as s_server:
                s_server.starttls()
                s_server.login(smtp_user, smtp_pass)
                s_server.send_message(msg)
        except Exception as mail_e:
            with _PENDING_OTPS_LOCK:
                _PENDING_OTPS.pop(email, None)
            print(f"[OTP Mailer Error] {mail_e}")
            return jsonify({"success": False, "error": "Failed to dispatch verification email via SMTP."}), 502

        print(f"[Tilux OTP Server] Dispatched OTP to {email} ({purpose}) via local SMTP.")
        return jsonify({"success": True, "email": email})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/api/auth/verify_otp", methods=["POST"])
def auth_verify_otp():
    if not is_direct_localhost():
        return jsonify({"valid": False, "message": "Forbidden"}), 403
    try:
        data = request.json or {}
        email = data.get("email", "").strip().lower()
        entered_code = str(data.get("code", "")).strip()
        if not email or not entered_code:
            return jsonify({"valid": False, "message": "Email and verification code are required."}), 400

        # 1. Forward to Proxy Server First
        proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
        try:
            import urllib.request
            p_req = urllib.request.Request(
                f"{proxy_url}/api/v1/auth/verify_otp",
                data=json.dumps({"email": email, "code": entered_code}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(p_req, timeout=10) as p_resp:
                p_data = json.loads(p_resp.read().decode("utf-8"))
                if p_data.get("valid") is not None:
                    return jsonify(p_data), 200
        except Exception as proxy_err:
            print(f"[OTP Proxy Verify Notice] {proxy_err}")

        # 2. Local In-Memory Hash Check
        now = int(time.time())
        with _PENDING_OTPS_LOCK:
            record = _PENDING_OTPS.get(email)
            if not record:
                return jsonify({"valid": False, "message": "No verification code found or expired. Please request a new one."})
            if now > record["expires_at"]:
                _PENDING_OTPS.pop(email, None)
                return jsonify({"valid": False, "message": "Verification code has expired. Please request a new code."})
            if record["attempts"] >= OTP_MAX_ATTEMPTS:
                _PENDING_OTPS.pop(email, None)
                return jsonify({"valid": False, "message": "Too many failed verification attempts. Please request a new code."}), 429

            expected_hash = record["hash"]
            candidate_hash = _hash_otp_code(record["salt"], entered_code)
            if hmac.compare_digest(candidate_hash, expected_hash):
                _PENDING_OTPS.pop(email, None)
                return jsonify({"valid": True})

            record["attempts"] += 1
            remaining = OTP_MAX_ATTEMPTS - record["attempts"]
            if remaining <= 0:
                _PENDING_OTPS.pop(email, None)
                return jsonify({"valid": False, "message": "Too many failed verification attempts. Please request a new code."}), 429

        return jsonify({"valid": False, "message": f"Incorrect verification code ({remaining} attempts remaining)."})
    except Exception as e:
        return jsonify({"valid": False, "message": f"Verification error: {str(e)}"}), 500

@app.route("/api/billing_status", methods=["GET"])
def get_billing_status_api():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify(usage_tracker.get_summary())

import urllib.request
import urllib.parse
import uuid

@app.route("/api/payment/config", methods=["GET"])
def get_payment_config():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({
        "paystack_public_key": credentials.get_credential("PAYSTACK_PUBLIC_KEY")
    })

@app.route("/api/payment/initialize", methods=["POST"])
def initialize_payment():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        data = request.json or {}
        gateway = data.get("gateway", "paystack").lower()
        amount_usd = float(data.get("amount_usd", 0))
        email = data.get("email", "user@mail.com").strip() or "user@mail.com"
        currency = data.get("currency", "USD").upper()
        if amount_usd < 1.0:
            return jsonify({"status": "error", "message": "Minimum top-up amount is $1.00 USD."}), 400

        proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
        payload = {
            "gateway": gateway,
            "amount_usd": round(amount_usd, 2),
            "email": email,
            "currency": currency
        }
        req = urllib.request.Request(
            f"{proxy_url}/api/v1/payment/initialize",
            data=json.dumps(payload).encode('utf-8'),
            headers={"Content-Type": "application/json"},
            method="POST"
        )

        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                res_json = json.loads(resp.read().decode('utf-8'))
                return jsonify(res_json), resp.status
        except urllib.error.HTTPError as ex:
            return jsonify(json.loads(ex.read().decode('utf-8'))), ex.code
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/payment/verify", methods=["POST"])
def verify_payment():
    if not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    try:
        data = request.json or {}
        gateway = data.get("gateway", "paystack").lower()
        reference = str(data.get("reference", "")).strip()

        if not reference:
            return jsonify({"status": "error", "message": "Missing payment reference"}), 400

        verified = False
        verified_amount_usd = 0.0

        if gateway == "paystack":
            sec_key = credentials.get_credential("PAYSTACK_SECRET_KEY") if credentials and hasattr(credentials, "get_credential") else None
            if sec_key:
                try:
                    p_req = urllib.request.Request(
                        f"https://api.paystack.co/transaction/verify/{urllib.parse.quote(reference)}",
                        headers={"Authorization": f"Bearer {sec_key}"}
                    )
                    with urllib.request.urlopen(p_req, timeout=10) as p_resp:
                        p_data = json.loads(p_resp.read().decode("utf-8"))
                        tx_data = p_data.get("data", {}) if isinstance(p_data, dict) else {}
                        if p_data.get("status") and tx_data.get("status") == "success":
                            p_curr = str(tx_data.get("currency", "USD")).upper()
                            p_amt = float(tx_data.get("amount", 0)) / 100.0
                            if p_curr == "USD" and p_amt > 0:
                                verified_amount_usd = round(p_amt, 2)
                                verified = True
                            elif p_curr == "NGN" and p_amt > 0:
                                verified_amount_usd = round(p_amt / 1500.0, 2)
                                verified = verified_amount_usd > 0
                except Exception as p_err:
                    print(f"[Direct Paystack Verify Notice] {p_err}")

        if not verified:
            proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
            req = urllib.request.Request(
                f"{proxy_url}/api/v1/payment/verify",
                data=json.dumps({"gateway": gateway, "reference": reference}).encode('utf-8'),
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    res_json = json.loads(resp.read().decode('utf-8'))
                    if res_json.get("status") == "success":
                        proxy_amt = (
                            res_json.get("amount_usd")
                            or (res_json.get("data") or {}).get("amount_usd")
                        )
                        if proxy_amt is not None and float(proxy_amt) > 0:
                            verified_amount_usd = round(float(proxy_amt), 2)
                            verified = True
                        else:
                            print("[Payment Verify] Proxy reported success without authoritative amount_usd.")
            except urllib.error.HTTPError:
                pass

        if verified and verified_amount_usd > 0:
            summary = usage_tracker.add_funds(verified_amount_usd, gateway, reference)
            record_system_notice("billing", "info", "Wallet Credited", f"Payment verified: +${verified_amount_usd:.2f} USD added to your balance.")
            try:
                receipt_email = data.get("email") or getattr(usage_tracker, "user_id", "") or ""
                if receipt_email and "@" in str(receipt_email):
                    proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
                    r_req = urllib.request.Request(
                        f"{proxy_url}/api/v1/payment/send_receipt",
                        data=json.dumps({
                            "email": receipt_email,
                            "status": "successful",
                            "amount_usd": verified_amount_usd,
                            "currency": "USD",
                            "reference": reference,
                            "gateway": gateway
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST"
                    )
                    urllib.request.urlopen(r_req, timeout=5)
            except Exception as r_err:
                print(f"[Payment Receipt Notice] {r_err}")

            return jsonify({"status": "success", "message": f"Payment verified. ${verified_amount_usd:.2f} USD added.", "billing": summary})
        else:
            return jsonify({"status": "pending", "message": "Transaction unverified or pending."}), 400

    except Exception as e:
        return jsonify({"status": "error", "message": f"Verification failed: {str(e)}"}), 500

@app.route("/api/payment/callback", methods=["GET"])
def payment_callback():
    gateway = html.escape(request.args.get("gateway", "paystack").capitalize())
    reference = html.escape(request.args.get("reference", ""))
    ref_line = f"<p>Reference: <code>{reference}</code></p>" if reference else ""

    html_doc = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Payment Callback - Tilux ASM</title>
        <style>
            body {{ font-family: 'Inter', sans-serif; background: #09090b; color: #fff; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0; }}
            .card {{ background: #18181b; border: 1px solid rgba(168,85,247,0.3); border-radius: 16px; padding: 40px; text-align: center; max-width: 400px; box-shadow: 0 10px 30px rgba(0,0,0,0.8); }}
            .icon {{ font-size: 50px; color: #10b981; margin-bottom: 20px; }}
            h1 {{ font-size: 24px; margin-bottom: 10px; color: #a855f7; }}
            p {{ font-size: 14px; color: #a1a1aa; margin-bottom: 20px; }}
            .btn {{ background: linear-gradient(135deg, #a855f7, #6366f1); color: #fff; border: none; padding: 12px 24px; border-radius: 8px; font-weight: 600; cursor: pointer; text-decoration: none; display: inline-block; }}
        </style>
    </head>
    <body>
        <div class="card">
            <div class="icon">&#10003;</div>
            <h1>Checkout Complete</h1>
            <p>Your {gateway} checkout finished. Tilux ASM verifies transactions securely before crediting your wallet.</p>
            {ref_line}
            <button class="btn" onclick="window.close()">Close Window</button>
        </div>
    </body>
    </html>
    """
    return Response(html_doc, mimetype="text/html")

@socketio.on("get_billing_status")
def handle_get_billing_status(data=None):
    token = data.get("token") if isinstance(data, dict) else None
    if not _is_socket_authorized(token):
        emit("error", {"message": "Unauthorized remote device"})
        return
    emit("token_usage_update", usage_tracker.get_summary())


import collections as _collections

def _detect_app_version() -> str:
    env_v = (os.getenv("TILUX_APP_VERSION") or "").strip()
    if env_v:
        return env_v.lstrip("v")
    for pkg_cand in (
        os.path.join(BASE_DIR, "tilux-client", "package.json"),
        os.path.join(os.path.dirname(BASE_DIR), "package.json"),
    ):
        if os.path.exists(pkg_cand):
            try:
                with open(pkg_cand, "r", encoding="utf-8") as f:
                    ver = str(json.load(f).get("version") or "").strip()
                    if ver:
                        return ver.lstrip("v")
            except Exception:
                pass
    return "1.1.0"

APP_VERSION = _detect_app_version()
_NOTICES_LOCK = threading.Lock()
_SYSTEM_NOTICES = _collections.deque(maxlen=40)
_AI_SERVICE_HEALTH = "operational"
_UNREAD_NOTICE_COUNT = 0
_UPDATE_CACHE = {"checked_at": 0.0, "data": None}


def _parse_semver(ver_str: str) -> tuple:
    import re as _re
    parts = [int(x) for x in _re.findall(r"\d+", str(ver_str or ""))[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def set_ai_service_health(state: str):
    global _AI_SERVICE_HEALTH
    new_state = state or "operational"
    with _NOTICES_LOCK:
        prev_state = _AI_SERVICE_HEALTH
        _AI_SERVICE_HEALTH = new_state
    if prev_state != "operational" and new_state == "operational":
        record_system_notice("ai_service", "info", "AI Service Restored", "Connection to Tilux AI servers is back to normal.")


def record_system_notice(category: str, level: str, title: str, message: str = ""):
    """Record a non-blocking notice/error for the in-app Settings Updates & Notices panel."""
    global _UNREAD_NOTICE_COUNT
    now_ts = time.time()
    clean_title = str(title or "Notice")[:120]
    clean_msg = str(message or "").replace("—", "-").replace("–", "-")[:500]
    with _NOTICES_LOCK:
        # Avoid spamming identical consecutive notices within 5 minutes
        if _SYSTEM_NOTICES:
            latest = _SYSTEM_NOTICES[0]
            if (
                latest.get("category") == category
                and latest.get("title") == clean_title
                and latest.get("message") == clean_msg
                and (now_ts - float(latest.get("ts") or 0)) < 300
            ):
                return
        _SYSTEM_NOTICES.appendleft({
            "id": f"n_{int(now_ts * 1000)}",
            "category": category,
            "level": level,
            "title": clean_title,
            "message": clean_msg,
            "ts": now_ts,
            "time_label": time.strftime("%b %d, %H:%M", time.localtime(now_ts)),
        })
        _UNREAD_NOTICE_COUNT += 1
    try:
        socketio.emit("system_notices_update", _build_notices_summary(fetch_remote=False), room="local_ui")
    except Exception:
        pass


def _select_asset_url_for_os(assets: list, release_html_url: str) -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    is_arm = mach in ("arm64", "aarch64")
    names_urls = [(str(a.get("name") or "").lower(), a.get("browser_download_url") or "") for a in (assets or [])]

    def _find(*needles):
        for n, u in names_urls:
            if u and all(nd in n for nd in needles):
                return u
        return ""

    if sys_name == "windows":
        return _find(".exe") or release_html_url
    if sys_name == "darwin":
        if is_arm:
            return _find("arm64", ".dmg") or _find(".dmg") or release_html_url
        return _find("x64", ".dmg") or _find(".dmg") or release_html_url
    if is_arm:
        return _find("arm64", ".appimage") or _find(".appimage") or _find(".deb") or release_html_url
    return _find(".appimage") or _find("amd64", ".deb") or _find(".deb") or release_html_url


def check_latest_release(force: bool = False) -> dict:
    """Fetch latest GitHub Release metadata (cached 15 minutes) at zero infrastructure cost."""
    now_ts = time.time()
    with _NOTICES_LOCK:
        cached = _UPDATE_CACHE["data"]
        if not force and cached and (now_ts - _UPDATE_CACHE["checked_at"]) < 900:
            return dict(cached)

    repo = os.getenv("TILUX_GITHUB_REPO", "Tilux01/TiluxASM").strip()
    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    fallback = {
        "current_version": APP_VERSION,
        "latest_version": APP_VERSION,
        "has_update": False,
        "release_notes": "",
        "download_url": f"https://github.com/{repo}/releases/latest",
        "published_at": "",
        "status": "offline" if not force else "check_failed",
    }
    try:
        import urllib.request
        req = urllib.request.Request(
            api_url,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Tilux-ASM-Updater"}
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tag = str(data.get("tag_name") or "").strip().lstrip("v") or APP_VERSION
        rel_url = data.get("html_url") or f"https://github.com/{repo}/releases/latest"
        dl_url = _select_asset_url_for_os(data.get("assets") or [], rel_url)
        has_upd = _parse_semver(tag) > _parse_semver(APP_VERSION)
        result = {
            "current_version": APP_VERSION,
            "latest_version": tag,
            "has_update": has_upd,
            "release_notes": str(data.get("body") or "").strip()[:1000],
            "download_url": dl_url,
            "published_at": str(data.get("published_at") or ""),
            "status": "ok",
        }
        with _NOTICES_LOCK:
            _UPDATE_CACHE["checked_at"] = now_ts
            _UPDATE_CACHE["data"] = result
        return dict(result)
    except Exception:
        if cached:
            return dict(cached)
        return fallback


_VERSION_GATE_TTL = 60
_VERSION_GATE_CACHE = {"checked_at": 0.0, "data": None}


def check_version_gate(force: bool = False) -> dict:
    """Read the admin kill switch from RTDB. Fail-open: any error means not blocked."""
    import re as _re
    now_ts = time.time()
    with _NOTICES_LOCK:
        cached = _VERSION_GATE_CACHE["data"]
        if not force and cached and (now_ts - _VERSION_GATE_CACHE["checked_at"]) < _VERSION_GATE_TTL:
            return dict(cached)
    base = os.getenv("TILUX_VERSIONS_URL", "https://tiluxasm-default-rtdb.firebaseio.com/app_versions.json").strip()
    result = {
        "blocked": False,
        "current_version": APP_VERSION,
        "min_supported": "",
        "message": "",
        "status": "offline",
    }
    try:
        import urllib.request
        import urllib.parse
        url = base
        try:
            with open(USER_PERSONAL_FILE) as _pf:
                token = str((json.load(_pf) or {}).get("idToken") or "").strip()
        except Exception:
            token = ""
        if token:
            url = base + ("&" if "?" in base else "?") + "auth=" + urllib.parse.quote(token)
        req = urllib.request.Request(url, headers={"User-Agent": "Tilux-ASM-VersionGate"})
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            data = json.loads(resp.read().decode("utf-8")) or {}
        policy = data.get("policy") or {}
        releases = data.get("releases") or {}
        min_supported = str(policy.get("min_supported") or "").strip().lstrip("v")
        enforce = bool(policy.get("enforce_min"))
        message = str(policy.get("message") or "").strip()
        key = "v" + _re.sub(r"[^0-9A-Za-z]+", "-", str(APP_VERSION)).strip("-")
        rec = releases.get(key) or {}
        if not isinstance(rec, dict):
            rec = {}
        blocked = bool(rec.get("blocked"))
        if not blocked and enforce and min_supported:
            try:
                blocked = _parse_semver(APP_VERSION) < _parse_semver(min_supported)
            except Exception:
                blocked = False
        if blocked and not message:
            message = str(rec.get("message") or "").strip()
        if blocked and not message:
            message = "This build of Tilux ASM is retired. Download the latest version to continue."
        result = {
            "blocked": blocked,
            "current_version": APP_VERSION,
            "min_supported": min_supported,
            "message": message if blocked else "",
            "status": "ok",
        }
    except Exception:
        if cached:
            return dict(cached)
        return result
    with _NOTICES_LOCK:
        _VERSION_GATE_CACHE["checked_at"] = now_ts
        _VERSION_GATE_CACHE["data"] = result
    return dict(result)


def _build_notices_summary(fetch_remote: bool = False, force_remote: bool = False) -> dict:
    pub_url = get_public_url()
    ww_engine = getattr(wake_word, "wake_engine", None)
    ww_err = getattr(wake_word, "_IMPORT_ERROR", None)
    if ww_err:
        ww_state = f"unavailable ({ww_err})"
    elif ww_engine and getattr(ww_engine, "is_running", False):
        ww_state = "paused" if getattr(ww_engine, "is_paused", False) else "listening"
    else:
        ww_state = "stopped"

    try:
        b_sum = usage_tracker.get_summary()
        if b_sum.get("is_free_trial") and 0 < float(b_sum.get("trial_remaining_usd", 1.0)) <= 0.05 and float(b_sum.get("wallet_balance_usd", 0.0)) <= 0:
            record_system_notice(
                "billing", "warning", "Low Trial Credit",
                f"Only ${float(b_sum.get('trial_remaining_usd', 0.0)):.2f} remaining in your free trial. Open Wallet to top up before interruption."
            )
    except Exception:
        pass

    upd = check_latest_release(force=force_remote) if (fetch_remote or force_remote) else (_UPDATE_CACHE["data"] or {
        "current_version": APP_VERSION,
        "latest_version": APP_VERSION,
        "has_update": False,
        "release_notes": "",
        "download_url": f"https://github.com/{os.getenv('TILUX_GITHUB_REPO', 'Tilux01/TiluxASM')}/releases/latest",
        "published_at": "",
        "status": "idle",
    })

    with _NOTICES_LOCK:
        notices_list = [dict(n) for n in _SYSTEM_NOTICES]
        unread = _UNREAD_NOTICE_COUNT
        ai_state = _AI_SERVICE_HEALTH

    has_error = ai_state != "operational" or bool(ww_err) or any(n.get("level") in ("error", "warning") for n in notices_list)
    return {
        "version": APP_VERSION,
        "os": platform.system(),
        "arch": platform.machine(),
        "unread_count": unread,
        "has_alert": bool(upd.get("has_update") or has_error or unread > 0),
        "update_info": upd,
        "version_gate": check_version_gate(force=force_remote),
        "health": {
            "ai_service": ai_state,
            "wake_word": ww_state,
            "tunnel_connected": bool(pub_url and pub_url.startswith("https://")),
            "tunnel_url": pub_url if (pub_url and pub_url.startswith("https://")) else "",
            "local_url": get_local_url(),
        },
        "notices": notices_list,
    }


@app.route("/api/version_gate", methods=["GET"])
def get_version_gate_api():
    if not is_direct_localhost() and not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify(check_version_gate(force=request.args.get("force") == "1"))


@app.route("/api/system_notices", methods=["GET"])
def get_system_notices_api():
    if not is_direct_localhost() and not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    force = request.args.get("force") == "1"
    return jsonify(_build_notices_summary(fetch_remote=True, force_remote=force))


@app.route("/api/system_notices/clear", methods=["POST"])
def clear_system_notices_api():
    global _UNREAD_NOTICE_COUNT
    if not is_direct_localhost() and not verify_request_auth():
        return jsonify({"error": "Unauthorized"}), 401
    payload = request.get_json(silent=True) or {}
    action = payload.get("action", "clear")
    with _NOTICES_LOCK:
        _UNREAD_NOTICE_COUNT = 0
        if action != "mark_read":
            _SYSTEM_NOTICES.clear()
    try:
        socketio.emit("system_notices_update", _build_notices_summary(fetch_remote=False), room="local_ui")
    except Exception:
        pass
    return jsonify({"status": "ok", "summary": _build_notices_summary(fetch_remote=False)})


if getattr(wake_word, "_IMPORT_ERROR", None):
    record_system_notice("voice", "warning", "Wake Word Audio Unavailable", str(getattr(wake_word, "_IMPORT_ERROR")))

from tunnel_manager import tunnel_manager

if __name__ == "__main__":
    try:
        from autostart import enable_autostart
        enable_autostart()
    except Exception:
        pass
        
    try:
        from mac_permissions import request_mac_permissions
        request_mac_permissions()
    except Exception:
        pass

    if platform.system() == "Windows":
        try:
            _py_bin = sys.executable
            _cf_bin = os.path.join(_current_dir, "cloudflared.exe")
            subprocess.run(
                ["netsh", "advfirewall", "firewall", "add", "rule", "name=Tilux Python", "dir=in", "action=allow", f"program={_py_bin}", "enable=yes"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
            )
            if os.path.exists(_cf_bin):
                subprocess.run(
                    ["netsh", "advfirewall", "firewall", "add", "rule", "name=Tilux Cloudflared", "dir=in", "action=allow", f"program={_cf_bin}", "enable=yes"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
                )
        except Exception:
            pass

    try:
        psutil.cpu_percent(interval=0.1)
    except Exception:
        pass
    usage_tracker.socketio = socketio
    # Sync wallet balance from Cloud state on startup in case of mobile top-up or local wipe
    threading.Thread(target=usage_tracker.sync_from_cloud, args=(HOST_ID,), daemon=True).start()
    tunnel_manager.start_tunnel(get_host_info, get_local_url_func=get_local_url)
    cloud_bridge.start_heartbeat_loop(get_public_url, get_host_info, get_local_url_func=get_local_url)
    
    settings = load_settings()
    cloud_bridge.sync_settings(HOST_ID, settings)
    
    
    # Ensure port 8932 is free or exit cleanly if another healthy instance already owns it
    import socket, time
    port_bound_ready = False
    for attempt in range(5):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as test_sock:
                test_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                test_sock.bind(("0.0.0.0", 8932))
            port_bound_ready = True
            break
        except OSError:
            if attempt < 4:
                print(f"[Server] Port 8932 is waiting to clear... (attempt {attempt+1}/5)", flush=True)
                time.sleep(1.0)

    if not port_bound_ready:
        print("[Server] Port 8932 is already served by an active Tilux instance. Exiting duplicate process.", flush=True)
        sys.exit(0)

    print(f"Tilux UI Server & Gateway starting for Host [{HOST_ID}] at http://0.0.0.0:8932", flush=True)
    socketio.run(app, host="0.0.0.0", port=8932, debug=False, use_reloader=False, allow_unsafe_werkzeug=True)
