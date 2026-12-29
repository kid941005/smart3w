"""租户隔离测试（P0-2）：后台任务与浏览器 profile 按 owner 隔离。"""

import asyncio
import json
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
    detail = srv.smart3w_job(job_a["job_id"])
    auth.reset_owner(token)
    assert listed["count"] == 1
    assert listed["jobs"][0]["job_id"] == job_a["job_id"]
    # 对外快照不暴露 owner，但任务仍按持久化的 owner 隔离。
    assert "owner" not in listed["jobs"][0]
    assert detail["success"] is True
    assert "owner" not in detail

    token = auth.set_owner("owner-b")
    other = srv.smart3w_job(job_a["job_id"])
    auth.reset_owner(token)
    assert other["success"] is False
    assert other["error_code"] == "JOB_NOT_FOUND"
    assert "owner" not in other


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


def test_job_capacity_is_per_owner_and_evicts_only_own_finished(isolated_jobs, monkeypatch):
    """P2-5：一个 owner 的任务配额与淘汰不会挤占其他 owner。"""
    monkeypatch.setattr(srv, "JOB_MAX_KEEP", 2)
    monkeypatch.setattr(srv, "JOB_MAX_TOTAL", 10)

    token = auth.set_owner("owner-a")
    try:
        a1 = srv._new_job()
        a1["status"] = "completed"
        a2 = srv._new_job()
        a2["status"] = "running"
        # owner-a 达到 2 条且已完成任务可淘汰时，只淘汰自己的 a1。
        a3 = srv._new_job()
    finally:
        auth.reset_owner(token)
    assert a1["job_id"] not in srv.JOBS
    assert a2["job_id"] in srv.JOBS and a3["job_id"] in srv.JOBS

    token = auth.set_owner("owner-b")
    try:
        b1 = srv._new_job()
        b2 = srv._new_job()
    finally:
        auth.reset_owner(token)
    # owner-a 的满额不会让 owner-b 误淘汰 owner-a 的任务。
    assert {a2["job_id"], a3["job_id"], b1["job_id"], b2["job_id"]} <= set(srv.JOBS)

    # owner-b 自己的配额满且没有已完成任务时只拒绝 owner-b，不影响 owner-a 已有任务。
    token = auth.set_owner("owner-b")
    try:
        with pytest.raises(srv.JobLimitError):
            srv._new_job()
    finally:
        auth.reset_owner(token)
    assert {a2["job_id"], a3["job_id"], b1["job_id"], b2["job_id"]} <= set(srv.JOBS)


def test_job_global_total_cap_evicts_finished_across_owners(isolated_jobs, monkeypatch):
    """P2-5：全局硬上限只淘汰已完成任务，全部活跃时拒绝新任务。"""
    monkeypatch.setattr(srv, "JOB_MAX_KEEP", 10)
    monkeypatch.setattr(srv, "JOB_MAX_TOTAL", 3)

    token = auth.set_owner("owner-a")
    try:
        first = srv._new_job()
        first["status"] = "completed"
        active_a = srv._new_job()
        active_a["status"] = "running"
    finally:
        auth.reset_owner(token)
    token = auth.set_owner("owner-b")
    try:
        active_b = srv._new_job()
        active_b["status"] = "running"
        # 总量达到 3，新任务触发淘汰最早的已完成任务 first。
        third = srv._new_job()
    finally:
        auth.reset_owner(token)
    assert first["job_id"] not in srv.JOBS
    assert {active_a["job_id"], active_b["job_id"], third["job_id"]} <= set(srv.JOBS)

    token = auth.set_owner("owner-c")
    try:
        with pytest.raises(srv.JobLimitError):
            srv._new_job()
    finally:
        auth.reset_owner(token)
    assert len(srv.JOBS) == 3


def test_load_jobs_keeps_per_owner_quota_and_global_cap(isolated_jobs, monkeypatch):
    """P2-5：启动加载按 owner 保留最近任务，而不是只截断全局尾部。"""
    monkeypatch.setattr(srv, "JOB_MAX_KEEP", 2)
    monkeypatch.setattr(srv, "JOB_MAX_TOTAL", 3)
    now = 1000.0
    items = []
    for index, owner in enumerate(["owner-a", "owner-a", "owner-a", "owner-b", "owner-b"]):
        items.append(
            {
                "job_id": f"job-{owner}-{index}",
                "owner": owner,
                "status": "completed",
                "created_at": now + index,
            }
        )
    srv.JOB_STATE_PATH.write_text(json.dumps({"version": 1, "jobs": items}), encoding="utf-8")
    srv._load_jobs()
    # 从新到旧保留：owner-b 2 条，owner-a 最新 1 条（达到全局上限 3）。
    assert set(srv.JOBS) == {"job-owner-b-3", "job-owner-b-4", "job-owner-a-2"}
