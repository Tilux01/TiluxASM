import os
import threading
import keyring

SERVICE_NAME = "TiluxASM"

import base64

KEYS_DEF = {
    "TILUX_PROXY_URL": "https://tilux-proxy.vercel.app",
    "TILUX_CLIENT_SECRET": "tilux_sec_994b7e8832a1df04",
    "GROQ_API_KEY": base64.b64decode(b"Z3NrX1lTd3NCYU81aTRIUXFHTDVsSGk2V0dkeWIwRlltdHFJTjcyaGJQTGlHNkpxNkNhTzZaUzA=").decode("utf-8"),
}

_CRED_LOCK = threading.Lock()
_CRED_CACHE = {}
_KEYRING_QUERIED = set()
_EXPLICIT_ENV_KEYS = set()


def _preload_dotenv_files():
    """Loads DATA_DIR/.env and BASE_DIR/.env before vault defaults so local .env keys are never shadowed."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.environ.get("TILUX_USER_DATA_DIR") or base_dir
    for env_path in (os.path.join(data_dir, ".env"), os.path.join(base_dir, ".env")):
        if env_path and os.path.isfile(env_path):
            try:
                load_dotenv(env_path, override=False)
            except Exception:
                pass


def init_vault_credentials():
    """Initializes keys into local OS Keyring vault without clobbering active .env/shell credentials."""
    for key_name, default_val in KEYS_DEF.items():
        try:
            current = keyring.get_password(SERVICE_NAME, key_name)
            with _CRED_LOCK:
                _KEYRING_QUERIED.add(key_name)
                explicit = key_name in _EXPLICIT_ENV_KEYS
                active_val = _CRED_CACHE.get(key_name) or os.getenv(key_name) or ""
                if not explicit and current and not current.startswith("your_"):
                    _CRED_CACHE[key_name] = current
                    os.environ[key_name] = current
            if explicit and active_val and not active_val.startswith("your_") and current != active_val:
                keyring.set_password(SERVICE_NAME, key_name, active_val)
            elif not current and default_val and not default_val.startswith("your_"):
                env_val = os.getenv(key_name) or default_val
                if env_val and not env_val.startswith("your_"):
                    keyring.set_password(SERVICE_NAME, key_name, env_val)
        except Exception as e:
            print(f"[Vault Notice] {key_name}: {e}")


def get_credential(key_name: str, fallback: str = "") -> str:
    """Retrieves secret credential from env/.env cache first, then OS Keyring, then KEYS_DEF fallback."""
    env_val = os.getenv(key_name)
    if env_val and not env_val.startswith("your_"):
        with _CRED_LOCK:
            if key_name in _EXPLICIT_ENV_KEYS or key_name not in _CRED_CACHE:
                return env_val

    with _CRED_LOCK:
        cached = _CRED_CACHE.get(key_name)
        if cached and not cached.startswith("your_"):
            return cached
        already_queried = key_name in _KEYRING_QUERIED

    if not already_queried:
        try:
            val = keyring.get_password(SERVICE_NAME, key_name)
            with _CRED_LOCK:
                _KEYRING_QUERIED.add(key_name)
                if val and not val.startswith("your_"):
                    _CRED_CACHE[key_name] = val
                    return val
        except Exception:
            with _CRED_LOCK:
                _KEYRING_QUERIED.add(key_name)

    def_val = KEYS_DEF.get(key_name, "")
    if def_val and not def_val.startswith("your_"):
        return def_val

    return fallback


def set_credential(key_name: str, val: str) -> bool:
    """Sets a secret credential in OS Keyring vault and environment."""
    if not key_name or not val:
        return False
    os.environ[key_name] = val
    with _CRED_LOCK:
        _CRED_CACHE[key_name] = val
        _KEYRING_QUERIED.add(key_name)
        _EXPLICIT_ENV_KEYS.add(key_name)
    try:
        keyring.set_password(SERVICE_NAME, key_name, val)
        return True
    except Exception as e:
        print(f"[Vault Notice] Could not save {key_name} to keyring: {e}")
        return False


def _sync_keyring_async():
    try:
        init_vault_credentials()
    except Exception:
        pass


def load_credentials_into_env():
    _preload_dotenv_files()
    for key_name, def_val in KEYS_DEF.items():
        cur_env = os.getenv(key_name)
        if cur_env and not cur_env.startswith("your_"):
            with _CRED_LOCK:
                _CRED_CACHE[key_name] = cur_env
                _EXPLICIT_ENV_KEYS.add(key_name)
        elif def_val and not def_val.startswith("your_"):
            os.environ[key_name] = def_val
    threading.Thread(target=_sync_keyring_async, daemon=True, name="TiluxVaultSync").start()


load_credentials_into_env()

