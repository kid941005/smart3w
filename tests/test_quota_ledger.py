"""免费搜索额度本地用量账本回归测试。"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import smart3w_quota_ledger as ql

UTC = timezone.utc


@pytest.fixture(autouse=True)
def _isolated_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "config" / "provider_config.json"))
    return tmp_path


def _items(state):
    return {item["key"]: item for item in state["items"]}


def _at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


def test_default_state_exposes_rules_without_writing_accounting_file(_isolated_ledger):
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    state = ql.local_quota_state(now=now)
    ledger_path = ql.quota_ledger_path()
    assert ledger_path == _isolated_ledger / "config" / ql.LEDGER_FILENAME
    assert ledger_path.name == "provider_usage_ledger.json"
    assert not ledger_path.exists()
    assert state["generated_at"] == "2026-12-22T12:00:00+00:00"
    assert state["generated_at_unix"] == int(now.timestamp())
    assert state["readable"] is True and state["error"] == ""
    assert state["estimate_only"] is True and state["official"] is False
    assert state["source"] == "local_ledger"
    assert "非官方" in state["notice"] and "控制台为准" in state["notice"]
    items = _items(state)
    assert list(items) == ["yuanbao", "doubao", "anysearch"]
    yuanbao, doubao, anysearch = items["yuanbao"], items["doubao"], items["anysearch"]
    assert (yuanbao["limit"], yuanbao["period"], yuanbao["timezone"]) == (2000, "month", "Asia/Shanghai")
    assert (doubao["limit"], doubao["period"], doubao["timezone"]) == (500, "month", "Asia/Shanghai")
    assert (anysearch["limit"], anysearch["period"], anysearch["timezone"]) == (2000, "day", "UTC")
    assert "豆包搜索 Fetch" in doubao["label"] and "共享" in doubao["rule_note"]
    assert "500" in doubao["rule_note"]
    assert "自然月" in yuanbao["reset_basis"] and "北京时间" in yuanbao["reset_basis"]
    assert "2000" in anysearch["estimate_note"] or "2,000" in anysearch["rule_note"]
    assert "00:00 UTC" in anysearch["reset_basis"] and "北京时间 08:00" in anysearch["reset_basis"]
    assert doubao["providers"] == ["doubao", "doubao_fetch"]
    for item in items.values():
        assert item["used"] == 0 and item["remaining"] == item["limit"] and item["over_limit"] == 0
        assert item["last_used_at"] is None and item["unit"] == "次"
        assert item["official"] is False and item["estimate_only"] is True and item["source"] == "local_ledger"
        assert item["rule_note"] and item["estimate_note"]
        assert item["period_start"].endswith("+00:00") and item["period_end"].endswith("+00:00")
    # 只读状态与刷新不应创建账本；未使用显示 0 不是伪造的官方余额。
    assert not ledger_path.exists()


def test_record_increments_persists_and_merges_doubao_search_and_fetch_buckets():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    assert ql.record_quota_usage("yuanbao", now=now) is True
    assert ql.record_quota_usage("yuanbao", now=now + timedelta(seconds=5)) is True
    assert ql.record_quota_usage("  DouBao  ", now=now) is True
    assert ql.record_quota_usage("DOUBAO_FETCH", now=now) is True
    assert ql.record_quota_usage("anysearch", now=now) is True
    assert ql.record_quota_usage("deepseek", now=now) is False
    assert ql.record_quota_usage("", now=now) is False
    for bad_count in (0, -1, True, "1", 1.5, None):
        assert ql.record_quota_usage("yuanbao", now=now, count=bad_count) is False
    assert ql.record_quota_usage("unknown", now=now) is False
    state = ql.local_quota_state(now=now + timedelta(seconds=10))
    assert state["readable"] is True
    items = _items(state)
    assert (items["yuanbao"]["used"], items["yuanbao"]["remaining"]) == (2, 1998)
    assert (items["doubao"]["used"], items["doubao"]["remaining"]) == (2, 498)
    assert (items["anysearch"]["used"], items["anysearch"]["remaining"]) == (1, 1999)
    assert items["yuanbao"]["last_used_at"] == (now + timedelta(seconds=5)).isoformat()
    assert items["yuanbao"]["over_limit"] == 0
    saved = json.loads(ql.quota_ledger_path().read_text(encoding="utf-8"))
    assert saved["version"] == ql.LEDGER_VERSION == 1
    assert set(saved["buckets"]) == {"yuanbao", "doubao", "anysearch"}
    assert saved["buckets"]["yuanbao"] == {
        "period_start": "2026-11-30T16:00:00+00:00",
        "used": 2,
        "updated_at": (now + timedelta(seconds=5)).isoformat(),
    }
    assert saved["buckets"]["doubao"]["used"] == 2
    assert saved["buckets"]["anysearch"]["used"] == 1
    assert saved["buckets"]["anysearch"]["period_start"] == "2026-12-22T00:00:00+00:00"
    # 没有任何临时文件遗留，且文件不包含任何凭据/环境信息。
    assert sorted(path.name for path in ql.quota_ledger_path().parent.iterdir()) == sorted(
        [ql.LEDGER_FILENAME, ql.LEDGER_LOCK_FILENAME]
    )
    assert "key" not in json.dumps(saved).lower()


def test_over_limit_clamps_remaining_and_reports_excess():
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    assert ql.record_quota_usage("anysearch", now=now, count=1999) is True
    state = _items(ql.local_quota_state(now=now))["anysearch"]
    assert (state["used"], state["remaining"], state["over_limit"]) == (1999, 1, 0)
    assert ql.record_quota_usage("anysearch", now=now, count=1) is True
    state = _items(ql.local_quota_state(now=now))["anysearch"]
    assert (state["used"], state["remaining"], state["over_limit"]) == (2000, 0, 0)
    assert ql.record_quota_usage("anysearch", now=now, count=3) is True
    state = _items(ql.local_quota_state(now=now))["anysearch"]
    assert (state["used"], state["remaining"], state["over_limit"]) == (2003, 0, 3)
    assert ql.record_quota_usage("anysearch", now=now, count=ql.MAX_RECORDED_USAGE * 2) is True
    state = _items(ql.local_quota_state(now=now))["anysearch"]
    assert state["used"] == ql.MAX_RECORDED_USAGE
    assert state["remaining"] == 0 and state["over_limit"] == ql.MAX_RECORDED_USAGE - 2000
    assert _items(ql.local_quota_state(now=now))["yuanbao"]["used"] == 0


def test_beijing_month_boundaries_for_yuanbao_and_doubao():
    before = _at("2026-11-30T15:59:59+00:00")  # 北京时间 2026-11-30 23:59:59
    assert ql.record_quota_usage("yuanbao", now=before) is True
    assert ql.record_quota_usage("doubao", now=before) is True
    state = _items(ql.local_quota_state(now=before))
    assert state["yuanbao"]["used"] == 1 and state["doubao"]["used"] == 1
    assert state["yuanbao"]["period_start"] == "2026-10-31T16:00:00+00:00"
    assert state["yuanbao"]["period_end"] == "2026-11-30T16:00:00+00:00"
    assert state["yuanbao"]["next_reset_local"] == "2026-12-01 00:00 北京时间"
    after = _at("2026-11-30T16:00:00+00:00")  # 北京时间 2026-12-01 00:00:00
    state = _items(ql.local_quota_state(now=after))
    for key, limit in (("yuanbao", 2000), ("doubao", 500)):
        assert state[key]["used"] == 0 and state[key]["remaining"] == limit and state[key]["last_used_at"] is None
        assert state[key]["period_start"] == "2026-11-30T16:00:00+00:00"
        assert state[key]["period_end"] == "2026-12-31T16:00:00+00:00"
        assert state[key]["next_reset_local"] == "2027-01-01 00:00 北京时间"
    # 新周期首次记录只累计新周期，不带入旧月度已用次数。
    assert ql.record_quota_usage("yuanbao", now=after) is True
    assert _items(ql.local_quota_state(now=after))["yuanbao"]["used"] == 1
    saved = json.loads(ql.quota_ledger_path().read_text(encoding="utf-8"))
    assert saved["buckets"]["yuanbao"]["period_start"] == "2026-11-30T16:00:00+00:00"
    assert saved["buckets"]["yuanbao"]["used"] == 1
    # 豆包桶未被误重置。
    assert saved["buckets"]["doubao"]["period_start"] == "2026-10-31T16:00:00+00:00"
    # 跨年 12 月到次年 1 月。
    new_year = _at("2026-12-31T16:00:00+00:00")
    state = _items(ql.local_quota_state(now=new_year))["doubao"]
    assert state["period_start"] == "2026-12-31T16:00:00+00:00"
    assert state["period_end"] == "2027-01-31T16:00:00+00:00"
    assert state["used"] == 0


def test_anysearch_resets_at_utc_midnight():
    before = _at("2026-12-22T23:59:59+00:00")
    assert ql.record_quota_usage("anysearch", now=before, count=7) is True
    item = _items(ql.local_quota_state(now=before))["anysearch"]
    assert item["used"] == 7 and item["remaining"] == 1993
    assert item["period_start"] == "2026-12-22T00:00:00+00:00"
    assert item["period_end"] == "2026-12-23T00:00:00+00:00"
    assert item["next_reset"] == "2026-12-23T00:00:00+00:00"
    assert item["next_reset_local"] == "2026-12-23 00:00 UTC"
    after = _at("2026-12-23T00:00:00+00:00")
    item = _items(ql.local_quota_state(now=after))["anysearch"]
    assert item["used"] == 0 and item["remaining"] == 2000 and item["last_used_at"] is None
    assert item["period_start"] == "2026-12-23T00:00:00+00:00"
    assert item["period_end"] == "2026-12-24T00:00:00+00:00"
    assert ql.record_quota_usage("anysearch", now=after) is True
    assert _items(ql.local_quota_state(now=after))["anysearch"]["used"] == 1
    # UTC 换日不影响仍在北京时间同一自然月的元宝统计。
    other = ql.record_quota_usage("yuanbao", now=_at("2026-12-22T23:00:00+00:00"))
    assert other is True
    assert _items(ql.local_quota_state(now=after))["yuanbao"]["used"] == 1


def test_naive_now_is_interpreted_as_utc():
    naive = datetime(2026, 12, 22, 8, 0)
    assert ql.record_quota_usage("yuanbao", now=naive) is True
    state = ql.local_quota_state(now=naive)
    assert state["generated_at"] == "2026-12-22T08:00:00+00:00"
    assert _items(state)["yuanbao"]["used"] == 1


@pytest.mark.parametrize(
    "raw",
    [
        "{broken json",
        "[]",
        "null",
        json.dumps({"version": 2, "buckets": {}}),
        json.dumps({"version": True, "buckets": {}}),
        json.dumps({"version": 1, "buckets": []}),
        json.dumps({"version": 1}),
        json.dumps({"version": 1, "buckets": {"yuanbao": "bad"}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "", "used": 1}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": -1}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": True}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": "1"}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": 1.5}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": 1, "updated_at": 5}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "x", "used": 1}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "2026-12-22T00:00:00", "used": 1}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "2026-12-15T00:00:00+00:00", "used": 1}}}),
        json.dumps({"version": 1, "buckets": {"yuanbao": {"period_start": "2026-12-22T00:00:00+00:00", "used": 1}}}),
        json.dumps(
            {
                "version": 1,
                "buckets": {
                    "yuanbao": {"period_start": "2026-11-30T16:00:00+00:00", "used": 1, "updated_at": "not-a-time"}
                },
            }
        ),
        json.dumps(
            {
                "version": 1,
                "buckets": {
                    "yuanbao": {
                        "period_start": "2026-11-30T16:00:00+00:00",
                        "used": 1,
                        "updated_at": "2026-12-22T08:00:00",
                    }
                },
            }
        ),
    ],
)
def test_corrupt_or_invalid_ledger_is_reported_unknown_and_never_overwritten(raw, caplog):
    path = ql.quota_ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    state = ql.local_quota_state(now=now)
    assert state["readable"] is False and state["error"]
    assert state["estimate_only"] is True and state["official"] is False
    assert list(_items(state)) == ["yuanbao", "doubao", "anysearch"]
    for item in _items(state).values():
        assert item["used"] is None and item["remaining"] is None and item["over_limit"] is None
        assert item["last_used_at"] is None
    with caplog.at_level("WARNING"):
        assert ql.record_quota_usage("yuanbao", now=now) is False
    assert "不影响搜索" in caplog.text
    assert path.read_text(encoding="utf-8") == raw
    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(
        [ql.LEDGER_FILENAME, ql.LEDGER_LOCK_FILENAME]
    )


def test_oversized_and_directory_ledgers_fail_closed(_isolated_ledger):
    path = ql.quota_ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b" " * (ql.MAX_LEDGER_BYTES + 1))
    state = ql.local_quota_state()
    assert state["readable"] is False and "过大" in state["error"]
    assert _items(state)["doubao"]["used"] is None
    path.write_text("{}", encoding="utf-8")
    assert ql.record_quota_usage("doubao") is False
    path.unlink()
    path.mkdir()
    state = ql.local_quota_state()
    assert state["readable"] is False and state["error"]
    assert _items(state)["anysearch"]["remaining"] is None
    assert ql.record_quota_usage("anysearch") is False
    assert path.is_dir()


def test_write_failures_return_false_and_do_not_leave_partial_files(monkeypatch, _isolated_ledger, caplog):
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    assert ql.record_quota_usage("yuanbao", now=now) is True
    path = ql.quota_ledger_path()
    original = path.read_bytes()

    real_replace = ql.os.replace

    def fail_replace(src, dst):
        raise PermissionError("simulated replace denial")

    monkeypatch.setattr(ql.os, "replace", fail_replace)
    with caplog.at_level("WARNING"):
        assert ql.record_quota_usage("yuanbao", now=now) is False
    assert path.read_bytes() == original
    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(
        [ql.LEDGER_FILENAME, ql.LEDGER_LOCK_FILENAME]
    )
    assert "不影响搜索" in caplog.text
    monkeypatch.setattr(ql.os, "replace", real_replace)

    def fail_mkdir(self, *args, **kwargs):
        raise PermissionError("simulated mkdir denial")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    with caplog.at_level("WARNING"):
        assert ql.record_quota_usage("yuanbao", now=now) is False
    assert path.read_bytes() == original
    assert _items(ql.local_quota_state(now=now))["yuanbao"]["used"] == 1


def test_concurrent_records_are_not_lost(_isolated_ledger, monkeypatch):
    # 并发测试不依赖主机磁盘 fsync 速度：仅把落盘换成受锁保护的内存字节。
    state = {"data": b""}

    def fake_write_ledger(data):
        state["data"] = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    monkeypatch.setattr(ql, "_write_ledger", fake_write_ledger)

    def fake_read_ledger():
        return ql._validate_ledger(json.loads(state["data"].decode("utf-8"))) if state["data"] else ql._empty_ledger()

    monkeypatch.setattr(ql, "_read_ledger", fake_read_ledger)
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    providers = ["yuanbao"] * 40 + ["doubao"] * 20 + ["anysearch"] * 25
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda name: ql.record_quota_usage(name, now=now), providers))
    assert results == [True] * len(providers)
    items = _items(ql.local_quota_state(now=now))
    assert items["yuanbao"]["used"] == 40 and items["yuanbao"]["remaining"] == 1960
    assert items["doubao"]["used"] == 20 and items["doubao"]["remaining"] == 480
    assert items["anysearch"]["used"] == 25 and items["anysearch"]["remaining"] == 1975
    saved = json.loads(state["data"].decode("utf-8"))
    assert saved["version"] == 1 and saved["buckets"]["yuanbao"]["used"] == 40


def test_real_concurrent_file_writes_keep_valid_json(_isolated_ledger):
    now = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: ql.record_quota_usage("anysearch", now=now), range(18)))
    assert results == [True] * 18
    saved = json.loads(ql.quota_ledger_path().read_text(encoding="utf-8"))
    assert saved["buckets"]["anysearch"]["used"] == 18
    assert _items(ql.local_quota_state(now=now))["anysearch"]["remaining"] == 1982
    assert sorted(entry.name for entry in ql.quota_ledger_path().parent.iterdir()) == sorted(
        [ql.LEDGER_FILENAME, ql.LEDGER_LOCK_FILENAME]
    )


def test_valid_aware_timestamps_are_normalized_to_canonical_utc(_isolated_ledger):
    now = datetime(2026, 12, 22, 8, 0, 45, tzinfo=UTC)
    path = ql.quota_ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "buckets": {
                    "yuanbao": {
                        "period_start": "2026-12-01T00:00:00+08:00",
                        "used": 7,
                        "updated_at": "2026-12-22T16:00:45+08:00",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    item = _items(ql.local_quota_state(now=now))["yuanbao"]
    assert item["used"] == 7 and item["remaining"] == 1993
    assert item["period_start"] == "2026-11-30T16:00:00+00:00"
    assert item["last_used_at"] == "2026-12-22T08:00:45+00:00"
    assert ql.record_quota_usage("yuanbao", now=now) is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["buckets"]["yuanbao"]["period_start"] == "2026-11-30T16:00:00+00:00"
    assert saved["buckets"]["yuanbao"]["updated_at"] == now.isoformat()
    assert saved["buckets"]["yuanbao"]["used"] == 8


def test_posix_permissions_are_owner_only(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX mode bits are not applicable on Windows")
    monkeypatch.setenv("SMART3W_PROVIDER_CONFIG_FILE", str(tmp_path / "config" / "provider_config.json"))
    assert ql.record_quota_usage("yuanbao") is True
    assert ql.quota_ledger_path().stat().st_mode & 0o777 == 0o600
