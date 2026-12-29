"""轻量页面质量门控：识别 HTTP 200 的 JS 外壳页与反爬挑战页。

只读取文件开头的有限字节，使用标准库 HTMLParser，不执行脚本、不访问网络。
判定保守：非 HTML（Markdown/JSON/纯文本）一律视为正常；只有明确的挑战短语、
高特异挑战标记或缺少可见正文的脚本挂载壳才标记为 suspect，供 smart 抓取
升级到浏览器渲染。质量检查不是安全边界，出错时应保留当前已通过安全校验的结果。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

MAX_QUALITY_BYTES = 1024 * 1024

_HIDDEN_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "canvas"})
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_MOUNT_IDS = frozenset({"root", "app", "__next", "__nuxt", "svelte", "ng-root", "main-app", "q-app"})
_MOUNT_CLASSES = frozenset({"app", "root", "__next", "__nuxt", "svelte", "ng-root"})

# 仅匹配几乎只出现在反爬/人机挑战页的短语；正文中出现时还要求可见文本很短。
_CHALLENGE_PATTERNS = (
    (re.compile(r"just a moment\b", re.I), "challenge_text:just_a_moment"),
    (re.compile(r"checking (?:your browser|if the site connection is secure)", re.I), "challenge_text:browser_check"),
    (re.compile(r"attention required!?\s*\|?\s*cloudflare", re.I), "challenge_text:cloudflare_block"),
    (re.compile(r"verify (?:you are|that you are) (?:a )?human", re.I), "challenge_text:human_verification"),
    (
        re.compile(r"(?:completing|performing) (?:the )?security (?:check|verification)", re.I),
        "challenge_text:security_check",
    ),
    (re.compile(r"enable javascript and cookies to continue", re.I), "challenge_text:js_cookie_required"),
    (re.compile(r"ddos-guard", re.I), "challenge_text:ddos_guard"),
    (re.compile(r"checking your browser before accessing", re.I), "challenge_text:before_access"),
    (re.compile(r"请稍候.*(?:安全验证|验证)|安全验证.*请稍候", re.S), "challenge_text:zh_security_check"),
    (
        re.compile(r"人机验证|验证您是人类|请完成(?:下方)?(?:安全)?验证|滑块验证|拖动滑块"),
        "challenge_text:zh_human_verification",
    ),
)
# 高特异原始 HTML 标记：普通接入 Cloudflare 的页面会带 /cdn-cgi/challenge-platform/
# 脚本或 __CF$cv$params，因此这些通用标记不单独作为挑战信号，避免误升级所有 CF 站点。
_CHALLENGE_RAW_PATTERNS = (
    (
        re.compile(r"\b_cf_chl_opt\b|\bcf_chl_opt\b|\bcf_chl_prog\b|cf-chl-widget|challenge-error-text", re.I),
        "challenge_marker:cloudflare_chl",
    ),
    (
        re.compile(r"captcha-delivery\.com|datadome\.co/captcha|geo\.captcha-delivery\.com", re.I),
        "challenge_marker:datadome",
    ),
    (re.compile(r"px-captcha|perimeterx.*captcha|_pxhd\b", re.I), "challenge_marker:perimeterx"),
    (re.compile(r"_incapsula_resource|incapsula incident id", re.I), "challenge_marker:incapsula"),
    (re.compile(r"\b__ddg\d*_\w|ddos-guard\.net/", re.I), "challenge_marker:ddos_guard"),
)
_JS_REQUIRED_PATTERNS = (
    re.compile(r"you need to enable javascript", re.I),
    re.compile(r"please enable javascript", re.I),
    re.compile(r"javascript is (?:required|not enabled|disabled)", re.I),
    re.compile(r"enable javascript to (?:continue|run|view|use)", re.I),
    re.compile(r"this (?:page|site|app) requires javascript", re.I),
    re.compile(r"需要启用\s*javascript|请启用.{0,16}javascript|请开启.{0,16}javascript", re.I),
    re.compile(r"浏览器(?:不支持|未启用).{0,16}javascript", re.I),
)
_LOADING_PATTERN = re.compile(r"^(?:loading|loading\.{0,3}|加载中|正在加载|请稍候)[.…\s]*$", re.I)
# 短页正文中嵌入的加载占位（例如导航/页脚之间的 Loading...），不要求整页只有这一句。
_EMBEDDED_LOADING_PATTERN = re.compile(
    r"(?:^|\s)(?:loading(?:\.{1,3}|…)?|加载中|正在加载|正在载入|请稍候)(?=\s|$)",
    re.I,
)
_HTML_SNIFF = re.compile(rb"<(?:!doctype\s+html|html\b|head\b|body\b|title\b|meta\b|div\b|script\b)", re.I)


def _is_html_content_type(content_type: str) -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    return mime in {"text/html", "application/xhtml+xml"}


def _looks_like_html(content_type: str, prefix: bytes) -> bool:
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime:
        return _is_html_content_type(content_type)
    return bool(_HTML_SNIFF.search(prefix.removeprefix(b"\xef\xbb\xbf")))


def _style_declarations_hide(style: str) -> bool:
    """判断内联样式/CSS 声明块是否把元素整体隐藏。"""
    for declaration in style.split(";"):
        if ":" not in declaration:
            continue
        prop, value = declaration.split(":", 1)
        prop = prop.strip().lower()
        value = value.split("!", 1)[0].strip().lower()
        if prop == "display" and value == "none":
            return True
        if prop in {"visibility"} and value in {"hidden", "collapse"}:
            return True
        if prop in {"content-visibility"} and value == "hidden":
            return True
        if prop == "opacity":
            try:
                if float(value) <= 0.0:
                    return True
            except ValueError:
                pass
    return False


_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_CSS_COMPOUND_RE = re.compile(r"^([a-zA-Z][\w-]*)?((?:[.#][\w-]+)*)$")


class _QualityParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible_parts: list[str] = []
        self.title_parts: list[str] = []
        self.inline_script_chars = 0
        self.script_count = 0
        self.external_script_count = 0
        self.link_count = 0
        self.mount_nodes: list[str] = []
        self.mount_parts: list[str] = []
        self._open_mount_tags: list[str] = []
        self._title_depth = 0
        self._in_head = False
        self._head_seen = False
        self._body_seen = False
        self._hidden_counts: Counter[str] = Counter()
        self._in_script = 0
        self._hidden_stack: list[str] = []
        self._style_parts: list[str] = []
        # CSS 隐藏规则：[(tag|None, required_classes, required_ids), ...]
        self._css_hide_rules: list[tuple[str | None, frozenset[str], frozenset[str]]] = []

    @property
    def _hidden(self) -> bool:
        return bool(self._hidden_stack) or any(self._hidden_counts.values())

    def _register_css(self, css: str) -> None:
        css = re.sub(r"/\*.*?\*/", " ", css, flags=re.S)
        for selector_group, declarations in _CSS_RULE_RE.findall(css):
            if selector_group.strip().startswith("@") or not _style_declarations_hide(declarations):
                continue
            for selector in selector_group.split(","):
                selector = selector.strip()
                if not selector or ":" in selector or "[" in selector:
                    continue
                # 后代/子选择器只看最右侧真正命中的复合选择器。
                compound = re.split(r"[\s>+~]+", selector)[-1]
                match = _CSS_COMPOUND_RE.match(compound)
                if not match:
                    continue
                tag_part = (match.group(1) or "").lower() or None
                rest = match.group(2) or ""
                classes = frozenset(re.findall(r"\.([\w-]+)", rest))
                ids = frozenset(re.findall(r"#([\w-]+)", rest))
                if tag_part is None and not classes and not ids:
                    continue
                rule = (tag_part, classes, ids)
                if rule not in self._css_hide_rules:
                    self._css_hide_rules.append(rule)

    def _element_hidden_by_css(self, tag: str, attr_map: dict[str, str]) -> bool:
        classes = {c.lower() for c in attr_map.get("class", "").split() if c}
        node_id = attr_map.get("id", "").strip().lower()
        for tag_part, required_classes, required_ids in self._css_hide_rules:
            if tag_part is not None and tag_part != tag:
                continue
            if not required_classes.issubset(classes):
                continue
            if required_ids and (len(required_ids) != 1 or node_id not in required_ids):
                continue
            if required_classes or required_ids or tag_part is not None:
                return True
        return False

    def _visible_allowed(self) -> bool:
        if self._title_depth > 0 or self._hidden:
            return False
        if self._in_head:
            return False
        return self._body_seen or not self._head_seen

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._title_depth += 1
        if tag == "head":
            self._head_seen = True
            self._in_head = True
        if tag == "body":
            self._body_seen = True
            self._in_head = False
        if tag in _HIDDEN_TAGS:
            self._hidden_counts[tag] += 1
        if tag not in _VOID_TAGS and tag not in _HIDDEN_TAGS:
            hidden_attr = "hidden" in attr_map
            aria_hidden = attr_map.get("aria-hidden", "").strip().lower() == "true"
            style_hidden = _style_declarations_hide(attr_map.get("style", ""))
            css_hidden = self._element_hidden_by_css(tag, attr_map)
            if hidden_attr or aria_hidden or style_hidden or css_hidden:
                self._hidden_stack.append(tag)
        if tag == "script":
            self.script_count += 1
            self._in_script += 1
            if attr_map.get("src", "").strip():
                self.external_script_count += 1
        elif tag == "a" and attr_map.get("href", "").strip():
            self.link_count += 1
        node_id = attr_map.get("id", "").strip().lower()
        classes = {c.lower() for c in attr_map.get("class", "").split() if c}
        if node_id in _MOUNT_IDS or classes & _MOUNT_CLASSES:
            # 记录挂载容器内的可见正文，用于区分「空挂载壳」与正常 SSR/长文页面。
            self._open_mount_tags.append(tag)
            if len(self.mount_nodes) < 8:
                label = node_id or next(iter(sorted(classes & _MOUNT_CLASSES)))
                if label and label not in self.mount_nodes:
                    self.mount_nodes.append(label)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._hidden_stack:
            if self._hidden_stack[-1] == tag:
                self._hidden_stack.pop()
            elif tag in self._hidden_stack:
                while self._hidden_stack and self._hidden_stack[-1] != tag:
                    self._hidden_stack.pop()
                if self._hidden_stack:
                    self._hidden_stack.pop()
        if tag == "title" and self._title_depth > 0:
            self._title_depth -= 1
        if tag == "head":
            self._in_head = False
            # 允许省略 <body> 的文档：闭合 head 后即视为正文区域
            self._body_seen = True
        if tag in _HIDDEN_TAGS and self._hidden_counts[tag] > 0:
            self._hidden_counts[tag] -= 1
        if tag == "script" and self._in_script > 0:
            self._in_script -= 1
        if tag == "style":
            self._register_css("".join(self._style_parts))
            self._style_parts = []
        if self._open_mount_tags and self._open_mount_tags[-1] == tag:
            self._open_mount_tags.pop()

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._title_depth > 0:
            self.title_parts.append(data)
            return
        if self._in_script > 0:
            self.inline_script_chars += len(data.strip())
            return
        if self._hidden_counts.get("style", 0) > 0:
            self._style_parts.append(data)
            return
        if self._visible_allowed():
            self.visible_parts.append(data)
            if self._open_mount_tags:
                self.mount_parts.append(data)

    def handle_comment(self, data: str) -> None:
        return


def assess_page_quality(content: bytes | str, content_type: str = "") -> dict[str, Any]:
    """评估单个页面内容；返回 verdict=ok|suspect、原因与轻量指标。"""
    raw = content.encode("utf-8", errors="replace") if isinstance(content, str) else bytes(content)
    reported_type = (content_type or "").split(";", 1)[0].strip().lower()
    html = _looks_like_html(content_type, raw[:4096])
    base: dict[str, Any] = {
        "verdict": "ok",
        "suspect": False,
        "reasons": [],
        "content_kind": "html" if html else "non_html",
        "content_type": reported_type,
        "html_bytes": len(raw),
        "truncated": False,
    }
    if not html:
        base["reasons"] = ["non_html_content"]
        return base

    sample = raw[:MAX_QUALITY_BYTES]
    truncated = len(raw) > len(sample)
    text = sample.decode("utf-8", errors="replace")
    parser = _QualityParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:  # noqa: BLE001 - 质量解析失败按正常处理，不能阻断已通过安全校验的抓取
        base["truncated"] = truncated
        base["reasons"] = ["quality_parse_error"]
        return base

    title = " ".join(" ".join(parser.title_parts).split())[:200]
    visible = " ".join(" ".join(parser.visible_parts).split())
    visible_chars = len(visible)
    visible_lower = visible.lower()
    mount_visible_chars = len(" ".join(" ".join(parser.mount_parts).split()))
    title_lower = title.lower()
    combined = f"{title_lower}\n{visible_lower}"
    reasons: list[str] = []

    # 1) 反爬/人机挑战：强标记直接判定；通用短语仅在短页中判定，避免误伤正常长文。
    for raw_pattern, code in _CHALLENGE_RAW_PATTERNS:
        if raw_pattern.search(text[: min(len(text), 256 * 1024)]):
            reasons.append(code)
    if visible_chars <= 6000:
        for pattern, code in _CHALLENGE_PATTERNS:
            if pattern.search(combined):
                reasons.append(code)
    if visible_chars == 0:
        for pattern, code in _CHALLENGE_PATTERNS:
            if pattern.search(title_lower):
                reasons.append(code)

    # 2) 明确要求启用 JS/启用 Cookie 的占位提示（正常长文可能讨论此话题，限制短页）。
    if visible_chars <= 800 and any(p.search(visible_lower) for p in _JS_REQUIRED_PATTERNS):
        reasons.append("js_required_placeholder")

    # 3) 明确的加载占位符或 SPA 挂载点几乎无可见内容，但存在脚本。
    # 截断样本中“还没看到正文”不等于整页为空：只有完整样本才做缺席推断，
    # 截断时保留强标记/明确占位等正向证据，避免把长脚本后的正文页误判为空壳。
    if parser.script_count > 0:
        if not truncated:
            if visible_chars <= 80 and (not visible_chars or _LOADING_PATTERN.match(visible_lower)):
                reasons.append("empty_or_loading_app_shell")
            if parser.mount_nodes and visible_chars <= 40:
                reasons.append("spa_mount_without_visible_content")
            if visible_chars == 0 and parser.script_count >= 1:
                reasons.append("no_visible_text_with_scripts")
            elif (
                visible_chars <= 24
                and parser.script_count >= 2
                and (parser.inline_script_chars >= 500 or parser.external_script_count >= 2)
                and len(text) >= 500
            ):
                reasons.append("low_visible_text_with_heavy_scripts")
            # 挂载点自身为空/近乎为空，但页面仍有少量页眉、导航或页脚静态文本：
            # 这是 JS 应用的常见初始外壳，不能要求整页可见文本都接近零。
            if parser.mount_nodes and mount_visible_chars <= 20 and visible_chars <= 200:
                reasons.append("spa_mount_empty_with_scripts")
        # 加载占位可能是正文的一部分（例如标题 + Loading... + 页脚），而非整页文本。
        if visible_chars <= 200 and _EMBEDDED_LOADING_PATTERN.search(visible_lower):
            reasons.append("loading_placeholder_with_scripts")

    # 去重并保持顺序
    reasons = list(dict.fromkeys(reasons))
    base.update(
        {
            "verdict": "suspect" if reasons else "ok",
            "suspect": bool(reasons),
            "reasons": reasons,
            "title": title,
            "visible_chars": visible_chars,
            "visible_preview": visible[:160],
            "script_count": parser.script_count,
            "inline_script_chars": parser.inline_script_chars,
            "external_script_count": parser.external_script_count,
            "mount_nodes": parser.mount_nodes,
            "mount_visible_chars": mount_visible_chars,
            "link_count": parser.link_count,
            "truncated": truncated,
        }
    )
    return base


def assess_file(path: str | Path, content_type: str = "", max_bytes: int = MAX_QUALITY_BYTES) -> dict[str, Any]:
    with Path(path).open("rb") as fh:
        content = fh.read(max_bytes + 1)
    result = assess_page_quality(content[:max_bytes], content_type)
    if len(content) > max_bytes:
        result["truncated"] = True
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smart3W 页面质量门控（只读）")
    parser.add_argument("path", help="页面文件路径")
    parser.add_argument("--content-type", default="", help="抓取响应的 Content-Type")
    args = parser.parse_args(argv)
    try:
        result = assess_file(args.path, args.content_type)
    except OSError as exc:
        print(f"读取页面失败: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    if result["verdict"] == "suspect":
        reasons = ", ".join(result["reasons"])
        print(
            f"页面疑似 JS 外壳/反爬挑战页（{reasons}；可见文本 {result['visible_chars']} 字符，脚本 {result['script_count']} 个）",
            file=sys.stderr,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
