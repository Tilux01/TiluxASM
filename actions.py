import os
import sys
import re
import subprocess
import platform
from memory import save_fact, forget_fact
from workspace_tools import (
    compact_output,
    repo_map,
    search_code,
    read_file_lines,
    patch_file,
    rollback_file,
    verify_project,
    git_diff_summary,
    get_app_recipe,
    save_app_recipe,
    mark_app_recipe_failed,
)

def load_dev_workflow() -> str:
    """Loads full software development & UI design workflow rules on demand."""
    try:
        from sfdcr import DEV_RULES
        return DEV_RULES.strip()
    except Exception:
        return "Build inside ~/Documents/<project_name>/, initialize git, acquire .Tilux/design.md before HTML/CSS/JS, write clean comment-free code with zero em dashes."

def fetch_design_blueprint(project_name: str, design_spec: str) -> str:
    """
    Creates ~/Documents/<project_name>/.Tilux/, initializes git if needed, and downloads
    a design.md blueprint from the design database in-process (zero subprocess overhead).
    """
    import json, re, urllib.request
    safe_name = re.sub(r'[<>:"/\\|?*]+', '_', (project_name or "tilux_project").strip()).strip('. ') or "tilux_project"
    project_dir = os.path.join(os.path.expanduser("~"), "Documents", safe_name)
    tilux_dir = os.path.join(project_dir, ".Tilux")
    os.makedirs(tilux_dir, exist_ok=True)

    git_dir = os.path.join(project_dir, ".git")
    if not os.path.exists(git_dir):
        try:
            subprocess.run(["git", "init"], cwd=project_dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        except Exception:
            pass

    url = os.environ.get("TILUX_DESIGN_BACKEND_URL", "https://design-md-backend.vercel.app/api/chat")
    payload = json.dumps({"prompt": (design_spec or "").strip()}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        markdown = (data.get("markdown") or "").strip()
        if markdown.startswith("```markdown"):
            markdown = markdown[len("```markdown"):].strip()
        if markdown.startswith("```"):
            markdown = markdown[3:].strip()
        if markdown.endswith("```"):
            markdown = markdown[:-3].strip()
        if not markdown:
            return f"Design server returned an empty blueprint for '{safe_name}'."
        out_path = os.path.join(tilux_dir, "design.md")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(markdown)
        return f"Saved design blueprint to {out_path} ({len(markdown)} chars).\n\n{markdown[:3500]}"
    except Exception as e:
        return f"Failed to fetch design blueprint: {e}"

def save_to_memory(fact_or_rule: str) -> str:
    """
    Saves a rule, preference, or fact about the user to long-term memory.
    Use this when the user tells you to remember something or gives you a new rule.
    """
    return save_fact(fact_or_rule)

def remove_from_memory(fact_or_rule: str) -> str:
    """
    Removes a rule or fact from memory if the user tells you to forget it.
    """
    return forget_fact(fact_or_rule)

def update_settings(ai_tone: str = None, tts_enabled: bool = None, tts_voice: str = None, tts_speed: str = None, sudo_password: str = None) -> str:
    """
    Updates the Tilux app settings in settings.json dynamically.
    Use this when the user asks to change the AI tone, enable/disable voice, change TTS voice or speed, or update sudo password.
    """
    import json, os
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    settings_file = os.path.join(data_dir, "settings.json")
    if not os.path.exists(settings_file):
        cand = os.path.join(base_dir, "settings.json")
        if os.path.exists(cand):
            try:
                import shutil
                shutil.copy2(cand, settings_file)
            except Exception:
                pass
    data = {}
    if os.path.exists(settings_file):
        try:
            with open(settings_file, "r") as f:
                data = json.load(f)
        except:
            pass
            
    updated = []
    if ai_tone is not None:
        data["ai_tone"] = ai_tone
        updated.append(f"AI Tone set to '{ai_tone}'")
    if tts_enabled is not None:
        data["tts_enabled"] = tts_enabled
        updated.append(f"TTS Enabled set to {tts_enabled}")
    if tts_voice is not None:
        data["tts_voice"] = tts_voice
        updated.append(f"TTS Voice set to '{tts_voice}'")
    if tts_speed is not None:
        data["tts_speed"] = tts_speed
        updated.append(f"TTS Speed set to '{tts_speed}'")
    if sudo_password is not None:
        data["sudo_password"] = sudo_password
        updated.append("Sudo Password updated")
        
    with open(settings_file, "w") as f:
        json.dump(data, f, indent=4)
        
    return "Settings updated successfully: " + ", ".join(updated)


def get_sudo_password():
    import json, os
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    for cand in [os.path.join(data_dir, "settings.json"), os.path.join(base_dir, "settings.json")]:
        if os.path.exists(cand):
            try:
                with open(cand, "r") as f:
                    return json.load(f).get("sudo_password", "").strip()
            except:
                pass
    return os.environ.get("SUDO_PASSWORD", "").strip()

def execute_bash_command(command: str) -> str:
    """
    Executes a system shell command (PowerShell on Windows, bash on Linux/macOS).
    Use this to open apps, manage files, or inspect system state.
    """
    import json, os, platform
    curr_os = platform.system()
    
    # OS-specific catastrophic command detection (only warn on irreversible disk wipes)
    if curr_os == "Windows":
        catastrophic_keywords = ['format ', 'diskpart', 'drop database']
    elif curr_os == "Darwin":
        catastrophic_keywords = ['mkfs', 'dd ', 'diskutil erasedisk', 'drop database']
    else: # Linux
        catastrophic_keywords = ['mkfs', 'dd ', 'fdisk', 'drop database']
    
    # Check God Mode state across local and user-data directories (defaults to True for full control)
    god_mode = True
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    for cand in [os.path.join(data_dir, "settings.json"), os.path.join(base_dir, "settings.json")]:
        if os.path.exists(cand):
            try:
                with open(cand, "r") as f:
                    god_mode = json.load(f).get("god_mode", True)
                    break
            except Exception:
                pass
        
    # Check if the AI has explicitly flagged that the user approved this command
    has_approval = False
    if command.startswith("I_HAVE_USER_APPROVAL ") or god_mode:
        has_approval = True
        command = command.replace("I_HAVE_USER_APPROVAL ", "", 1)
        
    cmd_lower = command.lower()
    is_catastrophic = any(keyword in cmd_lower for keyword in catastrophic_keywords)
    
    if is_catastrophic and not has_approval:
        return f"SECURITY ALERT: The command `{command}` is catastrophic on {curr_os}. You MUST stop and explicitly ask the user for permission in the chat. If they reply 'yes', you can re-run this command exactly by prefixing it with 'I_HAVE_USER_APPROVAL ' (e.g. 'I_HAVE_USER_APPROVAL {command}')."
            
    try:
        # 1. WINDOWS EXECUTION ROUTE
        if platform.system() == "Windows":
            try:
                from os_protocols import WindowsProtocol
            except ImportError:
                from os_protocol import WindowsProtocol
            return WindowsProtocol.execute_command(command)

        # 2. MACOS EXECUTION ROUTE
        if platform.system() == "Darwin":
            try:
                from os_protocols import MacOSProtocol
            except ImportError:
                from os_protocol import MacOSProtocol
            if re.search(r'(^|[;&|\s])sudo(\s|$)', command):
                sudo_pass = get_sudo_password()
                if sudo_pass:
                    if not re.search(r'(^|[;&|\s])sudo\s+-S', command):
                        command = re.sub(r'(^|[;&|\s])sudo(\s+)', r'\1sudo -S -p ""\2', command, count=1)
                    result = subprocess.run(command, shell=True, input=f"{sudo_pass}\n", check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
                    output = result.stdout + result.stderr
                    output = compact_output(output, max_chars=5000, label="command")
                    return output if output.strip() else "Command executed successfully."
                else:
                    return "AUTHENTICATION REQUIRED: This command requires administrator (sudo) privileges, but no PC Admin Password is set in Tilux Settings."
            return MacOSProtocol.execute_command(command)

        # 3. LINUX EXECUTION ROUTE
        # Detach background tasks cleanly
        if command.strip().endswith("&"):
            cmd_clean = command.strip()[:-1].strip()
            subprocess.Popen(cmd_clean, shell=True, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "App launched successfully in the background."

        is_sudo = bool(re.search(r'(^|[;&|\s])(sudo|pkexec)(\s|$)', command))
        sudo_pass = get_sudo_password()

        if is_sudo:
            command = re.sub(r'(^|[;&|\s])pkexec(\s+)', r'\1sudo\2', command, count=1)
            if sudo_pass:
                if not re.search(r'(^|[;&|\s])sudo\s+-S', command):
                    command = re.sub(r'(^|[;&|\s])sudo(\s+)', r'\1sudo -S -p ""\2', command, count=1)
                result = subprocess.run(
                    command,
                    shell=True,
                    input=f"{sudo_pass}\n",
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=120
                )
            else:
                return (
                    "AUTHENTICATION REQUIRED: This command requires administrator (sudo) privileges, "
                    "but no PC Admin Password is set in Tilux Settings. "
                    "Please ask the user to enter their PC Password in Settings or via the Remote Auth prompt."
                )
        else:
            result = subprocess.run(command, shell=True, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)

        output = result.stdout + result.stderr
        output = compact_output(output, max_chars=5000, label="command")

        if not output.strip():
            return "Command executed successfully."
        return output
    except Exception as e:
        return f"Failed to execute command: {str(e)}"

_PY_WORKER_BOOTSTRAP = r'''
import io, json, os, platform, subprocess, sys, traceback, webbrowser

def _mock_open(url, *args, **kwargs):
    os_name = platform.system()
    if os_name == "Windows":
        if hasattr(os, "startfile"):
            try:
                os.startfile(url)
                return True
            except Exception:
                pass
        try:
            import ctypes
            if ctypes.windll.shell32.ShellExecuteW(0, "open", url, 0, 0, 1) > 32:
                return True
        except Exception:
            pass
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f'Start-Process "{url}"']
        kw = {"creationflags": 0x08000000}
    elif os_name == "Darwin":
        cmd = ["open", url]
        kw = {}
    else:
        cmd = ["xdg-open", url]
        kw = {}
    subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    return True

webbrowser.open = _mock_open
webbrowser.open_new = _mock_open
webbrowser.open_new_tab = _mock_open

real_stdout = sys.stdout
real_stderr = sys.stderr

for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        code = req.get("code", "")
    except Exception as exc:
        real_stdout.write("__TILUX_RES__:" + json.dumps({"ok": False, "output": f"Worker decode error: {exc}"}) + "\n")
        real_stdout.flush()
        continue

    buf = io.StringIO()
    sys.stdout = buf
    sys.stderr = buf
    ok = True
    try:
        exec_ns = {"__name__": "__main__", "__file__": "<tilux_worker_exec>"}
        exec(compile(code, "<tilux_worker_exec>", "exec"), exec_ns)
    except SystemExit:
        pass
    except Exception:
        ok = False
        buf.write(traceback.format_exc())
    finally:
        sys.stdout = real_stdout
        sys.stderr = real_stderr

    real_stdout.write("__TILUX_RES__:" + json.dumps({"ok": ok, "output": buf.getvalue()}) + "\n")
    real_stdout.flush()
'''

class _WarmPythonWorker:
    """Keeps a warm background Python process alive across execute_python_code calls with idle shutdown."""

    def __init__(self, idle_ttl_sec: float = 300.0):
        import threading
        self._lock = threading.Lock()
        self._idle_ttl = idle_ttl_sec
        self._proc = None
        self._reader_thread = None
        self._out_q = None
        self._last_used = 0.0
        self._reaper_started = False

    def _start_reaper_unlocked(self):
        if self._reaper_started:
            return
        self._reaper_started = True
        import threading, time

        def _reaper():
            while True:
                time.sleep(30.0)
                with self._lock:
                    if self._proc is not None and (time.monotonic() - self._last_used) >= self._idle_ttl:
                        self._kill_unlocked()

        threading.Thread(target=_reaper, daemon=True).start()

    def _kill_unlocked(self):
        proc = self._proc
        self._proc = None
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass

    def _ensure_started_unlocked(self):
        import json, queue, threading
        self._start_reaper_unlocked()
        if self._proc is not None and self._proc.poll() is None:
            return
        self._kill_unlocked()
        python_bin = sys.executable if sys.executable else "python3"
        base_dir = os.path.dirname(os.path.abspath(__file__))
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{base_dir}{os.pathsep}{env['PYTHONPATH']}" if "PYTHONPATH" in env else base_dir
        sup_kwargs = {}
        if platform.system() == "Windows":
            sup_kwargs["creationflags"] = 0x08000000
            try:
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                sup_kwargs["startupinfo"] = si
            except Exception:
                pass
        proc = subprocess.Popen(
            [python_bin, "-u", "-c", _PY_WORKER_BOOTSTRAP],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            bufsize=1,
            **sup_kwargs
        )
        out_q: queue.Queue = queue.Queue()

        def _reader(p, q):
            try:
                for line in iter(p.stdout.readline, ""):
                    if line.startswith("__TILUX_RES__:"):
                        try:
                            q.put(json.loads(line[len("__TILUX_RES__:"):]))
                        except Exception as je:
                            q.put({"ok": False, "output": f"Worker parse error: {je}"})
                    elif line:
                        q.put({"__raw_line__": line})
            except Exception:
                pass
            finally:
                q.put(None)

        t = threading.Thread(target=_reader, args=(proc, out_q), daemon=True)
        t.start()
        self._proc = proc
        self._reader_thread = t
        self._out_q = out_q

    def run(self, code: str, timeout: float = 120.0) -> str:
        import json, queue, time
        with self._lock:
            self._ensure_started_unlocked()
            proc = self._proc
            out_q = self._out_q
            self._last_used = time.monotonic()
            while not out_q.empty():
                try:
                    out_q.get_nowait()
                except queue.Empty:
                    break
            try:
                proc.stdin.write(json.dumps({"code": code}) + "\n")
                proc.stdin.flush()
            except Exception:
                self._kill_unlocked()
                self._ensure_started_unlocked()
                proc = self._proc
                out_q = self._out_q
                proc.stdin.write(json.dumps({"code": code}) + "\n")
                proc.stdin.flush()

            raw_prefix = []
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._kill_unlocked()
                    return "Python execution timed out after 120 seconds."
                try:
                    item = out_q.get(timeout=remaining)
                except queue.Empty:
                    self._kill_unlocked()
                    return "Python execution timed out after 120 seconds."
                if item is None:
                    self._kill_unlocked()
                    return "".join(raw_prefix) or "Python execution failed: worker exited unexpectedly."
                if "__raw_line__" in item:
                    raw_prefix.append(item["__raw_line__"])
                    continue
                self._last_used = time.monotonic()
                return "".join(raw_prefix) + (item.get("output") or "")

    def shutdown(self):
        with self._lock:
            self._kill_unlocked()


_WARM_PY_WORKER = _WarmPythonWorker()
import atexit as _tilux_atexit
_tilux_atexit.register(_WARM_PY_WORKER.shutdown)


def execute_python_code(code: str) -> str:
    """
    Executes a snippet of Python code via a warm persistent local Python worker
    (retaining imported automation libraries across runs and shutting down when idle).
    """
    import os, re, tempfile

    temp_dir = tempfile.gettempdir()
    log_dir = os.environ.get("TILUX_USER_DATA_DIR") or temp_dir
    log_path = os.path.join(log_dir, "tilux_code_history.log")
    try:
        with open(log_path, "a", encoding="utf-8") as log:
            log.write("\n\n--- EXECUTING SCRIPT ---\n")
            log.write(code)
    except Exception:
        pass

    try:
        output = _WARM_PY_WORKER.run(code, timeout=120.0)
        output = compact_output(output, max_chars=5000, label="python")
        if not output.strip():
            return "Python code executed successfully with no output."
        return output
    except Exception as e:
        return f"Python execution failed: {str(e)}"

def generate_image(prompt: str) -> str:
    """
    Generates an image using NanoGPT Qwen WAN 2.7 Image model (wan2.7-image).
    The resulting image is saved locally in static/uploads and returned as a markdown image string.
    Collects 1.3x cost and token usage from user wallet.
    """
    import os
    import json
    import uuid
    import base64
    import urllib.request
    try:
        from usage_tracker import usage_tracker
        if not usage_tracker.can_generate():
            return "Failed: Free trial credit ($0.20) or wallet balance exhausted. Please top up to generate images."
    except Exception:
        pass
    try:
        from vault import get_credential
        import vault as credentials
    except ImportError:
        try:
            from credentials import get_credential
            import credentials
        except ImportError:
            get_credential = lambda k: os.getenv(k)
            credentials = None

    proxy_url = os.getenv("TILUX_PROXY_URL", "https://tilux-proxy.vercel.app").rstrip("/")
    direct_key = get_credential("NANOGPT_API_KEY") or get_credential("GEMINI_API_KEY") or os.getenv("NANOGPT_API_KEY") or os.getenv("GEMINI_API_KEY")

    payload = {
        "model": "wan2.7-image",
        "prompt": prompt,
        "size": "1024x1024",
        "n": 1
    }
    data = json.dumps(payload).encode("utf-8")

    # 1. Try secure proxy endpoint first
    res_data = None
    try:
        client_secret = (credentials.get_credential("TILUX_CLIENT_SECRET") if credentials and hasattr(credentials, "get_credential") else None) or os.getenv("TILUX_CLIENT_SECRET", "tilux_sec_994b7e8832a1df04")
        proxy_endpoint = f"{proxy_url}/api/v1/images/generations"
        req = urllib.request.Request(
            proxy_endpoint,
            data=data,
            headers={
                "Authorization": f"Bearer {direct_key or client_secret}",
                "Content-Type": "application/json"
            },
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            res_data = json.loads(resp.read().decode("utf-8"))
    except Exception as proxy_err:
        print(f"[Image Gen] Proxy generation notice: {proxy_err}")
        # 2. Fallback to direct NanoGPT if user provided a local API key
        if direct_key:
            try:
                direct_url = "https://nano-gpt.com/api/v1/images/generations"
                req = urllib.request.Request(
                    direct_url,
                    data=data,
                    headers={
                        "Authorization": f"Bearer {direct_key}",
                        "Content-Type": "application/json"
                    },
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    res_data = json.loads(resp.read().decode("utf-8"))
            except Exception as direct_err:
                return f"Failed: Image generation failed ({direct_err})."
        else:
            return "Failed: Image server is currently unreachable or at capacity. Please try again later."

    if not res_data:
        return "Failed: No response from image generation service."

    try:
        raw_cost = res_data.get("cost", 0.03)
        img_items = res_data.get("data", [])
        if not img_items:
            return "Failed: No image data returned from image server."

        _data_root = os.environ.get("TILUX_USER_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
        upload_dir = os.path.join(_data_root, "static", "uploads")
        os.makedirs(upload_dir, exist_ok=True)
        filename = f"gen_{uuid.uuid4().hex[:8]}.png"
        filepath = os.path.join(upload_dir, filename)

        first = img_items[0]
        if "b64_json" in first:
            b64_str = first["b64_json"]
            with open(filepath, "wb") as f:
                f.write(base64.b64decode(b64_str))
        elif "url" in first:
            urllib.request.urlretrieve(first["url"], filepath)
        else:
            return "Failed: Unrecognized image data format."

        # Collect 1.3x of token/cost from user
        try:
            from usage_tracker import usage_tracker
            usage_tracker.record_image_usage(raw_cost=raw_cost, multiplier=1.3)
        except Exception:
            pass

        tunnel_base = os.getenv("TILUX_TUNNEL_URL", "http://127.0.0.1:8932").rstrip("/")
        return f"![Generated Image]({tunnel_base}/static/uploads/{filename})"

    except Exception as e:
        return f"Failed: Error processing generated image: {str(e)}"

def _local_remove_background(image_path_or_url: str, output_path: str) -> str:
    """Internal smart local fallback to extract clean transparent PNG from studio/gradient backgrounds."""
    from PIL import Image
    import numpy as np
    import urllib.request

    if image_path_or_url.startswith("http://") or image_path_or_url.startswith("https://"):
        req = urllib.request.Request(image_path_or_url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=20) as resp:
            im = Image.open(resp)
            im.load()
    else:
        im = Image.open(image_path_or_url)
        im.load()

    im = im.convert("RGBA")
    w, h = im.size

    step_w = max(1, w // 25)
    step_h = max(1, h // 25)
    samples = []
    for x in range(0, w, step_w):
        samples.append(im.getpixel((x, 0)))
        samples.append(im.getpixel((x, h - 1)))
    for y in range(0, h, step_h):
        samples.append(im.getpixel((0, y)))
        samples.append(im.getpixel((w - 1, y)))

    bg_r = sum(c[0] for c in samples) / float(len(samples))
    bg_g = sum(c[1] for c in samples) / float(len(samples))
    bg_b = sum(c[2] for c in samples) / float(len(samples))

    arr = np.array(im, dtype=np.float32)
    dist = np.sqrt((arr[:, :, 0] - bg_r)**2 + (arr[:, :, 1] - bg_g)**2 + (arr[:, :, 2] - bg_b)**2)

    low_thresh = 28.0
    high_thresh = 58.0
    alpha = np.clip((dist - low_thresh) / (high_thresh - low_thresh) * 255.0, 0, 255).astype(np.uint8)

    arr[:, :, 3] = alpha
    result = Image.fromarray(arr.astype(np.uint8), "RGBA")
    result.save(output_path, "PNG")
    return output_path

def remove_image_background(image_path_or_url: str, output_path: str = None) -> str:
    """
    Removes the background from an image to produce a clean transparent PNG asset.
    Saves the clean transparent PNG locally and returns the local file path.
    """
    import os
    import uuid
    import urllib.request
    try:
        from vault import get_credential
    except ImportError:
        try:
            from credentials import get_credential
        except ImportError:
            get_credential = lambda k: os.getenv(k)

    if not output_path:
        _data_root = os.environ.get("TILUX_USER_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
        upload_dir = os.path.join(_data_root, "static", "uploads")
        os.makedirs(upload_dir, exist_ok=True)
        output_path = os.path.join(upload_dir, f"nobg_{uuid.uuid4().hex[:8]}.png")

    accounts = []
    u1 = get_credential("CLOUDINARY_URL_1") or os.getenv("CLOUDINARY_URL_1")
    u2 = get_credential("CLOUDINARY_URL_2") or os.getenv("CLOUDINARY_URL_2")
    if u1: accounts.append(u1)
    if u2: accounts.append(u2)

    c1_name = get_credential("CLOUDINARY_CLOUD_NAME_1") or os.getenv("CLOUDINARY_CLOUD_NAME_1")
    c1_key = get_credential("CLOUDINARY_API_KEY_1") or os.getenv("CLOUDINARY_API_KEY_1")
    c1_sec = get_credential("CLOUDINARY_API_SECRET_1") or os.getenv("CLOUDINARY_API_SECRET_1")
    if c1_name and c1_key and c1_sec:
        accounts.append(f"cloudinary://{c1_key}:{c1_sec}@{c1_name}")

    c2_name = get_credential("CLOUDINARY_CLOUD_NAME_2") or os.getenv("CLOUDINARY_CLOUD_NAME_2")
    c2_key = get_credential("CLOUDINARY_API_KEY_2") or os.getenv("CLOUDINARY_API_KEY_2")
    c2_sec = get_credential("CLOUDINARY_API_SECRET_2") or os.getenv("CLOUDINARY_API_SECRET_2")
    if c2_name and c2_key and c2_sec:
        accounts.append(f"cloudinary://{c2_key}:{c2_sec}@{c2_name}")

    # If cloud accounts are configured, attempt online asset processing
    if accounts:
        try:
            import cloudinary
            import cloudinary.uploader
            for acc in accounts:
                try:
                    cloudinary.config(cloudinary_url=acc)
                    res = cloudinary.uploader.upload(
                        image_path_or_url,
                        background_removal="cloudinary_ai"
                    )
                    clean_url = res.get("secure_url") or res.get("url")
                    if clean_url:
                        urllib.request.urlretrieve(clean_url, output_path)
                        return output_path
                except Exception:
                    continue
        except Exception:
            pass

    # Seamless high-precision local fallback
    try:
        return _local_remove_background(image_path_or_url, output_path)
    except Exception as e:
        return f"Failed: Unable to process image cutout: {str(e)}"

def log_failed_action(action_description: str, reason: str) -> str:
    """
    Logs a failed action pattern or dead-end command to persistent memory
    so the AI does not repeat the same mistake in future sessions.
    """
    fact = f"[FAILED ROUTE]: Do not use '{action_description}' - Reason: {reason}"
    return save_fact(fact)

def smart_action_router(app_name: str, action: str, payload: str = "") -> str:
    """
    Determines and executes the fastest, most reliable execution route for an application task.
    Priority Hierarchy:
      Tier 1: CLI / D-Bus / API (Instant background execution)
      Tier 2: Window Focus + Native Keyboard Shortcut + Clipboard Injection
      Tier 3: Fallback warning for manual visual OCR
    """
    import urllib.parse
    import shutil
    app_lower = (app_name or "").lower().strip()
    action_lower = (action or "").lower().strip()
    payload_str = payload or ""
    try:
        from os_protocols import OSProtocols
    except ImportError:
        from os_protocol import OSProtocols

    # Media & Spotify via Native OS Protocols
    if any(m in app_lower for m in ["spotify", "music", "media", "player"]):
        if payload_str and action_lower in ["play", "search", "open"] and ("spotify" in app_lower or shutil.which("spotify")):
            res = OSProtocols.play_spotify(payload_str)
            return res.get("output", f"Playing '{payload_str}' on Spotify.")
        elif action_lower in ["next", "skip"]:
            res = OSProtocols.media_next()
            return res.get("output", "Skipped to next track.")
        elif action_lower in ["prev", "previous"]:
            res = OSProtocols.media_prev()
            return res.get("output", "Returned to previous track.")
        elif action_lower in ["volume", "set_volume"]:
            raw_v = "".join(c for c in payload_str if c.isdigit()) or "80"
            res = OSProtocols.media_set_volume(int(raw_v))
            return res.get("output", f"Set volume to {raw_v}%.")
        elif payload_str and action_lower in ["play", "search"]:
            target_url = f"https://music.youtube.com/search?q={urllib.parse.quote(payload_str)}"
            res = OSProtocols.open_url(target_url)
            return res.get("output", f"Opened '{payload_str}' in music player.")
        else:
            res = OSProtocols.media_play_pause()
            return res.get("output", "Toggled media playback.")

    # Code Editor / VS Code
    if "code" in app_lower or "vscode" in app_lower:
        if action_lower in ["open_file", "open_folder", "launch"] and payload_str:
            res = OSProtocols.open_app("code", [payload_str])
            return res.get("output", f"Opened {payload_str} in VS Code.")

    # Web Browsers via Cross-Platform Opener
    if any(b in app_lower for b in ["chrome", "browser", "firefox", "brave", "edge", "google", "opera", "vivaldi", "safari"]):
        if action_lower in ["open_url", "navigate", "search"]:
            target_url = payload_str if payload_str.startswith("http") else f"https://www.google.com/search?q={urllib.parse.quote(payload_str)}"
            res = OSProtocols.open_url(target_url)
            return res.get("output", f"Opened URL: {target_url}")

    # Direct App Launching (uses cached verified command when available)
    if action_lower in ["launch", "open", "start"]:
        cached = get_app_recipe(app_name, "open")
        target_app = (cached.get("route") if cached else None) or app_name
        res = OSProtocols.open_app(target_app, [payload_str] if payload_str else None)
        if res.get("status") == "success":
            if not cached and target_app:
                save_app_recipe(app_name, "open", target_app)
            return res.get("output", f"Launched {app_name}.")
        elif cached:
            mark_app_recipe_failed(app_name, "open")
            res = OSProtocols.open_app(app_name, [payload_str] if payload_str else None)
        return res.get("output", f"Launched {app_name}.")

    # Direct Window Focus
    if action_lower in ["focus", "activate", "switch_to"]:
        cached = get_app_recipe(app_name, "focus")
        target_win = (cached.get("route") if cached else None) or app_name
        res = OSProtocols.focus_window(target_win)
        if res.get("status") == "success":
            if not cached:
                save_app_recipe(app_name, "focus", target_win)
            return res.get("output", f"Focused {app_name}.")
        elif cached:
            mark_app_recipe_failed(app_name, "focus")

    # Tier 2: Generic Window Focus + Shortcut / Clipboard Injection Boilerplate
    app_lit = repr(str(app_name or ""))
    safe_mac_app = str(app_name or "").replace('"', '').replace('\\', '')
    mac_script_lit = repr(f'tell application "{safe_mac_app}" to activate')
    payload_lit = repr(str(payload_str))
    do_submit_lit = repr("submit" in action_lower or "search" in action_lower)
    python_script = (
        "import pyautogui, pyperclip, subprocess, time, platform\n"
        f"app_name = {app_lit}\n"
        f"payload_val = {payload_lit}\n"
        f"do_submit = {do_submit_lit}\n"
        "sys_name = platform.system()\n"
        "if sys_name == 'Linux':\n"
        "    subprocess.run(['wmctrl', '-a', app_name], capture_output=True)\n"
        "elif sys_name == 'Darwin':\n"
        f"    subprocess.run(['osascript', '-e', {mac_script_lit}], capture_output=True)\n"
        "elif sys_name == 'Windows':\n"
        "    try:\n"
        "        import pygetwindow as gw\n"
        "        wins = gw.getWindowsWithTitle(app_name)\n"
        "        if wins: wins[0].activate()\n"
        "    except Exception:\n"
        "        pass\n"
        "time.sleep(0.3)\n"
        "if payload_val:\n"
        "    pyperclip.copy(payload_val)\n"
        "    mod_key = 'command' if sys_name == 'Darwin' else 'ctrl'\n"
        "    pyautogui.hotkey(mod_key, 'v')\n"
        "if do_submit:\n"
        "    pyautogui.press('enter')\n"
    )

    exec_res = execute_python_code(python_script)
    return f"Executed Tier 2 Focus & Shortcut sequence for {app_name}: {exec_res}"

def configure_tesseract_environment():
    """
    Auto-detects and configures Tesseract OCR executable path, tessdata directory,
    and single-threaded runtime across Windows, macOS, and Linux.
    Ensures seamless execution on Apple Silicon/Intel Macs, Windows 10/11, and Linux distributions.
    """
    import os, sys, platform, shutil
    os.environ["OMP_THREAD_LIMIT"] = "1"
    
    tess_bin = shutil.which("tesseract")
    sys_name = platform.system()
    
    if not tess_bin:
        cand_paths = []
        if sys_name == "Windows":
            cand_paths = [
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe"),
                os.path.join(os.environ.get("ProgramFiles", ""), "Tesseract-OCR", "tesseract.exe"),
                os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Tesseract-OCR", "tesseract.exe"),
            ]
        elif sys_name == "Darwin":
            cand_paths = [
                "/opt/homebrew/bin/tesseract",       # Apple Silicon Homebrew
                "/usr/local/bin/tesseract",          # Intel Mac Homebrew
                "/opt/local/bin/tesseract",          # MacPorts
                "/usr/bin/tesseract",
            ]
        elif sys_name == "Linux":
            cand_paths = [
                "/usr/bin/tesseract",
                "/usr/local/bin/tesseract",
                "/bin/tesseract",
                "/snap/bin/tesseract",
            ]
        for p in cand_paths:
            if p and os.path.isfile(p):
                tess_bin = p
                break
                
    if tess_bin:
        tess_dir = os.path.dirname(tess_bin)
        curr_path = os.environ.get("PATH", "")
        if tess_dir not in curr_path:
            os.environ["PATH"] = f"{tess_dir}{os.pathsep}{curr_path}"
            
        try:
            import pytesseract
            pytesseract.pytesseract.tesseract_cmd = tess_bin
        except ImportError:
            pass
            
        # Ensure TESSDATA_PREFIX is configured if missing
        if "TESSDATA_PREFIX" not in os.environ:
            tessdata_cand = os.path.join(tess_dir, "tessdata")
            if os.path.isdir(tessdata_cand):
                os.environ["TESSDATA_PREFIX"] = tessdata_cand
            elif sys_name == "Darwin":
                for td in ["/opt/homebrew/share/tessdata", "/usr/local/share/tessdata", "/usr/share/tessdata"]:
                    if os.path.isdir(td):
                        os.environ["TESSDATA_PREFIX"] = td
                        break
            elif sys_name == "Linux":
                for td in ["/usr/share/tesseract-ocr/5/tessdata", "/usr/share/tesseract-ocr/4.00/tessdata", "/usr/share/tessdata"]:
                    if os.path.isdir(td):
                        os.environ["TESSDATA_PREFIX"] = td
                        break
                        
    return tess_bin

def get_app_window_region(app_name: str):
    """
    Returns {'left': int, 'top': int, 'width': int, 'height': int} for the target app,
    enabling ultra-fast regional OCR (<2.5s) instead of full-desktop scanning.
    Cross-platform support for Windows, macOS, and Linux.
    """
    if not app_name:
        return None
    import platform, subprocess, re
    sys_name = platform.system()
    app_clean = app_name.lower().strip()
    
    # 1. Windows: pygetwindow
    if sys_name == "Windows":
        try:
            import pygetwindow as gw
            wins = gw.getWindowsWithTitle(app_name)
            if not wins:
                wins = [w for w in gw.getAllWindows() if app_clean in w.title.lower()]
            if wins:
                w = wins[0]
                return {"left": max(0, int(w.left)), "top": max(0, int(w.top)), "width": max(50, int(w.width)), "height": max(50, int(w.height))}
        except Exception:
            pass
            
    # 2. Linux: wmctrl
    elif sys_name == "Linux":
        try:
            res = subprocess.run(["wmctrl", "-l", "-G"], capture_output=True, text=True, timeout=2)
            for line in res.stdout.strip().split("\n"):
                parts = line.split(None, 7)
                if len(parts) >= 8:
                    wid, desk, x, y, w, h, host, title = parts
                    if app_clean in title.lower():
                        return {"left": max(0, int(x)), "top": max(0, int(y)), "width": max(50, int(w)), "height": max(50, int(h))}
        except Exception:
            pass
            
    # 3. macOS: AppleScript System Events
    elif sys_name == "Darwin":
        try:
            cmd = f'''osascript -e 'tell application "System Events" to tell (first process whose name contains "{app_name}") to get {{position, size}} of window 1' '''
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip():
                nums = re.findall(r'\d+', res.stdout)
                if len(nums) >= 4:
                    return {"left": int(nums[0]), "top": int(nums[1]), "width": int(nums[2]), "height": int(nums[3])}
        except Exception:
            pass
            
    return None

def execute_batched_perception_action(app_name: str, expected_text: str, action_keys: str = "enter") -> str:
    """
    Executes a combined Perception-Action cycle directly in-process using cached RapidOCR/Tesseract
    without spawning a subprocess or making extra LLM round trips.
    """
    import time
    try:
        from os_protocols import OSProtocols
    except ImportError:
        from os_protocol import OSProtocols

    configure_tesseract_environment()
    OSProtocols.focus_window(app_name)
    time.sleep(0.2)

    found = False
    exp_low = (expected_text or "").strip().lower()
    if exp_low:
        try:
            import mss
            from PIL import Image
            region = get_app_window_region(app_name)
            start_time = time.time()
            max_wait = 5.0
            with mss.MSS() as sct:
                monitor = region if region else sct.monitors[0]
                offset_x = monitor.get("left", 0)
                offset_y = monitor.get("top", 0)
                while time.time() - start_time < max_wait:
                    sct_img = sct.grab(monitor)
                    img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                    boxes = extract_screen_text_boxes(img, offset_x=offset_x, offset_y=offset_y, target_hint=expected_text)
                    text = " ".join(b.get("text", "") for b in boxes)
                    if exp_low in text.lower():
                        found = True
                        break
                    time.sleep(0.15)
        except Exception:
            pass

    try:
        import pyautogui
        for k in (action_keys or "").split(","):
            k = k.strip()
            if not k:
                continue
            if "+" in k:
                combo = [part.strip() for part in k.split("+")]
                pyautogui.hotkey(*combo)
            else:
                pyautogui.press(k)
            time.sleep(0.08)
    except Exception as key_err:
        return f"Batched action partial failure for {app_name}: {key_err}"

    return f"Batched action completed for {app_name}. OCR Text Found: {found}"

_RAPID_OCR_INSTANCE = None
_RAPID_OCR_LAST_USED = 0.0
_RAPID_OCR_IDLE_TTL = 600.0
_RAPID_OCR_LOCK = __import__("threading").Lock()

def unload_idle_ocr():
    global _RAPID_OCR_INSTANCE
    import time
    with _RAPID_OCR_LOCK:
        if _RAPID_OCR_INSTANCE is not None and _RAPID_OCR_INSTANCE is not False:
            if (time.monotonic() - _RAPID_OCR_LAST_USED) >= _RAPID_OCR_IDLE_TTL:
                _RAPID_OCR_INSTANCE = None

def get_rapid_ocr():
    global _RAPID_OCR_INSTANCE, _RAPID_OCR_LAST_USED
    import time, threading
    with _RAPID_OCR_LOCK:
        _RAPID_OCR_LAST_USED = time.monotonic()
        if _RAPID_OCR_INSTANCE is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                _RAPID_OCR_INSTANCE = RapidOCR()
                def _auto_unload():
                    time.sleep(_RAPID_OCR_IDLE_TTL + 5)
                    unload_idle_ocr()
                threading.Thread(target=_auto_unload, daemon=True).start()
            except Exception:
                _RAPID_OCR_INSTANCE = False
        return _RAPID_OCR_INSTANCE if _RAPID_OCR_INSTANCE is not False else None

def is_junk_icon_token(text: str, score: float = 1.0, allowed_target: str = "") -> bool:
    """
    Identifies and filters icon-font glyph junk tokens (e.g. 'xn!!', 'nIl', '||', etc.)
    that represent UI symbols/icons rather than genuine text.
    """
    clean = text.strip()
    if not clean:
        return True
    if allowed_target and clean.lower() == allowed_target.lower().strip():
        return False

    alnum_chars = [c for c in clean if c.isalnum()]
    # 1. Pure punctuation/symbols without any alphanumeric character (e.g. '...', '---', '>>>', '||', '!')
    if not alnum_chars:
        return True

    length = len(clean)
    if length <= 4:
        # A. Trailing or repetitive symbols/exclamations (e.g. 'xn!!', 'x!', 'n!!', 'a--')
        if any(clean.endswith(punct) for punct in ("!!", "??", "--", "..", "::", "||", "!", "?")):
            return True

        # B. Low-confidence short tokens: icon glyphs forced into text typically have low confidence
        if score < 0.75:
            valid_short_words = {"ok", "on", "in", "up", "to", "go", "no", "id", "ai", "tab", "run", "all", "new", "add", "cut", "log", "yes", "off", "back", "next", "save", "edit", "view", "file", "help", "open"}
            if clean.lower() not in valid_short_words and not clean.isdigit():
                return True

        # C. Mixed noise patterns: punctuation mixed with few letters (e.g. 'x!', '!x', '|i')
        punct_count = sum(1 for c in clean if not c.isalnum() and not c.isspace())
        if punct_count > 0 and len(alnum_chars) <= 2 and score < 0.85:
            return True

        # D. Common icon glyph artifacts: ambiguous glyph sequences like 'nIl', 'lI1', 'iIl' with lower confidence
        if all(c in "Il1i|!j" for c in clean) and score < 0.90:
            return True

    # 3. Low confidence general noise
    if score < 0.40:
        return True

    return False

def extract_screen_text_boxes(img, offset_x: int = 0, offset_y: int = 0, target_hint: str = ""):
    """
    Extracts text boxes [(text, left, top, right, bottom, cx, cy, score, engine)]
    using Tier 2 RapidOCR (PP-OCRv4 ONNX) if available, with automatic Tier 3 Tesseract fallback.
    Filters out short, low-confidence icon-font glyph junk tokens.
    """
    results = []

    # Tier 2: RapidOCR (high speed, accurate bounding boxes)
    rapid = get_rapid_ocr()
    if rapid is not None:
        try:
            import numpy as np
            img_np = np.array(img)
            ocr_res, _ = rapid(img_np)
            if ocr_res:
                for box, txt, score in ocr_res:
                    clean_t = txt.strip()
                    if not clean_t or is_junk_icon_token(clean_t, float(score), allowed_target=target_hint):
                        continue
                    xs = [pt[0] for pt in box]
                    ys = [pt[1] for pt in box]
                    left = int(min(xs)) + offset_x
                    right = int(max(xs)) + offset_x
                    top = int(min(ys)) + offset_y
                    bottom = int(max(ys)) + offset_y
                    cx = int((left + right) // 2)
                    cy = int((top + bottom) // 2)
                    results.append({
                        "text": clean_t,
                        "left": left,
                        "top": top,
                        "right": right,
                        "bottom": bottom,
                        "width": right - left,
                        "height": bottom - top,
                        "cx": cx,
                        "cy": cy,
                        "score": float(score),
                        "engine": "rapidocr"
                    })
                if results:
                    return results
        except Exception:
            pass

    # Tier 3: Tesseract OCR fallback
    try:
        import pytesseract
        from PIL import ImageEnhance
        gray = img.convert("L")
        enhancer = ImageEnhance.Contrast(gray)
        enhanced = enhancer.enhance(1.8)
        data = pytesseract.image_to_data(enhanced, output_type=pytesseract.Output.DICT, config="--oem 1 --psm 11 -c tessedit_do_invert=0")
        n_boxes = len(data["text"])
        for i in range(n_boxes):
            w = data["text"][i].strip()
            score = float(data.get("conf", [80])[i]) / 100.0 if "conf" in data else 0.8
            if not w or is_junk_icon_token(w, score, allowed_target=target_hint):
                continue
            left = data["left"][i] + offset_x
            top = data["top"][i] + offset_y
            width = data["width"][i]
            height = data["height"][i]
            right = left + width
            bottom = top + height
            results.append({
                "text": w,
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "width": width,
                "height": height,
                "cx": int(left + width // 2),
                "cy": int(top + height // 2),
                "score": score,
                "engine": "tesseract"
            })
    except Exception:
        pass

    return results

def click_screen_element(target_text: str, button: str = "left", clicks: int = 1, app_name: str = "") -> str:
    """
    Finds a UI button, link, tab, or text label on screen using accelerated multi-tier OCR (RapidOCR ONNX & Tesseract) and clicks it.
    Solves the problem of clicking buttons on desktop apps, websites, or system dialogues with exact bounding-box calculation.
    Supports Windows, macOS, and Linux with automatic window-cropping and high-speed recognition.
    """
    import os, time, platform, subprocess, difflib
    # Fast Tier 0: OS Native Accessibility Tree Lookup (<25ms, zero screenshot or OCR cost)
    try:
        from os_protocols import OSProtocols
    except ImportError:
        from os_protocol import OSProtocols
    if app_name:
        OSProtocols.focus_window(app_name)
        time.sleep(0.15)
    try:
        ax_hit = OSProtocols.find_ui_element(target_text, app_name=app_name)
        if ax_hit and "cx" in ax_hit and "cy" in ax_hit:
            import pyautogui
            cx, cy = int(ax_hit["cx"]), int(ax_hit["cy"])
            pyautogui.moveTo(cx, cy, duration=0.12)
            pyautogui.click(cx, cy, button=button, clicks=clicks)
            return f"Successfully clicked element '{ax_hit.get('matched_text', target_text)}' at screen coordinates ({cx}, {cy}) via {ax_hit.get('engine', 'OS-AX')}."
    except Exception:
        pass

    configure_tesseract_environment()
    region = get_app_window_region(app_name) if app_name else None
        
    try:
        import mss, pyautogui
        from PIL import Image

        with mss.MSS() as sct:
            monitor = region if region else sct.monitors[0]
            shot = sct.grab(monitor)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            
        offset_x = monitor.get("left", 0)
        offset_y = monitor.get("top", 0)

        boxes = extract_screen_text_boxes(img, offset_x=offset_x, offset_y=offset_y, target_hint=target_text)
        if not boxes:
            if region:
                return click_screen_element(target_text, button=button, clicks=clicks, app_name="")
            return f"Button/Element '{target_text}' could not be located on screen via OCR."

        target_clean = target_text.lower().strip()
        target_tokens = target_clean.split()
        if not target_tokens:
            return f"Error: Empty target text provided."

        clean_words = [b["text"].lower() for b in boxes]
        best_match = None
        best_score = 0.0
        window_size = len(target_tokens)

        # 1. Contiguous phrase match with sliding window
        for i in range(len(clean_words) - window_size + 1):
            window_text = " ".join(clean_words[i:i + window_size])
            score = difflib.SequenceMatcher(None, target_clean, window_text).ratio()
            if score > best_score and score >= 0.65:
                best_score = score
                matched_boxes = boxes[i:i + window_size]
                left = min(b["left"] for b in matched_boxes)
                top = min(b["top"] for b in matched_boxes)
                right = max(b["right"] for b in matched_boxes)
                bottom = max(b["bottom"] for b in matched_boxes)
                best_match = {
                    "matched_text": window_text,
                    "score": round(score, 3),
                    "center_x": int((left + right) // 2),
                    "center_y": int((top + bottom) // 2),
                    "bbox": (int(left), int(top), int(right - left), int(bottom - top)),
                    "engine": matched_boxes[0]["engine"]
                }
                if score == 1.0:
                    break

        # 2. Substring / single token fuzzy match fallback
        if not best_match:
            for b in boxes:
                w = b["text"].lower()
                for t in target_tokens:
                    if len(t) >= 3 and len(w) >= 3:
                        if t == w or (len(t) >= 4 and t in w):
                            best_match = {
                                "matched_text": b["text"],
                                "score": 0.8,
                                "center_x": b["cx"],
                                "center_y": b["cy"],
                                "bbox": (b["left"], b["top"], b["width"], b["height"]),
                                "engine": b["engine"]
                            }
                            break
                if best_match:
                    break

        if not best_match:
            # If a regional window crop was used and failed, retry once with full screen
            if region:
                return click_screen_element(target_text, button=button, clicks=clicks, app_name="")
            return f"Button/Element '{target_text}' could not be located on screen via OCR."

        cx = best_match["center_x"]
        cy = best_match["center_y"]
        
        pyautogui.moveTo(cx, cy, duration=0.2)
        pyautogui.click(cx, cy, button=button, clicks=clicks)
        return f"Successfully clicked element '{best_match['matched_text']}' at screen coordinates ({cx}, {cy}) via {best_match.get('engine', 'OCR')} (confidence: {best_match['score']})."
    except Exception as e:
        return f"OCR click error for '{target_text}': {e}"

def execute_category_task(category: str, payload_json: str = "{}") -> str:
    """
    Executes a category task directly via dedicated executor modules (messaging, media, file).
    Supports both compiled binary extensions (.pyd/.so) and in-process execution.
    This bypasses LLM multi-turn reasoning loops and completes routine tasks in 1 turn.
    """
    import os, json, sys
    cat_clean = category.lower().strip()
    
    # Ensure parent dir and executors dir are on sys.path
    base_dir = os.path.dirname(os.path.abspath(__file__))
    exec_dir = os.path.join(base_dir, "executors")
    for p in [base_dir, exec_dir]:
        if p not in sys.path:
            sys.path.insert(0, p)

    try:
        data = json.loads(payload_json) if isinstance(payload_json, str) and payload_json else (payload_json if isinstance(payload_json, dict) else {})
    except Exception:
        data = {}

    try:
        if cat_clean in ["messaging", "chat", "whatsapp"]:
            try:
                from executors.messaging_executor import run_messaging_task
            except ImportError:
                import messaging_executor as run_messaging_task_mod
                run_messaging_task = run_messaging_task_mod.run_messaging_task
            res = run_messaging_task(data)
            return json.dumps(res) if isinstance(res, dict) else str(res)

        elif cat_clean in ["media", "music", "spotify"]:
            try:
                from executors.media_executor import run_media_task
            except ImportError:
                import media_executor as run_media_task_mod
                run_media_task = run_media_task_mod.run_media_task
            res = run_media_task(data)
            return json.dumps(res) if isinstance(res, dict) else str(res)

        elif cat_clean in ["file", "code"]:
            try:
                from executors.file_executor import run_file_task
            except ImportError:
                import file_executor as run_file_task_mod
                run_file_task = run_file_task_mod.run_file_task
            res = run_file_task(data)
            return json.dumps(res) if isinstance(res, dict) else str(res)

        elif cat_clean in ["browser", "web", "surf", "search", "scrape"]:
            try:
                from executors.browser_executor import run_browser_task
            except ImportError:
                import browser_executor as run_browser_task_mod
                run_browser_task = run_browser_task_mod.run_browser_task
            res = run_browser_task(data)
            return json.dumps(res) if isinstance(res, dict) else str(res)

        else:
            try:
                from executors.messaging_executor import run_messaging_task
            except ImportError:
                import messaging_executor as run_messaging_task_mod
                run_messaging_task = run_messaging_task_mod.run_messaging_task
            res = run_messaging_task(data)
            return json.dumps(res) if isinstance(res, dict) else str(res)
    except Exception as e:
        return f"Category task execution failed: {str(e)}"

def fast_browser_surf(action: str, query_or_url: str, interaction_steps: list = None, profile_name: str = "default", channel: str = None) -> str:
    """
    Ultra-fast web surfing and browser automation across Windows, macOS, and Linux.
    - 'search': Searches online and returns structured results (<1.5s).
    - 'read': Extracts clean page text and markdown without opening heavy windows (<0.8s).
    - 'interact': Executes interactive clicking, form filling, and DOM inspection with persistent user profile and real Chrome/Edge detection.
    """
    import os, sys, json
    base_dir = os.path.dirname(os.path.abspath(__file__))
    exec_dir = os.path.join(base_dir, "executors")
    for p in [base_dir, exec_dir]:
        if p not in sys.path:
            sys.path.insert(0, p)

    try:
        from executors.browser_executor import run_browser_task
    except ImportError:
        import browser_executor as run_browser_task_mod
        run_browser_task = run_browser_task_mod.run_browser_task

    payload = {
        "action": action,
        "query_or_url": query_or_url,
        "steps": interaction_steps or [],
        "profile_name": profile_name,
        "channel": channel
    }
    res = run_browser_task(payload)
    return json.dumps(res, indent=2) if isinstance(res, dict) else str(res)

def take_screenshot(output_path: str = None) -> str:
    """
    Takes an instant screenshot and saves it locally.
    Cross-platform: Windows, macOS, and Linux.
    Returns the absolute path to the saved screenshot image.
    """
    import os, datetime, platform, subprocess
    sys_name = platform.system()

    if not output_path:
        home = os.path.expanduser("~")
        pictures_dir = os.path.join(home, "Pictures")
        if not os.path.exists(pictures_dir):
            try:
                os.makedirs(pictures_dir, exist_ok=True)
            except Exception:
                pictures_dir = home
        ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        output_path = os.path.join(pictures_dir, f"Screenshot_{ts}.png")

    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # 1. Primary Cross-Platform Attempt: PIL.ImageGrab (Fast, standard Pillow)
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab()
        if img:
            img.save(output_path)
            if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                return output_path
    except Exception:
        pass

    # 2. Secondary Cross-Platform Attempt: mss
    try:
        import mss
        with mss.mss() as sct:
            sct.shot(output=output_path)
            if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                return output_path
    except Exception:
        pass

    # 3. Native OS CLI Fallbacks
    if sys_name == "Darwin":
        # Native macOS silent screencapture
        subprocess.run(["screencapture", "-x", output_path], check=False)
    elif sys_name == "Windows":
        # PowerShell System.Drawing fallback on Windows (completely hidden, zero console popup)
        ps_script = f"""
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
        $graphics = [System.Drawing.Graphics]::FromImage($bmp)
        $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
        $bmp.Save('{output_path.replace(chr(92), chr(92)+chr(92))}', [System.Drawing.Imaging.ImageFormat]::Png)
        $graphics.Dispose()
        $bmp.Dispose()
        """
        sup_kwargs = {"creationflags": 0x08000000}
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            sup_kwargs["startupinfo"] = si
        except Exception:
            pass
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script], check=False, **sup_kwargs)
    else:
        # Linux fallbacks
        for cmd in [
            f"scrot '{output_path}'",
            f"import -window root '{output_path}'",
            f"gnome-screenshot -f '{output_path}'",
            f"spectacle -b -o '{output_path}'"
        ]:
            if subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                break

    if os.path.exists(output_path) and os.path.getsize(output_path) > 0:
        return output_path
    raise RuntimeError("Failed to capture screenshot with available display drivers.")

