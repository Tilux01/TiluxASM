import platform
import subprocess

def check_accessibility_permission() -> tuple:
    """Quickly checks whether macOS Accessibility (Assistive Access) is granted without blocking."""
    if platform.system() != "Darwin":
        return True, "not_macos"
    try:
        res = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e",
             'try { Application("System Events").applicationProcesses.length; "OK"; } catch (e) { String(e); }'],
            capture_output=True, text=True, timeout=2.5
        )
        out = (res.stdout or res.stderr or "").strip()
        if out == "OK":
            return True, "granted"
        return False, out or "Accessibility permission required in System Settings -> Privacy & Security -> Accessibility."
    except Exception as ex:
        return False, str(ex)


def request_mac_permissions():
    """
    Automatically triggers the macOS permission popups (Accessibility, Screen Recording, Microphone)
    so the user is prompted to grant them immediately at startup, rather than failing silently later.
    """
    if platform.system() != "Darwin":
        return
        
    print("[Mac Permissions] Checking required macOS permissions...", flush=True)
    
    # 1. Trigger Accessibility & Automation popups by sending a dummy osascript event to System Events
    try:
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to get name of current user'], 
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2
        )
    except Exception:
        pass
        
    # 2. Trigger Screen Recording popup using mss to grab a tiny 1x1 pixel
    try:
        import mss
        with mss.mss() as sct:
            sct.grab({'top': 0, 'left': 0, 'width': 1, 'height': 1})
    except Exception:
        pass
        
    # 3. Trigger Microphone TCC prompt using sounddevice (PyAudio is not bundled in requirements.txt)
    try:
        import sounddevice as sd
        rate = int(sd.query_devices(kind="input").get("default_samplerate", 16000) or 16000)
        with sd.InputStream(samplerate=rate, channels=1, dtype="float32"):
            pass
    except Exception:
        pass

    print("[Mac Permissions] Prompts triggered. If no popups appeared, permissions are already granted.", flush=True)
