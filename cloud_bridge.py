import os
import time
import json
import urllib.request
import urllib.parse
import threading

DEFAULT_STATE_ENDPOINT = os.getenv("TILUX_STATE_ENDPOINT", "https://tiluxasm-default-rtdb.firebaseio.com")

class CloudBridge:
    def __init__(self, endpoint_url=DEFAULT_STATE_ENDPOINT):
        self.endpoint_url = endpoint_url.rstrip('/')
        self.last_synced_url = None
        self.active_user = (os.getenv("TILUX_USER_ID") or "").strip() or self._load_persisted_user_id()
        self.id_token = None
        self.brain_ref = None

    def _load_persisted_user_id(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
        for cand in [os.path.join(data_dir, "user_personal.json"), os.path.join(base_dir, "user_personal.json")]:
            if os.path.exists(cand):
                try:
                    with open(cand, "r", encoding="utf-8") as f:
                        uid = (json.load(f).get("uid") or "").strip()
                        if uid:
                            return uid
                except Exception:
                    pass
        return "default_user"

    def _sanitize_user_id(self, user_id):
        return user_id.replace('.', '_').replace('@', '_at_').replace('$', '_').replace('#', '_').replace('[', '_').replace(']', '_')

    def sync_host_state(self, host_id, pair_token, tunnel_url, pc_name=None, wake_token=None, local_url=None):
        if not host_id or str(host_id).startswith("otp_"):
            return False

        endpoint = f"{self.endpoint_url}/hosts/{host_id}.json"
        is_https_tunnel = bool(tunnel_url and str(tunnel_url).startswith("https://"))
        resolved_local = local_url or (tunnel_url if not is_https_tunnel else "")
        payload = {
            "host_id": host_id,
            "wake_token": wake_token or "",
            "is_online": True,
            "last_seen": int(time.time()),
            "pc_name": pc_name or os.getenv("COMPUTERNAME") or os.getenv("HOSTNAME") or "Tilux-PC",
            # Clear stale tunnel_url explicitly whenever the HTTPS tunnel goes down
            "tunnel_url": tunnel_url if is_https_tunnel else "",
        }
        if resolved_local:
            payload["local_url"] = resolved_local
        elif tunnel_url:
            payload["local_url"] = tunnel_url

        try:
            data = json.dumps(payload).encode('utf-8')
            req = urllib.request.Request(endpoint, data=data, method='PATCH')
            req.add_header('Content-Type', 'application/json')

            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status in (200, 204):
                    self.last_synced_url = tunnel_url
                    return True
        except Exception:
            return False
        return False

    def sync_settings(self, host_id, settings):
        if not host_id or str(host_id).startswith("otp_") or not settings:
            return False
        try:
            sensitive = {"sudo_password", "password", "api_key", "code", "expires_at"}
            safe_settings = {k: v for k, v in settings.items() if k not in sensitive}
            endpoint = f"{self.endpoint_url}/hosts/{host_id}/settings.json"
            data = json.dumps(safe_settings).encode('utf-8')
            req = urllib.request.Request(endpoint, data=data, method='PATCH')
            req.add_header('Content-Type', 'application/json')
            urllib.request.urlopen(req, timeout=5)
            return True
        except Exception:
            return False

    def set_active_user(self, user_id, id_token=None):
        self.active_user = (user_id or "").strip() or "default_user"
        if id_token is not None:
            self.id_token = id_token

    def sync_usage_and_billing(self, host_id, usage_data):
        if not usage_data or not isinstance(usage_data, dict):
            return False
        try:
            if self.active_user and self.active_user != "default_user":
                user_slug = self._sanitize_user_id(self.active_user)
                data_user = json.dumps(usage_data).encode('utf-8')
                u_ep = f"{self.endpoint_url}/users/{user_slug}/usage.json"
                if getattr(self, "id_token", None):
                    u_ep += f"?auth={self.id_token}"
                req_u = urllib.request.Request(u_ep, data=data_user, method='PATCH')
                req_u.add_header('Content-Type', 'application/json')
                urllib.request.urlopen(req_u, timeout=5)
                return True
            elif host_id:
                endpoint = f"{self.endpoint_url}/hosts/{host_id}/usage.json"
                data = json.dumps(usage_data).encode('utf-8')
                req = urllib.request.Request(endpoint, data=data, method='PATCH')
                req.add_header('Content-Type', 'application/json')
                urllib.request.urlopen(req, timeout=5)
                return True
        except Exception:
            return False
        return False

    def fetch_usage_and_billing(self, host_id):
        try:
            if self.active_user and self.active_user != "default_user":
                user_slug = self._sanitize_user_id(self.active_user)
                for node in ["billing", "usage"]:
                    u_ep = f"{self.endpoint_url}/users/{user_slug}/{node}.json"
                    if getattr(self, "id_token", None):
                        u_ep += f"?auth={self.id_token}"
                    req_u = urllib.request.Request(u_ep, method='GET')
                    try:
                        with urllib.request.urlopen(req_u, timeout=5) as resp:
                            if resp.status == 200:
                                data = json.loads(resp.read().decode('utf-8'))
                                if data and isinstance(data, dict):
                                    return data
                    except Exception:
                        pass

            if host_id:
                endpoint = f"{self.endpoint_url}/hosts/{host_id}/usage.json"
                req = urllib.request.Request(endpoint, method='GET')
                with urllib.request.urlopen(req, timeout=5) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode('utf-8'))
                        if data and isinstance(data, dict):
                            return data
        except Exception:
            pass
        return None

    def sync_tunnel_url(self, tunnel_url, user_id=None, auth_token=None, pairing_token=None, host_id=None):
        if host_id:
            return self.sync_host_state(host_id, pairing_token, tunnel_url)
        if user_id:
            self.active_user = user_id

        user_slug = self._sanitize_user_id(self.active_user)
        endpoint = f"{self.endpoint_url}/users/{user_slug}/device.json"
        
        if auth_token:
            endpoint += f"?auth={auth_token}"

        payload = {
            "tunnel_url": tunnel_url or "",
            "local_url": tunnel_url or "",
            "is_online": True,
            "last_seen": int(time.time()),
            "pc_name": os.getenv("COMPUTERNAME") or os.getenv("HOSTNAME") or "Tilux-PC"
        }
        if pairing_token:
            payload["pairing_token"] = pairing_token

        try:
            data = json.dumps(payload).encode('utf-8')
            req = urllib.request.Request(endpoint, data=data, method='PATCH')
            req.add_header('Content-Type', 'application/json')
            
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status in (200, 204):
                    self.last_synced_url = tunnel_url
                    return True
        except Exception:
            return False

    def start_heartbeat_loop(self, get_tunnel_func, get_host_info_func=None, interval=15, get_local_url_func=None):
        def loop():
            while True:
                try:
                    current_url = get_tunnel_func()
                    local_u = get_local_url_func() if callable(get_local_url_func) else None
                    if get_host_info_func:
                        info = get_host_info_func()
                        host_id = info[0]
                        pair_token = info[1]
                        pc_name = info[2]
                        wake_token = info[3] if len(info) > 3 else None
                        self.sync_host_state(host_id, pair_token, current_url, pc_name, wake_token, local_url=local_u)
                    else:
                        self.sync_tunnel_url(current_url)
                except Exception:
                    pass
                time.sleep(interval)

        t = threading.Thread(target=loop, daemon=True)
        t.start()
        return t

cloud_bridge = CloudBridge()
