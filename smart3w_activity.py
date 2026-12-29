"""轻量搜索活动轨迹：有界、默认仅内存、只存安全摘要。

设计约束：
- 默认只保存在进程内存中；仅当 SMART3W_ACTIVITY_LOG 非空时才追加 JSONL 摘要行。
- 环形缓冲同时受条目数（SMART3W_ACTIVITY_MAX_ENTRIES，默认 256）与估算序列化
  字节数（SMART3W_ACTIVITY_MAX_BYTES，默认 131072）约束，超限淘汰最旧并累计 droppedCount。
- 只保存白名单摘要字段：查询仅保留脱敏后的 ≤80 字符预览（短查询可能完整显示），
  绝不保存结果正文/snippet、原始请求响应、API key、指纹或异常原文；
  失败只保存分类与安全错误码。
- 线程安全；顶层调用通过 contextvars 隔离，并发融合等 worker 线程需显式传入活动上下文。

公开 API：
- activity_snapshot(limit=20, *, owner=None) -> dict：JSON 可序列化的只读摘要；
  指定 owner 时 recent/totals/storedCount/droppedCount 仅统计该 owner。
- activity_call(query="", *, owner="core")：顶层调用上下文管理器，yield ActivityCall。
- record_engine(provider, *, status, ...)：记录一次 provider 尝试（engine）。
- current_activity() -> ActivityCall | None：当前调用上下文。
- reset_activity()：清空内存状态与当前上下文（测试/显式重置）。
- activity_config() -> dict：读取当前环境配置。
"""

from __future__ import annotations

import contextvars
import gzip
import json
import os
import re
import shutil
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from smart3w_provider_health import FAILURE_CATEGORIES, classify_provider_error
from smart3w_redact import redact_secrets

__all__ = [
    "ActivityCall",
    "activity_call",
    "activity_config",
    "activity_snapshot",
    "current_activity",
    "record_engine",
    "reset_activity",
]

DEFAULT_MAX_ENTRIES = 256
DEFAULT_MAX_BYTES = 131072
DEFAULT_LOG_MAX_BYTES = 262144
DEFAULT_LOG_MAX_ARCHIVES = 3
MAX_SNAPSHOT_LIMIT = 500
QUERY_PREVIEW_LIMIT = 80

_STATUSES = ("ok", "empty", "failed")
_PHASES = ("initial", "top_up", "cache", "singleflight")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_ERROR_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,40}$")
_TYPE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_WHITESPACE_RE = re.compile(r"\s+")


def _env_positive_int(name: str, default: int, *, maximum: int | None = None) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw, 10)
    except (TypeError, ValueError):
        return default
    if value < 1:
        return default
    if maximum is not None and value > maximum:
        return maximum
    return value


def activity_config() -> dict[str, Any]:
    """读取活动轨迹配置；非法环境变量回退默认值。"""
    return {
        "maxEntries": _env_positive_int(
            "SMART3W_ACTIVITY_MAX_ENTRIES", DEFAULT_MAX_ENTRIES, maximum=100000
        ),
        "maxBytes": _env_positive_int(
            "SMART3W_ACTIVITY_MAX_BYTES", DEFAULT_MAX_BYTES, maximum=64 * 1024 * 1024
        ),
        "logPath": (os.environ.get("SMART3W_ACTIVITY_LOG") or "").strip(),
        "logMaxBytes": _env_positive_int(
            "SMART3W_ACTIVITY_LOG_MAX_BYTES", DEFAULT_LOG_MAX_BYTES, maximum=64 * 1024 * 1024
        ),
        "logMaxArchives": _env_positive_int(
            "SMART3W_ACTIVITY_LOG_MAX_ARCHIVES", DEFAULT_LOG_MAX_ARCHIVES, maximum=64
        ),
    }


def _non_negative_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float) and value == value and value >= 0:
        return int(value)
    return 0


def _now_ms() -> int:
    return int(time.time() * 1000)


def _safe_name(value: object, default: str = "unknown") -> str:
    if not isinstance(value, str):
        return default
    candidate = value.strip()
    if not candidate:
        return default
    if len(candidate) > 64:
        candidate = candidate[:64]
    if _NAME_RE.match(candidate):
        return candidate
    return default


def _query_preview(query: object, limit: int = QUERY_PREVIEW_LIMIT) -> str:
    if not isinstance(query, str) or not query:
        return ""
    try:
        cleaned = redact_secrets(query)
    except Exception:
        cleaned = ""
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


class _FailureSignal:
    """把无异常对象的安全错误码交给 classify_provider_error，不携带任何原文。"""

    __slots__ = ("code", "status", "category", "provider_code", "provider_message")

    def __init__(self, code: str = "", status: int = 0, category: str = "") -> None:
        self.code = code if isinstance(code, str) else ""
        self.status = status if isinstance(status, int) and not isinstance(status, bool) else 0
        self.category = category if isinstance(category, str) else ""
        self.provider_code = ""
        self.provider_message = ""


def _safe_error_code(value: object) -> str:
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    if _ERROR_CODE_RE.match(candidate):
        return candidate
    return ""


def _failure_details(
    error: BaseException | object | None = None,
    *,
    error_code: object = "",
    category: object = "",
    status: int = 0,
) -> tuple[str, str]:
    """返回 (category, error_code)，只读取分类/代码，绝不读取或保存异常文本。"""
    code = _safe_error_code(error_code)
    explicit_category = category if isinstance(category, str) and category in FAILURE_CATEGORIES else ""
    if error is not None:
        if not code:
            code = _safe_error_code(getattr(error, "code", ""))
        if not code:
            type_name = type(error).__name__
            code = type_name if _TYPE_NAME_RE.match(type_name) else "ERROR"
        if explicit_category:
            resolved = explicit_category
        else:
            try:
                resolved = classify_provider_error(error)
            except Exception:
                resolved = "unknown"
    else:
        signal = _FailureSignal(code=code, status=status, category=explicit_category)
        try:
            resolved = classify_provider_error(signal)
        except Exception:
            resolved = "unknown"
        if not code:
            code = "ERROR"
    if resolved not in FAILURE_CATEGORIES:
        resolved = "unknown"
    return resolved, code


def _estimate_bytes(record: dict[str, Any]) -> int:
    try:
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        text = "{}"
    return len(text.encode("utf-8"))


class _ActivityStore:
    """线程安全的有界活动摘要存储；可选追加 JSONL 并轮转 gzip 归档。"""

    def __init__(self, config: dict[str, Any]) -> None:
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._entries: deque[tuple[dict[str, Any], int]] = deque()
        self._bytes = 0
        self._seq = 0
        self._dropped = 0
        self._dropped_by_owner: dict[str, int] = {}
        self._calls = 0
        self._engines = 0
        self._by_status: dict[str, int] = {"ok": 0, "empty": 0, "failed": 0, "cached": 0}
        self._by_provider: dict[str, dict[str, int]] = {}
        self.capacity = int(config["maxEntries"])
        self.max_bytes = int(config["maxBytes"])
        self.log_path = str(config["logPath"] or "")
        self.log_max_bytes = int(config["logMaxBytes"])
        self.log_max_archives = int(config["logMaxArchives"])
        self._config_key = (
            self.capacity,
            self.max_bytes,
            self.log_path,
            self.log_max_bytes,
            self.log_max_archives,
        )

    def next_id(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def append(self, record: dict[str, Any]) -> None:
        with self._lock:
            if "id" not in record or not isinstance(record.get("id"), int):
                self._seq += 1
                record["id"] = self._seq
            size = _estimate_bytes(record)
            self._entries.append((record, size))
            self._bytes += size
            self._update_totals_locked(record)
            while self._entries and (
                len(self._entries) > self.capacity or self._bytes > self.max_bytes
            ):
                _old, old_size = self._entries.popleft()
                self._bytes -= old_size
                self._dropped += 1
                old_owner = _old.get("owner")
                if isinstance(old_owner, str) and old_owner:
                    self._dropped_by_owner[old_owner] = (
                        self._dropped_by_owner.get(old_owner, 0) + 1
                    )
        if self.log_path:
            self._persist(record)

    def _update_totals_locked(self, record: dict[str, Any]) -> None:
        kind = record.get("kind")
        if kind == "call":
            self._calls += 1
        else:
            self._engines += 1
        status = record.get("status")
        if status in _STATUSES:
            self._by_status[status] += 1
        cached = record.get("cached") is True
        if cached:
            self._by_status["cached"] += 1
        if kind == "engine":
            name = record.get("name")
            key = name if isinstance(name, str) and name else "unknown"
            bucket = self._by_provider.get(key)
            if bucket is None:
                bucket = {"ok": 0, "empty": 0, "failed": 0, "cached": 0}
                self._by_provider[key] = bucket
            if status in _STATUSES:
                bucket[status] += 1
            if cached:
                bucket["cached"] += 1

    def _totals_for_locked(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """按给定记录集合重新汇总；owner 视图只统计属于该 owner 的记录。"""
        calls = 0
        engines = 0
        by_status: dict[str, int] = {"ok": 0, "empty": 0, "failed": 0, "cached": 0}
        by_provider: dict[str, dict[str, int]] = {}
        for record in records:
            kind = record.get("kind")
            if kind == "call":
                calls += 1
            else:
                engines += 1
            status = record.get("status")
            if status in _STATUSES:
                by_status[status] += 1
            cached = record.get("cached") is True
            if cached:
                by_status["cached"] += 1
            if kind == "engine":
                name = record.get("name")
                key = name if isinstance(name, str) and name else "unknown"
                bucket = by_provider.get(key)
                if bucket is None:
                    bucket = {"ok": 0, "empty": 0, "failed": 0, "cached": 0}
                    by_provider[key] = bucket
                if status in _STATUSES:
                    bucket[status] += 1
                if cached:
                    bucket["cached"] += 1
        return {
            "calls": calls,
            "engines": engines,
            "byStatus": by_status,
            "byProvider": dict(sorted(by_provider.items())),
        }

    def snapshot(self, limit: int, owner: str | None = None) -> dict[str, Any]:
        """返回摘要；指定 owner 时 recent/totals/storedCount/droppedCount 均按该 owner 过滤。"""
        with self._lock:
            items = list(self._entries)
            if owner is not None:
                items = [
                    (record, size) for record, size in items if record.get("owner") == owner
                ]
                records = [record for record, _size in items]
                totals = self._totals_for_locked(records)
                dropped = self._dropped_by_owner.get(owner, 0)
            else:
                records = [record for record, _size in items]
                totals = {
                    "calls": self._calls,
                    "engines": self._engines,
                    "byStatus": dict(self._by_status),
                    "byProvider": {
                        name: dict(bucket) for name, bucket in sorted(self._by_provider.items())
                    },
                }
                dropped = self._dropped
            selected = items[-limit:] if limit > 0 else []
            recent = [dict(record) for record, _size in selected]
            return {
                "enabled": True,
                "capacity": self.capacity,
                "maxBytes": self.max_bytes,
                "storedCount": len(items),
                "droppedCount": dropped,
                "totals": totals,
                "recent": recent,
            }

    @staticmethod
    def _archive_files(path: Path) -> list[tuple[int, Path]]:
        prefix = path.name + "."
        found: list[tuple[int, Path]] = []
        try:
            children = list(path.parent.iterdir())
        except OSError:
            return []
        for child in children:
            try:
                if not child.is_file():
                    continue
            except OSError:
                continue
            name = child.name
            if not (name.startswith(prefix) and name.endswith(".gz")):
                continue
            suffix = name[len(prefix):-3]
            index = int(suffix) if suffix.isdigit() else -1
            found.append((index, child))
        found.sort(key=lambda item: (item[0], item[1].name))
        return found

    def _rotate_locked(self, path: Path) -> None:
        archives = self._archive_files(path)
        next_index = (max((index for index, _ in archives), default=0) + 1)
        archive = path.with_name(f"{path.name}.{next_index}.gz")
        tmp = path.with_name(f".{path.name}.{next_index}.gz.tmp")
        try:
            with open(path, "rb") as source, gzip.open(tmp, "wb") as target:
                shutil.copyfileobj(source, target)
            os.replace(tmp, archive)
            try:
                path.unlink()
            except OSError:
                pass
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return
        archives = self._archive_files(path)
        while len(archives) > self.log_max_archives:
            _index, old = archives.pop(0)
            try:
                old.unlink()
            except OSError:
                pass

    def _persist(self, record: dict[str, Any]) -> None:
        """追加一条摘要 JSONL；任何写入/轮转失败都静默忽略，不影响搜索主流程。"""
        if not self.log_path:
            return
        try:
            line = (
                json.dumps(record, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
            ).encode("utf-8")
            path = Path(self.log_path)
            with self._log_lock:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        current = path.stat().st_size
                    except OSError:
                        current = 0
                    if current > 0 and current + len(line) > self.log_max_bytes:
                        self._rotate_locked(path)
                    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
                    fd = os.open(str(path), flags, 0o600)
                    try:
                        view = memoryview(line)
                        written = 0
                        while written < len(line):
                            chunk = os.write(fd, view[written:])
                            if chunk <= 0:
                                raise OSError("short activity log write")
                            written += chunk
                    finally:
                        os.close(fd)
                except (OSError, ValueError, TypeError):
                    return
        except Exception:
            return


_STORE_LOCK = threading.Lock()
_STORE: _ActivityStore | None = None
_CALL_VAR: contextvars.ContextVar[ActivityCall | None] = contextvars.ContextVar(
    "smart3w_activity_call", default=None
)


def _get_store() -> _ActivityStore:
    global _STORE
    config = activity_config()
    key = (
        int(config["maxEntries"]),
        int(config["maxBytes"]),
        str(config["logPath"] or ""),
        int(config["logMaxBytes"]),
        int(config["logMaxArchives"]),
    )
    with _STORE_LOCK:
        if _STORE is None or _STORE._config_key != key:
            _STORE = _ActivityStore(config)
        return _STORE


def reset_activity() -> None:
    """清空内存活动轨迹并重置当前上下文（仅测试/显式重置）。"""
    global _STORE
    with _STORE_LOCK:
        _STORE = None
    try:
        _CALL_VAR.set(None)
    except Exception:
        pass


def current_activity() -> "ActivityCall | None":
    """返回当前线程/上下文的顶层搜索活动调用；无则 None。"""
    try:
        return _CALL_VAR.get()
    except Exception:
        return None


class ActivityCall:
    """一次顶层搜索调用的活动句柄；持有预留 id 与开始时间。"""

    __slots__ = (
        "_store",
        "_lock",
        "_closed",
        "call_id",
        "owner",
        "query_preview",
        "query_length",
        "started",
    )

    def __init__(self, store: _ActivityStore, owner: str, query: object) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._closed = False
        self.owner = _safe_name(owner, "core")
        self.query_preview = _query_preview(query)
        self.query_length = len(query) if isinstance(query, str) else 0
        self.started = time.perf_counter()
        self.call_id = store.next_id()

    def finish(
        self,
        *,
        status: str = "ok",
        result_count: object = 0,
        latency_ms: object = None,
        cached: object = False,
        provider: object = "",
        error: BaseException | object | None = None,
        error_code: object = "",
        category: object = "",
    ) -> None:
        """完成并写入一条 call 记录；重复调用只生效一次，异常全部吞掉。"""
        try:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
            if error is not None:
                status = "failed"
                resolved_category, resolved_code = _failure_details(
                    error, error_code=error_code, category=category
                )
            elif status == "failed":
                resolved_category, resolved_code = _failure_details(
                    None, error_code=error_code or "SEARCH_FAILED", category=category
                )
            else:
                resolved_category, resolved_code = None, None
                if status not in _STATUSES:
                    status = "failed"
                    resolved_category, resolved_code = _failure_details(
                        None, error_code=error_code or "SEARCH_FAILED", category=category
                    )
            if latency_ms is None:
                latency_value = int(round((time.perf_counter() - self.started) * 1000.0))
            else:
                latency_value = _non_negative_int(latency_ms)
            provider_name = _safe_name(provider, "") if provider else ""
            record: dict[str, Any] = {
                "id": self.call_id,
                "timestamp": _now_ms(),
                "kind": "call",
                "name": "search",
                "owner": self.owner,
                "status": status,
                "resultCount": _non_negative_int(result_count),
                "latencyMs": _non_negative_int(latency_value),
                "cached": bool(cached),
                "provider": provider_name,
                "queryPreview": self.query_preview,
                "queryLength": self.query_length,
                "errorCode": resolved_code if status == "failed" else None,
                "category": resolved_category if status == "failed" else None,
            }
            self._store.append(record)
        except Exception:
            return

    def finish_from_result(self, result: object) -> None:
        """按统一搜索结果字典完成 call 记录（成功/空结果/失败）。"""
        try:
            if not isinstance(result, dict):
                self.finish(status="failed", error_code="INVALID_RESPONSE")
                return
            success = bool(result.get("success"))
            raw_count = result.get("result_count")
            if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
                raw_results = result.get("results")
                raw_count = len(raw_results) if isinstance(raw_results, list) else 0
            if success:
                status = "ok" if raw_count > 0 else "empty"
                error_code = ""
            else:
                status = "failed"
                error_code = result.get("error_code") or "SEARCH_FAILED"
            raw_provider = result.get("provider") or result.get("engine") or ""
            self.finish(
                status=status,
                result_count=raw_count,
                cached=bool(result.get("cached")),
                provider=raw_provider if isinstance(raw_provider, str) else "",
                error_code=error_code,
            )
        except Exception:
            return


@contextmanager
def activity_call(query: object = "", *, owner: str = "core") -> Iterator[ActivityCall]:
    """建立一次顶层搜索调用上下文；异常时记录 failed call 后原样抛出。"""
    call = ActivityCall(_get_store(), owner, query)
    token = _CALL_VAR.set(call)
    try:
        yield call
    except BaseException as exc:
        call.finish(error=exc)
        raise
    else:
        call.finish()
    finally:
        try:
            _CALL_VAR.reset(token)
        except Exception:
            try:
                _CALL_VAR.set(None)
            except Exception:
                pass


def record_engine(
    provider: object,
    *,
    status: str = "ok",
    result_count: object = 0,
    latency_ms: object = 0,
    error: BaseException | object | None = None,
    error_code: object = "",
    category: object = "",
    cached: object = False,
    phase: str = "initial",
    activity: ActivityCall | None = None,
) -> None:
    """记录一次 provider 尝试（engine 摘要）；不保存任何正文/异常原文/密钥。"""
    try:
        if status not in _STATUSES:
            status = "failed" if error is not None else "ok"
        name = _safe_name(provider, "unknown")
        phase_name = phase if phase in _PHASES else "initial"
        if status == "failed":
            resolved_category, resolved_code = _failure_details(
                error, error_code=error_code, category=category
            )
        else:
            resolved_category, resolved_code = None, None
        context = activity if activity is not None else current_activity()
        call_id = context.call_id if context is not None else None
        owner = context.owner if context is not None else None
        store = _get_store()
        record_id = store.next_id()
        record: dict[str, Any] = {
            "id": record_id,
            "timestamp": _now_ms(),
            "kind": "engine",
            "name": name,
            "provider": name,
            "callId": call_id,
            "owner": owner,
            "status": status,
            "resultCount": _non_negative_int(result_count),
            "latencyMs": _non_negative_int(latency_ms),
            "cached": bool(cached),
            "category": resolved_category if status == "failed" else None,
            "errorCode": resolved_code if status == "failed" else None,
            "phase": phase_name,
        }
        store.append(record)
    except Exception:
        return


def activity_snapshot(limit: int = 20, *, owner: str | None = None) -> dict[str, Any]:
    """返回只读活动摘要（JSON 可序列化）；limit 非法回退 20，最大 500。

    owner 非空时只返回该 owner 的 recent/totals/storedCount/droppedCount；
    owner=None 保留全局视图（仅内部/测试使用）。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        limit = 20
    limit = min(limit, MAX_SNAPSHOT_LIMIT)
    owner_filter = _safe_name(owner, "") if owner is not None else None
    if owner is not None and not owner_filter:
        owner_filter = ""
    try:
        return _get_store().snapshot(limit, owner=owner_filter)
    except Exception as exc:
        return {
            "enabled": True,
            "capacity": 0,
            "maxBytes": 0,
            "storedCount": 0,
            "droppedCount": 0,
            "totals": {
                "calls": 0,
                "engines": 0,
                "byStatus": {"ok": 0, "empty": 0, "failed": 0, "cached": 0},
                "byProvider": {},
            },
            "recent": [],
            "error": type(exc).__name__,
        }
