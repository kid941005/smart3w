"""第三方搜索 provider 的健康状态：失败分类、冷却与持久化。

设计约束：
- 只保存 key 的 SHA-256 指纹，永不落盘或输出 API key 明文。
- 冷却按 (provider, key) 生效；一个 key 限流不会连带同一 provider 的其他 key。
- 默认仅进程内有效；设置 SMART3W_PROVIDER_HEALTH_FILE 后跨进程/重启复用状态。
- 健康状态是加速降级与保护上游配额的优化，不替代 fallback 链本身。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

# 失败分类（对外的稳定取值）
AUTH = "auth"
QUOTA = "quota"
RATE_LIMIT = "rate_limit"
BOT_WALL = "bot_wall"
SERVER_ERROR = "server_error"
TIMEOUT = "timeout"
NETWORK = "network"
INVALID_RESPONSE = "invalid_response"
CLIENT_ERROR = "client_error"
UNKNOWN = "unknown"

FAILURE_CATEGORIES = (
    AUTH,
    QUOTA,
    RATE_LIMIT,
    BOT_WALL,
    SERVER_ERROR,
    TIMEOUT,
    NETWORK,
    INVALID_RESPONSE,
    CLIENT_ERROR,
    UNKNOWN,
)

# 没有 Retry-After 时各分类的默认冷却秒数；0 表示不冷却（确定性请求错误）。
DEFAULT_COOLDOWNS: dict[str, float] = {
    RATE_LIMIT: 60.0,
    QUOTA: 21600.0,
    AUTH: 900.0,
    BOT_WALL: 300.0,
    SERVER_ERROR: 30.0,
    TIMEOUT: 20.0,
    NETWORK: 20.0,
    INVALID_RESPONSE: 60.0,
    CLIENT_ERROR: 0.0,
    UNKNOWN: 0.0,
}
DEFAULT_COOLDOWN_MAX = 86400.0
STATE_VERSION = 1
MAX_STATE_FILE_BYTES = 1024 * 1024

# 只有可能由“这个 key”引起的问题才在同一请求内换下一个 key 立即重试。
# 超时、5xx、网络错误、非法响应通常与 key 无关，直接交给 fallback 更省时。
KEY_SCOPED_CATEGORIES = frozenset({AUTH, QUOTA, RATE_LIMIT, BOT_WALL})

_QUOTA_HINTS = (
    "insufficient_quota",
    "insufficient quota",
    "quota exceeded",
    "quota_exceeded",
    "insufficient_balance",
    "insufficient balance",
    "insufficient funds",
    "out of credits",
    "out of credit",
    "credit balance",
    "billing_hard_limit",
    "billing hard limit",
    "payment required",
    "payment_required",
    "usage limit",
    "subscription expired",
    "plan limit",
    "not enough credits",
    "余额不足",
    "额度不足",
    "额度已用尽",
    "配额",
)
_BOT_HINTS = (
    "captcha",
    "bot detection",
    "bot challenge",
    "bot_challenge",
    "challenge required",
    "cloudflare",
    "verify you are human",
    "are you a robot",
    "access denied by",
    "request blocked",
    "waf",
)


def _env_cooldown_max() -> float:
    raw = (os.environ.get("SMART3W_PROVIDER_COOLDOWN_MAX") or "").strip()
    if not raw:
        return DEFAULT_COOLDOWN_MAX
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_COOLDOWN_MAX
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_COOLDOWN_MAX
    return min(value, 7 * 86400.0)


def _safe_text(value: Any, limit: int = 300) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def parse_retry_after(value: object, now: float | None = None) -> float | None:
    """解析 Retry-After（秒数或 HTTP-date），返回非负秒数；无效返回 None。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if math.isfinite(number) and number >= 0:
            return number
        return None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        seconds = -1.0
    if seconds >= 0 and math.isfinite(seconds):
        return seconds
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    current = time.time() if now is None else now
    return max(0.0, when.timestamp() - current)


def _looks_like_quota(text: str) -> bool:
    return any(hint in text for hint in _QUOTA_HINTS)


def _looks_like_bot_wall(text: str) -> bool:
    lowered = text.lower()
    return any(hint in lowered for hint in _BOT_HINTS)


def classify_provider_error(error: BaseException | object) -> str:
    """把 provider 异常归类为稳定失败类型；未知输入返回 unknown。"""
    explicit = getattr(error, "category", "")
    if explicit in FAILURE_CATEGORIES:
        return str(explicit)
    code = str(getattr(error, "code", "") or "").upper()
    try:
        status = int(getattr(error, "status", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    provider_code = str(getattr(error, "provider_code", "") or "")
    provider_message = str(getattr(error, "provider_message", "") or "")
    text = f"{provider_code} {provider_message}".strip().lower()
    if code == "TIMEOUT":
        return TIMEOUT
    if code == "NETWORK_ERROR":
        return NETWORK
    if code in ("INVALID_JSON", "RESPONSE_TOO_LARGE", "INVALID_RESPONSE"):
        return INVALID_RESPONSE
    if code == "MISSING_KEY":
        return AUTH
    if status == 402:
        return QUOTA
    if status in (401, 403):
        if status == 403 and _looks_like_bot_wall(text):
            return BOT_WALL
        if _looks_like_quota(text):
            return QUOTA
        return AUTH
    if _looks_like_quota(text):
        return QUOTA
    if status == 429:
        return RATE_LIMIT
    if status in (408, 504):
        return TIMEOUT
    if 500 <= status <= 599:
        return SERVER_ERROR
    if status >= 400 or code.startswith("HTTP_"):
        return CLIENT_ERROR
    if status == 0 and code in ("PROVIDER_ERROR", "PROVIDER_COOLDOWN"):
        return RATE_LIMIT if code == "PROVIDER_COOLDOWN" else UNKNOWN
    if _looks_like_bot_wall(text):
        return BOT_WALL
    return UNKNOWN


def cooldown_seconds_for(error: BaseException | object, category: str | None = None) -> float:
    """计算失败后应冷却的秒数；显式 Retry-After 优先并被钳制到安全范围。"""
    kind = category or classify_provider_error(error)
    base = DEFAULT_COOLDOWNS.get(kind, 0.0)
    if base <= 0:
        return 0.0
    maximum = _env_cooldown_max()
    retry_after = parse_retry_after(getattr(error, "retry_after", None))
    if retry_after is not None:
        # RFC 允许 Retry-After: 0，但至少冷却 1 秒避免请求风暴。
        return max(1.0, min(retry_after, maximum))
    return min(base, maximum)


def key_fingerprint(provider: str, key: str) -> str:
    """不可逆 key 指纹：用于状态关联，绝不返回或保存明文。"""
    digest = hashlib.sha256(f"smart3w:{provider}:{key}".encode("utf-8")).hexdigest()
    return digest[:16]


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


class ProviderHealthStore:
    """按 provider/key 记录冷却状态；所有读写线程安全，落盘失败不影响搜索。"""

    def __init__(
        self,
        path: str = "",
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._providers: dict[str, dict[str, dict[str, Any]]] = {}
        self._preferred: dict[str, str] = {}
        if path:
            self._load()

    def _now(self) -> float:
        return float(self._clock())

    def _load(self) -> None:
        try:
            path = Path(self.path)
            if not path.is_file() or path.stat().st_size > MAX_STATE_FILE_BYTES:
                return
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            return
        if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
            return
        providers = raw.get("providers")
        if not isinstance(providers, dict):
            return
        loaded: dict[str, dict[str, dict[str, Any]]] = {}
        for name, keys in providers.items():
            if not isinstance(name, str) or not isinstance(keys, dict):
                continue
            clean_keys: dict[str, dict[str, Any]] = {}
            for key_id, entry in keys.items():
                if not isinstance(key_id, str) or not isinstance(entry, dict):
                    continue
                clean: dict[str, Any] = {}
                until = entry.get("cooldown_until")
                if isinstance(until, (int, float)) and not isinstance(until, bool) and math.isfinite(until):
                    clean["cooldown_until"] = float(until)
                    category = entry.get("category")
                    if category in FAILURE_CATEGORIES:
                        clean["category"] = category
                    seconds = entry.get("cooldown_seconds")
                    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and math.isfinite(seconds):
                        clean["cooldown_seconds"] = float(seconds)
                for field in ("last_failure_at", "last_success_at"):
                    value = entry.get(field)
                    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                        clean[field] = float(value)
                failures = entry.get("consecutive_failures")
                if isinstance(failures, int) and not isinstance(failures, bool) and failures >= 0:
                    clean["consecutive_failures"] = failures
                if clean:
                    clean_keys[key_id] = clean
            if clean_keys:
                loaded[name] = clean_keys
        self._providers = loaded

    def _save(self) -> None:
        if not self.path:
            return
        state = {"version": STATE_VERSION, "providers": self._providers}
        tmp_name = ""
        try:
            path = Path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(path.parent),
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_name = handle.name
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, path)
        except OSError:
            # 状态文件不可写（只读容器、权限、磁盘满）时退回进程内健康管理。
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def _entry(self, provider: str, key_id: str) -> dict[str, Any]:
        return self._providers.setdefault(provider, {}).setdefault(key_id, {})

    def cooldown_info(self, provider: str, key_id: str, now: float | None = None) -> dict[str, Any] | None:
        """该 key 仍在冷却则返回剩余时间信息，否则 None（不修改状态）。"""
        current = self._now() if now is None else float(now)
        with self._lock:
            entry = self._providers.get(provider, {}).get(key_id)
            if not entry:
                return None
            until = entry.get("cooldown_until")
            if not isinstance(until, (int, float)) or until <= current:
                return None
            return {
                "category": str(entry.get("category") or UNKNOWN),
                "retry_after_seconds": float(until - current),
                "cooldown_until": float(until),
            }

    def candidate_keys(
        self,
        provider: str,
        key_ids: list[str],
        now: float | None = None,
    ) -> list[str]:
        """返回当前可用 key 指纹，最近成功过的 key 优先。"""
        with self._lock:
            ready = [key_id for key_id in key_ids if self.cooldown_info(provider, key_id, now) is None]
            preferred = self._preferred.get(provider)
            if preferred in ready:
                ready.remove(preferred)
                ready.insert(0, preferred)
            return ready

    def cooling_summary(
        self,
        provider: str,
        key_ids: list[str],
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """所有 key 都在冷却时返回最早恢复时间与对应原因，否则 None。"""
        current = self._now() if now is None else float(now)
        infos: list[dict[str, Any]] = []
        with self._lock:
            for key_id in key_ids:
                info = self.cooldown_info(provider, key_id, current)
                if info is None:
                    return None
                infos.append(info)
        if not infos:
            return None
        soonest = min(infos, key=lambda info: info["cooldown_until"])
        return {
            "category": soonest["category"],
            "retry_after_seconds": soonest["retry_after_seconds"],
            "cooldown_until": soonest["cooldown_until"],
        }

    def record_success(self, provider: str, key_id: str) -> None:
        now = self._now()
        with self._lock:
            entry = self._entry(provider, key_id)
            entry["last_success_at"] = now
            entry["consecutive_failures"] = 0
            for field in ("cooldown_until", "category", "cooldown_seconds"):
                entry.pop(field, None)
            self._preferred[provider] = key_id
            # 首次成功也要写入 last_success_at；每次成功都刷新持久化时间戳。
            self._save()

    def record_failure(self, provider: str, key_id: str, error: BaseException | object) -> dict[str, Any]:
        """记录一次真实请求失败并返回冷却决策（不含异常原文与密钥）。"""
        now = self._now()
        category = classify_provider_error(error)
        seconds = cooldown_seconds_for(error, category)
        with self._lock:
            entry = self._entry(provider, key_id)
            entry["last_failure_at"] = now
            entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
            info: dict[str, Any] = {
                "category": category,
                "cooldown_seconds": seconds,
                "cooldown_until": None,
            }
            if seconds > 0:
                until = now + seconds
                entry["cooldown_until"] = until
                entry["category"] = category
                entry["cooldown_seconds"] = seconds
                info["cooldown_until"] = until
            else:
                # 已过期的旧冷却字段不能继续留在状态里，避免误读为当前仍有限流。
                for field in ("cooldown_until", "category", "cooldown_seconds"):
                    entry.pop(field, None)
            self._save()
            return info

    def status(self, provider: str, key_ids: list[str] | None = None) -> dict[str, Any]:
        """返回适合输出到日志/诊断的安全状态，不含任何 key 明文或原始错误体。"""
        now = self._now()
        with self._lock:
            ids = list(key_ids) if key_ids is not None else sorted(self._providers.get(provider, {}))
            states: list[dict[str, Any]] = []
            for key_id in ids:
                entry = self._providers.get(provider, {}).get(key_id, {})
                info = self.cooldown_info(provider, key_id, now)
                state: dict[str, Any] = {"key_id": key_id, "status": "cooling" if info else "ready"}
                if info:
                    state["category"] = info["category"]
                    state["retry_after_seconds"] = round(info["retry_after_seconds"], 3)
                    state["cooldown_until"] = _iso(info["cooldown_until"])
                if entry.get("last_success_at") is not None:
                    state["last_success_at"] = _iso(float(entry["last_success_at"]))
                if entry.get("last_failure_at") is not None:
                    state["last_failure_at"] = _iso(float(entry["last_failure_at"]))
                if entry.get("consecutive_failures"):
                    state["consecutive_failures"] = int(entry["consecutive_failures"])
                states.append(state)
            cooling = sum(1 for state in states if state["status"] == "cooling")
            if not states:
                overall = "not_configured" if key_ids is None else "unknown"
            elif cooling == len(states):
                overall = "cooling"
            elif cooling:
                overall = "degraded"
            else:
                overall = "ok"
            return {
                "provider": provider,
                "state": overall,
                "configured_keys": len(states),
                "ready_keys": len(states) - cooling,
                "cooling_keys": cooling,
                "keys": states,
            }


_DEFAULT_LOCK = threading.Lock()
_DEFAULT_STORE: ProviderHealthStore | None = None


def get_provider_health_store(path: str | None = None) -> ProviderHealthStore:
    """获取默认健康状态存储；环境变量路径变化时自动重建。"""
    global _DEFAULT_STORE
    target = (path if path is not None else os.environ.get("SMART3W_PROVIDER_HEALTH_FILE") or "").strip()
    with _DEFAULT_LOCK:
        if _DEFAULT_STORE is None or _DEFAULT_STORE.path != target:
            _DEFAULT_STORE = ProviderHealthStore(target)
        return _DEFAULT_STORE


def reset_provider_health() -> None:
    """丢弃默认内存缓存（不清空磁盘状态文件）；下次访问按当前环境重新加载。"""
    global _DEFAULT_STORE
    with _DEFAULT_LOCK:
        _DEFAULT_STORE = None
