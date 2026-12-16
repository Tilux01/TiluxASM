import os
import sys
import time
import json
import re
import atexit
import queue
import threading
import urllib.request
import urllib.parse
import tempfile
try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

def clean_html_to_markdown(html_content: str, max_chars: int = 6000) -> str:
    if not html_content:
        return ""
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html_content, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "noscript", "svg", "iframe", "form"]):
            tag.decompose()
        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        text = soup.get_text(separator="\n", strip=True)
    else:
        title_m = re.search(r'<title[^>]*>(.*?)</title>', html_content, re.IGNORECASE | re.DOTALL)
        title = title_m.group(1).strip() if title_m else ""
        cleaned = re.sub(r'<(script|style|nav|footer|header|aside|svg|iframe|form)[^>]*>.*?</\1>', '', html_content, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r'<[^>]+>', ' ', cleaned)
        text = re.sub(r'\s+', ' ', text).strip()
    
    text = re.sub(r"\n{3,}", "\n\n", text)
    result = f"# {title}\n\n{text}" if title else text
    return result[:max_chars]

def get_browser_launch_targets(preferred: str = None) -> list:
    """
    Returns prioritized list of (engine_type, kwargs) to try for launch.
    Supports Google Chrome, Microsoft Edge, Brave, Firefox, Opera, Vivaldi, and Chromium.
    Cross-platform: Windows, macOS, and Linux.
    """
    targets = []
    pref = (preferred or "").lower().strip()

    # Detect Brave executable if present on the machine
    brave_paths = []
    if sys.platform == "win32":
        for r in [os.environ.get("PROGRAMFILES", "C:\\Program Files"), os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)"), os.environ.get("LOCALAPPDATA", "")]:
            if r:
                brave_paths.append(os.path.join(r, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"))
    elif sys.platform == "darwin":
        brave_paths.append("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
    else:
        brave_paths.extend(["/usr/bin/brave-browser", "/usr/bin/brave", "brave-browser"])
    brave_exe = next((p for p in brave_paths if os.path.exists(p)), None)

    # 1. Preferred user request
    if "firefox" in pref:
        targets.append(("firefox", {}))
    elif "brave" in pref and brave_exe:
        targets.append(("chromium", {"executable_path": brave_exe}))
    elif "edge" in pref:
        targets.append(("chromium", {"channel": "msedge"}))
    elif "chrome" in pref:
        targets.append(("chromium", {"channel": "chrome"}))
    elif "webkit" in pref or "safari" in pref:
        targets.append(("webkit", {}))

    # 2. Universal fallback hierarchy: Chrome -> Edge -> Brave -> Firefox -> Bundled Chromium
    targets.append(("chromium", {"channel": "chrome"}))
    targets.append(("chromium", {"channel": "msedge"}))
    if brave_exe:
        targets.append(("chromium", {"executable_path": brave_exe}))
    targets.append(("firefox", {}))
    targets.append(("chromium", {}))

    # Deduplicate targets
    seen = set()
    unique = []
    for eng, kw in targets:
        k = (eng, tuple(sorted(kw.items())))
        if k not in seen:
            seen.add(k)
            unique.append((eng, kw))
    return unique

def surf_search(query: str, max_results: int = 5) -> dict:
    """
    Performs an ultra-fast web search (<1s) using lightweight search endpoints.
    Cross-platform: Windows, macOS, Linux.
    Returns clean titles, target URLs, and contextual snippets.
    """
    t0 = time.time()
    query_clean = query.strip()
    if not query_clean:
        return {"status": "error", "message": "Search query cannot be empty"}

    # Primary Engine: DuckDuckGo Lite (High reliability, zero CAPTCHAs, instant)
    try:
        url = "https://lite.duckduckgo.com/lite/"
        post_data = urllib.parse.urlencode({"q": query_clean}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=post_data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            }
        )
        with urllib.request.urlopen(req, timeout=7) as resp:
            soup = BeautifulSoup(resp.read(), "html.parser")
            results = []
            for tr in soup.select("tr"):
                link = tr.select_one("a.result-link")
                if link:
                    title = link.get_text(strip=True)
                    raw = link.get("href", "")
                    m = re.search(r"uddg=([^&]+)", raw)
                    dest = urllib.parse.unquote(m.group(1)) if m else raw
                    next_tr = tr.find_next_sibling("tr")
                    snip_td = next_tr.select_one("td.result-snippet") if next_tr else None
                    snippet = snip_td.get_text(strip=True) if snip_td else ""
                    if dest.startswith("http"):
                        results.append({"title": title, "url": dest, "snippet": snippet})
                        if len(results) >= max_results:
                            break
                            
            if results:
                return {
                    "status": "success",
                    "query": query_clean,
                    "count": len(results),
                    "results": results,
                    "duration_seconds": round(time.time() - t0, 3)
                }
    except Exception:
        pass

    # Secondary Engine: Wikipedia / Instant Knowledge fallback
    try:
        encoded = urllib.parse.quote_plus(query_clean)
        api_url = f"https://api.duckduckgo.com/?q={encoded}&format=json&no_html=1&skip_disambig=1"
        api_req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(api_req, timeout=5) as api_resp:
            api_data = json.loads(api_resp.read().decode("utf-8", errors="ignore"))
            results = []
            if api_data.get("AbstractText"):
                results.append({
                    "title": api_data.get("Heading", query_clean),
                    "url": api_data.get("AbstractURL", ""),
                    "snippet": api_data.get("AbstractText", "")
                })
            for topic in api_data.get("RelatedTopics", [])[:max_results]:
                if "Text" in topic and "FirstURL" in topic:
                    results.append({
                        "title": topic.get("Text", "")[:60],
                        "url": topic.get("FirstURL", ""),
                        "snippet": topic.get("Text", "")
                    })
            if results:
                return {
                    "status": "success",
                    "query": query_clean,
                    "count": len(results),
                    "results": results,
                    "duration_seconds": round(time.time() - t0, 3)
                }
    except Exception as e:
        return {
            "status": "error",
            "query": query_clean,
            "message": f"Search could not complete: {str(e)}",
            "duration_seconds": round(time.time() - t0, 3)
        }

    return {
        "status": "success",
        "query": query_clean,
        "count": 0,
        "results": [],
        "duration_seconds": round(time.time() - t0, 3)
    }

def get_browser_user_data_dir(profile_name: str = "default") -> str:
    """
    Returns a persistent cross-platform directory for browser automation profiles.
    Keeps user login sessions (Render, Vercel, Supabase, GitHub, etc.) saved permanently across reboots.
    Compatible across Windows, macOS, and Linux.
    """
    safe_profile = re.sub(r'[^a-zA-Z0-9_-]', '_', profile_name or "default")
    if sys.platform == "win32":
        appdata = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
        base_dir = os.path.join(appdata, "Tilux", "browser_profiles", safe_profile)
    elif sys.platform == "darwin":
        base_dir = os.path.expanduser(f"~/Library/Application Support/Tilux/browser_profiles/{safe_profile}")
    else:
        config_home = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
        base_dir = os.path.join(config_home, "tilux", "browser_profiles", safe_profile)

    try:
        os.makedirs(base_dir, exist_ok=True)
        return base_dir
    except Exception:
        fallback = os.path.join(tempfile.gettempdir(), "tilux_browser_sandbox", safe_profile)
        os.makedirs(fallback, exist_ok=True)
        return fallback

class _WarmBrowserManager:
    """Thread-affine persistent Playwright worker keeping a warm headless context with idle shutdown."""

    def __init__(self, idle_ttl_sec: float = 300.0):
        self._idle_ttl = idle_ttl_sec
        self._queue: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pw_cm = None
        self._pw = None
        self._pw_mod_id: int | None = None
        self._contexts: dict = {}
        self._last_used = 0.0

    def _ensure_worker_unlocked(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._thread.start()

    def _close_all_in_worker(self):
        for entry in list(self._contexts.values()):
            try:
                if not entry.get("is_cdp") and entry.get("context"):
                    entry["context"].close()
                elif entry.get("browser"):
                    entry["browser"].close()
            except Exception:
                pass
        self._contexts.clear()
        if self._pw_cm is not None:
            try:
                self._pw_cm.__exit__(None, None, None)
            except Exception:
                pass
        self._pw_cm = None
        self._pw = None
        self._pw_mod_id = None

    def _ensure_playwright_in_worker(self):
        from playwright.sync_api import sync_playwright
        mod_id = id(sync_playwright)
        if self._pw is not None and self._pw_mod_id != mod_id:
            self._close_all_in_worker()
        if self._pw is None:
            self._pw_cm = sync_playwright()
            self._pw = self._pw_cm.__enter__()
            self._pw_mod_id = mod_id

    def _get_context_in_worker(self, profile_name: str, channel: str | None, cdp_url: str | None = None):
        self._ensure_playwright_in_worker()
        key = (profile_name or "default", channel or "", cdp_url or "")
        cached = self._contexts.get(key)
        if cached is not None:
            ctx = cached.get("context")
            try:
                _ = ctx.pages
                return cached
            except Exception:
                try:
                    if not cached.get("is_cdp") and ctx:
                        ctx.close()
                except Exception:
                    pass
                self._contexts.pop(key, None)

        browser = None
        context = None
        is_cdp = False
        target_cdp = (cdp_url or "http://localhost:9222").rstrip("/")
        try:
            with urllib.request.urlopen(f"{target_cdp}/json/version", timeout=0.6) as cdp_check:
                if cdp_check.status == 200:
                    browser = self._pw.chromium.connect_over_cdp(target_cdp)
                    context = browser.contexts[0] if browser.contexts else browser.new_context()
                    is_cdp = True
        except Exception:
            if cdp_url:
                raise RuntimeError(f"Could not connect to browser DevTools endpoint at {cdp_url}")

        if not context:
            user_data_dir = get_browser_user_data_dir(profile_name)
            for engine_type, extra_kwargs in get_browser_launch_targets(channel):
                try:
                    engine = getattr(self._pw, engine_type)
                    kwargs = {
                        "user_data_dir": user_data_dir,
                        "headless": True,
                        "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-dev-shm-usage"] if engine_type == "chromium" else ["--no-sandbox"]
                    }
                    kwargs.update(extra_kwargs)
                    context = engine.launch_persistent_context(**kwargs)
                    if context:
                        break
                except Exception:
                    continue

        if not context:
            raise RuntimeError("No compatible headless browser engine could be launched.")

        entry = {"context": context, "browser": browser, "is_cdp": is_cdp}
        self._contexts[key] = entry
        return entry

    def _run_task_in_worker(self, profile_name: str, channel: str | None, task_fn, cdp_url: str | None = None):
        last_err = None
        for attempt in range(2):
            key = (profile_name or "default", channel or "", cdp_url or "")
            entry = self._get_context_in_worker(profile_name, channel, cdp_url=cdp_url)
            context = entry["context"]
            page = None
            created_page = False
            try:
                if entry.get("is_cdp") and context.pages:
                    page = context.pages[0]
                else:
                    page = context.new_page()
                    created_page = True
                def _filter_reqs(route):
                    if route.request.resource_type in ["image", "media", "font"]:
                        route.abort()
                    else:
                        route.continue_()
                page.route("**/*", _filter_reqs)
                self._last_used = time.monotonic()
                return task_fn(page)
            except Exception as err:
                last_err = err
                if attempt == 0:
                    self._contexts.pop(key, None)
                    try:
                        if not entry.get("is_cdp") and context:
                            context.close()
                    except Exception:
                        pass
                    continue
                raise
            finally:
                if created_page and page is not None:
                    try:
                        page.close()
                    except Exception:
                        pass
                self._last_used = time.monotonic()
        raise last_err

    def _worker_loop(self):
        while True:
            try:
                item = self._queue.get(timeout=20.0)
            except queue.Empty:
                if self._pw is not None and (time.monotonic() - self._last_used) >= self._idle_ttl:
                    self._close_all_in_worker()
                continue

            kind, payload, resp_q = item
            if kind == "close":
                self._close_all_in_worker()
                resp_q.put((True, None))
                continue
            try:
                if len(payload) == 4:
                    profile_name, channel, task_fn, cdp_url = payload
                else:
                    profile_name, channel, task_fn = payload
                    cdp_url = None
                res = self._run_task_in_worker(profile_name, channel, task_fn, cdp_url=cdp_url)
                resp_q.put((True, res))
            except Exception as exc:
                resp_q.put((False, exc))

    def run_with_page(self, profile_name: str, channel: str | None, task_fn, cdp_url: str | None = None):
        with self._lock:
            self._ensure_worker_unlocked()
        resp_q: queue.Queue = queue.Queue(maxsize=1)
        self._queue.put(("run", (profile_name, channel, task_fn, cdp_url), resp_q))
        ok, payload = resp_q.get(timeout=45.0)
        if not ok:
            raise payload
        return payload

    def close_all(self):
        if self._thread is not None and self._thread.is_alive():
            resp_q: queue.Queue = queue.Queue(maxsize=1)
            self._queue.put(("close", None, resp_q))
            try:
                resp_q.get(timeout=5.0)
            except queue.Empty:
                pass


_BROWSER_MANAGER = _WarmBrowserManager()


def close_idle_browsers():
    """Closes any warm persistent Playwright browser contexts cleanly."""
    _BROWSER_MANAGER.close_all()


atexit.register(close_idle_browsers)


def surf_read(url: str, max_chars: int = 6000) -> dict:
    """
    Tier 1 Instant Web Page Reader (<1s):
    Fetches raw HTML, strips noise, formats clean Markdown/text.
    Falls back to the persistent warm Playwright browser if JS rendering is mandatory.
    """
    t0 = time.time()
    url_clean = url.strip()
    if not url_clean.startswith("http"):
        url_clean = f"https://{url_clean}"

    req = urllib.request.Request(
        url_clean,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw_html = resp.read().decode("utf-8", errors="ignore")
            content = clean_html_to_markdown(raw_html, max_chars)

            # If substantial readable content is extracted, return instantly
            if len(content.strip()) > 150:
                return {
                    "status": "success",
                    "url": url_clean,
                    "content": content,
                    "length": len(content),
                    "duration_seconds": round(time.time() - t0, 3)
                }
    except Exception:
        pass

    # Tier 2 Fallback: Warm Persistent Headless Playwright (opens lightweight tab instead of cold launch)
    try:
        def _read_in_page(page):
            page.goto(url_clean, wait_until="domcontentloaded", timeout=12000)
            return page.content(), page.title()

        rendered_html, title = _BROWSER_MANAGER.run_with_page("default", None, _read_in_page)
        md = clean_html_to_markdown(rendered_html, max_chars)
        return {
            "status": "success",
            "url": url_clean,
            "title": title,
            "content": md,
            "length": len(md),
            "duration_seconds": round(time.time() - t0, 3)
        }
    except Exception as pe:
        return {
            "status": "error",
            "url": url_clean,
            "message": f"Web read error: {str(pe)}",
            "duration_seconds": round(time.time() - t0, 3)
        }

def _collect_aria_snapshot(page, limit: int = 45) -> dict:
    """Assigns deterministic [e1]..[eN] DOM refs onto visible interactive controls and returns a compact snapshot."""
    refs = page.evaluate(
        """(maxItems) => {
            const sel = 'button, a[href], input, select, textarea, [role="button"], [role="link"], [role="textbox"], [role="combobox"], [role="checkbox"], [role="tab"]';
            const nodes = Array.from(document.querySelectorAll(sel));
            const out = [];
            let idx = 0;
            for (const el of nodes) {
                const st = window.getComputedStyle(el);
                if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                idx += 1;
                if (idx > maxItems) break;
                const ref = 'e' + idx;
                el.setAttribute('data-tilux-ref', ref);
                const role = el.getAttribute('role') || el.tagName.toLowerCase();
                const name = (el.getAttribute('aria-label') || el.innerText || el.placeholder || el.value || el.name || el.id || '').replace(/\\s+/g, ' ').trim().slice(0, 60);
                const typeAttr = el.type ? ('[' + el.type + ']') : '';
                const href = (el.tagName.toLowerCase() === 'a' && el.getAttribute('href')) ? (' -> ' + el.getAttribute('href').slice(0, 60)) : '';
                out.push(`[${ref}] ${role}${typeAttr} "${name}"${href}`);
            }
            const bodyText = (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').trim().slice(0, 1200);
            return { refs: out, excerpt: bodyText };
        }""",
        limit,
    )
    return refs if isinstance(refs, dict) else {"refs": [], "excerpt": ""}


def surf_snapshot(url: str, profile_name: str = "default", channel: str = None, cdp_url: str = None, timeout_ms: int = 15000) -> dict:
    """Captures compact interactive ARIA refs ([e1]..[e45]) + page excerpt with zero screenshot token burn."""
    t0 = time.time()
    url_clean = (url or "").strip()
    if url_clean and not url_clean.startswith("http"):
        url_clean = f"https://{url_clean}"
    try:
        def _snap_in_page(page):
            if url_clean:
                page.goto(url_clean, wait_until="domcontentloaded", timeout=timeout_ms)
            snap = _collect_aria_snapshot(page)
            return {
                "status": "success",
                "title": page.title(),
                "current_url": page.url,
                "interactive_refs": snap.get("refs", []),
                "page_excerpt": snap.get("excerpt", ""),
                "duration_seconds": round(time.time() - t0, 3),
            }
        return _BROWSER_MANAGER.run_with_page(profile_name, channel, _snap_in_page, cdp_url=cdp_url)
    except Exception as e:
        return {"status": "error", "message": f"Browser snapshot error: {e}", "duration_seconds": round(time.time() - t0, 3)}


def surf_interact(url: str, steps: list = None, timeout_ms: int = 15000, profile_name: str = "default", channel: str = None, cdp_url: str = None) -> dict:
    """
    Tier 2 Fast Web Automation:
    Supports ARIA ref targets (e.g. {'type': 'click', 'ref': 'e3'}) as well as CSS selectors,
    and returns refreshed [e1]..[eN] interactive refs at completion.
    """
    t0 = time.time()
    url_clean = url.strip() if url else ""
    if url_clean and not url_clean.startswith("http"):
        url_clean = f"https://{url_clean}"

    steps = steps or []
    executed_steps = []
    try:
        def _interact_in_page(page):
            if url_clean:
                page.goto(url_clean, wait_until="domcontentloaded", timeout=timeout_ms)
                executed_steps.append(f"Navigated to {url_clean}")

            has_refs = False
            for step in steps:
                stype = step.get("type", "").lower().strip()
                ref = step.get("ref", "").strip()
                selector = step.get("selector", "")
                val = step.get("value", "")

                if ref and not has_refs:
                    _collect_aria_snapshot(page)
                    has_refs = True
                target_sel = f'[data-tilux-ref="{ref}"]' if ref else selector

                if stype in ["click", "press_button"]:
                    page.locator(target_sel).first.click(timeout=8000)
                    executed_steps.append(f"Clicked: {ref or selector}")
                    has_refs = False
                elif stype in ["fill", "type", "input"]:
                    page.locator(target_sel).first.fill(str(val), timeout=8000)
                    executed_steps.append(f"Filled: {ref or selector}")
                elif stype == "select":
                    page.locator(target_sel).first.select_option(str(val), timeout=8000)
                    executed_steps.append(f"Selected {val} on {ref or selector}")
                elif stype == "hover":
                    page.locator(target_sel).first.hover(timeout=8000)
                    executed_steps.append(f"Hovered: {ref or selector}")
                elif stype == "scroll":
                    delta = -600 if str(val).lower() == "up" else 600
                    page.mouse.wheel(0, delta)
                    executed_steps.append(f"Scrolled {val or 'down'}")
                elif stype == "press":
                    page.keyboard.press(str(val or "Enter"))
                    executed_steps.append(f"Pressed key: {val or 'Enter'}")
                    has_refs = False
                elif stype == "wait":
                    wait_sec = min(float(val or 1.0), 5.0)
                    time.sleep(wait_sec)
                    executed_steps.append(f"Waited {wait_sec}s")
                elif stype == "wait_selector":
                    page.wait_for_selector(target_sel, timeout=8000)
                    executed_steps.append(f"Waited for selector: {ref or selector}")

            snap = _collect_aria_snapshot(page)
            return {
                "status": "success",
                "title": page.title(),
                "current_url": page.url,
                "executed_steps": executed_steps,
                "interactive_refs": snap.get("refs", []),
                "duration_seconds": round(time.time() - t0, 3)
            }

        return _BROWSER_MANAGER.run_with_page(profile_name, channel, _interact_in_page, cdp_url=cdp_url)
    except Exception as e:
        return {
            "status": "error",
            "executed_steps": executed_steps,
            "message": f"Browser interaction error: {str(e)}",
            "duration_seconds": round(time.time() - t0, 3)
        }

def run_browser_task(payload: dict) -> dict:
    """
    Unified entrypoint for category task routing and fast browser surfing.
    Compatible across Windows, macOS, and Linux.
    """
    action = payload.get("action", "").lower().strip()
    query_or_url = payload.get("query_or_url") or payload.get("url") or payload.get("query") or ""
    steps = payload.get("steps") or payload.get("interaction_steps") or []
    prof = payload.get("profile_name") or payload.get("user_profile") or "default"
    ch = payload.get("channel") or payload.get("browser_channel")
    cdp = payload.get("cdp_url")

    if action in ["search", "google", "find"]:
        return surf_search(query_or_url, max_results=payload.get("max_results", 5))
    elif action in ["read", "fetch", "scrape", "get"]:
        return surf_read(query_or_url, max_chars=payload.get("max_chars", 6000))
    elif action in ["snapshot", "inspect", "aria", "elements"]:
        return surf_snapshot(query_or_url, profile_name=prof, channel=ch, cdp_url=cdp, timeout_ms=payload.get("timeout_ms", 15000))
    elif action in ["interact", "automate", "click", "fill"]:
        return surf_interact(query_or_url, steps=steps, timeout_ms=payload.get("timeout_ms", 15000), profile_name=prof, channel=ch, cdp_url=cdp)
    else:
        if query_or_url.startswith("http://") or query_or_url.startswith("https://") or ("." in query_or_url and "/" in query_or_url):
            return surf_read(query_or_url)
        else:
            return surf_search(query_or_url)
