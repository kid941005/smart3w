"""fetch.sh CLI 回归测试（不依赖真实网络）。"""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

BASH = shutil.which("bash")
ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(not BASH, reason="需要 bash 才能测试 fetch.sh")


def _run(*args, extra_env=None):
    # 默认用当前测试解释器执行脚本，避免 PATH 中的裸 python3 与项目虚拟环境不一致。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.setdefault("SMART3W_PYTHON", sys.executable)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [BASH, "scripts/fetch.sh", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


class _MarkdownHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        body = b"# Hello\n\nMarkdown body\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _PublishedHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        body = (
            b"<html><head>"
            b'<meta property="article:published_time" content="2024-01-02T03:04:05Z">'
            b"</head><body><p>Hello</p></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _RedirectHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
            return
        if self.path == "/final":
            body = b"REDIRECTED"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/to-bad":
            self.send_response(302)
            self.send_header("Location", "ftp://127.0.0.1/evil")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def redirect_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def _curl_only_python(tmp_path):
    """包装 Python：策略/URL 解析透传真实解释器，普通抓取失败以触发 curl 回退。"""
    wrapper = tmp_path / "python-curl-only.sh"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'case " $* " in\n'
        '  *" --check-policy "*|*" --resolve-url "*|*" --engine curl "*) '
        f'exec "{Path(sys.executable).as_posix()}" "$@" ;;\n'
        "esac\n"
        "exit 1\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


@pytest.fixture()
def published_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _PublishedHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


@pytest.fixture()
def markdown_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MarkdownHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def test_script_has_valid_syntax():
    result = subprocess.run(
        [BASH, "-n", "scripts/fetch.sh"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_help_lists_commands():
    result = _run("help")
    assert result.returncode == 0
    assert "search" in result.stdout
    assert "sitemap" in result.stdout


def test_get_without_url_fails():
    result = _run("get")
    assert result.returncode == 1
    assert "用法" in result.stderr


def test_search_without_query_fails():
    result = _run("search")
    assert result.returncode == 1
    assert "用法" in result.stderr


def test_search_invalid_count_exits_nonzero():
    result = _run("search", "q", "101")
    assert result.returncode == 1
    assert "count" in result.stdout


def test_recursive_only_for_sitemap():
    result = _run("get", "https://example.com", "--recursive")
    assert result.returncode == 1
    assert "仅用于 sitemap" in result.stderr


def test_get_uses_python_http_and_skips_markdown_compression(markdown_server, tmp_path):
    out = tmp_path / "page.md"
    result = _run(
        "get",
        markdown_server,
        str(out),
        extra_env={
            "SMART3W_PYTHON": sys.executable,
            "SMART3W_ALLOW_PRIVATE_IPS": "1",
            "NO_PROXY": "127.0.0.1,localhost",
        },
    )

    assert result.returncode == 0, result.stderr
    assert "python-http" in result.stdout
    assert out.read_text(encoding="utf-8") == "# Hello\n\nMarkdown body\n"


def test_get_writes_page_metadata_sidecar(published_server, tmp_path):
    out = tmp_path / "page.html"
    meta = tmp_path / "page.meta.json"
    result = _run(
        "get",
        published_server,
        str(out),
        "--no-compress",
        "--meta-out",
        str(meta),
        extra_env={
            "SMART3W_PYTHON": sys.executable,
            "SMART3W_ALLOW_PRIVATE_IPS": "1",
            "NO_PROXY": "127.0.0.1,localhost",
        },
    )

    assert result.returncode == 0, result.stderr
    assert "Hello" in out.read_text(encoding="utf-8")
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["published_at"] == "2024-01-02T03:04:05Z"
    assert data["published_at_source"] == "meta:article:published_time"


def test_curl_fallback_follows_redirect_with_per_hop_policy(redirect_server, tmp_path):
    out = tmp_path / "page.txt"
    result = _run(
        "get",
        redirect_server + "/start",
        str(out),
        "--no-compress",
        extra_env={
            "SMART3W_PYTHON": str(_curl_only_python(tmp_path)),
            "SMART3W_ALLOW_PRIVATE_IPS": "1",
            "NO_PROXY": "127.0.0.1,localhost",
        },
    )

    assert result.returncode == 0, result.stderr
    assert "curl" in result.stdout
    assert out.read_text(encoding="utf-8") == "REDIRECTED"


def test_curl_fallback_blocks_redirect_to_disallowed_scheme(redirect_server, tmp_path):
    out = tmp_path / "page.txt"
    result = _run(
        "get",
        redirect_server + "/to-bad",
        str(out),
        "--no-compress",
        extra_env={
            "SMART3W_PYTHON": str(_curl_only_python(tmp_path)),
            "SMART3W_ALLOW_PRIVATE_IPS": "1",
            "NO_PROXY": "127.0.0.1,localhost",
        },
    )

    assert result.returncode == 1
    assert "安全策略" in result.stderr
    assert not out.exists()


def test_unknown_command_fails():
    result = _run("nope")
    assert result.returncode == 1
    assert "未知命令" in result.stderr


def test_retry_rejects_non_positive_value():
    result = _run("get", "https://example.com", "--retry", "0")
    assert result.returncode == 1
    assert "正整数" in result.stderr


# =============================================================================
# smart 模式页面质量门控回归（本地 HTTP + 假浏览器，不调用真实 Chrome）
# =============================================================================


class _QualityShellHandler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def do_GET(self):
        if self.path == "/blocked":
            body = b"Forbidden for HTTP clients"
            self.send_response(403)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = (
            b"<!doctype html><html><head><title>Just a moment...</title></head><body>"
            b"<p>Checking your browser Original HTTP marker</p>"
            b'<div id="root"></div><script src="/bundle.js"></script></body></html>'
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def quality_shell_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _QualityShellHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def _fake_browser_python(tmp_path):
    """包装 Python：浏览器提取命令由测试脚本模拟，其余调用透传真实解释器。"""
    wrapper = tmp_path / "python-fake-browser.sh"
    real_python = Path(sys.executable).as_posix()
    rich = (
        "<!doctype html><html><head><title>Rendered Article</title></head><body><article>"
        "<h1>Rendered Article</h1><p>This rendered body has enough meaningful visible text "
        "from the browser for readers to verify the JavaScript-heavy page was upgraded.</p>"
        "</article></body></html>"
    )
    shell = '<html><body><div id="root"></div><script src="/still-shell.js"></script></body></html>'
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'case " $* " in\n'
        '  *" scripts/page_quality.py "*|*"/scripts/page_quality.py "*)\n'
        '    if [[ "${SMART3W_FAKE_QUALITY_FAIL:-0}" == "1" ]]; then exit 1; fi\n'
        "    ;;\n"
        "esac\n"
        'case " $* " in\n'
        '  *"scrapling_extract.py fetch "*)\n'
        '    mode="${SMART3W_FAKE_FETCH_MODE:-good}"\n'
        '    out="$4"\n'
        "    ;;\n"
        '  *"scrapling_extract.py stealthy "*)\n'
        '    mode="${SMART3W_FAKE_STEALTHY_MODE:-good}"\n'
        '    out="$4"\n'
        "    ;;\n"
        "  *)\n"
        f'    exec "{real_python}" "$@"\n'
        "    ;;\n"
        "esac\n"
        'if [[ "$mode" == "fail" ]]; then exit 1; fi\n'
        'if [[ "$mode" == "suspect" ]]; then\n'
        f"    printf '%s' '{shell}' > \"$out\"\n"
        "else\n"
        f"    printf '%s' '{rich}' > \"$out\"\n"
        "fi\n"
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$prev" == "--effective-url" && -n "$arg" ]]; then\n'
        '    if [[ -n "${SMART3W_FAKE_EFFECTIVE_URL+x}" ]]; then\n'
        '      printf "%s\\n" "$SMART3W_FAKE_EFFECTIVE_URL" > "$arg"\n'
        "    else\n"
        '      printf "%s\\n" "$3" > "$arg"\n'
        "    fi\n"
        "  fi\n"
        '  prev="$arg"\n'
        "done\n"
        "exit 0\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _smart_env(tmp_path, **overrides):
    env = {
        "SMART3W_PYTHON": str(_fake_browser_python(tmp_path)),
        "SMART3W_ALLOW_PRIVATE_IPS": "1",
        "NO_PROXY": "127.0.0.1,localhost",
        "SMART3W_FAKE_FETCH_MODE": "good",
        "SMART3W_FAKE_STEALTHY_MODE": "good",
    }
    env.update(overrides)
    return env


def _run_smart(url, out, eff, tmp_path, **env_overrides):
    return _run(
        "smart",
        url,
        str(out),
        "--attempts",
        "1",
        "--timeout",
        "5",
        "--effective-url",
        str(eff),
        extra_env=_smart_env(tmp_path, **env_overrides),
    )


def test_smart_http_200_shell_escalates_to_rendered_page(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(quality_shell_server + "/shell", out, eff, tmp_path)
    assert result.returncode == 0, result.stderr
    assert "scrapling-http" in result.stdout
    assert "页面质量门控已通过浏览器渲染升级" in result.stderr
    assert "Rendered Article" in out.read_text(encoding="utf-8")
    assert eff.read_text(encoding="utf-8").strip() == quality_shell_server + "/shell"


def test_smart_restores_http_result_when_browser_stays_suspect(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(
        quality_shell_server + "/shell",
        out,
        eff,
        tmp_path,
        SMART3W_FAKE_FETCH_MODE="suspect",
        SMART3W_FAKE_STEALTHY_MODE="suspect",
    )
    assert result.returncode == 0, result.stderr
    assert "python-http" in result.stdout
    assert "浏览器未得到更高质量的页面，保留原 python-http 结果" in result.stderr
    assert "Rendered Article" not in out.read_text(encoding="utf-8")
    assert eff.read_text(encoding="utf-8").strip() == quality_shell_server + "/shell"


def test_smart_escalates_from_suspect_scrapling_to_stealthy(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(
        quality_shell_server + "/shell",
        out,
        eff,
        tmp_path,
        SMART3W_FAKE_FETCH_MODE="suspect",
        SMART3W_FAKE_STEALTHY_MODE="good",
    )
    assert result.returncode == 0, result.stderr
    assert "scrapling-stealthy" in result.stdout
    assert "Rendered Article" in out.read_text(encoding="utf-8")


def test_smart_browser_only_still_fails_when_all_rendered_candidates_suspect(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(
        quality_shell_server + "/blocked",
        out,
        eff,
        tmp_path,
        SMART3W_FAKE_FETCH_MODE="suspect",
        SMART3W_FAKE_STEALTHY_MODE="suspect",
    )
    assert result.returncode == 1
    assert "smart 模式所有策略均失败" in result.stderr
    assert not out.exists()


def test_smart_propagates_browser_effective_url_security_rejection(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(
        quality_shell_server + "/shell",
        out,
        eff,
        tmp_path,
        SMART3W_FAKE_EFFECTIVE_URL="ftp://evil.invalid/payload",
    )
    assert result.returncode == 1
    assert "安全策略" in result.stderr
    assert not out.exists()


def test_smart_no_compress_keeps_http_shell_without_browser(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run(
        "smart",
        quality_shell_server + "/shell",
        str(out),
        "--no-compress",
        "--attempts",
        "1",
        "--timeout",
        "5",
        "--effective-url",
        str(eff),
        extra_env=_smart_env(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert "python-http" in result.stdout
    assert "scrapling" not in result.stdout
    assert "Just a moment..." in out.read_text(encoding="utf-8")


def test_smart_quality_check_unavailable_keeps_http_result(quality_shell_server, tmp_path):
    out = tmp_path / "page.html"
    eff = tmp_path / "effective.txt"
    result = _run_smart(
        quality_shell_server + "/shell",
        out,
        eff,
        tmp_path,
        SMART3W_FAKE_QUALITY_FAIL="1",
    )
    assert result.returncode == 0, result.stderr
    assert "python-http" in result.stdout
    assert "scrapling" not in result.stdout
    assert "页面质量检查不可用" in result.stderr
    assert "Just a moment..." in out.read_text(encoding="utf-8")
