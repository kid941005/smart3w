"""租户隔离测试（P0-2）：后台任务与浏览器 profile 按 owner 隔离。"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mcp_server as srv  # noqa: E402
import smart3w_auth as auth  # noqa: E402


@pytest.fixture
def isolated_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "JOB_STATE_PATH", tmp_path / "jobs.json")
    with srv.JOBS_LOCK:
        srv.JOBS.clear()
    yield
    with srv.JOBS_LOCK:
        srv.JOBS.clear()


def test_jobs_are_scoped_to_owner(isolated_jobs):
    token = auth.set_owner("owner-a")
    job_a = srv._new_job()
    auth.reset_owner(token)

    token = auth.set_owner("owner-b")
    srv._new_job()
    auth.reset_owner(token)

    token = auth.set_owner("owner-a")
    listed = srv.smart3w_job()
    auth.reset_owner(token)
    assert listed["count"] == 1
    assert listed["jobs"][0]["job_id"] == job_a["job_id"]
    assert listed["jobs"][0]["owner"] == "owner-a"

    token = auth.set_owner("owner-b")
    other = srv.smart3w_job(job_a["job_id"])
    auth.reset_owner(token)
    assert other["success"] is False
    assert other["error_code"] == "JOB_NOT_FOUND"


def test_foreign_job_cannot_be_cancelled_or_read(isolated_jobs):
    token = auth.set_owner("owner-a")
    job = srv._new_job()
    auth.reset_owner(token)

    token = auth.set_owner("owner-b")
    result = srv.smart3w_job(job["job_id"], cancel=True)
    auth.reset_owner(token)
    assert result["success"] is False
    assert result["error_code"] == "JOB_NOT_FOUND"
    assert job["cancel_requested"] is False
    assert job["status"] == "queued"


def test_interact_profile_is_namespaced_per_owner(monkeypatch):
    captured = {}
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: None)
    monkeypatch.setattr(srv.ROBOTS_CHECKER, "allows", lambda url: True)

    def fake_run(url, actions=None, **kwargs):
        captured.update(kwargs)
        return {"success": True, "profile": kwargs.get("profile", "")}

    monkeypatch.setattr(srv, "run_interaction", fake_run)
    token = auth.set_owner("abcd1234abcd")
    try:
        result = asyncio.run(srv.smart3w_interact("https://example.com/", profile="site"))
    finally:
        auth.reset_owner(token)
    assert captured["profile"] == "abcd1234abcd-site"
    assert result["profile"] == "site"


def test_local_owner_keeps_plain_profile_name(monkeypatch):
    captured = {}
    monkeypatch.setattr(srv, "_validate_http_url", lambda url: None)
    monkeypatch.setattr(srv.ROBOTS_CHECKER, "allows", lambda url: True)
    monkeypatch.setattr(
        srv,
        "run_interaction",
        lambda url, actions=None, **kwargs: captured.update(kwargs) or {"success": True},
    )
    asyncio.run(srv.smart3w_interact("https://example.com/", profile="site"))
    assert captured["profile"] == "site"
