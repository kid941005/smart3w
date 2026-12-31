#!/usr/bin/env python3
"""Smart3W 核心逻辑：搜索 / Sitemap 解析 / 正文压缩。

本模块不依赖 MCP，也不依赖 shell，供 MCP 服务与 scripts/smart3w_utils.py
CLI 包装层共同调用，避免“MCP → bash → Python”的重复子进程与重复解析。
"""

import json
import math
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
import xml.etree.ElementTree as ET
from typing import TypedDict

import httpx

from smart3w_activity import ActivityCall, activity_call, current_activity, record_engine
from smart3w_auth import current_owner
from smart3w_cancellation import attempt_cancelled
from smart3w_dates import normalize_published_at
from smart3w_fusion import (
    FUSION_PROVIDER_LIMITS,
    get_fusion_budget_seconds,
    merge_fusion_rows,
    run_fusion,
    select_fusion_providers,
)
from smart3w_pinned_transport import OutboundPinningError, _build_pinned_transport
from smart3w_provider_config import DEFAULT_SEARXNG_INSTANCE, effective_searxng_instance, load_provider_config
from smart3w_provider_health import classify_provider_error, get_provider_health_store
from smart3w_query import parse_query
from smart3w_rank import finalize_results
from smart3w_result_meta import attach_result_meta
from smart3w_search_providers import (
    PROVIDERS,
    ProviderError,
    free_provider_chain,
    provider_attempt_budget,
    provider_cooling_info,
    provider_keyless_capable,
    resolve_chain,
    resolve_requested_provider,
    search_external,
)
from smart3w_time_capabilities import (
    rank_chain_by_time,
    searxng_time_range,
    time_filter_capability,
    time_window,
    validate_time_range,
)
from smart3w_url_utils import (
    PolicyRedirectHandler,
    env_flag,
    normalize_url,
    proxy_for_url,
    url_policy_error,
    url_policy_result,
    url_shape_error,
    urllib_explicit_proxy_handler,
)

DEFAULT_INSTANCE = DEFAULT_SEARXNG_INSTANCE
SEARCH_TIMEOUT = 30
SITEMAP_TIMEOUT = 15
MAX_SITEMAP_BYTES = 10 * 1024 * 1024
SITEMAP_MAX_DEPTH = 2
SITEMAP_MAX_FETCHES = 100
SITEMAP_TOTAL_TIMEOUT = 120
SEARXNG_MAX_PAGES = 10
# 判断“是否可能还有下一页”时假设的最小页大小；SMART3W_SEARXNG_PAGE_SIZE 可覆盖
SEARXNG_PAGE_SIZE = 10
SEARCH_TOTAL_TIMEOUT = 120
MAX_SEARCH_BYTES = 10 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# SearXNG 结果补充字段白名单：通用字段对所有分类生效，其余按 category 选择。
_SEARXNG_COMMON_EXTRA_FIELDS = ("author", "source")
_SEARXNG_CATEGORY_EXTRA_FIELDS = {
    "images": ("img_src", "thumbnail_src", "resolution", "img_format"),
    "science": (
        "doi",
        "pdf_url",
        "html_url",
        "journal",
        "publisher",
        "authors",
        "date_of_publication",
        "issn",
        "isbn",
    ),
    "it": (
        "package_name",
        "homepage",
        "source_code_url",
        "license_name",
        "license_url",
        "maintainer",
        "tags",
        "popularity",
    ),
}
_SEARXNG_PUBLISHED_KEYS = ("publishedDate", "published_date", "pubdate", "date")

SEARCH_TIME_RANGES = ("", "day", "week", "month", "year")
FETCH_MODES = ("smart", "get", "fetch", "stealthy")

IMAGE_ATTRS = ("src", "data-src", "data-original")
WECHAT_IMAGE_ATTRS = ("data-src", "src", "data-original")
SKIP_TAGS = ("script", "style", "nav", "footer", "header", "aside")
CONTAINER_TAGS = ("section", "article", "div", "main", "body", "html", "figure")
HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class SitemapError(RuntimeError):
    """Sitemap 获取 / 解析失败；CLI 与 MCP 分别转换为退出码和结构化错误。"""


def _ssl_context():
    """返回 SSL 上下文；SMART3W_SSL_VERIFY=0/off/false 时关闭证书校验（仅限自签实例）。"""
    ctx = ssl.create_default_context()
    if not env_flag("SMART3W_SSL_VERIFY", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


class _SitemapRedirectHandler(PolicyRedirectHandler):
    """Sitemap 专用重定向处理器；策略实现统一复用 PolicyRedirectHandler。"""


def _open_sitemap(req):
    """用带逐跳校验的 opener 打开 sitemap 请求。"""
    proxy_handler = urllib_explicit_proxy_handler()
    opener = urllib.request.build_opener(
        _SitemapRedirectHandler(),
        urllib.request.HTTPSHandler(context=_ssl_context()),
        *([proxy_handler] if proxy_handler is not None else []),
    )
    return opener.open(req, timeout=SITEMAP_TIMEOUT)


def _searxng_allow_private() -> bool:
    """SearXNG 私网放行开关：全局抓取放行或独立 SearXNG 通道放行任一开启即可。"""
    return env_flag("SMART3W_ALLOW_PRIVATE_IPS", False) or env_flag("SMART3W_ALLOW_PRIVATE_SEARXNG", False)


def _searxng_policy(url: str):
    return url_policy_result(url, max_length=65536, allow_private=_searxng_allow_private())


class _BufferedSearchResponse:
    """_open_search 返回的内存响应；保持 read()/context manager/headers/url 约定。"""

    def __init__(self, body: bytes, headers: dict[str, str], url: str, status_code: int = 200):
        self._body = body
        self.headers = headers
        self.url = url
        self.status_code = status_code

    def read(self, amt: int | None = None) -> bytes:
        if amt is None or amt < 0:
            return self._body
        return self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _SearchRedirectHandler(urllib.request.HTTPRedirectHandler):
    """SearXNG 重定向处理器：逐跳执行完整 URL 策略（含私网拦截/独立放行）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        blocked = _searxng_policy(newurl).error
        if blocked:
            raise urllib.error.HTTPError(newurl, 403, f"搜索重定向目标被拒绝: {blocked}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_search(req, timeout=SEARCH_TIMEOUT):
    """打开 SearXNG 请求：逐跳 URL 策略 + 直连固定已校验 IP，禁止静默重解析。

    默认拦截私网/保留地址（防止 WebUI 配置或查询参数把服务端变成内网探针）；
    运维自建本地 SearXNG 时可设置 SMART3W_ALLOW_PRIVATE_SEARXNG=1（或全局
    SMART3W_ALLOW_PRIVATE_IPS=1）显式放行。直连且 SMART3W_DNS_PIN 开启时，
    策略判定与实际 TCP 连接共用同一次 DNS 解析结果。代理路径由代理解析。
    """
    try:
        requested = float(timeout)
    except (TypeError, ValueError):
        requested = float(SEARCH_TIMEOUT)
    total = max(1.0, min(float(SEARCH_TIMEOUT), requested))
    deadline = time.monotonic() + total
    try:
        current = req.full_url
    except AttributeError:
        current = str(req)
    headers = {str(key): str(value) for key, value in req.header_items()}
    headers.setdefault("User-Agent", USER_AGENT)
    max_redirects = 10
    for _hop in range(max_redirects + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"搜索请求超时（>{total:.1f}s）")
        proxy = proxy_for_url(current)
        verify = env_flag("SMART3W_SSL_VERIFY", True)
        pin_direct = proxy is None and env_flag("SMART3W_DNS_PIN", True)
        policy = _searxng_policy(current)
        if policy.error:
            raise ValueError(f"搜索目标被拒绝: {policy.error}")
        timeout_obj = httpx.Timeout(remaining, connect=min(remaining, 10.0))
        if pin_direct:
            if not policy.host or not policy.resolved_ips:
                raise OutboundPinningError(
                    "策略放行但本轮未解析出可固定的 IP，拒绝未固定的 SearXNG 直连: "
                    f"{current}（如确需关闭固定请显式设置 SMART3W_DNS_PIN=0）"
                )
            transport = _build_pinned_transport(policy.host, policy.resolved_ips, verify=verify)
            client = httpx.Client(
                follow_redirects=False,
                timeout=timeout_obj,
                trust_env=False,
                transport=transport,
                headers=headers,
            )
        else:
            client = httpx.Client(
                follow_redirects=False,
                timeout=timeout_obj,
                trust_env=False,
                proxy=proxy,
                verify=verify,
                headers=headers,
            )
        with client:
            with client.stream("GET", current, headers=headers) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError(f"搜索重定向缺少 Location: {current}")
                    current = urllib.parse.urljoin(str(response.url), location)
                    continue
                response.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_SEARCH_BYTES:
                        raise ValueError(f"搜索响应超过上限 {MAX_SEARCH_BYTES} 字节")
                    chunks.append(chunk)
                return _BufferedSearchResponse(
                    b"".join(chunks), dict(response.headers), str(response.url), response.status_code
                )
    raise ValueError("搜索重定向次数过多")


_MARKDOWN_IMAGE_PART_RE = re.compile(r'^!\[(?:\\.|[^\]\\])*\]\((\S+)(?:\s+"(?:\\.|[^"\\])*")?\)$')
_MARKDOWN_IMAGE_ANY_RE = re.compile(r"!\[(?:\\.|[^\]\\])*\]\([^)\n]+\)")


def _escape_markdown_image_alt(value):
    """保留图片替代文本，转义会破坏 Markdown 链接语法的字符并折叠空白。"""
    text = " ".join(str(value or "").split())
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _escape_markdown_image_title(value):
    text = " ".join(str(value or "").split())
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _img_markdown(node, attrs=IMAGE_ATTRS):
    """从 img 节点提取 Markdown 图片（保留 alt 与 title）；无有效 src 时返回 None。"""
    for attr in attrs:
        src = node.get(attr)
        if not src or src.startswith("data:"):
            continue
        if src.startswith("//"):
            src = "https:" + src
        alt = _escape_markdown_image_alt(node.get("alt"))
        title = _escape_markdown_image_title(node.get("title"))
        suffix = f' "{title}"' if title else ""
        return f"![{alt}]({src}{suffix})"
    return None


def _markdown_image_key(part):
    """按图片目标 URL 生成去重键；不是单个 Markdown 图片块时返回 None。"""
    match = _MARKDOWN_IMAGE_PART_RE.match(part)
    return match.group(1) if match else None


def _is_list_item(part):
    """判断 Markdown 片段是否为列表项（含缩进的嵌套项）。"""
    stripped = part.lstrip()
    return stripped.startswith(("- ", "* ")) or (stripped[:1].isdigit() and ". " in stripped[:5])


def _normalize_markdown_lists(text):
    """把 Markdown 无序列表符号统一为 '-'，保持缩进层级。"""
    lines = []
    for line in text.split("\n"):
        stripped = line.lstrip()
        indent = line[: len(line) - len(stripped)]
        if stripped.startswith("* "):
            line = indent + "- " + stripped[2:]
        lines.append(line)
    return "\n".join(lines)


def _dedupe_parts(parts):
    """去除空段落、重复图片与连续重复文本，输出单块 Markdown 文本。"""
    lines = []
    seen_images = set()
    prev = None
    for part in parts:
        part = part.strip()
        if not part:
            continue
        image_key = _markdown_image_key(part)
        if image_key is not None:
            if image_key in seen_images:
                continue
            seen_images.add(image_key)
        elif part == prev:
            continue
        lines.append(part)
        prev = part

    # 相邻列表项用单换行连接（紧凑列表），其余块用空行分隔
    out: list[str] = []
    prev_is_list = False
    for part in lines:
        is_list = _is_list_item(part)
        if out:
            out.append("\n" if (is_list and prev_is_list) else "\n\n")
        out.append(part)
        prev_is_list = is_list
    return "".join(out).strip()


def _render_inline(node, img_attrs=IMAGE_ATTRS):
    """递归渲染行内内容：链接、加粗/斜体、行内代码、换行、图片。"""
    parts = []
    for child in getattr(node, "children", []):
        if isinstance(child, str):
            parts.append(child)
            continue
        name = getattr(child, "name", None)
        if name is None:
            parts.append(str(child))
            continue
        if name in SKIP_TAGS:
            continue
        if name == "img":
            md = _img_markdown(child, img_attrs)
            if md:
                parts.append(md)
        elif name == "a":
            text = _render_inline(child, img_attrs).strip()
            href = (child.get("href") or "").strip()
            if href.lower().startswith(("javascript:", "data:")):
                href = ""
            parts.append(f"[{text}]({href})" if text and href else text)
        elif name == "br":
            parts.append("\n")
        elif name == "code":
            parts.append("`" + child.get_text() + "`")
        elif name in ("strong", "b"):
            text = _render_inline(child, img_attrs)
            parts.append(f"**{text}**" if text.strip() else "")
        elif name in ("em", "i"):
            text = _render_inline(child, img_attrs)
            parts.append(f"*{text}*" if text.strip() else "")
        else:
            parts.append(_render_inline(child, img_attrs))
    return "".join(parts)


def _paragraph_text(node, img_attrs=IMAGE_ATTRS):
    """行内渲染后压缩空白；保留显式换行（br），避免段落内换行被吞掉。"""
    text = _render_inline(node, img_attrs)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _render_table(node, img_attrs=IMAGE_ATTRS):
    """把 <table> 渲染为 Markdown 表格（首行作为表头），展开 rowspan/colspan。"""

    def _span(cell, name: str) -> int:
        try:
            value = int((cell.get(name) or "1").strip())
        except (AttributeError, ValueError):
            return 1
        return min(max(value, 1), 1000)

    grid: list[list[str]] = []
    for row_index, tr in enumerate(node.find_all("tr")):
        while len(grid) <= row_index:
            grid.append([])
        column = 0
        for cell in tr.find_all(["td", "th"], recursive=False):
            while column < len(grid[row_index]) and grid[row_index][column] != "":
                column += 1
            text = _paragraph_text(cell, img_attrs).replace("|", "\\|")
            rowspan = _span(cell, "rowspan")
            colspan = _span(cell, "colspan")
            for dr in range(rowspan):
                target_row = row_index + dr
                while len(grid) <= target_row:
                    grid.append([])
                while len(grid[target_row]) < column + colspan:
                    grid[target_row].append("")
                for dc in range(colspan):
                    if grid[target_row][column + dc] == "":
                        grid[target_row][column + dc] = text
            column += colspan

    rows = [row for row in grid if any(cell for cell in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    has_header = node.find("th") is not None
    header = rows[0] if has_header else [""] * width
    data_rows = rows[1:] if has_header else rows
    out = ["| " + " | ".join(header) + " |"]
    out.append("| " + " | ".join(["---"] * width) + " |")
    for row in data_rows:
        out.append("| " + " | ".join(row) + " |")
    return "\n".join(out)


def _render_list(node, out, depth=0, img_attrs=IMAGE_ATTRS):
    """递归渲染 <ul>/<ol>；嵌套列表缩进输出，避免父项文本与子项重复。"""
    ordered = node.name == "ol"
    indent = "  " * depth
    for index, item in enumerate(node.find_all("li", recursive=False), start=1):
        inline_parts = []
        nested_lists = []
        for child in item.children:
            if isinstance(child, str):
                inline_parts.append(child)
                continue
            name = getattr(child, "name", None)
            if name in SKIP_TAGS:
                continue
            if name in ("ul", "ol"):
                nested_lists.append(child)
            else:
                inline_parts.append(_render_inline(child, img_attrs))
        text = " ".join(" ".join(inline_parts).split())
        marker = f"{index}." if ordered else "-"
        if text:
            out.append(f"{indent}{marker} {text}")
        for nested in nested_lists:
            _render_list(nested, out, depth + 1, img_attrs)


def _render_blocks(container, out, depth=0, img_attrs=IMAGE_ATTRS):
    """按文档顺序递归渲染块级节点；每个节点只渲染一次，避免嵌套重复输出。"""
    buffer: list[str] = []

    def flush():
        if not buffer:
            return
        text = " ".join(" ".join(buffer).split())
        buffer.clear()
        if text:
            out.append(text)

    for child in container.children:
        if isinstance(child, str):
            buffer.append(child)
            continue
        name = getattr(child, "name", None)
        if name is None or name in SKIP_TAGS:
            continue
        if name in HEADING_LEVELS:
            flush()
            text = _paragraph_text(child, img_attrs)
            if text:
                out.append("#" * HEADING_LEVELS[name] + " " + text)
        elif name == "p":
            flush()
            text = _paragraph_text(child, img_attrs)
            if text:
                out.append(text)
        elif name in ("ul", "ol"):
            flush()
            _render_list(child, out, depth, img_attrs)
        elif name == "blockquote":
            flush()
            inner: list[str] = []
            _render_blocks(child, inner, depth, img_attrs)
            for block in inner:
                out.extend("> " + line for line in block.splitlines())
        elif name == "pre":
            flush()
            code = child.get_text().rstrip("\n")
            if code.strip():
                out.append("```\n" + code + "\n```")
        elif name == "table":
            flush()
            table = _render_table(child, img_attrs)
            if table:
                out.append(table)
        elif name == "img":
            flush()
            md = _img_markdown(child, img_attrs)
            if md:
                out.append(md)
        elif name in CONTAINER_TAGS:
            flush()
            _render_blocks(child, out, depth, img_attrs)
        else:
            # 行内元素或未知块：按行内内容累积，稍后合并为段落
            buffer.append(_render_inline(child, img_attrs))
    flush()


def _extract_blocks(container, wechat=False):
    """遍历容器，按文档顺序渲染全部块级内容，避免嵌套节点重复输出。"""
    parts: list[str] = []
    _render_blocks(container, parts, 0, WECHAT_IMAGE_ATTRS if wechat else IMAGE_ATTRS)
    return parts


def _decode_html_bytes(raw: bytes) -> str:
    """按 BOM / meta charset / 常见中文编码解码 HTML，避免 GBK 页面被静默丢弃。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    candidates = []
    # meta charset 可能出现在较长 head 之后（如大段脚本），扫描前 1MB 而不是 4KB
    match = re.search(rb"charset\s*=\s*['\"]?([A-Za-z0-9_.:-]+)", raw[:1_048_576], re.I)
    if match:
        declared = match.group(1).decode("ascii", "ignore").lower()
        if declared in ("gb2312", "gbk"):
            declared = "gb18030"
        candidates.append(declared)
    candidates.extend(["utf-8", "gb18030"])
    for encoding in dict.fromkeys(candidates):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


_APP_HIDDEN_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object", "embed"})
_SPARSE_EXTRACTION_CHARS = 400
_SPARSE_COVERAGE_THRESHOLD = 0.5
_COVERAGE_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]")
_APP_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_SCRIPT_BODY_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.I | re.S)
_SCRIPT_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{9,}")
_SCRIPT_LITERAL_RE = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/',
    re.S,
)


def _coverage_tokens(text):
    return set(_COVERAGE_TOKEN_RE.findall((text or "").casefold()))


def _coverage_ratio(candidate, visible_tokens):
    if not visible_tokens:
        return 1.0
    return len(_coverage_tokens(candidate) & visible_tokens) / len(visible_tokens)


def _leaks_hidden_script(text, html, min_identifiers=3):
    """判断候选正文是否把原始 <script> 代码当成可见正文输出。

    Rust/Readability 偶尔会把渲染后 DOM 中残留的内联脚本一并转成 Markdown；
    脚本内容既不可见也不属于正文。先去掉引号字符串与注释中的字面量，
    只统计剩余可执行代码里长度至少 10 的标识符，要求至少 3 个且覆盖集合的 40%，
    避免文章偶然提及一个函数名，或把内联 JSON 数据页误判为代码泄漏。
    可见的示例代码位于 pre/code 而非 script 中，不受此检测影响。
    """
    if not text or not html:
        return False
    script_text = "\n".join(_SCRIPT_BODY_RE.findall(html))
    if not script_text:
        return False
    code_text = _SCRIPT_LITERAL_RE.sub(" ", script_text)
    identifiers = set(_SCRIPT_IDENTIFIER_RE.findall(code_text))
    if len(identifiers) < min_identifiers:
        return False
    leaked = sum(1 for identifier in identifiers if identifier in text)
    return leaked >= min_identifiers and leaked / len(identifiers) >= 0.4


def _prune_nonvisible_tags(root):
    """原地移除不参与可见正文的节点：脚本样式、导航侧栏、hidden/inert/aria-hidden 与内联隐藏样式。"""
    for tag in list(root.find_all(True)):
        attrs = getattr(tag, "attrs", None)
        if attrs is None:  # 已随父节点一起移除
            continue
        name = (tag.name or "").lower()
        if name in _APP_HIDDEN_TAGS or name in ("nav", "aside"):
            tag.decompose()
            continue
        if tag.has_attr("hidden") or tag.has_attr("inert"):
            tag.decompose()
            continue
        if (attrs.get("aria-hidden") or "").strip().lower() == "true":
            tag.decompose()
            continue
        style = attrs.get("style") or ""
        if isinstance(style, str) and _APP_HIDDEN_STYLE_RE.search(style):
            tag.decompose()


def _visible_app_markdown(html, fallback_title=""):
    """构造仅含可见 DOM 的兜底 Markdown，并返回可见词集合用于覆盖度审计。

    Rust/Readability 面向文章正文，会整段丢弃 header/footer 和 hidden 子树；
    对浏览器渲染后的 SPA 初始界面，可见标题和页脚提示可能正是主要内容。
    这里只用于稀疏抽取的质量兜底：忽略 hidden/aria-hidden/display:none，
    不保留脚本样式，也不输出隐藏的表单控件、菜单或弹窗。
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    title = " ".join(title_tag.get_text(" ", strip=True).split()) if title_tag else ""
    if not title:
        title = fallback_title
    head = soup.find("head")
    if head is not None:
        head.decompose()
    _prune_nonvisible_tags(soup)
    # 文章模式会跳过 header/footer；在兜底模式下展开二者以保留可见标题与提示，
    # 菜单/侧栏等 nav/aside 仍作为模板噪声排除。
    for tag in list(soup.find_all(["header", "footer"])):
        if getattr(tag, "attrs", None) is not None:
            tag.unwrap()
    root = soup.body or soup
    visible_tokens = _coverage_tokens(root.get_text(" ", strip=True))
    blocks = _extract_blocks(root, wechat=False)
    if title and blocks and blocks[0].startswith("# ") and blocks[0][2:].strip() == title:
        blocks = blocks[1:]
    parts = []
    if title:
        parts.append("# " + title)
    parts.extend(blocks)
    return _dedupe_parts(parts), visible_tokens


def compress_html(input_path, output_path):
    """提取正文并转为 Markdown；文章抽取过稀时用可见 DOM 兜底，成功返回 True。"""
    try:
        with open(input_path, "rb") as f:
            html = _decode_html_bytes(f.read())
        if not html.strip():
            return False

        def _write(text):
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            return True

        rust_text = None
        try:
            from smart3w_rust import html_to_markdown as _rust_html_to_markdown

            rust_markdown = _rust_html_to_markdown(html)
        except Exception:
            rust_markdown = None
        # 懒加载图片使用 data-src/data-original，html2md 只识别 src；
        # 若 Rust 产物丢失了这些图片则回退纯 Python，保证图片不丢
        lazy_images = "data-src" in html or "data-original" in html
        if rust_markdown and not (lazy_images and not _MARKDOWN_IMAGE_ANY_RE.search(rust_markdown)):
            # Rust 产物统一走列表符号规范化 + 去重，与纯 Python 输出格式保持一致
            parts = [_normalize_markdown_lists(part) for part in rust_markdown.split("\n\n") if part.strip()]
            rust_text = _dedupe_parts(parts) or None
        rust_leaks = bool(rust_text and _leaks_hidden_script(rust_text, html))
        if rust_text and len(rust_text) >= _SPARSE_EXTRACTION_CHARS and not rust_leaks:
            return _write(rust_text)

        from bs4 import BeautifulSoup
        from readability import Document

        with warnings.catch_warnings():
            # readability-lxml 内部对 Tag 做真值判断，会向 CLI stderr 泄漏警告
            warnings.simplefilter("ignore", FutureWarning)
            # readability 去掉 class/style 后无法再分辨可见性，必须在解析前剔除隐藏节点，
            # 否则 display:none/aria-hidden 的占位符会混入 python_text。
            readability_soup = BeautifulSoup(html, "html.parser")
            _prune_nonvisible_tags(readability_soup)
            doc = Document(str(readability_soup))
        title = (doc.title() or "").strip()

        # 仅在抽取结果过短时做覆盖度审计，正常长文不承担额外解析成本
        app_markdown = ""
        app_tokens = None
        if rust_text:
            try:
                app_markdown, app_tokens = _visible_app_markdown(html, title)
            except Exception:
                return _write(rust_text)
            if rust_leaks:
                # Rust 输出混入 <script> 代码说明该页面是渲染后的整页 DOM；
                # 直接用可见 DOM 兜底，避免再选入同样保留隐藏占位符的候选。
                if app_markdown:
                    return _write(app_markdown)
            elif _coverage_ratio(rust_text, app_tokens) >= _SPARSE_COVERAGE_THRESHOLD:
                return _write(rust_text)

        python_text = None
        try:
            # content() 比 summary() 保留更多结构（列表/表格/代码块），更利于 Markdown 保真
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                rendered = doc.content()
            soup = BeautifulSoup(rendered, "html.parser")
            for tag in soup.find_all(SKIP_TAGS):
                tag.decompose()
            body = _extract_blocks(soup, wechat=False)
            # 页面标题与正文首个标题重复时只保留正文标题，避免重复输出
            if title and body and body[0].startswith("# ") and body[0][2:].strip() == title:
                body = body[1:]
            parts = []
            if title:
                parts.append("# " + title)
            parts.extend(body)
            python_text = _dedupe_parts(parts) or None
        except Exception:
            python_text = None

        python_leaks = bool(python_text and _leaks_hidden_script(python_text, html))
        if app_tokens is None and (python_text is None or len(python_text) < _SPARSE_EXTRACTION_CHARS):
            try:
                app_markdown, app_tokens = _visible_app_markdown(html, title)
            except Exception:
                app_tokens = None
        if app_tokens is not None:
            if (
                python_text
                and not python_leaks
                and _coverage_ratio(python_text, app_tokens) >= _SPARSE_COVERAGE_THRESHOLD
            ):
                return _write(python_text)
            # 文章抽取器遗漏了可见 SPA 界面；优先保留覆盖可见 DOM 的兜底结果
            if app_markdown and _coverage_ratio(app_markdown, app_tokens) > 0:
                return _write(app_markdown)
        if python_text and not python_leaks:
            return _write(python_text)
        if rust_text and not rust_leaks:
            return _write(rust_text)
        if app_markdown:
            return _write(app_markdown)
        # 所有候选都疑似泄漏时仍不丢失正文；调用方以此作为最后兜底。
        if python_text:
            return _write(python_text)
        if rust_text:
            return _write(rust_text)
        return False
    except Exception as exc:  # 压缩失败不中断抓取，调用方会回退为原始 HTML
        print(f"compress 失败: {exc}", file=sys.stderr)
        return False


def compress_wechat(input_path, output_path):
    """微信文章专用提取（js_content / rich_media_content）；成功返回 True。"""
    try:
        with open(input_path, "rb") as f:
            html = _decode_html_bytes(f.read())
        if not html.strip():
            return False

        try:
            from smart3w_rust import wechat_to_markdown as _rust_wechat_to_markdown

            rust_markdown = _rust_wechat_to_markdown(html)
        except Exception:
            rust_markdown = None
        lazy_images = "data-src" in html or "data-original" in html
        if rust_markdown and len(rust_markdown) > 50 and not (lazy_images and "![](" not in rust_markdown):
            parts = [_normalize_markdown_lists(part) for part in rust_markdown.split("\n\n") if part.strip()]
            text = _dedupe_parts(parts)
            if text and len(text) > 50:
                with open(output_path, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
                return True

        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup.find_all(SKIP_TAGS):
            tag.decompose()

        content_div = soup.find("div", id="js_content")
        if content_div is None:
            content_div = soup.find("div", class_="rich_media_content")
        if content_div is None:
            return False

        text = _dedupe_parts(_extract_blocks(content_div, wechat=True))
        if not text or len(text) <= 50:
            return False
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        return True
    except Exception as exc:
        print(f"compress-wechat 失败: {exc}", file=sys.stderr)
        return False


def _search_instances(primary):
    """返回去重后的实例列表：主实例 + SEARXNG_INSTANCES 环境变量中的备用实例。"""
    seen = []
    candidates = [primary if isinstance(primary, str) else ""] + [
        x.strip() for x in os.environ.get("SEARXNG_INSTANCES", "").split(",") if x.strip()
    ]
    for url in candidates:
        url = (url or "").strip().rstrip("/")
        if url and url not in seen:
            seen.append(url)
    return seen


def _as_list(value):
    """把 SearXNG 返回的 engines/positions 归一化为标量 list，兼容字符串/数字与 None。"""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, (str, int, float)) and not isinstance(item, bool)]
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [value]
    return []


def _fetch_search(
    instance, query, count, language, time_range, categories, safesearch, engines, pageno=1, timeout=SEARCH_TIMEOUT
):
    """请求单个 SearXNG 实例，返回原始 JSON。timeout 受单请求上限约束。"""
    shape_error = url_shape_error(instance, max_length=8192)
    if shape_error:
        raise ValueError(f"实例地址无效: {shape_error}")
    params = {"q": query, "format": "json"}
    if language:
        params["language"] = language
    if time_range:
        params["time_range"] = time_range
    if categories:
        params["categories"] = categories
    # 显式发送 0，避免不同实例的默认 safesearch 配置改变结果
    params["safesearch"] = str(safesearch)
    if engines:
        params["engines"] = engines
    if pageno > 1:
        params["pageno"] = str(pageno)
    url = f"{instance.rstrip('/')}/search?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with _open_search(req, timeout=timeout) as resp:
        try:
            body = resp.read(MAX_SEARCH_BYTES + 1)
        except TypeError:  # 兼容只支持无参 read 的假响应/旧实现
            body = resp.read()
        if len(body) > MAX_SEARCH_BYTES:
            raise ValueError(f"搜索响应超过大小上限 {MAX_SEARCH_BYTES} 字节")
        return json.loads(body.decode("utf-8"))


def _search_page_size_hint():
    """SMART3W_SEARXNG_PAGE_SIZE：0/未设置表示按首屏实际条数自适应翻页。"""
    raw = os.environ.get("SMART3W_SEARXNG_PAGE_SIZE", "").strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _unresponsive_engines(payload):
    """把 SearXNG 的 unresponsive_engines 归一化为 [[engine, reason], ...] 并去重。"""
    entries: list[list[str]] = []
    raw = payload.get("unresponsive_engines") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return entries
    for item in raw:
        if isinstance(item, (list, tuple)) and item:
            engine = str(item[0]).strip()
            reason = str(item[1]).strip() if len(item) > 1 and item[1] else ""
            pair = [engine, reason]
        elif isinstance(item, str):
            pair = [item.strip(), ""]
        else:
            continue
        if pair[0] and pair not in entries:
            entries.append(pair)
    return entries


def _describe_unresponsive(entries):
    """把不可用引擎列表压成一行原因，用于错误与日志。"""
    return "; ".join(f"{engine}: {reason}" if reason else engine for engine, reason in entries)


def _as_engine_list(value):
    """engines 统一为字符串，避免上下文中混入数字导致 sorted() 崩溃。"""
    return [str(item) for item in _as_list(value)]


def _published_fields(result):
    """从 SearXNG 结果中提取发布时间；部分引擎返回 publishedDate。"""
    raw: str | int | float | None = None
    for key in _SEARXNG_PUBLISHED_KEYS:
        candidate = result.get(key)
        if isinstance(candidate, str) and candidate.strip():
            raw = candidate.strip()
            break
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
            raw = candidate
            break
    if raw is None:
        return {}
    published_at = normalize_published_at(raw)
    if not published_at:
        return {}
    return {"published_at": published_at, "published_at_source": "searxng"}


def _published_raw(result):
    """原始发布时间无法解析时保留字符串，避免信息丢失。"""
    for key in _SEARXNG_PUBLISHED_KEYS:
        candidate = result.get(key)
        if isinstance(candidate, (str, int, float)) and not isinstance(candidate, bool):
            text = str(candidate).strip()
            if text:
                return text
    existing = result.get("published_raw")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    return ""


def _searxng_category(result):
    raw = result.get("category")
    return raw.strip() if isinstance(raw, str) else ""


def _searxng_primary_engine(result):
    raw = result.get("engine")
    return raw.strip() if isinstance(raw, str) else ""


def _clean_extra_value(value):
    """只保留短标量或标量列表，去掉空值与嵌套对象。"""
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        cleaned: list[object] = []
        for item in value:
            if isinstance(item, str):
                text = item.strip()
                if text:
                    cleaned.append(text)
            elif isinstance(item, (int, float, bool)):
                cleaned.append(item)
        return cleaned or None
    return None


def _searxng_extra(result, category):
    """按白名单提取通用/分类专属补充字段，集中到 extra。"""
    allowed = list(_SEARXNG_COMMON_EXTRA_FIELDS)
    allowed.extend(_SEARXNG_CATEGORY_EXTRA_FIELDS.get((category or "").lower(), ()))
    extra = {}
    existing = result.get("extra")
    if isinstance(existing, dict):
        for key, value in existing.items():
            if key in allowed:
                cleaned = _clean_extra_value(value)
                if cleaned is not None:
                    extra[key] = cleaned
    for key in allowed:
        if key not in result:
            continue
        cleaned = _clean_extra_value(result.get(key))
        if cleaned is not None:
            extra[key] = cleaned
    return extra


def _searxng_engine_positions(result, normalized):
    """主引擎到原始位置的映射；归一化第二轮只复制，不再从 positions 推断。"""
    positions = {}
    existing = result.get("engine_positions")
    if isinstance(existing, dict):
        for engine, value in existing.items():
            if isinstance(engine, str) and engine.strip() and isinstance(value, int) and not isinstance(value, bool):
                positions[engine.strip()] = value
    if not positions and not normalized:
        for engine, value in zip(_as_list(result.get("engines")), _as_list(result.get("positions"))):
            text = str(engine).strip()
            if text and isinstance(value, int) and not isinstance(value, bool):
                positions.setdefault(text, value)
    return positions


def _merge_engine_positions(current, incoming):
    merged = dict(current) if isinstance(current, dict) else {}
    for engine, value in (incoming or {}).items():
        if not isinstance(value, int) or isinstance(value, bool):
            continue
        previous = merged.get(engine)
        if not isinstance(previous, int) or isinstance(previous, bool):
            merged[engine] = value
        else:
            merged[engine] = min(previous, value)
    return merged


def _merge_results(merged, results, provider="", include_raw=False, normalized=False):
    """按规范化 URL 合并多页/多引擎结果；返回新增条目数。

    provider 为空表示 SearXNG 原始结果：它的 content 是搜索片段，
    不能当作正文。第三方 provider 的结果带 provider/snippet/content，
    content 才是可选正文，read_top 可以直接复用。
    normalized=True 表示传入的是已经过本函数第一轮归一化的结果（search_web
    二次合并），此时只保留/合并补充字段，不从 positions 重新推断 raw。
    """
    added = 0
    for result in results or []:
        if not isinstance(result, dict):
            continue
        raw_url = result.get("url")
        if not isinstance(raw_url, str):
            continue
        key = normalize_url(raw_url)
        if not key:
            continue
        result_provider = result.get("provider") if isinstance(result.get("provider"), str) else provider
        external = bool(result_provider and result_provider != "searxng")
        category = ""
        engine_name = ""
        extra = {}
        engine_positions = {}
        raw_payload = None
        if not external:
            category = _searxng_category(result)
            engine_name = _searxng_primary_engine(result)
            extra = _searxng_extra(result, category)
            engine_positions = _searxng_engine_positions(result, normalized)
            if include_raw:
                if normalized:
                    existing_raw = result.get("raw")
                    if isinstance(existing_raw, dict):
                        raw_payload = existing_raw
                else:
                    raw_payload = result
        published = _published_fields(result)
        if not published and result.get("published_at"):
            published = {
                "published_at": result["published_at"],
                "published_at_source": result.get("published_at_source") or result_provider,
            }
        if not published.get("published_at") and not external:
            raw_text = _published_raw(result)
            if raw_text:
                published["published_raw"] = raw_text
        if key in merged:
            prev = merged[key]
            prev["engines"] = sorted(set(prev.get("engines") or []) | set(_as_engine_list(result.get("engines"))))
            if result_provider:
                providers = set(prev.get("providers") or [])
                providers.add(result_provider)
                prev["providers"] = sorted(providers)
            positions = (prev.get("positions") or []) + _as_list(result.get("positions"))
            prev["positions"] = list(dict.fromkeys(positions))
            if prev.get("score") in (None, "") and result.get("score") is not None:
                prev["score"] = result["score"]
            if external:
                if result.get("content") and not prev.get("content"):
                    prev["content"] = result["content"]
                if result.get("summary") and not prev.get("summary"):
                    prev["summary"] = result["summary"]
                rank = result.get("provider_rank")
                if isinstance(rank, int) and not isinstance(rank, bool):
                    current = prev.get("provider_rank")
                    prev["provider_rank"] = rank if not isinstance(current, int) else min(current, rank)
                authority = result.get("authority")
                if isinstance(authority, int) and authority > (prev.get("authority") or 0):
                    prev["authority"] = authority
            else:
                if not prev.get("category") and category:
                    prev["category"] = category
                if not prev.get("engine") and engine_name:
                    prev["engine"] = engine_name
                if extra:
                    existing_extra = prev.get("extra")
                    merged_extra = dict(existing_extra) if isinstance(existing_extra, dict) else {}
                    for extra_key, extra_value in extra.items():
                        merged_extra.setdefault(extra_key, extra_value)
                    prev["extra"] = merged_extra
                if engine_positions:
                    prev["engine_positions"] = _merge_engine_positions(prev.get("engine_positions"), engine_positions)
                if raw_payload is not None and "raw" not in prev:
                    prev["raw"] = raw_payload
            if published.get("published_at") and not prev.get("published_at"):
                prev.update(published)
                prev.pop("published_raw", None)
            elif published.get("published_raw") and not prev.get("published_at") and not prev.get("published_raw"):
                prev["published_raw"] = published["published_raw"]
            continue
        entry = {
            "title": result.get("title", ""),
            "url": raw_url,
            "snippet": result.get("snippet") or result.get("content", ""),
            "score": result.get("score"),
            "engines": sorted(
                set(_as_engine_list(result.get("engines"))) or ({result_provider} if result_provider else set())
            ),
            "positions": _as_list(result.get("positions")),
        }
        if external:
            entry["provider"] = result_provider
            entry["providers"] = [result_provider]
            if result.get("content"):
                entry["content"] = result["content"]
            if result.get("summary"):
                entry["summary"] = result["summary"]
            for key_name in ("provider_rank", "authority", "site_name"):
                if result.get(key_name) is not None:
                    entry[key_name] = result[key_name]
        else:
            if category:
                entry["category"] = category
            if engine_name:
                entry["engine"] = engine_name
            if extra:
                entry["extra"] = extra
            if engine_positions:
                entry["engine_positions"] = engine_positions
            if raw_payload is not None:
                entry["raw"] = raw_payload
        entry.update(published)
        merged[key] = entry
        added += 1
    return added


def _has_direct_answer(data):
    """SearXNG 直接答案/信息框非空时，即使 results 为空也算有效响应。"""
    if not isinstance(data, dict):
        return False
    for key in ("answers", "infoboxes"):
        if data.get(key):
            return True
    return False


def _record_engine_activity(
    provider: str,
    *,
    started: float,
    status: str,
    result_count: int = 0,
    error: BaseException | object | None = None,
    error_code: object = "",
    category: object = "",
    cached: bool = False,
    phase: str = "initial",
    activity: ActivityCall | None = None,
) -> None:
    """安全写入一条 provider 尝试摘要；任何记录异常都不影响搜索主流程。"""
    try:
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000.0)))
        record_engine(
            provider,
            status=status,
            result_count=result_count,
            latency_ms=latency_ms,
            error=error,
            error_code=error_code,
            category=category,
            cached=cached,
            phase=phase,
            activity=activity,
        )
    except Exception:
        return


def _search_searxng(
    query,
    count=10,
    instance=None,
    language="",
    time_range="",
    categories="",
    safesearch=0,
    engines="",
    deadline=None,
    include_raw=False,
):
    """SearXNG 搜索；多实例 fallback + 结果去重 + 自动翻页，返回结构化 dict。"""
    query = (query or "").strip() if isinstance(query, str) else ""
    out = {"success": False, "query": query, "results": [], "result_count": 0}
    if not query:
        out["error"] = "query 不能为空"
        return out
    if not isinstance(count, int) or isinstance(count, bool) or count < 1 or count > 100:
        out["error"] = "count 必须是 1-100 的整数"
        return out
    if not isinstance(safesearch, int) or isinstance(safesearch, bool) or safesearch not in (0, 1, 2):
        out["error"] = "safesearch 必须是 0/1/2"
        return out
    if time_range not in SEARCH_TIME_RANGES:
        out["error"] = "time_range 必须是 day/week/month/year 之一或留空"
        return out
    if not isinstance(include_raw, bool):
        out["error"] = "include_raw 必须是布尔值"
        return out

    instance = effective_searxng_instance(instance if isinstance(instance, str) else "")
    errors: list[str] = []
    merged: dict[str, dict] = {}
    used_instance = None
    first_data = None
    unresponsive: list[list[str]] = []
    budget_deadline = time.monotonic() + SEARCH_TOTAL_TIMEOUT
    if isinstance(deadline, (int, float)) and not isinstance(deadline, bool):
        budget_deadline = min(budget_deadline, float(deadline))
    for inst in _search_instances(instance):
        remaining = budget_deadline - time.monotonic()
        if remaining <= 0:
            errors.append("搜索总超时")
            break
        try:
            payload = _fetch_search(
                inst,
                query,
                count,
                language,
                time_range,
                categories,
                safesearch,
                engines,
                pageno=1,
                timeout=min(SEARCH_TIMEOUT, remaining),
            )
        except Exception as exc:
            errors.append(f"{inst}: {exc}")
            continue
        if not isinstance(payload, dict):
            errors.append(f"{inst}: 返回了非对象 JSON")
            continue
        page_unresponsive = _unresponsive_engines(payload)
        for entry in page_unresponsive:
            if entry not in unresponsive:
                unresponsive.append(entry)
        added = _merge_results(merged, payload.get("results"), include_raw=include_raw)
        if added or _has_direct_answer(payload):
            used_instance = inst
            first_data = payload
            break
        # 空结果且无直接答案时继续尝试备用实例，并保留引擎故障原因
        if first_data is None:
            first_data = payload
        if page_unresponsive:
            errors.append(f"{inst}: 0 条结果（引擎不可用: {_describe_unresponsive(page_unresponsive)}）")
        else:
            errors.append(f"{inst}: 0 条结果")

    if used_instance is None:
        out["error"] = "; ".join(errors) or "无可用 SearXNG 实例"
        if unresponsive:
            out["unresponsive_engines"] = unresponsive
            out["error_code"] = "SEARCH_ENGINES_UNAVAILABLE"
        out["log"] = out["error"]
        return out

    if not isinstance(first_data, dict):
        first_data = {}

    # 翻页策略：优先 number_of_results；没有时按“首页条数 < 目标数量”判断，
    # 不再假设实例每页固定 10 条（SMART3W_SEARXNG_PAGE_SIZE 可覆盖）。
    page = 1
    first_results = first_data.get("results")
    first_page_size = len(first_results) if isinstance(first_results, list) else 0
    pages_fetched = 1
    last_page_size = first_page_size
    reported_total = first_data.get("number_of_results")
    if isinstance(reported_total, str):
        try:
            reported_total = int(reported_total)
        except ValueError:
            reported_total = None
    total_results = (
        reported_total
        if isinstance(reported_total, int) and not isinstance(reported_total, bool) and reported_total >= 0
        else None
    )
    # 首页不足一页（低于页大小假设）通常说明结果已到末尾，避免每次短结果都空翻一页；
    # 有 number_of_results 时以它为准，实例页大小更小可用 env 显式覆盖。
    page_hint = _search_page_size_hint()
    page_size = page_hint or SEARXNG_PAGE_SIZE
    should_paginate = len(merged) < count and first_page_size >= page_size
    if total_results is not None:
        should_paginate = len(merged) < count and total_results > len(merged)
    exhausted = not first_results
    while should_paginate and len(merged) < count and page < SEARXNG_MAX_PAGES and time.monotonic() < budget_deadline:
        remaining = budget_deadline - time.monotonic()
        if remaining <= 0:
            errors.append("搜索总超时")
            break
        page += 1
        try:
            payload = _fetch_search(
                used_instance,
                query,
                count,
                language,
                time_range,
                categories,
                safesearch,
                engines,
                pageno=page,
                timeout=min(SEARCH_TIMEOUT, remaining),
            )
        except Exception as exc:
            errors.append(f"{used_instance} page {page}: {exc}")
            break
        if not isinstance(payload, dict):
            break
        pages_fetched += 1
        page_results = payload.get("results")
        last_page_size = len(page_results) if isinstance(page_results, list) else 0
        page_unresponsive = _unresponsive_engines(payload)
        for entry in page_unresponsive:
            if entry not in unresponsive:
                unresponsive.append(entry)
        if _merge_results(merged, page_results, include_raw=include_raw) == 0:
            exhausted = True
            if page_unresponsive:
                errors.append(
                    f"{used_instance} page {page}: 0 条结果（引擎不可用: {_describe_unresponsive(page_unresponsive)}）"
                )
            break

    results = list(merged.values())[:count]
    truncated = len(merged) > len(results)
    if total_results is not None:
        has_more = (total_results > len(results)) or truncated
    else:
        # 无总数时保守估计：已知有截断/翻页受阻/刚好达到 count 且末页仍满页，都视为可能还有更多
        stopped_early = should_paginate and len(merged) < count and not exhausted
        has_more = truncated or stopped_early or (len(results) >= count and last_page_size >= page_size)
    out.update(
        {
            "success": True,
            "engine": "searxng",
            "instance": used_instance,
            "params": {
                "language": language,
                "time_range": time_range,
                "categories": categories,
                "safesearch": safesearch,
                "engines": engines,
            },
            "results": results,
            "result_count": len(results),
            "pages_fetched": pages_fetched,
            "has_more": has_more,
        }
    )
    if total_results is not None:
        out["total_results"] = total_results
    # 透传 SearXNG 扩展元数据与引擎故障信息（仅在存在时附加，避免空字段噪音）
    for key in ("answers", "corrections", "suggestions", "infoboxes"):
        if first_data.get(key):
            out[key] = first_data[key]
    if unresponsive:
        out["unresponsive_engines"] = unresponsive
    if errors:
        out["log"] = "; ".join(errors)
    return out


def _intended_search_access_mode(name: str, requested: str) -> str:
    """推断本次搜索为该 provider 选择的档位（仅用于元数据，不实际调用上游）。"""
    if name == "searxng":
        return "anonymous"
    if not provider_keyless_capable(name):
        return "authenticated"
    if requested == "free":
        return "anonymous"
    provider = PROVIDERS.get(name)
    if provider is not None and not provider.api_keys():
        return "anonymous"
    return "authenticated"


def _time_filter_metadata(
    parsed,
    time_range: str,
    attempt_modes: dict[str, str],
    succeeded: list[str],
    *,
    used_provider: str,
    access_mode: str,
) -> dict[str, object] | None:
    """生成时间过滤能力的诚实元数据；没有有效时间窗口时返回 None。"""
    window = time_window(parsed, time_range)
    if window is None:
        return None
    details: list[dict[str, object]] = []
    for name, mode in attempt_modes.items():
        capability = time_filter_capability(name, parsed, time_range, access_mode=mode or None)
        details.append(
            {
                "provider": name,
                "access_mode": mode,
                "succeeded": name in succeeded,
                **capability,
            }
        )
    succeeded_set = set(succeeded)
    relevant = [item for item in details if item["provider"] in succeeded_set]
    if not relevant:
        relevant = details
    levels = [str(item.get("level") or "unsupported") for item in relevant]
    ranking = {"exact": 0, "approximate": 1, "unsupported": 2}
    mode = max(levels, key=lambda item: ranking.get(item, 2)) if levels else "unsupported"
    fields: list[str] = []
    notes: list[str] = []
    for item in relevant:
        item_fields = item.get("fields")
        if isinstance(item_fields, (list, tuple)):
            for field in item_fields:
                if isinstance(field, str) and field and field not in fields:
                    fields.append(field)
        note = str(item.get("notes") or "").strip()
        if note and note not in notes:
            notes.append(note)
    return {
        "time_range": time_range,
        "window": {
            "after": window.after.isoformat() if window.after is not None else "",
            "before": window.before.isoformat() if window.before is not None else "",
            "kind": window.kind,
            "canonical": window.canonical,
        },
        "mode": mode,
        "supports": bool(relevant) and all(bool(item.get("supports")) for item in relevant),
        "degraded": any(str(item.get("level")) != "exact" for item in relevant),
        "provider": used_provider,
        "access_mode": access_mode,
        "fields": fields,
        "notes": " ".join(notes),
        "providers": details,
    }


_LOW_QUALITY_SEVERE_FLAGS = frozenset({"empty", "template", "promotional", "keyword_stuffing"})
_LOW_QUALITY_DEFAULT_THRESHOLD = 0.5


def _low_quality_threshold() -> float:
    """单源结果质量阈值；环境变量仅接受 (0, 1] 内的有限数值，否则回退默认值。"""
    raw = os.environ.get("SMART3W_SEARCH_LOW_QUALITY_THRESHOLD", "").strip()
    if not raw:
        return _LOW_QUALITY_DEFAULT_THRESHOLD
    try:
        value = float(raw)
    except ValueError:
        return _LOW_QUALITY_DEFAULT_THRESHOLD
    if not math.isfinite(value) or value <= 0 or value > 1:
        return _LOW_QUALITY_DEFAULT_THRESHOLD
    return value


class _SearchQuality(TypedDict):
    average_score: float
    low_quality: bool
    flags: list[str]
    low_confidence: bool


class _ProviderAttempt(TypedDict, total=False):
    provider: str
    result_count: int
    average_score: float
    low_quality: bool
    accepted: bool
    flags: list[str]
    fallback_selected: bool


class _BestLowCandidate(TypedDict):
    provider: str
    rows: dict[str, dict]
    results: list[dict]
    average_score: float
    result_count: int
    attempt: _ProviderAttempt


class _FusionTopUp(TypedDict):
    attempted: list[str]
    skipped_cooling: list[dict[str, object]]
    stop_reason: str


def _assess_search_quality(results: list[dict], threshold: float) -> _SearchQuality:
    """按结果自带的 search_quality 评估本次候选；缺失质量信息按中性 0.5 计。"""
    if not results:
        return {"average_score": 0.0, "low_quality": True, "flags": [], "low_confidence": True}
    scores: list[float] = []
    flags: set[str] = set()
    severe = 0
    for item in results:
        quality = item.get("search_quality") if isinstance(item, dict) else None
        if not isinstance(quality, dict):
            quality = {}
        raw_score = quality.get("score")
        score = 0.5
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            score = float(raw_score)
        elif isinstance(raw_score, str):
            try:
                score = float(raw_score)
            except ValueError:
                score = 0.5
        if not math.isfinite(score):
            score = 0.5
        scores.append(max(0.0, min(1.0, score)))
        item_flags = [str(flag) for flag in (quality.get("flags") or []) if flag]
        flags.update(item_flags)
        if any(flag in _LOW_QUALITY_SEVERE_FLAGS for flag in item_flags):
            severe += 1
    average = round(sum(scores) / len(scores), 4)
    low = average < threshold or (severe / len(scores)) >= 0.5
    return {
        "average_score": average,
        "low_quality": low,
        "flags": sorted(flags),
        "low_confidence": low,
    }


def _search_web_impl(
    query,
    count=10,
    instance=None,
    language="",
    time_range="",
    categories="",
    safesearch=0,
    engines="",
    provider="",
    fallback="",
    intent="",
    need_content=False,
    deadline=None,
    include_raw=False,
    fusion_mode="balanced",
):
    """统一搜索入口：provider 链 + 查询操作符 + 时间过滤能力 + 可选多源融合。

    provider 留空时按 WebUI 默认策略、SMART3W_SEARCH_PROVIDER、multi 的优先级解析；
    传 auto 按查询特征选择；传 priority 按 WebUI 卡片顺序选择首个可用来源；
    传 free 先使用 WebUI 免费清单（否则 SMART3W_SEARCH_FREE_PROVIDERS，默认 searxng），
    并自动追加匿名免 key 档来源，再按 fallback 及其余卡片顺序回退；
    WebUI 默认策略可设为单源（free/priority/auto/单个 provider 等）或显式多源（multi/deep）；
    provider 留空时使用该默认，显式 provider 始终优先。传 multi（或 balanced/deep 简写，或默认 multi/deep）
    按优先级链并发融合多个来源并用 fusion_mode 选档；未保存默认且未设置环境变量时默认 multi。
    第三方 provider 的 key 可来自环境变量或 WebUI 配置；支持匿名档的 provider 无 key 时
    自动走匿名档，free 模式对所有双档 provider 显式使用匿名档，绝不跨档重试。
    time_range 还支持自定义相对时长 <数字><h|d|w|mo|y>；时间过滤为近似或不支持时在
    time_filter 元数据中标记 degraded，不静默宣称已精确过滤。
    """
    activity = current_activity()
    query = (query or "").strip() if isinstance(query, str) else ""
    out = {"success": False, "query": query, "results": [], "result_count": 0}
    if not query:
        out["error"] = "query 不能为空"
        return out
    if not isinstance(count, int) or isinstance(count, bool) or count < 1 or count > 100:
        out["error"] = "count 必须是 1-100 的整数"
        return out
    if not isinstance(safesearch, int) or isinstance(safesearch, bool) or safesearch not in (0, 1, 2):
        out["error"] = "safesearch 必须是 0/1/2"
        return out
    if not isinstance(time_range, str):
        out["error"] = "time_range 必须是 day/week/month/year，或 <数字><h|d|w|mo|y>（如 12h、3d、2mo）之一或留空"
        return out
    try:
        time_range = validate_time_range(time_range)
    except ValueError as exc:
        out["error"] = str(exc)
        return out
    if not isinstance(include_raw, bool):
        out["error"] = "include_raw 必须是布尔值"
        return out

    budget_deadline = time.monotonic() + SEARCH_TOTAL_TIMEOUT
    if isinstance(deadline, (int, float)) and not isinstance(deadline, bool):
        budget_deadline = min(budget_deadline, float(deadline))
    parsed = parse_query(query)
    if parsed.language:
        language = parsed.language
    instance = effective_searxng_instance(instance if isinstance(instance, str) else "")

    requested = resolve_requested_provider(provider if isinstance(provider, str) else "")
    fusion = requested in ("multi", "fusion", "balanced", "deep")
    selected_fusion_mode = fusion_mode
    if requested in ("balanced", "deep"):
        selected_fusion_mode = requested
    if fusion:
        if not isinstance(selected_fusion_mode, str):
            out["error"] = "fusion_mode 必须是 balanced 或 deep"
            return out
        selected_fusion_mode = selected_fusion_mode.strip().lower()
        if selected_fusion_mode not in FUSION_PROVIDER_LIMITS:
            out["error"] = "fusion_mode 必须是 balanced 或 deep"
            return out
        route_requested = "multi"
    else:
        route_requested = requested

    if fusion:
        chain, skipped = resolve_chain(
            "priority",
            fallback,
            parsed,
            need_content=need_content,
            engines=engines,
            categories=categories,
            time_range=time_range,
        )
        fusion_modes = {name: _intended_search_access_mode(name, "priority") for name in chain}
        if time_window(parsed, time_range) is not None and not (engines.strip() or categories.strip()):
            chain = rank_chain_by_time(chain, parsed, time_range, access_mode=fusion_modes)
        full_chain = chain
        health_store = get_provider_health_store()
        chain = select_fusion_providers(
            full_chain,
            selected_fusion_mode,
            health=health_store,
            access_modes=fusion_modes,
        )
        fusion_cooling_skipped: list[dict[str, object]] = []
        for name in full_chain:
            if name in chain:
                continue
            info = provider_cooling_info(name, health_store, access_mode=fusion_modes.get(name))
            if info is None:
                continue
            retry_after = float(info.get("retry_after_seconds") or 0.0)
            fusion_cooling_skipped.append(
                {
                    "provider": name,
                    "category": str(info.get("category") or ""),
                    "retry_after_seconds": round(retry_after, 3),
                }
            )
            skipped.append(
                {
                    "provider": name,
                    "reason": f"冷却中（{info.get('category') or 'rate_limit'}），约 {round(retry_after)} 秒后重试",
                }
            )
    else:
        chain, skipped = resolve_chain(
            requested,
            fallback,
            parsed,
            need_content=need_content,
            engines=engines,
            categories=categories,
            time_range=time_range,
        )
    out["provider_requested"] = route_requested
    out["provider_skipped"] = skipped
    if not chain:
        out["error"] = "没有可用的搜索 provider（请检查 API key 或 provider 配置）"
        out["log"] = "; ".join(f"{item['provider']}: {item['reason']}" for item in skipped)
        return out

    errors: list[str] = []
    merged: dict[str, dict] = {}
    tried: list[str] = []
    used_provider: str | None = None
    first_searxng: dict | None = None
    searxng_unresponsive: list = []
    searxng_error_code: str = ""
    external_count = min(50, max(count, count * 2))
    provider_failures: list[dict[str, object]] = []
    auth_skips: list[dict[str, str]] = []
    attempt_modes: dict[str, str] = {}
    searx_time = searxng_time_range(time_window(parsed, time_range)) or ""

    if fusion:
        for name in chain:
            attempt_modes[name] = fusion_modes.get(name) or _intended_search_access_mode(name, "priority")

        remaining_budget = budget_deadline - time.monotonic()
        if remaining_budget <= 0:
            out["error"] = "搜索总超时"
            out["log"] = out["error"]
            out["fallback_used"] = False
            return out
        fusion_budget_seconds = min(get_fusion_budget_seconds(), remaining_budget)
        # 融合等待预算同时作为各来源 HTTP 请求的截止时间；否则 run_fusion 已
        # 返回 timed_out 后，后台线程仍可能继续占用额度直到外层总预算。
        fusion_deadline = min(budget_deadline, time.monotonic() + fusion_budget_seconds)
        raw_rows: dict[str, list[dict]] = {}
        raw_lock = threading.Lock()
        fusion_activity_lock = threading.Lock()
        fusion_activity_recorded: set[str] = set()

        def _record_fusion_attempt(
            name: str,
            *,
            phase: str,
            started: float,
            status: str,
            result_count: int = 0,
            error: BaseException | object | None = None,
            error_code: object = "",
            category: object = "",
        ) -> None:
            if attempt_cancelled():
                # 工作线程已被融合等待预算放弃：由主线程记录 TIMEOUT，迟到的
                # 成功/失败不得再追加活动轨迹。
                return
            if phase == "initial":
                with fusion_activity_lock:
                    if name in fusion_activity_recorded:
                        return
                    fusion_activity_recorded.add(name)
            _record_engine_activity(
                name,
                started=started,
                status=status,
                result_count=result_count,
                error=error,
                error_code=error_code,
                category=category,
                phase=phase,
                activity=activity,
            )

        def _call_fusion_provider(name: str, phase: str = "initial"):
            nonlocal first_searxng, searxng_unresponsive, searxng_error_code
            if name == "searxng":
                searx_started = time.perf_counter()
                try:
                    with provider_attempt_budget(name, outer_deadline=fusion_deadline) as attempt_deadline:
                        data = _search_searxng(
                            query,
                            count,
                            instance,
                            language,
                            searx_time,
                            categories,
                            safesearch,
                            engines,
                            deadline=attempt_deadline,
                            include_raw=include_raw,
                        )
                except Exception as exc:
                    _record_fusion_attempt(name, phase=phase, started=searx_started, status="failed", error=exc)
                    raise
                unresponsive = data.get("unresponsive_engines")
                if isinstance(unresponsive, list) and unresponsive:
                    searxng_unresponsive = unresponsive
                if not data.get("success"):
                    if data.get("error_code"):
                        searxng_error_code = str(data["error_code"])
                    error_code = str(data.get("error_code") or "SEARXNG_FAILED")
                    _record_fusion_attempt(
                        name,
                        phase=phase,
                        started=searx_started,
                        status="failed",
                        error_code=error_code,
                    )
                    raise ProviderError(
                        str(data.get("error") or "搜索失败"),
                        code=error_code,
                        retryable=True,
                    )
                first_searxng = data
                normalized: dict[str, dict] = {}
                _merge_results(
                    normalized,
                    data.get("results"),
                    "searxng",
                    include_raw=include_raw,
                    normalized=True,
                )
                rows: list[dict] = []
                for item in normalized.values():
                    row = dict(item)
                    row.setdefault("access_mode", "anonymous")
                    row.setdefault("provider", "searxng")
                    row.setdefault("engine", "searxng")
                    rows.append(row)
                with raw_lock:
                    raw_rows[name] = rows
                _record_fusion_attempt(
                    name,
                    phase=phase,
                    started=searx_started,
                    status="ok" if rows else "empty",
                    result_count=len(rows),
                )
                return rows
            external_started = time.perf_counter()
            try:
                with provider_attempt_budget(name, outer_deadline=fusion_deadline):
                    rows = search_external(
                        name,
                        query,
                        parsed,
                        external_count,
                        language,
                        time_range,
                        need_content,
                        intent=intent,
                    )
            except Exception as exc:
                _record_fusion_attempt(name, phase=phase, started=external_started, status="failed", error=exc)
                raise
            if rows is None:
                _record_fusion_attempt(name, phase=phase, started=external_started, status="empty", result_count=0)
            elif isinstance(rows, (list, tuple)):
                _record_fusion_attempt(
                    name,
                    phase=phase,
                    started=external_started,
                    status="ok" if len(rows) > 0 else "empty",
                    result_count=len(rows),
                )
            else:
                _record_fusion_attempt(
                    name,
                    phase=phase,
                    started=external_started,
                    status="failed",
                    error_code="INVALID_RESPONSE",
                    category="invalid_response",
                )
            with raw_lock:
                raw_rows[name] = rows
            return rows

        fusion_started = time.monotonic()
        fusion_max_results = count + external_count * len(full_chain)
        fused = run_fusion(
            chain,
            _call_fusion_provider,
            mode=selected_fusion_mode,
            budget_seconds=fusion_budget_seconds,
            count=count,
            # 上限覆盖全部来源可能返回的行数，避免上层查询过滤前先被 count*2 裁掉。
            max_results=fusion_max_results,
        )
        tried = list(fused.get("providers_tried") or chain)
        succeeded = list(fused.get("providers_succeeded") or [])
        failures = list(fused.get("provider_failures") or [])
        fusion_meta = dict(fused.get("fusion") or {})
        timed_out_names = fusion_meta.get("timed_out")
        if isinstance(timed_out_names, list):
            for timed_out_name in timed_out_names:
                if isinstance(timed_out_name, str):
                    _record_fusion_attempt(
                        timed_out_name,
                        phase="initial",
                        started=fusion_started,
                        status="failed",
                        error_code="TIMEOUT",
                        category="timeout",
                    )
        top_up: _FusionTopUp = {
            "attempted": [],
            "skipped_cooling": [],
            "stop_reason": "not_needed",
        }
        if fusion_meta.get("low_confidence"):
            # 低置信时在融合预算内按原来源顺序串行补跑未试的健康来源，已返回的
            # 结果始终保留；补到两个来源且有交叉印证，或预算/候选耗尽即停止。
            attempted_names: list[str] = []
            recomputed: list[dict] | None = None
            # 初始批次已有来源超时说明共享融合预算已经耗尽，此时不再补跑：
            # run_fusion 使用自己的计时起点，返回时共享 deadline 可能只剩极小的
            # 正值（计时粒度），继续补跑会让低置信来源在预算外串行阻塞。
            initial_timed_out = bool(fusion_meta.get("timed_out"))
            top_up["stop_reason"] = "budget_exhausted" if initial_timed_out else "no_healthy_backup"
            for name in [] if initial_timed_out else full_chain:
                if name in tried:
                    continue
                if fusion_deadline - time.monotonic() <= 0:
                    top_up["stop_reason"] = "budget_exhausted"
                    break
                info = provider_cooling_info(name, health_store, access_mode=fusion_modes.get(name))
                if info is not None:
                    retry_after = float(info.get("retry_after_seconds") or 0.0)
                    cooling_entry = {
                        "provider": name,
                        "category": str(info.get("category") or ""),
                        "retry_after_seconds": round(retry_after, 3),
                    }
                    top_up["skipped_cooling"].append(cooling_entry)
                    if not any(item.get("provider") == name for item in fusion_cooling_skipped):
                        fusion_cooling_skipped.append(cooling_entry)
                    continue
                attempted_names.append(name)
                tried.append(name)
                attempt_modes[name] = fusion_modes.get(name) or _intended_search_access_mode(name, "priority")
                rows: object = None
                try:
                    rows = _call_fusion_provider(name, "top_up")
                except Exception as exc:  # 补跑失败不影响已聚合的结果
                    failures.append({"provider": name, "error": str(exc)})
                else:
                    if rows is None:
                        rows = []
                    elif isinstance(rows, tuple):
                        rows = list(rows)
                    if isinstance(rows, list):
                        with raw_lock:
                            raw_rows[name] = rows
                        succeeded.append(name)
                    else:
                        failures.append({"provider": name, "error": "来源返回了无效的结果结构"})
                with raw_lock:
                    snapshot = {p: list(raw_rows.get(p, [])) for p in succeeded if p in raw_rows}
                recomputed = merge_fusion_rows(tried, snapshot, count=count, max_results=fusion_max_results)
                if len(succeeded) >= 2 and any(int(item.get("agreement_count") or 0) >= 2 for item in recomputed):
                    top_up["stop_reason"] = "confidence_restored"
                    break
            top_up["attempted"] = attempted_names
            if attempted_names and top_up["stop_reason"] == "no_healthy_backup":
                top_up["stop_reason"] = "backups_exhausted"
            final_results = recomputed if recomputed is not None else list(fused.get("results") or [])
            fused["results"] = final_results
            fused["success"] = bool(final_results)
            fused["result_count"] = len(final_results)
            fused["providers_tried"] = tried
            fused["providers_succeeded"] = succeeded
            fused["provider_failures"] = failures
            fusion_meta.update(
                {
                    "succeeded": list(succeeded),
                    "failed": [str(item.get("provider")) for item in failures],
                    "low_confidence": len(succeeded) < 2
                    or not any(int(item.get("agreement_count") or 0) >= 2 for item in final_results),
                    "result_count": len(final_results),
                    "elapsed_ms": int(round((time.monotonic() - fusion_started) * 1000)),
                    "cooling_skipped": fusion_cooling_skipped,
                    "top_up": top_up,
                }
            )
            fused["fusion"] = fusion_meta
        else:
            fusion_meta["cooling_skipped"] = fusion_cooling_skipped
            fusion_meta["top_up"] = top_up
            fused["fusion"] = fusion_meta
        out["providers_tried"] = tried
        out["providers_succeeded"] = succeeded
        out["fusion"] = fusion_meta
        if failures:
            out["provider_failures"] = failures
        time_meta = _time_filter_metadata(
            parsed,
            time_range,
            attempt_modes,
            succeeded,
            used_provider="fusion",
            access_mode="mixed",
        )
        if time_meta is not None:
            # 顶层档位取实际返回结果来源的汇总；访问档位按实际来源模式标注。
            modes_used = [attempt_modes.get(name, "") for name in succeeded]
            unique_modes = sorted({mode for mode in modes_used if mode})
            time_meta["access_mode"] = unique_modes[0] if len(unique_modes) == 1 else "mixed" if unique_modes else ""
            out["time_filter"] = time_meta
        if not fused.get("success"):
            for item in failures:
                errors.append(f"{item.get('provider')}: {item.get('error')}")
            out["error"] = "; ".join(errors) or "所有搜索 provider 均未返回结果"
            out["log"] = out["error"]
            if searxng_unresponsive:
                out["unresponsive_engines"] = searxng_unresponsive
            if searxng_error_code:
                out["error_code"] = searxng_error_code
            out["fallback_used"] = False
            return out
        results = finalize_results(list(fused.get("results") or []), parsed, count, intent)
        modes_used = [attempt_modes.get(name, "") for name in succeeded]
        unique_modes = sorted({mode for mode in modes_used if mode})
        fusion_access_mode = unique_modes[0] if len(unique_modes) == 1 else "mixed" if unique_modes else ""
        threshold = _low_quality_threshold()
        if not results:
            # 融合原始结果存在，但被查询操作符/意图过滤后为空：不能报告成功或写入缓存。
            out.update(
                {
                    "success": False,
                    "provider": "fusion",
                    "engine": "fusion",
                    "results": [],
                    "result_count": 0,
                    "access_mode": fusion_access_mode,
                    "low_confidence": True,
                    "search_quality": {
                        "threshold": threshold,
                        "average_score": 0.0,
                        "low_quality": True,
                        "low_confidence": True,
                        "flags": [],
                    },
                    "error": "搜索结果均被查询条件过滤",
                    "fallback_used": False,
                }
            )
            out["log"] = "; ".join(errors) if errors else out["error"]
            if searxng_unresponsive:
                out["unresponsive_engines"] = searxng_unresponsive
            return out
        fusion_quality = _assess_search_quality(results, threshold)
        fusion_low = bool(fusion_meta.get("low_confidence"))
        fusion_low_confidence = bool(fusion_low or fusion_quality["low_confidence"] or fusion_quality["low_quality"])
        fusion_quality_meta = {
            "threshold": threshold,
            "average_score": fusion_quality["average_score"],
            "low_quality": bool(fusion_quality["low_quality"]),
            "low_confidence": fusion_low_confidence,
            "flags": fusion_quality["flags"],
        }
        out.update(
            {
                "success": True,
                "provider": "fusion",
                "engine": "fusion",
                "results": results,
                "result_count": len(results),
                "access_mode": fusion_access_mode,
                "search_quality": fusion_quality_meta,
                "low_confidence": fusion_low_confidence,
                "params": {
                    "language": language,
                    "time_range": time_range,
                    "categories": categories,
                    "safesearch": safesearch,
                    "engines": engines,
                    "intent": intent,
                    "need_content": bool(need_content),
                    "fusion_mode": selected_fusion_mode,
                    "operators": {
                        "sites": parsed.sites,
                        "exclude_sites": parsed.exclude_sites,
                        "phrases": parsed.phrases,
                        "exclude_phrases": parsed.exclude_phrases,
                        "exclude_terms": parsed.exclude_terms,
                        "after": parsed.after.isoformat() if parsed.after else "",
                        "before": parsed.before.isoformat() if parsed.before else "",
                    },
                },
            }
        )
        out["fallback_used"] = False
        if searxng_unresponsive:
            out["unresponsive_engines"] = searxng_unresponsive
        if errors:
            out["log"] = "; ".join(errors)
        return out

    prefer_keyless = requested == "free"
    threshold = _low_quality_threshold()
    provider_attempts: list[_ProviderAttempt] = []
    best_low: _BestLowCandidate | None = None
    for name in chain:
        attempt_modes[name] = _intended_search_access_mode(name, requested)
        if name == "searxng":
            tried.append("searxng")
            searx_started = time.perf_counter()
            try:
                with provider_attempt_budget(name, outer_deadline=budget_deadline) as attempt_deadline:
                    data = _search_searxng(
                        query,
                        count,
                        instance,
                        language,
                        searx_time,
                        categories,
                        safesearch,
                        engines,
                        deadline=attempt_deadline,
                        include_raw=include_raw,
                    )
            except Exception as exc:
                _record_engine_activity("searxng", started=searx_started, status="failed", error=exc, activity=activity)
                raise
            if isinstance(data, dict) and data.get("success"):
                raw_searx_results = data.get("results")
                searx_result_count = len(raw_searx_results) if isinstance(raw_searx_results, list) else 0
                _record_engine_activity(
                    "searxng",
                    started=searx_started,
                    status="ok" if searx_result_count > 0 else "empty",
                    result_count=searx_result_count,
                    activity=activity,
                )
            else:
                searx_code = (
                    str(data.get("error_code") or "SEARXNG_FAILED") if isinstance(data, dict) else "SEARXNG_FAILED"
                )
                _record_engine_activity(
                    "searxng",
                    started=searx_started,
                    status="failed",
                    error_code=searx_code,
                    activity=activity,
                )
            if isinstance(data.get("unresponsive_engines"), list) and data["unresponsive_engines"]:
                searxng_unresponsive = data["unresponsive_engines"]
            if data.get("success"):
                first_searxng = data
                attempt_merged: dict[str, dict] = {}
                _merge_results(
                    attempt_merged,
                    data.get("results"),
                    "searxng",
                    include_raw=include_raw,
                    normalized=True,
                )
                if attempt_merged:
                    candidate_results = finalize_results(list(attempt_merged.values()), parsed, count, intent)
                    quality = (
                        _assess_search_quality(candidate_results, threshold)
                        if candidate_results
                        else {"average_score": 0.0, "low_quality": True, "flags": [], "low_confidence": True}
                    )
                    entry: _ProviderAttempt = {
                        "provider": "searxng",
                        "result_count": len(candidate_results),
                        "average_score": quality["average_score"],
                        "low_quality": bool(quality["low_quality"]),
                        "accepted": not bool(quality["low_quality"]) and bool(candidate_results),
                        "flags": quality["flags"],
                    }
                    provider_attempts.append(entry)
                    if candidate_results and not quality["low_quality"]:
                        merged = attempt_merged
                        used_provider = "searxng"
                        break
                    if candidate_results:
                        errors.append(f"searxng: 结果质量偏低（平均质量分 {quality['average_score']}）")
                        score = float(quality["average_score"])
                        if (
                            best_low is None
                            or score > float(best_low["average_score"])
                            or (
                                score == float(best_low["average_score"])
                                and len(candidate_results) > int(best_low["result_count"])
                            )
                        ):
                            best_low = {
                                "provider": "searxng",
                                "rows": attempt_merged,
                                "results": candidate_results,
                                "average_score": score,
                                "result_count": len(candidate_results),
                                "attempt": entry,
                            }
                        continue
                    if _has_direct_answer(data):
                        used_provider = "searxng"
                        break
                    errors.append("searxng: 结果均被查询条件过滤")
                    continue
                if _has_direct_answer(data):
                    used_provider = "searxng"
                    break
                errors.append("searxng: 无结果")
                continue
            errors.append(f"searxng: {data.get('error') or '搜索失败'}")
            if data.get("error_code"):
                searxng_error_code = str(data["error_code"])
            continue

        tried.append(name)
        provider_started = time.perf_counter()
        try:
            with provider_attempt_budget(name, outer_deadline=budget_deadline):
                rows = search_external(
                    name,
                    query,
                    parsed,
                    external_count,
                    language,
                    time_range,
                    need_content,
                    intent=intent,
                    prefer_keyless=bool(prefer_keyless and provider_keyless_capable(name)),
                )
        except ProviderError as exc:
            _record_engine_activity(name, started=provider_started, status="failed", error=exc, activity=activity)
            errors.append(f"{name}: {exc}")
            category = classify_provider_error(exc)
            failure: dict[str, object] = {
                "provider": name,
                "category": category,
                "retryable": bool(exc.retryable),
            }
            if exc.status:
                failure["status"] = exc.status
            if exc.code and exc.code != "PROVIDER_ERROR":
                failure["error_code"] = exc.code
            retry_wait: float | None = None
            info = getattr(exc, "health", None)
            if isinstance(info, dict):
                seconds = info.get("cooldown_seconds")
                if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
                    retry_wait = max(0.0, float(seconds))
                    failure["retry_after_seconds"] = round(retry_wait, 3)
            provider_failures.append(failure)
            # 鉴权失败是配置/key 问题：冷却当前 key，并在整条 fallback 链结束后
            # 仅对最终未成功的 provider 记入 provider_skipped（多 key 轮换成功不算跳过）。
            if category == "auth":
                reason = (
                    f"所有 API key 均在冷却（鉴权失败），约 {max(1, int((retry_wait if retry_wait is not None else 1.0) + 0.999))} 秒后重试: {exc}"
                    if exc.code == "PROVIDER_COOLDOWN"
                    else f"鉴权失败（HTTP {exc.status}），已跳过: {exc}"
                )
                auth_skips.append({"provider": name, "reason": reason})
                continue
            # 额度耗尽、风控拦截或上游返回不可用响应时，重试同一请求无意义，
            # 但应换下一个 provider，而不是终止整条 fallback。
            if not exc.retryable and category not in ("quota", "bot_wall", "invalid_response"):
                break
            continue
        except Exception as exc:
            _record_engine_activity(name, started=provider_started, status="failed", error=exc, activity=activity)
            raise
        else:
            if rows is None:
                _record_engine_activity(
                    name,
                    started=provider_started,
                    status="empty",
                    result_count=0,
                    activity=activity,
                )
            elif isinstance(rows, (list, tuple)):
                _record_engine_activity(
                    name,
                    started=provider_started,
                    status="ok" if len(rows) > 0 else "empty",
                    result_count=len(rows),
                    activity=activity,
                )
            else:
                _record_engine_activity(
                    name,
                    started=provider_started,
                    status="failed",
                    error_code="INVALID_RESPONSE",
                    category="invalid_response",
                    activity=activity,
                )
        if rows:
            attempt_merged = {}
            _merge_results(attempt_merged, rows, name)
            candidate_results = finalize_results(list(attempt_merged.values()), parsed, count, intent)
            quality = (
                _assess_search_quality(candidate_results, threshold)
                if candidate_results
                else {"average_score": 0.0, "low_quality": True, "flags": [], "low_confidence": True}
            )
            entry = _ProviderAttempt(
                {
                    "provider": name,
                    "result_count": len(candidate_results),
                    "average_score": quality["average_score"],
                    "low_quality": bool(quality["low_quality"]),
                    "accepted": not bool(quality["low_quality"]) and bool(candidate_results),
                    "flags": quality["flags"],
                }
            )
            provider_attempts.append(entry)
            if candidate_results and not quality["low_quality"]:
                merged = attempt_merged
                used_provider = name
                break
            if candidate_results:
                errors.append(f"{name}: 结果质量偏低（平均质量分 {quality['average_score']}）")
                score = float(quality["average_score"])
                if (
                    best_low is None
                    or score > float(best_low["average_score"])
                    or (
                        score == float(best_low["average_score"])
                        and len(candidate_results) > int(best_low["result_count"])
                    )
                ):
                    best_low = {
                        "provider": name,
                        "rows": attempt_merged,
                        "results": candidate_results,
                        "average_score": score,
                        "result_count": len(candidate_results),
                        "attempt": entry,
                    }
                continue
            errors.append(f"{name}: 结果均被查询条件过滤")
            continue
        errors.append(f"{name}: 无结果")

    low_quality_final = False
    if not used_provider and best_low is not None:
        # 所有来源都低质时保留已评估的最佳候选，而不是把已有结果丢掉报错。
        used_provider = str(best_low["provider"])
        merged = best_low["rows"]
        low_quality_final = True
        selected_attempt = best_low.get("attempt")
        if isinstance(selected_attempt, dict):
            selected_attempt["accepted"] = True
            selected_attempt["fallback_selected"] = True
    out["providers_tried"] = tried
    if provider_failures:
        out["provider_failures"] = provider_failures
    for item in auth_skips:
        if item["provider"] != used_provider:
            skipped.append(item)
    if not used_provider:
        time_meta = _time_filter_metadata(
            parsed,
            time_range,
            attempt_modes,
            [],
            used_provider="",
            access_mode="",
        )
        if time_meta is not None:
            out["time_filter"] = time_meta
        out["error"] = "; ".join(errors) or "所有搜索 provider 均失败"
        if searxng_unresponsive:
            out["unresponsive_engines"] = searxng_unresponsive
        if searxng_error_code:
            out["error_code"] = searxng_error_code
        out["log"] = out["error"]
        return out

    used_mode = attempt_modes.get(used_provider, "")
    if low_quality_final and best_low is not None:
        results = list(best_low["results"])
    else:
        results = finalize_results(list(merged.values()), parsed, count, intent)
    for item in results:
        item.setdefault("access_mode", used_mode)
    if results:
        final_quality = _assess_search_quality(results, threshold)
    else:
        final_quality = {
            "average_score": 0.0,
            "low_quality": False,
            "flags": [],
            "low_confidence": True,
        }
    low_quality = bool(low_quality_final or final_quality["low_quality"])
    low_confidence = bool(low_quality or not results)
    search_quality_meta = {
        "threshold": threshold,
        "average_score": final_quality["average_score"],
        "low_quality": low_quality,
        "low_confidence": low_confidence,
        "flags": final_quality["flags"],
        "provider_attempts": provider_attempts,
    }
    out.update(
        {
            "success": True,
            "provider": used_provider,
            "engine": used_provider,
            "providers_succeeded": [used_provider],
            "results": results,
            "result_count": len(results),
            "access_mode": used_mode,
            "search_quality": search_quality_meta,
            "low_confidence": low_confidence,
            "params": {
                "language": language,
                "time_range": time_range,
                "categories": categories,
                "safesearch": safesearch,
                "engines": engines,
                "intent": intent,
                "need_content": bool(need_content),
                "operators": {
                    "sites": parsed.sites,
                    "exclude_sites": parsed.exclude_sites,
                    "phrases": parsed.phrases,
                    "exclude_phrases": parsed.exclude_phrases,
                    "exclude_terms": parsed.exclude_terms,
                    "after": parsed.after.isoformat() if parsed.after else "",
                    "before": parsed.before.isoformat() if parsed.before else "",
                },
            },
        }
    )
    time_meta = _time_filter_metadata(
        parsed,
        time_range,
        attempt_modes,
        [used_provider],
        used_provider=used_provider,
        access_mode=used_mode,
    )
    if time_meta is not None:
        out["time_filter"] = time_meta
    if requested == "free":
        # 免费优先策略：用户声明的免费来源或自动追加的匿名免 key 来源都不算付费后备。
        out["fallback_used"] = used_provider not in free_provider_chain() and not provider_keyless_capable(
            used_provider
        )
    elif requested == "priority":
        # 已过滤掉停用/缺配置来源；只有首个可用来源失败后落到后续来源才算回退。
        out["fallback_used"] = used_provider != chain[0]
    elif requested == "auto":
        # auto 按查询特征动态选择首选来源；实际使用的不是链首来源即发生了回退。
        out["fallback_used"] = used_provider != chain[0]
    else:
        out["fallback_used"] = used_provider != requested
    if first_searxng is not None and used_provider == "searxng":
        out["instance"] = first_searxng.get("instance")
        for key in ("answers", "corrections", "suggestions", "infoboxes"):
            if first_searxng.get(key):
                out[key] = first_searxng[key]
        for key in ("pages_fetched", "has_more", "total_results"):
            if key in first_searxng:
                out[key] = first_searxng[key]
    if searxng_unresponsive:
        out["unresponsive_engines"] = searxng_unresponsive
    if errors:
        out["log"] = "; ".join(errors)
    return out


def search_web(
    query,
    count=10,
    instance=None,
    language="",
    time_range="",
    categories="",
    safesearch=0,
    engines="",
    provider="",
    fallback="",
    intent="",
    need_content=False,
    deadline=None,
    include_raw=False,
    fusion_mode="balanced",
):
    """统一搜索入口；在原有结果上附加 resultMeta（含真实耗时与降级/质量信号）。"""
    started = time.perf_counter()
    if current_activity() is not None:
        # 已由 MCP 顶层调用建立活动上下文：只补充 provider 尝试，不重复记 call。
        result = _search_web_impl(
            query,
            count,
            instance,
            language,
            time_range,
            categories,
            safesearch,
            engines,
            provider,
            fallback,
            intent,
            need_content,
            deadline,
            include_raw,
            fusion_mode,
        )
    else:
        with activity_call(query, owner=current_owner()) as activity:
            result = _search_web_impl(
                query,
                count,
                instance,
                language,
                time_range,
                categories,
                safesearch,
                engines,
                provider,
                fallback,
                intent,
                need_content,
                deadline,
                include_raw,
                fusion_mode,
            )
            activity.finish_from_result(result)
    config = load_provider_config(strict=False)
    if config.get("degraded") is True:
        # 持久化配置损坏时运行时继续用环境变量兜底，但必须显式标记，不能静默当成空配置。
        result["config_degraded"] = True
        result["config_error"] = str(config.get("config_error") or "provider 配置无效")
    latency_ms = (time.perf_counter() - started) * 1000.0
    return attach_result_meta(result, latency_ms=latency_ms)


def cmd_search(
    query, count, instance, language="", time_range="", categories="", safesearch=0, engines="", include_raw=False
):
    """CLI 入口：SearXNG 搜索并输出纯 JSON；返回是否成功，供 CLI 设置退出码。"""
    result = search_web(
        query,
        count,
        instance,
        provider="searxng",
        language=language,
        time_range=time_range,
        categories=categories,
        safesearch=safesearch,
        engines=engines,
        include_raw=include_raw,
    )
    print(json.dumps(result, ensure_ascii=False))
    return bool(result.get("success"))


def _child_text(node, tag):
    """读取任意命名空间下子元素的文本（兼容无 namespace 的 sitemap）。"""
    child = node.find(f"{{*}}{tag}")
    if child is None or not child.text:
        return ""
    return child.text.strip()


def _fetch_sitemap_root(url):
    """下载并解析一个 sitemap，返回 ElementTree 根节点；失败抛 SitemapError。"""
    blocked = url_policy_error(url)
    if blocked:
        raise SitemapError(f"目标被拦截: {blocked}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with _open_sitemap(req) as resp:
            # 校验重定向后的最终 URL，防止 302 跳到内网/保留地址绕过 SSRF
            blocked = url_policy_error(resp.geturl())
            if blocked:
                raise SitemapError(f"重定向目标被拦截: {blocked}")
            content = resp.read(MAX_SITEMAP_BYTES + 1)
            if len(content) > MAX_SITEMAP_BYTES:
                raise SitemapError(f"sitemap 超过大小上限 {MAX_SITEMAP_BYTES} 字节")
    except SitemapError:
        raise
    except Exception as exc:
        raise SitemapError(f"解析失败: {exc}") from exc
    try:
        return ET.fromstring(content)
    except ET.ParseError as exc:
        raise SitemapError(f"解析失败: {exc}") from exc


def collect_sitemap_entries(sitemap_url, max_urls=50, recursive=False):
    """解析 Sitemap，返回 (entries, errors, truncated, fetched_count)。

    entries 为 [(lastmod, url_type, url)]，url_type 为 page 或 index。
    该函数供 parse_sitemap（文本输出）与 smart3w_map（URL 发现）共用。
    """
    if not isinstance(sitemap_url, str) or not sitemap_url.startswith(("http://", "https://")):
        raise SitemapError("仅支持 http/https sitemap URL")
    if not isinstance(max_urls, int) or isinstance(max_urls, bool) or max_urls < 1 or max_urls > 10000:
        raise SitemapError("max_urls 必须是 1-10000 的整数")
    url_error = url_policy_error(sitemap_url)
    if url_error:
        raise SitemapError(url_error)

    entries: list[tuple[str, str, str]] = []
    errors: list[str] = []
    visited: set[str] = set()
    seen_urls = set()
    hit_limit = False
    queue = [(sitemap_url, 0)]
    deadline = time.monotonic() + SITEMAP_TOTAL_TIMEOUT
    while queue and len(entries) < max_urls and len(visited) < SITEMAP_MAX_FETCHES and time.monotonic() < deadline:
        url, depth = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            root = _fetch_sitemap_root(url)
        except SitemapError as exc:
            # 根 sitemap 失败必须向上抛；递归中的子 sitemap 失败只跳过，保留部分结果
            if url == sitemap_url:
                raise
            errors.append(f"{url}: {exc}")
            continue
        if root.tag.endswith("sitemapindex"):
            for sitemap in root.findall("{*}sitemap"):
                if len(entries) >= max_urls:
                    hit_limit = True
                    break
                loc = _child_text(sitemap, "loc")
                if not loc:
                    continue
                loc = urllib.parse.urljoin(url, loc)
                if recursive and depth < SITEMAP_MAX_DEPTH:
                    queue.append((loc, depth + 1))
                elif loc not in seen_urls:
                    seen_urls.add(loc)
                    entries.append(("", "index", loc))
        else:
            for url_node in root.findall("{*}url"):
                if len(entries) >= max_urls:
                    hit_limit = True
                    break
                loc = _child_text(url_node, "loc")
                if not loc:
                    continue
                loc = urllib.parse.urljoin(url, loc)
                if loc in seen_urls:
                    continue
                seen_urls.add(loc)
                lastmod = _child_text(url_node, "lastmod")[:10]
                entries.append((lastmod, "page", loc))

    if len(entries) >= max_urls and queue:
        hit_limit = True
    return entries[:max_urls], errors, bool(queue) or hit_limit, len(visited)


def format_sitemap_text(entries, errors, truncated, max_urls):
    """把 collect_sitemap_entries 的结果渲染为人类可读文本（CLI 与 MCP 共用）。"""
    lines = [f"✅ 共解析到 {len(entries)} 个URL", ""]
    for index, (lastmod, url_type, url) in enumerate(entries):
        prefix = "📋 " if url_type == "index" else "  "
        date_part = f"[{lastmod}] " if lastmod else "          "
        lines.append(f"{prefix}{index + 1:3d}. {date_part}{url}")
    if truncated:
        lines.append(
            f"\n... 已达到限制（max_urls={max_urls}，最多抓取 {SITEMAP_MAX_FETCHES} 个 sitemap / "
            f"{SITEMAP_TOTAL_TIMEOUT}s），仍有未展开的 sitemap"
        )
    if errors:
        detail = "; ".join(errors[:5])
        if len(errors) > 5:
            detail += f"; ... 共 {len(errors)} 个失败"
        lines.append(f"\n⚠️ 已跳过失败的子 sitemap: {detail}")
    return "\n".join(lines)


def parse_sitemap(sitemap_url, max_urls=50, recursive=False):
    """解析 Sitemap，返回格式化文本；支持 index/urlset 与可选递归展开。"""
    entries, errors, truncated, _ = collect_sitemap_entries(sitemap_url, max_urls, recursive=recursive)
    return format_sitemap_text(entries, errors, truncated, max_urls)


def cmd_sitemap(sitemap_url, max_urls, recursive=False):
    """CLI 入口：解析 Sitemap 并输出文本；失败时 stderr + 非零退出码。"""
    try:
        print(parse_sitemap(sitemap_url, max_urls, recursive=recursive))
    except SitemapError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        sys.exit(1)
