"""请求级预算与并发闸门测试（P0-3 / P1-1）。"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server as srv  # noqa: E402
from smart3w_budget import ByteBudget, request_deadline, reset_deadline, set_deadline  # noqa: E402


def test_byte_budget_reserves_and_reports_exhaustion():
    budget = ByteBudget(10)
    assert budget.reserve(6) is True
    assert budget.used == 6
    assert budget.remaining == 4
    assert budget.reserve(5) is False
    assert budget.exhausted is True
    budget.release(6)
    assert budget.used == 0


def test_request_deadline_default_and_explicit():
    assert 0 < request_deadline(5) - time.monotonic() <= 5
    token = set_deadline(1)
    try:
        assert request_deadline(5) <= time.monotonic() + 1.01
    finally:
        reset_deadline(token)
    assert request_deadline(5) > time.monotonic() + 4


def test_fetch_subprocess_timeout_respects_deadline():
    assert srv._fetch_subprocess_timeout(30, "get") >= 10
    assert srv._fetch_subprocess_timeout(30, "get", deadline=time.monotonic() - 1) == 0
    remaining = srv._fetch_subprocess_timeout(30, "get", deadline=time.monotonic() + 5)
    assert 1 <= remaining <= 5


def test_run_fetch_file_fails_fast_when_budget_exhausted():
    with pytest.raises(srv.FetchTimeoutError, match="预算"):
        srv._run_fetch_file(
            "https://example.com/", "get", True, 10, 0, 0, deadline=time.monotonic() - 1
        )


def test_fetch_process_env_does_not_leak_auth_tokens(monkeypatch):
    monkeypatch.setenv("SMART3W_AUTH_TOKEN", "token-should-not-leak-0001")
    monkeypatch.setenv("SMART3W_AUTH_TOKENS", "token-should-not-leak-0002")
    env = srv._fetch_process_env(respect_robots=True)
    assert "SMART3W_AUTH_TOKEN" not in env
    assert "SMART3W_AUTH_TOKENS" not in env
    assert env["SMART3W_RESPECT_ROBOTS"] == "1"
    assert env["SMART3W_PYTHON"]
