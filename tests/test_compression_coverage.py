"""浏览器渲染 SPA 的可见 DOM 覆盖度兜底提取回归。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_core as core  # noqa: E402
import smart3w_rust  # noqa: E402

TODO_RENDERED = """<!doctype html><html lang="en"><head><title>TodoMVC: React</title>
<script>window.__SCRIPT_ONLY_MARKER__ = "All Active Completed Loading...";</script></head>
<body><section class="todoapp" id="root"><header class="header">
<h1>todos</h1><input class="new-todo" placeholder="What needs to be done?"></header>
<main class="main" hidden><div class="toggle-all-container">Toggle All Input</div></main>
<footer class="footer" hidden><a href="#/active">Active</a><a href="#/completed">Completed</a></footer>
<footer class="info"><p>Double-click to edit a todo</p><p>Created by the TodoMVC Team</p>
<p>Part of <a href="http://todomvc.com">TodoMVC</a></p></footer></section>
<script src="./base.js"></script></body></html>"""


def test_rendered_spa_keeps_visible_header_and_footer_not_hidden_shell(tmp_path):
    source = tmp_path / "todo.html"
    output = tmp_path / "todo.md"
    source.write_text(TODO_RENDERED, encoding="utf-8")
    assert core.compress_html(str(source), str(output)) is True
    text = output.read_text(encoding="utf-8")
    assert "# TodoMVC: React" in text
    assert "# todos" in text
    assert "Double-click to edit a todo" in text
    assert "Created by the TodoMVC Team" in text
    assert "[TodoMVC](http://todomvc.com)" in text
    # hidden 控件、菜单/弹窗脚本与隐藏的过滤导航不属于初始可见正文
    assert "Toggle All Input" not in text
    assert "__SCRIPT_ONLY_MARKER__" not in text
    assert "Active" not in text


def test_short_article_does_not_pull_navigation_or_hidden_boilerplate(monkeypatch, tmp_path):
    nav_links = "".join(f'<a href="/n{i}">NAVMENU{i}</a>' for i in range(20))
    body = " ".join(["Search pipelines combine query understanding, ranking and extraction."] * 4)
    html = (
        '<!doctype html><html><head><title>Search Pipeline Notes</title></head><body>'
        '<header><nav>' + nav_links + "</nav></header>"
        '<main><article><h1>Search Pipeline Notes</h1><p>' + body + "</p>"
        '<p style="display:none">HIDDEN_INLINE_BOILERPLATE</p></article></main>'
        '<aside>ASIDEBAR_BOILERPLATE</aside>'
        '<footer><p>Copyright Example</p></footer></body></html>'
    )
    source = tmp_path / "article.html"
    output = tmp_path / "article.md"
    source.write_text(html, encoding="utf-8")
    # 强制走稀疏审计分支，确认普通文章不会因导航很多而改用全页兜底
    monkeypatch.setattr(core, "_SPARSE_EXTRACTION_CHARS", 100000)
    # 显式禁用 Rust 候选，锁定纯 Python readability 路径的隐藏正文回归
    monkeypatch.setattr(smart3w_rust, "html_to_markdown", lambda _html: None)
    assert core.compress_html(str(source), str(output)) is True
    text = output.read_text(encoding="utf-8")
    assert "Search Pipeline Notes" in text
    assert "Search pipelines combine query understanding" in text
    assert "NAVMENU" not in text
    assert "ASIDEBAR_BOILERPLATE" not in text
    assert "HIDDEN_INLINE_BOILERPLATE" not in text


def test_visible_dom_fallback_handles_aria_hidden_and_nested_containers():
    html = (
        "<html><head><title>Widget</title></head><body><header><h1>Pricing</h1></header>"
        "<div aria-hidden=\"true\"><p>ARIA_HIDDEN_TEXT</p></div>"
        '<div style="visibility: hidden"><p>CSS_HIDDEN_TEXT</p></div>'
        "<footer><p>Choose a plan. <button>Start free</button></p></footer></body></html>"
    )
    text, tokens = core._visible_app_markdown(html)
    assert "# Widget" in text
    assert "# Pricing" in text
    assert "Choose a plan." in text and "Start free" in text
    assert "ARIA_HIDDEN_TEXT" not in text and "CSS_HIDDEN_TEXT" not in text
    assert "choose" in tokens and "aria_hidden_text" not in tokens
