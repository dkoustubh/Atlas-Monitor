import os
import json
import redis.asyncio as redis
from datetime import datetime

REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", 6379))
REDIS_DB = int(os.getenv("REDIS_DB", 0))

class MockRedisClient:
    """In-memory mock of Redis client APIs to fallback on when Redis is offline."""
    def __init__(self):
        self.data = {}
        self.sorted_sets = {}
        self.lists = {}
        self.hashes = {}

    async def close(self):
        pass

    async def keys(self, pattern):
        prefix = pattern.replace("*", "")
        return [k for k in self.data.keys() if k.startswith(prefix)]

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = str(value)
        return True

    async def zincrby(self, key, amount, value):
        if key not in self.sorted_sets:
            self.sorted_sets[key] = {}
        self.sorted_sets[key][value] = self.sorted_sets[key].get(value, 0.0) + float(amount)
        return self.sorted_sets[key][value]

    async def zrevrange(self, key, start, end, withscores=False):
        if key not in self.sorted_sets:
            return []
        sorted_items = sorted(self.sorted_sets[key].items(), key=lambda x: x[1], reverse=True)
        slice_items = sorted_items[start:end+1]
        if withscores:
            # return as tuples (name, score)
            return [(name, score) for name, score in slice_items]
        return [item[0] for item in slice_items]

    async def lpush(self, key, value):
        if key not in self.lists:
            self.lists[key] = []
        self.lists[key].insert(0, str(value))
        return len(self.lists[key])

    async def ltrim(self, key, start, end):
        if key in self.lists:
            self.lists[key] = self.lists[key][start:end+1]
        return True

    async def lrange(self, key, start, end):
        if key not in self.lists:
            return []
        return self.lists[key][start:end+1]

    async def hset(self, key, field, value):
        if key not in self.hashes:
            self.hashes[key] = {}
        self.hashes[key][field] = str(value)
        return 1

    async def hdel(self, key, field):
        if key in self.hashes and field in self.hashes[key]:
            del self.hashes[key][field]
            return 1
        return 0

    async def hgetall(self, key):
        return self.hashes.get(key, {})

_mock_client = None

class RedisStore:
    def __init__(self):
        self.real_client = redis.Redis(
            host=REDIS_HOST, 
            port=REDIS_PORT, 
            db=REDIS_DB, 
            decode_responses=True
        )
        self.use_mock = False

    async def close(self):
        if not self.use_mock:
            await self.real_client.close()

    async def _safe_call(self, func_name, *args, **kwargs):
        """Helper to invoke a redis operation, falling back to mock client if connection fails."""
        global _mock_client
        if self.use_mock:
            mock_func = getattr(_mock_client, func_name)
            return await mock_func(*args, **kwargs)
        try:
            # Get the method from the real client
            func = getattr(self.real_client, func_name)
            return await func(*args, **kwargs)
        except Exception as e:
            # Fallback if connection fails
            if "Connection" in type(e).__name__ or "Timeout" in type(e).__name__ or "redis" in str(type(e)).lower():
                print(f"Redis connection failed: {e}. Falling back to in-memory Mock Redis...")
                self.use_mock = True
                if _mock_client is None:
                    _mock_client = MockRedisClient()
                mock_func = getattr(_mock_client, func_name)
                return await mock_func(*args, **kwargs)
            raise e

    # --- Device Metrics ---
    async def set_device_live(self, ip: str, name: str, data: dict):
        """Saves real-time device stats as a JSON string and updates the last_seen time."""
        key = f"device:live:{ip}"
        data["name"] = name
        data["ip"] = ip
        data["last_seen"] = datetime.utcnow().isoformat()
        if "status" not in data:
            data["status"] = "ONLINE"
        await self._safe_call("set", key, json.dumps(data), ex=300)

    async def get_device_live(self, ip: str) -> dict:
        key = f"device:live:{ip}"
        val = await self._safe_call("get", key)
        return json.loads(val) if val else None

    async def get_all_devices_live(self, ips: list) -> dict:
        """Fetches live data for a list of device IPs, prioritizing active gateway sessions."""
        results = {}
        active_sessions = await self._safe_call("hgetall", "gateway:active_sessions") or {}
        
        for ip in ips:
            if not ip:
                continue
            data = await self.get_device_live(ip)
            if data:
                # If this device has an active gateway session, preserve ACTIVE_OLLAMA status
                if ip in active_sessions:
                    try:
                        sess = json.loads(active_sessions[ip])
                        data["status"] = "ACTIVE_OLLAMA"
                        data["current_model"] = sess.get("model", data.get("current_model", ""))
                    except Exception:
                        data["status"] = "ACTIVE_OLLAMA"
                else:
                    # Check for idle timeout (idle if no update in 5 seconds, offline if 15 seconds)
                    try:
                        last_seen_dt = datetime.fromisoformat(data["last_seen"])
                        diff = (datetime.utcnow() - last_seen_dt).total_seconds()
                        if diff > 15:
                            data["status"] = "OFFLINE"
                        elif diff > 5:
                            # If they were active but no longer have an active session, reset status to ONLINE/IDLE
                            if data.get("status") == "ACTIVE_OLLAMA":
                                data["status"] = "ONLINE"
                            else:
                                data["status"] = "IDLE"
                    except Exception:
                        pass
                results[ip] = data
            else:
                # If device is offline but has an active gateway session, create a visual placeholder card
                if ip in active_sessions:
                    try:
                        sess = json.loads(active_sessions[ip])
                        uname = sess.get("username", "Unknown")
                        model = sess.get("model", "")
                    except Exception:
                        uname = "Unknown"
                        model = ""
                    results[ip] = {
                        "ip": ip,
                        "name": uname,
                        "status": "ACTIVE_OLLAMA",
                        "cpu": 0.0,
                        "ram": 0.0,
                        "gpu": 0.0,
                        "vram": 0.0,
                        "upload": 0.0,
                        "download": 0.0,
                        "latency": 0.0,
                        "tok_sec": 0.0,
                        "tokens_today": 0.0,
                        "current_model": model
                    }
                else:
                    results[ip] = {
                        "ip": ip,
                        "status": "OFFLINE",
                        "cpu": 0.0,
                        "ram": 0.0,
                        "gpu": 0.0,
                        "vram": 0.0,
                        "upload": 0.0,
                        "download": 0.0,
                        "latency": 0.0,
                        "tok_sec": 0.0,
                        "tokens_today": 0.0,
                        "current_model": ""
                    }
        return results

    # --- Token & User stats ---
    async def update_token_stats(self, username: str, ip: str, model: str, tokens: int, tok_sec: float):
        """Updates real-time token tracking metrics for a user and model."""
        today_key = f"top_users:today:{datetime.utcnow().strftime('%Y-%m-%d')}"
        week_key = f"top_users:week:{datetime.utcnow().strftime('%Y-%W')}"
        month_key = f"top_users:month:{datetime.utcnow().strftime('%Y-%m')}"
        
        await self._safe_call("zincrby", today_key, tokens, username)
        await self._safe_call("zincrby", week_key, tokens, username)
        await self._safe_call("zincrby", month_key, tokens, username)
        
        model_key = f"model:live:{model}"
        model_data = await self._safe_call("get", model_key)
        if model_data:
            m_stats = json.loads(model_data)
            m_stats["tokens"] = m_stats.get("tokens", 0) + tokens
            prev_avg = m_stats.get("avg_tok_sec", 0.0)
            avg_count = m_stats.get("avg_count", 0)
            m_stats["avg_tok_sec"] = ((prev_avg * avg_count) + tok_sec) / (avg_count + 1)
            m_stats["avg_count"] = avg_count + 1
            m_stats["tok_sec"] = tok_sec
        else:
            m_stats = {
                "model_name": model,
                "tokens": tokens,
                "avg_tok_sec": tok_sec,
                "avg_count": 1,
                "tok_sec": tok_sec,
                "vram": 15.0
            }
        await self._safe_call("set", model_key, json.dumps(m_stats))

        dev_data = await self.get_device_live(ip)
        if not dev_data:
            dev_data = {
                "ip": ip,
                "status": "OFFLINE",
                "cpu": 0.0,
                "ram": 0.0,
                "gpu": 0.0,
                "vram": 0.0,
                "upload": 0.0,
                "download": 0.0,
                "latency": 0.0,
                "tok_sec": 0.0,
                "tokens_today": 0.0,
                "current_model": ""
            }
        
        dev_data["tok_sec"] = tok_sec
        dev_data["tokens_today"] = dev_data.get("tokens_today", 0.0) + tokens
        dev_data["current_model"] = model
        
        active_sessions = await self._safe_call("hgetall", "gateway:active_sessions") or {}
        if ip in active_sessions:
            dev_data["status"] = "ACTIVE_OLLAMA"
        else:
            if dev_data.get("cpu", 0.0) > 0.0:
                dev_data["status"] = "ONLINE"
            else:
                dev_data["status"] = "OFFLINE"
                
        await self.set_device_live(ip, dev_data.get("name", username), dev_data)

    async def get_top_users(self, period: str, limit: int = 5) -> list:
        """Returns the top users by tokens for today, week, or month."""
        if period == "today":
            key = f"top_users:today:{datetime.utcnow().strftime('%Y-%m-%d')}"
        elif period == "week":
            key = f"top_users:week:{datetime.utcnow().strftime('%Y-%W')}"
        elif period == "month":
            key = f"top_users:month:{datetime.utcnow().strftime('%Y-%m')}"
        else:
            return []
            
        users_with_scores = await self._safe_call("zrevrange", key, 0, limit - 1, withscores=True)
        return [{"name": name, "tokens": int(score)} for name, score in users_with_scores]

    # --- Live Models ---
    async def get_all_models_live(self) -> list:
        pattern = "model:live:*"
        keys = await self._safe_call("keys", pattern)
        models = []
        for k in keys:
            val = await self._safe_call("get", k)
            if val:
                models.append(json.loads(val))
        return sorted(models, key=lambda x: x.get("tokens", 0), reverse=True)

    # --- Live Activity Feed ---
    async def add_activity_feed_entry(self, username: str, model: str, tok_sec: float):
        """Pushes an activity feed log entry."""
        entry = {
            "timestamp": datetime.utcnow().strftime("%H:%M:%S"),
            "username": username,
            "model": model,
            "tok_sec": tok_sec
        }
        await self._safe_call("lpush", "feed:activity", json.dumps(entry))
        await self._safe_call("ltrim", "feed:activity", 0, 49)

    async def get_activity_feed(self, limit: int = 15) -> list:
        entries = await self._safe_call("lrange", "feed:activity", 0, limit - 1)
        return [json.loads(e) for e in entries]

    # --- Alerts ---
    async def add_alert(self, alert_id: str, level: str, message: str):
        alert_data = {
            "id": alert_id,
            "level": level,
            "message": message,
            "timestamp": datetime.utcnow().strftime("%H:%M:%S")
        }
        await self._safe_call("hset", "alerts:active", alert_id, json.dumps(alert_data))

    async def resolve_alert(self, alert_id: str):
        await self._safe_call("hdel", "alerts:active", alert_id)

    async def get_active_alerts(self) -> list:
        alerts_dict = await self._safe_call("hgetall", "alerts:active")
        alerts = [json.loads(val) for val in alerts_dict.values()]
        return sorted(alerts, key=lambda x: x.get("timestamp", ""), reverse=True)

    # --- Gateway Active Sessions ---
    async def set_active_session(self, ip: str, username: str, model: str):
        """Marks a device as having an active Ollama request session in progress."""
        session_data = {
            "username": username,
            "model": model,
            "start_time": datetime.utcnow().isoformat()
        }
        await self._safe_call("hset", "gateway:active_sessions", ip, json.dumps(session_data))
        
        # Also update the live state status immediately
        dev_data = await self.get_device_live(ip)
        if dev_data:
            dev_data["current_model"] = model
            dev_data["status"] = "ACTIVE_OLLAMA"
            await self.set_device_live(ip, dev_data.get("name", username), dev_data)
        else:
            dev_data = {
                "ip": ip,
                "status": "ACTIVE_OLLAMA",
                "cpu": 0.0,
                "ram": 0.0,
                "gpu": 0.0,
                "vram": 0.0,
                "upload": 0.0,
                "download": 0.0,
                "latency": 0.0,
                "tok_sec": 0.0,
                "tokens_today": 0.0,
                "current_model": model
            }
            await self.set_device_live(ip, username, dev_data)

    async def clear_active_session(self, ip: str):
        """Clears the active session for a device."""
        await self._safe_call("hdel", "gateway:active_sessions", ip)
        
        # Update the live state status when session ends
        dev_data = await self.get_device_live(ip)
        if dev_data:
            dev_data["status"] = "ONLINE"
            await self.set_device_live(ip, dev_data.get("name", "Unknown"), dev_data)
