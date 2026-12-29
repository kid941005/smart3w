"""免费搜索额度的本地用量账本。

官方用量查询不提供实时余额（或完全不提供接口）时，这里只统计 Smart3W 自己确认成功的
上游搜索调用，并按公开免费规则推算剩余次数。它是本地估算，不是服务商官方余额：

* 同一 provider 的所有 Key 与匿名档合并计入同一桶，不按账号区分；
* 其他客户端、其他账号、失败请求、上游计费延迟与免费规则变更都不可见；
* 搜索缓存命中不会走上游，因此不计数；连接测试会真实调用上游，成功时计数；
* 账本保存到 provider_config.json 同目录的 provider_usage_ledger.json，无新增环境变量。

账本损坏或不可读时不会伪造 0：相关桶的已用/剩余返回 None 并在界面标为未知。
任何记录失败都不影响已经成功的搜索响应。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Iterator

from smart3w_cancellation import attempt_cancelled
from smart3w_fetch_cache import (
    DEFAULT_LOCK_TIMEOUT_SECONDS,
    cross_process_file_lock,
    fsync_parent_dir,
)
from smart3w_provider_config import provider_config_path

LOGGER = logging.getLogger(__name__)

LEDGER_VERSION = 1
LEDGER_FILENAME = "provider_usage_ledger.json"
LEDGER_LOCK_FILENAME = ".provider_usage_ledger.lock"
LEDGER_LOCK_TIMEOUT_SECONDS = DEFAULT_LOCK_TIMEOUT_SECONDS
MAX_LEDGER_BYTES = 256 * 1024
MAX_RECORDED_USAGE = 1_000_000_000

UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8), "Asia/Shanghai")
_LEDGER_LOCK = threading.RLock()


@dataclass(frozen=True)
class QuotaRule:
    key: str
    label: str
    providers: tuple[str, ...]
    limit: int
    period: str  # "day" | "month"
    period_label: str
    tz_name: str
    tz: tzinfo
    local_tz_label: str
    reset_basis: str
    rule_note: str
    estimate_note: str


QUOTA_RULES: tuple[QuotaRule, ...] = (
    QuotaRule(
        key="yuanbao",
        label="腾讯元宝搜索",
        providers=("yuanbao",),
        limit=2000,
        period="month",
        period_label="每自然月",
        tz_name="Asia/Shanghai",
        tz=BEIJING,
        local_tz_label="北京时间",
        reset_basis="每自然月 1 日 00:00（北京时间）重置",
        rule_note="全版本通用免费额度：2,000 次/自然月/UIN；同一账号多 Key 共用。限时邀请活动等额外额度不计入本估算。",
        estimate_note="仅统计经 Smart3W 完成并确认成功的元宝搜索；其他客户端或同账号其他应用的使用量未计入。",
    ),
    QuotaRule(
        key="doubao",
        label="豆包搜索 / 豆包搜索 Fetch",
        providers=("doubao", "doubao_fetch"),
        limit=500,
        period="month",
        period_label="每自然月",
        tz_name="Asia/Shanghai",
        tz=BEIJING,
        local_tz_label="北京时间",
        reset_basis="每月 1 日 00:00（北京时间）重置",
        rule_note="豆包搜索 Fetch 与豆包搜索共享同一火山引擎主账号每月 500 次免费额度；不同 API Key 共用，搜索调用也扣减。",
        estimate_note=(
            "Smart3W 当前仅接入豆包搜索，因此只记录经它完成的成功搜索；"
            "豆包搜索 Fetch、其他客户端及同账号其他应用的用量看不到。"
            "部分失败或超时调用仍可能被上游计费，所以剩余次数只是上限估算。"
        ),
    ),
    QuotaRule(
        key="anysearch",
        label="AnySearch",
        providers=("anysearch",),
        limit=2000,
        period="day",
        period_label="每天",
        tz_name="UTC",
        tz=UTC,
        local_tz_label="UTC",
        reset_basis="每日 00:00 UTC（北京时间 08:00）重置",
        rule_note="本估算按 2,000 次/天设定。AnySearch 官方不同套餐或访问档位的额度可能不同（例如匿名、Free 或其他套餐），请以官方控制台为准。",
        estimate_note="仅统计经 Smart3W 发出的 AnySearch 成功调用，所有 Key/匿名档合并；其他客户端、同账号其他 Key 或实例的用量未计入。",
    ),
)

_RULES_BY_KEY: dict[str, QuotaRule] = {rule.key: rule for rule in QUOTA_RULES}
_PROVIDER_TO_BUCKET: dict[str, str] = {
    provider: rule.key for rule in QUOTA_RULES for provider in rule.providers
}

GLOBAL_NOTICE = (
    "本地估算，非官方实时余额：以下只记录 Smart3W 确认成功的上游调用，并按免费额度规则推算剩余。"
    "其他客户端/账号、部分失败或重试调用可能仍被服务商计费，免费规则也可能调整。"
    "多账号或多 UIN 共用本账本时会合并计数，低估各账号实际剩余；请以服务商控制台为准。"
)


class QuotaLedgerError(RuntimeError):
    """本地用量账本无法读取或格式无效。错误信息不包含外部凭据。"""


def quota_ledger_path() -> Path:
    """账本与 provider 配置同目录；容器镜像默认落在 /data/jobs 持久卷。"""
    return provider_config_path().parent / LEDGER_FILENAME


def _as_utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.tzinfo is None:
        return now.replace(tzinfo=UTC)
    return now.astimezone(UTC)


def _period_window(rule: QuotaRule, now: datetime | None = None) -> tuple[datetime, datetime]:
    """返回当前计费周期的 [起点, 下次重置) UTC 时刻。"""
    now_utc = _as_utc(now)
    local = now_utc.astimezone(rule.tz)
    if rule.period == "day":
        start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=1)
    else:
        start_local = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start_local.month == 12:
            end_local = start_local.replace(year=start_local.year + 1, month=1)
        else:
            end_local = start_local.replace(month=start_local.month + 1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def _format_local(moment_utc: datetime, rule: QuotaRule) -> str:
    local = moment_utc.astimezone(rule.tz)
    return f"{local.strftime('%Y-%m-%d %H:%M')} {rule.local_tz_label}"


def _iso_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _empty_ledger() -> dict[str, Any]:
    return {"version": LEDGER_VERSION, "buckets": {}}


def _parse_ledger_time(value: str) -> datetime:
    """账本只接受带时区的 ISO 时间，避免把损坏时间误判为旧周期后归零。"""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise QuotaLedgerError("本地用量账本时间格式无效") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise QuotaLedgerError("本地用量账本时间缺少时区")
    return parsed.astimezone(UTC)


def _validate_bucket(key: str, raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QuotaLedgerError("本地用量账本桶格式无效")
    period_start = raw.get("period_start")
    used = raw.get("used")
    updated_at = raw.get("updated_at", "")
    if not isinstance(period_start, str) or not period_start:
        raise QuotaLedgerError("本地用量账本缺少周期起点")
    if isinstance(used, bool) or not isinstance(used, int) or used < 0 or used > MAX_RECORDED_USAGE:
        raise QuotaLedgerError("本地用量账本已用次数无效")
    if not isinstance(updated_at, str):
        raise QuotaLedgerError("本地用量账本更新时间无效")
    start = _parse_ledger_time(period_start)
    expected_start, _ = _period_window(_RULES_BY_KEY[key], start)
    if start != expected_start:
        raise QuotaLedgerError("本地用量账本周期起点与免费额度规则不符")
    if updated_at:
        updated = _parse_ledger_time(updated_at)
        updated_at = _iso_utc(updated)
    return {"period_start": _iso_utc(start), "used": used, "updated_at": updated_at}


def _validate_ledger(data: object) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise QuotaLedgerError("本地用量账本根节点必须是 JSON 对象")
    version = data.get("version")
    if isinstance(version, bool) or version != LEDGER_VERSION:
        raise QuotaLedgerError("不支持的本地用量账本版本")
    raw_buckets = data.get("buckets")
    if not isinstance(raw_buckets, dict):
        raise QuotaLedgerError("本地用量账本缺少 buckets 对象")
    buckets: dict[str, dict[str, Any]] = {}
    for key, raw in raw_buckets.items():
        if not isinstance(key, str):
            raise QuotaLedgerError("本地用量账本桶名无效")
        if key not in _RULES_BY_KEY:
            # 忽略未来版本可能增加、当前不认识的桶；保留原始结构并由上层重新序列化。
            continue
        buckets[key] = _validate_bucket(key, raw)
    return {"version": LEDGER_VERSION, "buckets": buckets}


def _read_ledger() -> dict[str, Any]:
    path = quota_ledger_path()
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return _empty_ledger()
    except OSError as exc:
        raise QuotaLedgerError(f"无法读取本地用量账本: {exc}") from exc
    if size > MAX_LEDGER_BYTES:
        raise QuotaLedgerError("本地用量账本过大，已拒绝读取")
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise QuotaLedgerError(f"无法读取本地用量账本: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise QuotaLedgerError("本地用量账本不是有效 JSON") from exc
    return _validate_ledger(data)


def _write_ledger(data: dict[str, Any]) -> None:
    path = quota_ledger_path()
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    temp_path = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=f".{LEDGER_FILENAME}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = ""
        fsync_parent_dir(path.parent)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise QuotaLedgerError(f"无法保存本地用量账本: {exc}") from exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


@contextmanager
def _ledger_file_lock(path: Path) -> Iterator[None]:
    """账本读改写期间的跨进程排他锁；失败统一转 QuotaLedgerError 供上层告警降级。"""
    try:
        lock_cm = cross_process_file_lock(
            path,
            lock_path=path.with_name(LEDGER_LOCK_FILENAME),
            timeout=LEDGER_LOCK_TIMEOUT_SECONDS,
        )
        lock_cm.__enter__()
    except Exception as exc:  # noqa: BLE001 - 锁故障不能影响已成功的搜索
        raise QuotaLedgerError(f"无法获取本地用量账本文件锁: {exc}") from exc
    try:
        yield
    finally:
        lock_cm.__exit__(None, None, None)


def record_quota_usage(provider: str, *, now: datetime | None = None, count: int = 1) -> bool:
    """记录一次确认成功的上游调用；失败只记日志并返回 False，不抛出异常。

    provider 必须是纳入本地计量的名称；count 仅用于内部批量补充，默认 1。
    若已有账本损坏，拒绝覆盖（避免把未知用量伪造成 0），等待人工修复或移走账本。
    """
    if attempt_cancelled():
        # 融合等待预算已放弃本次尝试：迟到的成功响应不应计入本地额度。
        return False
    bucket_key = _PROVIDER_TO_BUCKET.get((provider or "").strip().lower())
    if not bucket_key or isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return False
    rule = _RULES_BY_KEY[bucket_key]
    now_utc = _as_utc(now)
    period_start, _ = _period_window(rule, now_utc)
    period_key = _iso_utc(period_start)
    try:
        with _LEDGER_LOCK:
            with _ledger_file_lock(quota_ledger_path()):
                ledger = _read_ledger()
                existing = ledger["buckets"].get(bucket_key)
                used = int(existing["used"]) if existing and existing.get("period_start") == period_key else 0
                ledger["buckets"][bucket_key] = {
                    "period_start": period_key,
                    "used": min(MAX_RECORDED_USAGE, used + count),
                    "updated_at": now_utc.isoformat(),
                }
                _write_ledger(ledger)
        return True
    except QuotaLedgerError as exc:
        LOGGER.warning("Smart3W 本地额度计量未写入（不影响搜索）: %s", exc)
        return False
    except Exception as exc:  # noqa: BLE001 - 本地计量绝不能破坏已成功的搜索响应
        LOGGER.warning("Smart3W 本地额度计量写入异常（不影响搜索）: %s", type(exc).__name__)
        return False


def _quota_item(rule: QuotaRule, ledger: dict[str, Any] | None, now_utc: datetime) -> dict[str, Any]:
    start_utc, end_utc = _period_window(rule, now_utc)
    period_key = _iso_utc(start_utc)
    used: int | None
    last_used_at: str | None = None
    if ledger is None:
        used = None
    else:
        bucket = ledger["buckets"].get(rule.key)
        if bucket and bucket.get("period_start") == period_key:
            used = int(bucket["used"])
            last_used_at = str(bucket.get("updated_at") or "") or None
        else:
            # 本周期还没有记录；上一周期残留不会带入新周期。
            used = 0
    remaining = max(0, rule.limit - used) if used is not None else None
    next_reset = end_utc.astimezone(rule.tz)
    return {
        "key": rule.key,
        "provider": rule.key,
        "providers": list(rule.providers),
        "label": rule.label,
        "limit": rule.limit,
        "used": used,
        "remaining": remaining,
        "over_limit": max(0, used - rule.limit) if used is not None else None,
        "unit": "次",
        "period": rule.period,
        "period_label": rule.period_label,
        "timezone": rule.tz_name,
        "reset_basis": rule.reset_basis,
        "period_start": period_key,
        "period_end": _iso_utc(end_utc),
        "next_reset": next_reset.isoformat(),
        "next_reset_local": _format_local(end_utc, rule),
        "last_used_at": last_used_at,
        "rule_note": rule.rule_note,
        "estimate_note": rule.estimate_note,
        "source": "local_ledger",
        "official": False,
        "estimate_only": True,
    }


def local_quota_state(*, now: datetime | None = None) -> dict[str, Any]:
    """返回 WebUI 展示用的本地免费额度估算；读取失败时已用/剩余为 None。"""
    now_utc = _as_utc(now)
    ledger: dict[str, Any] | None
    readable = True
    error = ""
    try:
        with _LEDGER_LOCK:
            ledger = _read_ledger()
    except QuotaLedgerError as exc:
        ledger = None
        readable = False
        error = str(exc)
    items = [_quota_item(rule, ledger, now_utc) for rule in QUOTA_RULES]
    return {
        "generated_at": now_utc.isoformat(),
        "generated_at_unix": int(now_utc.timestamp()),
        "readable": readable,
        "error": error,
        "estimate_only": True,
        "official": False,
        "source": "local_ledger",
        "notice": GLOBAL_NOTICE,
        "items": items,
    }
