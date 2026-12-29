"""第4批 P3 状态/缓存修复回归：跨进程账本锁、目录 fsync、按设置清理与搜索缓存键。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server as srv  # noqa: E402
import smart3w_fetch_cache as fc  # noqa: E402
import smart3w_provider_config as cfg  # noqa: E402
import smart3w_quota_ledger as ql  # noqa: E402
import smart3w_runtime_settings as rt  # noqa: E402
from smart3w_fetch_utils import TTLCache  # noqa: E402


class _OsProxy:
    """只替换目标模块的 os 引用，避免 monkeypatch 全局 os.name 影响 pathlib。"""

    def __init__(self, name: str = "posix") -> None:
        self._real = os
        self.name = name

    def __getattr__(self, attr: str):
        return getattr(self._real, attr)


@pytest.fixture
def state_env(tmp_path, monkeypatch):
    path = tmp_path / "state" / "provider_config.json"
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(path))
    monkeypatch.delenv("SMART3W_FETCH_CACHE_FILE", raising=False)
    for spec in rt.RUNTIME_SPECS:
        if spec.env:
            monkeypatch.delenv(spec.env, raising=False)
    for name in (
        "SMART3W_SEARCH_FALLBACKS",
        "SMART3W_SEARCH_FREE_PROVIDERS",
        "SMART3W_SEARXNG_INSTANCE",
        "SEARXNG_INSTANCE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("SMART3W_SEARCH_PROVIDER", "tavily")
    srv.FETCH_CACHE.clear()
    srv.SEARCH_CACHE.clear()
    srv.FETCH_CACHE.max_size = 64
    srv.SEARCH_CACHE.max_size = 64
    yield path
    srv.FETCH_CACHE.clear()
    srv.SEARCH_CACHE.clear()


def test_ledger_parent_dir_fsync_after_replace_and_failure_keeps_old(state_env, monkeypatch):
    old_path = ql.quota_ledger_path()
    assert ql.record_quota_usage("anysearch", count=1) is True
    old_bytes = old_path.read_bytes()
    events: list[str] = []
    dir_fd = 987654
    parent = str(old_path.parent)
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    real_replace = os.replace

    qos = _OsProxy("posix")

    def fake_replace(src, dst, *args, **kwargs):
        events.append("replace")
        return real_replace(src, dst, *args, **kwargs)

    qos.replace = fake_replace
    fos = _OsProxy("posix")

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

    fos.open = fake_open
    fos.fsync = fake_fsync
    fos.close = fake_close
    monkeypatch.setattr(ql, "os", qos)
    monkeypatch.setattr(fc, "os", fos)
    assert ql.record_quota_usage("anysearch", count=1) is True
    assert events == ["replace", "open_dir", "fsync_dir", "close_dir"]

    after_bytes = old_path.read_bytes()
    assert after_bytes != old_bytes

    def fail_replace(src, dst, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ql.os, "replace", fail_replace)
    assert ql.record_quota_usage("anysearch", count=1) is False
    assert old_path.read_bytes() == after_bytes
    assert not list(old_path.parent.glob("*.tmp"))


def test_fsync_parent_dir_skips_windows_and_swallows_errors(tmp_path, monkeypatch):
    events: list[str] = []
    fos = _OsProxy("nt")
    fos.open = lambda *args, **kwargs: events.append("open")
    monkeypatch.setattr(fc, "os", fos)
    fc.fsync_parent_dir(tmp_path)
    assert events == []

    posix = _OsProxy("posix")
    posix.open = lambda *args, **kwargs: (_ for _ in ()).throw(OSError("no dir"))
    monkeypatch.setattr(fc, "os", posix)
    fc.fsync_parent_dir(tmp_path)  # 目录打不开时尽力而为，不抛异常


def test_provider_config_fsync_after_replace_and_failure_keeps_old(state_env, monkeypatch):
    events: list[str] = []
    cfg.add_provider_key("exa", "first-secret-key-123")
    old_bytes = state_env.read_bytes()
    dir_fd = 987654
    parent = str(state_env.parent)
    real_open = os.open
    real_fsync = os.fsync
    real_close = os.close
    real_replace = os.replace

    cos = _OsProxy("posix")

    def fake_replace(src, dst, *args, **kwargs):
        events.append("replace")
        return real_replace(src, dst, *args, **kwargs)

    cos.replace = fake_replace
    fos = _OsProxy("posix")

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

    fos.open = fake_open
    fos.fsync = fake_fsync
    fos.close = fake_close
    monkeypatch.setattr(cfg, "os", cos)
    monkeypatch.setattr(fc, "os", fos)
    cfg.add_provider_key("exa", "second-secret-key-456")
    assert events == ["replace", "open_dir", "fsync_dir", "close_dir"]
    after_bytes = state_env.read_bytes()
    assert after_bytes != old_bytes

    monkeypatch.setattr(
        cfg.os, "replace", lambda src, dst, *args, **kwargs: (_ for _ in ()).throw(OSError("disk full"))
    )
    with pytest.raises(cfg.ProviderConfigError):
        cfg.add_provider_key("exa", "third-secret-key-789")
    assert state_env.read_bytes() == after_bytes
    assert not list(state_env.parent.glob("*.tmp"))


def test_ledger_cross_process_lock_failure_degrades_without_touching_file(state_env, monkeypatch):
    assert ql.record_quota_usage("anysearch", count=1) is True
    before = ql.quota_ledger_path().read_bytes()

    def fail_lock(*args, **kwargs):
        raise fc.CrossProcessLockError("跨进程文件锁等待超时")

    monkeypatch.setattr(ql, "cross_process_file_lock", fail_lock)
    assert ql.record_quota_usage("anysearch", count=1) is False
    assert ql.quota_ledger_path().read_bytes() == before


def test_cross_process_file_lock_times_out_then_releases(tmp_path):
    target = tmp_path / "shared.data"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "import smart3w_fetch_cache as fc\n"
        "with fc.cross_process_file_lock(Path(sys.argv[1]), timeout=3):\n"
        '    print("locked", flush=True)\n'
        "    sys.stdin.readline()\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(target)],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip()
        assert line == "locked", proc.stderr.read()
        with pytest.raises(fc.CrossProcessLockError):
            with fc.cross_process_file_lock(target, timeout=0.2):
                pytest.fail("锁被子进程持有时不应获取成功")
    finally:
        proc.stdin.write("\n")
        proc.stdin.flush()
        _, stderr = proc.communicate(timeout=20)
    assert proc.returncode == 0, stderr
    with fc.cross_process_file_lock(target, timeout=2):
        assert target.with_name(target.name + ".lock").exists()
    with pytest.raises(RuntimeError):
        with fc.cross_process_file_lock(target, timeout=2):
            raise RuntimeError("boom")
    with fc.cross_process_file_lock(target, timeout=2):
        pass


def test_multiprocess_ledger_records_do_not_lose_counts(state_env):
    script = (
        "import smart3w_quota_ledger as q\n"
        "ok = 0\n"
        "for _ in range(15):\n"
        '    if q.record_quota_usage("anysearch", count=1):\n'
        "        ok += 1\n"
        "print(ok)\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        assert out.strip().splitlines()[-1] == "15"
    state = ql.local_quota_state()
    item = next(entry for entry in state["items"] if entry["key"] == "anysearch")
    assert item["used"] == 60
    names = sorted(entry.name for entry in ql.quota_ledger_path().parent.iterdir())
    assert ql.LEDGER_FILENAME in names and ql.LEDGER_LOCK_FILENAME in names


def test_persistent_cache_trim_preserves_other_entries_and_respects_capacity(tmp_path):
    store = fc.PersistentFetchCache(tmp_path / "fetch.json", max_entries=64)
    base = time.time()
    for index in range(4):
        assert store.put(
            ("tenant", f"key-{index}"),
            {"success": True, "content": f"payload-{index}", "url": f"https://example.invalid/{index}"},
            now=base + index,
            owner="tenant",
        )
    store.max_entries = 2
    assert store.trim() is True
    assert store.lookup(("tenant", "key-0")) is None
    assert store.lookup(("tenant", "key-1")) is None
    assert store.lookup(("tenant", "key-2")) is not None
    assert store.lookup(("tenant", "key-3")) is not None
    assert store.trim() is False


def test_runtime_reset_hooks_are_scoped_and_digest_tracks_effective_changes(state_env, monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(rt, "_RESET_HOOKS", [])
    rt.register_reset_hook(lambda: calls.append("global"))
    rt.register_reset_hook(lambda changed: calls.append(("scoped", sorted(changed))), keys={"search_count"})
    rt.set_runtime_settings({"search_count": 23})
    assert calls == ["global", ("scoped", ["search_count"])]
    calls.clear()
    rt.set_runtime_settings({"search_count": 23})
    assert calls == ["global"]
    calls.clear()
    rt.set_runtime_settings({"cache_ttl": 300})
    assert calls == ["global"]
    with pytest.raises(rt.RuntimeSettingsError):
        rt.register_reset_hook(lambda changed: None, keys={"not_a_setting"})
    with pytest.raises(rt.RuntimeSettingsError):
        rt.runtime_settings_digest(["not_a_setting"])
    digest_one = rt.runtime_settings_digest(["search_count", "request_budget_seconds"])
    digest_all = rt.runtime_settings_digest()
    assert len(digest_one) == 64 and digest_one != digest_all
    rt.set_runtime_settings({"request_budget_seconds": 120})
    assert rt.runtime_settings_digest(["search_count", "request_budget_seconds"]) != digest_one


def test_unrelated_runtime_save_keeps_tenant_caches_capacity_save_trims_persistent(state_env, monkeypatch, tmp_path):
    monkeypatch.setenv("SMART3W_FETCH_CACHE_FILE", str(tmp_path / "fetch.json"))
    srv.FETCH_CACHE.put(("tenant-a", "fetch"), {"ok": True})
    srv.SEARCH_CACHE.put(("tenant-b", "search"), {"ok": True})
    store = fc.PersistentFetchCache(Path(tmp_path / "fetch.json"), max_entries=64)
    base = time.time()
    for index in range(4):
        assert store.put(
            ("owner", f"k{index}"),
            {"success": True, "content": f"p{index}", "url": f"https://example.invalid/{index}"},
            now=base + index,
            owner="owner",
        )
    rt.set_runtime_settings({"request_budget_seconds": 120, "crawl_max_depth": 2})
    assert srv.FETCH_CACHE.get(("tenant-a", "fetch")) == {"ok": True}
    assert srv.SEARCH_CACHE.get(("tenant-b", "search")) == {"ok": True}
    assert store.lookup(("owner", "k0")) is not None

    rt.set_runtime_settings({"cache_max_entries": 2})
    assert srv.FETCH_CACHE.get(("tenant-a", "fetch")) is None
    assert srv.SEARCH_CACHE.get(("tenant-b", "search")) is None
    assert srv.FETCH_CACHE.max_size == 2 and srv.SEARCH_CACHE.max_size == 2
    assert store.lookup(("owner", "k0")) is None
    assert store.lookup(("owner", "k1")) is None
    assert store.lookup(("owner", "k2")) is not None
    assert store.lookup(("owner", "k3")) is not None


def test_search_cache_key_canonicalizes_provider_and_fallback(state_env, monkeypatch):
    calls: list[tuple[object, object]] = []

    def fake_search(*args, **kwargs):
        calls.append((kwargs.get("provider"), kwargs.get("fallback")))
        return {
            "success": True,
            "results": [{"title": "t", "url": "https://example.invalid/cache"}],
            "result_count": 1,
        }

    monkeypatch.setattr(srv, "search_web", fake_search)
    monkeypatch.setattr(srv, "SEARCH_CACHE", TTLCache())
    first = srv.smart3w_search("cache-canonical", 2, provider="searx", fallback="brave-search,any-search")
    second = srv.smart3w_search("cache-canonical", 2, provider="searxng", fallback="brave,anysearch")
    assert first["result_count"] == 1 and second["result_count"] == 1
    assert calls == [("searx", "brave-search,any-search")]
    assert cfg.canonical_provider_chain(" searx , Brave-Search,,ANY_SEARCH ") == "searxng,brave,anysearch"
    assert cfg.canonical_provider_chain(None) == ""
    assert cfg.search_routing_signature("searx") == cfg.search_routing_signature("searxng")


def test_search_cache_key_changes_when_result_runtime_settings_change(state_env, monkeypatch):
    calls: list[str] = []

    def fake_search(*args, **kwargs):
        calls.append(str(args[0]))
        return {
            "success": True,
            "results": [{"title": "t", "url": "https://example.invalid/runtime"}],
            "result_count": 1,
        }

    monkeypatch.setattr(srv, "search_web", fake_search)
    monkeypatch.setattr(srv, "SEARCH_CACHE", TTLCache())
    srv.smart3w_search("cache-runtime", 1)
    srv.smart3w_search("cache-runtime", 1)
    assert len(calls) == 1
    rt.set_runtime_settings({"crawl_max_depth": 2})
    srv.smart3w_search("cache-runtime", 1)
    assert len(calls) == 1
    rt.set_runtime_settings({"fusion_search_budget_seconds": 45})
    srv.smart3w_search("cache-runtime", 1)
    assert len(calls) == 2
    srv.smart3w_search("cache-runtime", 1)
    assert len(calls) == 2
