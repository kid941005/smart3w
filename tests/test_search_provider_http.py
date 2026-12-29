"""provider HTTP 客户端约束：不跟随重定向，避免鉴权头被转发到其他主机（P2-3）。"""

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_search_providers as sp  # noqa: E402


class _Response:
    def __init__(self, status, payload=b"{}"):
        self.status_code = status
        self._payload = payload

    def iter_bytes(self):
        yield self._payload


class _Stream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, *exc_info):
        return False


def _install_client(monkeypatch, captured, response):
    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def stream(self, *args, **kwargs):
            return _Stream(response)

    monkeypatch.setattr(sp.httpx, "Client", FakeClient)


def test_request_json_does_not_follow_redirects(monkeypatch):
    captured = {}
    _install_client(monkeypatch, captured, _Response(302))
    with pytest.raises(sp.ProviderError) as excinfo:
        sp._request_json("GET", "https://api.example.com/search")
    assert excinfo.value.status == 302
    assert excinfo.value.retryable is False
    assert captured["follow_redirects"] is False


def test_request_json_returns_payload_for_success(monkeypatch):
    captured = {}
    _install_client(monkeypatch, captured, _Response(200, json.dumps({"results": []}).encode()))
    status, payload = sp._request_json("POST", "https://api.example.com/search", json_body={"q": "x"})
    assert status == 200
    assert payload == {"results": []}
    assert captured["follow_redirects"] is False


class _PoolResponse:
    def __init__(self, on_enter=None):
        self.status_code = 200
        self.headers = {}
        self._on_enter = on_enter

    def iter_bytes(self):
        yield b"{}"


class _PoolStream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        if self._response._on_enter is not None:
            self._response._on_enter()
        return self._response

    def __exit__(self, *exc_info):
        return False


def _install_pool_client(monkeypatch, *, on_enter=None, close_error=None):
    records = {"instances": [], "streams": [], "closed": []}
    lock = threading.Lock()

    class PoolClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            self._lock = threading.Lock()
            with lock:
                records["instances"].append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            self.close()
            return False

        def stream(self, method, url, **kwargs):
            with lock:
                records["streams"].append({"client": self, "method": method, "url": url, **kwargs})
            if self.closed:
                raise AssertionError("reused a closed provider HTTP client")
            return _PoolStream(_PoolResponse(on_enter=on_enter))

        def close(self):
            if close_error is not None:
                raise close_error
            with self._lock:
                already_closed = self.closed
                self.closed = True
            if not already_closed:
                with lock:
                    records["closed"].append(self)

    monkeypatch.setattr(sp.httpx, "Client", PoolClient)
    return records


@pytest.fixture(autouse=True)
def _clean_provider_client_pool():
    sp.close_provider_clients()
    yield
    sp.close_provider_clients()


def test_provider_client_is_reused_with_per_request_timeout(monkeypatch):
    # 本机可能配置 HTTP(S)_PROXY；该用例验证显式直连的客户端参数，需隔离宿主代理环境。
    for name in (
        "SMART3W_PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    records = _install_pool_client(monkeypatch)
    headers = {"Authorization": "Bearer key-one", "Content-Type": "application/json"}
    status, _ = sp._request_text(
        "POST", "https://api.example.com/search", headers=headers, json_body={"q": "a"}, timeout=5
    )
    assert status == 200
    with sp.provider_search_deadline(time.monotonic() + 0.25):
        status, _ = sp._request_text(
            "POST", "https://api.example.com/search", headers=headers, json_body={"q": "b"}, timeout=20
        )
    assert status == 200
    assert len(records["instances"]) == 1
    client = records["instances"][0]
    assert client.kwargs["timeout"] == 5
    assert client.kwargs["follow_redirects"] is False
    assert client.kwargs["trust_env"] is False
    assert client.kwargs["proxy"] is None
    assert records["streams"][0]["timeout"] == 5
    assert 0 < records["streams"][1]["timeout"] <= 0.25 + 1e-9
    assert records["streams"][0]["headers"] == headers
    assert records["streams"][1]["json"] == {"q": "b"}
    assert records["closed"] == []


def test_provider_clients_isolated_by_origin_and_auth_headers(monkeypatch):
    records = _install_pool_client(monkeypatch)
    auth_a = {"Authorization": "Bearer key-a"}
    auth_b = {"Authorization": "Bearer key-b"}
    sp._request_text("GET", "https://api.example.com/search", headers=auth_a)
    sp._request_text("GET", "https://api.example.com/search", headers=auth_a)
    sp._request_text("GET", "https://other.example.com/search", headers=auth_a)
    sp._request_text("GET", "https://api.example.com/search", headers=auth_b)
    sp._request_text("GET", "https://api.example.com/search", headers={"authorization": "Bearer key-a"})
    instances = records["instances"]
    assert len(instances) == 3
    assert [call["client"] for call in records["streams"]] == [
        instances[0],
        instances[0],
        instances[1],
        instances[2],
        instances[0],
    ]
    assert all(
        call["url"] in ("https://api.example.com/search", "https://other.example.com/search")
        for call in records["streams"]
    )


def test_provider_client_isolated_by_proxy(monkeypatch):
    records = _install_pool_client(monkeypatch)
    headers = {"Authorization": "Bearer key-a"}
    with sp._provider_client("https://api.example.com/search", None, headers, 2.0) as direct:
        pass
    with sp._provider_client("https://api.example.com/search", "http://127.0.0.1:8080", headers, 2.0) as proxied:
        assert proxied is not direct
    assert records["instances"][0].kwargs["proxy"] is None
    assert records["instances"][1].kwargs["proxy"] == "http://127.0.0.1:8080"
    with sp._provider_client("https://api.example.com/search", "http://127.0.0.1:8080", headers, 9.0) as again:
        assert again is proxied


def test_close_provider_clients_closes_idle_clients_and_recreates(monkeypatch):
    records = _install_pool_client(monkeypatch)
    sp._request_text("GET", "https://api.example.com/search", timeout=3)
    first = records["instances"][0]
    assert records["closed"] == []
    sp.close_provider_clients()
    assert first.closed is True
    assert records["closed"] == [first]
    sp.close_provider_clients()
    assert records["closed"] == [first]
    sp._request_text("GET", "https://api.example.com/search", timeout=3)
    assert len(records["instances"]) == 2
    assert records["streams"][-1]["client"] is records["instances"][1]
    assert records["instances"][1].closed is False


def test_close_provider_clients_ignores_close_errors(monkeypatch):
    records = _install_pool_client(monkeypatch, close_error=RuntimeError("close boom"))
    sp._request_text("GET", "https://api.example.com/search", timeout=3)
    sp.close_provider_clients()
    sp._request_text("GET", "https://api.example.com/search", timeout=3)
    assert len(records["instances"]) == 2


def test_close_provider_clients_defers_closing_in_flight_client(monkeypatch):
    closed_during_request = []
    records = None

    def close_while_streaming():
        client = records["instances"][0]
        sp.close_provider_clients()
        closed_during_request.append(client.closed)

    records = _install_pool_client(monkeypatch, on_enter=close_while_streaming)
    status, _ = sp._request_text("GET", "https://api.example.com/search", timeout=3)
    assert status == 200
    assert closed_during_request == [False]
    first = records["instances"][0]
    assert first.closed is True
    assert records["closed"] == [first]
    sp._request_text("GET", "https://api.example.com/search", timeout=3)
    assert len(records["instances"]) == 2
    assert records["streams"][-1]["client"] is records["instances"][1]


def test_lru_eviction_is_bounded_and_defers_closing_in_use_client(monkeypatch):
    records = _install_pool_client(monkeypatch)
    monkeypatch.setattr(sp, "_PROVIDER_CLIENT_CACHE_MAX", 2)
    headers = {"Authorization": "Bearer key"}
    with sp._provider_client("https://a.example.com/search", None, headers, 1.0) as first:
        with sp._provider_client("https://b.example.com/search", None, headers, 1.0) as second:
            with sp._provider_client("https://c.example.com/search", None, headers, 1.0) as third:
                assert len(sp._PROVIDER_CLIENTS) == 2
                assert first.closed is False
                assert second.closed is False
                assert third.closed is False
            assert second.closed is False
    assert first.closed is True
    sp.close_provider_clients()
    assert second.closed is True
    assert third.closed is True
    assert records["closed"] == [first, second, third]


def test_provider_client_pool_reuses_one_client_across_threads(monkeypatch):
    records = _install_pool_client(monkeypatch)
    workers = 8
    iterations = 10
    barrier = threading.Barrier(workers)

    def worker():
        barrier.wait(timeout=5)
        for step in range(iterations):
            status, _ = sp._request_text(
                "POST",
                "https://api.example.com/search",
                headers={"Authorization": "Bearer shared"},
                json_body={"q": step},
            )
            assert status == 200

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker) for _ in range(workers)]
        for future in futures:
            future.result()
    assert len(records["instances"]) == 1
    assert len(records["streams"]) == workers * iterations
    assert records["closed"] == []


def test_provider_client_pool_survives_concurrent_close_and_concurrent_requests(monkeypatch):
    records = _install_pool_client(monkeypatch)
    workers = 9
    iterations = 12
    barrier = threading.Barrier(workers)

    def worker(index):
        barrier.wait(timeout=5)
        for step in range(iterations):
            status, _ = sp._request_text(
                "POST",
                "https://api.example.com/search",
                headers={"Authorization": "Bearer shared"},
                json_body={"q": step},
            )
            assert status == 200
            if index % 3 == 0 and step % 3 == 0:
                sp.close_provider_clients()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, index) for index in range(workers)]
        for future in futures:
            future.result()
    sp.close_provider_clients()
    assert len(records["streams"]) == workers * iterations
    assert records["instances"]
    assert all(client.closed for client in records["instances"])
    assert records["closed"] == records["instances"]


def test_non_absolute_provider_url_uses_one_shot_client(monkeypatch):
    records = _install_pool_client(monkeypatch)
    sp._request_text("GET", "/relative/path", timeout=3)
    sp._request_text("GET", "/relative/path", timeout=3)
    assert len(records["instances"]) == 2
    assert records["closed"] == records["instances"]
    assert sp._PROVIDER_CLIENTS == {}
