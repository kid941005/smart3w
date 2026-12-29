"""回归测试：Scrapling 包装器的同步 Playwright 守卫与 URL 策略。"""

import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import scrapling_extract as se  # noqa: E402


class _Route:
    def __init__(self):
        self.continued = 0
        self.aborted = []

    def continue_(self):
        self.continued += 1

    def abort(self, reason):
        self.aborted.append(reason)


def test_request_guard_is_sync_and_decides_immediately(monkeypatch):
    policy_calls = []

    def fake_policy(url):
        policy_calls.append(url)
        return "blocked private address" if "127.0.0.1" in url else None

    monkeypatch.setattr(se, "url_policy_error", fake_policy)
    request_guard, websocket_guard = se._make_guards()
    assert not inspect.iscoroutinefunction(request_guard)
    assert not inspect.iscoroutinefunction(websocket_guard)

    first = _Route()
    request_guard(first, SimpleNamespace(url="https://example.com/a.js"))
    assert first.continued == 1 and not first.aborted
    second = _Route()
    request_guard(second, SimpleNamespace(url="https://example.com/b.js"))
    assert second.continued == 1 and not second.aborted
    # 同一 origin 只做一次 DNS/策略解析，形状校验仍逐 URL 执行
    assert policy_calls == ["https://example.com/a.js"]

    blocked = _Route()
    request_guard(blocked, SimpleNamespace(url="http://127.0.0.1/admin"))
    assert blocked.continued == 0
    assert blocked.aborted == ["blockedbyclient"]

    data = _Route()
    request_guard(data, SimpleNamespace(url="data:image/png;base64,AAAA"))
    assert data.continued == 1 and not data.aborted
    assert len(policy_calls) == 2


def test_request_guard_rechecks_shape_even_for_cached_origin(monkeypatch):
    shape_calls = []

    def fake_shape(url):
        shape_calls.append(url)
        return "URL 过长" if "too-long" in url else None

    monkeypatch.setattr(se, "url_policy_error", lambda url: None)
    monkeypatch.setattr(se, "url_shape_error", fake_shape)
    guard, _ = se._make_guards()
    ok = _Route()
    guard(ok, SimpleNamespace(url="https://example.com/a.js"))
    bad = _Route()
    guard(bad, SimpleNamespace(url="https://example.com/a.js?too-long"))
    assert ok.continued == 1 and not ok.aborted
    assert bad.continued == 0 and bad.aborted == ["blockedbyclient"]
    assert len(shape_calls) == 2


def test_request_guard_fails_closed_when_policy_raises(monkeypatch):
    def broken(url):
        raise RuntimeError("dns failure")

    monkeypatch.setattr(se, "url_policy_error", broken)
    guard, _ = se._make_guards()
    route = _Route()
    guard(route, SimpleNamespace(url="https://example.com/"))
    assert route.continued == 0 and route.aborted == ["blockedbyclient"]


def test_websocket_guard_maps_wss_and_enforces_policy(monkeypatch):
    checked = []
    closed = []
    connected = []

    def fake_policy(url):
        checked.append(url)
        return "blocked host" if "blocked.example" in url else None

    monkeypatch.setattr(se, "url_policy_error", fake_policy)
    monkeypatch.setattr(
        se,
        "_schedule_websocket_close",
        lambda ws, code, reason: closed.append((code, reason)),
    )
    _, guard = se._make_guards()
    allowed = SimpleNamespace(url="wss://example.com/socket", connect_to_server=lambda: connected.append("ok"))
    guard(allowed)
    assert checked == ["https://example.com/socket"]
    assert connected == ["ok"] and not closed

    blocked = SimpleNamespace(url="wss://blocked.example/socket", connect_to_server=lambda: connected.append("bad"))
    guard(blocked)
    assert checked[-1] == "https://blocked.example/socket"
    assert connected == ["ok"]
    assert closed == [(1008, "blocked by smart3w url policy")]


def test_schedule_websocket_close_delegates_to_underlying_loop():
    events = []

    class Impl:
        def close(self, code, reason):
            async def closer():
                events.append((code, reason))

            coro = closer()
            self.coro = coro
            return coro

    class Loop:
        def is_closed(self):
            return False

        def create_task(self, coro):
            events.append("scheduled")
            coro.close()

    impl = Impl()
    impl._loop = Loop()
    ws = SimpleNamespace(_impl_obj=impl, close=lambda **kw: events.append("sync-close"))
    se._schedule_websocket_close(ws, 1008, "blocked")
    assert events == ["scheduled"]

    fallback = []
    plain = SimpleNamespace(close=lambda code, reason: fallback.append((code, reason)))
    se._schedule_websocket_close(plain, 1008, "blocked")
    assert fallback == [(1008, "blocked")]


def test_missing_scrapling_dependency_is_generic_failure_not_policy_rejection(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(se, "url_policy_error", lambda url: None)
    monkeypatch.setitem(sys.modules, "scrapling", None)
    rc = se.main(["fetch", "https://example.com/article", str(tmp_path / "article.html")])
    assert rc == 1
    assert "scrapling 不可用" in capsys.readouterr().err
    assert not (tmp_path / "article.html").exists()


def test_first_hop_policy_rejection_keeps_exit_code_two(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(se, "url_policy_error", lambda url: "blocked private address")
    rc = se.main(["fetch", "http://127.0.0.1/admin", str(tmp_path / "article.html")])
    assert rc == 2
    assert "未通过策略校验" in capsys.readouterr().err


def _install_fake_scrapling(monkeypatch, fetch):
    import types

    scrapling = types.ModuleType("scrapling")
    core = types.ModuleType("scrapling.core")
    shell = types.ModuleType("scrapling.core.shell")
    fetchers = types.ModuleType("scrapling.fetchers")

    class Convertor:
        @staticmethod
        def write_content_to_file(response, path):
            Path(path).write_text("rendered", encoding="utf-8")

    class DynamicFetcher:
        @staticmethod
        def fetch(url, **kwargs):
            return fetch(url, kwargs)

    class StealthyFetcher:
        @staticmethod
        def fetch(url, **kwargs):
            return fetch(url, kwargs)

    shell.Convertor = Convertor
    fetchers.DynamicFetcher = DynamicFetcher
    fetchers.StealthyFetcher = StealthyFetcher
    scrapling.core = core
    core.shell = shell
    monkeypatch.setitem(sys.modules, "scrapling", scrapling)
    monkeypatch.setitem(sys.modules, "scrapling.core", core)
    monkeypatch.setitem(sys.modules, "scrapling.core.shell", shell)
    monkeypatch.setitem(sys.modules, "scrapling.fetchers", fetchers)


def test_main_routes_browser_through_policy_proxy_with_context_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(se, "url_policy_error", lambda url: None)
    captured = {}

    class _Context:
        def __init__(self):
            self.routes = []
            self.ws_routes = []

        def route(self, pattern, handler):
            self.routes.append((pattern, handler))

        def route_web_socket(self, pattern, handler):
            self.ws_routes.append((pattern, handler))

    class _Page:
        def __init__(self):
            self.context = _Context()
            self.routes = []

        def route(self, pattern, handler):
            self.routes.append((pattern, handler))

    page = _Page()

    def fetch(url, kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        kwargs["page_setup"](page)
        return SimpleNamespace(url="https://example.com/final")

    _install_fake_scrapling(monkeypatch, fetch)
    output = tmp_path / "out.html"
    effective = tmp_path / "effective.txt"
    rc = se.main(["fetch", "https://example.com/article", str(output), "--effective-url", str(effective)])
    assert rc == 0
    assert output.read_text(encoding="utf-8") == "rendered"
    assert effective.read_text(encoding="utf-8").strip() == "https://example.com/final"
    kwargs = captured["kwargs"]
    assert kwargs["additional_args"] == {"service_workers": "block"}
    assert kwargs["proxy"]["server"].startswith("http://127.0.0.1:")
    assert kwargs["proxy"]["server"] != "http://127.0.0.1:0"
    # 路由挂在 context 上，弹窗/新页面同样被守卫；不在单个 page 上重复挂载。
    assert page.routes == []
    assert [p for p, _ in page.context.routes] == ["**/*"]
    assert [p for p, _ in page.context.ws_routes] == ["**/*"]


def test_main_reports_proxy_policy_denial_as_exit_code_two(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(se, "url_policy_error", lambda url: None)

    class _DeniedProxy:
        def __init__(self, **kwargs):
            self.url = "http://127.0.0.1:9"
            self.denied = []

        def __enter__(self):
            self.denied.append("rebind.test: 解析到内网地址")
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(se, "BrowserPolicyProxy", _DeniedProxy)

    def fetch(url, kwargs):
        raise RuntimeError("net::ERR_TUNNEL_CONNECTION_FAILED")

    _install_fake_scrapling(monkeypatch, fetch)
    rc = se.main(["fetch", "https://example.com/article", str(tmp_path / "out.html")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "请求被安全策略拒绝" in err
    assert not (tmp_path / "out.html").exists()
