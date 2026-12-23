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

    ok = subprocess.run([sys.executable, script, str(good), "--content-type", "text/html"], capture_output=True, text=True, encoding="utf-8")
    assert ok.returncode == 0
    assert json.loads(ok.stdout)["verdict"] == "ok"
    assert ok.stderr == ""

    suspect = subprocess.run([sys.executable, script, str(bad), "--content-type", "text/html"], capture_output=True, text=True, encoding="utf-8")
    assert suspect.returncode == 3
    payload = json.loads(suspect.stdout)
    assert payload["verdict"] == "suspect"
    assert "页面疑似" in suspect.stderr

    missing = subprocess.run([sys.executable, script, str(tmp_path / "missing.html")], capture_output=True, text=True, encoding="utf-8")
    assert missing.returncode == 2
    assert "读取页面失败" in missing.stderr
    assert assess_file(bad)["verdict"] == "suspect"
