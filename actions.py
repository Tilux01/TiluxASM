import os
import sys
import subprocess
import platform
from memory import save_fact, forget_fact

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
            if "sudo " in command or command.startswith("sudo"):
                sudo_pass = get_sudo_password()
                if sudo_pass:
                    if not command.startswith("sudo -S"):
                        if "sudo " in command:
                            cmd_parts = command.split("sudo ", 1)
                            command = f"{cmd_parts[0]}sudo -S -p '' {cmd_parts[1]}"
                        else:
                            command = f"sudo -S -p '' {command}"
                    result = subprocess.run(command, shell=True, input=f"{sudo_pass}\n", check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
                    output = result.stdout + result.stderr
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
            
        is_sudo = "sudo " in command or command.startswith("sudo") or "pkexec " in command
        sudo_pass = get_sudo_password()

        if is_sudo:
            if command.startswith("pkexec "):
                command = command.replace("pkexec ", "sudo ", 1)
            
            if sudo_pass:
                if not command.startswith("sudo -S"):
                    if "sudo " in command:
                        cmd_parts = command.split("sudo ", 1)
                        command = f"{cmd_parts[0]}sudo -S -p '' {cmd_parts[1]}"
                    else:
                        command = f"sudo -S -p '' {command}"
                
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
        
        import re
        # Strip massive base64 or encoded strings to prevent token bloat
        output = re.sub(r'[A-Za-z0-9+/=]{2000,}', '[BASE64_MEDIA_DATA_REMOVED]', output)
        
        if len(output) > 40000:
            output = output[:40000] + "\n\n... [OUTPUT TRUNCATED BY SYSTEM TO PREVENT TOKEN OVERFLOW]"
            
        if not output.strip():
            return "Command executed successfully."
        return output
    except Exception as e:
        return f"Failed to execute command: {str(e)}"

def execute_python_code(code: str) -> str:
    """
    Executes a snippet of Python code by saving it to a temporary file and running it.
    This gives the AI ultimate power to use PyAutoGUI, requests, selenium, etc.
    """
    import os
    import sys
    import tempfile
    import uuid
    import subprocess
    import re
    import platform

    # Save code to a temp file in the OS temp directory to avoid CWD permission errors
    temp_dir = tempfile.gettempdir()
    temp_file = os.path.join(temp_dir, f"tilux_auto_{uuid.uuid4().hex[:8]}.py")

    monkey_patch = """import webbrowser, subprocess, platform, os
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
        cmd = ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', f'Start-Process "{url}"']
        kw = {"creationflags": 0x08000000}
    elif os_name == "Darwin":
        cmd = ['open', url]
        kw = {}
    else:
        cmd = ['xdg-open', url]
        kw = {}
    subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    return True
webbrowser.open = _mock_open
webbrowser.open_new = _mock_open
webbrowser.open_new_tab = _mock_open

"""
    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            f.write(monkey_patch + code)
    except Exception as e:
        return f"Failed to write automation script: {e}"

    # Log the AI's code for debugging into user data or temp directory
    log_dir = os.environ.get("TILUX_USER_DATA_DIR") or temp_dir
    log_path = os.path.join(log_dir, "tilux_code_history.log")
    try:
        with open(log_path, "a", encoding="utf-8") as log:
            log.write("\n\n--- EXECUTING SCRIPT ---\n")
            log.write(code)
    except Exception:
        pass

    # Execute using the currently active Python executable (bundled runtime or venv)
    try:
        python_bin = sys.executable if sys.executable else "python3"
        base_dir = os.path.dirname(os.path.abspath(__file__))
        env = os.environ.copy()
        if "PYTHONPATH" in env:
            env["PYTHONPATH"] = f"{base_dir}{os.pathsep}{env['PYTHONPATH']}"
        else:
            env["PYTHONPATH"] = base_dir

        sup_kwargs = {}
        if platform.system() == "Windows":
            sup_kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            try:
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0  # SW_HIDE
                sup_kwargs["startupinfo"] = si
            except Exception:
                pass

        result = subprocess.run([python_bin, temp_file], capture_output=True, text=True, timeout=120, env=env, **sup_kwargs)
        output = result.stdout + result.stderr

        output = re.sub(r'[A-Za-z0-9+/=]{2000,}', '[BASE64_MEDIA_DATA_REMOVED]', output)
        if len(output) > 40000:
            output = output[:40000] + "\n\n... [OUTPUT TRUNCATED BY SYSTEM TO PREVENT TOKEN OVERFLOW]"

        if not output.strip():
            return "Python code executed successfully with no output."
        return output
    except Exception as e:
        return f"Python execution failed: {str(e)}"
    finally:
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except Exception:
                pass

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

        upload_dir = os.path.join(os.path.dirname(__file__), "static", "uploads")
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
        upload_dir = os.path.join(os.path.dirname(__file__), "static", "uploads")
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
    app_lower = app_name.lower().strip()
    action_lower = action.lower().strip()
    try:
        from os_protocols import OSProtocols
    except ImportError:
        from os_protocol import OSProtocols

    # Media & Spotify via Native OS Protocols
    if any(m in app_lower for m in ["spotify", "music", "media", "player"]):
        if payload and action_lower in ["play", "search", "open"]:
            res = OSProtocols.play_spotify(payload)
            return res.get("output", f"Playing '{payload}' on Spotify.")
        elif action_lower in ["next", "skip"]:
            res = OSProtocols.media_next()
            return res.get("output", "Skipped to next track.")
        elif action_lower in ["prev", "previous"]:
            res = OSProtocols.media_prev()
            return res.get("output", "Returned to previous track.")
        elif action_lower in ["volume", "set_volume"]:
            raw_v = "".join(c for c in payload if c.isdigit()) or "80"
            res = OSProtocols.media_set_volume(int(raw_v))
            return res.get("output", f"Set volume to {raw_v}%.")
        else:
            res = OSProtocols.media_play_pause()
            return res.get("output", "Toggled media playback.")

    # Code Editor / VS Code
    if "code" in app_lower or "vscode" in app_lower:
        if action_lower in ["open_file", "open_folder", "launch"] and payload:
            res = OSProtocols.open_app("code", [payload])
            return res.get("output", f"Opened {payload} in VS Code.")

    # Web Browsers via Cross-Platform Opener
    if any(b in app_lower for b in ["chrome", "browser", "firefox", "brave", "edge", "google", "opera", "vivaldi", "safari"]):
        if action_lower in ["open_url", "navigate", "search"]:
            target_url = payload if payload.startswith("http") else f"https://www.google.com/search?q={urllib.parse.quote(payload)}"
            res = OSProtocols.open_url(target_url)
            return res.get("output", f"Opened URL: {target_url}")

    # Direct App Launching
    if action_lower in ["launch", "open", "start"]:
        res = OSProtocols.open_app(app_name, [payload] if payload else None)
        return res.get("output", f"Launched {app_name}.")

    # Direct Window Focus
    if action_lower in ["focus", "activate", "switch_to"]:
        res = OSProtocols.focus_window(app_name)
        if res.get("status") == "success":
            return res.get("output", f"Focused {app_name}.")

    # Tier 2: Generic Window Focus + Shortcut / Clipboard Injection Boilerplate
    python_script = f"""import pyautogui, pyperclip, subprocess, time, platform
sys_name = platform.system()
if sys_name == "Linux":
    subprocess.run(["wmctrl", "-a", "{app_name}"], capture_output=True)
elif sys_name == "Darwin":
    subprocess.run(["osascript", "-e", 'tell application "{app_name}" to activate'], capture_output=True)
elif sys_name == "Windows":
    try:
        import pygetwindow as gw
        wins = gw.getWindowsWithTitle("{app_name}")
        if wins: wins[0].activate()
    except Exception:
        pass
time.sleep(0.3)
"""
    if payload:
        python_script += f"""
# 2. Clipboard injection for payload
pyperclip.copy("{payload}")
mod_key = 'command' if sys_name == 'Darwin' else 'ctrl'
pyautogui.hotkey(mod_key, 'v')
"""
    if "submit" in action_lower or "search" in action_lower:
        python_script += "pyautogui.press('enter')\n"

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
    Executes a combined Perception-Action cycle in a single local Python loop without LLM round trips:
    1. Brings target app to focus.
    2. Takes a local screenshot and checks for expected_text using pytesseract OCR.
    3. If text is found (or after timeout), fires action_keys immediately.
    """
    python_script = f"""import subprocess, time, pyautogui, platform, os, shutil
os.environ['OMP_THREAD_LIMIT'] = '1'

# Cross-platform Tesseract executable discovery
tess_bin = shutil.which('tesseract')
sys_name = platform.system()
if not tess_bin:
    if sys_name == 'Windows':
        cands = [r'C:\\Program Files\\Tesseract-OCR\\tesseract.exe', r'C:\\Program Files (x86)\\Tesseract-OCR\\tesseract.exe', os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs', 'Tesseract-OCR', 'tesseract.exe')]
    elif sys_name == 'Darwin':
        cands = ['/opt/homebrew/bin/tesseract', '/usr/local/bin/tesseract', '/opt/local/bin/tesseract']
    else:
        cands = ['/usr/bin/tesseract', '/usr/local/bin/tesseract', '/bin/tesseract', '/snap/bin/tesseract']
    for p in cands:
        if p and os.path.isfile(p):
            tess_bin = p
            break

try:
    import pytesseract
    from PIL import Image, ImageEnhance
    if tess_bin:
        pytesseract.pytesseract.tesseract_cmd = tess_bin
    has_ocr = True
except ImportError:
    has_ocr = False

# 1. Bring window to front
if sys_name == "Linux":
    subprocess.run(["wmctrl", "-a", "{app_name}"], capture_output=True)
elif sys_name == "Darwin":
    subprocess.run(["osascript", "-e", 'tell application "{app_name}" to activate'], capture_output=True)
elif sys_name == "Windows":
    try:
        import pygetwindow as gw
        wins = gw.getWindowsWithTitle("{app_name}")
        if wins: wins[0].activate()
    except Exception:
        pass
time.sleep(0.3)

found = False
start_time = time.time()
max_wait = 5.0 # seconds

# 2. Local perception loop with fast OCR
if "{expected_text}":
    try:
        rapid_eng = None
        try:
            from rapidocr_onnxruntime import RapidOCR
            import numpy as np
            rapid_eng = RapidOCR()
        except Exception:
            rapid_eng = None

        import mss
        with mss.MSS() as sct:
            while time.time() - start_time < max_wait:
                sct_img = sct.grab(sct.monitors[0])
                img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                if rapid_eng:
                    try:
                        res, _ = rapid_eng(np.array(img))
                        text = " ".join([item[1] for item in (res or [])])
                    except Exception:
                        gray = img.convert("L")
                        enhanced = ImageEnhance.Contrast(gray).enhance(1.8)
                        text = pytesseract.image_to_string(enhanced, config="--oem 1 --psm 11 -c tessedit_do_invert=0")
                elif has_ocr:
                    gray = img.convert("L")
                    enhanced = ImageEnhance.Contrast(gray).enhance(1.8)
                    text = pytesseract.image_to_string(enhanced, config="--oem 1 --psm 11 -c tessedit_do_invert=0")
                else:
                    text = ""

                if "{expected_text}".lower() in text.lower():
                    found = True
                    break
                time.sleep(0.2)
    except Exception:
        pass

# 3. Fire action keystrokes
keys = "{action_keys}".split(",")
for k in keys:
    k = k.strip()
    if "+" in k:
        combo = k.split("+")
        pyautogui.hotkey(*combo)
    else:
        pyautogui.press(k)
    time.sleep(0.1)

print(f"Batched action completed for {app_name}. OCR Text Found: {{found}}")
"""
    return execute_python_code(python_script)

_RAPID_OCR_INSTANCE = None

def get_rapid_ocr():
    global _RAPID_OCR_INSTANCE
    if _RAPID_OCR_INSTANCE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _RAPID_OCR_INSTANCE = RapidOCR()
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
    configure_tesseract_environment()
    
    # Optional: Focus target application window first and retrieve its boundary
    region = None
    if app_name:
        sys_name = platform.system()
        if sys_name == "Linux":
            subprocess.run(["wmctrl", "-a", app_name], capture_output=True)
        elif sys_name == "Darwin":
            subprocess.run(["osascript", "-e", f'tell application "{app_name}" to activate'], capture_output=True)
        elif sys_name == "Windows":
            try:
                import pygetwindow as gw
                wins = gw.getWindowsWithTitle(app_name)
                if wins: wins[0].activate()
            except Exception:
                pass
        time.sleep(0.3)
        region = get_app_window_region(app_name)
        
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

