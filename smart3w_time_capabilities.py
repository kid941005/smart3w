r"""统一的时间窗口与 provider 时间过滤能力描述。

本模块只做纯计算：解析相对/固定时间约束、合并查询中的绝对 after/before，
并为 provider 层生成时间参数与诚实的能力等级（exact / approximate / unsupported）。

约定：
- 固定档：day / week / month / year（按 1 / 7 / 30 / 365 天计，保持 v2.18.0 语义）。
- 自定义相对档：^(\d+)(h|d|w|mo|y)$；h=小时，d=天，w=周，mo=30 天，y=365 天。
  不接受含义模糊的 m。
- 显式 after/before 边界优先于 time_range：只要给出了任一绝对边界，就使用显式的
  after/before，不再用相对时间范围截断（保留既有 Exa 请求映射的行为）。
- 所有时间均按 UTC 处理；仅日期精度的边界按当日 00:00:00 至 23:59:59 解释。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from smart3w_dates import normalize_published_at
from smart3w_provider_meta import PROVIDER_ORDER
from smart3w_query import ParsedQuery

TIME_RANGE_DAYS: dict[str, int] = {"day": 1, "week": 7, "month": 30, "year": 365}
RELATIVE_UNIT_SECONDS: dict[str, int] = {
    "h": 60 * 60,
    "d": 24 * 60 * 60,
    "w": 7 * 24 * 60 * 60,
    "mo": 30 * 24 * 60 * 60,
    "y": 365 * 24 * 60 * 60,
}
RELATIVE_TIME_RE = re.compile(r"^(\d+)(h|d|w|mo|y)$")
_DAY_SECONDS = 24 * 60 * 60

TAVILY_TIME_RANGE = frozenset(TIME_RANGE_DAYS)
FIRECRAWL_TBS = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}
YUANBAO_FRESHNESS = {"day": "d1", "week": "d7", "month": "m1", "year": "y1"}
BRAVE_FRESHNESS = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
DOUBAO_TIME_RANGES = {"day": "OneDay", "week": "OneWeek", "month": "OneMonth", "year": "OneYear"}
PROVIDER_TIME_NAMES = frozenset(PROVIDER_ORDER)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _now_utc(now: datetime | None) -> datetime:
    return _utc(now) or datetime.now(timezone.utc)


@dataclass(frozen=True)
class TimeWindow:
    """一个规范化的时间窗口。

    kind: none / fixed / relative / absolute / mixed。
    from_absolute=True 表示实际边界来自显式 after/before（此时 time_range 仅保留在
    canonical 中供说明，不参与边界计算）。
    """

    after: datetime | None = None
    before: datetime | None = None
    canonical: str = ""
    kind: str = "none"
    fixed_range: str = ""
    duration_seconds: int | None = None
    from_absolute: bool = False

    @property
    def active(self) -> bool:
        return self.after is not None or self.before is not None

    @property
    def inverted(self) -> bool:
        return self.after is not None and self.before is not None and self.after > self.before


def parse_time_range(value: str | TimeWindow | None, *, now: datetime | None = None) -> TimeWindow | None:
    """解析固定档或自定义相对档；空值/非法值/0 时长返回 None。"""
    if isinstance(value, TimeWindow):
        return value
    if not isinstance(value, str):
        return None
    token = value.strip().lower()
    if not token:
        return None
    current = _now_utc(now)
    days = TIME_RANGE_DAYS.get(token)
    if days is not None:
        duration = days * _DAY_SECONDS
        try:
            after = current - timedelta(seconds=duration)
        except (OverflowError, ValueError):
            return None
        return TimeWindow(
            after=after,
            before=current,
            canonical=token,
            kind="fixed",
            fixed_range=token,
            duration_seconds=duration,
            from_absolute=False,
        )
    match = RELATIVE_TIME_RE.fullmatch(token)
    if match is None:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    if amount <= 0:
        return None
    duration = amount * RELATIVE_UNIT_SECONDS[unit]
    try:
        after = current - timedelta(seconds=duration)
    except (OverflowError, ValueError):
        return None
    return TimeWindow(
        after=after,
        before=current,
        canonical=f"{amount}{unit}",
        kind="relative",
        duration_seconds=duration,
        from_absolute=False,
    )


def normalize_time_range(value: str | TimeWindow | None) -> str:
    """把输入归一为规范字符串；空值或非法值返回空字符串（不抛异常）。"""
    if isinstance(value, TimeWindow):
        return value.canonical if value.kind in {"fixed", "relative", "mixed"} else ""
    parsed = parse_time_range(value)
    return parsed.canonical if parsed is not None else ""


def validate_time_range(value: str | TimeWindow | None, *, allow_empty: bool = True) -> str:
    """校验并归一 time_range；非法值抛 ValueError（供 API 参数校验使用）。"""
    raw = "" if value is None else (value if isinstance(value, str) else getattr(value, "canonical", ""))
    token = normalize_time_range(value)
    if token or not str(raw).strip():
        if allow_empty or token:
            return token
    if token:
        return token
    raise ValueError("time_range 必须是 day/week/month/year，或 <数字><h|d|w|mo|y>（如 12h、3d、2w、2mo）")


def time_window(
    parsed: ParsedQuery | Any, time_range: str | TimeWindow | None, *, now: datetime | None = None
) -> TimeWindow | None:
    """合并 ParsedQuery 的绝对边界与 time_range；没有任何时间约束时返回 None。"""
    explicit_after = _utc(getattr(parsed, "after", None))
    explicit_before = _utc(getattr(parsed, "before", None))
    token = normalize_time_range(time_range)
    relative = parse_time_range(token, now=now) if token else None
    if explicit_after is None and explicit_before is None and relative is None:
        return None
    if explicit_after is not None or explicit_before is not None:
        return TimeWindow(
            after=explicit_after,
            before=explicit_before,
            canonical=token,
            kind="mixed" if token else "absolute",
            fixed_range=relative.fixed_range if relative is not None else "",
            duration_seconds=relative.duration_seconds if relative is not None else None,
            from_absolute=True,
        )
    assert relative is not None
    return relative


def _bucket_for_duration(seconds: float) -> str:
    if seconds <= 0:
        return ""
    # 取能覆盖请求窗口的最小固定档，避免把 10 天塞进 7 天的 week 档而悄悄丢结果。
    if seconds <= _DAY_SECONDS:
        return "day"
    if seconds <= 7 * _DAY_SECONDS:
        return "week"
    if seconds <= 30 * _DAY_SECONDS:
        return "month"
    if seconds <= 365 * _DAY_SECONDS:
        return "year"
    return ""


def approximate_fixed_range(value: TimeWindow | str | int | float | None) -> str:
    """为只支持固定档的 provider 选择近似桶 day/week/month/year，无法诚实映射时返回 ""。

    自定义相对时长会向上放宽到可覆盖它的最小固定档，超过一年无法覆盖时返回 ""；
    绝对窗口必须同时有 after/before 且跨度在 365 天内才映射，单边界绝对窗口返回 ""。
    """
    if isinstance(value, TimeWindow):
        window: TimeWindow | None = value
    elif isinstance(value, bool):
        return ""
    elif isinstance(value, (int, float)):
        return _bucket_for_duration(float(value)) if value > 0 else ""
    elif isinstance(value, str):
        token = normalize_time_range(value)
        window = parse_time_range(token) if token else None
    else:
        window = None
    if window is None or window.inverted or not window.active:
        return ""
    if not window.from_absolute:
        if window.kind == "fixed" and window.canonical in TIME_RANGE_DAYS:
            return window.canonical
        if window.duration_seconds is not None:
            return _bucket_for_duration(window.duration_seconds)
        if window.fixed_range:
            return window.fixed_range
        return ""
    if window.after is None or window.before is None:
        return ""
    span = (window.before - window.after).total_seconds()
    return _bucket_for_duration(span)


def published_in_time_window(published_at: object, window: TimeWindow | None) -> bool:
    """判断结果发布时间是否落在窗口内；用于匿名 Exa 等客户端后过滤。

    window 为 None/无边界时返回 True；无日期或无法解析的发布时间在存在约束时返回 False。
    仅日期精度的时间戳按保守重叠处理：与窗口有任意一天重叠即保留，避免误删边界当天的结果。
    """
    if window is None or not window.active:
        return True
    if not isinstance(published_at, str) or not published_at.strip():
        return False
    normalized = normalize_published_at(published_at)
    if not normalized:
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
        try:
            day_start = datetime.strptime(normalized, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        day_end = day_start + timedelta(days=1)
        if window.after is not None and day_end <= window.after:
            return False
        if window.before is not None and day_start > window.before:
            return False
        return True
    try:
        published = _utc(datetime.fromisoformat(normalized.replace("Z", "+00:00")))
    except ValueError:
        return False
    if published is None:
        return False
    if window.after is not None and published < window.after:
        return False
    if window.before is not None and published > window.before:
        return False
    return True


def _coerce_window(value: TimeWindow | str | None) -> TimeWindow | None:
    if isinstance(value, TimeWindow):
        return value
    if isinstance(value, str):
        return parse_time_range(value)
    return None


def _date_utc(value: datetime) -> str:
    return _utc(value).strftime("%Y-%m-%d")  # type: ignore[union-attr]


def _iso_utc(value: datetime) -> str:
    return _utc(value).isoformat(timespec="seconds").replace("+00:00", "Z")  # type: ignore[union-attr]


def tavily_time_params(value: TimeWindow | str | None) -> dict[str, str]:
    """Tavily: 绝对边界 -> start_date/end_date(YYYY-MM-DD)；相对/固定 -> time_range 固定档。"""
    window = _coerce_window(value)
    if window is None or window.inverted or not window.active:
        return {}
    if window.from_absolute:
        params: dict[str, str] = {}
        if window.after is not None:
            params["start_date"] = _date_utc(window.after)
        if window.before is not None:
            params["end_date"] = _date_utc(window.before)
        return params
    if window.kind == "fixed" and window.canonical in TAVILY_TIME_RANGE:
        return {"time_range": window.canonical}
    bucket = approximate_fixed_range(window)
    return {"time_range": bucket} if bucket else {}


def firecrawl_tbs(value: TimeWindow | str | None) -> str:
    """Firecrawl: 固定档 -> qdr:d/w/m/y；自定义/绝对 -> cdr:1 自定义日期范围。

    绝对边界可只给 after（cd_min）或只给 before（cd_max）；日期使用 M/D/YYYY。
    自定义相对窗口 <=1 天映射 qdr:d，超过 1 天用相对当前 UTC 的具体日期范围。
    """
    window = _coerce_window(value)
    if window is None or window.inverted or not window.active:
        return ""
    if window.from_absolute:
        parts: list[str] = []
        if window.after is not None:
            parts.append(f"cd_min:{_firecrawl_date(window.after)}")
        if window.before is not None:
            parts.append(f"cd_max:{_firecrawl_date(window.before)}")
        return f"cdr:1,{','.join(parts)}" if parts else ""
    if window.kind == "fixed" and window.canonical in FIRECRAWL_TBS:
        return FIRECRAWL_TBS[window.canonical]
    if window.kind == "relative":
        if window.duration_seconds is not None and window.duration_seconds <= _DAY_SECONDS:
            return "qdr:d"
        if window.after is not None and window.before is not None:
            return f"cdr:1,cd_min:{_firecrawl_date(window.after)},cd_max:{_firecrawl_date(window.before)}"
    return ""


def _firecrawl_date(value: datetime) -> str:
    dt = _utc(value)
    assert dt is not None
    return f"{dt.month}/{dt.day}/{dt.year}"


def exa_time_params(value: TimeWindow | str | None) -> dict[str, str]:
    """Exa REST: 按存在的边界映射 startPublishedDate/endPublishedDate（UTC ISO8601）。"""
    window = _coerce_window(value)
    if window is None or window.inverted:
        return {}
    params: dict[str, str] = {}
    if window.after is not None:
        params["startPublishedDate"] = _iso_utc(window.after)
    if window.before is not None:
        params["endPublishedDate"] = _iso_utc(window.before)
    return params


def doubao_time_range(value: TimeWindow | str | None, *, now: datetime | None = None) -> str:
    """豆包 TimeRange：固定档用 OneDay/...；可构造具体日期范围时用 YYYY-MM-DD..YYYY-MM-DD。

    - 同时有 after/before：直接日期范围。
    - 只有 after：以当前 UTC 日期作为上界，构造 after..today；若 after 晚于今天则不下发。
    - 只有 before：无法诚实构造起点，不下发。
    """
    window = _coerce_window(value)
    if window is None or window.inverted or not window.active:
        return ""
    if not window.from_absolute and window.kind == "fixed" and window.canonical in DOUBAO_TIME_RANGES:
        return DOUBAO_TIME_RANGES[window.canonical]
    after, before = window.after, window.before
    if after is not None and before is not None:
        return f"{_date_utc(after)}..{_date_utc(before)}"
    if after is not None:
        today = _now_utc(now).date()
        if _utc(after).date() > today:  # type: ignore[union-attr]
            return ""
        return f"{_date_utc(after)}..{today.isoformat()}"
    return ""


def brave_freshness(value: TimeWindow | str | None) -> str:
    """Brave freshness：固定档精确映射 pd/pw/pm/py；其余映射近似固定桶，无法映射返回 ""。"""
    window = _coerce_window(value)
    if window is None:
        return ""
    bucket = (
        window.canonical if (not window.from_absolute and window.kind == "fixed") else approximate_fixed_range(window)
    )
    return BRAVE_FRESHNESS.get(bucket, "")


def yuanbao_freshness(value: TimeWindow | str | None) -> str:
    """元宝 Freshness：固定档 d1/d7/m1/y1；其余映射近似固定桶，无法映射返回 ""。"""
    window = _coerce_window(value)
    if window is None:
        return ""
    bucket = (
        window.canonical if (not window.from_absolute and window.kind == "fixed") else approximate_fixed_range(window)
    )
    return YUANBAO_FRESHNESS.get(bucket, "")


def searxng_time_range(value: TimeWindow | str | None) -> str:
    """SearXNG 只接受 day/week/month/year；返回近似固定档，无法映射返回 ""。"""
    window = _coerce_window(value)
    if window is None or window.inverted or not window.active:
        return ""
    if not window.from_absolute and window.kind == "fixed" and window.canonical in TIME_RANGE_DAYS:
        return window.canonical
    return approximate_fixed_range(window)


def deepseek_time_after(value: TimeWindow | str | None, now: datetime | None = None) -> str:
    """DeepSeek after: 日期值；支持固定档与自定义相对时长，绝对边界由原始查询操作符处理。"""
    if isinstance(value, TimeWindow):
        window: TimeWindow | None = value
    else:
        token = normalize_time_range(value)
        window = parse_time_range(token, now=now) if token else None
    if window is None or window.from_absolute or window.inverted or window.after is None:
        return ""
    return _utc(window.after).date().isoformat()  # type: ignore[union-attr]


def _exa_access_mode(access_mode: str | None) -> str:
    normalized = (access_mode or "").strip().lower()
    if normalized in {"anonymous", "keyless"}:
        return "anonymous"
    if normalized in {"authenticated", "keyed"}:
        return "authenticated"
    try:
        from smart3w_search_providers import PROVIDERS

        provider = PROVIDERS.get("exa")
        return "authenticated" if provider is not None and provider.api_keys() else "anonymous"
    except Exception:  # noqa: BLE001 - 能力判断不因 provider 导入失败而崩
        return "anonymous"


def _explicit_note(window: TimeWindow) -> str:
    if window.kind == "mixed":
        return " 显式 after/before 优先，随附的 time_range 被忽略。"
    return ""


def time_filter_capability(
    name: str,
    parsed: ParsedQuery | Any,
    time_range: str | TimeWindow | None,
    *,
    access_mode: str | None = None,
) -> dict[str, Any]:
    """返回 provider 对当前时间约束的能力描述：level/supports/fields/notes。

    access_mode 仅影响 Exa：authenticated 使用 REST 精确起止参数；anonymous 使用公共
    MCP，无服务端日期参数，只能在客户端按结果发布时间近似后过滤。access_mode 省略时
    根据 Exa 当前是否配置了真实 key 推断。
    """
    provider = (name or "").strip().lower()
    window = time_window(parsed, time_range)

    def result(level: str, fields: list[str], notes: str) -> dict[str, Any]:
        return {
            "level": level,
            "supports": level != "unsupported",
            "fields": fields,
            "notes": notes,
        }

    if window is None:
        return result("exact", [], "未指定时间过滤约束。")
    if window.inverted:
        return result("unsupported", [], "时间窗口为空（after 晚于 before），不下发时间过滤。")
    explicit = window.from_absolute
    token_note = _explicit_note(window)

    if provider == "exa":
        mode = _exa_access_mode(access_mode)
        if mode == "anonymous":
            return result(
                "approximate",
                [],
                "Exa 匿名公共 MCP（web_search_exa）没有日期参数；仅按结果的 Published 在客户端后过滤，"
                "无日期或窗外结果会被丢弃；发布日期只有天精度，sub-day 窗口为近似。",
            )
        params = exa_time_params(window)
        fields: list[str] = [key for key in ("startPublishedDate", "endPublishedDate") if key in params]
        return result(
            "exact",
            fields,
            "Exa REST 使用 startPublishedDate/endPublishedDate（UTC ISO8601）按发布时间精确过滤。" + token_note,
        )

    if provider == "tavily":
        params = tavily_time_params(window)
        if explicit:
            fields = [key for key in ("start_date", "end_date") if key in params]
            return result(
                "exact",
                fields,
                "Tavily 使用 start_date/end_date（UTC 日期 YYYY-MM-DD）过滤，日期精度。" + token_note,
            )
        if window.kind == "fixed" and window.canonical in TAVILY_TIME_RANGE:
            return result("exact", ["time_range"], "Tavily 原生支持 time_range=day/week/month/year。")
        bucket = params.get("time_range", "")
        if bucket:
            return result(
                "approximate",
                ["time_range"],
                f"自定义相对窗口 {window.canonical} 无原生长度，映射到最接近的固定档 time_range={bucket}，"
                "覆盖范围可能放宽。",
            )
        return result("unsupported", [], "Tavily 无法映射当前时间窗口，不下发时间过滤。")

    if provider == "firecrawl":
        tbs = firecrawl_tbs(window)
        if explicit:
            if not tbs:
                return result("unsupported", [], "Firecrawl 无可用日期范围，不下发 tbs。")
            fields = (
                ["tbs"]
                + (["cd_min"] if window.after is not None else [])
                + (["cd_max"] if window.before is not None else [])
            )
            return result(
                "exact",
                fields,
                "Firecrawl 使用 tbs=cdr:1,cd_min/cd_max（UTC 日期，M/D/YYYY）自定义日期范围；纯绝对边界按日精确。"
                + token_note,
            )
        if window.kind == "fixed" and window.canonical in FIRECRAWL_TBS:
            return result(
                "exact", ["tbs"], f"Firecrawl 原生支持 tbs={FIRECRAWL_TBS[window.canonical]}（{window.canonical}）。"
            )
        if tbs == "qdr:d":
            return result(
                "approximate",
                ["tbs"],
                f"自定义相对窗口 {window.canonical}（不超过 1 天）近似映射到 tbs=qdr:d，覆盖范围可能放宽。",
            )
        if tbs.startswith("cdr:1,"):
            return result(
                "approximate",
                ["tbs", "cd_min", "cd_max"],
                f"自定义相对窗口 {window.canonical} 换算为当前 UTC 日期范围 cdr:1,cd_min/cd_max；"
                "日期只有天精度，实际范围可能多包含边界日的部分时段。",
            )
        return result("unsupported", [], "Firecrawl 无法映射当前相对窗口，不下发 tbs。")

    if provider == "yuanbao":
        if not explicit and window.kind == "fixed" and window.canonical in YUANBAO_FRESHNESS:
            return result("exact", ["Freshness"], "元宝 Freshness 原生支持 d1/d7/m1/y1，与固定档一一对应。")
        freshness = yuanbao_freshness(window)
        if freshness:
            return result(
                "approximate",
                ["Freshness"],
                f"元宝 Freshness 仅支持 d1/d7/m1/y1；当前窗口近似映射到 Freshness={freshness}，"
                "相对/绝对边界被扩大到最近固定桶，无法精确表达。" + token_note,
            )
        return result(
            "unsupported",
            [],
            "元宝 Freshness 仅支持 d1/d7/m1/y1，无法表达当前单边界或超长绝对窗口，将不下发时间过滤。" + token_note,
        )

    if provider == "brave":
        if not explicit and window.kind == "fixed" and window.canonical in BRAVE_FRESHNESS:
            return result("exact", ["freshness"], "Brave freshness 原生支持 pd/pw/pm/py，与固定档一一对应。")
        freshness = brave_freshness(window)
        if freshness:
            return result(
                "approximate",
                ["freshness"],
                f"Brave freshness 仅支持 pd/pw/pm/py；当前窗口近似映射到 freshness={freshness}，实际范围可能放宽。"
                + token_note,
            )
        return result(
            "unsupported",
            [],
            "Brave freshness 仅支持 pd/pw/pm/py，无法为当前单边界或超长绝对窗口选择诚实映射，不下发过滤。" + token_note,
        )

    if provider == "doubao":
        if not explicit and window.kind == "fixed" and window.canonical in DOUBAO_TIME_RANGES:
            return result(
                "exact",
                ["TimeRange"],
                "豆包 TimeRange 原生支持 OneDay/OneWeek/OneMonth/OneYear，与固定档一一对应。",
            )
        mapped = doubao_time_range(window)
        if not mapped:
            return result(
                "unsupported",
                [],
                "豆包 TimeRange 仅支持固定档或 YYYY-MM-DD..YYYY-MM-DD；当前仅 before 或 after 晚于今天时"
                "无法诚实构造日期范围，将不下发时间过滤。" + token_note,
            )
        if explicit and window.after is not None and window.before is not None:
            return result(
                "exact",
                ["TimeRange"],
                f"豆包 TimeRange 使用 {mapped}（UTC 日期范围）映射 after/before，日期精度。" + token_note,
            )
        if explicit and window.after is not None:
            return result(
                "approximate",
                ["TimeRange"],
                f"豆包 TimeRange 在仅给 after 时以今天为上界构造 {mapped}；日期精度，上界为推导值。" + token_note,
            )
        return result(
            "approximate",
            ["TimeRange"],
            f"豆包 TimeRange 没有自定义时长参数；将相对窗口 {window.canonical} 换算为当前 UTC 日期范围"
            f" {mapped}，边界日可能放宽、只有天精度。" + token_note,
        )

    if provider == "deepseek":
        if explicit:
            fields = []
            if window.after is not None:
                fields.append("query:after")
            if window.before is not None:
                fields.append("query:before")
            return result(
                "exact",
                fields,
                "DeepSeek 使用原始查询中的 after:/before: 日期操作符过滤，日期精度；"
                "相对 time_range 不覆盖显式边界。" + token_note,
            )
        return result(
            "approximate",
            ["query:after"],
            f"DeepSeek 仅支持查询操作符 after:/before:；相对窗口 {window.canonical} 映射为下界 after:YYYY-MM-DD"
            "（按日截断且无上界），精度有限。",
        )

    if provider == "anysearch":
        return result(
            "unsupported",
            [],
            "AnySearch 搜索接口没有时间过滤参数；时间约束不会下发到上游，需由上层过滤或改用其他 provider。",
        )

    if provider == "searxng":
        bucket = searxng_time_range(window)
        if bucket:
            return result(
                "approximate",
                ["time_range"],
                f"SearXNG 仅支持 day/week/month/year 固定档（各引擎语义为近似），不能精确表达绝对/自定义窗口；"
                f"当前映射到 time_range={bucket}，覆盖范围可能放宽。" + token_note,
            )
        return result(
            "unsupported",
            [],
            "SearXNG 仅支持 day/week/month/year，无法为当前单边界或超长绝对窗口选择诚实固定档；不下发时间过滤。"
            + token_note,
        )

    return result("unsupported", [], f"未知 provider {provider!r} 的时间过滤能力，无法确认映射。")


def rank_chain_by_time(
    chain: Any,
    parsed: ParsedQuery | Any,
    time_range: str | TimeWindow | None,
    *,
    access_mode: str | dict[str, str] | None = None,
) -> list[str]:
    """按时间能力稳定排序 provider 链：exact -> approximate -> unsupported。"""
    levels = {"exact": 0, "approximate": 1, "unsupported": 2}
    names = list(chain or [])
    ranked: list[tuple[int, int, str]] = []
    for index, name in enumerate(names):
        mode: str | None = None
        if isinstance(access_mode, dict):
            mode = access_mode.get(name)
        else:
            mode = access_mode
        capability = time_filter_capability(name, parsed, time_range, access_mode=mode)
        ranked.append((levels.get(capability["level"], 2), index, name))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [name for _, _, name in ranked]
