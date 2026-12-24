"""压缩候选隐藏脚本泄漏防护回归。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_core as core  # noqa: E402


def test_hidden_script_leak_detector_requires_multiple_script_identifiers():
    html = (
        "<html><body><p>Visible quotation collection.</p>"
        "<script>function appendQuotes(items) { updatePage(hasNextPage); }</script>"
        "</body></html>"
    )
    leaked = "appendQuotes updatePage hasNextPage and visible collection"
    assert core._leaks_hidden_script(leaked, html) is True
    # 普通文章只提到一个函数名，或页面没有内联脚本时均不误判
    assert core._leaks_hidden_script("This article mentions appendQuotes only.", html) is False
    assert core._leaks_hidden_script(leaked, "<html><body><p>No scripts here.</p></body></html>") is False


def test_compressor_rejects_rust_script_leak_in_favor_of_visible_dom(monkeypatch, tmp_path):
    import smart3w_rust

    paragraphs = "".join(
        f"<blockquote><p>Visible quotation number {index}: knowledge grows when it is shared thoughtfully.</p></blockquote>"
        for index in range(1, 9)
    )
    script = (
        "<script>$(function(){ var page = 1, hasNextPage = true;\n"
        "function appendQuotes(quotes) { updatePage(quotes, heightDiff); }\n"
        "function updatePage(pageItems, pageHeightDiff) { scrollTop = pageItems.length; }\n"
        "});</script>"
    )
    html = (
        "<!doctype html><html><head><title>Quotes to Scrape</title></head><body>"
        "<h1>Quotes to Scrape</h1><main class=\"quotes\">" + paragraphs + "</main>"
        '<div id="loading" style="display:none">Loading...</div>'
        "<footer>Quotes by GoodReads.com</footer>" + script + "</body></html>"
    )
    source = tmp_path / "rendered.html"
    output = tmp_path / "rendered.md"
    source.write_text(html, encoding="utf-8")
    visible_markdown = "# Quotes to Scrape\n\n" + "\n\n".join(
        f"Visible quotation number {index}: knowledge grows when it is shared thoughtfully."
        for index in range(1, 9)
    )
    leaked_rust = (
        visible_markdown
        + "\n\n$(function(){ var page = 1, hasNextPage = true; function appendQuotes(quotes) {"
        " updatePage(quotes, heightDiff); } function updatePage(pageItems, pageHeightDiff) {"
        " scrollTop = pageItems.length; } });"
    )
    monkeypatch.setattr(smart3w_rust, "html_to_markdown", lambda _html: leaked_rust)
    assert core.compress_html(str(source), str(output)) is True
    text = output.read_text(encoding="utf-8")
    assert "Visible quotation number 1" in text and "Visible quotation number 8" in text
    assert "Quotes by GoodReads.com" in text
    for forbidden in ("appendQuotes", "updatePage", "hasNextPage", "heightDiff", "Loading..."):
        assert forbidden not in text


def test_inline_json_string_values_are_not_mistaken_for_js_code_leak():
    html = (
        "<html><body><h1>Quotes</h1>"
        "<script>var data = [{\"author\": {\"goodreads_link\": \"/author/1\"}, "
        "\"tags\": [\"inspirational\", \"paraphrased\"], "
        "\"text\": \"absolutely everything is intolerably ridiculous\"}]; </script>"
        "</body></html>"
    )
    assert core._leaks_hidden_script("Visible quotes", html) is False
    # 字面量里的业务数据不是可执行标识符；不能因长度较长就误拒合法的内联数据抽取。
    candidate = (
        'var data = [{"author": {"goodreads_link": "/author/1"}, '
        '"tags": ["inspirational", "paraphrased"], '
        '"text": "absolutely everything is intolerably ridiculous"}];\n'
        'Albert Einstein wrote that the world is worth observing carefully and sharing with future readers. '
    ) * 3
    assert core._leaks_hidden_script(candidate, html) is False


def test_compressor_keeps_rust_inline_json_output(monkeypatch, tmp_path):
    import smart3w_rust

    html = (
        "<!doctype html><html><head><title>Quotes to Scrape</title></head><body>"
        "<h1>Quotes to Scrape</h1>"
        '<script>var data = [{"author": "Albert Einstein", '
        '"goodreads_link": "/author/show/9810.Albert_Einstein", '
        '"tags": ["inspirational", "paraphrased"], '
        '"text": "The world as we have created it is a process of our thinking."}];</script>'
        '<div id="quotes"></div></body></html>'
    )
    source = tmp_path / "inline-data.html"
    output = tmp_path / "inline-data.md"
    source.write_text(html, encoding="utf-8")
    rust_output = (
        "# Quotes to Scrape\n\n"
        + (
            'var data = [{"author": "Albert Einstein", "goodreads_link": '
            '"/author/show/9810.Albert_Einstein", "tags": ["inspirational", "paraphrased"], '
            '"text": "The world as we have created it is a process of our thinking."}];\n\n'
        )
        + "This page embeds its quotation data as inline JSON; visible reader content follows. " * 4
    )
    monkeypatch.setattr(smart3w_rust, "html_to_markdown", lambda _html: rust_output)
    assert core.compress_html(str(source), str(output)) is True
    assert output.read_text(encoding="utf-8").strip() == rust_output.strip()
