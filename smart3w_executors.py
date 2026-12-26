"""MCP 同步工具的有界执行隔离。

同步工具不再直接占用 MCP SDK 的默认线程池：控制面（job/doctor）与数据面
分别使用独立的固定上限执行器，避免大量慢抓取或搜索占满默认线程后连任务查询、
健康检查也无法响应。同步函数本体保持不变，仅在 MCP 注册边界切换为异步调度；
异步工具（interact）保持原样。
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

CONTROL_LANE = "control"
DATA_LANE = "data"

# 独立的有界容量：控制面只做本地状态/健康检查，数据面承载搜索、抓取与批处理入口。
LANE_MAX_WORKERS = {CONTROL_LANE: 4, DATA_LANE: 16}
CONTROL_TOOLS = frozenset({"smart3w_job", "smart3w_doctor"})


class ToolExecutor:
    """带固定线程上限的同步函数执行器；每次调用传递当前 contextvars。"""

    def __init__(self, name: str, max_workers: int) -> None:
        if type(max_workers) is not int or max_workers < 1:
            raise ValueError("max_workers 必须是正整数")
        self.name = name
        self.max_workers = max_workers
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix=f"smart3w-{name}",
        )

    async def run(self, func: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        loop = asyncio.get_running_loop()
        context = contextvars.copy_context()
        call = functools.partial(context.run, func, *args, **kwargs)
        return await loop.run_in_executor(self._executor, call)

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=not wait)


_EXECUTORS: dict[str, ToolExecutor] = {}


def get_executor(lane: str) -> ToolExecutor:
    executor = _EXECUTORS.get(lane)
    if executor is None:
        if lane not in LANE_MAX_WORKERS:
            raise ValueError(f"未知执行通道: {lane}")
        executor = ToolExecutor(lane, LANE_MAX_WORKERS[lane])
        _EXECUTORS[lane] = executor
    return executor


def shutdown_executors() -> None:
    """关闭并清空已创建的通道（主要用于测试/进程收尾）。"""
    executors = list(_EXECUTORS.values())
    _EXECUTORS.clear()
    for executor in executors:
        executor.shutdown(wait=False)


def lane_for_tool(tool_fn: Callable[..., Any]) -> str:
    return CONTROL_LANE if getattr(tool_fn, "__name__", "") in CONTROL_TOOLS else DATA_LANE


def isolate_mcp_tool(tool_fn: Callable[..., Any], lane: str | None = None) -> Callable[..., Any]:
    """把同步工具包装为在指定有界执行器运行的异步函数；异步工具原样返回。"""
    if inspect.iscoroutinefunction(tool_fn):
        return tool_fn
    selected = lane or lane_for_tool(tool_fn)
    if selected not in LANE_MAX_WORKERS:
        raise ValueError(f"未知执行通道: {selected}")

    @functools.wraps(tool_fn)
    async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
        return await get_executor(selected).run(tool_fn, *args, **kwargs)

    return async_wrapper
