"""请求级资源预算：截止时间与累计字节数。

背景（P0-3 / P1-1）：crawl / extract / search(read_top) 会并发抓取多个 URL，
此前只有单次子进程超时，没有整请求预算；宽站或慢站可以把一次 MCP 调用拖到
客户端超时，并同时驻留数百 MB 正文。本模块提供：

- `RequestDeadline`：整请求墙钟截止时间，供各工具收紧子进程超时；
- `ByteBudget`：请求内累计正文上限，超限后停止继续抓取并标记 truncated。
"""

from __future__ import annotations

import contextvars
import threading
import time

DEFAULT_REQUEST_BUDGET_SECONDS = 110.0

_deadline_var: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "smart3w_request_deadline", default=None
)


def set_deadline(seconds: float | None) -> contextvars.Token[float | None]:
    if seconds is None or seconds <= 0:
        return _deadline_var.set(None)
    return _deadline_var.set(time.monotonic() + seconds)


def reset_deadline(token: contextvars.Token[float | None]) -> None:
    _deadline_var.reset(token)


def request_deadline(default_seconds: float = DEFAULT_REQUEST_BUDGET_SECONDS) -> float:
    """当前请求的截止时间；独立进程/测试未设置时按默认预算计算。"""
    current = _deadline_var.get()
    if current is None:
        return time.monotonic() + max(1.0, default_seconds)
    return current


def remaining(default_seconds: float = DEFAULT_REQUEST_BUDGET_SECONDS) -> float:
    return max(0.0, request_deadline(default_seconds) - time.monotonic())


class ByteBudget:
    """线程安全的累计字节预算；`reserve` 失败表示预算已耗尽。"""

    def __init__(self, limit: int):
        self.limit = max(0, int(limit))
        self._used = 0
        self._lock = threading.Lock()
        self.exhausted = False

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.limit - self._used)

    def reserve(self, amount: int) -> bool:
        amount = max(0, int(amount))
        with self._lock:
            if self._used + amount > self.limit:
                self.exhausted = True
                return False
            self._used += amount
            return True

    def release(self, amount: int) -> None:
        amount = max(0, int(amount))
        with self._lock:
            self._used = max(0, self._used - amount)
