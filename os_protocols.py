"""
Tilux OS Protocols Engine
Centralized, high-performance, native automation protocols for Windows, macOS, and Linux.

Provides the fastest and most reliable execution paths per operating system:
- Windows: Win32 API (ctypes), ShellExecuteW, native URI schemes (spotify:, mailto:), 
           PowerShell COM automation, taskkill/tasklist.
- macOS: AppleScript (osascript), JXA, open -a, pkill/pgrep.
- Linux: MPRIS2 D-Bus (dbus-send / playerctl), xdg-open, wmctrl/xdotool, pkill/pgrep.
"""

import os
import sys
import json
import platform
import subprocess
import urllib.parse
import time
import shutil
import re

# Ensure this directory is in sys.path
_current_dir = os.path.dirname(os.path.abspath(__file__))
if _current_dir not in sys.path:
    sys.path.insert(0, _current_dir)

# Register both in sys.modules so either key works seamlessly
if __name__ in sys.modules:
    sys.modules['os_protocol'] = sys.modules[__name__]
    sys.modules['os_protocols'] = sys.modules[__name__]

CURRENT_OS = platform.system()  # "Windows", "Darwin", "Linux"


def resolve_spotify_uri(query: str) -> str:
    """
    Resolves song titles or search queries into direct Spotify track/album URIs
    (e.g., 'spotify:track:2qxmye6gAegTMjLKEBoR3d').
    Direct track URIs immediately trigger actual playback upon launch across Windows, macOS, and Linux,
    bypassing the limitation of 'spotify:search:' which only opens the search results page without playing.
    """
    clean = query.strip()
    if not clean:
        return ""
    if clean.startswith("spotify:"):
        return clean

    # Direct Web URL to Spotify URI
    url_m = re.search(r"open\.spotify\.com/(track|album|playlist|artist)/([a-zA-Z0-9]+)", clean)
    if url_m:
        return f"spotify:{url_m.group(1)}:{url_m.group(2)}"

    # Clean query from leading "play", "please play", etc.
    song_term = re.sub(r"^(?:please\s+)?(?:can\s+you\s+)?(?:play|pleay|search|put\s+on)?\s*", "", clean, flags=re.I)
    song_term = re.sub(r"\s+(?:on|in)\s+spotify$", "", song_term, flags=re.I).strip()
    if not song_term:
        song_term = clean

    # Fast resolution via surf_search
    try:
        from executors.browser_executor import surf_search
        search_res = surf_search(f"{song_term} spotify track", max_results=3)
        for r in search_res.get("results", []):
            dest_url = r.get("url", "")
            m = re.search(r"open\.spotify\.com/(track|album|playlist|artist)/([a-zA-Z0-9]+)", dest_url)
            if m:
                return f"spotify:{m.group(1)}:{m.group(2)}"
    except Exception:
        pass

    # Fallback to standard Spotify search protocol
    return f"spotify:search:{urllib.parse.quote(song_term)}"


# =====================================================================
from workspace_tools import compact_output


# 1. WINDOWS PROTOCOL
# =====================================================================
class WindowsProtocol:
    """
    Native Windows automation using Win32 API (via ctypes), ShellExecute,
    protocol handlers, and PowerShell COM automation.
    Zero external dependencies, sub-millisecond key simulation, zero-latency.
    """
    
    # Virtual Key Codes (Win32)
    VK_RETURN = 0x0D
    VK_VOLUME_MUTE = 0xAD
    VK_VOLUME_DOWN = 0xAE
    VK_VOLUME_UP = 0xAF
    VK_MEDIA_NEXT_TRACK = 0xB0
    VK_MEDIA_PREV_TRACK = 0xB1
    VK_MEDIA_STOP = 0xB2
    VK_MEDIA_PLAY_PAUSE = 0xB3
    
    KEYEVENTF_KEYUP = 0x0002
    CREATE_NO_WINDOW = 0x08000000

    @classmethod
    def _get_suppression_kwargs(cls) -> dict:
        import platform
        if platform.system() != "Windows":
            return {}
        kwargs = {"creationflags": cls.CREATE_NO_WINDOW}
        try:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0  # SW_HIDE
            kwargs["startupinfo"] = si
        except Exception:
            pass
        return kwargs

    @classmethod
    def _run_hidden_subprocess(cls, cmd, **kwargs):
        """Runs a subprocess completely hidden with no command prompt popup on Windows."""
        sup = cls._get_suppression_kwargs()
        if "creationflags" in sup:
            kwargs["creationflags"] = sup["creationflags"] | kwargs.get("creationflags", 0)
        if "startupinfo" in sup:
            kwargs["startupinfo"] = sup["startupinfo"]
        return subprocess.run(cmd, **kwargs)

    @classmethod
    def _popen_hidden(cls, cmd, **kwargs):
        """Spawns a process completely detached and invisible."""
        sup = cls._get_suppression_kwargs()
        if "creationflags" in sup:
            kwargs["creationflags"] = sup["creationflags"] | kwargs.get("creationflags", 0)
        if "startupinfo" in sup:
            kwargs["startupinfo"] = sup["startupinfo"]
        return subprocess.Popen(cmd, **kwargs)

    @classmethod
    def _shell_open(cls, target: str, args: str = "") -> bool:
        """Opens a file, app, or URL using Windows native ShellExecute (zero cmd.exe window)."""
        if hasattr(os, "startfile") and not args:
            try:
                os.startfile(target)
                return True
            except Exception:
                pass
        try:
            import ctypes
            res = ctypes.windll.shell32.ShellExecuteW(0, "open", target, args, 0, 1)
            return res > 32
        except Exception:
            return False

    @classmethod
    def _send_vk_key(cls, vk_code: int) -> bool:
        """Sends a hardware virtual key event via Win32 user32 keybd_event (< 0.1ms)."""
        if CURRENT_OS != "Windows":
            return False
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.keybd_event(vk_code, 0, 0, 0)
            user32.keybd_event(vk_code, 0, cls.KEYEVENTF_KEYUP, 0)
            return True
        except Exception:
            return False

    @classmethod
    def _send_powershell_key(cls, char_code: int) -> bool:
        """Fallback COM SendKeys via PowerShell."""
        try:
            ps_cmd = f'(New-Object -ComObject wscript.shell).SendKeys([char]{char_code})'
            cls._run_hidden_subprocess(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd], 
                           capture_output=True, text=True, timeout=5)
            return True
        except Exception:
            return False

    # --- Media / Spotify Protocols ---
    @classmethod
    def spotify_play(cls, query: str = "") -> dict:
        """
        Plays music on Spotify using the native Windows URI protocol.
        If query is a track/playlist URI (spotify:track:...): opens directly and autoplays.
        If query is text: resolves track URI for instant autoplay or falls back to search protocol.
        """
        clean_query = query.strip()
        if not clean_query:
            return cls.media_play_pause()

        target_uri = resolve_spotify_uri(clean_query)
        is_direct = any(target_uri.startswith(f"spotify:{t}:") for t in ["track", "album", "playlist", "artist"])

        # 1. Launch via Windows Shell (ShellExecute / startfile)
        launched = False
        if hasattr(os, "startfile"):
            try:
                os.startfile(target_uri)
                launched = True
            except Exception:
                launched = False

        if not launched:
            try:
                import ctypes
                res = ctypes.windll.shell32.ShellExecuteW(0, "open", target_uri, 0, 0, 1)
                if res > 32:
                    launched = True
            except Exception:
                launched = False

        if not launched:
            # Fallback to PowerShell Start-Process
            ps_cmd = f'Start-Process "{target_uri}"'
            cls._run_hidden_subprocess(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                           capture_output=True, text=True, timeout=5)

        # If it fell back to a search query, send Enter after a brief pause so Spotify plays the top result
        if not is_direct:
            time.sleep(0.75)
            # Send Enter via Win32 keybd_event
            if not cls._send_vk_key(cls.VK_RETURN):
                # Fallback to PowerShell SendKeys '{ENTER}'
                try:
                    cls._run_hidden_subprocess(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", 
                                   "(New-Object -ComObject wscript.shell).SendKeys('{ENTER}')"], 
                                   capture_output=True, text=True, timeout=3)
                except Exception:
                    pass

        return {
            "status": "success",
            "os": "Windows",
            "action": "spotify_play",
            "uri": target_uri,
            "output": f"Playing '{clean_query}' on Spotify via Windows native protocol."
        }

    @classmethod
    def media_play_pause(cls) -> dict:
        """Toggles media playback using Win32 global media key (VK_MEDIA_PLAY_PAUSE)."""
        if cls._send_vk_key(cls.VK_MEDIA_PLAY_PAUSE):
            return {"status": "success", "os": "Windows", "action": "play_pause", "output": "Toggled playback via Win32 VK_MEDIA_PLAY_PAUSE"}
        cls._send_powershell_key(179)
        return {"status": "success", "os": "Windows", "action": "play_pause", "output": "Toggled playback via PowerShell COM SendKeys"}

    @classmethod
    def media_next(cls) -> dict:
        """Skips to next track using Win32 global media key (VK_MEDIA_NEXT_TRACK)."""
        if cls._send_vk_key(cls.VK_MEDIA_NEXT_TRACK):
            return {"status": "success", "os": "Windows", "action": "next", "output": "Skipped track via Win32 VK_MEDIA_NEXT_TRACK"}
        cls._send_powershell_key(176)
        return {"status": "success", "os": "Windows", "action": "next", "output": "Skipped track via PowerShell COM SendKeys"}

    @classmethod
    def media_prev(cls) -> dict:
        """Returns to previous track using Win32 global media key (VK_MEDIA_PREV_TRACK)."""
        if cls._send_vk_key(cls.VK_MEDIA_PREV_TRACK):
            return {"status": "success", "os": "Windows", "action": "previous", "output": "Previous track via Win32 VK_MEDIA_PREV_TRACK"}
        cls._send_powershell_key(177)
        return {"status": "success", "os": "Windows", "action": "previous", "output": "Previous track via PowerShell COM SendKeys"}

    @classmethod
    def media_set_volume(cls, level_percent: int) -> dict:
        """Sets Windows system master volume deterministically via Win32 VK keys."""
        target = max(0, min(100, int(level_percent)))
        # Step down to 0%
        for _ in range(50):
            cls._send_vk_key(cls.VK_VOLUME_DOWN)
        # Step up to target% (each key press is 2%)
        steps_up = target // 2
        for _ in range(steps_up):
            cls._send_vk_key(cls.VK_VOLUME_UP)
        return {"status": "success", "os": "Windows", "action": "set_volume", "output": f"Set volume to {target}%"}

    @classmethod
    def media_volume_up(cls, step_percent: int = 5) -> dict:
        """Increases volume on Windows."""
        for _ in range(max(1, step_percent // 2)):
            cls._send_vk_key(cls.VK_VOLUME_UP)
        return {"status": "success", "os": "Windows", "action": "volume_up", "output": "Volume increased"}

    @classmethod
    def media_volume_down(cls, step_percent: int = 5) -> dict:
        """Decreases volume on Windows."""
        for _ in range(max(1, step_percent // 2)):
            cls._send_vk_key(cls.VK_VOLUME_DOWN)
        return {"status": "success", "os": "Windows", "action": "volume_down", "output": "Volume decreased"}

    @classmethod
    def media_mute(cls) -> dict:
        """Toggles volume mute on Windows."""
        cls._send_vk_key(cls.VK_VOLUME_MUTE)
        return {"status": "success", "os": "Windows", "action": "mute", "output": "Toggled mute"}

    # --- App / Window Protocols ---
    @classmethod
    def open_url(cls, url: str) -> dict:
        """Opens URL in Windows default browser without spawning a visible cmd prompt."""
        if cls._shell_open(url):
            return {"status": "success", "os": "Windows", "action": "open_url", "output": f"Opened {url}"}
        # Fallback to hidden PowerShell Start-Process
        try:
            cls._popen_hidden(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f'Start-Process "{url}"'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return {"status": "success", "os": "Windows", "action": "open_url", "output": f"Opened {url}"}

    @classmethod
    def open_app(cls, app_or_path: str, args: list = None) -> dict:
        """Launches a Windows application detached with existence verification and zero console window."""
        import shutil
        app_clean = app_or_path.lower().strip()
        cmd = app_clean
        is_known = False
        if app_clean in ["calculator", "calc"]:
            cmd = "calc.exe"
            is_known = True
        elif app_clean in ["notepad", "text", "notes"]:
            cmd = "notepad.exe"
            is_known = True
        elif app_clean in ["explorer", "files", "file manager"]:
            cmd = "explorer.exe"
            is_known = True
        elif app_clean in ["settings", "system settings"]:
            cmd = "ms-settings:"
            is_known = True
        elif app_clean in ["taskmanager", "task manager", "taskmgr"]:
            cmd = "taskmgr.exe"
            is_known = True
        elif app_clean in ["terminal", "powershell"]:
            cmd = "powershell.exe"
            is_known = True
        elif app_clean in ["cmd", "command prompt"]:
            cmd = "cmd.exe"
            is_known = True
        elif app_clean in ["code", "vscode", "vs code"]:
            cmd = "code"
            is_known = True
        elif app_clean in ["chrome", "google chrome"]:
            cmd = "chrome.exe"
            is_known = True
        elif app_clean in ["edge", "msedge", "browser"]:
            cmd = "msedge.exe"
            is_known = True
        elif app_clean in ["spotify"]:
            cmd = "spotify.exe"
            is_known = True

        # If not in built-in list, check ms- URI, existing path, PATH binary, Windows Start Menu shortcuts, App Paths, or Appx
        if not is_known:
            if cmd.startswith("ms-") or os.path.exists(cmd):
                is_known = True
            elif shutil.which(cmd) or shutil.which(f"{cmd}.exe"):
                is_known = True
            else:
                # Search Start Menu .lnk shortcuts
                start_dirs = [
                    os.path.join(os.environ.get("ProgramData", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
                    os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
                ]
                target_norm = "".join(c for c in app_clean if c.isalnum())
                for s_dir in start_dirs:
                    if s_dir and os.path.isdir(s_dir):
                        for root_dir, _, files in os.walk(s_dir):
                            for fn in files:
                                if fn.lower().endswith(".lnk"):
                                    fn_norm = "".join(c for c in fn[:-4].lower() if c.isalnum())
                                    if fn_norm == target_norm or (len(target_norm) >= 4 and target_norm in fn_norm):
                                        cmd = os.path.join(root_dir, fn)
                                        is_known = True
                                        break
                            if is_known:
                                break
                    if is_known:
                        break

                # Fallback to Windows Registry App Paths & UWP StartApps
                if not is_known:
                    try:
                        import winreg
                        for root_hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                            for candidate in (cmd, f"{cmd}.exe"):
                                try:
                                    with winreg.OpenKey(root_hive, f"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{candidate}") as k:
                                        reg_val, _ = winreg.QueryValueEx(k, "")
                                        if reg_val and os.path.exists(reg_val.strip('"')):
                                            cmd = reg_val.strip('"')
                                            is_known = True
                                            break
                                except OSError:
                                    continue
                            if is_known:
                                break
                    except Exception:
                        pass

                if not is_known:
                    try:
                        ps_query = app_clean.replace("'", "''")
                        res = subprocess.run(
                            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                             f"$a = Get-StartApps | Where-Object {{ $_.Name -like '*{ps_query}*' }} | Select-Object -First 1; if ($a) {{ Start-Process ('shell:AppsFolder\\' + $a.AppID); 'FOUND' }}"],
                            capture_output=True, text=True, timeout=6
                        )
                        if "FOUND" in (res.stdout or ""):
                            return {"status": "success", "os": "Windows", "action": "open_app", "output": f"Launched {app_or_path}"}
                    except Exception:
                        pass

                if not is_known:
                    return {
                        "status": "error",
                        "os": "Windows",
                        "action": "open_app",
                        "output": f"Application '{app_or_path}' not recognized or installed on Windows."
                    }

        # Try native ShellExecute first (completely eliminates cmd.exe popping up)
        args_str = " ".join(args) if args else ""
        if cls._shell_open(cmd, args_str):
            return {"status": "success", "os": "Windows", "action": "open_app", "output": f"Launched {app_or_path}"}

        full_cmd = [cmd] + (args or []) if args else cmd
        try:
            cls._popen_hidden(full_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"status": "success", "os": "Windows", "action": "open_app", "output": f"Launched {app_or_path}"}
        except Exception as e:
            return {"status": "error", "os": "Windows", "action": "open_app", "output": f"Failed to launch {app_or_path}: {e}"}

    @classmethod
    def focus_window(cls, window_title: str) -> dict:
        """Finds and activates a window by title substring on Windows."""
        try:
            import pygetwindow as gw
            wins = gw.getWindowsWithTitle(window_title)
            if wins:
                win = wins[0]
                if win.isMinimized:
                    win.restore()
                win.activate()
                return {"status": "success", "os": "Windows", "action": "focus_window", "output": f"Activated window '{win.title}'"}
        except Exception:
            pass

        # Native ctypes fallback
        if CURRENT_OS == "Windows":
            try:
                import ctypes
                user32 = ctypes.windll.user32
                found_hwnd = None
                target_lower = window_title.lower()

                def enum_handler(hwnd, extra):
                    nonlocal found_hwnd
                    if user32.IsWindowVisible(hwnd):
                        length = user32.GetWindowTextLengthW(hwnd)
                        if length > 0:
                            buff = ctypes.create_unicode_buffer(length + 1)
                            user32.GetWindowTextW(hwnd, buff, length + 1)
                            if target_lower in buff.value.lower():
                                found_hwnd = hwnd
                                return False
                    return True

                EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                user32.EnumWindows(EnumWindowsProc(enum_handler), 0)

                if found_hwnd:
                    # 9 = SW_RESTORE
                    user32.ShowWindow(found_hwnd, 9)
                    user32.SetForegroundWindow(found_hwnd)
                    return {"status": "success", "os": "Windows", "action": "focus_window", "output": f"Brought window matching '{window_title}' to front"}
            except Exception:
                pass

        return {"status": "error", "os": "Windows", "action": "focus_window", "output": f"Could not find window matching '{window_title}'"}

    @classmethod
    def is_app_running(cls, app_name: str) -> bool:
        """Checks if process is running via tasklist without popping up a console window."""
        proc = app_name if app_name.endswith(".exe") else f"{app_name}.exe"
        res = cls._run_hidden_subprocess(f'tasklist /FI "IMAGENAME eq {proc}" /NH', shell=True, capture_output=True, text=True)
        return proc.lower() in res.stdout.lower()

    @classmethod
    def kill_app(cls, app_name: str) -> dict:
        """Kills process forcefully via taskkill without popping up a console window."""
        proc = app_name if app_name.endswith(".exe") else f"{app_name}.exe"
        res = cls._run_hidden_subprocess(f'taskkill /F /IM {proc} /T', shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Windows", "action": "kill_app", "output": res.stdout.strip() or res.stderr.strip()}

    @classmethod
    def execute_command(cls, command: str) -> str:
        """Executes a shell command on Windows completely hidden with zero console window popups."""
        clean_cmd = command.strip()
        # Translate common Unix commands if they slip through
        if clean_cmd.startswith("xdg-open ") or clean_cmd.startswith("open "):
            target = clean_cmd.split(None, 1)[1].strip("'\"")
            return cls.open_url(target).get("output", "")
        if clean_cmd.startswith("killall ") or clean_cmd.startswith("pkill "):
            target = clean_cmd.split()[-1].strip("'\"")
            return cls.kill_app(target).get("output", "")
        if clean_cmd.startswith("pgrep "):
            target = clean_cmd.split()[-1].strip("'\"")
            running = cls.is_app_running(target)
            return f"Process '{target}' is {'running' if running else 'not running'}."

        # Handle detached background execution or Unix nohup (zero cmd.exe window)
        if clean_cmd.startswith("nohup "):
            clean_cmd = clean_cmd.replace("nohup ", "").split(">/dev/null")[0].split("2>&1")[0].replace("& disown", "").replace("&", "").strip()
            if not cls._shell_open(clean_cmd):
                cls._popen_hidden(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"Start-Process {clean_cmd}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"App '{clean_cmd}' launched successfully in the background on Windows."

        if clean_cmd.endswith("&"):
            actual_cmd = clean_cmd[:-1].strip()
            if not cls._shell_open(actual_cmd):
                cls._popen_hidden(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"Start-Process {actual_cmd}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "App launched successfully in the background on Windows."

        # Unix pipeline translations for PowerShell
        if " | grep " in clean_cmd:
            clean_cmd = clean_cmd.replace(" | grep ", " | Select-String ")
        if clean_cmd.startswith("which "):
            target = clean_cmd.split(None, 1)[1].strip()
            clean_cmd = f"Get-Command {target} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source"
        elif clean_cmd.startswith("touch "):
            target = clean_cmd.split(None, 1)[1].strip()
            clean_cmd = f"New-Item -ItemType File -Force {target}"

        # Execute through PowerShell for rich scripting support with ExecutionPolicy Bypass and complete window suppression
        try:
            ps_prefix = "$ConfirmPreference = 'None'; $ProgressPreference = 'SilentlyContinue'; $ErrorActionPreference = 'Continue'; "
            res = cls._run_hidden_subprocess(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_prefix + clean_cmd],
                capture_output=True, text=True, timeout=120
            )
            output = res.stdout.strip() or res.stderr.strip() or "Command completed successfully."
            return compact_output(output, max_chars=5000, label="command")
        except Exception as e:
            return f"Windows command execution failed: {str(e)}"

    @classmethod
    def find_ui_element(cls, target_text: str, app_name: str = "") -> dict | None:
        """Fast Windows UI Automation lookup (pywinauto -> native .NET UIAutomationClient) before falling back to OCR."""
        needle = (target_text or "").strip().lower()
        if not needle:
            return None
        try:
            from pywinauto import Desktop
            desk = Desktop(backend="uia")
            win = None
            if app_name:
                app_low = app_name.lower().strip()
                for w in desk.windows():
                    try:
                        title = (w.window_text() or "").lower()
                        if app_low in title:
                            win = w
                            break
                    except Exception:
                        continue
            roots = [win] if win else desk.windows()[:5]
            checked = 0
            for root in roots:
                if root is None:
                    continue
                for ctrl in root.descendants():
                    checked += 1
                    if checked > 250:
                        break
                    try:
                        txt = (ctrl.window_text() or getattr(ctrl.element_info, "name", "") or "").strip()
                        if not txt or needle not in txt.lower():
                            continue
                        rect = ctrl.rectangle()
                        if rect.width() <= 0 or rect.height() <= 0:
                            continue
                        return {
                            "cx": int((rect.left + rect.right) // 2),
                            "cy": int((rect.top + rect.bottom) // 2),
                            "matched_text": txt,
                            "engine": "Win32-UIA"
                        }
                    except Exception:
                        continue
        except Exception:
            pass

        # Built-in .NET UIAutomationClient fallback (requires zero third-party packages on Windows)
        if CURRENT_OS == "Windows":
            try:
                needle_b64 = json.dumps(needle)
                app_b64 = json.dumps((app_name or "").strip().lower())
                ps_uia = f"""
                Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes;
                $needle = {needle_b64};
                $appHint = {app_b64};
                $root = [System.Windows.Automation.AutomationElement]::RootElement;
                $condWin = [System.Windows.Automation.Condition]::TrueCondition;
                $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $condWin);
                $hit = $null;
                foreach ($w in $wins) {{
                    try {{
                        $wn = ($w.Current.Name + '').ToLower();
                        if ($appHint -and -not $wn.Contains($appHint)) {{ continue }}
                        $desc = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condWin);
                        $cap = [Math]::Min($desc.Count, 220);
                        for ($i = 0; $i -lt $cap; $i++) {{
                            $el = $desc.Item($i);
                            $nm = ($el.Current.Name + '');
                            $aid = ($el.Current.AutomationId + '');
                            if (($nm.ToLower().Contains($needle)) -or ($aid.ToLower().Contains($needle))) {{
                                $r = $el.Current.BoundingRectangle;
                                if ($r.Width -gt 0 -and $r.Height -gt 0 -and -not [double]::IsInfinity($r.Left)) {{
                                    $hit = @{{ cx = [int]($r.Left + $r.Width / 2); cy = [int]($r.Top + $r.Height / 2); matched_text = if ($nm) {{ $nm }} else {{ $aid }} }};
                                    break;
                                }}
                            }}
                        }}
                        if ($hit) {{ break }}
                    }} catch {{}}
                }}
                if ($hit) {{ $hit | ConvertTo-Json -Compress }}
                """
                res = cls._run_hidden_subprocess(
                    ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_uia],
                    capture_output=True, text=True, timeout=4
                )
                raw_json = (res.stdout or "").strip()
                if raw_json.startswith("{"):
                    parsed = json.loads(raw_json)
                    if "cx" in parsed and "cy" in parsed:
                        parsed["engine"] = "Win32-PS-UIA"
                        return parsed
            except Exception:
                pass
        return None


# =====================================================================
# 2. MACOS PROTOCOL
# =====================================================================
class MacOSProtocol:
    """
    Native macOS automation using AppleScript (osascript), JXA,
    open command, and Darwin system protocols.
    Completely silent, zero visual interruption, standard on all Macs.
    """

    @classmethod
    def _run_osascript(cls, script: str) -> str:
        try:
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
            return res.stdout.strip()
        except Exception as e:
            return str(e)

    # --- Media / Spotify Protocols ---
    @classmethod
    def spotify_play(cls, query: str = "") -> dict:
        """
        Plays music on Spotify via AppleScript.
        If track URI given or resolved: plays directly.
        If search fallback: searches and triggers play.
        """
        clean_query = query.strip()
        if not clean_query:
            return cls.media_play_pause()

        target_uri = resolve_spotify_uri(clean_query)
        is_direct = any(target_uri.startswith(f"spotify:{t}:") for t in ["track", "album", "playlist", "artist"])

        if is_direct:
            script = f'tell application "Spotify" to play track "{target_uri}"'
            cls._run_osascript(script)
            return {"status": "success", "os": "macOS", "action": "spotify_play", "uri": target_uri, "output": f"Playing '{clean_query}' on Spotify"}
        
        # Search via open URI and play
        subprocess.Popen(["open", target_uri])
        time.sleep(0.7)
        # Hit return via System Events
        cls._run_osascript('tell application "System Events" to key code 36')
        return {"status": "success", "os": "macOS", "action": "spotify_play", "uri": target_uri, "output": f"Playing '{clean_query}' on Spotify via AppleScript"}

    @classmethod
    def media_play_pause(cls) -> dict:
        """Toggles playback on Spotify (or Apple Music fallback) via AppleScript."""
        res = cls._run_osascript('tell application "Spotify" to playpause')
        if "error" in res.lower() or not res:
            # Fallback to Music.app
            cls._run_osascript('tell application "Music" to playpause')
        return {"status": "success", "os": "macOS", "action": "play_pause", "output": "Toggled playback via AppleScript"}

    @classmethod
    def media_next(cls) -> dict:
        """Skips to next track via AppleScript."""
        cls._run_osascript('tell application "Spotify" to next track')
        return {"status": "success", "os": "macOS", "action": "next", "output": "Skipped to next track via AppleScript"}

    @classmethod
    def media_prev(cls) -> dict:
        """Returns to previous track via AppleScript."""
        cls._run_osascript('tell application "Spotify" to previous track')
        return {"status": "success", "os": "macOS", "action": "previous", "output": "Returned to previous track via AppleScript"}

    @classmethod
    def media_set_volume(cls, level_percent: int) -> dict:
        """Sets macOS system volume (0-100) via AppleScript."""
        val = max(0, min(100, int(level_percent)))
        cls._run_osascript(f'set volume output volume {val}')
        return {"status": "success", "os": "macOS", "action": "set_volume", "output": f"Set macOS volume to {val}%"}

    @classmethod
    def media_volume_up(cls, step_percent: int = 5) -> dict:
        """Increases macOS system volume."""
        step = max(1, step_percent)
        cls._run_osascript(f'set volume output volume ((output volume of (get volume settings)) + {step})')
        return {"status": "success", "os": "macOS", "action": "volume_up", "output": "Volume increased"}

    @classmethod
    def media_volume_down(cls, step_percent: int = 5) -> dict:
        """Decreases macOS system volume."""
        step = max(1, step_percent)
        cls._run_osascript(f'set volume output volume ((output volume of (get volume settings)) - {step})')
        return {"status": "success", "os": "macOS", "action": "volume_down", "output": "Volume decreased"}

    @classmethod
    def media_mute(cls) -> dict:
        """Toggles macOS audio mute."""
        cls._run_osascript('set volume output muted not (output muted of (get volume settings))')
        return {"status": "success", "os": "macOS", "action": "mute", "output": "Toggled mute"}

    # --- App / Window Protocols ---
    @classmethod
    def open_url(cls, url: str) -> dict:
        """Opens URL in macOS default browser."""
        subprocess.Popen(["open", url], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"status": "success", "os": "macOS", "action": "open_url", "output": f"Opened {url} via macOS open"}

    @classmethod
    def open_app(cls, app_name: str, args: list = None) -> dict:
        """Opens macOS application via `open -a`."""
        app_clean = app_name.lower().strip()
        if app_clean in ["calculator", "calc"]:
            app_clean = "Calculator"
        elif app_clean in ["music"]:
            app_clean = "Music"
        elif app_clean in ["spotify"]:
            app_clean = "Spotify"
        elif app_clean in ["terminal"]:
            app_clean = "Terminal"
        elif app_clean in ["settings", "system settings", "preferences"]:
            app_clean = "System Settings"
        elif app_clean in ["taskmanager", "task manager", "activity monitor"]:
            app_clean = "Activity Monitor"
        elif app_clean in ["finder", "files", "file manager"]:
            app_clean = "Finder"
        elif app_clean in ["code", "vscode", "vs code"]:
            app_clean = "Visual Studio Code"
        elif app_clean in ["notes", "notepad", "text"]:
            app_clean = "Notes"

        cmd = ["open", "-a", app_clean]
        if args:
            cmd.extend(["--args"] + args)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
            if res.returncode == 0:
                return {"status": "success", "os": "macOS", "action": "open_app", "output": f"Opened {app_name} on macOS"}
            # Fallback to Spotlight bundle lookup (mdfind) when bundle name differs from common query
            q_esc = app_clean.replace("'", "").replace('"', '')
            md = subprocess.run(
                ["mdfind", f"kMDItemKind == 'Application' && kMDItemFSName == '*{q_esc}*'c"],
                capture_output=True, text=True, timeout=4
            )
            paths = [p.strip() for p in (md.stdout or "").splitlines() if p.strip().endswith(".app")]
            if paths:
                subprocess.Popen(["open", paths[0]] + (["--args"] + args if args else []), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"status": "success", "os": "macOS", "action": "open_app", "output": f"Opened {paths[0]} on macOS"}
            return {"status": "error", "os": "macOS", "action": "open_app", "output": (res.stderr or f"Application '{app_name}' not found on macOS").strip()}
        except Exception as e:
            return {"status": "error", "os": "macOS", "action": "open_app", "output": f"Failed to open {app_name}: {e}"}

    @classmethod
    def focus_window(cls, app_name: str) -> dict:
        """Brings application window to front via AppleScript activate."""
        cls._run_osascript(f'tell application "{app_name}" to activate')
        return {"status": "success", "os": "macOS", "action": "focus_window", "output": f"Activated '{app_name}' via AppleScript"}

    @classmethod
    def is_app_running(cls, app_name: str) -> bool:
        """Checks if application is running via pgrep."""
        res = subprocess.run(["pgrep", "-if", app_name], capture_output=True, text=True)
        return bool(res.stdout.strip())

    @classmethod
    def kill_app(cls, app_name: str) -> dict:
        """Kills application via pkill."""
        subprocess.run(["pkill", "-if", app_name], capture_output=True, text=True)
        return {"status": "success", "os": "macOS", "action": "kill_app", "output": f"Terminated '{app_name}'"}

    @classmethod
    def execute_command(cls, command: str) -> str:
        """Executes a shell command via /bin/zsh or /bin/bash on macOS."""
        shell = "/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/bash"
        try:
            res = subprocess.run([shell, "-c", command], capture_output=True, text=True, timeout=120)
            out = res.stdout.strip() or res.stderr.strip() or "Command completed successfully."
            return compact_output(out, max_chars=5000, label="command")
        except Exception as e:
            return f"macOS command execution failed: {str(e)}"

    @classmethod
    def find_ui_element(cls, target_text: str, app_name: str = "") -> dict | None:
        """Fast macOS Accessibility tree lookup via System Events before falling back to OCR."""
        needle = (target_text or "").replace('"', '').replace('\\', '').strip()
        app_clean = (app_name or "").replace('"', '').replace('\\', '').strip()
        if not needle:
            return None
        jxa = f"""
        const se = Application("System Events");
        const needle = {json.dumps(needle.lower())};
        const appName = {json.dumps(app_clean.lower())};
        const procs = appName
          ? se.applicationProcesses().filter(p => p.name().toLowerCase().includes(appName))
          : [se.applicationProcesses.whose({{frontmost: true}})()[0]].filter(Boolean);
        let found = null;
        for (const p of procs) {{
          try {{
            const elems = p.entireContents();
            const lim = Math.min(elems.length, 150);
            for (let i = 0; i < lim; i++) {{
              const el = elems[i];
              try {{
                const nm = String(el.name() || el.title() || "").trim();
                if (!nm || !nm.toLowerCase().includes(needle)) continue;
                const pos = el.position();
                const sz = el.size();
                if (pos && sz && sz[0] > 0 && sz[1] > 0) {{
                  found = {{ cx: Math.round(pos[0] + sz[0] / 2), cy: Math.round(pos[1] + sz[1] / 2), matched_text: nm }};
                  break;
                }}
              }} catch (e) {{}}
            }}
          }} catch (e) {{}}
          if (found) break;
        }}
        JSON.stringify(found);
        """
        try:
            res = subprocess.run(["osascript", "-l", "JavaScript", "-e", jxa], capture_output=True, text=True, timeout=2.5)
            out = (res.stdout or "").strip()
            if out and out != "null":
                parsed = json.loads(out)
                if isinstance(parsed, dict) and "cx" in parsed and "cy" in parsed:
                    parsed["engine"] = "macOS-AX"
                    return parsed
        except Exception:
            pass
        return None


# =====================================================================
# 3. LINUX PROTOCOL
# =====================================================================
class LinuxProtocol:
    """
    Native Linux automation using MPRIS2 D-Bus (playerctl / dbus-send),
    xdg-open, wmctrl/xdotool, and Linux FreeDesktop system protocols.
    Full background execution, zero mouse clicks required.
    """

    # --- Media / Spotify Protocols ---
    @classmethod
    def spotify_play(cls, query: str = "") -> dict:
        """Plays music on Spotify using MPRIS2 D-Bus OpenUri or playerctl."""
        clean_query = query.strip()
        if not clean_query:
            return cls.media_play_pause()

        target_uri = resolve_spotify_uri(clean_query)
        is_direct = any(target_uri.startswith(f"spotify:{t}:") for t in ["track", "album", "playlist", "artist"])

        # 1. Try D-Bus OpenUri
        dbus_cmd = f"dbus-send --print-reply --dest=org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.OpenUri string:'{target_uri}' 2>/dev/null"
        res = subprocess.run(dbus_cmd, shell=True, capture_output=True, text=True)
        
        # 2. Fallback to xdg-open if D-Bus failed (e.g. Spotify not currently launched)
        if res.returncode != 0:
            subprocess.Popen(f"xdg-open '{target_uri}' &", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.2)
        else:
            time.sleep(0.5)

        # Trigger playback via playerctl
        subprocess.run("playerctl -p spotify play 2>/dev/null", shell=True)

        # If it fell back to search, trigger Return via xdotool
        if not is_direct:
            subprocess.run("xdotool search --class 'spotify' windowactivate --sync key Return 2>/dev/null || xdotool key Return 2>/dev/null", shell=True)
            time.sleep(0.3)
            subprocess.run("playerctl -p spotify play 2>/dev/null", shell=True)

        return {"status": "success", "os": "Linux", "action": "spotify_play", "uri": target_uri, "output": f"Playing '{clean_query}' on Spotify via MPRIS2 & instant playback trigger"}

    @classmethod
    def media_play_pause(cls) -> dict:
        """Toggles playback via playerctl or D-Bus, launching Spotify if no player is active."""
        # 1. Check if any player is actively responding to playerctl
        res = subprocess.run("playerctl status 2>/dev/null", shell=True, capture_output=True, text=True)
        if res.returncode == 0:
            subprocess.run("playerctl play-pause 2>/dev/null", shell=True)
            return {"status": "success", "os": "Linux", "action": "play_pause", "output": "Toggled playback via playerctl"}
        
        # 2. Check if Spotify is running; if not, launch it
        check = subprocess.run("pgrep -x spotify", shell=True, capture_output=True)
        if check.returncode != 0 and shutil.which("spotify"):
            subprocess.Popen(["spotify"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)
            subprocess.run("playerctl -p spotify play 2>/dev/null", shell=True)
            return {"status": "success", "os": "Linux", "action": "play_pause", "output": "Launched Spotify and initiated playback"}

        cmd = "playerctl play-pause 2>/dev/null || dbus-send --print-reply --dest=org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.PlayPause 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "play_pause", "output": "Toggled playback via MPRIS2"}

    @classmethod
    def media_next(cls) -> dict:
        """Skips to next track via playerctl or D-Bus."""
        cmd = "playerctl next 2>/dev/null || dbus-send --print-reply --dest=org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.Next 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "next", "output": "Skipped track via MPRIS2"}

    @classmethod
    def media_prev(cls) -> dict:
        """Returns to previous track via playerctl or D-Bus."""
        cmd = "playerctl previous 2>/dev/null || dbus-send --print-reply --dest=org.mpris.MediaPlayer2.spotify /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player.Previous 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "previous", "output": "Previous track via MPRIS2"}

    @classmethod
    def media_set_volume(cls, level_percent: int) -> dict:
        """Sets Linux volume via pamixer or pactl or amixer."""
        val = max(0, min(100, int(level_percent)))
        cmd = f"pamixer --set-volume {val} 2>/dev/null || pactl set-sink-volume @DEFAULT_SINK@ {val}% 2>/dev/null || amixer set Master {val}% 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "set_volume", "output": f"Set Linux volume to {val}%"}

    @classmethod
    def media_volume_up(cls, step_percent: int = 5) -> dict:
        """Increases Linux volume."""
        step = max(1, step_percent)
        cmd = f"pamixer --increase {step} 2>/dev/null || pactl set-sink-volume @DEFAULT_SINK@ +{step}% 2>/dev/null || amixer set Master {step}%+ 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "volume_up", "output": "Volume increased"}

    @classmethod
    def media_volume_down(cls, step_percent: int = 5) -> dict:
        """Decreases Linux volume."""
        step = max(1, step_percent)
        cmd = f"pamixer --decrease {step} 2>/dev/null || pactl set-sink-volume @DEFAULT_SINK@ -{step}% 2>/dev/null || amixer set Master {step}%- 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "volume_down", "output": "Volume decreased"}

    @classmethod
    def media_mute(cls) -> dict:
        """Toggles Linux audio mute."""
        cmd = "pamixer --toggle-mute 2>/dev/null || pactl set-sink-mute @DEFAULT_SINK@ toggle 2>/dev/null || amixer set Master toggle 2>/dev/null"
        subprocess.run(cmd, shell=True, capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "mute", "output": "Toggled mute"}

    # --- App / Window Protocols ---
    @classmethod
    def open_url(cls, url: str) -> dict:
        """Opens URL in default Linux browser via xdg-open."""
        subprocess.Popen(["xdg-open", url], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"status": "success", "os": "Linux", "action": "open_url", "output": f"Opened {url} via xdg-open"}

    @classmethod
    def open_app(cls, app_name: str, args: list = None) -> dict:
        """Launches application on Linux detached."""
        app_clean = app_name.lower().strip()
        if app_clean in ["calculator", "calc"]:
            for cand in ["gnome-calculator", "kcalc", "galculator", "xcalc"]:
                if shutil.which(cand):
                    subprocess.Popen([cand], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Opened {cand}"}
            subprocess.Popen(["xdg-open", "https://google.com/search?q=calculator"], start_new_session=True)
            return {"status": "success", "os": "Linux", "action": "open_app", "output": "Opened web calculator"}
        elif app_clean in ["settings", "system settings"]:
            for cand in ["gnome-control-center", "systemsettings5", "xfce4-settings-manager"]:
                if shutil.which(cand):
                    subprocess.Popen([cand], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Opened {cand}"}
        elif app_clean in ["taskmanager", "task manager", "system monitor"]:
            for cand in ["gnome-system-monitor", "ksysguard", "htop"]:
                if shutil.which(cand):
                    subprocess.Popen([cand], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Opened {cand}"}
        elif app_clean in ["files", "explorer", "file manager"]:
            for cand in ["nautilus", "dolphin", "thunar", "pcmanfm"]:
                if shutil.which(cand):
                    subprocess.Popen([cand], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Opened {cand}"}
        elif app_clean in ["terminal"]:
            for cand in ["gnome-terminal", "konsole", "xfce4-terminal", "xterm"]:
                if shutil.which(cand):
                    subprocess.Popen([cand], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Opened {cand}"}
        elif app_clean in ["code", "vscode", "vs code"]:
            subprocess.Popen(["code"] + (args or []), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"status": "success", "os": "Linux", "action": "open_app", "output": "Opened VS Code"}
            
        # Check direct binary or hyphenated binary in system PATH
        cands = [app_clean, app_clean.replace(" ", "-"), app_clean.replace(" ", ""), app_clean + "-desktop"]
        for c in cands:
            if shutil.which(c):
                full_cmd = [c] + (args or [])
                subprocess.Popen(full_cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Launched {c}"}

        # Check all standard Linux desktop application directories (.desktop files)
        clean_no_space = app_clean.replace(" ", "").replace("-", "").replace("_", "")
        search_dirs = ["/usr/share/applications", os.path.expanduser("~/.local/share/applications"), "/var/lib/flatpak/exports/share/applications"]
        best_match = None
        best_score = 0
        for d in search_dirs:
            if os.path.exists(d):
                for f in os.listdir(d):
                    if not f.endswith(".desktop"):
                        continue
                    desk_path = os.path.join(d, f)
                    desk_id = f[:-8]
                    fn_clean = desk_id.lower().replace("-", "").replace("_", "")
                    fn_last_seg = desk_id.split(".")[-1].lower().replace("-", "").replace("_", "")
                    entry_name_clean = ""
                    no_display = False
                    try:
                        with open(desk_path, "r", encoding="utf-8", errors="ignore") as df:
                            for ln in df:
                                l_strip = ln.strip()
                                if l_strip.lower() == "nodisplay=true":
                                    no_display = True
                                    break
                                if l_strip.startswith("Name=") and not entry_name_clean:
                                    entry_name_clean = l_strip[5:].strip().lower().replace(" ", "").replace("-", "").replace("_", "")
                    except Exception:
                        pass
                    if no_display:
                        continue

                    score = 0
                    if clean_no_space == fn_clean or clean_no_space == fn_last_seg or (entry_name_clean and clean_no_space == entry_name_clean):
                        score = 3
                    elif entry_name_clean and len(clean_no_space) >= 4 and clean_no_space in entry_name_clean:
                        score = 2
                    elif len(clean_no_space) >= 4 and (fn_last_seg == clean_no_space or fn_clean.endswith("." + clean_no_space) or clean_no_space in fn_last_seg):
                        score = 1
                    if score > best_score:
                        best_score = score
                        best_match = (desk_path, desk_id)
                    if best_score == 3:
                        break
            if best_score == 3:
                break

        if best_match:
            desk_path, desk_id = best_match
            try:
                if shutil.which("gtk-launch"):
                    subprocess.Popen(["gtk-launch", desk_id], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif shutil.which("gio"):
                    subprocess.Popen(["gio", "launch", desk_path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    subprocess.Popen(["xdg-open", desk_path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Launched {app_name}"}
            except Exception as e:
                return {"status": "error", "os": "Linux", "action": "open_app", "output": f"Error launching {app_name}: {e}"}

        if shutil.which(app_clean):
            try:
                full_cmd = [app_clean] + (args or [])
                subprocess.Popen(full_cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"status": "success", "os": "Linux", "action": "open_app", "output": f"Launched {app_name}"}
            except Exception as e:
                return {"status": "error", "os": "Linux", "action": "open_app", "output": f"Error launching {app_name}: {e}"}

        return {"status": "error", "os": "Linux", "action": "open_app", "output": f"Application '{app_name}' not found on system."}

    @classmethod
    def focus_window(cls, title_substring: str) -> dict:
        """Focuses window via wmctrl or xdotool."""
        res = subprocess.run(["wmctrl", "-a", title_substring], capture_output=True, text=True)
        if res.returncode == 0:
            return {"status": "success", "os": "Linux", "action": "focus_window", "output": f"Activated window matching '{title_substring}' via wmctrl"}
        
        # xdotool fallback
        xdo = f"xdotool search --onlyvisible --name '{title_substring}' windowactivate 2>/dev/null"
        res2 = subprocess.run(xdo, shell=True, capture_output=True, text=True)
        if res2.returncode == 0:
            return {"status": "success", "os": "Linux", "action": "focus_window", "output": f"Activated window matching '{title_substring}' via xdotool"}
        
        return {"status": "error", "os": "Linux", "action": "focus_window", "output": f"Window '{title_substring}' not found"}

    @classmethod
    def is_app_running(cls, app_name: str) -> bool:
        """Checks if process is running via pgrep."""
        res = subprocess.run(["pgrep", "-if", app_name], capture_output=True, text=True)
        return bool(res.stdout.strip())

    @classmethod
    def kill_app(cls, app_name: str) -> dict:
        """Terminates process via pkill / killall."""
        subprocess.run(["pkill", "-if", app_name], capture_output=True, text=True)
        return {"status": "success", "os": "Linux", "action": "kill_app", "output": f"Terminated '{app_name}'"}

    @classmethod
    def execute_command(cls, command: str) -> str:
        """Executes a shell command on Linux via /bin/bash."""
        try:
            res = subprocess.run(command, shell=True, executable="/bin/bash", capture_output=True, text=True, timeout=120)
            return res.stdout.strip() or res.stderr.strip() or "Command completed successfully."
        except Exception as e:
            return f"Linux command execution failed: {str(e)}"

    @classmethod
    def find_ui_element(cls, target_text: str, app_name: str = "") -> dict | None:
        """Fast Linux AT-SPI accessibility lookup before falling back to screenshot OCR."""
        needle = (target_text or "").strip().lower()
        if not needle:
            return None
        try:
            import pyatspi
            desktop = pyatspi.Registry.getDesktop(0)
            app_low = (app_name or "").strip().lower()

            def _walk(node, budget):
                if node is None or budget[0] <= 0:
                    return None
                budget[0] -= 1
                try:
                    name = (node.name or "").strip()
                    state = node.getState()
                    visible = state.contains(pyatspi.STATE_VISIBLE) and state.contains(pyatspi.STATE_SHOWING)
                    if visible and name and needle in name.lower():
                        comp = node.queryComponent()
                        ext = comp.getExtents(pyatspi.DESKTOP_COORDS)
                        if ext.width > 0 and ext.height > 0:
                            return {
                                "cx": int(ext.x + ext.width // 2),
                                "cy": int(ext.y + ext.height // 2),
                                "matched_text": name,
                                "engine": "Linux-ATSPI"
                            }
                except Exception:
                    pass
                try:
                    for i in range(node.childCount):
                        res = _walk(node.getChildAtIndex(i), budget)
                        if res:
                            return res
                except Exception:
                    pass
                return None

            for app_node in desktop:
                if app_low and app_low not in (app_node.name or "").lower():
                    continue
                hit = _walk(app_node, [220])
                if hit:
                    return hit
        except Exception:
            pass
        return None


# =====================================================================
# 4. UNIFIED CROSS-PLATFORM OS PROTOCOLS ROUTER
# =====================================================================
class OSProtocols:
    """
    Unified router that automatically chooses the fastest, most effective,
    and native protocol implementation for the host operating system.
    """

    @classmethod
    def get_handler(cls):
        sys_name = platform.system()
        if sys_name == "Windows":
            return WindowsProtocol
        elif sys_name == "Darwin":
            return MacOSProtocol
        else:
            return LinuxProtocol

    # --- Unified Media API ---
    @classmethod
    def resolve_spotify_uri(cls, query: str) -> str:
        return resolve_spotify_uri(query)

    @classmethod
    def play_spotify(cls, query: str = "") -> dict:
        return cls.get_handler().spotify_play(query)

    @classmethod
    def media_play_pause(cls) -> dict:
        return cls.get_handler().media_play_pause()

    @classmethod
    def media_next(cls) -> dict:
        return cls.get_handler().media_next()

    @classmethod
    def media_prev(cls) -> dict:
        return cls.get_handler().media_prev()

    @classmethod
    def media_set_volume(cls, level_percent: int) -> dict:
        return cls.get_handler().media_set_volume(level_percent)

    @classmethod
    def media_volume_up(cls, step_percent: int = 5) -> dict:
        return cls.get_handler().media_volume_up(step_percent)

    @classmethod
    def media_volume_down(cls, step_percent: int = 5) -> dict:
        return cls.get_handler().media_volume_down(step_percent)

    @classmethod
    def media_mute(cls) -> dict:
        return cls.get_handler().media_mute()

    # --- Unified App & URL API ---
    @classmethod
    def open_url(cls, url: str) -> dict:
        return cls.get_handler().open_url(url)

    @classmethod
    def open_app(cls, app_name: str, args: list = None) -> dict:
        try:
            return cls.get_handler().open_app(app_name, args)
        except Exception as e:
            return {"status": "error", "action": "open_app", "output": f"Error opening '{app_name}': {e}"}

    @classmethod
    def focus_window(cls, title: str) -> dict:
        return cls.get_handler().focus_window(title)

    @classmethod
    def is_app_running(cls, app_name: str) -> bool:
        return cls.get_handler().is_app_running(app_name)

    @classmethod
    def kill_app(cls, app_name: str) -> dict:
        return cls.get_handler().kill_app(app_name)

    @classmethod
    def execute_command(cls, command: str) -> str:
        return cls.get_handler().execute_command(command)

    @classmethod
    def find_ui_element(cls, target_text: str, app_name: str = "") -> dict | None:
        handler = cls.get_handler()
        if hasattr(handler, "find_ui_element"):
            return handler.find_ui_element(target_text, app_name=app_name)
        return None
