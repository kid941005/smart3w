"""P3 后台任务状态修复测试：owner 不外泄、损坏状态文件健壮加载、目录 fsync。"""

import json
import logging
import os

import pytest

import mcp_server
import smart3w_auth as auth
import smart3w_fetch_cache as fc


@pytest.fixture
def isolated_jobs(tmp_path, monkeypatch):
    state_path = tmp_path / "jobs.json"
    monkeypatch.setattr(mcp_server, "JOB_STATE_PATH", state_path)
    with mcp_server.JOBS_LOCK:
        saved = dict(mcp_server.JOBS)
        mcp_server.JOBS.clear()
    yield state_path
    with mcp_server.JOBS_LOCK:
        mcp_server.JOBS.clear()
        mcp_server.JOBS.update(saved)


def _write_state(path, payload):
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_job_views_hide_owner_but_persisted_state_keeps_it(isolated_jobs):
    token = auth.set_owner("owner-a")
    try:
        job = mcp_server._new_job()
    finally:
        auth.reset_owner(token)

    persisted = json.loads(isolated_jobs.read_text(encoding="utf-8"))
    assert persisted["version"] == mcp_server.JOBS_STATE_VERSION == 1
    assert persisted["jobs"][0]["job_id"] == job["job_id"]
    assert persisted["jobs"][0]["owner"] == "owner-a"

    token = auth.set_owner("owner-a")
    try:
        listed = mcp_server.smart3w_job()
        detail = mcp_server.smart3w_job(job["job_id"])
    finally:
        auth.reset_owner(token)
    assert listed["count"] == 1
    assert listed["jobs"][0]["job_id"] == job["job_id"]
    assert "owner" not in listed["jobs"][0]
    assert detail["success"] is True
    assert detail["job_id"] == job["job_id"]
    assert "owner" not in detail

    token = auth.set_owner("owner-b")
    try:
        foreign_list = mcp_server.smart3w_job()
        foreign_detail = mcp_server.smart3w_job(job["job_id"])
    finally:
        auth.reset_owner(token)
    assert foreign_list["count"] == 0
    assert foreign_detail["success"] is False
    assert foreign_detail["error_code"] == "JOB_NOT_FOUND"


def test_reloaded_jobs_keep_owner_and_foreign_isolation(isolated_jobs):
    _write_state(
        isolated_jobs,
        {
            "version": 1,
            "jobs": [
                {"job_id": "job-a", "owner": "owner-a", "status": "completed", "created_at": 1.0},
                {"job_id": "job-b", "owner": "owner-b", "status": "completed", "created_at": 2.0},
            ],
        },
    )
    mcp_server._load_jobs()

    assert set(mcp_server.JOBS) == {"job-a", "job-b"}
    assert mcp_server.JOBS["job-a"]["owner"] == "owner-a"
    persisted = json.loads(isolated_jobs.read_text(encoding="utf-8"))
    assert {item["job_id"]: item["owner"] for item in persisted["jobs"]} == {
        "job-a": "owner-a",
        "job-b": "owner-b",
    }

    token = auth.set_owner("owner-b")
    try:
        listed = mcp_server.smart3w_job()
        foreign = mcp_server.smart3w_job("job-a")
    finally:
        auth.reset_owner(token)
    assert [item["job_id"] for item in listed["jobs"]] == ["job-b"]
    assert "owner" not in listed["jobs"][0]
    assert foreign["error_code"] == "JOB_NOT_FOUND"


def test_load_jobs_skips_malformed_items_and_keeps_valid(isolated_jobs, monkeypatch):
    monkeypatch.setattr(mcp_server, "JOB_RESULT_MAX_BYTES", 256)
    long_error = "e" * (mcp_server.JOB_ERROR_MAX_LEN + 1)
    state = {
        "version": 1,
        "jobs": [
            "not-a-dict",
            {"job_id": "valid-1", "status": "completed", "created_at": 10.0, "result": {"ok": True}},
            {"job_id": "bad-created-str", "status": "completed", "created_at": "10.0"},
            {"job_id": "bad-created-bool", "status": "completed", "created_at": True},
            {"job_id": "bad-created-nan", "status": "completed", "created_at": float("nan")},
            {"job_id": "bad-created-inf", "status": "completed", "created_at": float("inf")},
            {"job_id": "bad-started", "status": "completed", "created_at": 1.0, "started_at": "soon"},
            {"job_id": "bad-finished", "status": "completed", "created_at": 1.0, "finished_at": False},
            {"job_id": "bad-status", "status": "weird", "created_at": 1.0},
            {"job_id": "", "status": "completed", "created_at": 1.0},
            {"job_id": "x" * 200, "status": "completed", "created_at": 1.0},
            {"job_id": "valid-1", "status": "completed", "created_at": 99.0},
            {"job_id": "bad-cancel", "status": "completed", "created_at": 1.0, "cancel_requested": "yes"},
            {"job_id": "bad-owner", "status": "completed", "created_at": 1.0, "owner": 123},
            {"job_id": "bad-error", "status": "failed", "created_at": 1.0, "error": {"msg": "x"}},
            {"job_id": "bad-error-long", "status": "failed", "created_at": 1.0, "error": long_error},
            {
                "job_id": "valid-2",
                "status": "queued",
                "created_at": 5.0,
                "owner": "  owner-b  ",
                "result": {"content": "x" * 1000},
            },
            {"job_id": "valid-3", "status": "completed", "created_at": 7.0, "result": {"bad": float("nan")}},
            {"job_id": "valid-4", "status": "completed", "created_at": 8.0, "owner": ""},
        ],
    }
    _write_state(isolated_jobs, state)
    mcp_server._load_jobs()

    assert set(mcp_server.JOBS) == {"valid-1", "valid-2", "valid-3", "valid-4"}
    assert "bad-created-str" not in mcp_server.JOBS
    assert mcp_server.JOBS["valid-1"]["created_at"] == 10.0
    assert mcp_server.JOBS["valid-1"]["result"] == {"ok": True}
    assert mcp_server.JOBS["valid-1"]["owner"] == auth.OWNER_LOCAL
    assert mcp_server.JOBS["valid-4"]["owner"] == auth.OWNER_LOCAL
    assert mcp_server.JOBS["valid-2"]["owner"] == "owner-b"
    assert mcp_server.JOBS["valid-2"]["status"] == "failed"
    assert "服务重启" in mcp_server.JOBS["valid-2"]["error"]
    assert mcp_server.JOBS["valid-2"]["result"]["result_truncated"] is True
    assert mcp_server.JOBS["valid-3"]["result"]["result_truncated"] is True


@pytest.mark.parametrize(
    "payload",
    [
        {"version": 2, "jobs": [{"job_id": "j", "status": "completed", "created_at": 1.0}]},
        {"version": True, "jobs": []},
        {"version": "1", "jobs": []},
        {"jobs": [{"job_id": "j", "status": "completed", "created_at": 1.0}]},
        {"version": 1, "jobs": {"job_id": "j"}},
        [{"job_id": "j", "status": "completed", "created_at": 1.0}],
        "not-json",
        "",
    ],
)
def test_load_jobs_ignores_unsupported_state_shapes(isolated_jobs, payload, caplog):
    _write_state(isolated_jobs, payload)
    original = isolated_jobs.read_bytes()
    with caplog.at_level(logging.WARNING, logger="smart3w"):
        mcp_server._load_jobs()
    assert mcp_server.JOBS == {}
    assert isolated_jobs.read_bytes() == original
    assert any("任务状态文件" in record.getMessage() for record in caplog.records)


def test_load_jobs_ignores_oversized_file_without_touching_it(isolated_jobs, monkeypatch, caplog):
    _write_state(
        isolated_jobs,
        {"version": 1, "jobs": [{"job_id": "big", "status": "completed", "created_at": 1.0}]},
    )
    original = isolated_jobs.read_bytes()
    monkeypatch.setattr(mcp_server, "JOB_STATE_MAX_BYTES", len(original) - 1)
    with caplog.at_level(logging.WARNING, logger="smart3w"):
        mcp_server._load_jobs()
    assert mcp_server.JOBS == {}
    assert isolated_jobs.read_bytes() == original
    assert any("任务状态文件过大" in record.getMessage() for record in caplog.records)


def test_load_jobs_warns_instead_of_crashing_on_validation_error(isolated_jobs, monkeypatch, caplog):
    _write_state(
        isolated_jobs,
        {"version": 1, "jobs": [{"job_id": "j1", "status": "completed", "created_at": 1.0}]},
    )

    def boom(_value):
        raise RuntimeError("bad timestamp helper")

    monkeypatch.setattr(mcp_server, "_job_timestamp", boom)
    with caplog.at_level(logging.WARNING, logger="smart3w"):
        mcp_server._load_jobs()
    assert mcp_server.JOBS == {}
    assert any("读取/校验失败" in record.getMessage() for record in caplog.records)


def test_load_jobs_warns_on_unreadable_directory_path(tmp_path, monkeypatch, caplog):
    state_dir = tmp_path / "jobs-dir"
    state_dir.mkdir()
    monkeypatch.setattr(mcp_server, "JOB_STATE_PATH", state_dir)
    with mcp_server.JOBS_LOCK:
        saved = dict(mcp_server.JOBS)
        mcp_server.JOBS.clear()
    try:
        with caplog.at_level(logging.WARNING, logger="smart3w"):
            mcp_server._load_jobs()
        assert mcp_server.JOBS == {}
        assert any("任务状态文件" in record.getMessage() for record in caplog.records)
    finally:
        with mcp_server.JOBS_LOCK:
            mcp_server.JOBS.clear()
            mcp_server.JOBS.update(saved)


def test_persist_creates_missing_parent_directory_and_caps_error(isolated_jobs, monkeypatch):
    nested = isolated_jobs.parent / "nested" / "state" / "jobs.json"
    monkeypatch.setattr(mcp_server, "JOB_STATE_PATH", nested)
    job = mcp_server._new_job()
    assert nested.exists()
    raw = json.loads(nested.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["jobs"][0]["job_id"] == job["job_id"]
    assert raw["jobs"][0]["owner"] == auth.OWNER_LOCAL

    with mcp_server.JOBS_LOCK:
        job["status"] = "failed"
        job["error"] = "e" * (mcp_server.JOB_ERROR_MAX_LEN + 100)
        mcp_server._persist_jobs_locked()
    raw = json.loads(nested.read_text(encoding="utf-8"))
    assert len(raw["jobs"][0]["error"]) == mcp_server.JOB_ERROR_MAX_LEN

    with mcp_server.JOBS_LOCK:
        mcp_server.JOBS.clear()
    mcp_server._load_jobs()
    assert job["job_id"] in mcp_server.JOBS
    assert len(mcp_server.JOBS[job["job_id"]]["error"]) == mcp_server.JOB_ERROR_MAX_LEN


class _OsProxy:
    """只替换指定模块的 os 引用，避免 monkeypatch 全局 os.name 影响 pathlib。"""

    def __init__(self, name):
        self._real = os
        self.name = name

    def __getattr__(self, attr):
        return getattr(self._real, attr)


def test_persist_jobs_fsyncs_parent_directory_after_replace(isolated_jobs, monkeypatch):
    events = []
    proxy = _OsProxy("posix")
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    real_replace = os.replace
    dir_fd = 987654
    parent = str(isolated_jobs.parent)

    def fake_open(path, flags, *args, **kwargs):
        if str(path) == parent and flags == os.O_RDONLY:
            events.append("open_dir")
            return dir_fd
        return real_open(path, flags, *args, **kwargs)

    def fake_fsync(fd):
        if fd == dir_fd:
            events.append("fsync_dir")
            return
        return real_fsync(fd)

    def fake_close(fd):
        if fd == dir_fd:
            events.append("close_dir")
            return
        return real_close(fd)

    def fake_replace(src, dst):
        events.append("replace")
        return real_replace(src, dst)

    proxy.open = fake_open
    proxy.fsync = fake_fsync
    proxy.close = fake_close
    proxy.replace = fake_replace
    monkeypatch.setattr(mcp_server, "os", proxy)
    monkeypatch.setattr(fc, "os", proxy)

    job = mcp_server._new_job()

    assert isolated_jobs.exists()
    assert job["job_id"] in mcp_server.JOBS
    assert events == ["replace", "open_dir", "fsync_dir", "close_dir"]


def test_persist_jobs_skips_directory_fsync_on_windows(isolated_jobs, monkeypatch):
    events = []
    proxy = _OsProxy("nt")
    real_open = os.open
    parent = str(isolated_jobs.parent)

    def fake_open(path, flags, *args, **kwargs):
        if str(path) == parent and flags == os.O_RDONLY:
            events.append("open_dir")
        return real_open(path, flags, *args, **kwargs)

    proxy.open = fake_open
    monkeypatch.setattr(mcp_server, "os", proxy)
    monkeypatch.setattr(fc, "os", proxy)

    mcp_server._new_job()

    assert isolated_jobs.exists()
    assert events == []


def test_persist_jobs_survives_directory_fsync_errors(isolated_jobs, monkeypatch):
    proxy = _OsProxy("posix")
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    dir_fd = 987654
    closed = []
    parent = str(isolated_jobs.parent)

    def fake_open(path, flags, *args, **kwargs):
        if str(path) == parent and flags == os.O_RDONLY:
            return dir_fd
        return real_open(path, flags, *args, **kwargs)

    def fake_fsync(fd):
        if fd == dir_fd:
            raise OSError("dir fsync failed")
        return real_fsync(fd)

    def fake_close(fd):
        if fd == dir_fd:
            closed.append(fd)
            return
        return real_close(fd)

    proxy.open = fake_open
    proxy.fsync = fake_fsync
    proxy.close = fake_close
    monkeypatch.setattr(mcp_server, "os", proxy)
    monkeypatch.setattr(fc, "os", proxy)

    job = mcp_server._new_job()

    assert isolated_jobs.exists()
    assert job["job_id"] in mcp_server.JOBS
    assert closed == [dir_fd]
