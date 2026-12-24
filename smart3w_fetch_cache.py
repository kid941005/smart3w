"""可选持久化抓取缓存：跨重启、跨进程复用正文，并保留 ETag / Last-Modified 供条件请求。

默认关闭；设置 SMART3W_FETCH_CACHE_FILE 为文件路径后启用。缓存只保存成功抓取结果，
原子写入并尽量限制为 0600；文件损坏、不可写、锁超时都按缓存未命中/不写入处理，
不影响抓取主流程。

多进程共享：
- 同一缓存路径的读写都经同目录固定 sidecar 锁文件 ``<cache>.lock`` 串行化：POSIX 用
  ``fcntl.flock``，Windows 用 ``msvcrt.locking``（非阻塞轮询 + 超时）。进程内先经过
  按路径共享的 ``threading.Lock``，弥补部分平台同一进程不同句柄互不阻塞的问题。
- 锁文件固定一个、0 字节、不随操作增删；释放时只解锁并关闭句柄，不 unlink，避免
  “删除锁文件后旧等待者与新创建者同时进入临界区”的竞态。它不会被当作缓存数据处理；
  entries 文件仍是 ``{version, entries}``。
- ``put`` 在锁内重读最新 entries、合并、裁剪（7 天过期 / max_entries / max_bytes），
  再经同目录临时文件 + fsync + os.replace 原子替换；失败或上次崩溃遗留的同名 .tmp
  会在持锁写入时被清理。

持久可观测指标：
- 指标单独存于 ``<cache>.metrics.json``（受同一把锁保护，避免每次计数都重写大缓存）。
  固定计数器：lookup_hits, lookup_misses, stale_lookups, stores, store_rejections,
  evictions, corrupt_entries, lock_timeouts；另有有界的请求级事件表 events（最多 64 个
  合法名字），供 mcp_server 通过 ``record_event(name, count)`` 记录 memory_hit / disk_hit /
  revalidate / http_304 / revalidated / coalesced / circuit_open 等。
- 锁超时或指标写失败时，增量先暂存进程内 pending，下一次成功加锁（任意操作或
  get_metrics/stats）时合并进共享文件；计数饱和到 2**63-1，事件名集合有上限，
  因此指标文件不会无限增长。
- 对外 API：get_metrics() / stats() / reset_metrics() / record_event()（别名 inc_event）。
"""

from __future__ import annotations

import errno
import hashlib
import importlib
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

PERSISTENCE_VERSION = 1
METRICS_VERSION = 1
FETCH_CACHE_FILE_ENV = "SMART3W_FETCH_CACHE_FILE"
LOCK_TIMEOUT_ENV = "SMART3W_FETCH_CACHE_LOCK_TIMEOUT"
MAX_TOTAL_BYTES_ENV = "SMART3W_FETCH_CACHE_MAX_BYTES"
MAX_PERSIST_AGE_SECONDS = 604800
MAX_ENTRY_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 64 * 1024 * 1024
DEFAULT_LOCK_TIMEOUT_SECONDS = 5.0
MAX_EVENT_KEYS = 64
MAX_COUNTER_VALUE = (1 << 63) - 1
CORE_METRICS: tuple[str, ...] = (
    "lookup_hits",
    "lookup_misses",
    "stale_lookups",
    "stores",
    "store_rejections",
    "evictions",
    "corrupt_entries",
    "lock_timeouts",
)
# mcp_server 可直接引用的事件名常量；任意符合 _EVENT_NAME_RE 的名字也可记录。
EVENT_MEMORY_HIT = "memory_hit"
EVENT_DISK_HIT = "disk_hit"
EVENT_REVALIDATE = "revalidate"
EVENT_HTTP_304 = "http_304"
EVENT_REVALIDATED = "revalidated"
EVENT_COALESCED = "coalesced"
EVENT_CIRCUIT_OPEN = "circuit_open"
# 只包含可从缓存重建的内部状态；查询筛选/窗口切片不进入持久层。
_EPHEMERAL_KEYS = ("cached", "cache_age", "cache_source", "revalidated", "not_modified", "coalesced")
_EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_LOCK_POLL_INTERVAL_SECONDS = 0.01
_LOCK_BACKEND: str | None = None  # 测试可注入 "posix" / "windows" 模拟另一平台分支
_logger = logging.getLogger("smart3w")
_REGISTRY_LOCK = threading.Lock()
_PATH_STATES: dict[str, _PathState] = {}


def _load_optional_module(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except Exception:
        return None


# Windows 上 fcntl / POSIX 上 msvcrt 不存在，缺失即为 None；测试可替换这两个句柄。
_fcntl: Any = _load_optional_module("fcntl")
_msvcrt: Any = _load_optional_module("msvcrt")


class _LockBusy(Exception):
    """锁被其他句柄占用，可重试。"""


class _LockTimedOut(Exception):
    """等待锁超过预算。"""


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _valid_event_name(name: Any) -> bool:
    return isinstance(name, str) and _EVENT_NAME_RE.fullmatch(name) is not None


def _zero_counters() -> dict[str, int]:
    return {name: 0 for name in CORE_METRICS}


def _counters_view(counters: dict[str, int]) -> dict[str, int]:
    return {name: int(counters.get(name, 0)) for name in CORE_METRICS}


def _merge_counts(
    base: dict[str, int],
    extra: dict[str, int] | None,
    *,
    allowed: tuple[str, ...] | None = None,
    max_keys: int | None = None,
) -> dict[str, int]:
    """把 extra 中合法的正增量饱和累加到 base 的副本上。"""
    merged = dict(base)
    if not extra:
        return merged
    for name, value in extra.items():
        if allowed is not None and name not in allowed:
            continue
        if not _is_positive_int(value):
            continue
        if max_keys is not None and name not in merged and len(merged) >= max_keys:
            continue
        merged[name] = min(MAX_COUNTER_VALUE, merged.get(name, 0) + int(value))
    return merged


def _path_key(path: Path) -> str:
    try:
        absolute = os.path.abspath(os.fspath(path.expanduser()))
    except Exception:
        absolute = str(path)
    return os.path.normcase(absolute)


class _PathState:
    """同一缓存路径在本进程内共享的线程锁、待落盘指标增量与最近一次指标快照。"""

    def __init__(self) -> None:
        self.thread_lock = threading.Lock()
        self._guard = threading.Lock()
        self._pending_counters: dict[str, int] = {}
        self._pending_events: dict[str, int] = {}
        self._snapshot: dict[str, int] = {}
        self._snapshot_events: dict[str, int] = {}
        self._gauges: tuple[int, int] | None = None

    def add_pending(self, counters: dict[str, int] | None = None, events: dict[str, int] | None = None) -> bool:
        accepted = False
        with self._guard:
            if counters:
                for name, value in counters.items():
                    if name not in CORE_METRICS or not _is_positive_int(value):
                        continue
                    self._pending_counters[name] = min(
                        MAX_COUNTER_VALUE, self._pending_counters.get(name, 0) + int(value)
                    )
                    accepted = True
            if events:
                for name, value in events.items():
                    if not _valid_event_name(name) or not _is_positive_int(value):
                        continue
                    if name not in self._pending_events and len(self._pending_events) >= MAX_EVENT_KEYS:
                        continue
                    self._pending_events[name] = min(
                        MAX_COUNTER_VALUE, self._pending_events.get(name, 0) + int(value)
                    )
                    accepted = True
        return accepted

    def take_pending(self) -> tuple[dict[str, int], dict[str, int]]:
        with self._guard:
            counters = self._pending_counters
            events = self._pending_events
            self._pending_counters = {}
            self._pending_events = {}
        return counters, events

    def pending_view(self) -> tuple[dict[str, int], dict[str, int]]:
        with self._guard:
            return dict(self._pending_counters), dict(self._pending_events)

    def remember(
        self,
        counters: dict[str, int],
        events: dict[str, int],
        gauges: tuple[int, int] | None = None,
    ) -> None:
        with self._guard:
            self._snapshot = dict(counters)
            self._snapshot_events = dict(events)
            if gauges is not None:
                self._gauges = gauges

    def remember_gauges(self, gauges: tuple[int, int]) -> None:
        with self._guard:
            self._gauges = gauges

    def cached_view(self) -> tuple[dict[str, int], dict[str, int], tuple[int, int] | None]:
        with self._guard:
            return dict(self._snapshot), dict(self._snapshot_events), self._gauges


def _state_for_path(path: Path) -> _PathState:
    key = _path_key(path)
    with _REGISTRY_LOCK:
        state = _PATH_STATES.get(key)
        if state is None:
            state = _PathState()
            _PATH_STATES[key] = state
        return state


_BUSY_ERRNOS = frozenset(
    code
    for code in (
        errno.EACCES,
        errno.EAGAIN,
        errno.EWOULDBLOCK,
        errno.EDEADLK,
        getattr(errno, "EDEADLOCK", errno.EDEADLK),
    )
    if code is not None
)


def _resolve_lock_kind() -> str:
    if _LOCK_BACKEND in ("posix", "windows"):
        return str(_LOCK_BACKEND)
    if _fcntl is not None and os.name != "nt":
        return "posix"
    if _msvcrt is not None:
        return "windows"
    return "none"


def _try_lock_fd(fd: int, kind: str) -> None:
    """非阻塞获取 fd 上的排他文件锁；被占用时抛 _LockBusy。"""
    if kind == "posix":
        if _fcntl is None:
            raise OSError("fcntl unavailable")
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _BUSY_ERRNOS:
                raise _LockBusy() from exc
            raise
        return
    if kind == "windows":
        if _msvcrt is None:
            raise OSError("msvcrt unavailable")
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
        try:
            _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in _BUSY_ERRNOS or exc.errno is None:
                raise _LockBusy() from exc
            raise
        return
    # kind == "none"：平台没有任何文件锁实现时退化为仅进程内互斥（仍然不崩溃）。


def _unlock_fd(fd: int, kind: str) -> None:
    try:
        if kind == "posix" and _fcntl is not None:
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        elif kind == "windows" and _msvcrt is not None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
            except OSError:
                pass
            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def _cleanup_orphan_temps(parent: Path, filename: str) -> None:
    """清理本缓存文件专属的 .tmp 残留；调用方必须已持锁，避免误删其他写者的临时文件。"""
    prefix = "." + filename + "."
    try:
        children = list(parent.iterdir())
    except OSError:
        return
    for child in children:
        name = child.name
        if name.startswith(prefix) and name.endswith(".tmp"):
            try:
                child.unlink()
            except OSError:
                pass


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """同目录临时文件 + fsync + 0600 + os.replace 原子替换；调用方必须已持锁。"""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    # 持锁期间同前缀 .tmp 只可能来自崩溃/强杀的上一次写入，可安全清理。
    _cleanup_orphan_temps(parent, path.name)
    fd, temp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    if os.name != "nt":
        try:
            dir_fd = os.open(str(parent), os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)


def _valid_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    stored_at = entry.get("stored_at")
    if isinstance(stored_at, bool) or not isinstance(stored_at, (int, float)):
        return False
    try:
        if not math.isfinite(float(stored_at)):
            return False
    except (OverflowError, ValueError):
        return False
    result = entry.get("result")
    return isinstance(result, dict) and bool(result.get("success"))


def _entry_size(entry: dict[str, Any]) -> int:
    encoded = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    return len(encoded.encode("utf-8", errors="replace"))


def _parse_env_positive_int(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _parse_env_timeout(raw: str | None, default: float) -> float:
    if raw is None:
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value < 0:
        return default
    return value


class PersistentFetchCache:
    """跨进程共享的 JSON 抓取缓存：文件锁内一致读改写、原子落盘与持久指标。"""

    def __init__(
        self,
        path: Path,
        max_entries: int = 64,
        *,
        max_bytes: int | None = None,
        lock_timeout: float | None = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self.max_entries = max(1, int(max_entries))
        if max_bytes is None:
            max_bytes = _parse_env_positive_int(os.environ.get(MAX_TOTAL_BYTES_ENV), DEFAULT_MAX_TOTAL_BYTES)
        self.max_bytes = max(1, int(max_bytes))
        if lock_timeout is None:
            lock_timeout = _parse_env_timeout(os.environ.get(LOCK_TIMEOUT_ENV), DEFAULT_LOCK_TIMEOUT_SECONDS)
        try:
            timeout = float(lock_timeout)
        except (TypeError, ValueError):
            timeout = DEFAULT_LOCK_TIMEOUT_SECONDS
        if math.isnan(timeout):
            timeout = DEFAULT_LOCK_TIMEOUT_SECONDS
        elif timeout < 0:
            timeout = 0.0
        elif math.isinf(timeout):
            timeout = DEFAULT_LOCK_TIMEOUT_SECONDS
        self.lock_timeout = timeout
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.metrics_path = self.path.with_name(self.path.name + ".metrics.json")

    @classmethod
    def from_env(
        cls,
        *,
        max_entries: int = 64,
        max_bytes: int | None = None,
        lock_timeout: float | None = None,
    ) -> PersistentFetchCache | None:
        raw = (os.environ.get(FETCH_CACHE_FILE_ENV) or "").strip()
        if not raw:
            return None
        return cls(Path(raw), max_entries=max_entries, max_bytes=max_bytes, lock_timeout=lock_timeout)

    @staticmethod
    def key_for(cache_key: object) -> str:
        encoded = json.dumps(cache_key, ensure_ascii=False, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()

    # ------------------------------------------------------------------
    # 锁与状态
    # ------------------------------------------------------------------

    def _state(self) -> _PathState:
        return _state_for_path(self.path)

    def _acquire(self) -> tuple[_PathState, int, str] | None:
        """先拿进程内线程锁再拿跨进程文件锁；失败/超时记 pending 并返回 None，不抛异常。"""
        state = self._state()
        timeout = self.lock_timeout
        deadline = time.monotonic() + timeout
        if not state.thread_lock.acquire(timeout=timeout if timeout > 0 else 0):
            state.add_pending({"lock_timeouts": 1})
            _logger.warning("抓取持久缓存进程内锁等待超时，已按未命中/不写处理")
            return None
        fd = -1
        kind = "none"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            kind = _resolve_lock_kind()
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
            fd = os.open(str(self.lock_path), flags, 0o600)
            while True:
                try:
                    _try_lock_fd(fd, kind)
                    break
                except _LockBusy:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _LockTimedOut()
                    time.sleep(min(_LOCK_POLL_INTERVAL_SECONDS, remaining))
            return state, fd, kind
        except _LockTimedOut:
            _logger.warning("抓取持久缓存文件锁等待超时，已按未命中/不写处理")
            self._close_fd(fd, kind, unlock=False)
            state.add_pending({"lock_timeouts": 1})
            state.thread_lock.release()
            return None
        except Exception as exc:
            _logger.warning("抓取持久缓存加锁失败，已忽略: %s", type(exc).__name__)
            self._close_fd(fd, kind, unlock=False)
            state.thread_lock.release()
            return None

    @staticmethod
    def _close_fd(fd: int, kind: str, *, unlock: bool) -> None:
        if fd < 0:
            return
        if unlock:
            _unlock_fd(fd, kind)
        try:
            os.close(fd)
        except OSError:
            pass

    def _release(self, state: _PathState, fd: int, kind: str) -> None:
        try:
            self._close_fd(fd, kind, unlock=True)
        finally:
            state.thread_lock.release()

    # ------------------------------------------------------------------
    # 公开读写 API
    # ------------------------------------------------------------------

    def lookup(self, cache_key: object, *, now: float | None = None) -> tuple[dict[str, Any], float] | None:
        """在锁内读取未超过最长保留期的条目，返回 (raw_result, age_seconds)。"""
        key = self.key_for(cache_key)
        explicit_now = None if now is None else float(now)
        acquired = self._acquire()
        if acquired is None:
            self._state().add_pending({"lookup_misses": 1})
            return None
        state, fd, kind = acquired
        try:
            current = time.time() if explicit_now is None else explicit_now
            raw_entries, payload_corrupt = self._read_raw_locked()
            delta: dict[str, int] = {}
            if payload_corrupt:
                delta["corrupt_entries"] = payload_corrupt
            result_value: dict[str, Any] | None = None
            hit_age = 0.0
            if key in raw_entries:
                entry = raw_entries[key]
                if not _valid_entry(entry):
                    delta["corrupt_entries"] = delta.get("corrupt_entries", 0) + 1
                else:
                    stored_at = float(entry.get("stored_at", 0.0))
                    age = max(0.0, current - stored_at)
                    if age > MAX_PERSIST_AGE_SECONDS:
                        delta["stale_lookups"] = 1
                    else:
                        result_value = dict(entry.get("result") or {})
                        hit_age = age
                        delta["lookup_hits"] = 1
            if result_value is None:
                delta["lookup_misses"] = 1
            self._apply_metrics_locked(state, delta, None)
            if result_value is None:
                return None
            return result_value, hit_age
        except Exception as exc:
            _logger.warning("抓取持久缓存读取失败，按未命中处理: %s", type(exc).__name__)
            self._state().add_pending({"lookup_misses": 1})
            return None
        finally:
            self._release(state, fd, kind)

    def put(self, cache_key: object, result: dict[str, Any], *, now: float | None = None) -> bool:
        """合并写入一个成功结果；失败仅告警/计数并返回 False，不向抓取调用方抛异常。"""
        if not isinstance(result, dict) or not result.get("success"):
            self._register_rejection()
            return False
        key = self.key_for(cache_key)
        clean = {k: v for k, v in result.items() if k not in _EPHEMERAL_KEYS}
        stored_at = time.time() if now is None else float(now)
        entry: dict[str, Any] = {"stored_at": stored_at, "result": clean}
        try:
            encoded_result = json.dumps({"result": clean}, ensure_ascii=False)
            # 与内存缓存上限同源的硬保护，避免单条异常结果把磁盘缓存撑大。
            if len(encoded_result.encode("utf-8", errors="replace")) > MAX_ENTRY_BYTES:
                self._register_rejection()
                return False
            entry_size = _entry_size(entry)
        except Exception as exc:  # noqa: BLE001 - 持久缓存故障不能影响抓取主流程
            _logger.warning("抓取持久缓存写入失败，已忽略: %s", type(exc).__name__)
            self._register_rejection()
            return False
        if entry_size > self.max_bytes:
            self._register_rejection()
            return False
        acquired = self._acquire()
        if acquired is None:
            self._register_rejection()
            return False
        state, fd, kind = acquired
        try:
            raw_entries, payload_corrupt = self._read_raw_locked()
            if now is None:
                # 持锁后再取提交时刻：等锁期间不会因时间戳偏旧被误判为“最旧”而刚写即淘汰。
                stored_at = time.time()
                entry = {"stored_at": stored_at, "result": clean}
                if _entry_size(entry) > self.max_bytes:
                    self._register_rejection()
                    return False
            raw_entries[key] = entry
            kept, corrupt_dropped, evicted_keys = self._prune(raw_entries, now=stored_at)
            stored = key in kept
            evicted = len(evicted_keys) - (0 if stored else 1)
            if evicted < 0:
                evicted = 0
            delta = {"corrupt_entries": payload_corrupt + corrupt_dropped, "evictions": evicted}
            if stored:
                delta["stores"] = 1
            else:
                delta["store_rejections"] = 1
            self._write_entries_locked(kept)
            self._apply_metrics_locked(state, delta, None)
            return stored
        except Exception as exc:  # noqa: BLE001 - 持久缓存故障不能影响抓取主流程
            _logger.warning("抓取持久缓存写入失败，已忽略: %s", type(exc).__name__)
            self._register_rejection()
            return False
        finally:
            self._release(state, fd, kind)

    def clear(self, *, reset_metrics: bool = False) -> None:
        """锁内清理 entries；默认保留持久指标，reset_metrics=True 时一并清零。"""
        acquired = self._acquire()
        if acquired is None:
            return
        state, fd, kind = acquired
        try:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                _logger.warning("抓取持久缓存清理失败: %s", type(exc).__name__)
            _cleanup_orphan_temps(self.path.parent, self.path.name)
            if reset_metrics:
                try:
                    self.metrics_path.unlink(missing_ok=True)
                except OSError as exc:
                    _logger.warning("抓取缓存指标清理失败: %s", type(exc).__name__)
                _cleanup_orphan_temps(self.metrics_path.parent, self.metrics_path.name)
                state.take_pending()
                state.remember(_zero_counters(), {}, gauges=(0, 0))
            else:
                state.remember_gauges((0, 0))
        finally:
            self._release(state, fd, kind)

    # ------------------------------------------------------------------
    # 可观测指标 API
    # ------------------------------------------------------------------

    def record_event(self, event: str, count: int = 1) -> bool:
        """记录一个请求级事件计数（如 memory_hit/revalidate/http_304/coalesced）。

        事件名须匹配 ^[a-z][a-z0-9_]{0,47}$，最多 MAX_EVENT_KEYS=64 个不同名字。
        返回 True 表示已接受（可能因锁超时先进入进程内 pending，下一次加锁时落盘）；
        False 表示被丢弃（非法名字/count、事件表已满或写入失败）。
        """
        if not _valid_event_name(event):
            return False
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return False
        state = self._state()
        acquired = self._acquire()
        if acquired is None:
            return state.add_pending(None, {event: count})
        holder, fd, kind = acquired
        try:
            _counters, events = self._apply_metrics_locked(state, None, {event: count})
            return event in events
        finally:
            self._release(holder, fd, kind)

    inc_event = record_event

    def get_metrics(self) -> dict[str, Any]:
        """返回持久累计指标：固定 8 个核心计数器 + events 事件表。锁超时时降级为最近快照+pending。"""
        state = self._state()
        acquired = self._acquire()
        if acquired is None:
            cached_c, cached_e, _gauges = state.cached_view()
            pending_c, pending_e = state.pending_view()
            counters = _merge_counts(cached_c, pending_c, allowed=CORE_METRICS)
            events = _merge_counts(cached_e, pending_e, max_keys=MAX_EVENT_KEYS)
        else:
            holder, fd, kind = acquired
            try:
                counters, events = self._apply_metrics_locked(state, None, None)
            finally:
                self._release(holder, fd, kind)
        view: dict[str, Any] = dict(_counters_view(counters))
        view["events"] = dict(events)
        return view

    def stats(self) -> dict[str, Any]:
        """get_metrics() 加上缓存仪表：entries、bytes、max_entries、max_bytes、lock_timeout。"""
        state = self._state()
        acquired = self._acquire()
        if acquired is None:
            cached_c, cached_e, cached_gauges = state.cached_view()
            pending_c, pending_e = state.pending_view()
            counters = _merge_counts(cached_c, pending_c, allowed=CORE_METRICS)
            events = _merge_counts(cached_e, pending_e, max_keys=MAX_EVENT_KEYS)
            entry_count, byte_count = cached_gauges if cached_gauges is not None else (0, 0)
        else:
            holder, fd, kind = acquired
            try:
                counters, events = self._apply_metrics_locked(state, None, None)
                entry_count, byte_count = self._gauge_locked()
                state.remember_gauges((entry_count, byte_count))
            finally:
                self._release(holder, fd, kind)
        view: dict[str, Any] = dict(_counters_view(counters))
        view["events"] = dict(events)
        view["entries"] = int(entry_count)
        view["bytes"] = int(byte_count)
        view["max_entries"] = self.max_entries
        view["max_bytes"] = self.max_bytes
        view["lock_timeout"] = self.lock_timeout
        return view

    def reset_metrics(self) -> bool:
        """锁内把持久计数器与事件表清零（保留 entries）；锁超时/写入失败返回 False。"""
        state = self._state()
        acquired = self._acquire()
        if acquired is None:
            return False
        holder, fd, kind = acquired
        try:
            discarded_c, discarded_e = state.take_pending()
            zeros = _zero_counters()
            if not self._write_metrics_locked(zeros, {}):
                state.add_pending(discarded_c, discarded_e)
                return False
            state.remember(zeros, {})
            return True
        except Exception as exc:  # noqa: BLE001 - 指标故障不影响主流程
            _logger.warning("抓取缓存指标重置失败，已忽略: %s", type(exc).__name__)
            return False
        finally:
            self._release(holder, fd, kind)

    # ------------------------------------------------------------------
    # 内部：读取/裁剪/写入/指标（调用方必须已持锁，除 _register_rejection）
    # ------------------------------------------------------------------

    def _register_rejection(self) -> None:
        self._state().add_pending({"store_rejections": 1})

    def _read_raw_locked(self) -> tuple[dict[str, Any], int]:
        """返回 (键为字符串的原始 entries 映射, 损坏 payload 计数)；损坏/不可读按空处理。"""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}, 0
        except OSError as exc:
            _logger.warning("抓取持久缓存不可读，按未命中处理: %s", type(exc).__name__)
            return {}, 0
        except UnicodeError as exc:
            _logger.warning("抓取持久缓存编码损坏，按未命中处理: %s", type(exc).__name__)
            return {}, 1
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            _logger.warning("抓取持久缓存不是有效 JSON，按未命中处理")
            return {}, 1
        if not isinstance(data, dict) or data.get("version") != PERSISTENCE_VERSION:
            _logger.warning("抓取持久缓存版本或结构不匹配，按未命中处理")
            return {}, 1
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, dict):
            _logger.warning("抓取持久缓存条目结构损坏，按未命中处理")
            return {}, 1
        entries: dict[str, Any] = {k: v for k, v in raw_entries.items() if isinstance(k, str)}
        return entries, 0

    def _prune(
        self, entries: dict[str, Any], *, now: float
    ) -> tuple[dict[str, dict[str, Any]], int, list[str]]:
        """去掉损坏/过期条目，再按 (stored_at, key) 从旧到新淘汰直到满足数量与字节上限。"""
        kept: dict[str, dict[str, Any]] = {}
        sizes: dict[str, int] = {}
        total = 0
        corrupt = 0
        for key, entry in entries.items():
            if not isinstance(key, str) or not _valid_entry(entry):
                corrupt += 1
                continue
            stored_at = float(entry["stored_at"])
            if now - stored_at > MAX_PERSIST_AGE_SECONDS:
                continue
            try:
                size = _entry_size(entry)
            except (TypeError, ValueError, OverflowError, RecursionError):
                corrupt += 1
                continue
            kept[key] = entry
            sizes[key] = size
            total += size
        evicted: list[str] = []
        while kept and (len(kept) > self.max_entries or total > self.max_bytes):
            oldest = min(kept, key=lambda k: (float(kept[k]["stored_at"]), k))
            del kept[oldest]
            total -= sizes.pop(oldest)
            evicted.append(oldest)
        return kept, corrupt, evicted

    def _write_entries_locked(self, entries: dict[str, dict[str, Any]]) -> None:
        _write_json_atomic(self.path, {"version": PERSISTENCE_VERSION, "entries": entries})

    def _read_metrics_locked(self) -> tuple[dict[str, int], dict[str, int]]:
        counters = _zero_counters()
        events: dict[str, int] = {}
        try:
            raw = self.metrics_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return counters, events
        except (OSError, UnicodeError) as exc:
            _logger.warning("抓取缓存指标文件不可读，按空指标处理: %s", type(exc).__name__)
            return counters, events
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            _logger.warning("抓取缓存指标文件不是有效 JSON，已重置指标")
            return counters, events
        if not isinstance(data, dict) or data.get("version") != METRICS_VERSION:
            _logger.warning("抓取缓存指标文件版本或结构不匹配，已重置指标")
            return counters, events
        raw_counters = data.get("counters")
        if isinstance(raw_counters, dict):
            for name in CORE_METRICS:
                value = raw_counters.get(name, 0)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    counters[name] = min(value, MAX_COUNTER_VALUE)
        raw_events = data.get("events")
        if isinstance(raw_events, dict):
            for name, value in raw_events.items():
                if len(events) >= MAX_EVENT_KEYS:
                    break
                if (
                    _valid_event_name(name)
                    and isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                ):
                    events[name] = min(value, MAX_COUNTER_VALUE)
        return counters, events

    def _write_metrics_locked(self, counters: dict[str, int], events: dict[str, int]) -> bool:
        payload = {
            "version": METRICS_VERSION,
            "counters": _counters_view(counters),
            "events": dict(events),
        }
        try:
            _write_json_atomic(self.metrics_path, payload)
            return True
        except Exception as exc:  # noqa: BLE001 - 指标故障不影响主流程
            _logger.warning("抓取缓存指标写入失败，已暂存待重试: %s", type(exc).__name__)
            return False

    def _apply_metrics_locked(
        self,
        state: _PathState,
        counters_delta: dict[str, int] | None,
        events_delta: dict[str, int] | None,
    ) -> tuple[dict[str, int], dict[str, int]]:
        """合并 pending 与本次增量并写指标文件；写失败时恢复 pending 待下次重试。"""
        try:
            counters, events = self._read_metrics_locked()
            pending_c, pending_e = state.take_pending()
            merged_c = _merge_counts(pending_c, counters_delta, allowed=CORE_METRICS)
            merged_e = _merge_counts(pending_e, events_delta, max_keys=MAX_EVENT_KEYS)
            if not merged_c and not merged_e:
                state.remember(counters, events)
                return counters, events
            new_counters = _merge_counts(counters, merged_c, allowed=CORE_METRICS)
            new_events = _merge_counts(events, merged_e, max_keys=MAX_EVENT_KEYS)
            if self._write_metrics_locked(new_counters, new_events):
                state.remember(new_counters, new_events)
                return new_counters, new_events
            state.add_pending(merged_c, merged_e)
            return new_counters, new_events
        except Exception as exc:  # noqa: BLE001 - 指标故障不影响主流程
            _logger.warning("抓取缓存指标更新失败，已忽略: %s", type(exc).__name__)
            state.add_pending(counters_delta, events_delta)
            cached_c, cached_e, _gauges = state.cached_view()
            return cached_c, cached_e

    def _gauge_locked(self) -> tuple[int, int]:
        raw_entries, _payload_corrupt = self._read_raw_locked()
        current = time.time()
        count = 0
        total = 0
        for entry in raw_entries.values():
            if not _valid_entry(entry):
                continue
            stored_at = float(entry["stored_at"])
            if current - stored_at > MAX_PERSIST_AGE_SECONDS:
                continue
            try:
                size = _entry_size(entry)
            except (TypeError, ValueError, OverflowError, RecursionError):
                continue
            count += 1
            total += size
        return count, total


def clear_persistent_fetch_cache() -> bool:
    """按当前环境变量清理持久缓存文件；未启用返回 False。"""
    store = PersistentFetchCache.from_env()
    if store is None:
        return False
    store.clear()
    return True
