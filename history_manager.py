import os
import json
import time
import datetime
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TILUX_USER_DATA_DIR") or BASE_DIR
HISTORY_FILE = os.path.join(DATA_DIR, "chat_sessions.json")

MAX_STORED_SESSIONS = 120
KEEP_FULL_EVENTS_SESSIONS = 15

class HistoryManager:
    def __init__(self, filepath=HISTORY_FILE):
        self._lock = threading.RLock()
        self.filepath = filepath
        self.current_session_id = None
        self.sessions = self._load()
        self._prune_sessions()

    def _load(self):
        with self._lock:
            target = self.filepath
            if not os.path.exists(target):
                cand = os.path.join(BASE_DIR, "chat_sessions.json")
                if os.path.exists(cand):
                    target = cand
            if os.path.exists(target):
                try:
                    with open(target, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception as e:
                    print(f"[HistoryManager Load Error] {e}")
            return []

    def _prune_sessions(self):
        """Cap stored conversation count and trim verbose old tool event blobs to keep startup fast."""
        with self._lock:
            if not isinstance(self.sessions, list):
                self.sessions = []
                return
            if len(self.sessions) > MAX_STORED_SESSIONS:
                cur_id = getattr(self, "current_session_id", None)
                def _sort_key(s):
                    ts = float(s.get("updated_at_ts") or 0)
                    if ts > 1e11:
                        ts /= 1000.0
                    return ts
                self.sessions.sort(key=_sort_key, reverse=True)
                kept = []
                for idx, s in enumerate(self.sessions):
                    if idx < MAX_STORED_SESSIONS or (cur_id and s.get("id") == cur_id):
                        kept.append(s)
                self.sessions = kept

            for idx, s in enumerate(self.sessions):
                if idx >= KEEP_FULL_EVENTS_SESSIONS:
                    for msg in s.get("messages", []):
                        ev_list = msg.get("events")
                        if isinstance(ev_list, list) and ev_list:
                            for ev in ev_list:
                                if isinstance(ev, dict) and isinstance(ev.get("content"), str) and len(ev["content"]) > 600:
                                    ev["content"] = ev["content"][:400] + "... [archived]"

    def _save(self):
        with self._lock:
            try:
                self._prune_sessions()
                os.makedirs(os.path.dirname(self.filepath) or ".", exist_ok=True)
                tmp_path = self.filepath + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(self.sessions, f, indent=2, ensure_ascii=False)
                os.replace(tmp_path, self.filepath)
            except Exception as e:
                print(f"[HistoryManager Save Error] {e}")

    def list_sessions(self):
        with self._lock:
            seen = set()
            result = []
            for s in self.sessions:
                sid = str(s.get("id", ""))
                msgs = s.get("messages", [])
                if sid and sid not in seen and len(msgs) > 0:
                    seen.add(sid)
                    updated_ts = s.get("updated_at_ts", 0)
                    if not updated_ts:
                        try:
                            raw_num = float(sid.replace("session_", ""))
                            updated_ts = raw_num / 1000.0 if raw_num > 1e11 else raw_num
                        except Exception:
                            updated_ts = 0
                    else:
                        if updated_ts > 1e11:
                            updated_ts = updated_ts / 1000.0

                    result.append({
                        "id": sid,
                        "title": s.get("title", "New Conversation"),
                        "timestamp": s.get("timestamp", ""),
                        "message_count": len(msgs),
                        "updated_at_ts": updated_ts
                    })
            result.sort(key=lambda x: x["updated_at_ts"], reverse=True)
            return result

    def get_raw_session(self, session_id):
        with self._lock:
            for s in self.sessions:
                if s["id"] == session_id:
                    return s
            return None

    def get_session(self, session_id, check_abrupt=False):
        with self._lock:
            for s in self.sessions:
                if s["id"] == session_id:
                    # If session ended abruptly while user message was pending (e.g. app closed)
                    msgs = s.get("messages", [])
                    if check_abrupt and msgs and msgs[-1].get("sender") == "User":
                        msgs.append({
                            "sender": "AI",
                            "text": "Stopped by user.",
                            "timestamp": time.strftime("%H:%M"),
                            "events": [],
                            "attachments": []
                        })
                        self._save()
                    return s
            return None

    def start_new_session(self):
        with self._lock:
            new_id = f"session_{int(time.time() * 1000)}"
            self.current_session_id = new_id
            return new_id

    def _generate_title_from_text(self, text):
        if not text:
            return "New Conversation"
        import re
        # Remove attached file blocks, image tags, and HTML tags
        clean = re.sub(r'--- Attached File:.*?---', '', text, flags=re.DOTALL)
        clean = re.sub(r'\[Image uploaded:.*?\]', '', clean)
        clean = re.sub(r'<[^>]+>', '', clean)
        clean = clean.strip()
        if not clean:
            return "Attachment / Image"
            
        first_line = clean.split('\n')[0].strip()
        if len(first_line) <= 35:
            return first_line.capitalize()
            
        # Clean trim to nearest word boundary under 35 chars
        trimmed = first_line[:35]
        last_space = trimmed.rfind(' ')
        if last_space > 10:
            trimmed = trimmed[:last_space]
        return (trimmed + "...").capitalize()

    def add_message(self, session_id, sender, text, events=None, attachments=None, worked_for=None):
        with self._lock:
            if not session_id:
                session_id = self.start_new_session()
                
            session = self.get_session(session_id)
            now_str = datetime.datetime.now().strftime("%b %d, %H:%M")
            now_ts = time.time()
            
            if not session:
                title = self._generate_title_from_text(text) if sender == "User" else "New Conversation"
                session = {
                    "id": session_id,
                    "title": title,
                    "timestamp": now_str,
                    "updated_at_ts": now_ts,
                    "messages": []
                }
                self.sessions.append(session)
            else:
                if (session.get("title") == "New Conversation" or not session.get("title")) and sender == "User":
                    session["title"] = self._generate_title_from_text(text)
                session["timestamp"] = now_str
                session["updated_at_ts"] = now_ts
                
            msg = {
                "sender": sender,
                "text": text,
                "timestamp": time.strftime("%H:%M"),
                "events": events or [],
                "attachments": attachments or []
            }
            if worked_for:
                msg["worked_for"] = worked_for
            session["messages"].append(msg)
            self._save()
            return session_id

    def truncate_session(self, session_id, message_index):
        with self._lock:
            for s in self.sessions:
                if s["id"] == session_id:
                    try:
                        idx = int(message_index)
                        msgs = s.get("messages", [])
                        if 0 <= idx < len(msgs):
                            s["messages"] = msgs[:idx]
                            now_str = datetime.datetime.now().strftime("%b %d, %H:%M")
                            s["timestamp"] = now_str
                            s["updated_at_ts"] = time.time()
                            if idx == 0:
                                s["title"] = "New Conversation"
                            self._save()
                            return True
                    except Exception as e:
                        print(f"[HistoryManager Truncate Error] {e}")
                    return False
            return False

    def delete_session(self, session_id):
        with self._lock:
            self.sessions = [s for s in self.sessions if s["id"] != session_id]
            if self.current_session_id == session_id:
                self.current_session_id = None
            self._save()
            return True

history_manager = HistoryManager()
