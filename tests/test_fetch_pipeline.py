"""进程内抓取管道测试（本地 HTTP 服务，不访问外网）。"""

from __future__ import annotations

import json
import re
import signal
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import smart3w_fetch_pipeline as pipeline  # noqa: E402

ARTICLE_HTML = (
    '<!doctype html><html><head><meta charset="utf-8">'
    "<title>Demo Article</title>"
    '<meta property="article:published_time" content="2026-01-02T03:04:05Z">'
    "</head><body><nav>Home | About | Menu</nav><article>"
    "<h1>Demo Article</h1>"
    "<p>" + ("Smart3W in-process fetch keeps metadata before compression. " * 10) + "</p>"
    "<p>" + ("The second paragraph carries enough useful text to pass quality checks. " * 10) + "</p>"
    '<script>var tracker = function(){ return "noise"; };</script>'
    "</article><footer>Copyright</footer></body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args, **kwargs):
        pass

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None):
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/article":
            self._send(200, ARTICLE_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/etag":
            if self.headers.get("If-None-Match") == '"v1"':
                self._send(304, b"", "", {"ETag": '"v1"', "Last-Modified": "Wed, 02 Jan 2026 03:04:05 GMT"})
                return
            self._send(
                200, b"<html><body><article><p>etag body</p></article></body></html>", "text/html", {"ETag": '"v1"'}
            )
            return
        if self.path == "/to-private":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
            return
        if self.path == "/csv":
            self._send(200, b"name,score\nAlice,10\nBob,20\n", "text/csv; charset=utf-8")
            return
        if self.path == "/csv-big":
            # 大引号字段触发 Python csv 默认字段上限；非法 UTF-8 迫使 Rust 后端回退。
            body = b'name,value\nbi,"' + b"x" * 140000 + b'\xff"\n'
            self._send(200, body, "text/csv; charset=utf-8")
            return
        if self.path == "/shell":
            self._send(
                200, b"<html><body><div id=root>Loading...</div><script>load()</script></body></html>", "text/html"
            )
            return
        if self.path == "/robots.txt":
            self._send(200, b"User-agent: *\nDisallow: /private\n", "text/plain")
            return
        self._send(404, b"missing", "text/plain")


@pytest.fixture()
def local_server(monkeypatch):
    monkeypatch.setenv("SMART3W_ALLOW_PRIVATE_IPS", "1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.delenv("SMART3W_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("SMART3W_PROXY_URL", raising=False)
    monkeypatch.setenv("SMART3W_RETRY_BASE_MS", "0")
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        thread.join(timeout=5)


def _paths(tmp_path: Path):
    out = tmp_path / "page.md"
    effective = tmp_path / "page.effective"
    meta = tmp_path / "page.meta.json"
    http_meta = tmp_path / "page.http.json"
    return out, effective, meta, http_meta


def test_get_static_page_in_process_with_metadata_and_compression(local_server, tmp_path):
    out, effective, meta, http_meta = _paths(tmp_path)
    result = pipeline.fetch_to_file(
        local_server + "/article",
        "get",
        str(out),
        compress=True,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert result["success"] is True
    assert result["method"] == "python-http"
    assert "方法: python-http" in result["log"]
    content = out.read_text(encoding="utf-8")
    assert "Smart3W in-process fetch" in content
    assert "tracker" not in content
    assert len(content) < len(ARTICLE_HTML)
    assert effective.read_text(encoding="utf-8").strip() == local_server + "/article"
    metadata = json.loads(meta.read_text(encoding="utf-8"))
    assert metadata["published_at"].startswith("2026-01-02T03:04:05")
    assert "etag" not in result


def test_conditional_get_returns_not_modified_without_output(local_server, tmp_path):
    out, effective, meta, http_meta = _paths(tmp_path)
    result = pipeline.fetch_to_file(
        local_server + "/etag",
        "get",
        str(out),
        compress=False,
        timeout=5,
        max_attempts=1,
        conditional={"if_none_match": '"v1"', "if_modified_since": ""},
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert result == {"success": True, "method": "python-http", "log": "方法: python-http", "not_modified": True}
    assert not out.exists()
    http_data = json.loads(http_meta.read_text(encoding="utf-8"))
    assert http_data["status"] == 304
    assert http_data["etag"] == '"v1"'
    assert http_data["last_modified"] == "Wed, 02 Jan 2026 03:04:05 GMT"
    assert not meta.exists()


def test_redirect_outside_allowlist_is_ssrf_blocked(local_server, tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_ALLOWED_HOSTS", "127.0.0.1")
    out, effective, meta, http_meta = _paths(tmp_path)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline.fetch_to_file(
            local_server + "/to-private",
            "get",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=1,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert excinfo.value.error_code == "SSRF_BLOCKED"
    assert not out.exists()


def test_robots_checker_block_maps_error(local_server, tmp_path):
    class _DenyAll:
        def allows(self, _url: str) -> bool:
            return False

    out, effective, meta, http_meta = _paths(tmp_path)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline.fetch_to_file(
            local_server + "/article",
            "get",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=1,
            respect_robots=True,
            robots_checker=_DenyAll(),
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert excinfo.value.error_code == "ROBOTS_BLOCKED"
    assert not out.exists()


def test_csv_document_is_parsed_and_marked_before_markdown_skip(local_server, tmp_path):
    out, effective, meta, http_meta = _paths(tmp_path)
    result = pipeline.fetch_to_file(
        local_server + "/csv",
        "get",
        str(out),
        compress=True,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert result["method"] == "python-http"
    match = re.search(r"^__SMART3W_DOCUMENT__\s+(\{.*\})\s*$", result["log"], re.MULTILINE)
    assert match is not None
    summary = json.loads(match.group(1))
    assert summary["kind"] == "csv"
    assert summary["chars"] > 0
    content = out.read_text(encoding="utf-8")
    assert "Alice" in content and "10" in content


def test_smart_suspect_http_upgrades_to_stealthy_when_fetch_still_suspect(local_server, tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    calls: list[str] = []
    verdicts = iter(["suspect", "suspect", "ok"])
    monkeypatch.setattr(pipeline, "assess_page_quality", lambda *_a, **_k: {"verdict": next(verdicts)})

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        calls.append(kind)
        Path(out_path).write_text(
            f"<html><body><article><h1>Rendered {kind}</h1><p>"
            + ("good content " * 20)
            + "</p></article></body></html>",
            encoding="utf-8",
        )
        Path(effective_path).write_text(url + f"?{kind}", encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    result = pipeline.fetch_to_file(
        local_server + "/shell",
        "smart",
        str(out),
        compress=True,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert calls == ["fetch", "stealthy"]
    assert result["method"] == "scrapling-stealthy"
    assert "已通过浏览器渲染升级" in result["log"]
    assert "Rendered stealthy" in out.read_text(encoding="utf-8")
    assert effective.read_text(encoding="utf-8").strip() == local_server + "/shell?stealthy"


def test_smart_browser_failure_restores_original_http_page(local_server, tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    monkeypatch.setattr(pipeline, "assess_page_quality", lambda *_a, **_k: {"verdict": "suspect"})
    calls: list[str] = []

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        calls.append(kind)
        return 1, f"{kind} failed"

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    result = pipeline.fetch_to_file(
        local_server + "/shell",
        "smart",
        str(out),
        compress=True,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert calls == ["fetch", "stealthy"]
    assert result["method"] == "python-http"
    assert "保留原 python-http 结果" in result["log"]
    # 恢复 HTTP 原始结果后仍按 get/smart 流程压缩；页面来自原 HTTP 而非浏览器。
    # Rust/Python 后端对 Markdown 标题的包裹可能不同，断言语义尾行而非固定全文。
    content = out.read_text(encoding="utf-8").strip()
    assert content.splitlines()[-1] == "Loading..."
    assert "Rendered" not in content
    assert effective.read_text(encoding="utf-8").strip() == local_server + "/shell"


def test_browser_effective_url_policy_is_rechecked(local_server, tmp_path, monkeypatch):
    monkeypatch.delenv("SMART3W_ALLOW_PRIVATE_IPS", raising=False)
    out, effective, meta, http_meta = _paths(tmp_path)

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        Path(out_path).write_text("<html><body>evil</body></html>", encoding="utf-8")
        Path(effective_path).write_text("http://169.254.169.254/latest/meta-data", encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline.fetch_to_file(
            local_server + "/shell",
            "fetch",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=1,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert excinfo.value.error_code == "SSRF_BLOCKED"
    assert not out.exists() and not effective.exists()


def test_smart_falls_back_to_browser_when_http_engines_fail(local_server, tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    calls: list[str] = []

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        calls.append(kind)
        Path(out_path).write_text(
            "<html><body><article>Rendered after HTTP failure</article></body></html>", encoding="utf-8"
        )
        Path(effective_path).write_text(url, encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    result = pipeline.fetch_to_file(
        local_server + "/missing",
        "smart",
        str(out),
        compress=False,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert calls == ["fetch"]
    assert result["method"] == "scrapling-http"
    assert "方法: scrapling-http" in result["log"]
    assert "Rendered after HTTP failure" in out.read_text(encoding="utf-8")


def test_browser_policy_exit_code_two_is_not_retried(local_server, tmp_path, monkeypatch):
    out, effective, meta, http_meta = _paths(tmp_path)
    calls: list[str] = []

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        calls.append(kind)
        return 2, "URL rejected by policy"

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline.fetch_to_file(
            local_server + "/shell",
            "fetch",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=2,
            effective_path=str(effective),
            meta_path=str(meta),
            http_meta_path=str(http_meta),
        )
    assert calls == ["fetch"]
    assert excinfo.value.error_code == "SSRF_BLOCKED"
    assert not out.exists() and not effective.exists()


def test_browser_cancel_sets_cancelled_and_cleans_output(tmp_path, monkeypatch):
    out, effective, *_ = _paths(tmp_path)
    event = threading.Event()
    terminated: list[int] = []

    class _FakeProc:
        pid = 424242

        def poll(self):
            Path(out).write_text("partial", encoding="utf-8")
            Path(effective).write_text("http://example.invalid/", encoding="utf-8")
            event.set()
            return None

    monkeypatch.setattr(pipeline, "_terminate_process_tree", lambda proc: terminated.append(proc.pid))
    monkeypatch.setattr(
        pipeline,
        "subprocess",
        types.SimpleNamespace(Popen=lambda *a, **k: _FakeProc(), CREATE_NEW_PROCESS_GROUP=0),
    )
    with pytest.raises(pipeline.PipelineCancelled):
        pipeline._browser_once(
            "fetch",
            "https://example.invalid/",
            str(out),
            str(effective),
            timeout=5,
            cancel_event=event,
            deadline=None,
        )
    assert terminated == [424242]
    assert not out.exists() and not effective.exists()


def test_browser_deadline_exhaustion_raises_timeout_and_cleans_output(tmp_path, monkeypatch):
    out, effective, *_ = _paths(tmp_path)
    monkeypatch.setattr(pipeline, "_terminate_process_tree", lambda proc: None)

    class _FakeProc:
        pid = 424243

        def poll(self):
            Path(out).write_text("partial", encoding="utf-8")
            Path(effective).write_text("http://example.invalid/", encoding="utf-8")
            return None

    monkeypatch.setattr(
        pipeline,
        "subprocess",
        types.SimpleNamespace(Popen=lambda *a, **k: _FakeProc(), CREATE_NEW_PROCESS_GROUP=0),
    )
    with pytest.raises(pipeline.PipelineTimeout):
        pipeline._browser_once(
            "fetch",
            "https://example.invalid/",
            str(out),
            str(effective),
            timeout=5,
            cancel_event=None,
            deadline=time.monotonic() + 0.01,
        )
    assert not out.exists() and not effective.exists()


def test_mcp_do_fetch_file_uses_in_process_pipeline(local_server):
    import mcp_server

    result = mcp_server._do_fetch_file(local_server + "/article", "get", True, 5)
    assert result["success"] is True
    assert result["method"] == "python-http"
    assert "Smart3W in-process fetch" in result["content"]
    assert result["published_at"].startswith("2026-01-02T03:04:05")


@pytest.mark.parametrize(
    ("error", "expected_type", "expected_code"),
    [
        (pipeline.PipelineTimeout("budget exhausted"), "FetchTimeoutError", "FETCH_TIMEOUT"),
        (pipeline.PipelineCancelled("cancelled"), "FetchCancelledError", "FETCH_CANCELLED"),
        (pipeline.PipelineError("robots deny", "ROBOTS_BLOCKED"), "FetchError", "ROBOTS_BLOCKED"),
    ],
)
def test_mcp_maps_pipeline_errors(monkeypatch, error, expected_type, expected_code):
    import mcp_server

    def fake_fetch(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(pipeline, "fetch_to_file", fake_fetch)
    expected_cls = getattr(mcp_server, expected_type)
    with pytest.raises(expected_cls) as excinfo:
        mcp_server._do_fetch_file("https://example.invalid/", "get", True, 5)
    if expected_type == "FetchError":
        assert getattr(excinfo.value, "error_code", "") == expected_code


BROWSER_ARTICLE_HTML = (
    '<!doctype html><html><head><meta charset="utf-8"><title>Browser Article</title>'
    '<meta property="article:published_time" content="2026-01-04T05:06:07Z">'
    "</head><body><nav>Home | Menu</nav><article><h1>Rendered Heading</h1>"
    "<p>The first rendered paragraph carries enough meaningful text for verification.</p>"
    "<p>The second rendered paragraph stays separate after browser postprocessing.</p>"
    "<ul><li>First item</li><li>Second item</li></ul></article></body></html>"
)


def _install_convertor_popen(monkeypatch, output_args):
    """用真实 scrapling Convertor 模拟浏览器子进程，但不启动浏览器。"""
    from scrapling.core.shell import Convertor
    from scrapling.parser import Selector

    class _Completed:
        # 与真实 Popen 一样暴露 pid；这个子进程已退出，Linux 清理分支仍会查询进程组。
        pid = 424242

        def poll(self):
            return 0

    def fake_getpgid(pid):
        raise ProcessLookupError

    # 不要拿测试中伪造的 pid 查询或清理宿主机的真实进程组。
    monkeypatch.setattr(pipeline.os, "getpgid", fake_getpgid, raising=False)

    def fake_popen(argv, **kwargs):
        output = argv[4]
        output_args.append(output)
        # 真实 Convertor 根据后缀写 Markdown 或原始 HTML；修复前这里收到 .md。
        Convertor.write_content_to_file(Selector(BROWSER_ARTICLE_HTML), output)
        return _Completed()

    monkeypatch.setattr(
        pipeline,
        "subprocess",
        types.SimpleNamespace(Popen=fake_popen, CREATE_NEW_PROCESS_GROUP=0),
    )


def test_browser_html_is_postprocessed_before_markdown_output(tmp_path, monkeypatch):
    output_args = []
    _install_convertor_popen(monkeypatch, output_args)
    out, effective, meta, http_meta = _paths(tmp_path)

    result = pipeline.fetch_to_file(
        "https://example.com/browser-article",
        "fetch",
        str(out),
        compress=True,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    assert result["method"] == "scrapling-http"
    assert output_args == [str(out) + ".scrapling.html"]
    assert not Path(output_args[0]).exists()
    assert not effective.exists()
    content = out.read_text(encoding="utf-8")
    assert "- First item" in content and "- Second item" in content
    assert "\\* First item" not in content
    assert content.count("The first rendered paragraph") == 1
    assert "压缩失败" not in result["log"]
    metadata = json.loads(meta.read_text(encoding="utf-8"))
    assert metadata["published_at"] == "2026-01-04T05:06:07Z"
    assert metadata["published_at_source"] == "meta:article:published_time"


def test_browser_without_compression_returns_raw_html(tmp_path, monkeypatch):
    output_args = []
    _install_convertor_popen(monkeypatch, output_args)
    out, effective, meta, http_meta = _paths(tmp_path)

    result = pipeline.fetch_to_file(
        "https://example.com/browser-article",
        "fetch",
        str(out),
        compress=False,
        timeout=5,
        max_attempts=1,
        effective_path=str(effective),
        meta_path=str(meta),
        http_meta_path=str(http_meta),
    )

    raw = out.read_text(encoding="utf-8")
    assert result["method"] == "scrapling-http"
    assert output_args[0].endswith(".html")
    assert raw.lstrip().lower().startswith("<html")
    assert "<h1>Rendered Heading</h1>" in raw and "<li>First item</li>" in raw


def test_mcp_csv_parser_limit_is_wrapped_as_fetch_error(local_server, monkeypatch):
    import mcp_server
    import smart3w_document as document

    monkeypatch.setattr(document, "_extract_with_rust", lambda *_args, **_kwargs: None)
    with pytest.raises(mcp_server.FetchError) as excinfo:
        mcp_server._do_fetch_file(local_server + "/csv-big", "get", True, 5)
    assert "文档解析失败" in str(excinfo.value)
    assert "CSV 解析失败" in str(excinfo.value)
    assert "field larger than field limit" in str(excinfo.value)


def test_unexpected_document_parser_exception_is_wrapped(tmp_path, monkeypatch):
    out = tmp_path / "data.csv"
    out.write_text("a,b\n1,2\n", encoding="utf-8")

    def broken(*_args, **_kwargs):
        raise RuntimeError("parser implementation bug")

    monkeypatch.setattr(pipeline, "extract_document_file", broken)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline._postprocess(
            "https://example.com/data.csv", str(out), str(tmp_path / "meta.json"), "text/csv", compress=True, log=[]
        )
    assert excinfo.value.error_code == "FETCH_FAILED"
    assert "RuntimeError" in str(excinfo.value)
    assert "parser implementation bug" not in str(excinfo.value)


def test_browser_dependency_failure_is_retried_not_misreported_as_ssrf(tmp_path, monkeypatch):
    out, effective, *_ = _paths(tmp_path)
    calls = []

    def fake_browser_once(kind, url, out_path, effective_path, **_kwargs):
        calls.append(kind)
        return 1, "scrapling 不可用: missing browser dependency"

    monkeypatch.setattr(pipeline, "_browser_once", fake_browser_once)
    monkeypatch.setenv("SMART3W_RETRY_BASE_MS", "0")
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline.fetch_to_file(
            "https://example.com/shell",
            "fetch",
            str(out),
            compress=True,
            timeout=5,
            max_attempts=2,
            effective_path=str(effective),
            meta_path=str(tmp_path / "meta.json"),
            http_meta_path=str(tmp_path / "http.json"),
        )
    assert len(calls) == 2
    assert excinfo.value.error_code == "FETCH_FAILED"
    assert "scrapling 不可用" in str(excinfo.value)


@pytest.mark.parametrize(
    ("reason", "detail", "expected"),
    [
        ("policy", "主机不在允许列表: https://robots.example/page", "SSRF_BLOCKED"),
        ("robots", "robots.txt 禁止抓取: https://example.com/page", "ROBOTS_BLOCKED"),
    ],
)
def test_http_block_classification_uses_structured_reason(tmp_path, monkeypatch, reason, detail, expected):
    class _Blocked(Exception):
        def __init__(self, message, *, reason="policy"):
            super().__init__(message)
            self.reason = reason

    class _FakeEngine:
        BlockedURLError = _Blocked

        class HTTPNotModified(Exception):
            pass

        class HTTPXUnavailable(Exception):
            pass

        @staticmethod
        def fetch_url(*_args, **_kwargs):
            raise _Blocked(detail, reason=reason)

    monkeypatch.setattr(pipeline, "_engine", lambda: _FakeEngine)
    with pytest.raises(pipeline.PipelineError) as excinfo:
        pipeline._http_via(
            "python",
            "https://robots.example/page",
            str(tmp_path / "out.html"),
            str(tmp_path / "effective.txt"),
            str(tmp_path / "http.json"),
            timeout=5,
            max_attempts=1,
            accept_html=False,
            conditional={},
            cancel_event=None,
            deadline=None,
            robots_checker=None,
        )
    assert excinfo.value.error_code == expected
    assert detail in str(excinfo.value)


def test_posix_process_tree_escalates_to_sigkill_on_group_timeout(monkeypatch):
    events = []

    class _FakeProc:
        pid = 424244
        killed = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            if not self.killed:
                raise pipeline.subprocess.TimeoutExpired("fake-browser", timeout)
            events.append(("reaped", self.pid))
            return 0

        def kill(self):
            events.append(("proc.kill", self.pid))
            self.killed = True

    def fake_killpg(pgid, sig):
        events.append(("killpg", pgid, sig))

    monkeypatch.setattr(pipeline.os, "name", "posix")
    monkeypatch.setattr(pipeline.os, "getpgid", lambda pid: 5500, raising=False)
    monkeypatch.setattr(pipeline.os, "killpg", fake_killpg, raising=False)
    # 测试可在 Windows 上模拟 POSIX 清理分支；SIGKILL 仅在 POSIX 上真实存在。
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    pipeline._terminate_process_tree(_FakeProc())

    term = ("killpg", 5500, signal.SIGTERM)
    kill = ("killpg", 5500, signal.SIGKILL)
    fallback = ("proc.kill", 424244)
    assert events.index(term) < events.index(kill) < events.index(fallback) < events.index(("reaped", 424244))


def test_browser_nonzero_exit_still_terminates_process_tree(tmp_path, monkeypatch):
    out, effective, *_ = _paths(tmp_path)
    terminated: list[int] = []

    class _FakeProc:
        pid = 424246

        def poll(self):
            return 1

    monkeypatch.setattr(pipeline, "_terminate_process_tree", lambda proc: terminated.append(proc.pid))
    monkeypatch.setattr(
        pipeline,
        "subprocess",
        types.SimpleNamespace(Popen=lambda *a, **k: _FakeProc(), CREATE_NEW_PROCESS_GROUP=0),
    )
    rc, _detail = pipeline._browser_once(
        "fetch",
        "https://example.invalid/",
        str(out),
        str(effective),
        timeout=5,
        cancel_event=None,
        deadline=None,
    )
    assert rc == 1
    assert terminated == [424246]
    assert not out.exists() and not effective.exists()


def test_posix_process_tree_kills_remaining_group_after_leader_exit(monkeypatch):
    events: list[tuple[int, int]] = []

    class _ExitedProc:
        pid = 424247
        _smart3w_pgid = 424247

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def fake_killpg(pgid, sig):
        events.append((pgid, sig))
        if sig == 0:
            raise ProcessLookupError

    monkeypatch.setattr(pipeline.os, "name", "posix")
    monkeypatch.setattr(pipeline.os, "killpg", fake_killpg, raising=False)
    pipeline._terminate_process_tree(_ExitedProc())
    assert (424247, signal.SIGTERM) in events
    assert events[0] == (424247, signal.SIGTERM)


def test_windows_job_object_kills_orphaned_grandchild_after_leader_exit(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows Job Object 专项测试")
    import ctypes
    import subprocess as real_subprocess
    from ctypes import wintypes

    def _alive(pid: int) -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = wintypes.DWORD()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259

    pid_file = tmp_path / "grandchild.pid"
    leader_code = (
        "import pathlib, subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)\n"
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid), encoding='utf-8')\n"
    )
    proc = real_subprocess.Popen(
        [sys.executable, "-c", leader_code, str(pid_file)],
        stdout=real_subprocess.DEVNULL,
        stderr=real_subprocess.DEVNULL,
        creationflags=getattr(real_subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    job = pipeline._attach_windows_job(proc)
    assert job is not None
    proc._smart3w_job_handle = job
    grandchild = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not pid_file.exists():
            time.sleep(0.05)
        assert pid_file.exists()
        grandchild = int(pid_file.read_text(encoding="utf-8").strip())
        proc.wait(timeout=10)
        assert _alive(grandchild), "组长退出后孙进程应仍在运行（复现孤儿场景）"
        pipeline._terminate_process_tree(proc)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _alive(grandchild):
            time.sleep(0.05)
        assert not _alive(grandchild)
    finally:
        if grandchild is not None and _alive(grandchild):
            real_subprocess.run(["taskkill", "/F", "/PID", str(grandchild)], capture_output=True, timeout=5)
        if proc.poll() is None:
            proc.kill()
