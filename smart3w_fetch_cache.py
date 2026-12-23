"""可选持久化抓取缓存：跨重启复用正文，并保留 ETag / Last-Modified 供条件请求。

默认关闭；设置 SMART3W_FETCH_CACHE_FILE 为文件路径后启用。缓存只保存成功抓取结果，
原子写入并尽量限制为 0600；文件损坏或不可写时按缓存未命中处理，不影响抓取主流程。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

PERSISTENCE_VERSION = 1
FETCH_CACHE_FILE_ENV = "SMART3W_FETCH_CACHE_FILE"
MAX_PERSIST_AGE_SECONDS = 604800
# 只包含可从缓存重建的内部状态；查询筛选/窗口切片不进入持久层。
_EPHEMERAL_KEYS = ("cached", "cache_age", "cache_source", "revalidated", "not_modified", "coalesced")
_logger = logging.getLogger("smart3w")
_STORE_LOCK = threading.RLock()


class PersistentFetchCache:
    """进程内串行、原子落盘的 JSON 抓取缓存。单 worker 使用，不面向多进程并发写。"""

    def __init__(self, path: Path, max_entries: int = 64) -> None:
        self.path = Path(path).expanduser()
        self.max_entries = max(1, int(max_entries))

    @classmethod
    def from_env(cls, *, max_entries: int = 64) -> PersistentFetchCache | None:
        raw = (os.environ.get(FETCH_CACHE_FILE_ENV) or "").strip()
        if not raw:
            return None
        return cls(Path(raw), max_entries=max_entries)

    @staticmethod
    def key_for(cache_key: object) -> str:
        encoded = json.dumps(cache_key, ensure_ascii=False, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()

    def lookup(self, cache_key: object, *, now: float | None = None) -> tuple[dict[str, Any], float] | None:
        """读取未超过最长保留期的条目，返回 (raw_result, age_seconds)。"""
        with _STORE_LOCK:
            entry = self._entries().get(self.key_for(cache_key))
        if not isinstance(entry, dict):
            return None
        stored_at = entry.get("stored_at")
        result = entry.get("result")
        if (
            not isinstance(stored_at, (int, float))
            or isinstance(stored_at, bool)
            or not isinstance(result, dict)
            or not result.get("success")
        ):
            return None
        current = time.time() if now is None else float(now)
        age = max(0.0, current - float(stored_at))
        if age > MAX_PERSIST_AGE_SECONDS:
            return None
        return dict(result), age

    def put(self, cache_key: object, result: dict[str, Any], *, now: float | None = None) -> bool:
        """合并写入一个成功结果；失败仅告警返回 False，不向抓取调用方抛异常。"""
        if not isinstance(result, dict) or not result.get("success"):
            return False
        key = self.key_for(cache_key)
        clean = {k: v for k, v in result.items() if k not in _EPHEMERAL_KEYS}
        stored_at = time.time() if now is None else float(now)
        try:
            encoded = json.dumps({"result": clean}, ensure_ascii=False)
            # 与内存缓存上限同源的硬保护，避免单条异常结果把磁盘缓存撑大。
            if len(encoded.encode("utf-8", errors="replace")) > 8 * 1024 * 1024:
                return False
            with _STORE_LOCK:
                entries = self._entries()
                entries[key] = {"stored_at": stored_at, "result": clean}
                entries = self._prune(entries, now=stored_at)
                self._write(entries)
            return True
        except Exception as exc:  # noqa: BLE001 - 持久缓存故障不能影响抓取主流程
            _logger.warning("抓取持久缓存写入失败，已忽略: %s", type(exc).__name__)
            return False

    def clear(self) -> None:
        with _STORE_LOCK:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                _logger.warning("抓取持久缓存清理失败: %s", type(exc).__name__)

    def _entries(self) -> dict[str, dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            _logger.warning("抓取持久缓存不可读，按未命中处理: %s", type(exc).__name__)
            return {}
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            _logger.warning("抓取持久缓存不是有效 JSON，按未命中处理")
            return {}
        if not isinstance(data, dict) or data.get("version") != PERSISTENCE_VERSION:
            return {}
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, dict):
            return {}
        return {k: v for k, v in raw_entries.items() if isinstance(k, str) and isinstance(v, dict)}

    def _prune(self, entries: dict[str, dict[str, Any]], *, now: float) -> dict[str, dict[str, Any]]:
        kept = {}
        for key, entry in entries.items():
            stored_at = entry.get("stored_at")
            result = entry.get("result")
            if (
                not isinstance(stored_at, (int, float))
                or isinstance(stored_at, bool)
                or not isinstance(result, dict)
                or not result.get("success")
            ):
                continue
            if now - float(stored_at) > MAX_PERSIST_AGE_SECONDS:
                continue
            kept[key] = entry
        while len(kept) > self.max_entries:
            oldest = min(kept, key=lambda k: float(kept[k].get("stored_at", 0)))
            del kept[oldest]
        return kept

    def _write(self, entries: dict[str, dict[str, Any]]) -> None:
        payload = {"version": PERSISTENCE_VERSION, "entries": entries}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix="." + self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                pass
            os.replace(temp_name, self.path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise


def clear_persistent_fetch_cache() -> bool:
    """按当前环境变量清理持久缓存文件；未启用返回 False。"""
    store = PersistentFetchCache.from_env()
    if store is None:
        return False
    store.clear()
    return True
