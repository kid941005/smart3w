"""多进程共享持久抓取缓存与可观测指标回归。

覆盖：真实 subprocess 并发 put/淘汰/读写、损坏文件恢复、真实跨进程锁占用与超时
fail-safe、pending 指标合并、指标与事件上限/饱和、孤儿临时文件清理、日志不泄露敏感内容，
以及用 fake fcntl/msvcrt 模拟 POSIX/Windows 锁分支。
"""

import errno
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import smart3w_fetch_cache as fetch_cache  # noqa: E402

MAX_COUNTER_VALUE = (1 << 63) - 1


def _child_env() -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["SMART3W_TEST_ROOT"] = str(ROOT)
    for name in (
        fetch_cache.FETCH_CACHE_FILE_ENV,
        "SMART3W_FETCH_CACHE_LOCK_TIMEOUT",
        "SMART3W_FETCH_CACHE_MAX_BYTES",
    ):
        env.pop(name, None)
    return env


def _result(key: str, seq: int = 0) -> dict:
    return {
        "success": True,
        "url": "https://example.invalid/" + key,
        "content": "payload-" + key + "-" + str(seq),
        "headers": {"etag": "e-" + key},
    }


def _last_json(output: str) -> dict:
    lines = [line for line in output.splitlines() if line.strip()]
    assert lines, "child produced no output"
    return json.loads(lines[-1])


def _run_child(script: str, args: list[str], *, timeout: float = 60.0) -> str:
    proc = subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=str(ROOT),
        env=_child_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout


def _run_parallel(script: str, args_list: list[list[str]], tmp_path: Path, *, timeout: float = 120.0) -> list[str]:
    import uuid

    flag = tmp_path / ("go-" + uuid.uuid4().hex + ".flag")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, *args, str(flag)],
            cwd=str(ROOT),
            env=_child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        for args in args_list
    ]
    try:
        flag.write_text("go", encoding="utf-8")
        outputs = []
        for proc in procs:
            out, err = proc.communicate(timeout=timeout)
            if proc.returncode != 0:
                raise AssertionError("child failed rc=" + str(proc.returncode) + ": " + err[-2000:])
            outputs.append(out)
        return outputs
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


def _assert_no_tmp(directory: Path) -> None:
    leftovers = list(directory.glob("*.tmp")) + list(directory.glob(".*.tmp"))
    assert leftovers == [], leftovers


_CHILD_PREFIX = """
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.environ['SMART3W_TEST_ROOT'])
import smart3w_fetch_cache as fc


def wait_go(flag):
    while not os.path.exists(flag):
        time.sleep(0.005)


def build_result(key, seq=0):
    return {
        'success': True,
        'url': 'https://example.invalid/' + key,
        'content': 'payload-' + key + '-' + str(seq),
        'headers': {'etag': 'e-' + key},
    }


def emit(payload):
    print(json.dumps(payload, ensure_ascii=True))
"""

_PUT_WORKER = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
max_entries = int(sys.argv[2])
count = int(sys.argv[3])
worker = sys.argv[4]
flag = sys.argv[-1]
store = fc.PersistentFetchCache(cache, max_entries=max_entries, lock_timeout=20.0)
wait_go(flag)
ok = 0
for i in range(count):
    key = worker + '-' + str(i)
    if store.put(key, build_result(key, i)):
        ok += 1
emit({'ok': ok})
"""
)

_CORRUPT_RECOVERY_CHILD = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
store = fc.PersistentFetchCache(cache, max_entries=10, lock_timeout=5.0)
first = store.lookup('k')
stored = store.put('k', build_result('k', 1))
again = store.lookup('k')
emit({
    'first_miss': first is None,
    'stored': bool(stored),
    'again': None if again is None else again[0].get('content'),
    'metrics': store.get_metrics(),
})
"""
)

_LOCK_HOLDER_CHILD = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
ready = Path(sys.argv[2])
hold = float(sys.argv[3])
store = fc.PersistentFetchCache(cache, lock_timeout=5.0)
acquired = store._acquire()
if acquired is None:
    raise SystemExit(2)
try:
    ready.write_text('1', encoding='utf-8')
    time.sleep(hold)
finally:
    store._release(*acquired)
emit({'released': True})
"""
)

_METRICS_WORKER = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
worker = sys.argv[2]
flag = sys.argv[-1]
store = fc.PersistentFetchCache(cache, max_entries=200, lock_timeout=20.0)
wait_go(flag)
hits = 0
for _ in range(3):
    if store.lookup('seed') is not None:
        hits += 1
misses = 0
for _ in range(2):
    if store.lookup('absent') is None:
        misses += 1
stored = bool(store.put('child-' + worker, build_result('child-' + worker)))
events_ok = [
    store.record_event('disk_hit', 3),
    store.record_event('memory_hit', 2),
    store.record_event('http_304', 1),
]
emit({'hits': hits, 'misses': misses, 'stored': stored, 'events_ok': events_ok})
"""
)

_STALE_PUT_CHILD = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
store = fc.PersistentFetchCache(cache, max_entries=200, lock_timeout=20.0)
stored = store.put('stale-key', build_result('stale-key'), now=time.time() - 604900.0)
emit({'stored': bool(stored)})
"""
)

_STALE_LOOKUP_CHILD = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
store = fc.PersistentFetchCache(cache, max_entries=200, lock_timeout=20.0)
emit({'hit': store.lookup('stale-key') is not None})
"""
)

_RW_MIXED = (
    _CHILD_PREFIX
    + """
cache = Path(sys.argv[1])
role = sys.argv[2]
flag = sys.argv[-1]
store = fc.PersistentFetchCache(cache, max_entries=500, lock_timeout=20.0)
wait_go(flag)
if role.startswith('w'):
    worker = role
    ok = 0
    for i in range(22):
        key = ('shared-' + str(i)) if i < 20 else (worker + '-new-' + str(i - 20))
        if store.put(key, build_result(key, i)):
            ok += 1
    emit({'role': role, 'ok': ok})
else:
    hits = 0
    misses = 0
    bad = 0
    for i in range(50):
        if i % 2 == 0:
            key = 'shared-' + str(i % 20)
        else:
            key = 'w' + str(i % 3) + '-new-' + str(i % 2)
        got = store.lookup(key)
        if got is None:
            misses += 1
            continue
        hits += 1
        result, _age = got
        if not (isinstance(result, dict) and result.get('success') is True and str(result.get('content', '')).startswith('payload-')):
            bad += 1
    emit({'role': role, 'hits': hits, 'misses': misses, 'bad': bad})
"""
)


def test_concurrent_subprocess_puts_do_not_lose_entries(tmp_path):
    cache = tmp_path / "shared.json"
    workers = 5
    per_worker = 20
    outputs = _run_parallel(
        _PUT_WORKER,
        [[str(cache), "300", str(per_worker), "w" + str(i)] for i in range(workers)],
        tmp_path,
    )
    parsed = [_last_json(out) for out in outputs]
    assert [p["ok"] for p in parsed] == [per_worker] * workers
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["version"] == 1
    entries = data["entries"]
    assert len(entries) == workers * per_worker
    store = fetch_cache.PersistentFetchCache(cache, max_entries=300)
    for w in range(workers):
        for i in range(per_worker):
            key = "w" + str(w) + "-" + str(i)
            stored = entries[store.key_for(key)]
            assert stored["result"]["success"] is True
            assert stored["result"]["content"] == "payload-" + key + "-" + str(i)
    for w in range(workers):
        for i in range(0, per_worker, 10):
            key = "w" + str(w) + "-" + str(i)
            got = store.lookup(key)
            assert got is not None
            assert got[0]["content"] == "payload-" + key + "-" + str(i)
    metrics = store.get_metrics()
    assert metrics["stores"] == workers * per_worker
    assert metrics["evictions"] == 0
    assert metrics["corrupt_entries"] == 0
    assert metrics["lookup_hits"] == workers * 2
    assert metrics["lookup_misses"] == 0
    assert metrics["lock_timeouts"] == 0
    assert metrics["events"] == {}
    _assert_no_tmp(tmp_path)


def test_concurrent_puts_with_max_entries_eviction_invariants(tmp_path):
    cache = tmp_path / "evict.json"
    workers, per_worker, limit = 4, 20, 40
    outputs = _run_parallel(
        _PUT_WORKER,
        [[str(cache), str(limit), str(per_worker), "w" + str(i)] for i in range(workers)],
        tmp_path,
    )
    assert [_last_json(out)["ok"] for out in outputs] == [per_worker] * workers
    store = fetch_cache.PersistentFetchCache(cache, max_entries=limit)
    entries = json.loads(cache.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == limit
    expected = {
        store.key_for("w" + str(w) + "-" + str(i)): "payload-w" + str(w) + "-" + str(i) + "-" + str(i)
        for w in range(workers)
        for i in range(per_worker)
    }
    assert set(entries) <= set(expected)
    for hashed, entry in entries.items():
        assert entry["result"]["content"] == expected[hashed]
        assert entry["result"]["success"] is True
    metrics = store.get_metrics()
    assert sum(_last_json(out)["ok"] for out in outputs) == workers * per_worker
    assert metrics["stores"] == workers * per_worker
    assert metrics["store_rejections"] == 0
    assert metrics["evictions"] == workers * per_worker - limit
    assert metrics["stores"] - metrics["evictions"] == len(entries)
    assert metrics["corrupt_entries"] == 0
    assert metrics["lock_timeouts"] == 0
    _assert_no_tmp(tmp_path)
    ordered = tmp_path / "ordered.json"
    ordered_store = fetch_cache.PersistentFetchCache(ordered, max_entries=2)
    for name, ts in (("a", 10.0), ("b", 30.0), ("c", 20.0)):
        assert ordered_store.put(name, _result(name), now=ts) is True
    kept = json.loads(ordered.read_text(encoding="utf-8"))["entries"]
    assert set(kept) == {ordered_store.key_for("b"), ordered_store.key_for("c")}
    assert ordered_store.get_metrics()["evictions"] == 1


def test_concurrent_readers_and_writers_keep_valid_json_and_results(tmp_path):
    cache = tmp_path / "rw.json"
    seed_store = fetch_cache.PersistentFetchCache(cache, max_entries=500)
    for i in range(20):
        assert seed_store.put("shared-" + str(i), _result("shared-" + str(i), i)) is True
    args_list = [[str(cache), "w" + str(i)] for i in range(3)] + [[str(cache), "r" + str(i)] for i in range(2)]
    outputs = _run_parallel(_RW_MIXED, args_list, tmp_path)
    parsed = [_last_json(out) for out in outputs]
    assert [p["role"] for p in parsed] == ["w0", "w1", "w2", "r0", "r1"]
    assert [p["ok"] for p in parsed[:3]] == [22, 22, 22]
    for reader in parsed[3:]:
        assert reader["bad"] == 0
        assert reader["hits"] + reader["misses"] == 50
    assert sum(r["hits"] for r in parsed[3:]) >= 50
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert len(data["entries"]) == 26
    metrics = fetch_cache.PersistentFetchCache(cache, max_entries=500).get_metrics()
    assert metrics["stores"] == 20 + 3 * 22
    assert metrics["evictions"] == 0
    assert metrics["corrupt_entries"] == 0
    assert metrics["lookup_hits"] + metrics["lookup_misses"] == 100
    assert metrics["lookup_hits"] >= 50
    _assert_no_tmp(tmp_path)


@pytest.mark.parametrize(
    ("payload", "recoverable"),
    [
        (b"{not json", False),
        (b"\xff\xfe\x00\x01", False),
        (b'{"version": 1, "entries": [1, 2, 3]}', False),
        (b'{"version": 99, "entries": {}}', False),
        (b'{"version": 1, "entries": {"k": {"stored_at": "nope", "result": {"success": true}}}}', True),
    ],
)
def test_corrupt_cache_files_are_preserved_across_processes(tmp_path, payload, recoverable):
    cache = tmp_path / "corrupt.json"
    cache.write_bytes(payload)
    out = _run_child(_CORRUPT_RECOVERY_CHILD, [str(cache)])
    parsed = _last_json(out)
    assert parsed["first_miss"] is True
    child_metrics = parsed["metrics"]
    assert child_metrics["corrupt_entries"] >= 1
    if recoverable:
        # 结构合法、仅个别条目损坏：可安全合并写回并清理坏条目。
        assert child_metrics["lookup_misses"] == 1
        assert parsed["stored"] is True
        assert parsed["again"] == "payload-k-1"
        assert child_metrics["lookup_hits"] == 1
        assert child_metrics["stores"] == 1
        data = json.loads(cache.read_text(encoding="utf-8"))
        assert data["version"] == 1
        store = fetch_cache.PersistentFetchCache(cache, max_entries=10)
        assert data["entries"][store.key_for("k")]["result"]["content"] == "payload-k-1"
        assert store.lookup("k") is not None
    else:
        # 无法解析/版本结构损坏：按未命中/不写入处理，原文件字节保持不变。
        assert child_metrics["lookup_misses"] == 2
        assert parsed["stored"] is False
        assert parsed["again"] is None
        assert child_metrics["stores"] == 0
        assert child_metrics["store_rejections"] == 1
        assert cache.read_bytes() == payload
    _assert_no_tmp(tmp_path)


def test_corrupt_cache_parallel_writers_do_not_overwrite(tmp_path):
    cache = tmp_path / "corrupt-many.json"
    cache.write_bytes(b"{broken")
    outputs = _run_parallel(
        _PUT_WORKER,
        [[str(cache), "50", "5", "w" + str(i)] for i in range(4)],
        tmp_path,
    )
    assert [_last_json(out)["ok"] for out in outputs] == [0, 0, 0, 0]
    assert cache.read_bytes() == b"{broken"
    metrics = fetch_cache.PersistentFetchCache(cache, max_entries=50).get_metrics()
    assert metrics["stores"] == 0
    assert metrics["store_rejections"] == 20
    assert metrics["corrupt_entries"] >= 1
    _assert_no_tmp(tmp_path)


def test_real_cross_process_lock_timeout_is_fail_safe_and_flushes_pending(tmp_path):
    assert fetch_cache._resolve_lock_kind() == ("windows" if os.name == "nt" else "posix")
    cache = tmp_path / "contended.json"
    ready = tmp_path / "held.flag"
    hold_seconds = 2.5
    proc = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER_CHILD, str(cache), str(ready), str(hold_seconds)],
        cwd=str(ROOT),
        env=_child_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready.exists():
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                raise AssertionError("lock holder exited early: " + str(proc.returncode) + out + err[-1000:])
            if time.monotonic() > deadline:
                raise AssertionError("lock holder did not become ready")
            time.sleep(0.01)
        store = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.1)
        started = time.monotonic()
        assert store.lookup("k") is None
        assert store.put("k", _result("k", 1)) is False
        store.clear()
        assert store.record_event("disk_hit") is True
        while_held = store.get_metrics()
        while_held_stats = store.stats()
        elapsed = time.monotonic() - started
        assert elapsed < hold_seconds + 0.5
        assert while_held["lock_timeouts"] == 5
        assert while_held["lookup_misses"] == 1
        assert while_held["store_rejections"] == 1
        assert while_held["stores"] == 0
        assert while_held["events"] == {"disk_hit": 1}
        assert while_held_stats["lock_timeouts"] == 6
        assert while_held_stats["entries"] == 0
        assert while_held_stats["max_entries"] == 64
        assert while_held_stats["lock_timeout"] == pytest.approx(0.1)
        assert while_held_stats["events"] == {"disk_hit": 1}
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, out + err[-1000:]
        assert store.put("k", _result("k", 1)) is True
        final = store.get_metrics()
        assert final["lock_timeouts"] == 6
        assert final["lookup_misses"] == 1
        assert final["store_rejections"] == 1
        assert final["stores"] == 1
        assert final["lookup_hits"] == 0
        assert final["events"] == {"disk_hit": 1}
        got = store.lookup("k")
        assert got is not None and got[0]["content"] == "payload-k-1"
        assert store.get_metrics()["lookup_hits"] == 1
        _assert_no_tmp(tmp_path)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_metrics_accumulate_across_processes_expire_and_reset(tmp_path):
    cache = tmp_path / "metrics.json"
    seeded = fetch_cache.PersistentFetchCache(cache, max_entries=200, lock_timeout=1.0)
    assert seeded.put("seed", _result("seed")) is True
    workers = 4
    outputs = _run_parallel(_METRICS_WORKER, [[str(cache), str(i)] for i in range(workers)], tmp_path)
    for out in outputs:
        parsed = _last_json(out)
        assert parsed == {"hits": 3, "misses": 2, "stored": True, "events_ok": [True, True, True]}
    store = fetch_cache.PersistentFetchCache(cache, max_entries=200, lock_timeout=1.0)
    metrics = store.get_metrics()
    assert metrics["lookup_hits"] == workers * 3
    assert metrics["lookup_misses"] == workers * 2
    assert metrics["stale_lookups"] == 0
    assert metrics["stores"] == 1 + workers
    assert metrics["store_rejections"] == 0
    assert metrics["evictions"] == 0
    assert metrics["corrupt_entries"] == 0
    assert metrics["lock_timeouts"] == 0
    assert metrics["events"] == {"disk_hit": workers * 3, "memory_hit": workers * 2, "http_304": workers}
    stats = store.stats()
    for name in fetch_cache.CORE_METRICS:
        assert stats[name] == metrics[name]
    assert stats["events"] == metrics["events"]
    assert stats["entries"] == 1 + workers
    assert stats["max_entries"] == 200
    assert stats["max_bytes"] == 64 * 1024 * 1024
    assert stats["lock_timeout"] == pytest.approx(1.0)
    assert 0 < stats["bytes"] < stats["max_bytes"]
    stale_out = _run_child(_STALE_PUT_CHILD, [str(cache)])
    assert _last_json(stale_out)["stored"] is True
    look_out = _run_child(_STALE_LOOKUP_CHILD, [str(cache)])
    assert _last_json(look_out) == {"hit": False}
    after_stale = store.get_metrics()
    assert after_stale["stale_lookups"] == 1
    assert after_stale["lookup_misses"] == workers * 2 + 1
    assert after_stale["stores"] == 1 + workers + 1
    assert store.lookup("stale-key") is None
    aged = store.get_metrics()
    assert aged["stale_lookups"] == 2
    assert aged["lookup_misses"] == workers * 2 + 2
    assert aged["lookup_hits"] == workers * 3
    assert len(json.loads(cache.read_text(encoding="utf-8"))["entries"]) == 1 + workers + 1
    assert store.reset_metrics() is True
    cleared = store.get_metrics()
    for name in fetch_cache.CORE_METRICS:
        assert cleared[name] == 0
    assert cleared["events"] == {}
    assert len(json.loads(cache.read_text(encoding="utf-8"))["entries"]) == 1 + workers + 1
    assert store.lookup("seed") is not None
    hit_metrics = store.get_metrics()
    assert hit_metrics["lookup_hits"] == 1
    assert hit_metrics["stores"] == 0
    store.clear()
    assert not cache.exists()
    metrics_path = cache.with_name(cache.name + ".metrics.json")
    assert metrics_path.exists()
    retained = store.get_metrics()
    assert retained["lookup_hits"] == 1
    assert store.stats()["entries"] == 0
    store.clear(reset_metrics=True)
    assert not cache.exists() and not metrics_path.exists()
    zeroed = store.get_metrics()
    for name in fetch_cache.CORE_METRICS:
        assert zeroed[name] == 0
    assert zeroed["events"] == {}
    _assert_no_tmp(tmp_path)


def test_record_event_validation_bounds_and_saturation(tmp_path):
    store = fetch_cache.PersistentFetchCache(tmp_path / "events.json")
    assert store.record_event("memory_hit") is True
    assert store.inc_event("disk_hit", 3) is True
    assert store.record_event("a" * 48) is True
    for bad_name in ("", "A", "1abc", "a-b", "a" * 49, "hit\n", "hit ", "a" * 100, None, 5, ["x"]):
        assert store.record_event(bad_name) is False
    for bad_count in (0, -1, True, False, 1.5, "2", None):
        assert store.record_event("memory_hit", bad_count) is False
    events = store.get_metrics()["events"]
    assert events == {"memory_hit": 1, "disk_hit": 3, "a" * 48: 1}
    index = 0
    while len(store.get_metrics()["events"]) < fetch_cache.MAX_EVENT_KEYS:
        assert store.record_event("ev_" + str(index)) is True
        index += 1
    assert len(store.get_metrics()["events"]) == 64
    assert store.record_event("overflow_event") is False
    assert store.record_event("memory_hit") is True
    assert store.record_event("memory_hit", MAX_COUNTER_VALUE) is True
    saturated = store.get_metrics()["events"]
    assert len(saturated) == 64
    assert saturated["memory_hit"] == MAX_COUNTER_VALUE
    assert store.record_event("memory_hit", 10) is True
    assert store.get_metrics()["events"]["memory_hit"] == MAX_COUNTER_VALUE
    assert store.record_event("disk_hit", 1 << 70) is True
    assert store.get_metrics()["events"]["disk_hit"] == MAX_COUNTER_VALUE
    assert store.record_event("memory_hit", 1 << 70) is True
    assert store.get_metrics()["events"]["memory_hit"] == MAX_COUNTER_VALUE
    _assert_no_tmp(tmp_path)


def test_core_counter_saturation_and_metrics_file_recovery(tmp_path):
    cache = tmp_path / "sat.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("k", _result("k")) is True
    metrics_path = store.metrics_path
    metrics_path.write_text(
        json.dumps(
            {
                "version": 1,
                "counters": {"lookup_hits": MAX_COUNTER_VALUE - 1, "stores": "bad", "evictions": -5, "unknown": 99},
                "events": {"memory_hit": MAX_COUNTER_VALUE - 1, "Bad Name": 4, "x" * 50: 2, "ok_event": -1},
            }
        ),
        encoding="utf-8",
    )
    partial = store.get_metrics()
    assert partial["lookup_hits"] == MAX_COUNTER_VALUE - 1
    assert partial["stores"] == 0
    assert partial["evictions"] == 0
    assert partial["lookup_misses"] == 0
    assert partial["events"] == {"memory_hit": MAX_COUNTER_VALUE - 1}
    assert store.lookup("k") is not None
    hit = store.get_metrics()
    assert hit["lookup_hits"] == MAX_COUNTER_VALUE
    assert hit["events"]["memory_hit"] == MAX_COUNTER_VALUE - 1
    assert store.lookup("k") is not None
    assert store.get_metrics()["lookup_hits"] == MAX_COUNTER_VALUE
    assert store.record_event("memory_hit", 5) is True
    saturated = store.get_metrics()
    assert saturated["lookup_hits"] == MAX_COUNTER_VALUE
    assert saturated["events"]["memory_hit"] == MAX_COUNTER_VALUE
    bad_metrics = (
        "{broken",
        b"\xff\xfe",
        "[]",
        json.dumps({"version": 99, "counters": {}}),
        json.dumps({"version": 1, "counters": [], "events": []}),
        json.dumps({"version": 1, "counters": {"lookup_hits": [1]}, "events": {1: 2}}),
    )
    for bad in bad_metrics:
        if isinstance(bad, bytes):
            metrics_path.write_bytes(bad)
        else:
            metrics_path.write_text(bad, encoding="utf-8")
        recovered = store.get_metrics()
        for name in fetch_cache.CORE_METRICS:
            assert recovered[name] == 0
        assert recovered["events"] == {}
        assert store.record_event("disk_hit") is True
        assert store.get_metrics()["events"] == {"disk_hit": 1}
    _assert_no_tmp(tmp_path)


def test_max_bytes_count_eviction_and_size_rejections(tmp_path):
    cache = tmp_path / "bytes.json"
    store = fetch_cache.PersistentFetchCache(cache, max_entries=10, max_bytes=1200)
    base = time.time() - 10.0
    for i, name in enumerate(("a", "b", "c")):
        res = _result(name, i)
        res["content"] = name * 400
        assert store.put(name, res, now=base + i) is True
    entries = json.loads(cache.read_text(encoding="utf-8"))["entries"]
    assert set(entries) == {store.key_for("b"), store.key_for("c")}
    stats = store.stats()
    assert stats["entries"] == 2
    assert stats["max_entries"] == 10
    assert stats["max_bytes"] == 1200
    assert 0 < stats["bytes"] <= 1200
    expected_bytes = sum(
        len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) for entry in entries.values()
    )
    assert stats["bytes"] == expected_bytes
    metrics = store.get_metrics()
    assert metrics["stores"] == 3
    assert metrics["evictions"] == 1
    assert metrics["store_rejections"] == 0
    assert metrics["stores"] - metrics["evictions"] == len(entries)
    assert store.lookup("a", now=base + 0.5) is None
    assert store.lookup("b", now=base + 0.5) is not None
    assert store.lookup("c", now=base + 0.5) is not None
    small = tmp_path / "small.json"
    s2 = fetch_cache.PersistentFetchCache(small, max_entries=10, max_bytes=300)
    big_res = _result("big")
    big_res["content"] = "x" * 400
    assert s2.put("big", big_res) is False
    assert not small.exists()
    m2 = s2.get_metrics()
    assert m2["stores"] == 0
    assert m2["store_rejections"] == 1
    assert m2["evictions"] == 0
    rej = tmp_path / "reject.json"
    s3 = fetch_cache.PersistentFetchCache(rej, max_entries=10)
    assert s3.put("bad", {"success": False, "content": "x"}) is False
    assert s3.put("bad2", "not-a-dict") is False
    assert s3.put("bad3", {"success": True, "content": object()}) is False
    assert s3.put("huge", {"success": True, "content": "x" * (8 * 1024 * 1024 + 10)}) is False
    assert not rej.exists()
    m3 = s3.get_metrics()
    assert m3["stores"] == 0
    assert m3["store_rejections"] == 4
    assert m3["evictions"] == 0
    _assert_no_tmp(tmp_path)


def test_lookup_ttl_boundary_and_silent_prune_expiry(tmp_path):
    cache = tmp_path / "ttl.json"
    store = fetch_cache.PersistentFetchCache(cache, max_entries=10)
    assert store.put("k", _result("k"), now=1000.0) is True
    got = store.lookup("k", now=1000.0 + 604800.0)
    assert got is not None
    assert got[1] == pytest.approx(604800.0)
    assert store.lookup("k", now=1000.0 + 604800.5) is None
    metrics = store.get_metrics()
    assert (metrics["lookup_hits"], metrics["stale_lookups"], metrics["lookup_misses"]) == (1, 1, 1)
    assert store.put("fresh", _result("fresh"), now=1000.0 + 604801.0) is True
    entries = json.loads(cache.read_text(encoding="utf-8"))["entries"]
    assert set(entries) == {store.key_for("fresh")}
    after = store.get_metrics()
    assert after["stores"] == 2
    assert after["evictions"] == 0
    assert after["corrupt_entries"] == 0
    assert after["stale_lookups"] == 1
    assert store.lookup("k", now=1000.0 + 604801.0) is None
    assert store.get_metrics()["lookup_misses"] == 2


def test_from_env_defaults_and_clear_semantics(tmp_path, monkeypatch):
    env_file = fetch_cache.FETCH_CACHE_FILE_ENV
    for name in (env_file, "SMART3W_FETCH_CACHE_LOCK_TIMEOUT", "SMART3W_FETCH_CACHE_MAX_BYTES"):
        monkeypatch.delenv(name, raising=False)
    assert fetch_cache.PersistentFetchCache.from_env() is None
    assert fetch_cache.clear_persistent_fetch_cache() is False
    monkeypatch.setenv(env_file, "   ")
    assert fetch_cache.PersistentFetchCache.from_env() is None
    cache = tmp_path / "env.json"
    monkeypatch.setenv(env_file, str(cache))
    defaults = fetch_cache.PersistentFetchCache.from_env()
    assert defaults is not None
    assert (defaults.max_entries, defaults.max_bytes) == (64, 64 * 1024 * 1024)
    assert defaults.lock_timeout == pytest.approx(5.0)
    direct = fetch_cache.PersistentFetchCache(tmp_path / "direct.json")
    assert (direct.max_entries, direct.max_bytes) == (64, 64 * 1024 * 1024)
    assert direct.lock_timeout == pytest.approx(5.0)
    monkeypatch.setenv("SMART3W_FETCH_CACHE_LOCK_TIMEOUT", "0.25")
    monkeypatch.setenv("SMART3W_FETCH_CACHE_MAX_BYTES", "2048")
    configured = fetch_cache.PersistentFetchCache.from_env(max_entries=7)
    assert configured is not None
    assert (configured.max_entries, configured.max_bytes) == (7, 2048)
    assert configured.lock_timeout == pytest.approx(0.25)
    assert configured.put("k", _result("k")) is True
    assert cache.exists()
    assert fetch_cache.clear_persistent_fetch_cache() is True
    assert not cache.exists()
    metrics_path = cache.with_name(cache.name + ".metrics.json")
    assert metrics_path.exists()
    cleared = fetch_cache.PersistentFetchCache(cache, max_bytes=2048, lock_timeout=0.5)
    assert cleared.get_metrics()["stores"] == 1
    cleared.clear(reset_metrics=True)
    assert not cache.exists() and not metrics_path.exists()
    assert cleared.get_metrics()["stores"] == 0
    for raw, expected in (("0", 0.0), ("-3", 5.0), ("nan", 5.0), ("inf", 5.0), ("oops", 5.0), ("0.4", 0.4)):
        monkeypatch.setenv("SMART3W_FETCH_CACHE_LOCK_TIMEOUT", raw)
        loaded = fetch_cache.PersistentFetchCache.from_env()
        assert loaded is not None
        assert loaded.lock_timeout == pytest.approx(expected)
    for raw in ("0", "-1", "abc", "1.5"):
        monkeypatch.setenv("SMART3W_FETCH_CACHE_MAX_BYTES", raw)
        loaded = fetch_cache.PersistentFetchCache.from_env()
        assert loaded is not None
        assert loaded.max_bytes == 64 * 1024 * 1024
    monkeypatch.setenv("SMART3W_FETCH_CACHE_MAX_BYTES", "4096")
    monkeypatch.setenv("SMART3W_FETCH_CACHE_LOCK_TIMEOUT", "9")
    explicit = fetch_cache.PersistentFetchCache(cache, max_bytes=1234, lock_timeout=0.5)
    assert explicit.max_bytes == 1234 and explicit.lock_timeout == pytest.approx(0.5)
    clamped = fetch_cache.PersistentFetchCache(cache, lock_timeout=-2)
    assert clamped.lock_timeout == 0.0


def test_fail_safe_when_cache_path_is_directory_or_under_file(tmp_path):
    dir_cache = tmp_path / "dir.json"
    dir_cache.mkdir()
    store = fetch_cache.PersistentFetchCache(dir_cache, lock_timeout=0.2)
    assert store.lookup("k") is None
    assert store.put("k", _result("k")) is False
    store.clear()
    stats = store.stats()
    assert stats["entries"] == 0
    assert stats["lock_timeouts"] == 0
    assert stats["store_rejections"] >= 1
    metrics = store.get_metrics()
    for name in fetch_cache.CORE_METRICS:
        assert isinstance(metrics[name], int)
    assert metrics["store_rejections"] >= 1
    assert metrics["lock_timeouts"] == 0
    assert metrics["events"] == {}
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    nested = fetch_cache.PersistentFetchCache(blocker / "cache.json", lock_timeout=0.1)
    assert nested.lookup("k") is None
    assert nested.put("k", _result("k")) is False
    nested.clear()
    fallback = nested.get_metrics()
    assert fallback["lookup_misses"] == 1
    assert fallback["store_rejections"] == 1
    assert fallback["stores"] == 0
    nested_stats = nested.stats()
    assert nested_stats["entries"] == 0
    assert nested_stats["lookup_misses"] == 1
    _assert_no_tmp(tmp_path)


def test_orphan_temp_cleanup_and_clear_keeps_lock_file(tmp_path):
    cache = tmp_path / "c.json"
    store = fetch_cache.PersistentFetchCache(cache, max_entries=2)
    entries_orphan = tmp_path / ("." + cache.name + ".dead1.tmp")
    metrics_orphan = tmp_path / ("." + cache.name + ".metrics.json.dead2.tmp")
    unrelated = tmp_path / "unrelated.tmp"
    foreign = tmp_path / ".other.json.keep.tmp"
    for item in (entries_orphan, metrics_orphan, unrelated, foreign):
        item.write_text("stale", encoding="utf-8")
    assert store.put("a", _result("a", 1)) is True
    assert not entries_orphan.exists()
    assert unrelated.exists() and foreign.exists()
    assert store.put("b", _result("b", 2)) is True
    assert store.lock_path.exists() and store.lock_path.stat().st_size == 0
    before = store.lock_path.stat()
    assert store.record_event("disk_hit") is True
    assert not metrics_orphan.exists()
    raw = json.loads(cache.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "entries"}
    assert len(raw["entries"]) == 2
    metrics_raw = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert set(metrics_raw) == {"version", "counters", "events"}
    store.clear()
    assert not cache.exists()
    after = store.lock_path.stat()
    assert store.lock_path.exists() and after.st_size == 0
    assert (before.st_dev, before.st_ino, before.st_mtime_ns) == (after.st_dev, after.st_ino, after.st_mtime_ns)
    assert unrelated.exists() and foreign.exists()
    retained = store.get_metrics()
    assert retained["events"] == {"disk_hit": 1}
    assert list(tmp_path.glob(".c.json.*.tmp")) == []
    assert list(tmp_path.glob(".c.json.metrics.json.*.tmp")) == []
    assert unrelated.exists() and foreign.exists()


def test_failures_log_without_private_payload(tmp_path, monkeypatch, caplog, capsys):
    cache = tmp_path / "private.json"
    store = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.5)
    secret = "SECRET-MARKER-cache-privacy-9f3a"
    real_replace = fetch_cache.os.replace

    def fail_metrics(src, dst):
        if str(dst).endswith(".metrics.json"):
            raise OSError(errno.EIO, "disk full")
        return real_replace(src, dst)

    with caplog.at_level(logging.DEBUG, logger="smart3w"):
        monkeypatch.setattr(fetch_cache.os, "replace", fail_metrics)
        assert (
            store.put(
                "key-" + secret, {"success": True, "content": secret, "headers": {"authorization": "Bearer " + secret}}
            )
            is True
        )
        assert store.get_metrics()["stores"] == 1
        monkeypatch.setattr(fetch_cache.os, "replace", real_replace)
        cache.write_text("{broken-json " + secret, encoding="utf-8")
        assert store.lookup("key-" + secret) is None
        assert store.put("k2", {"success": False, "content": secret}) is False

        def fail_entries(src, dst):
            raise OSError(errno.EIO, "failed for " + secret)

        monkeypatch.setattr(fetch_cache.os, "replace", fail_entries)
        assert store.put("k3", {"success": True, "content": secret}) is False
        assert store.stats()["entries"] == 0
    captured = capsys.readouterr()
    assert caplog.records
    assert secret not in caplog.text
    assert secret not in captured.out and secret not in captured.err
    assert any(("抓取持久缓存" in rec.getMessage()) or ("抓取缓存指标" in rec.getMessage()) for rec in caplog.records)
    assert secret not in store.metrics_path.read_text(encoding="utf-8")
    assert secret not in store.lock_path.read_text(encoding="utf-8")
    _assert_no_tmp(tmp_path)


def test_pending_metrics_survive_metrics_write_failures_and_reset_failure(tmp_path, monkeypatch):
    cache = tmp_path / "pending.json"
    store = fetch_cache.PersistentFetchCache(cache, lock_timeout=1.0)
    assert store.put("k", _result("k")) is True
    assert store.record_event("disk_hit", 2) is True
    real_replace = fetch_cache.os.replace

    def fail_metrics(src, dst):
        if str(dst).endswith(".metrics.json"):
            raise OSError(errno.EIO, "disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(fetch_cache.os, "replace", fail_metrics)
    assert store.record_event("memory_hit", 4) is True
    partial = store.get_metrics()
    assert partial["stores"] == 1
    assert partial["events"] == {"disk_hit": 2, "memory_hit": 4}
    assert store.reset_metrics() is False
    assert store.lookup("absent") is None
    still = store.get_metrics()
    assert still["stores"] == 1
    assert still["lookup_misses"] == 1
    assert still["events"] == {"disk_hit": 2, "memory_hit": 4}
    _assert_no_tmp(tmp_path)
    monkeypatch.setattr(fetch_cache.os, "replace", real_replace)
    final = store.get_metrics()
    assert final["stores"] == 1
    assert final["lookup_misses"] == 1
    assert final["events"] == {"disk_hit": 2, "memory_hit": 4}
    on_disk = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["counters"]["stores"] == 1
    assert on_disk["counters"]["lookup_misses"] == 1
    assert on_disk["events"] == {"disk_hit": 2, "memory_hit": 4}
    assert store.lookup("k") is not None
    assert store.get_metrics()["lookup_hits"] == 1
    _assert_no_tmp(tmp_path)


class _FakeFcntl:
    LOCK_EX = 2
    LOCK_NB = 4
    LOCK_UN = 8

    def __init__(self):
        self.calls = []
        self.held = {}
        self.force_busy_attempts = 0

    @staticmethod
    def _key(fd):
        st = os.fstat(fd)
        return (st.st_dev, st.st_ino)

    def flock(self, fd, op):
        self.calls.append((fd, op))
        key = self._key(fd)
        if op == self.LOCK_UN:
            self.held.pop(key, None)
            return
        if op == (self.LOCK_EX | self.LOCK_NB):
            if self.force_busy_attempts > 0:
                self.force_busy_attempts -= 1
                raise OSError(errno.EAGAIN, "busy")
            if key in self.held and self.held[key] != fd:
                raise OSError(errno.EAGAIN, "busy")
            self.held[key] = fd
            return
        raise OSError(errno.EINVAL, "unexpected op")


def test_fake_posix_lock_backend_retry_timeout_and_release(tmp_path, monkeypatch):
    fake = _FakeFcntl()
    monkeypatch.setattr(fetch_cache, "_LOCK_BACKEND", "posix")
    monkeypatch.setattr(fetch_cache, "_fcntl", fake)
    cache = tmp_path / "fake-posix.json"
    store = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.2)
    fake.force_busy_attempts = 2
    started = time.monotonic()
    assert store.put("k", _result("k")) is True
    # Windows 的 monotonic 时钟粒度约 15.6ms，两次 10ms sleep 实测可能略低于 15ms；
    # 只断言确实等待过，不把计时器取整误判为 busy-spin。
    assert time.monotonic() - started >= 0.01
    assert fake.force_busy_attempts == 0
    assert fake.held == {}
    ops = [op for _fd, op in fake.calls]
    assert ops[:3] == [fake.LOCK_EX | fake.LOCK_NB] * 3
    assert ops[-1] == fake.LOCK_UN
    other_fd = os.open(str(store.lock_path), os.O_RDWR)
    try:
        fake.held[_FakeFcntl._key(other_fd)] = other_fd
        fake.calls.clear()
        short = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.08)
        started = time.monotonic()
        assert short.lookup("k") is None
        assert short.put("k2", _result("k2")) is False
        assert short.clear() is None
        held_view = short.get_metrics()
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        assert held_view["lock_timeouts"] == 4
        assert held_view["lookup_misses"] == 1
        assert held_view["store_rejections"] == 1
        assert held_view["stores"] == 1
        assert all(op == (fake.LOCK_EX | fake.LOCK_NB) for _fd, op in fake.calls)
        assert fake.held
    finally:
        fake.held.clear()
        os.close(other_fd)
    assert short.put("k2", _result("k2")) is True
    final = short.get_metrics()
    assert final["lock_timeouts"] == 4
    assert final["lookup_misses"] == 1
    assert final["store_rejections"] == 1
    assert final["stores"] == 2
    assert all(op in (fake.LOCK_EX | fake.LOCK_NB, fake.LOCK_UN) for _fd, op in fake.calls)
    assert fake.held == {}

    class _BrokenFcntl(_FakeFcntl):
        def flock(self, fd, op):
            raise OSError(errno.EINVAL, "unsupported")

    monkeypatch.setattr(fetch_cache, "_fcntl", _BrokenFcntl())
    broken = fetch_cache.PersistentFetchCache(tmp_path / "broken-posix.json", lock_timeout=0.1)
    assert broken.lookup("x") is None
    assert broken.put("x", _result("x")) is False
    view = broken.get_metrics()
    assert view["lookup_misses"] == 1
    assert view["store_rejections"] == 1
    assert view["lock_timeouts"] == 0
    assert view["stores"] == 0
    _assert_no_tmp(tmp_path)


class _FakeMsvcrt:
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self):
        self.calls = []
        self.offsets = []
        self.held = {}
        self.fail_busy = 0
        self.error = None

    @staticmethod
    def _key(fd):
        st = os.fstat(fd)
        return (st.st_dev, st.st_ino)

    def locking(self, fd, mode, nbytes):
        self.calls.append((fd, mode, nbytes))
        self.offsets.append(os.lseek(fd, 0, os.SEEK_CUR))
        assert nbytes == 1
        key = self._key(fd)
        if self.error is not None:
            raise self.error
        if mode == self.LK_UNLCK:
            self.held.pop(key, None)
            return
        if mode == self.LK_NBLCK:
            if self.fail_busy > 0:
                self.fail_busy -= 1
                raise OSError(errno.EACCES, "locked")
            if key in self.held:
                raise OSError(errno.EACCES, "locked")
            self.held[key] = fd
            return
        raise OSError(errno.EINVAL, "unexpected mode")


def test_fake_windows_lock_backend_retry_timeout_and_errors(tmp_path, monkeypatch):
    fake = _FakeMsvcrt()
    monkeypatch.setattr(fetch_cache, "_LOCK_BACKEND", "windows")
    monkeypatch.setattr(fetch_cache, "_msvcrt", fake)
    real_time = fetch_cache.time

    class _FakeLockClock:
        def __init__(self):
            self.now = 1000.0
            self.sleeps: list[float] = []

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.sleeps.append(seconds)
            self.now += seconds

        def __getattr__(self, name):
            return getattr(real_time, name)

    clock = _FakeLockClock()
    monkeypatch.setattr(fetch_cache, "time", clock)
    cache = tmp_path / "fake-win.json"
    store = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.2)
    fake.fail_busy = 2
    assert store.put("k", _result("k")) is True
    # Two busy attempts each wait one deterministic poll interval (never wall clock).
    assert clock.sleeps == [fetch_cache._LOCK_POLL_INTERVAL_SECONDS] * 2
    assert clock.now == 1000.0 + 2 * fetch_cache._LOCK_POLL_INTERVAL_SECONDS
    assert [mode for _fd, mode, _n in fake.calls] == [fake.LK_NBLCK] * 3 + [fake.LK_UNLCK]
    assert all(nbytes == 1 for _fd, _mode, nbytes in fake.calls)
    assert fake.offsets == [0, 0, 0, 0]
    assert fake.held == {}
    other_fd = os.open(str(store.lock_path), os.O_RDWR)
    fake.calls.clear()
    fake.offsets.clear()
    try:
        fake.held[_FakeMsvcrt._key(other_fd)] = other_fd
        short = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.08)
        started = clock.monotonic()
        assert short.lookup("k") is None
        assert short.put("k2", _result("k2")) is False
        held_view = short.get_metrics()
        elapsed = clock.monotonic() - started
        assert elapsed < 1.0
        assert held_view["lock_timeouts"] == 3
        assert held_view["lookup_misses"] == 1
        assert held_view["store_rejections"] == 1
        assert held_view["stores"] == 1
        assert all(mode == fake.LK_NBLCK for _fd, mode, _n in fake.calls)
        assert all(offset == 0 for offset in fake.offsets)
        assert fake.held
    finally:
        fake.held.clear()
        os.close(other_fd)
    assert short.put("k2", _result("k2")) is True
    after_release = short.get_metrics()
    assert after_release["lock_timeouts"] == 3
    assert after_release["stores"] == 2
    assert fake.held == {}
    broken_path = tmp_path / "fake-win-broken.json"
    broken = fetch_cache.PersistentFetchCache(broken_path, lock_timeout=0.05)
    fake.error = OSError(errno.EPERM, "denied")
    assert broken.put("k", _result("k")) is False
    assert broken.lookup("k") is None
    assert not broken_path.exists()
    fake.error = None
    assert broken.put("k", _result("k")) is True
    assert broken.lookup("k") is not None
    _assert_no_tmp(tmp_path)
