"""显式多 provider 并发融合检索（provider=multi，P3）。

本模块只负责"同时问多个搜索来源，并在共享预算内合并去重"，不参与 provider
选择策略（free / priority / auto）、查询相关性过滤或最终重排；这些仍由根模块
决定。实现仅依赖标准库，运行期预算实时读取 fusion_search_budget_seconds。

对外约定：
- FUSION_PROVIDER_LIMITS：balanced=3 个来源，deep=6 个来源。
- select_fusion_providers(chain, mode)：从已排好优先级的可用来源链中按顺序取前
  N 个已知 provider（去重、忽略空值/未知名称/路由标记）；mode 非法抛 ValueError。
- canonicalize_url(url)：生成 http(s) 结果的规范 URL 键；无法安全规范化的 URL
  返回 None（该行会被跳过）。
- get_fusion_budget_seconds()：每次调用实时读取运行期设置，缺省 30 秒。
- run_fusion(providers, call_provider, *, mode, budget_seconds=None, count=10,
  max_results=None)：
  并发调用 call_provider(name)，所有调用共享同一个墙钟截止时间；到点立即用已
  返回结果返回，未完成来源记入 timed_out（Python 线程无法强杀，后台请求可能稍后
  自行结束，但不会阻塞本次调用返回）。max_results 缺省仍为 count*2，调用方可在
  上层过滤前显式传入更大上限，避免有查询相关性的后续结果被提前裁掉。
"""

from __future__ import annotations

import math
import threading
import time
import urllib.parse
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any, Callable, Iterable, Mapping

from smart3w_cancellation import attempt_cancellation

FUSION_PROVIDER_LIMITS: dict[str, int] = {"balanced": 3, "deep": 6}
FUSION_BUDGET_SETTING_KEY = "fusion_search_budget_seconds"
DEFAULT_FUSION_BUDGET_SECONDS = 30

# 仅移除明确的跟踪参数；source 等可能承载业务语义的参数保留。
FUSION_TRACKING_PARAMS: frozenset[str] = frozenset(
    {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref"}
)
_ROUTE_TOKENS: frozenset[str] = frozenset({"multi", "fusion", "auto", "free", "priority"})
_FALLBACK_PROVIDER_NAMES: frozenset[str] = frozenset(
    {
        "searxng",
        "deepseek",
        "tavily",
        "brave",
        "exa",
        "firecrawl",
        "yuanbao",
        "doubao",
        "anysearch",
    }
)
_TEXT_FIELDS: tuple[str, ...] = ("title", "snippet", "summary", "content")


def get_fusion_budget_seconds() -> float:
    """实时读取 provider=multi 的共享等待预算（秒）。

    优先使用 WebUI 保存的 fusion_search_budget_seconds 运行期覆盖；没有覆盖时
    回退到默认 30 秒。配置读取失败或得到非正数时同样回退 30 秒，保证调用方总
    能拿到可用的有限预算。
    """
    try:
        from smart3w_runtime_settings import get_runtime_setting

        value = get_runtime_setting(FUSION_BUDGET_SETTING_KEY, DEFAULT_FUSION_BUDGET_SECONDS)
    except Exception:
        return float(DEFAULT_FUSION_BUDGET_SECONDS)
    if isinstance(value, bool):
        return float(DEFAULT_FUSION_BUDGET_SECONDS)
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_FUSION_BUDGET_SECONDS)
    if not math.isfinite(seconds) or seconds <= 0:
        return float(DEFAULT_FUSION_BUDGET_SECONDS)
    return seconds


def _normalize_mode(mode: object) -> str:
    if not isinstance(mode, str):
        raise ValueError("mode 必须是 'balanced' 或 'deep'")
    normalized = mode.strip().lower()
    if normalized not in FUSION_PROVIDER_LIMITS:
        raise ValueError("mode 必须是 'balanced' 或 'deep'")
    return normalized


def _known_provider_names() -> frozenset[str]:
    """返回当前已知的 provider 名称集合；注册表不可用时退回内置清单。"""
    try:
        from smart3w_provider_config import PROVIDER_NAMES

        return frozenset(PROVIDER_NAMES)
    except Exception:
        return _FALLBACK_PROVIDER_NAMES


def select_fusion_providers(
    chain: Iterable[str] | str | None,
    mode: str,
    *,
    health: Any = None,
    access_modes: Mapping[str, str] | None = None,
    prefer_keyless: bool = False,
) -> list[str]:
    """从有序来源链中选择本次融合要并发查询的 provider。

    规则（确定性、保持传入顺序）：
    - mode 仅接受 balanced（最多 3 个）或 deep（最多 6 个），大小写/首尾空白忽略；
      其他值抛 ValueError。
    - chain 可迭代；字符串视为只含一个来源。NULL/非字符串条目、空字符串、路由
      标记（multi/fusion/auto/free/priority）与未知 provider 名称一律忽略。
    - 已选入的 provider 去重，选满该模式上限即停止。chain 本身应当是调用方按
      WebUI 顺序、可用性与匿名档解析后的可用来源链。
    - health 为 None 时保持纯确定性选择、不探测健康度；传入 ProviderHealthStore
      时跳过当前访问档位处于冷却的来源（不占模式上限，继续向后补齐），access_modes
      指定各来源的档位（anonymous/authenticated），prefer_keyless 与搜索路由一致。
    """
    normalized_mode = _normalize_mode(mode)
    limit = FUSION_PROVIDER_LIMITS[normalized_mode]
    if chain is None:
        return []
    if isinstance(chain, str):
        candidates: Iterable[object] = [chain]
    else:
        candidates = chain
    try:
        iterator = iter(candidates)
    except TypeError as exc:
        raise TypeError("chain 必须是 provider 名称的可迭代对象") from exc
    known = _known_provider_names()
    cooling_check: Callable[..., Any] | None = None
    if health is not None:
        from smart3w_search_providers import provider_cooling_info

        cooling_check = provider_cooling_info
    selected: list[str] = []
    for item in iterator:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if not name or name in _ROUTE_TOKENS or name not in known:
            continue
        if name in selected:
            continue
        if cooling_check is not None:
            mode_name = (access_modes or {}).get(name)
            if cooling_check(
                name,
                health,
                prefer_keyless=prefer_keyless,
                access_mode=mode_name,
            ) is not None:
                continue
        selected.append(name)
        if len(selected) >= limit:
            break
    return selected


def _is_tracking_param(name: str) -> bool:
    lowered = name.lower()
    return lowered.startswith("utm_") or lowered in FUSION_TRACKING_PARAMS


def canonicalize_url(url: object) -> str | None:
    """规范化 http(s) URL，用于跨来源合并；无效/非 http(s) 返回 None。

    规则：
    - scheme 与 host 小写；移除默认端口（http:80 / https:443）与 fragment；
    - 丢弃 userinfo（user:pass@），避免凭据进入结果或缓存键；
    - 路径去掉末尾斜杠，根路径统一保留为 "/"；
    - query 移除 utm_*（不区分大小写）及 fbclid/gclid/msclkid/mc_cid/mc_eid/ref，
      其余参数保留并按 (key, value) 排序后重新编码；空白值保留；
    - 空路径补为 "/"（因此 https://example.com 与 https://example.com/ 等价）。
    """
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw:
        return None
    try:
        parsed = urllib.parse.urlsplit(raw)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return None
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    if not host or any(ch.isspace() for ch in host):
        return None
    host_part = f"[{host}]" if ":" in host else host
    netloc = host_part
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{host_part}:{port}"
    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"
    kept_pairs = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not _is_tracking_param(key)
    ]
    kept_pairs.sort()
    query = urllib.parse.urlencode(kept_pairs, doseq=False)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


_TEXT_FIELD_QUALITY_CAPS: dict[str, int] = {
    "title": 200,
    "snippet": 600,
    "summary": 1500,
    "content": 4000,
}


def _prefer_fusion_text(current: str, candidate: object, field: str) -> str:
    """为同一规范 URL 选择信息量更丰富的文本；相近长度保持主来源稳定。

    质量仅用去多余空白后的字符数（按字段封顶），避免更长但无信息增量的
    空白差异覆盖主来源。候选需明显更丰富（至少 1.25 倍且多 4 个有效字符）
    才替换，使相邻级别的摘要在稳定性与信息量之间取得平衡。
    """
    if not _has_text(candidate):
        return current
    assert isinstance(candidate, str)
    if not _has_text(current):
        return candidate
    cap = _TEXT_FIELD_QUALITY_CAPS.get(field, 1000)
    current_len = min(len(" ".join(current.split())), cap)
    candidate_len = min(len(" ".join(candidate.split())), cap)
    if candidate_len >= current_len * 1.25 and candidate_len - current_len >= 4:
        return candidate
    return current


def _string_values(value: object) -> list[str]:
    if isinstance(value, str):
        raw_values = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_values = list(value)
    else:
        return []
    values: list[str] = []
    for item in raw_values:
        if isinstance(item, str) and item.strip():
            values.append(item.strip())
    return values


def _provider_error_text(exc: Exception) -> str:
    message = str(exc).strip()
    return message or type(exc).__name__


def _call_provider_safely(
    call_provider: Callable[[str], Any],
    provider: str,
    cancel_event: threading.Event | None = None,
) -> tuple[object, str | None]:
    with attempt_cancellation(cancel_event):
        try:
            return call_provider(provider), None
        except Exception as exc:
            return None, _provider_error_text(exc)


def _normalize_run_providers(providers: Iterable[str] | str) -> list[str]:
    if isinstance(providers, str):
        candidates: Iterable[object] = [providers]
    elif providers is None or isinstance(providers, (bytes, bytearray)):
        raise TypeError("providers 必须是 provider 名称的可迭代对象")
    else:
        try:
            candidates = iter(providers)
        except TypeError as exc:
            raise TypeError("providers 必须是 provider 名称的可迭代对象") from exc
    normalized: list[str] = []
    for item in candidates:
        if not isinstance(item, str):
            raise TypeError("providers 只能包含字符串形式的 provider 名称")
        name = item.strip().lower()
        if not name or name in normalized:
            continue
        normalized.append(name)
    return normalized


def _merge_contributions(
    provider_list: list[str],
    rows_by_provider: dict[str, list[dict[str, Any]]],
    count: int,
    max_results: int | None = None,
) -> list[dict[str, Any]]:
    """按规范 URL 合并各来源的可见结果，按共识/来源名次排序并截断。"""
    groups: dict[str, dict[str, Any]] = {}
    next_first_seen = 0
    for provider_index, provider in enumerate(provider_list):
        for row_index, row in enumerate(rows_by_provider.get(provider, [])):
            if not isinstance(row, dict):
                continue
            canonical = canonicalize_url(row.get("url"))
            if canonical is None:
                continue
            raw_rank = row.get("provider_rank")
            if isinstance(raw_rank, int) and not isinstance(raw_rank, bool) and raw_rank >= 0:
                rank = raw_rank
            else:
                rank = row_index
            state = groups.get(canonical)
            if state is None:
                state = {
                    "canonical": canonical,
                    "primary": dict(row),
                    "primary_provider": provider,
                    "primary_provider_index": provider_index,
                    "first_seen": next_first_seen,
                    "seen": set(),
                    "engine_names": set(),
                    "provider_names": set(),
                    "provider_rank": rank,
                    "texts": dict.fromkeys(_TEXT_FIELDS, ""),
                    "published_at": "",
                    "published_at_source": "",
                }
                next_first_seen += 1
                groups[canonical] = state
            else:
                state["provider_rank"] = min(state["provider_rank"], rank)
            state["seen"].add(provider)
            state["engine_names"].update(_string_values(row.get("engines")))
            state["engine_names"].add(provider)
            state["provider_names"].update(_string_values(row.get("providers")))
            source_provider = row.get("provider")
            if isinstance(source_provider, str) and source_provider.strip():
                state["provider_names"].add(source_provider.strip())
            state["provider_names"].add(provider)
            texts = state["texts"]
            for field in _TEXT_FIELDS:
                texts[field] = _prefer_fusion_text(texts[field], row.get(field), field)
            if not state["published_at"] and _has_text(row.get("published_at")):
                state["published_at"] = row["published_at"]
                if _has_text(row.get("published_at_source")):
                    state["published_at_source"] = row["published_at_source"]

    ordered_states = sorted(
        groups.values(),
        key=lambda state: (
            -len(state["seen"]),
            state["provider_rank"],
            state["primary_provider_index"],
            state["first_seen"],
        ),
    )
    limit = max(count * 2, count) if max_results is None else max_results
    results: list[dict[str, Any]] = []
    for state in ordered_states[:limit]:
        result = state["primary"]
        result["url"] = state["canonical"]
        result["provider"] = state["primary_provider"]
        result["providers"] = sorted(state["provider_names"])
        result["engine"] = state["primary_provider"]
        result["engines"] = sorted(state["engine_names"])
        result["provider_rank"] = state["provider_rank"]
        seen = sorted(state["seen"])
        result["seenIn"] = seen
        agreement_count = len(seen)
        if agreement_count >= 3:
            confidence = "high"
        elif agreement_count == 2:
            confidence = "medium"
        else:
            confidence = "low"
        result["agreement_count"] = agreement_count
        result["confidence"] = confidence
        result["uncertain"] = confidence == "low"
        for field in _TEXT_FIELDS:
            if state["texts"][field]:
                result[field] = state["texts"][field]
        if not _has_text(result.get("published_at")) and state["published_at"]:
            result["published_at"] = state["published_at"]
            if state["published_at_source"]:
                result["published_at_source"] = state["published_at_source"]
            else:
                result.pop("published_at_source", None)
        results.append(result)
    return results


def merge_fusion_rows(
    providers: Iterable[str] | str,
    rows_by_provider: Mapping[str, Iterable[dict[str, Any]] | None],
    *,
    count: int = 10,
    max_results: int | None = None,
) -> list[dict[str, Any]]:
    """按来源顺序合并已抓取的原始结果（供融合在预算内补跑后重算，不重新请求）。"""
    provider_list = _normalize_run_providers(providers)
    normalized: dict[str, list[Any]] = {}
    for name in provider_list:
        rows = rows_by_provider.get(name)
        if rows is None:
            normalized[name] = []
        elif isinstance(rows, (list, tuple)):
            normalized[name] = list(rows)
        else:
            normalized[name] = []
    return _merge_contributions(
        provider_list,
        normalized,
        count=count,
        max_results=max_results,
    )


def _empty_output(
    *,
    mode: str,
    provider_limit: int,
    budget_seconds: float,
    started: float,
) -> dict[str, Any]:
    return {
        "success": False,
        "provider": "fusion",
        "engine": "fusion",
        "results": [],
        "result_count": 0,
        "providers_tried": [],
        "providers_succeeded": [],
        "provider_failures": [],
        "fusion": {
            "mode": mode,
            "provider_limit": provider_limit,
            "budget_seconds": budget_seconds,
            "elapsed_ms": int(round((time.monotonic() - started) * 1000)),
            "succeeded": [],
            "failed": [],
            "timed_out": [],
            "low_confidence": True,
            "result_count": 0,
        },
    }


def run_fusion(
    providers: Iterable[str] | str,
    call_provider: Callable[[str], Any],
    *,
    mode: str,
    budget_seconds: float | None = None,
    count: int = 10,
    max_results: int | None = None,
) -> dict[str, Any]:
    """并发查询多个来源，按规范 URL 合并并标注共识置信度。

    参数：
    - providers：来源名称可迭代对象（或单个字符串）；按传入顺序去重、转小写，并
      最多取该 mode 的上限（balanced=3 / deep=6）。任意非空字符串名称都允许，
      便于调用方/测试注入；已知名称筛选由 select_fusion_providers 完成。
    - call_provider：可调用对象，接收来源名，正常返回 list[dict]（None 视为空
      结果；tuple 也宽容接受；其他容器类型记为该来源失败）。它抛出的 Exception
      会被捕获并记入 provider_failures，不会逸出本函数。
    - mode：balanced/deep，非法时抛 ValueError。
    - budget_seconds：所有来源共享的墙钟等待预算（秒）。None 时实时读取运行期
      fusion_search_budget_seconds（缺省 30）；显式值必须为有限正数。预算从本
      次执行建立截止时间起计，超时后立即返回已返回来源的结果；未完成者列入
      fusion.timed_out。Python 无法强杀线程，后台请求可能随后自行结束；本函数
      绝不等待它们（executor.shutdown(wait=False, cancel_futures=True)）。
    - count：正整数，缺省结果最多返回 max(count*2, count)=count*2 条唯一 URL；排序
      依次按 agreement_count 降序、provider_rank 升序、来源顺序、首次出现顺序，
      让高共识结果优先进入上层重排；不做查询相关性过滤。
    - max_results：可选正整数，覆盖缺省的 count*2 截断上限。上层还要按查询
      相关性过滤时，应传入足以容纳全部来源结果的更大上限，避免预截断后
      过滤为空或丢失本可命中的后续结果。

    返回结构：
    {
      "success": bool(results 非空), "provider": "fusion", "engine": "fusion",
      "results": [...], "result_count": len(results),
      "providers_tried": [...], "providers_succeeded": [...],
      "provider_failures": [{"provider": name, "error": str}, ...],
      "fusion": {"mode", "provider_limit", "budget_seconds", "elapsed_ms",
                 "succeeded": [...], "failed": [...], "timed_out": [...],
                 "low_confidence": bool, "result_count": int}
    }
    成功来源 = 正常返回有效容器（包括空结果/None）的来源；失败仅指抛异常或返回
    非法容器；timed_out 单列，不计入 failed/provider_failures。空 provider 列表
    合法，返回 success=False 的完整结构。

    每个结果在首个/主来源行的浅拷贝上合并：
    - url 为规范 URL；title/snippet/summary/content 在各贡献行中选择信息量更
      丰富的非空文本（去多余空白后的有效长度，按字段封顶；候选需至少 1.25 倍
      且多 4 个字符才替换，相近质量保留主/较早来源）。published_at 保留首个
      有效非空值（published_at_source 随 published_at 一起取用）。
    - seenIn：返回过该规范 URL 的去重来源名，按字母排序。
    - engine：主来源名（首次返回该 URL 的来源，按 providers 顺序）；engines 为
      各贡献行 engines、来源名与主来源名的并集，按字母排序。
    - provider：主来源名；providers 为各贡献行 providers/provider 字段与贡献
      来源名的并集，按字母排序。provider/providers 始终存在。
    - provider_rank：各贡献行的有效非负整数 provider_rank（缺失/非法时用该来源
      行枚举下标，从 0 起）中的最小值。
    - agreement_count = len(seenIn)；confidence：>=3 high、==2 medium、==1 low；
      uncertain = (confidence == "low")。
    - fusion.low_confidence：成功来源少于 2 个，或返回结果中不存在
      agreement_count >= 2 的条目；用于上层决定是否缓存/降级展示。
    """
    normalized_mode = _normalize_mode(mode)
    provider_limit = FUSION_PROVIDER_LIMITS[normalized_mode]
    if not callable(call_provider):
        raise TypeError("call_provider 必须是可调用对象")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count 必须是正整数")
    if max_results is not None and (
        isinstance(max_results, bool)
        or not isinstance(max_results, int)
        or max_results < 1
    ):
        raise ValueError("max_results 必须是正整数或 None")
    if budget_seconds is None:
        budget = get_fusion_budget_seconds()
    else:
        if isinstance(budget_seconds, bool) or not isinstance(budget_seconds, (int, float)):
            raise TypeError("budget_seconds 必须是有限正数或 None")
        budget = float(budget_seconds)
        if not math.isfinite(budget) or budget <= 0:
            raise ValueError("budget_seconds 必须是有限正数")

    started = time.monotonic()
    provider_list = _normalize_run_providers(providers)[:provider_limit]
    if not provider_list:
        return _empty_output(
            mode=normalized_mode,
            provider_limit=provider_limit,
            budget_seconds=budget,
            started=started,
        )

    deadline = started + budget
    futures: dict[Future[tuple[object, str | None]], str] = {}
    cancel_events: dict[str, threading.Event] = {
        name: threading.Event() for name in provider_list
    }
    executor = ThreadPoolExecutor(
        max_workers=len(provider_list), thread_name_prefix="smart3w-fusion"
    )
    rows_by_provider: dict[str, list[dict[str, Any]]] = {}
    failures_by_name: dict[str, str] = {}
    timed_out_names: set[str] = set()
    try:
        for name in provider_list:
            future = executor.submit(
                _call_provider_safely, call_provider, name, cancel_events[name]
            )
            futures[future] = name
        remaining = max(0.0, deadline - time.monotonic())
        done, _pending = wait(list(futures), timeout=remaining)
        for future, name in futures.items():
            if future not in done and not future.done():
                timed_out_names.add(name)
                # 通知被放弃的工作线程：稍后返回时不得再写额度/健康/活动。
                cancel_events[name].set()
                future.cancel()
                continue
            try:
                rows, error = future.result()
            except Exception as exc:  # 防御 executor 自身异常；正常错误已在 worker 捕获
                rows, error = None, _provider_error_text(exc)
            if error is not None:
                failures_by_name[name] = error
                continue
            if rows is None:
                rows = []
            elif isinstance(rows, tuple):
                rows = list(rows)
            if not isinstance(rows, list):
                failures_by_name[name] = (
                    f"provider returned invalid result type: {type(rows).__name__}"
                )
                continue
            # 保留原始行序（包括随后会被跳过的非法条目），这样缺失 provider_rank
            # 时使用的枚举下标仍对应来源实际返回的名次。合并阶段会跳过非 dict 行。
            rows_by_provider[name] = rows
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    succeeded = [name for name in provider_list if name in rows_by_provider]
    failed = [name for name in provider_list if name in failures_by_name]
    timed_out = [name for name in provider_list if name in timed_out_names]
    provider_failures = [
        {"provider": name, "error": failures_by_name[name]} for name in failed
    ]
    results = _merge_contributions(
        provider_list, rows_by_provider, count, max_results=max_results
    )
    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    low_confidence = len(succeeded) < 2 or not any(
        item["agreement_count"] >= 2 for item in results
    )
    result_count = len(results)
    return {
        "success": bool(results),
        "provider": "fusion",
        "engine": "fusion",
        "results": results,
        "result_count": result_count,
        "providers_tried": provider_list,
        "providers_succeeded": succeeded,
        "provider_failures": provider_failures,
        "fusion": {
            "mode": normalized_mode,
            "provider_limit": provider_limit,
            "budget_seconds": budget,
            "elapsed_ms": elapsed_ms,
            "succeeded": succeeded,
            "failed": failed,
            "timed_out": timed_out,
            "low_confidence": low_confidence,
            "result_count": result_count,
        },
    }
