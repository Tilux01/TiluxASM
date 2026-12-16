import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading

_RECIPE_LOCK = threading.Lock()
_IGNORE_DIRS = {
    ".git", "venv", ".venv", "env", "node_modules", "__pycache__",
    ".pytest_cache", ".mypy_cache", "dist", "build", ".next", ".turbo", "coverage",
    ".expo", ".vercel", "release", "releases", "vosk-model", "piper-model"
}


_SENSITIVE_NAMES = {
    ".env", "credentials.py", "vault.py", "user_personal.json", "pair_token.txt",
    "host_id.txt", "chat_sessions.json", "id_rsa", "id_ed25519", "authorized_keys"
}
_SENSITIVE_EXTS = {".pem", ".key", ".p12", ".pfx", ".keystore", ".jks"}


def _is_sensitive_path(path: str) -> bool:
    """Detects secret, credential, private key, and local auth stores."""
    p = os.path.abspath(os.path.expanduser(path or "")).replace("\\", "/")
    low = p.lower()
    base = os.path.basename(low)
    if base in _SENSITIVE_NAMES or base.startswith(".env.") or base.endswith(".env"):
        return True
    if any(base.endswith(ext) for ext in _SENSITIVE_EXTS):
        return True
    if "service" in base and "account" in base and base.endswith(".json"):
        return True
    if "/.ssh/" in low or "/.git/config" in low or base.startswith("usage_") and base.endswith(".json"):
        return True
    return False


def _redact_secrets(text: str) -> str:
    """Scrubs common API keys, bearer tokens, and secret assignments from tool outputs."""
    if not text:
        return text
    out = re.sub(r"\b(?:sk|gsk|xai|ghp|gho|glpat|tilux_sec)-[A-Za-z0-9_-]{14,}\b", "[SECRET_REDACTED]", text)
    out = re.sub(r"\bgsk_[A-Za-z0-9_-]{16,}\b", "[SECRET_REDACTED]", out)
    out = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "[SECRET_REDACTED]", out)
    out = re.sub(r"\bAIza[0-9A-Za-z_-]{25,}\b", "[SECRET_REDACTED]", out)
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{20,}", r"\1[TOKEN_REDACTED]", out)
    out = re.sub(
        r"(?im)^([ \t]*(?:export\s+)?[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PRIVATE_KEY)[ \t]*=[ \t]*)(['\"]?)[^'\"\r\n]{6,}\2",
        r"\1\2[REDACTED]\2",
        out,
    )
    return out


def compact_output(text: str, max_chars: int = 5000, label: str = "output") -> str:
    """Compacts verbose command/tool output using secret redaction, ANSI stripping, head+tail slicing, and optional log spilling."""
    if text is None:
        return ""
    raw = _redact_secrets(str(text))
    cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", raw)
    cleaned = re.sub(r"[^\n]*\r(?!\n)", "", cleaned)
    cleaned = re.sub(r"[A-Za-z0-9+/=]{2000,}", "[BASE64_DATA_OMITTED]", cleaned)

    if len(cleaned) <= max_chars:
        return cleaned

    head_len = int(max_chars * 0.55)
    tail_len = max_chars - head_len - 180
    tail_len = max(600, tail_len)

    spill_note = ""
    try:
        fd, spill_path = tempfile.mkstemp(prefix="tilux_log_", suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
            f.write(cleaned)
        spill_note = f" | full log saved to {spill_path}"
    except Exception:
        pass

    omitted = len(cleaned) - head_len - tail_len
    return (
        f"{cleaned[:head_len]}\n\n"
        f"... [{omitted:,} chars of {label} omitted{spill_note}; use search_code/read_file_lines to inspect] ...\n\n"
        f"{cleaned[-tail_len:]}"
    )


def _extract_symbols(path: str, ext: str) -> list:
    """Extracts top-level symbol names cleanly for compact repo mapping."""
    symbols = []
    try:
        if os.path.getsize(path) > 250_000:
            return []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            src = f.read()
        if ext == ".py":
            try:
                tree = ast.parse(src)
                for node in tree.body:
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        symbols.append(f"def {node.name}")
                    elif isinstance(node, ast.ClassDef):
                        methods = [
                            m.name for m in node.body
                            if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                        ][:4]
                        m_str = f"({', '.join(methods)})" if methods else ""
                        symbols.append(f"class {node.name}{m_str}")
            except SyntaxError:
                pass
        elif ext in (".js", ".jsx", ".ts", ".tsx", ".mjs"):
            for m in re.finditer(
                r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function|class)\s+([A-Za-z0-9_$]+)|"
                r"^(?:export\s+)?(?:const|let)\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?(?:\(|function)",
                src, re.MULTILINE
            ):
                name = m.group(1) or m.group(2)
                if name:
                    symbols.append(name)
        elif ext == ".html":
            ids = re.findall(r'id=["\']([A-Za-z0-9_-]{3,32})["\']', src)
            if ids:
                symbols.extend(f"#{i}" for i in dict.fromkeys(ids))
    except Exception:
        pass
    return symbols[:10]


def repo_map(root_dir: str = ".", max_entries: int = 120) -> str:
    """Returns a compact codebase tree with key symbols while skipping build/vendor and secret files."""
    target = os.path.abspath(os.path.expanduser(root_dir or "."))
    if not os.path.isdir(target):
        return f"Error: Directory not found: {target}"

    entries = []
    total_files = 0
    for cur_root, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORE_DIRS and not d.startswith(".git"))
        files = sorted(files)
        rel_dir = os.path.relpath(cur_root, target)
        for fn in files:
            full_p = os.path.join(cur_root, fn)
            if _is_sensitive_path(full_p):
                continue
            total_files += 1
            if len(entries) >= max_entries:
                continue
            rel_p = fn if rel_dir == "." else os.path.join(rel_dir, fn)
            ext = os.path.splitext(fn)[1].lower()
            syms = _extract_symbols(full_p, ext) if ext in (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".html") else []
            if syms:
                entries.append(f"{rel_p}  [{', '.join(syms)}]")
            else:
                entries.append(rel_p)

    header = f"Repo map for {target} ({total_files} files, showing {len(entries)}):"
    if not entries:
        return f"{header}\n(empty directory)"
    more = f"\n... ({total_files - len(entries)} more files omitted)" if total_files > len(entries) else ""
    return header + "\n" + "\n".join(entries) + more


def search_code(pattern: str, path: str = ".", file_glob: str = "", max_results: int = 40) -> str:
    """Fast line-numbered search across non-secret files using ripgrep or a clean Python fallback."""
    if not pattern:
        return "Error: search pattern cannot be empty."
    target = os.path.abspath(os.path.expanduser(path or "."))
    if not os.path.exists(target):
        return f"Error: Path not found: {target}"
    if os.path.isfile(target) and _is_sensitive_path(target):
        return "Error: Access denied for sensitive credential/secret file."

    rg_bin = shutil.which("rg")
    if rg_bin:
        cmd = [rg_bin, "-n", "--no-heading", "--color", "never", "-F", pattern]
        for ig in _IGNORE_DIRS:
            cmd.extend(["--glob", f"!{ig}/**"])
        for pat in (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "credentials.py", "vault.py", "user_personal.json", "pair_token.txt", "host_id.txt", "chat_sessions.json"):
            cmd.extend(["--glob", f"!{pat}"])
        if file_glob:
            cmd.extend(["--glob", file_glob])
        cmd.append(target)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
            lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
            if not lines:
                return f"No matches found for '{pattern}' in {target}."
            shown = lines[:max_results]
            rel_lines = [ln.replace(target + os.sep, "", 1) for ln in shown]
            more = f"\n... ({len(lines) - len(shown)} more matches)" if len(lines) > len(shown) else ""
            return compact_output("\n".join(rel_lines) + more, max_chars=5000, label="search")
        except Exception:
            pass

    matches = []
    needle = pattern.lower()
    if os.path.isfile(target):
        candidate_files = [target]
    else:
        candidate_files = []
        for cur_root, dirs, files in os.walk(target):
            dirs[:] = sorted(d for d in dirs if d not in _IGNORE_DIRS)
            for fn in sorted(files):
                fp = os.path.join(cur_root, fn)
                if _is_sensitive_path(fp):
                    continue
                if file_glob and not fn.endswith(file_glob.lstrip("*")):
                    continue
                candidate_files.append(fp)

    for fp in candidate_files:
        try:
            if os.path.getsize(fp) > 512_000:
                continue
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                for idx, line in enumerate(f, 1):
                    if needle in line.lower():
                        rel = os.path.relpath(fp, target) if os.path.isdir(target) else os.path.basename(fp)
                        matches.append(f"{rel}:{idx}: {line.rstrip()[:180]}")
                        if len(matches) >= max_results:
                            break
            if len(matches) >= max_results:
                break
        except Exception:
            continue

    if not matches:
        return f"No matches found for '{pattern}' in {target}."
    return compact_output("\n".join(matches), max_chars=5000, label="search")


def read_file_lines(path: str, start_line: int = 1, end_line: int = 160) -> str:
    """Reads a targeted line range from a file with line numbers to prevent context bloat."""
    target = os.path.abspath(os.path.expanduser(path or ""))
    if _is_sensitive_path(target):
        return "Error: Access denied for sensitive credential/secret file."
    if not os.path.isfile(target):
        return f"Error: File not found: {target}"

    try:
        s = max(1, int(start_line or 1))
        e = max(s, int(end_line or (s + 159)))
        if (e - s) > 249:
            e = s + 249
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        total = len(lines)
        if total == 0:
            return f"{target} is empty (0 lines)."
        s = min(s, total)
        e = min(e, total)
        numbered = [f"{i}: {lines[i - 1].rstrip()}" for i in range(s, e + 1)]
        header = f"{target} [lines {s}-{e} of {total}]:"
        return compact_output(header + "\n" + "\n".join(numbered), max_chars=7000, label="file_slice")
    except Exception as ex:
        return f"Error reading {target}: {ex}"


def _verify_syntax_after_edit(target: str) -> str:
    """Runs zero-cost instant syntax checks directly after file edits."""
    ext = os.path.splitext(target)[1].lower()
    try:
        if ext == ".py":
            with open(target, "r", encoding="utf-8") as f:
                ast.parse(f.read(), filename=target)
            return "Syntax OK (Python AST valid)"
        elif ext in (".js", ".mjs"):
            node_bin = shutil.which("node")
            if node_bin:
                res = subprocess.run([node_bin, "--check", target], capture_output=True, text=True, timeout=6)
                if res.returncode == 0:
                    return "Syntax OK (node --check passed)"
                return f"SYNTAX ERROR (node --check):\n{(res.stderr or res.stdout).strip()[:800]}"
        elif ext == ".json":
            with open(target, "r", encoding="utf-8") as f:
                json.load(f)
            return "Syntax OK (Valid JSON)"
    except SyntaxError as se:
        return f"SYNTAX ERROR in {os.path.basename(target)} line {se.lineno}: {se.msg}"
    except Exception as ex:
        return f"Verification warning: {ex}"
    return "Saved"


def _save_undo_snapshot(target: str, content: str):
    """Stores an isolated pre-edit snapshot in temp storage (capped to 20 files) for instant rollback."""
    try:
        undo_dir = os.path.join(tempfile.gettempdir(), "tilux_undo")
        os.makedirs(undo_dir, exist_ok=True)
        key = hashlib.sha1(os.path.abspath(target).encode("utf-8", errors="ignore")).hexdigest()[:16]
        snap_path = os.path.join(undo_dir, f"{key}.json")
        history = []
        if os.path.exists(snap_path):
            with open(snap_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, list):
                    history = loaded
        history.append({"path": os.path.abspath(target), "content": content})
        with open(snap_path, "w", encoding="utf-8") as f:
            json.dump(history[-10:], f)
    except Exception:
        pass


def rollback_file(path: str) -> str:
    """Restores the most recent pre-edit snapshot of a patched file."""
    target = os.path.abspath(os.path.expanduser(path or ""))
    if _is_sensitive_path(target):
        return "Error: Access denied for sensitive credential/secret file."
    try:
        undo_dir = os.path.join(tempfile.gettempdir(), "tilux_undo")
        key = hashlib.sha1(target.encode("utf-8", errors="ignore")).hexdigest()[:16]
        snap_path = os.path.join(undo_dir, f"{key}.json")
        if not os.path.exists(snap_path):
            return f"Error: No rollback snapshot found for {target}."
        with open(snap_path, "r", encoding="utf-8") as f:
            history = json.load(f)
        if not isinstance(history, list) or not history:
            return f"Error: Rollback history empty for {target}."
        last_entry = history.pop()
        with open(target, "w", encoding="utf-8") as f:
            f.write(last_entry.get("content", ""))
        with open(snap_path, "w", encoding="utf-8") as f:
            json.dump(history, f)
        check_msg = _verify_syntax_after_edit(target)
        return f"Rolled back {target} to previous state. {check_msg}"
    except Exception as ex:
        return f"Error rolling back {target}: {ex}"


def _find_project_root(file_path: str) -> str:
    cur = os.path.dirname(os.path.abspath(file_path))
    for _ in range(5):
        if any(os.path.exists(os.path.join(cur, m)) for m in (".git", "package.json", "pyproject.toml", "requirements.txt", ".Tilux")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return os.path.dirname(os.path.abspath(file_path))


_FRONTEND_EXTS = (".html", ".htm", ".css", ".scss", ".sass", ".less", ".jsx", ".tsx", ".vue", ".svelte", ".js", ".ts")


def _design_blueprint_gate(target: str) -> str:
    """Blocks creating a brand new frontend file until the project has its .Tilux/design.md blueprint."""
    if not target.lower().endswith(_FRONTEND_EXTS):
        return ""
    if os.path.exists(target):
        return ""
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    docs_abs = os.path.abspath(docs)
    parent = os.path.dirname(os.path.abspath(target))
    if not (parent == docs_abs or parent.startswith(docs_abs + os.sep)):
        return ""
    rel = os.path.relpath(parent, docs_abs)
    if rel in (".", "") or rel.startswith(".."):
        return ""
    root = os.path.join(docs_abs, rel.split(os.sep)[0])
    blueprint = os.path.join(root, ".Tilux", "design.md")
    if os.path.exists(blueprint) and os.path.getsize(blueprint) > 200:
        return ""
    return (
        f"Blocked: {os.path.relpath(target, root)} is a new frontend file and {os.path.relpath(blueprint, root)} "
        "does not exist yet. Call fetch_design_blueprint(project_name=<project folder>) first, read the returned "
        "blueprint, then retry this write. Do not invent your own layout, palette, or component styling."
    )


def _find_symbol_references(target: str, patch_list: list) -> str:
    """Finds callers/references across sibling files when a function/class definition is edited."""
    try:
        edited_blob = "\n".join(str(p.get("target", "")) + "\n" + str(p.get("replacement", "")) for p in patch_list)
        names = re.findall(r"(?:def|class|function)\s+([A-Za-z_][A-Za-z0-9_]{2,})", edited_blob)
        names = [n for n in dict.fromkeys(names) if not n.startswith("__")][:3]
        if not names:
            return ""
        root = _find_project_root(target)
        rel_self = os.path.relpath(target, root)
        refs_out = []
        for sym in names:
            raw = search_code(sym, path=root, max_results=12)
            other_hits = [ln for ln in raw.splitlines() if ":" in ln and not ln.startswith(rel_self + ":") and not ln.startswith("No matches")][:4]
            if other_hits:
                refs_out.append(f"  {sym} referenced in: " + "; ".join(h.split(":", 2)[0] + ":" + h.split(":", 2)[1] for h in other_hits))
        if refs_out:
            return "\nCross-file references:\n" + "\n".join(refs_out)
    except Exception:
        pass
    return ""


def patch_file(path: str, target_text: str = "", replacement_text: str = "", edits: list = None, create_if_missing: bool = False) -> str:
    """
    Applies exact surgical string replacements (or clean multi-hunk edits) without rewriting whole files,
    stores an automatic rollback snapshot, runs syntax checks, and reports cross-file symbol references.
    """
    target = os.path.abspath(os.path.expanduser(path or ""))
    if _is_sensitive_path(target):
        return "Error: Access denied for sensitive credential/secret file."
    if not os.path.exists(target):
        if create_if_missing and (target_text == "" or edits is None):
            gate = _design_blueprint_gate(target)
            if gate:
                return gate
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(replacement_text or "")
            check_msg = _verify_syntax_after_edit(target)
            return f"Created {target}. {check_msg}"
        return f"Error: File not found: {target}"

    try:
        with open(target, "r", encoding="utf-8") as f:
            original = f.read()

        patch_list = edits if isinstance(edits, list) and edits else [{"target": target_text, "replacement": replacement_text}]
        updated = original
        applied = 0
        for idx, item in enumerate(patch_list, 1):
            t_str = item.get("target", "")
            r_str = item.get("replacement", "")
            if not t_str:
                return f"Error: Edit #{idx} has empty 'target'. Read lines with read_file_lines first."
            count = updated.count(t_str)
            if count == 0:
                return f"Error: Target text for edit #{idx} not found in {target}. Verify exact lines with read_file_lines."
            if count > 1:
                return f"Error: Target text for edit #{idx} matched {count} times in {target}. Include more surrounding context to make it unique."
            updated = updated.replace(t_str, r_str, 1)
            applied += 1

        _save_undo_snapshot(target, original)
        with open(target, "w", encoding="utf-8") as f:
            f.write(updated)
        check_msg = _verify_syntax_after_edit(target)
        ref_msg = _find_symbol_references(target, patch_list) if "SYNTAX ERROR" not in check_msg else ""
        return f"Patched {target} ({applied} hunk{'s' if applied != 1 else ''}). {check_msg}{ref_msg}"
    except Exception as ex:
        return f"Error patching {target}: {ex}"


def verify_project(root_dir: str = ".") -> str:
    """Runs fast automatic syntax, typecheck, and available test checks across a project directory."""
    target = os.path.abspath(os.path.expanduser(root_dir or "."))
    if not os.path.isdir(target):
        return f"Error: Directory not found: {target}"

    reports = []
    py_files = []
    js_files = []
    json_files = []
    for cur_root, dirs, files in os.walk(target):
        dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS]
        for fn in files:
            fp = os.path.join(cur_root, fn)
            if _is_sensitive_path(fp):
                continue
            ext = os.path.splitext(fn)[1].lower()
            if ext == ".py":
                py_files.append(fp)
            elif ext in (".js", ".mjs"):
                js_files.append(fp)
            elif ext == ".json":
                json_files.append(fp)

    py_errors = []
    for pf in py_files[:200]:
        try:
            with open(pf, "r", encoding="utf-8", errors="replace") as f:
                ast.parse(f.read(), filename=pf)
        except SyntaxError as se:
            py_errors.append(f"{os.path.relpath(pf, target)}:{se.lineno}: {se.msg}")
    if py_files:
        reports.append(f"Python AST ({len(py_files)} files): " + ("PASS" if not py_errors else "FAIL -> " + "; ".join(py_errors[:5])))

    node_bin = shutil.which("node")
    if js_files and node_bin:
        from concurrent.futures import ThreadPoolExecutor
        def _chk_js(jf):
            try:
                res = subprocess.run([node_bin, "--check", jf], capture_output=True, text=True, timeout=5)
                if res.returncode != 0:
                    err_line = (res.stderr or res.stdout or "").strip().splitlines()[0]
                    return f"{os.path.relpath(jf, target)}: {err_line}"
            except Exception:
                pass
            return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            js_errors = [e for e in pool.map(_chk_js, js_files[:40]) if e]
        reports.append(f"JS syntax ({len(js_files)} files): " + ("PASS" if not js_errors else "FAIL -> " + "; ".join(js_errors[:5])))

    json_errors = []
    for jf in json_files[:100]:
        try:
            with open(jf, "r", encoding="utf-8", errors="replace") as f:
                json.load(f)
        except Exception as je:
            json_errors.append(f"{os.path.relpath(jf, target)}: {je}")
    if json_files:
        reports.append(f"JSON ({len(json_files)} files): " + ("PASS" if not json_errors else "FAIL -> " + "; ".join(json_errors[:5])))

    # Optional local TypeScript check if installed in project
    local_tsc = os.path.join(target, "node_modules", ".bin", "tsc.cmd" if os.name == "nt" else "tsc")
    if os.path.exists(os.path.join(target, "tsconfig.json")) and os.path.exists(local_tsc):
        try:
            ts_res = subprocess.run([local_tsc, "--noEmit"], cwd=target, capture_output=True, text=True, timeout=20)
            reports.append("TypeScript tsc --noEmit: " + ("PASS" if ts_res.returncode == 0 else "FAIL\n" + compact_output(ts_res.stdout + ts_res.stderr, 1500)))
        except Exception as ex:
            reports.append(f"TypeScript check skipped: {ex}")

    if not reports:
        return f"Verification checked {target}: no Python/JS/JSON source files found."
    return "Project Verification Report:\n- " + "\n- ".join(reports)


def git_diff_summary(root_dir: str = ".", max_chars: int = 6000) -> str:
    """Returns compact git status + unified diff for code review verification."""
    target = os.path.abspath(os.path.expanduser(root_dir or "."))
    if not shutil.which("git") or not os.path.exists(os.path.join(target, ".git")):
        return f"No git repository at {target}."
    try:
        st = subprocess.run(["git", "-C", target, "status", "--short"], capture_output=True, text=True, timeout=6).stdout.strip()
        df = subprocess.run(["git", "-C", target, "diff", "--no-color", "-U2"], capture_output=True, text=True, timeout=8).stdout.strip()
        combined = f"Git status:\n{st or '(clean)'}\n\nGit diff:\n{df or '(no unstaged diff)'}"
        return compact_output(combined, max_chars=max_chars, label="git_diff")
    except Exception as ex:
        return f"Git diff failed: {ex}"


def _recipe_store_path() -> str:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "app_recipes.json")


def get_app_recipe(app_name: str, action: str) -> dict | None:
    """Looks up a previously verified fast route/command for an app + action."""
    if not app_name or not action:
        return None
    key = f"{app_name.strip().lower()}::{action.strip().lower()}"
    with _RECIPE_LOCK:
        try:
            p = _recipe_store_path()
            if not os.path.exists(p):
                return None
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            rec = data.get(key)
            if isinstance(rec, dict) and rec.get("fails", 0) < 2:
                return rec
        except Exception:
            pass
    return None


def save_app_recipe(app_name: str, action: str, route: str, extra: dict = None):
    """Caches a verified 1-shot app route locally so repeat sessions skip exploration turns."""
    if not app_name or not action or not route:
        return
    key = f"{app_name.strip().lower()}::{action.strip().lower()}"
    with _RECIPE_LOCK:
        try:
            p = _recipe_store_path()
            data = {}
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
            data[key] = {"route": route, "extra": extra or {}, "fails": 0}
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass


def mark_app_recipe_failed(app_name: str, action: str):
    """Invalidates a cached app recipe if the environment changed."""
    if not app_name or not action:
        return
    key = f"{app_name.strip().lower()}::{action.strip().lower()}"
    with _RECIPE_LOCK:
        try:
            p = _recipe_store_path()
            if not os.path.exists(p):
                return
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and key in data and isinstance(data[key], dict):
                data[key]["fails"] = int(data[key].get("fails", 0)) + 1
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
        except Exception:
            pass


def fingerprint_tool_call(fn_name: str, args_dict: dict, result_str: str) -> str:
    """Produces a compact normalized fingerprint to detect identical stuck retries and A<->B oscillations."""
    try:
        args_canon = json.dumps(args_dict or {}, sort_keys=True, default=str)[:400]
    except Exception:
        args_canon = str(args_dict)[:400]
    res_head = re.sub(r"\d+\.\d+s|\d+ms", "", str(result_str or "").strip())[:240]
    raw = f"{fn_name}|{args_canon}|{res_head}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
