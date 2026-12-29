"""协作式取消作用域：让已超时的融合工作线程停止写入共享状态。

Python 线程无法被强制终止；融合等待预算耗尽后，仍在运行的 provider 调用
可能稍后才返回。这里用 ContextVar 携带本次尝试的取消事件，工作线程在写
额度账本、健康状态或活动轨迹前检查事件，避免把被放弃的结果记入状态。
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_ATTEMPT_CANCEL: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "smart3w_attempt_cancel", default=None
)


def attempt_cancelled() -> bool:
    """当前尝试是否已被取消；非取消作用域内始终为 False。"""
    event = _ATTEMPT_CANCEL.get()
    return bool(event is not None and event.is_set())


@contextmanager
def attempt_cancellation(event: threading.Event | None = None) -> Iterator[threading.Event]:
    """在作用域内绑定一个取消事件，退出时恢复外层上下文。"""
    cancel_event = event if event is not None else threading.Event()
    token = _ATTEMPT_CANCEL.set(cancel_event)
    try:
        yield cancel_event
    finally:
        _ATTEMPT_CANCEL.reset(token)
