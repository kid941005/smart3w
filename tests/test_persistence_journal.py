"""持久化日志与组提交回归：Provider 健康日志与抓取缓存指标日志。

覆盖日志回放、撕裂尾行、陈旧 generation/token、外部改写失效、阈值压缩、有界 fsync、
并发组提交等待语义、pending 重试，以及失败路径不影响主流程。
"""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import smart3w_fetch_cache as fetch_cache  # noqa: E402
import smart3w_provider_health as health  # noqa: E402
import smart3w_search_providers as sp  # noqa: E402


class _Clock:
    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    for name in (
        "SMART3W_PROVIDER_HEALTH_FILE",
        "SMART3W_PROVIDER_COOLDOWN_MAX",
        fetch_cache.FETCH_CACHE_FILE_ENV,
        "SMART3W_FETCH_CACHE_LOCK_TIMEOUT",
        "SMART3W_FETCH_CACHE_MAX_BYTES",
    ):
        monkeypatch.delenv(name, raising=False)
    health.reset_provider_health()
    yield
    health.reset_provider_health()


def _result(key: str, seq: int = 0) -> dict:
    return {
        "success": True,
        "url": "https://example.invalid/" + key,
        "content": "payload-" + key + "-" + str(seq),
        "headers": {"etag": "e-" + key},
    }


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


# ---------------------------------------------------------------------------
# Provider health journal
# ---------------------------------------------------------------------------


def test_provider_health_journal_replays_across_instances_and_compacts_on_close(tmp_path):
    path = tmp_path / "health.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(str(path), clock=clock)
    key_id = health.key_fingerprint("deepseek", "sk-plain-secret")

    store.record_success("deepseek", key_id)
    first = json.loads(path.read_text(encoding="utf-8"))
    assert set(first) == {"version", "generation", "providers"}
    assert first["generation"] == 1 and not journal.exists()

    error = sp.ProviderError("upstream failed", status=500, provider_message="secret sk-plain-secret")
    store.record_failure("deepseek", key_id, error)
    # 第二次事件只追加日志，不重写主快照。
    assert json.loads(path.read_text(encoding="utf-8")) == first
    raw_journal = journal.read_text(encoding="utf-8")
    assert "sk-plain-secret" not in raw_journal and "internal" not in raw_journal
    lines = [json.loads(line) for line in raw_journal.splitlines()]
    assert len(lines) == 1
    assert lines[0]["g"] == 1 and lines[0]["p"] == "deepseek" and lines[0]["k"] == key_id
    assert "cooldown_until" in lines[0]["e"]

    # 不调用 close 也能由新实例回放日志看到最新状态。
    reloaded = health.ProviderHealthStore(str(path), clock=clock)
    info = reloaded.cooldown_info("deepseek", key_id)
    assert info is not None
    assert info["category"] == health.SERVER_ERROR and info["retry_after_seconds"] == 30.0

    store.close()
    assert not journal.exists()
    compacted = json.loads(path.read_text(encoding="utf-8"))
    assert compacted["generation"] == 2
    assert compacted["providers"]["deepseek"][key_id]["cooldown_until"] == 1030.0
    assert "sk-plain-secret" not in path.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.tmp"))
    # close() 幂等
    store.close()
    assert not journal.exists()


def test_provider_health_journal_torn_tail_and_stale_generation(tmp_path):
    path = tmp_path / "state.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(str(path), clock=clock)
    key_id = health.key_fingerprint("deepseek", "sk-plain-secret")
    store.record_success("deepseek", key_id)
    store.record_failure("deepseek", key_id, sp.ProviderError("rate limited", status=429))
    valid = journal.read_bytes()
    assert valid.endswith(b"\n")

    # 模拟追加中途崩溃留下的撕裂尾行：完整行仍生效，尾行被忽略并在加载后截断。
    journal.write_bytes(valid + b'{"g":1,"p":"deepseek","k":"torn')
    reloaded = health.ProviderHealthStore(str(path), clock=clock)
    info = reloaded.cooldown_info("deepseek", key_id)
    assert info is not None and info["category"] == health.RATE_LIMIT
    assert journal.read_bytes() == valid

    # 后续事件从截断后的有效偏移继续追加，新实例可见。
    clock.now = 1005.0
    reloaded.record_failure("deepseek", key_id, sp.ProviderError("still limited", status=429))
    latest = health.ProviderHealthStore(str(path), clock=clock)
    info2 = latest.cooldown_info("deepseek", key_id)
    assert info2 is not None and info2["category"] == health.RATE_LIMIT
    assert info2["cooldown_until"] == 1065.0

    # 陈旧 generation（快照已前进但日志未清理）整段忽略并截断，不能把旧状态套在快照上。
    journal.write_bytes(
        b'{"g":999,"p":"deepseek","k":"ghost","e":{"last_success_at":1.0}}\n'
        b'{"g":2,"p":"deepseek","k":"ghost2","e":{"last_success_at":2.0}}\n'
    )
    stale = health.ProviderHealthStore(str(path), clock=clock)
    ghost = stale.status("deepseek", ["ghost"])["keys"][0]
    assert "last_success_at" not in ghost
    assert journal.read_bytes() == b""
    stale.record_success("deepseek", "fresh")
    fresh = health.ProviderHealthStore(str(path), clock=clock)
    assert fresh.status("deepseek", ["fresh"])["keys"][0].get("last_success_at") is not None


def test_provider_health_journal_ignores_bad_entries_and_oversized_file(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(str(path), clock=clock)
    key_id = health.key_fingerprint("deepseek", "sk-plain-secret")
    store.record_success("deepseek", key_id)

    # 合法生成号的行也只接受已知安全字段，越权/未知字段不进入状态或后续快照。
    journal.write_text(
        json.dumps(
            {
                "g": 1,
                "p": "deepseek",
                "k": "other",
                "e": {
                    "last_success_at": 1000.0,
                    "cooldown_until": 1099.0,
                    "category": "server_error",
                    "cooldown_seconds": 99.0,
                    "consecutive_failures": 2,
                    "provider_message": "sk-leak-marker",
                    "api_key": "sk-leak-marker",
                    "last_failure_at": "not-a-number",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    loaded = health.ProviderHealthStore(str(path), clock=clock)
    info = loaded.cooldown_info("deepseek", "other")
    assert info is not None and info["category"] == health.SERVER_ERROR and info["retry_after_seconds"] == 99.0
    status_text = json.dumps(loaded.status("deepseek"), ensure_ascii=False)
    assert "sk-leak-marker" not in status_text
    loaded.close()
    assert "sk-leak-marker" not in path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["providers"]["deepseek"]["other"]["consecutive_failures"] == 2

    # 首行损坏（例如撕裂的首条追加）整段忽略，后续事件可重新建立日志。
    journal.write_bytes(b"{not-json\n")
    corrupt = health.ProviderHealthStore(str(path), clock=clock)
    assert corrupt.cooldown_info("deepseek", key_id) is None
    assert journal.read_bytes() == b""
    corrupt.record_failure("deepseek", key_id, sp.ProviderError("limited", status=429))
    assert health.ProviderHealthStore(str(path), clock=clock).cooldown_info("deepseek", key_id) is not None

    # 超过日志上限时整体丢弃并截断，避免异常大文件拖垮加载。
    monkeypatch.setattr(health, "MAX_JOURNAL_FILE_BYTES", 512)
    journal.write_bytes(b"x" * 1024)
    oversized = health.ProviderHealthStore(str(path), clock=clock)
    assert oversized.cooldown_info("deepseek", key_id) is None
    assert not journal.exists()
    oversized.record_failure("deepseek", key_id, sp.ProviderError("limited", status=429))
    assert health.ProviderHealthStore(str(path), clock=clock).cooldown_info("deepseek", key_id) is not None


def test_provider_health_journal_mixed_generations_keep_current_events(tmp_path):
    path = tmp_path / "mixed.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    clock = _Clock(1000.0)
    store = health.ProviderHealthStore(str(path), clock=clock)
    store.record_success("deepseek", "seed")
    store.record_success("deepseek", "kept")
    current = journal.read_bytes()
    stale = b'{"g":0,"p":"deepseek","k":"ghost","e":{"last_success_at":1.0}}\n'
    journal.write_bytes(stale + current)

    # 旧进程在压缩后写下的旧代际行被跳过；其后的当前代际事件仍必须生效。
    loaded = health.ProviderHealthStore(str(path), clock=clock)
    assert "last_success_at" not in loaded.status("deepseek", ["ghost"])["keys"][0]
    assert loaded.status("deepseek", ["kept"])["keys"][0].get("last_success_at") is not None
    assert loaded._journal_clean is False
    # 尚未有下一次持久化时，另一个新实例同样能跳过旧行回放当前代际事件。
    again = health.ProviderHealthStore(str(path), clock=clock)
    assert again.status("deepseek", ["kept"])["keys"][0].get("last_success_at") is not None
    assert "last_success_at" not in again.status("deepseek", ["ghost"])["keys"][0]

    # 下一次事件触发全量压缩：已回放的当前代际事件与本次事件一起进入快照，旧行清除。
    loaded.record_success("deepseek", "fresh")
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["generation"] == 2
    assert set(raw["providers"]["deepseek"]) == {"seed", "kept", "fresh"}
    assert not journal.exists()
    reloaded = health.ProviderHealthStore(str(path), clock=clock)
    assert reloaded.status("deepseek", ["kept", "fresh"])["keys"][1].get("last_success_at") is not None


def test_provider_health_journal_compacts_at_event_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "JOURNAL_COMPACT_EVENTS", 3)
    path = tmp_path / "state.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    store = health.ProviderHealthStore(str(path), clock=_Clock(1000.0))
    store.record_success("p", "seed")
    assert json.loads(path.read_text(encoding="utf-8"))["generation"] == 1
    for i in range(2):
        store.record_success("p", f"k{i}")
        assert journal.exists()
        assert json.loads(path.read_text(encoding="utf-8"))["generation"] == 1
    store.record_success("p", "k2")
    assert not journal.exists()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "generation", "providers"}
    assert raw["generation"] == 2
    assert set(raw["providers"]["p"]) == {"seed", "k0", "k1", "k2"}
    reloaded = health.ProviderHealthStore(str(path))
    for key in ("seed", "k0", "k1", "k2"):
        assert reloaded._providers["p"][key]["last_success_at"] == 1000.0
    assert not list(tmp_path.glob("*.tmp"))


def test_provider_health_group_commit_coalesces_fsync_and_blocks_until_durable(tmp_path, monkeypatch):
    path = tmp_path / "group.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    store = health.ProviderHealthStore(str(path), clock=_Clock(1000.0))
    store.record_success("p", "base")

    real_fsync = health.os.fsync
    entered = [threading.Event(), threading.Event()]
    gates = [threading.Event(), threading.Event()]
    calls: list[int] = []

    def controlled_fsync(fd):
        idx = len(calls)
        calls.append(idx)
        if idx < 2:
            entered[idx].set()
            if not gates[idx].wait(5.0):
                raise TimeoutError("fsync gate was not released")
        return real_fsync(fd)

    monkeypatch.setattr(health.os, "fsync", controlled_fsync)
    done: set[str] = set()
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(key: str):
        try:
            store.record_success("p", key)
            with lock:
                done.add(key)
        except BaseException as exc:  # pragma: no cover - 失败时由断言报告
            errors.append(exc)

    def journal_lines() -> int:
        try:
            return journal.read_bytes().count(b"\n")
        except OSError:
            return 0

    first = threading.Thread(target=worker, args=("k0",))
    first.start()
    assert entered[0].wait(5.0)
    batch_a = [threading.Thread(target=worker, args=(f"k{i}",)) for i in range(1, 4)]
    for thread in batch_a:
        thread.start()
    # 首个 fsync 被阻塞期间，后续线程完成本地追加并等待，不得提前返回。
    assert _wait_until(lambda: journal_lines() == 4)
    assert done == set()
    gates[0].set()
    assert entered[1].wait(5.0)
    batch_b = [threading.Thread(target=worker, args=(f"k{i}",)) for i in range(4, 7)]
    for thread in batch_b:
        thread.start()
    assert _wait_until(lambda: journal_lines() == 7)
    # 第一轮已落盘的 k0 可以返回；其后所有等待者仍被第二轮 fsync 阻塞。
    assert all(f"k{i}" not in done for i in range(1, 7))
    gates[1].set()
    for thread in [first, *batch_a, *batch_b]:
        thread.join(10.0)
        assert not thread.is_alive()
    assert errors == []
    assert done == {f"k{i}" for i in range(7)}
    # 7 次写入被合并为 3 轮 fsync（首条单独一轮，等待者共享后续两轮）。
    assert len(calls) == 3

    store.close()
    assert not journal.exists()
    reloaded = health.ProviderHealthStore(str(path), clock=_Clock(1000.0))
    for i in range(7):
        assert reloaded.status("p", [f"k{i}"])["keys"][0].get("last_success_at") is not None


def test_provider_health_fsync_failure_seals_journal_and_compaction_recovers(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    journal = Path(str(path) + health.JOURNAL_SUFFIX)
    store = health.ProviderHealthStore(str(path), clock=_Clock(1000.0))
    store.record_success("p", "seed")

    real_fsync = health.os.fsync

    def failing_fsync(fd):
        raise OSError(5, "simulated persistent disk I/O error")

    # 持续 fsync 失败：第一轮确认失败后不得继续向日志追加；每个后续事件只尝试快照。
    monkeypatch.setattr(health.os, "fsync", failing_fsync)
    for i in range(300):
        store.record_success("p", f"k{i}")
    assert store._journal_clean is False
    sealed = journal.read_bytes()
    assert sealed.count(b"\n") == 1
    assert len(sealed) < health.MAX_JOURNAL_FILE_BYTES
    assert not list(tmp_path.glob("*.tmp"))
    # 写盘持续失败并不影响进程内冷却/健康状态可用。
    assert store.status("p")["configured_keys"] == 301
    assert store._providers["p"]["k299"]["last_success_at"] == 1000.0

    # 存储恢复后，下次事件先写全量快照并清除旧日志；此前仅在内存中的状态也一并落盘。
    monkeypatch.setattr(health.os, "fsync", real_fsync)
    store.record_success("p", "recovered")
    assert store._journal_clean is True
    assert not journal.exists()
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    assert snapshot["generation"] == 2
    assert len(snapshot["providers"]["p"]) == 302
    assert snapshot["providers"]["p"]["recovered"]["last_success_at"] == 1000.0

    # 恢复后增量日志重新生效，新实例能回放到恢复后的全部状态。
    store.record_success("p", "after")
    assert journal.read_text(encoding="utf-8").count("\n") == 1
    reloaded = health.ProviderHealthStore(str(path), clock=_Clock(1000.0))
    assert len(reloaded._providers["p"]) == 303
    assert reloaded._providers["p"]["k299"]["last_success_at"] == 1000.0
    assert reloaded._providers["p"]["after"]["last_success_at"] == 1000.0


# ---------------------------------------------------------------------------
# Fetch cache metrics journal
# ---------------------------------------------------------------------------


def test_cache_metrics_journal_defers_snapshot_rewrite_for_events_and_put(tmp_path):
    cache = tmp_path / "c.json"
    store = fetch_cache.PersistentFetchCache(cache)
    journal = store.metrics_journal_path
    assert journal == cache.with_name(cache.name + ".metrics.json.journal")

    assert store.put("seed", _result("seed")) is True
    snapshot_before = store.metrics_path.read_bytes()
    assert not journal.exists()
    assert store.lookup("seed") is not None
    assert store.lookup("absent") is None
    assert store.record_event("disk_hit", 2) is True
    assert store.record_event("memory_hit", 3) is True
    assert store.put("second", _result("second")) is True

    # 指标快照完全不变，所有增量都在日志中；entries 仍独立原子落盘。
    assert store.metrics_path.read_bytes() == snapshot_before
    lines = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 5
    tokens = {line["b"] for line in lines}
    assert len(tokens) == 1 and len(next(iter(tokens))) == 16
    assert set(json.loads(store.metrics_path.read_text(encoding="utf-8"))) == {"version", "counters", "events"}
    assert set(json.loads(store.metrics_path.read_text(encoding="utf-8"))["counters"]) == set(fetch_cache.CORE_METRICS)

    view = store.get_metrics()
    assert view["lookup_hits"] == 1 and view["lookup_misses"] == 1 and view["stores"] == 2
    assert view["events"] == {"disk_hit": 2, "memory_hit": 3}
    assert not journal.exists()
    snapshot = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert set(snapshot) == {"version", "counters", "events"}
    assert snapshot["counters"]["lookup_hits"] == 1
    assert snapshot["counters"]["stores"] == 2
    assert snapshot["events"] == {"disk_hit": 2, "memory_hit": 3}
    assert fetch_cache.PersistentFetchCache(cache).get_metrics() == view


def test_cache_metrics_journal_compacts_at_line_and_byte_thresholds(tmp_path, monkeypatch):
    cache = tmp_path / "thresholds.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("k", _result("k")) is True
    journal = store.metrics_journal_path
    before = store.metrics_path.read_bytes()

    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_COMPACT_LINES", 3)
    for _ in range(2):
        assert store.record_event("disk_hit") is True
    assert journal.exists() and store.metrics_path.read_bytes() == before
    assert store.record_event("disk_hit") is True
    assert not journal.exists()
    snapshot = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert set(snapshot) == {"version", "counters", "events"}
    assert snapshot["events"] == {"disk_hit": 3}

    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_COMPACT_LINES", 1000)
    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_COMPACT_BYTES", 10)
    assert store.record_event("memory_hit") is True
    assert not journal.exists()
    snapshot = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert snapshot["events"] == {"disk_hit": 3, "memory_hit": 1}


def test_cache_metrics_journal_bounded_fsync(tmp_path, monkeypatch):
    cache = tmp_path / "fsync.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("k", _result("k")) is True
    journal = store.metrics_journal_path

    real_fsync = fetch_cache.os.fsync
    calls: list[int] = []

    def counting_fsync(fd):
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_FSYNC_LINES", 4)
    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_FSYNC_INTERVAL_SECONDS", 3600.0)
    monkeypatch.setattr(fetch_cache.os, "fsync", counting_fsync)

    for _ in range(5):
        assert store.record_event("memory_hit") is True
    # 5 次追加只在第 4 次触发一次定向 fsync；日志仍在，快照未重写。
    assert len(calls) == 1
    assert journal.read_text(encoding="utf-8").count("\n") == 5

    view = store.get_metrics()
    assert view["events"] == {"memory_hit": 5}
    assert not journal.exists()
    assert json.loads(store.metrics_path.read_text(encoding="utf-8"))["events"] == {"memory_hit": 5}


def test_cache_metrics_journal_fsync_failure_does_not_duplicate_counts(tmp_path, monkeypatch):
    cache = tmp_path / "fsync-fail.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("k", _result("k")) is True
    journal = store.metrics_journal_path
    assert not journal.exists()
    real_fsync = fetch_cache.os.fsync

    def failing_journal_fsync(fd):
        raise OSError("fsync failed")

    # 每次追加都请求 fsync；整行已写入后 fsync 报错，不能把同一增量再记入 pending。
    monkeypatch.setattr(fetch_cache, "METRICS_JOURNAL_FSYNC_LINES", 1)
    monkeypatch.setattr(fetch_cache.os, "fsync", failing_journal_fsync)
    assert store.record_event("disk_hit", 2) is True
    assert journal.exists() and journal.read_text(encoding="utf-8").count("\n") == 1
    pending_c, pending_e = store._state().pending_view()
    assert not pending_c and not pending_e

    monkeypatch.setattr(fetch_cache.os, "fsync", real_fsync)
    view = store.get_metrics()
    assert view["stores"] == 1
    assert view["events"] == {"disk_hit": 2}
    assert not journal.exists()
    snapshot = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert snapshot["events"] == {"disk_hit": 2}
    assert store.get_metrics()["events"] == {"disk_hit": 2}


def test_cache_metrics_journal_torn_tail_stale_token_and_external_overwrite(tmp_path):
    cache = tmp_path / "recovery.json"
    store = fetch_cache.PersistentFetchCache(cache)
    journal = store.metrics_journal_path
    assert store.put("seed", _result("seed")) is True
    assert store.record_event("disk_hit", 2) is True
    valid = journal.read_bytes()

    # 撕裂尾行被忽略，读数时把有效日志压缩进快照并删除日志。
    journal.write_bytes(valid + b'{"b":"torn","c":{"lookup_hits":99')
    view = fetch_cache.PersistentFetchCache(cache).get_metrics()
    assert view["lookup_hits"] == 0 and view["stores"] == 1
    assert view["events"] == {"disk_hit": 2}
    assert not journal.exists()
    assert json.loads(store.metrics_path.read_text(encoding="utf-8"))["events"] == {"disk_hit": 2}

    # 外部改写指标快照后，原 token 的日志失效，不叠加到新快照上。
    assert store.record_event("memory_hit", 4) is True
    assert journal.exists()
    store.metrics_path.write_text(
        json.dumps({"version": 1, "counters": {"stores": 7}, "events": {"http_304": 2}}),
        encoding="utf-8",
    )
    view2 = store.get_metrics()
    assert view2["stores"] == 7 and view2["events"] == {"http_304": 2}
    assert view2["lookup_hits"] == 0
    assert not journal.exists()

    # 手工写入未知 token 的日志行同样被忽略并清理。
    journal.write_text(
        json.dumps({"b": "0000000000000000", "c": {"lookup_hits": 50}, "e": {"disk_hit": 50}}) + "\n",
        encoding="utf-8",
    )
    view3 = store.get_metrics()
    assert view3["lookup_hits"] == 0 and view3["events"] == {"http_304": 2}
    assert not journal.exists()

    # 后续事件绑定当前快照 token，读取时合并。
    assert store.lookup("seed") is not None
    assert store.record_event("memory_hit") is True
    view4 = store.get_metrics()
    assert view4["lookup_hits"] == 1
    assert view4["events"] == {"http_304": 2, "memory_hit": 1}


def test_cache_metrics_journal_corruption_recovery(tmp_path):
    cache = tmp_path / "corrupt.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("seed", _result("seed")) is True
    assert store.record_event("disk_hit", 3) is True
    assert store.metrics_journal_path.exists()

    store.metrics_path.write_bytes(b"{broken")
    view = store.get_metrics()
    assert all(view[name] == 0 for name in fetch_cache.CORE_METRICS)
    assert view["events"] == {}
    assert not store.metrics_journal_path.exists()

    assert store.record_event("disk_hit") is True
    disk = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert set(disk) == {"version", "counters", "events"}
    assert disk["events"] == {"disk_hit": 1}
    assert store.get_metrics()["events"] == {"disk_hit": 1}


def test_cache_metrics_journal_append_failure_keeps_pending_and_recovers(tmp_path):
    cache = tmp_path / "pending.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("seed", _result("seed")) is True
    journal = store.metrics_journal_path
    journal.mkdir()

    assert store.record_event("memory_hit", 4) is True
    partial = store.get_metrics()
    assert partial["stores"] == 1
    assert partial["events"] == {"memory_hit": 4}
    assert json.loads(store.metrics_path.read_text(encoding="utf-8"))["events"] == {}

    journal.rmdir()
    recovered = store.get_metrics()
    assert recovered["events"] == {"memory_hit": 4}
    final = store.get_metrics()
    assert final["events"] == {"memory_hit": 4}
    on_disk = json.loads(store.metrics_path.read_text(encoding="utf-8"))
    assert on_disk["events"] == {"memory_hit": 4}
    assert on_disk["counters"]["stores"] == 1
    assert not journal.exists()


def test_cache_metrics_journal_concurrent_instances_do_not_lose_events(tmp_path):
    cache = tmp_path / "concurrent.json"
    seed = fetch_cache.PersistentFetchCache(cache)
    assert seed.put("seed", _result("seed")) is True

    workers = 8
    per_worker = 10
    barrier = threading.Barrier(workers)
    errors: list[BaseException] = []

    def worker():
        try:
            store = fetch_cache.PersistentFetchCache(cache, lock_timeout=5.0)
            barrier.wait(10.0)
            for _ in range(per_worker):
                assert store.record_event("memory_hit") is True
        except BaseException as exc:  # pragma: no cover - 失败时由断言报告
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30.0)
        assert not thread.is_alive()
    assert errors == []

    view = fetch_cache.PersistentFetchCache(cache).get_metrics()
    assert view["events"] == {"memory_hit": workers * per_worker}
    assert view["stores"] == 1
    assert view["lock_timeouts"] == 0
    disk = json.loads(seed.metrics_path.read_text(encoding="utf-8"))
    assert set(disk) == {"version", "counters", "events"}
    assert disk["events"] == {"memory_hit": workers * per_worker}
    assert disk["counters"]["stores"] == 1
    assert not seed.metrics_journal_path.exists()


def test_cache_metrics_journal_reset_and_clear_semantics(tmp_path):
    cache = tmp_path / "clear.json"
    store = fetch_cache.PersistentFetchCache(cache)
    assert store.put("seed", _result("seed")) is True
    assert store.record_event("disk_hit", 2) is True
    assert store.metrics_journal_path.exists()

    assert store.reset_metrics() is True
    assert not store.metrics_journal_path.exists()
    zero = store.get_metrics()
    assert zero["events"] == {}
    assert all(zero[name] == 0 for name in fetch_cache.CORE_METRICS)

    assert store.record_event("memory_hit", 3) is True
    assert store.metrics_journal_path.exists()
    store.clear()
    assert not cache.exists()
    assert store.metrics_path.exists() and store.metrics_journal_path.exists()
    assert store.get_metrics()["events"] == {"memory_hit": 3}
    assert not store.metrics_journal_path.exists()

    assert store.record_event("disk_hit") is True
    store.clear(reset_metrics=True)
    assert not cache.exists()
    assert not store.metrics_path.exists()
    assert not store.metrics_journal_path.exists()
    cleared = store.get_metrics()
    assert cleared["events"] == {}
    assert all(cleared[name] == 0 for name in fetch_cache.CORE_METRICS)
