import sys
import json
import time
import os
import subprocess
import tempfile

try:
    _cur_file = os.path.abspath(__file__)
    parent_dir = os.path.dirname(os.path.dirname(_cur_file))
except Exception:
    parent_dir = os.getcwd()

if parent_dir and parent_dir not in sys.path:
    sys.path.insert(0, parent_dir)

try:
    from os_protocols import OSProtocols
except ImportError:
    from os_protocol import OSProtocols

LOG_DIR = os.environ.get("TILUX_USER_DATA_DIR") or tempfile.gettempdir()
FAILURE_LOG = os.path.join(LOG_DIR, "failure_log.json")

def log_failure(step: str, error: str, context: dict):
    entry = {
        "timestamp": time.time(),
        "step": step,
        "error": error,
        "context": context
    }
    logs = []
    if os.path.exists(FAILURE_LOG):
        try:
            with open(FAILURE_LOG, "r") as f:
                logs = json.load(f)
        except Exception:
            logs = []
    logs.append(entry)
    try:
        with open(FAILURE_LOG, "w") as f:
            json.dump(logs[-50:], f, indent=4)
    except Exception:
        pass

def run_messaging_task(data: dict) -> dict:
    contact = data.get("contact", "")
    message = data.get("message", "")
    app = data.get("app", "whatsapp").lower()
    
    context = {"contact": contact, "message": message, "app": app}
    
    # Layer 0: OS Ground-Truth Window Query & Launch via Native OS Protocols
    try:
        focus_res = OSProtocols.focus_window("WhatsApp")
        if focus_res.get("status") != "success":
            OSProtocols.open_url("https://web.whatsapp.com")
            time.sleep(2.5)
            OSProtocols.focus_window("WhatsApp")
        time.sleep(0.3)
    except Exception as e:
        log_failure("layer_0_ground_truth", str(e), context)
        return {"status": "error", "message": f"Ground truth focus failed: {str(e)}"}
    
    # Layer 1: In-Process OCR Perception Check
    has_ocr = False
    try:
        try:
            from actions import configure_tesseract_environment
            configure_tesseract_environment()
        except Exception:
            pass
        import pytesseract
        import mss
        from PIL import Image, ImageEnhance
        has_ocr = True
    except ImportError:
        has_ocr = False
        
    rapid_eng = None
    try:
        from rapidocr_onnxruntime import RapidOCR
        import numpy as np
        rapid_eng = RapidOCR()
    except Exception:
        rapid_eng = None

    if has_ocr or rapid_eng:
        ocr_start = time.time()
        try:
            with mss.MSS() as sct:
                while time.time() - ocr_start < 4.0:
                    sct_img = sct.grab(sct.monitors[0])
                    img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                    if rapid_eng:
                        try:
                            res, _ = rapid_eng(np.array(img))
                            text = " ".join([item[1] for item in (res or [])]).lower()
                        except Exception:
                            gray = img.convert("L")
                            enhanced = ImageEnhance.Contrast(gray).enhance(1.8)
                            text = pytesseract.image_to_string(enhanced, config="--oem 1 --psm 11 -c tessedit_do_invert=0").lower()
                    else:
                        gray = img.convert("L")
                        enhanced = ImageEnhance.Contrast(gray).enhance(1.8)
                        text = pytesseract.image_to_string(enhanced, config="--oem 1 --psm 11 -c tessedit_do_invert=0").lower()

                    if "search" in text or "chats" in text or "message" in text:
                        break
                    time.sleep(0.2)
        except Exception:
            pass
            
    # Layer 2: Action - CDP / Clipboard & Keystrokes
    # Try CDP injection first if port 9222 is active (Wayland proof)
    try:
        import urllib.request
        with urllib.request.urlopen("http://localhost:9222/json/version", timeout=1) as resp:
            if resp.status == 200:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    b = p.chromium.connect_over_cdp("http://localhost:9222")
                    ctx = b.contexts[0]
                    pg = [p_item for p_item in ctx.pages if "whatsapp" in p_item.url.lower()]
                    pg = pg[0] if pg else (ctx.pages[0] if ctx.pages else b.new_page())
                    pg.bring_to_front()
                    time.sleep(0.5)
                    
                    # 1. Search for contact
                    search_box = pg.locator('div[contenteditable="true"][data-tab="3"], input[aria-label*="Search"]').first
                    if search_box.is_visible():
                        search_box.click()
                        search_box.fill(contact)
                        time.sleep(0.8)
                        pg.keyboard.press("Enter")
                        time.sleep(1.0)
                    else:
                        pg.keyboard.press("Control+Alt+/")
                        time.sleep(0.3)
                        pg.keyboard.type(contact)
                        pg.keyboard.press("Enter")
                        time.sleep(1.0)
                        
                    # 2. Type & send message in message composer
                    msg_box = pg.locator('div[contenteditable="true"][data-tab="10"], div[title*="Type a message"]').first
                    if msg_box.is_visible():
                        msg_box.click()
                        # Use evaluate to safely inject multi-line text into React contenteditable
                        pg.evaluate("""([text]) => {
                            const el = document.querySelector('div[contenteditable="true"][data-tab="10"]') || document.querySelector('div[title*="Type a message"]');
                            if (el) {
                                el.focus();
                                document.execCommand('insertText', false, text);
                            }
                        }""", [message])
                        time.sleep(0.5)
                        pg.keyboard.press("Enter")
                    else:
                        pg.keyboard.type(message)
                        pg.keyboard.press("Enter")
                        
                    return {"status": "success", "message": f"Successfully sent message to {contact} via Wayland CDP"}
    except Exception:
        pass

    try:
        import pyautogui
        import pyperclip
        import platform
        sys_os = platform.system()
        mod = 'command' if sys_os == 'Darwin' else 'ctrl'
        
        pyautogui.hotkey(mod, 'alt', '/')
        time.sleep(0.2)
        
        pyperclip.copy(contact)
        pyautogui.hotkey(mod, 'v')
        time.sleep(0.5)
        pyautogui.press('enter')
        time.sleep(0.5)
        
        pyperclip.copy(message)
        pyautogui.hotkey(mod, 'v')
        time.sleep(0.2)
        pyautogui.press('enter')
        
        return {"status": "success", "message": f"Successfully sent message to {contact}"}
    except Exception as e:
        try:
            import pyperclip
            pyperclip.copy(message)
        except Exception:
            pass
        log_failure("layer_2_action", str(e), context)
        return {"status": "error", "message": f"Action failed: {str(e)}. Message text has been copied to your clipboard!"}

if __name__ == "__main__":
    if len(sys.argv) > 1:
        try:
            payload = json.loads(sys.argv[1])
        except Exception:
            payload = {}
    else:
        payload = {}
        
    output = run_messaging_task(payload)
    print(json.dumps(output))
