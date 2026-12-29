"""页面质量门控（HTTP 200 挑战页 / JS 外壳）单元测试。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from smart3w_page_quality import assess_file, assess_page_quality

ROOT = Path(__file__).resolve().parents[1]


def _reasons(content: bytes | str, content_type: str = "text/html") -> list[str]:
    return list(assess_page_quality(content, content_type)["reasons"])


def test_js_mount_shell_is_suspect() -> None:
    result = assess_page_quality(
        "<!doctype html><html><head><title>App</title></head><body>"
        '<div id="root"></div><script src="/assets/bundle.js"></script></body></html>',
        "text/html",
    )
    assert result["verdict"] == "suspect"
    assert result["suspect"] is True
    assert "spa_mount_without_visible_content" in result["reasons"]
    assert result["mount_nodes"] == ["root"]
    assert result["visible_chars"] == 0


def test_react_noscript_placeholder_with_mount_is_suspect() -> None:
    html = (
        "<html><body><noscript>You need to enable JavaScript to run this app.</noscript>"
        '<div id="app"></div><script src="/app.js"></script></body></html>'
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "suspect"
    assert "spa_mount_without_visible_content" in result["reasons"]


@pytest.mark.parametrize(
    "html",
    [
        "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>",
        "<html><head><title>Security</title></head><body><p>Verify you are human</p></body></html>",
        "<html><head><title>请稍候…</title></head><body>请稍候，正在验证您是人类</body></html>",
        "<html><head><title>Attention Required! | Cloudflare</title></head><body>Enable JavaScript and cookies to continue</body></html>",
        "<html><head><script>window._cf_chl_opt = {}</script></head><body></body></html>",
        "<html><body><script>window.__ddg_test = 1</script></body></html>",
    ],
)
def test_challenge_pages_are_suspect(html: str) -> None:
    result = assess_page_quality(html)
    assert result["verdict"] == "suspect"
    assert any("challenge" in reason for reason in result["reasons"])


def test_normal_cloudflare_protected_article_is_not_flagged() -> None:
    body = " ".join(["这是正常文章正文，介绍性能优化与网页抓取实践。" for _ in range(40)])
    html = (
        "<!doctype html><html><head><title>Normal Article</title>"
        '<script defer src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        "</head><body><article><h1>Normal Article</h1><p>"
        + body
        + '</p></article><script>window.__CF$cv$params = {r: "x"};</script></body></html>'
    )
    result = assess_page_quality(html, "text/html; charset=utf-8")
    assert result["verdict"] == "ok"
    assert result["visible_chars"] > 50
    assert result["script_count"] == 2


def test_normal_short_static_page_and_article_with_script_are_ok() -> None:
    assert assess_page_quality("<html><body><h1>Hello</h1><p>Plain static body.</p></body></html>")["verdict"] == "ok"
    long_text = "这是一段足够长的正常正文，包含丰富的信息和清楚的段落，供读者阅读。" * 6
    html = f'<html><body><div id="app"><main>{long_text}</main></div><script src="/a.js"></script></body></html>'
    assert assess_page_quality(html)["verdict"] == "ok"


def test_non_html_is_never_flagged() -> None:
    challenge_text = "# Just a moment...\n\nChecking your browser, Enable JavaScript and cookies to continue."
    for content_type, body in [
        ("text/markdown", challenge_text),
        ("text/plain", "<html><body>Checking your browser</body></html>"),
        ("application/json", '{"html":"<div id=root></div><script src=x></script>"}'),
    ]:
        result = assess_page_quality(body, content_type)
        assert result["verdict"] == "ok"
        assert result["content_kind"] == "non_html"


def test_empty_content_type_sniffs_html() -> None:
    shell = '<!doctype html><html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    assert assess_page_quality(shell, "")["verdict"] == "suspect"
    assert assess_page_quality("plain text response", "")["verdict"] == "ok"


def test_large_or_malformed_html_is_handled_without_crash(tmp_path: Path) -> None:
    malformed = "<html><head><title>Broken" + "<div" * 100
    result = assess_page_quality(malformed)
    assert result["verdict"] in {"ok", "suspect"}

    article = "<html><body><article>" + ("正常正文内容。" * 1000) + "</article></body></html>"
    big = tmp_path / "big.html"
    big.write_text(article, encoding="utf-8")
    truncated = assess_file(big, "text/html", max_bytes=256)
    assert truncated["truncated"] is True
    assert truncated["verdict"] == "ok"
    assert assess_file(big, "text/html")["verdict"] == "ok"


def test_cli_exit_codes_and_json_output(tmp_path: Path) -> None:
    good = tmp_path / "good.html"
    good.write_text("<html><body><p>Normal readable content.</p></body></html>", encoding="utf-8")
    bad = tmp_path / "bad.html"
    bad.write_text('<html><body><div id="root"></div><script src="/x.js"></script></body></html>', encoding="utf-8")
    script = str(ROOT / "scripts" / "page_quality.py")

    ok = subprocess.run(
        [sys.executable, script, str(good), "--content-type", "text/html"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert ok.returncode == 0
    assert json.loads(ok.stdout)["verdict"] == "ok"
    assert ok.stderr == ""

    suspect = subprocess.run(
        [sys.executable, script, str(bad), "--content-type", "text/html"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert suspect.returncode == 3
    payload = json.loads(suspect.stdout)
    assert payload["verdict"] == "suspect"
    assert "页面疑似" in suspect.stderr

    missing = subprocess.run(
        [sys.executable, script, str(tmp_path / "missing.html")], capture_output=True, text=True, encoding="utf-8"
    )
    assert missing.returncode == 2
    assert "读取页面失败" in missing.stderr
    assert assess_file(bad)["verdict"] == "suspect"


# 以下两个外壳取自 2026-12-24 真实公开页面的精简离线快照（测试不触网，脚本正文有删节）：
# TodoMVC React 只渲染页脚静态文字，挂载点本身为空；Quotes scroll 在标题/导航中包含 Loading 占位。
REAL_TODOMVC_REACT_SHELL = (
    '<!doctype html><html lang="en" data-framework="react"><head><meta charset="UTF-8"/>'
    '<meta name="description" content="A TodoMVC written in React."/>'
    '<meta name="viewport" content="width=device-width,initial-scale=1"/>'
    '<meta http-equiv="X-UA-Compatible" content="ie=edge"/><title>TodoMVC: React</title>'
    '<script defer="defer" src="app.bundle.js"></script><link href="app.css" rel="stylesheet"/></head>'
    '<body><section class="todoapp" id="root"></section><footer class="info">'
    "<p>Double-click to edit a todo</p><p>Created by the TodoMVC Team</p>"
    '<p>Part of <a href="http://todomvc.com">TodoMVC</a></p></footer>'
    '<script src="./base.js"></script></body></html>'
)
REAL_QUOTES_SCROLL_SHELL = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>Quotes to Scrape</title>
<link rel="stylesheet" href="/static/bootstrap.min.css"></head><body>
<div class="container"><div class="row header-box"><div class="col-md-8"><h1>
<a href="/" style="text-decoration: none">Quotes to Scrape</a></h1></div>
<div class="col-md-4"><p><a href="/login">Login</a></p></div></div>
<div class="row"><div class="col-md-8"><div class="quotes"></div></div></div>
<div id="loading" style="background-color: #eeeecc"><h5>Loading...</h5></div>
<script src="/static/jquery.js"></script>
<script>
$(function(){
  var page = 1, hasNextPage = true;
  function appendQuotes(quotes) { $('.quotes').append(quotes); }
  function updatePage(page) { $('#loading').show('fast'); $.get('/api/quotes', {page: page}).done(function(data) { appendQuotes(data.quotes); hasNextPage = data.has_next; $('#loading').hide('fast'); }); }
  updatePage(page);
});
</script></div><footer class="footer"><div class="container"><p class="text-muted">
Quotes by: <a href="https://www.goodreads.com/quotes">GoodReads.com</a></p>
<p class="copyright">Made with <span class="zyte">❤</span> by <a class="zyte" href="https://www.zyte.com">Zyte</a></p>
</div></footer></body></html>"""


def test_real_todomvc_shell_with_static_footer_is_suspect() -> None:
    result = assess_page_quality(REAL_TODOMVC_REACT_SHELL, "text/html; charset=utf-8")
    assert result["verdict"] == "suspect"
    assert "spa_mount_empty_with_scripts" in result["reasons"]
    assert result["mount_nodes"] == ["root"]
    assert result["mount_visible_chars"] == 0
    # 页脚仍提供可见文字，旧版仅按全页可见字符 ≤ 40 的规则会漏检。
    assert 40 < result["visible_chars"] <= 120
    assert result["script_count"] == 2


def test_real_quotes_scroll_embedded_loading_shell_is_suspect() -> None:
    result = assess_page_quality(REAL_QUOTES_SCROLL_SHELL, "text/html; charset=utf-8")
    assert result["verdict"] == "suspect"
    assert "loading_placeholder_with_scripts" in result["reasons"]
    assert result["script_count"] == 2
    assert 40 < result["visible_chars"] <= 120
    assert result["inline_script_chars"] > 300


def test_short_ssr_page_with_mount_content_and_scripts_is_not_flagged() -> None:
    html = (
        "<html><head><title>Status</title><script src='/analytics.js'></script></head><body>"
        '<div id="root"><h1>Service status</h1><p>All systems are operational today. '
        "The status page is server rendered and remains readable when scripts are blocked.</p></div>"
        "<script>window.__READY__ = true;</script></body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "ok"
    assert result["mount_nodes"] == ["root"]
    assert result["mount_visible_chars"] > 80


def test_mount_visibility_counts_only_visible_text_not_script_payload() -> None:
    html = (
        "<html><body><div id='root'><script>var payload = '" + ("x" * 500) + "';</script></div>"
        "<footer><p>Static footer text only.</p></footer><script src='/bundle.js'></script></body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "suspect"
    assert result["mount_visible_chars"] == 0
    assert "spa_mount_empty_with_scripts" in result["reasons"]


def test_long_article_with_empty_widget_mount_is_not_flagged() -> None:
    body = "这是一篇包含充分正文的静态文章，用于确认空的挂载点不会让正常长文误报。" * 12
    html = (
        "<html><body><article><h1>文章</h1><p>" + body + "</p></article>"
        "<div id='root'></div><script src='/widget.js'></script></body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "ok"
    assert result["mount_visible_chars"] == 0


def test_hidden_attribute_aria_and_inline_style_text_is_not_visible() -> None:
    html = (
        "<html><body><div hidden>HIDDEN-ATTR</div><div aria-hidden='true'>ARIA-SECRET</div>"
        "<div style='display: none'>STYLE-SECRET</div><p>真正可见的正文内容。</p>"
        "</body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "ok"
    assert result["visible_chars"] == len("真正可见的正文内容。")


def test_css_class_rule_hiding_elements_is_respected() -> None:
    html = (
        "<html><head><style>.secret { display: none !important; }"
        "#ghost { visibility: hidden; }</style></head><body>"
        "<div class='secret'>CSS-SECRET</div><div id='ghost'>ID-SECRET</div>"
        "<p>正文段落。</p></body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "ok"
    assert result["visible_chars"] == len("正文段落。")


def test_hidden_text_only_page_with_scripts_is_suspect() -> None:
    html = (
        "<html><body><div style='display:none'>只有隐藏文本</div>"
        "<div id='root'></div><script>window.app = true;</script></body></html>"
    )
    result = assess_page_quality(html)
    assert result["verdict"] == "suspect"
    assert result["visible_chars"] == 0


def test_truncated_large_script_followed_by_real_text_is_not_flagged() -> None:
    html = (
        "<html><head><title>Big app</title></head><body>"
        "<script>var data = '" + ("x" * (1024 * 1024 + 4096)) + "';</script>"
        "<article><h1>真正的文章标题</h1><p>" + ("这是正文内容。" * 80) + "</p></article></body></html>"
    )
    result = assess_page_quality(html, "text/html; charset=utf-8")
    assert result["truncated"] is True
    assert result["verdict"] == "ok"
    assert result["reasons"] == []
