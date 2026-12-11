import os
import json
import time
import threading

# Pricing rates (2.0x DeepSeek V3 base rate: $0.14 miss, $0.014 hit, $0.28 output)
RATE_CACHE_MISS_PER_1M = 0.28   # 2x DeepSeek cache miss ($0.14 * 2)
RATE_CACHE_HIT_PER_1M = 0.028   # 2x DeepSeek cache hit ($0.014 * 2)
RATE_INPUT_PER_1M = 0.28        # Fallback if cache details not provided
RATE_OUTPUT_PER_1M = 0.56       # 2x DeepSeek output ($0.28 * 2)

# Gemini 3.8 Flash via NanoGPT (NanoGPT base: $0.75 / $3.75 per 1M -> 1.5x multiplier for user)
GEMINI_RATE_INPUT_PER_1M = 0.75 * 1.5    # $1.125 per 1M tokens
GEMINI_RATE_OUTPUT_PER_1M = 3.75 * 1.5   # $5.625 per 1M tokens

# 24-Hour Free Trial Duration in Seconds (86,400s) and $0.20 max token credit cap
FREE_TRIAL_DURATION_SEC = 24 * 3600
FREE_TRIAL_MAX_USD = 0.20
MIN_ACTIVE_CREDIT_USD = 0.0001

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("TILUX_USER_DATA_DIR") or BASE_DIR

class UsageTracker:
    def __init__(self):
        self.lock = threading.RLock()
        self.socketio = None
        self.host_id = None
        self.user_id = self._load_initial_user_id()
        self._cached_stats = None
        self._last_fetch_time = 0.0
        self._last_cloud_refresh_time = 0.0
        self._last_local_write_mono = 0.0
        self._cloud_refresh_in_flight = False

    def _load_initial_user_id(self):
        for candidate in (
            os.path.join(DATA_DIR, "user_personal.json"),
            os.path.join(BASE_DIR, "user_personal.json"),
        ):
            if os.path.exists(candidate):
                try:
                    with open(candidate, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict) and data.get("uid"):
                        return str(data["uid"]).strip()
                except Exception:
                    pass
        return None

    def _get_storage_path(self):
        uid = (self.user_id or "").strip()
        if uid and uid != "default_user":
            safe_name = uid.replace(".", "_").replace("@", "_at_").replace("$", "_").replace("#", "_").replace("[", "_").replace("]", "_").replace("/", "_")
            return os.path.join(DATA_DIR, f"usage_{safe_name}.json")
        elif self.host_id:
            safe_host = str(self.host_id).replace(".", "_").replace("/", "_")
            return os.path.join(DATA_DIR, f"usage_host_{safe_host}.json")
        return os.path.join(DATA_DIR, "usage_guest.json")

    def _load_local_stats(self):
        try:
            path = self._get_storage_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception:
            pass
        return None

    def _save_local_stats(self, data):
        try:
            path = self._get_storage_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
            if os.path.exists(path):
                os.replace(tmp_path, path)
            else:
                os.rename(tmp_path, path)
        except Exception:
            pass

    def set_user_id(self, user_id, id_token=None):
        uid_clean = (user_id or "").strip()
        try:
            from cloud_bridge import cloud_bridge
            cloud_bridge.set_active_user(uid_clean, id_token=id_token)
        except Exception:
            pass
        with self.lock:
            self.user_id = uid_clean
            self._cached_stats = None
            self._last_fetch_time = 0.0
            self._last_cloud_refresh_time = 0.0
            self._last_local_write_mono = 0.0
        self.sync_from_cloud(self.host_id)
        summary = self.get_summary()
        self.broadcast_and_sync(summary)
        return summary

    def _default_stats(self):
        now = int(time.time())
        return {
            "account_created_at": now,
            "trial_ends_at": now + FREE_TRIAL_DURATION_SEC,
            "trial_max_usd": FREE_TRIAL_MAX_USD,
            "trial_cost_usd": 0.0,
            "wallet_balance_usd": 0.00,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_tokens": 0,
            "total_cost_usd": 0.0,
            "payment_history": [],
            "last_updated": now
        }

    def _merge_cloud_stats(self, local_stats: dict, cloud_data: dict) -> dict:
        if not isinstance(cloud_data, dict):
            return local_stats

        merged = dict(local_stats)
        cloud_updated = int(cloud_data.get("last_updated", 0) or 0)
        local_updated = int(merged.get("last_updated", 0) or 0)

        # Preserve earliest trial start/end timestamps so re-login or clock skew cannot extend a trial
        local_created = int(merged.get("account_created_at", 0) or 0)
        cloud_created = int(cloud_data.get("account_created_at", 0) or 0)
        if cloud_created > 0 and (local_created == 0 or cloud_created < local_created):
            merged["account_created_at"] = cloud_created

        local_ends = int(merged.get("trial_ends_at", 0) or 0)
        cloud_ends = int(cloud_data.get("trial_ends_at", 0) or 0)
        if cloud_ends > 0 and (local_ends == 0 or cloud_ends < local_ends):
            merged["trial_ends_at"] = cloud_ends

        # Cumulative usage counters must never roll backward from a stale snapshot
        for k in ("total_input_tokens", "total_output_tokens", "total_tokens"):
            merged[k] = max(int(merged.get(k, 0) or 0), int(cloud_data.get(k, 0) or 0))
        for k in ("total_cost_usd", "trial_cost_usd"):
            merged[k] = round(max(float(merged.get(k, 0.0) or 0.0), float(cloud_data.get(k, 0.0) or 0.0)), 6)

        # Union payment history without duplicate references
        local_hist = list(merged.get("payment_history") or [])
        seen_refs = {item.get("reference") for item in local_hist if isinstance(item, dict) and item.get("reference")}
        for item in (cloud_data.get("payment_history") or []):
            if isinstance(item, dict):
                ref = item.get("reference")
                if ref and ref not in seen_refs:
                    local_hist.append(item)
                    seen_refs.add(ref)
        merged["payment_history"] = local_hist

        # Only accept cloud wallet/last_updated when strictly newer and no local write happened in the last 15s
        recent_local_write = (time.monotonic() - self._last_local_write_mono) < 15.0
        if not recent_local_write and cloud_updated > local_updated:
            merged["wallet_balance_usd"] = round(float(cloud_data.get("wallet_balance_usd", merged.get("wallet_balance_usd", 0.0)) or 0.0), 6)
            merged["last_updated"] = cloud_updated
        else:
            merged["wallet_balance_usd"] = round(float(merged.get("wallet_balance_usd", 0.0) or 0.0), 6)

        merged["trial_max_usd"] = FREE_TRIAL_MAX_USD
        return merged

    def _schedule_cloud_refresh(self):
        if self._cloud_refresh_in_flight:
            return
        if not (self.host_id or (self.user_id and self.user_id != "default_user")):
            return
        if (time.monotonic() - self._last_local_write_mono) < 15.0:
            return
        if (time.time() - self._last_cloud_refresh_time) < 15.0:
            return
        self._cloud_refresh_in_flight = True

        def _bg():
            try:
                self.sync_from_cloud(self.host_id)
            finally:
                with self.lock:
                    self._cloud_refresh_in_flight = False

        threading.Thread(target=_bg, daemon=True).start()

    def _fetch_realtime_stats(self):
        now = time.time()
        if self._cached_stats and (now - self._last_fetch_time < 3):
            self._schedule_cloud_refresh()
            return self._cached_stats

        local_data = self._load_local_stats()
        merged = self._default_stats()
        if local_data:
            merged.update(local_data)
        merged["trial_max_usd"] = FREE_TRIAL_MAX_USD

        self._cached_stats = merged
        self._last_fetch_time = now
        if not local_data:
            self._save_local_stats(merged)
        self._schedule_cloud_refresh()
        return merged

    def _save_realtime_stats(self, data):
        data["trial_max_usd"] = FREE_TRIAL_MAX_USD
        self._cached_stats = data
        self._last_fetch_time = time.time()
        self._last_local_write_mono = time.monotonic()
        self._save_local_stats(data)
        if self.host_id or (self.user_id and self.user_id != "default_user"):
            snapshot = dict(data)
            def _push():
                try:
                    from cloud_bridge import cloud_bridge
                    cloud_bridge.sync_usage_and_billing(self.host_id, snapshot)
                except Exception:
                    pass
            threading.Thread(target=_push, daemon=True).start()

    def can_generate(self):
        with self.lock:
            stats = self._fetch_realtime_stats()
            now = int(time.time())
            trial_ends = stats.get("trial_ends_at", 0)
            is_time_trial = now < trial_ends
            trial_cost = float(stats.get("trial_cost_usd", 0.0))
            trial_rem = max(0.0, FREE_TRIAL_MAX_USD - trial_cost) if is_time_trial else 0.0

            if trial_rem > MIN_ACTIVE_CREDIT_USD:
                return True
            return float(stats.get("wallet_balance_usd", 0.0)) > MIN_ACTIVE_CREDIT_USD

    def get_summary(self):
        with self.lock:
            stats = self._fetch_realtime_stats()
            now = int(time.time())
            trial_ends = stats.get("trial_ends_at", 0)
            is_time_trial = now < trial_ends
            trial_cost = float(stats.get("trial_cost_usd", 0.0))
            trial_rem = max(0.0, FREE_TRIAL_MAX_USD - trial_cost) if is_time_trial else 0.0
            is_trial = is_time_trial and (trial_rem > MIN_ACTIVE_CREDIT_USD)
            remaining_sec = max(0, trial_ends - now)
            hours_left = round(remaining_sec / 3600.0, 1)

            return {
                "account_created_at": stats.get("account_created_at", now),
                "trial_ends_at": trial_ends,
                "trial_max_usd": FREE_TRIAL_MAX_USD,
                "trial_cost_usd": round(trial_cost, 6),
                "trial_remaining_usd": round(trial_rem, 6),
                "is_free_trial": is_trial,
                "remaining_trial_hours": hours_left,
                "remaining_trial_seconds": remaining_sec,
                "wallet_balance_usd": round(float(stats.get("wallet_balance_usd", 0.0)), 6),
                "total_input_tokens": stats.get("total_input_tokens", 0),
                "total_output_tokens": stats.get("total_output_tokens", 0),
                "total_tokens": stats.get("total_tokens", 0),
                "total_cost_usd": round(float(stats.get("total_cost_usd", 0.0)), 6),
                "payment_history": stats.get("payment_history", []),
                "last_updated": stats.get("last_updated", now)
            }

    def _apply_cost_deduction_locked(self, stats: dict, turn_total_cost: float, now: int):
        trial_ends = stats.get("trial_ends_at", 0)
        is_time_trial = now < trial_ends
        trial_cost = float(stats.get("trial_cost_usd", 0.0))
        trial_rem = max(0.0, FREE_TRIAL_MAX_USD - trial_cost) if is_time_trial else 0.0

        stats["total_cost_usd"] = round(float(stats.get("total_cost_usd", 0.0)) + turn_total_cost, 6)
        stats["last_updated"] = now

        if trial_rem > 0:
            covered_by_trial = min(turn_total_cost, trial_rem)
            stats["trial_cost_usd"] = round(trial_cost + covered_by_trial, 6)
            cost_to_wallet = max(0.0, turn_total_cost - covered_by_trial)
        else:
            cost_to_wallet = turn_total_cost

        if cost_to_wallet > 0:
            current_wallet = float(stats.get("wallet_balance_usd", 0.0))
            new_wallet = max(0.0, current_wallet - cost_to_wallet)
            stats["wallet_balance_usd"] = round(new_wallet, 6)

    def record_usage(self, input_tokens: int, output_tokens: int, model: str = "deepseek", raw_cost: float = None, cache_hit_tokens: int = 0, cache_miss_tokens: int = 0):
        if input_tokens <= 0 and output_tokens <= 0:
            return self.get_summary()

        with self.lock:
            stats = self._fetch_realtime_stats()
            now = int(time.time())
            input_tokens = max(0, int(input_tokens))
            output_tokens = max(0, int(output_tokens))
            total_turn_tokens = input_tokens + output_tokens

            is_gemini = model and "gemini" in model.lower()
            if raw_cost is not None and float(raw_cost) > 0:
                multiplier = 1.5 if is_gemini else 2.0
                turn_total_cost = float(raw_cost) * multiplier
            elif is_gemini:
                turn_input_cost = (input_tokens / 1_000_000.0) * GEMINI_RATE_INPUT_PER_1M
                turn_output_cost = (output_tokens / 1_000_000.0) * GEMINI_RATE_OUTPUT_PER_1M
                turn_total_cost = turn_input_cost + turn_output_cost
            else:
                eff_hit = min(input_tokens, max(0, int(cache_hit_tokens or 0)))
                eff_miss = max(0, int(cache_miss_tokens or 0))
                if eff_hit > 0 or eff_miss > 0:
                    if eff_miss == 0 and input_tokens > eff_hit:
                        eff_miss = input_tokens - eff_hit
                    turn_input_cost = (
                        (float(eff_miss) / 1_000_000.0) * RATE_CACHE_MISS_PER_1M +
                        (float(eff_hit) / 1_000_000.0) * RATE_CACHE_HIT_PER_1M
                    )
                else:
                    turn_input_cost = (input_tokens / 1_000_000.0) * RATE_INPUT_PER_1M
                turn_output_cost = (output_tokens / 1_000_000.0) * RATE_OUTPUT_PER_1M
                turn_total_cost = turn_input_cost + turn_output_cost

            stats["total_input_tokens"] = int(stats.get("total_input_tokens", 0)) + input_tokens
            stats["total_output_tokens"] = int(stats.get("total_output_tokens", 0)) + output_tokens
            stats["total_tokens"] = int(stats.get("total_tokens", 0)) + total_turn_tokens
            self._apply_cost_deduction_locked(stats, turn_total_cost, now)
            self._save_realtime_stats(stats)

        summary = self.get_summary()
        self.broadcast_and_sync(summary)
        return summary

    def record_image_usage(self, raw_cost: float = 0.03, multiplier: float = 1.3, token_estimate: int = 1500):
        with self.lock:
            stats = self._fetch_realtime_stats()
            now = int(time.time())

            turn_total_cost = float(raw_cost) * float(multiplier)
            tokens_to_add = int(token_estimate * multiplier)
            stats["total_output_tokens"] = int(stats.get("total_output_tokens", 0)) + tokens_to_add
            stats["total_tokens"] = int(stats.get("total_tokens", 0)) + tokens_to_add
            self._apply_cost_deduction_locked(stats, turn_total_cost, now)
            self._save_realtime_stats(stats)

        summary = self.get_summary()
        self.broadcast_and_sync(summary)
        return summary

    def add_funds(self, amount_usd: float, gateway: str, reference: str):
        if amount_usd <= 0 or not reference:
            return self.get_summary()

        with self.lock:
            stats = self._fetch_realtime_stats()
            history = list(stats.get("payment_history", []))
            for item in history:
                if item.get("reference") == reference:
                    return self.get_summary()

            now = int(time.time())
            current_wallet = float(stats.get("wallet_balance_usd", 0.0))
            stats["wallet_balance_usd"] = round(current_wallet + float(amount_usd), 6)

            history.append({
                "timestamp": now,
                "amount_usd": float(amount_usd),
                "gateway": gateway,
                "reference": reference,
                "status": "success"
            })
            stats["payment_history"] = history
            stats["last_updated"] = now

            self._save_realtime_stats(stats)

        summary = self.get_summary()
        self.broadcast_and_sync(summary)
        return summary

    def broadcast_and_sync(self, summary=None):
        if summary is None:
            summary = self.get_summary()
        if self.socketio:
            try:
                self.socketio.emit("token_usage_update", summary, room="paired_clients")
            except TypeError:
                try:
                    self.socketio.emit("token_usage_update", summary)
                except Exception:
                    pass
            except Exception:
                pass

    def sync_from_cloud(self, host_id):
        if host_id:
            self.host_id = host_id
        cloud_data = None
        try:
            from cloud_bridge import cloud_bridge
            cloud_data = cloud_bridge.fetch_usage_and_billing(self.host_id)
        except Exception:
            return
        with self.lock:
            local_data = self._load_local_stats()
            base = self._default_stats()
            if local_data:
                base.update(local_data)
            merged = self._merge_cloud_stats(base, cloud_data) if cloud_data else base
            merged["trial_max_usd"] = FREE_TRIAL_MAX_USD
            self._cached_stats = merged
            self._last_fetch_time = time.time()
            self._last_cloud_refresh_time = time.time()
            self._save_local_stats(merged)

usage_tracker = UsageTracker()
