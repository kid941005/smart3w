"""MCP 输出边界：把外部网页内容包入不可信标记，隔离提示注入。

只在 MCP 工具注册边界包装返回值；直接 Python 调用与内部缓存保持原始数据。
网页标题、摘要、正文和 CSS/XPath 抽取结果均可能被上游页面控制；URL、状态码、
错误码、时间等元数据保持原样。边界标记是缓解措施，不是权限或沙箱边界。
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable

from smart3w_untrusted import wrap_untrusted

# 可直接展示给模型的网页文本字段；URL 等机器字段不包裹，避免破坏后续抓取。
WEB_TEXT_FIELDS = frozenset(
    {
        "content",
        "snippet",
        "summary",
        "title",
        "abstract",
        "excerpt",
        "fulltext",
    }
)
SOURCE_KEYS = (
    "effective_url",
    "final_url",
    "fulltext_url",
    "url",
    "crawled_url",
    "source_url",
    "seed_url",
    "link",
)
DATA_KEYS = frozenset({"data"})


def _source_for(record: dict[str, Any], inherited: str = "") -> str:
    for key in SOURCE_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return inherited


def _wrap_data(value: Any, source: str) -> Any:
    """抽取结果 data 下的任意文本都来自网页；递归包裹非空字符串。"""
    if isinstance(value, str):
        return wrap_untrusted(value, source=source) if value else value
    if isinstance(value, list):
        return [_wrap_data(item, source) for item in value]
    if isinstance(value, dict):
        return {key: _wrap_data(item, source) for key, item in value.items()}
    return value


def _walk(value: Any, inherited_source: str = "") -> Any:
    if isinstance(value, list):
        return [_walk(item, inherited_source) for item in value]
    if not isinstance(value, dict):
        return value
    # Search result rows carry an explicit marker instead of inline wrapper
    # tags. They are already untrusted data; wrapping their title/snippet in
    # place would inflate the payload and corrupt the data fields. Consumers
    # that render these rows must wrap each marked row exactly once.
    if value.get("trust") == "untrusted":
        return dict(value)
    source = _source_for(value, inherited_source)
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, str) and item and key in WEB_TEXT_FIELDS:
            out[key] = wrap_untrusted(item, source=source)
        elif key in DATA_KEYS and isinstance(item, (dict, list)):
            out[key] = _wrap_data(item, source)
        else:
            out[key] = _walk(item, source)
    return out


def wrap_mcp_tool_output(value: Any) -> Any:
    """返回包装后的副本：只包装文本字段，不修改原结果或缓存对象。"""
    return _walk(value)


def wrap_mcp_tool(tool_fn: Callable[..., Any]) -> Callable[..., Any]:
    """包装同步/异步 MCP 工具函数；保留名称、文档与类型签名供 schema 生成。"""
    if inspect.iscoroutinefunction(tool_fn):
        async_fn = tool_fn

        @functools.wraps(async_fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return wrap_mcp_tool_output(await async_fn(*args, **kwargs))

        return async_wrapper

    @functools.wraps(tool_fn)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        return wrap_mcp_tool_output(tool_fn(*args, **kwargs))

    return sync_wrapper
