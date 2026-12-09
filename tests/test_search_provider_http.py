"""provider HTTP 客户端约束：不跟随重定向，避免鉴权头被转发到其他主机（P2-3）。"""

import json
import sys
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
