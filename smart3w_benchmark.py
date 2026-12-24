"""Smart3W 离线检索/抓取质量基准。

以仓库内确定性夹具量化对比原始基线与真实 Smart3W 模块的行为差异：
- 搜索排序：使用 eval/benchmark_search.json 的分级 qrels，对 baseline（原始
  provider 列表拼接）、optimized（smart3w_query + smart3w_rank）与 fusion
  （smart3w_fusion 合并后重排）计算 nDCG@k、MRR@k、Hit@k，并单独评估各
  provider 的原始候选列表。
- 正文抽取：使用 eval/benchmark_extraction.json 的 HTML 样本，比较朴素去标签
  与 smart3w_core.compress_html 的正文事实召回、噪声清洁度、结构保持与压缩比。
- 页面门控：使用 eval/benchmark_pages.json 的页面样本，比较朴素 script 标签
  启发式与 smart3w_page_quality.assess_page_quality 的疑似空壳/挑战页检出率
  与误报率。

基准完全离线：不访问网络、不调用第三方搜索或抓取 API、不产生计费。夹具结果
用于回归与实现对比，不代表实时公网检索或任意网站抓取质量。

CLI 示例（在仓库根目录运行）：
    .venv/Scripts/python.exe -m smart3w_benchmark
    .venv/Scripts/python.exe -m smart3w_benchmark --suite search --runs run.json
    .venv/Scripts/python.exe -m smart3w_benchmark --json report.json --markdown report.md
"""

from __future__ import annotations

import argparse
import copy
import html as html_lib
import json
import math
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from smart3w_core import compress_html
from smart3w_eval import (
    DEFAULT_RANKING_K,
    MAX_RESULTS_FOR_SCORE,
    evaluate_runs,
    load_runs_file,
    normalize_qrels,
)
from smart3w_fusion import run_fusion
from smart3w_page_quality import assess_page_quality as _assess_page_quality
from smart3w_query import parse_query
from smart3w_rank import finalize_results
from smart3w_version import __version__

_EVAL_DIR = Path(__file__).resolve().with_name("eval")
DEFAULT_SEARCH_DATASET = _EVAL_DIR / "benchmark_search.json"
DEFAULT_EXTRACTION_DATASET = _EVAL_DIR / "benchmark_extraction.json"
DEFAULT_PAGE_DATASET = _EVAL_DIR / "benchmark_pages.json"

SUITE_NAMES = ("search", "extraction", "pages")
BUILTIN_RUN_NAMES = frozenset({"baseline", "optimized", "fusion"})
EXTRACTION_DIMENSIONS = ("recall", "cleanliness", "structure")
STRUCTURE_KEYS = ("code_fences", "table_rows", "links", "headings")
DEFAULT_EXTRACTION_WEIGHTS: dict[str, float] = {
    "recall": 0.5,
    "cleanliness": 0.25,
    "structure": 0.25,
}

DISCLAIMER = (
    "本基准完全离线运行，使用仓库内确定性夹具与真实 smart3w 模块；结果仅反映受控样例上的"
    "实现差异，不代表实时公网检索、真实网站抓取或页面质量，也未调用任何第三方 API 或产生计费。"
)

_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_SETEXT_UNDERLINE_RE = re.compile(r"^(?:=+|-+)$")
_ATX_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_LINK_RE = re.compile(r"(?<!!)\[[^\]\n]+\]\([^)\n]+\)|<https?://[^>\s]+>")
_MARKDOWN_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
def _read_json(path: str | Path, label: str) -> dict[str, Any]:
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取{label} {target}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ValueError(f"{label} {target} 顶层必须是对象")
    return {str(key): value for key, value in payload.items()}


def _require_str(raw: object, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    return raw.strip()


def _validate_k(raw: object, label: str = "k") -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= MAX_RESULTS_FOR_SCORE:
        raise ValueError(f"{label} 必须是 1-{MAX_RESULTS_FOR_SCORE} 的整数")
    return raw


def _validate_unique_terms(raw: object, label: str) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} 必须是字符串数组")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}[{index}] 必须是非空字符串")
        value = item.strip()
        if value in seen:
            raise ValueError(f"{label} 重复: {value}")
        seen.add(value)
        result.append(value)
    return result


def _validate_structure_spec(raw: object, label: str) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} 必须是对象")
    spec: dict[str, int] = {}
    for key, value in raw.items():
        if key not in STRUCTURE_KEYS:
            raise ValueError(f"{label} 不支持的键: {key}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{label}.{key} 必须是正整数")
        spec[str(key)] = value
    return {key: spec[key] for key in STRUCTURE_KEYS if key in spec}


def _normalize_extraction_weights(raw: object) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise ValueError("extraction weights 必须是对象")
    expected = set(EXTRACTION_DIMENSIONS)
    if set(raw.keys()) != expected:
        raise ValueError(
            "extraction weights 必须且只能包含 " + ", ".join(EXTRACTION_DIMENSIONS)
        )
    values: dict[str, float] = {}
    for dimension in EXTRACTION_DIMENSIONS:
        value = raw[dimension]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) <= 0
        ):
            raise ValueError(f"extraction weights.{dimension} 必须是有限正数")
        values[dimension] = float(value)
    total = sum(values.values())
    return {dimension: round(values[dimension] / total, 6) for dimension in EXTRACTION_DIMENSIONS}


# ---------------------------------------------------------------------------
# 搜索排序基准
# ---------------------------------------------------------------------------


def load_search_dataset(path: str | Path | None = None) -> dict[str, Any]:
    """读取并校验搜索排序基准数据（分级 qrels + 各 provider 候选结果）。"""
    target = Path(path) if path is not None else DEFAULT_SEARCH_DATASET
    payload = _read_json(target, "搜索基准数据")
    name = _require_str(payload.get("name", target.stem), "name")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description 必须是字符串")
    k = _validate_k(payload.get("k", DEFAULT_RANKING_K))

    raw_providers = payload.get("providers")
    if not isinstance(raw_providers, list) or not raw_providers:
        raise ValueError("providers 必须是非空字符串数组")
    providers: list[str] = []
    for index, item in enumerate(raw_providers):
        provider = _require_str(item, f"providers[{index}]")
        if provider in providers:
            raise ValueError(f"providers 重复: {provider}")
        providers.append(provider)

    raw_queries = payload.get("queries")
    if not isinstance(raw_queries, list) or not raw_queries:
        raise ValueError("queries 必须是非空数组")
    queries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_queries):
        if not isinstance(item, Mapping):
            raise ValueError(f"queries[{index}] 必须是对象")
        query_id = _require_str(item.get("id"), f"queries[{index}].id")
        if query_id in seen_ids:
            raise ValueError(f"queries id 重复: {query_id}")
        seen_ids.add(query_id)
        query_text = _require_str(item.get("query"), f"queries[{query_id}].query")
        note = item.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"queries[{query_id}].note 必须是字符串")
        qrels = normalize_qrels(item.get("qrels"))
        if not any(grade > 0 for grade in qrels.values()):
            raise ValueError(f"queries[{query_id}] 需要至少一个正相关 qrels")
        raw_by_provider = item.get("provider_results")
        if not isinstance(raw_by_provider, Mapping):
            raise ValueError(f"queries[{query_id}].provider_results 必须是对象")
        provider_results: dict[str, list[dict[str, Any]]] = {}
        for provider, raw_rows in raw_by_provider.items():
            if not isinstance(provider, str) or provider not in providers:
                raise ValueError(
                    f"queries[{query_id}].provider_results 含未知 provider: {provider!r}"
                )
            if not isinstance(raw_rows, list):
                raise ValueError(
                    f"queries[{query_id}].provider_results[{provider}] 必须是数组"
                )
            rows: list[dict[str, Any]] = []
            for row_index, raw_row in enumerate(raw_rows):
                if not isinstance(raw_row, Mapping):
                    raise ValueError(
                        f"queries[{query_id}].provider_results[{provider}][{row_index}] 必须是对象"
                    )
                row = dict(raw_row)
                _require_str(
                    row.get("url"),
                    f"queries[{query_id}].provider_results[{provider}][{row_index}].url",
                )
                for field in ("title", "snippet"):
                    value = row.get(field, "")
                    if value is None:
                        row[field] = ""
                    elif not isinstance(value, str):
                        raise ValueError(
                            f"queries[{query_id}].provider_results[{provider}][{row_index}].{field} 必须是字符串"
                        )
                rows.append(row)
            provider_results[provider] = rows
        queries.append(
            {
                "id": query_id,
                "query": query_text,
                "note": note.strip(),
                "qrels": qrels,
                "provider_results": provider_results,
            }
        )
    return {
        "name": name,
        "description": description.strip(),
        "k": k,
        "providers": providers,
        "queries": queries,
    }


def _merge_external_runs(extra_runs: Mapping[str, object] | None) -> dict[str, object]:
    merged: dict[str, object] = {}
    if extra_runs is None:
        return merged
    if not isinstance(extra_runs, Mapping):
        raise ValueError("extra_runs 必须是 run 名称到结果映射的对象")
    for raw_name, payload in extra_runs.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("外部 run 名称必须是非空字符串")
        name = raw_name.strip()
        if name in BUILTIN_RUN_NAMES:
            raise ValueError(f"外部 run 名称与内置运行冲突: {name}")
        if name in merged:
            raise ValueError(f"外部 run 名称重复: {name}")
        merged[name] = payload
    return merged


def _load_extra_run_files(paths: Sequence[str | Path]) -> dict[str, object]:
    merged: dict[str, object] = {}
    for raw_path in paths:
        loaded = load_runs_file(raw_path)
        for raw_name, payload in loaded.items():
            if raw_name in BUILTIN_RUN_NAMES:
                raise ValueError(f"外部 run 名称与内置运行冲突: {raw_name}")
            if raw_name in merged:
                raise ValueError(f"外部 run 名称重复: {raw_name}")
            merged[raw_name] = payload
    return merged


def run_search_benchmark(
    dataset: Mapping[str, Any],
    *,
    k: int | None = None,
    extra_runs: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """在已加载的搜索基准数据上运行真实重排/融合并评估排序指标。

    dataset 为 load_search_dataset 的返回值；k 省略时使用数据集 k。extra_runs
    为额外的命名运行结果（形状同 smart3w_eval.load_runs_file 的单个 run），
    与内置 baseline/optimized/fusion 一起评估；同名冲突抛 ValueError。
    """
    eval_k = _validate_k(dataset.get("k", DEFAULT_RANKING_K) if k is None else k)
    queries_value = dataset.get("queries")
    providers_value = dataset.get("providers")
    if not isinstance(queries_value, list) or not queries_value:
        raise ValueError("搜索基准数据缺少非空 queries")
    if not isinstance(providers_value, list) or not providers_value:
        raise ValueError("搜索基准数据缺少非空 providers")
    queries: list[dict[str, Any]] = [dict(item) for item in queries_value if isinstance(item, Mapping)]
    if len(queries) != len(queries_value):
        raise ValueError("搜索基准 queries 元素必须是对象")
    providers: list[str] = [str(item) for item in providers_value]

    baseline: dict[str, list[dict[str, Any]]] = {}
    optimized: dict[str, list[dict[str, Any]]] = {}
    fusion: dict[str, list[dict[str, Any]]] = {}
    provider_runs: dict[str, dict[str, list[dict[str, Any]]]] = {
        provider: {} for provider in providers
    }

    for query in queries:
        query_id = _require_str(query.get("id"), "query.id")
        query_text = _require_str(query.get("query"), f"queries[{query_id}].query")
        raw_by_provider = query.get("provider_results", {})
        if not isinstance(raw_by_provider, Mapping):
            raise ValueError(f"queries[{query_id}].provider_results 必须是对象")
        merged: list[dict[str, Any]] = []
        for provider in providers:
            raw_rows = raw_by_provider.get(provider, [])
            if not isinstance(raw_rows, list):
                raise ValueError(f"queries[{query_id}].provider_results[{provider}] 必须是数组")
            provider_rows: list[dict[str, Any]] = []
            for raw_row in raw_rows:
                if not isinstance(raw_row, Mapping):
                    raise ValueError(f"queries[{query_id}].provider_results[{provider}] 元素必须是对象")
                row = copy.deepcopy(dict(raw_row))
                row["provider"] = provider
                merged.append(row)
                provider_rows.append(copy.deepcopy(row))
            provider_runs.setdefault(provider, {})[query_id] = provider_rows

        baseline[query_id] = copy.deepcopy(merged)
        parsed = parse_query(query_text)
        optimized[query_id] = finalize_results(
            copy.deepcopy(merged),
            parsed,
            count=max(len(merged), eval_k),
            intent="",
        )

        provider_pool = {
            provider: copy.deepcopy(raw_by_provider.get(provider, []))
            for provider in providers
            if isinstance(raw_by_provider.get(provider, []), list)
        }

        def call_provider(name: str, _pool: dict[str, list[dict[str, Any]]] = provider_pool) -> list[dict[str, Any]]:
            return copy.deepcopy(_pool.get(name, []))

        fusion_mode = "balanced" if len(providers) <= 3 else "deep"
        fusion_output = run_fusion(
            providers,
            call_provider,
            mode=fusion_mode,
            budget_seconds=10.0,
            count=max(len(merged), eval_k),
            max_results=max(len(merged), eval_k),
        )
        raw_fusion_results = fusion_output.get("results")
        fusion_results: list[dict[str, Any]] = (
            copy.deepcopy([dict(item) for item in raw_fusion_results if isinstance(item, Mapping)])
            if isinstance(raw_fusion_results, list)
            else []
        )
        fusion[query_id] = finalize_results(
            fusion_results,
            parsed,
            count=max(len(fusion_results), eval_k),
            intent="",
        )

    external = _merge_external_runs(extra_runs)
    all_runs: dict[str, object] = {
        "baseline": baseline,
        "optimized": optimized,
        "fusion": fusion,
        **external,
    }
    evaluation = evaluate_runs(queries, all_runs, k=eval_k)
    provider_evaluation = evaluate_runs(queries, provider_runs, k=eval_k)
    return {
        "dataset": dataset.get("name", ""),
        "description": dataset.get("description", ""),
        "k": eval_k,
        "queries": evaluation["queries"],
        "qrels_queries": evaluation["qrels_queries"],
        "providers": providers,
        "runs": evaluation["runs"],
        "provider_runs": provider_evaluation["runs"],
    }


# ---------------------------------------------------------------------------
# 正文抽取基准
# ---------------------------------------------------------------------------


def load_extraction_dataset(path: str | Path | None = None) -> dict[str, Any]:
    """读取并校验正文抽取基准数据。"""
    target = Path(path) if path is not None else DEFAULT_EXTRACTION_DATASET
    payload = _read_json(target, "抽取基准数据")
    name = _require_str(payload.get("name", target.stem), "name")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description 必须是字符串")
    raw_weights = payload.get("weights")
    weights = _normalize_extraction_weights(
        DEFAULT_EXTRACTION_WEIGHTS if raw_weights is None else raw_weights
    )

    raw_samples = payload.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise ValueError("samples 必须是非空数组")
    samples: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_samples):
        if not isinstance(item, Mapping):
            raise ValueError(f"samples[{index}] 必须是对象")
        sample_id = _require_str(item.get("id"), f"samples[{index}].id")
        if sample_id in seen_ids:
            raise ValueError(f"samples id 重复: {sample_id}")
        seen_ids.add(sample_id)
        note = item.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"samples[{sample_id}].note 必须是字符串")
        html_text = item.get("html")
        if not isinstance(html_text, str) or not html_text:
            raise ValueError(f"samples[{sample_id}].html 必须是非空字符串")
        must_include = _validate_unique_terms(
            item.get("must_include", []), f"samples[{sample_id}].must_include"
        )
        noise_terms = _validate_unique_terms(
            item.get("noise_terms", []), f"samples[{sample_id}].noise_terms"
        )
        raw_structure = item.get("structure")
        structure = (
            {}
            if raw_structure is None
            else _validate_structure_spec(raw_structure, f"samples[{sample_id}].structure")
        )
        if not must_include and not noise_terms and not structure:
            raise ValueError(
                f"samples[{sample_id}] 至少需要 must_include、noise_terms 或 structure 之一"
            )
        samples.append(
            {
                "id": sample_id,
                "note": note.strip(),
                "html": html_text,
                "must_include": must_include,
                "noise_terms": noise_terms,
                "structure": structure,
            }
        )
    return {
        "name": name,
        "description": description.strip(),
        "weights": weights,
        "samples": samples,
    }


def naive_extract_text(html_source: str) -> str:
    """朴素基线：正则去除标签并压缩空白，不剥离 script/style/导航等噪声。"""
    without_tags = re.sub(r"<[^>]*>", " ", html_source)
    unescaped = html_lib.unescape(without_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def extract_with_compress_html(html_source: str) -> str:
    """调用真实 smart3w_core.compress_html 抽取 Markdown 正文（离线临时目录）。"""
    with tempfile.TemporaryDirectory(prefix="smart3w-benchmark-") as tmp_dir:
        source = Path(tmp_dir) / "input.html"
        target = Path(tmp_dir) / "output.md"
        source.write_text(html_source, encoding="utf-8")
        ok = bool(compress_html(str(source), str(target)))
        if not ok or not target.is_file():
            return ""
        return target.read_text(encoding="utf-8")


def _is_table_separator(line: str) -> bool:
    if "|" not in line:
        return False
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def structure_counts(markdown_text: str) -> dict[str, int]:
    """统计 Markdown 中的代码围栏块、表格行、链接与标题数量。

    - code_fences：围栏代码块数量（``` 或 ~~~ 开闭成对，按块计数）。
    - table_rows：管道表格行（含表头，不含分隔行）。
    - links：非图片的内联 Markdown 链接与 http(s) 自动链接。
    - headings：ATX（# 开头）与 Setext（下一行 ===/---）标题，二者都计入。
    - 围栏代码块内部的 #、表格行、链接样例不参与结构计数。
    """
    counts = {key: 0 for key in STRUCTURE_KEYS}
    outside_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for raw_line in markdown_text.splitlines():
        stripped = raw_line.strip()
        if in_fence:
            if stripped and len(stripped) >= fence_len and set(stripped) == {fence_char}:
                in_fence = False
            continue
        opening = _FENCE_OPEN_RE.match(stripped)
        if opening:
            fence = opening.group(1)
            fence_char = fence[0]
            fence_len = len(fence)
            in_fence = True
            counts["code_fences"] += 1
            continue
        outside_lines.append(raw_line)

    for line in outside_lines:
        stripped = line.strip()
        if "|" in stripped and not _is_table_separator(stripped):
            counts["table_rows"] += 1

    headings = 0
    for index, line in enumerate(outside_lines):
        stripped = line.strip()
        if not stripped:
            continue
        if _ATX_HEADING_RE.match(stripped):
            headings += 1
            continue
        if _SETEXT_UNDERLINE_RE.match(stripped) and index > 0:
            previous = outside_lines[index - 1].strip()
            if (
                previous
                and not _SETEXT_UNDERLINE_RE.match(previous)
                and not previous.startswith(("#", "|", ">", "- ", "* ", "+ "))
                and not _is_table_separator(previous)
            ):
                headings += 1
    counts["headings"] = headings
    counts["links"] = len(_LINK_RE.findall("\n".join(outside_lines)))
    return counts


def _normalize_matching_text(text: str) -> str:
    unescaped = _MARKDOWN_ESCAPE_RE.sub(r"\1", text)
    return re.sub(r"\s+", " ", unescaped.casefold()).strip()


def calculate_extraction_metrics(
    html_source: str,
    output: str,
    sample: Mapping[str, Any],
    weights: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """计算单个抽取样本的 recall/cleanliness/structure 与综合分。

    - recall：must_include 事实在输出中出现的比例（大小写不敏感，反转 Markdown
      标点转义并压缩空白后做子串匹配）；缺少的事实列入 missing_facts。
    - cleanliness：1 - 命中的不同 noise_terms 数 / noise_terms 总数；空输出记 0。
    - structure：structure 中每项 min(实际计数/要求计数, 1) 的平均值。
    - overall_score：仅对适用维度按 weights 加权平均；某维度未定义（未配置或
      空输出且无要求）时从权重中剔除并重新归一。压缩比 = 输出/输入 UTF-8 字节比，
      只作描述，不参与综合分，避免把长度当质量。
    """
    if not isinstance(html_source, str) or not html_source:
        raise ValueError("html_source 必须是非空字符串")
    if not isinstance(output, str):
        raise ValueError("output 必须是字符串")
    if not isinstance(sample, Mapping):
        raise ValueError("sample 必须是对象")
    must_include = _validate_unique_terms(sample.get("must_include", []), "must_include")
    noise_terms = _validate_unique_terms(sample.get("noise_terms", []), "noise_terms")
    raw_structure = sample.get("structure")
    structure_spec = (
        {}
        if raw_structure is None
        else _validate_structure_spec(raw_structure, "structure")
    )
    if not must_include and not noise_terms and not structure_spec:
        raise ValueError("抽取样本至少需要 must_include、noise_terms 或 structure 之一")
    normalized_weights = _normalize_extraction_weights(
        DEFAULT_EXTRACTION_WEIGHTS if weights is None else weights
    )

    normalized_output = _normalize_matching_text(output)
    input_bytes = len(html_source.encode("utf-8"))
    output_bytes = len(output.encode("utf-8"))
    compression_ratio = round(output_bytes / input_bytes, 4) if input_bytes else 0.0

    matched_facts: list[str] = []
    missing_facts: list[str] = []
    for fact in must_include:
        if _normalize_matching_text(fact) in normalized_output:
            matched_facts.append(fact)
        else:
            missing_facts.append(fact)
    recall: float | None = (
        round(len(matched_facts) / len(must_include), 4) if must_include else None
    )

    noise_hits: list[str] = []
    noise_occurrences = 0
    if noise_terms:
        if not normalized_output:
            cleanliness: float | None = 0.0
        else:
            for term in noise_terms:
                count = normalized_output.count(_normalize_matching_text(term))
                if count > 0:
                    noise_hits.append(term)
                    noise_occurrences += count
            cleanliness = round(1.0 - len(noise_hits) / len(noise_terms), 4)
    else:
        cleanliness = None

    actual_structure = structure_counts(output)
    if structure_spec:
        ratios = [
            min(actual_structure[key] / required, 1.0)
            for key, required in structure_spec.items()
        ]
        structure_score: float | None = round(sum(ratios) / len(ratios), 4)
    else:
        structure_score = None

    dimension_values: dict[str, float | None] = {
        "recall": recall,
        "cleanliness": cleanliness,
        "structure": structure_score,
    }
    applicable = {
        dimension: value for dimension, value in dimension_values.items() if value is not None
    }
    if applicable:
        weight_sum = sum(normalized_weights[dimension] for dimension in applicable)
        weights_used = {
            dimension: round(normalized_weights[dimension] / weight_sum, 4)
            for dimension in applicable
        }
        overall_score = round(
            sum(value * normalized_weights[dimension] for dimension, value in applicable.items())
            / weight_sum,
            4,
        )
    else:  # pragma: no cover - 前置校验保证至少一个维度存在
        weights_used = {}
        overall_score = 0.0

    return {
        "input_bytes": input_bytes,
        "output_bytes": output_bytes,
        "compression_ratio": compression_ratio,
        "must_include_total": len(must_include),
        "must_include_matched": len(matched_facts),
        "missing_facts": missing_facts,
        "recall": recall,
        "noise_terms_total": len(noise_terms),
        "noise_hits": noise_hits,
        "noise_occurrences": noise_occurrences,
        "cleanliness": cleanliness,
        "structure_required": structure_spec,
        "structure_actual": actual_structure,
        "structure": structure_score,
        "weights_used": weights_used,
        "overall_score": overall_score,
    }


def summarize_extraction(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总若干抽取样本；各维度只平均适用行，压缩比为语料级描述指标。"""
    def mean_metric(key: str) -> float | None:
        values = [float(row[key]) for row in rows if row.get(key) is not None]
        return round(sum(values) / len(values), 4) if values else None

    input_bytes = sum(int(row.get("input_bytes") or 0) for row in rows)
    output_bytes = sum(int(row.get("output_bytes") or 0) for row in rows)
    return {
        "samples": len(rows),
        "overall_score": mean_metric("overall_score"),
        "recall": mean_metric("recall"),
        "cleanliness": mean_metric("cleanliness"),
        "structure": mean_metric("structure"),
        "compression_ratio": round(output_bytes / input_bytes, 4) if input_bytes else None,
        "input_bytes": input_bytes,
        "output_bytes": output_bytes,
    }


def run_extraction_benchmark(dataset: Mapping[str, Any]) -> dict[str, Any]:
    """在已加载的抽取数据上比较朴素去标签与真实 compress_html。"""
    raw_samples = dataset.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise ValueError("抽取基准数据缺少非空 samples")
    weights = _normalize_extraction_weights(
        dataset.get("weights", DEFAULT_EXTRACTION_WEIGHTS)
    )
    baseline_rows: list[dict[str, Any]] = []
    optimized_rows: list[dict[str, Any]] = []
    for item in raw_samples:
        if not isinstance(item, Mapping):
            raise ValueError("抽取样本必须是对象")
        sample_id = _require_str(item.get("id"), "sample.id")
        html_source = item.get("html")
        if not isinstance(html_source, str) or not html_source:
            raise ValueError(f"samples[{sample_id}].html 必须是非空字符串")
        note = item.get("note", "")
        baseline_output = naive_extract_text(html_source)
        optimized_output = extract_with_compress_html(html_source)
        baseline_row = {
            "id": sample_id,
            "note": note if isinstance(note, str) else "",
            **calculate_extraction_metrics(html_source, baseline_output, item, weights),
        }
        optimized_row = {
            "id": sample_id,
            "note": note if isinstance(note, str) else "",
            **calculate_extraction_metrics(html_source, optimized_output, item, weights),
        }
        baseline_rows.append(baseline_row)
        optimized_rows.append(optimized_row)
    return {
        "dataset": dataset.get("name", ""),
        "description": dataset.get("description", ""),
        "weights": weights,
        "baseline": {
            "overall": summarize_extraction(baseline_rows),
            "samples": baseline_rows,
        },
        "optimized": {
            "overall": summarize_extraction(optimized_rows),
            "samples": optimized_rows,
        },
    }


# ---------------------------------------------------------------------------
# 页面质量门控基准
# ---------------------------------------------------------------------------


def load_page_dataset(path: str | Path | None = None) -> dict[str, Any]:
    """读取并校验页面质量门控基准数据。"""
    target = Path(path) if path is not None else DEFAULT_PAGE_DATASET
    payload = _read_json(target, "页面基准数据")
    name = _require_str(payload.get("name", target.stem), "name")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description 必须是字符串")
    raw_samples = payload.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise ValueError("samples 必须是非空数组")
    samples: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_samples):
        if not isinstance(item, Mapping):
            raise ValueError(f"samples[{index}] 必须是对象")
        sample_id = _require_str(item.get("id"), f"samples[{index}].id")
        if sample_id in seen_ids:
            raise ValueError(f"samples id 重复: {sample_id}")
        seen_ids.add(sample_id)
        category = _require_str(item.get("category"), f"samples[{sample_id}].category")
        expected = item.get("expected")
        if expected not in ("suspect", "ok"):
            raise ValueError(f"samples[{sample_id}].expected 必须是 suspect 或 ok")
        content = item.get("content")
        if not isinstance(content, str):
            raise ValueError(f"samples[{sample_id}].content 必须是字符串")
        content_type = item.get("content_type", "")
        if not isinstance(content_type, str):
            raise ValueError(f"samples[{sample_id}].content_type 必须是字符串")
        note = item.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"samples[{sample_id}].note 必须是字符串")
        samples.append(
            {
                "id": sample_id,
                "category": category,
                "expected": expected,
                "content": content,
                "content_type": content_type,
                "note": note.strip(),
            }
        )
    return {
        "name": name,
        "description": description.strip(),
        "samples": samples,
    }


def naive_page_gate(content: str, content_type: str = "") -> dict[str, Any]:
    """朴素基线：内容中出现 script 标签即判为疑似壳/挑战页（忽略 content_type）。"""
    has_script = "<script" in content.casefold()
    return {
        "suspect": has_script,
        "verdict": "suspect" if has_script else "ok",
        "reasons": ["script_tag_present"] if has_script else [],
    }


def assess_page_quality(content: str, content_type: str = "") -> dict[str, Any]:
    """调用真实 smart3w_page_quality.assess_page_quality 的轻量包装。"""
    result = _assess_page_quality(content, content_type)
    return {
        "suspect": bool(result.get("suspect", False)),
        "verdict": str(result.get("verdict", "ok")),
        "reasons": list(result.get("reasons") or []),
        "content_kind": str(result.get("content_kind", "")),
        "visible_chars": int(result.get("visible_chars") or 0),
    }


def _page_prediction_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    tp = fp = tn = fn = 0
    for row in rows:
        expected_suspect = row.get("expected") == "suspect"
        predicted_suspect = bool(row.get("predicted_suspect"))
        if expected_suspect and predicted_suspect:
            tp += 1
        elif expected_suspect:
            fn += 1
        elif predicted_suspect:
            fp += 1
        else:
            tn += 1
    positives = tp + fn
    negatives = tn + fp
    total = len(rows)
    return {
        "samples": total,
        "positives": positives,
        "negatives": negatives,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "detection_rate": round(tp / positives, 4) if positives else None,
        "false_positive_rate": round(fp / negatives, 4) if negatives else None,
        "precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
        "accuracy": round((tp + tn) / total, 4) if total else None,
    }


def summarize_page_predictions(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """汇总检出/误报指标及逐类别指标。"""
    summary = _page_prediction_metrics(rows)
    categories: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        category = str(row.get("category", "unknown"))
        categories.setdefault(category, []).append(row)
    summary["by_category"] = {
        category: _page_prediction_metrics(category_rows)
        for category, category_rows in categories.items()
    }
    return summary


def run_page_quality_benchmark(dataset: Mapping[str, Any]) -> dict[str, Any]:
    """在已加载的页面数据上比较朴素 script 启发式与真实质量门控。"""
    raw_samples = dataset.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise ValueError("页面基准数据缺少非空 samples")
    baseline_rows: list[dict[str, Any]] = []
    optimized_rows: list[dict[str, Any]] = []
    for item in raw_samples:
        if not isinstance(item, Mapping):
            raise ValueError("页面样本必须是对象")
        sample_id = _require_str(item.get("id"), "sample.id")
        category = _require_str(item.get("category"), f"samples[{sample_id}].category")
        expected = item.get("expected")
        if expected not in ("suspect", "ok"):
            raise ValueError(f"samples[{sample_id}].expected 必须是 suspect 或 ok")
        content = item.get("content")
        if not isinstance(content, str):
            raise ValueError(f"samples[{sample_id}].content 必须是字符串")
        content_type = item.get("content_type", "")
        if not isinstance(content_type, str):
            raise ValueError(f"samples[{sample_id}].content_type 必须是字符串")
        expected_suspect = expected == "suspect"

        baseline_gate = naive_page_gate(content, content_type)
        baseline_suspect = bool(baseline_gate["suspect"])
        baseline_rows.append(
            {
                "id": sample_id,
                "category": category,
                "expected": expected,
                "predicted_suspect": baseline_suspect,
                "verdict": baseline_gate["verdict"],
                "correct": baseline_suspect == expected_suspect,
                "reasons": baseline_gate["reasons"],
                "content_kind": "",
                "visible_chars": None,
            }
        )

        optimized_gate = assess_page_quality(content, content_type)
        optimized_suspect = bool(optimized_gate["suspect"])
        optimized_rows.append(
            {
                "id": sample_id,
                "category": category,
                "expected": expected,
                "predicted_suspect": optimized_suspect,
                "verdict": optimized_gate["verdict"],
                "correct": optimized_suspect == expected_suspect,
                "reasons": optimized_gate["reasons"],
                "content_kind": optimized_gate["content_kind"],
                "visible_chars": optimized_gate["visible_chars"],
            }
        )
    return {
        "dataset": dataset.get("name", ""),
        "description": dataset.get("description", ""),
        "baseline": {
            "metrics": summarize_page_predictions(baseline_rows),
            "samples": baseline_rows,
        },
        "optimized": {
            "metrics": summarize_page_predictions(optimized_rows),
            "samples": optimized_rows,
        },
    }


# ---------------------------------------------------------------------------
# 汇总、Markdown 报告与 CLI
# ---------------------------------------------------------------------------


def run_benchmark(
    suite: str = "all",
    *,
    k: int | None = None,
    search_data: str | Path | None = None,
    extraction_data: str | Path | None = None,
    pages_data: str | Path | None = None,
    extra_runs: Sequence[str | Path] = (),
    live: bool | None = None,
    allow_live: bool | None = None,
    live_manifest: str | Path | None = None,
    record_fixtures: str | Path | None = None,
) -> dict[str, Any]:
    """运行一个或全部离线基准套件并返回结构化报告。

    默认严格离线。只有显式传入 live=True 或 allow_live=True 时才委托给
    smart3w_live_benchmark 访问公网；live_manifest/record_fixtures 仅用于 live 模式。
    保留既有位置/关键字参数与离线报告结构，旧调用方无需修改。
    """
    if live is True and allow_live is False:
        raise ValueError("live=True 与 allow_live=False 冲突")
    live_requested = live is True or allow_live is True
    if not live_requested:
        if live_manifest is not None or record_fixtures is not None:
            raise ValueError("--live-manifest/--record-fixtures 仅在显式 --live/--allow-live 时可用")
        if live is not None and not isinstance(live, bool):
            raise ValueError("live 必须是布尔值")
        if allow_live is not None and not isinstance(allow_live, bool):
            raise ValueError("allow_live 必须是布尔值")
    else:
        if suite != "all" or k is not None or search_data is not None or extraction_data is not None or pages_data is not None or extra_runs:
            raise ValueError("live 模式由 manifest 配置驱动，不支持同时使用 --suite/--k/--*-data/--runs")
        from smart3w_live_benchmark import run_live_benchmark

        return run_live_benchmark(
            allow_live=True,
            manifest_path=live_manifest,
            record_fixtures=record_fixtures,
        )
    if suite not in ("all", *SUITE_NAMES):
        raise ValueError(f"未知套件: {suite!r}（可选 all/search/extraction/pages）")
    if k is not None:
        _validate_k(k)
    extra_paths = list(extra_runs)
    if extra_paths and suite not in ("all", "search"):
        raise ValueError("--runs 仅适用于 search 或 all 套件")
    suites_run = list(SUITE_NAMES) if suite == "all" else [suite]
    report: dict[str, Any] = {
        "benchmark": "smart3w-offline-quality-benchmark",
        "schema_version": 1,
        "smart3w_version": __version__,
        "offline": True,
        "network_used": False,
        "disclaimer": DISCLAIMER,
        "suites_run": suites_run,
    }
    if "search" in suites_run:
        search_dataset = load_search_dataset(search_data)
        loaded_external = _load_extra_run_files(extra_paths)
        report["search"] = run_search_benchmark(
            search_dataset, k=k, extra_runs=loaded_external
        )
    if "extraction" in suites_run:
        extraction_dataset = load_extraction_dataset(extraction_data)
        report["extraction"] = run_extraction_benchmark(extraction_dataset)
    if "pages" in suites_run:
        page_dataset = load_page_dataset(pages_data)
        report["pages"] = run_page_quality_benchmark(page_dataset)
    return report


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(cell) for cell in row) + " |")
    return lines


def _markdown_search(report: Mapping[str, Any]) -> list[str]:
    search = report.get("search")
    if not isinstance(search, Mapping):
        return []
    k = search.get("k")
    lines = ["## 搜索排序（离线夹具）", ""]
    lines.append(f"- 数据集：`{search.get('dataset', '')}`")
    lines.append(
        f"- 查询数：{len(search.get('queries') or [])}，带分级 qrels：{search.get('qrels_queries')}，k={k}"
    )
    lines.append(
        "- 运行说明：baseline 为各 provider 原始结果按顺序拼接；optimized 经 smart3w_query 过滤与 "
        "smart3w_rank 去重/重排/多样性截断；fusion 经 smart3w_fusion 合并后重排；其他命名为外部输入 run。"
    )
    lines.append("")
    lines.append("### 总体对比")
    lines.append("")
    run_rows: list[list[Any]] = []
    runs = search.get("runs")
    if isinstance(runs, Mapping):
        for name, payload in runs.items():
            if not isinstance(payload, Mapping):
                continue
            overall = payload.get("overall")
            if not isinstance(overall, Mapping):
                continue
            run_rows.append(
                [
                    name,
                    overall.get("ndcg_at_k"),
                    overall.get("mrr"),
                    overall.get("hit_at_k"),
                    overall.get("queries"),
                    overall.get("missing_queries"),
                    overall.get("empty_result_queries"),
                ]
            )
    lines.extend(
        _md_table(
            ["运行", f"nDCG@{k}", f"MRR@{k}", f"Hit@{k}", "查询数", "缺失查询", "空结果查询"],
            run_rows,
        )
    )
    provider_rows: list[list[Any]] = []
    provider_runs = search.get("provider_runs")
    if isinstance(provider_runs, Mapping):
        for name, payload in provider_runs.items():
            if not isinstance(payload, Mapping):
                continue
            overall = payload.get("overall")
            if not isinstance(overall, Mapping):
                continue
            provider_rows.append(
                [
                    name,
                    overall.get("ndcg_at_k"),
                    overall.get("mrr"),
                    overall.get("hit_at_k"),
                    overall.get("qrels_queries"),
                    overall.get("missing_queries"),
                    overall.get("empty_result_queries"),
                ]
            )
    if provider_rows:
        lines.extend(["", "### 逐来源/provider 对比（各来源原始候选列表单独评估）", ""])
        lines.extend(
            _md_table(
                [
                    "来源/provider",
                    f"nDCG@{k}",
                    f"MRR@{k}",
                    f"Hit@{k}",
                    "已评估查询",
                    "缺失查询",
                    "空结果查询",
                ],
                provider_rows,
            )
        )
    lines.append("")
    return lines


def _markdown_extraction(report: Mapping[str, Any]) -> list[str]:
    extraction = report.get("extraction")
    if not isinstance(extraction, Mapping):
        return []
    lines = ["## 抓取正文抽取保真（离线夹具）", ""]
    lines.append(f"- 数据集：`{extraction.get('dataset', '')}`")
    weights = extraction.get("weights")
    if isinstance(weights, Mapping):
        weight_text = "，".join(
            f"{dimension}={_fmt(weights.get(dimension))}" for dimension in EXTRACTION_DIMENSIONS
        )
        lines.append(f"- 评分权重：{weight_text}；某维度不适用时剔除并重新归一。")
    lines.append(
        "- 压缩比 = 输出 UTF-8 字节 / 输入 UTF-8 字节，仅作描述，不参与综合分；长度本身不计为质量。"
    )
    lines.extend(["", "### 总体对比", ""])
    overall_rows: list[list[Any]] = []
    for label in ("baseline", "optimized"):
        suite = extraction.get(label)
        if not isinstance(suite, Mapping):
            continue
        overall = suite.get("overall")
        if not isinstance(overall, Mapping):
            continue
        overall_rows.append(
            [
                label,
                overall.get("overall_score"),
                overall.get("recall"),
                overall.get("cleanliness"),
                overall.get("structure"),
                overall.get("compression_ratio"),
                overall.get("samples"),
            ]
        )
    lines.extend(
        _md_table(
            ["运行", "综合分", "Recall", "清洁度", "结构保持", "压缩比（仅描述）", "样本数"],
            overall_rows,
        )
    )
    baseline_samples = (
        extraction.get("baseline", {}).get("samples", [])
        if isinstance(extraction.get("baseline"), Mapping)
        else []
    )
    optimized_samples = (
        extraction.get("optimized", {}).get("samples", [])
        if isinstance(extraction.get("optimized"), Mapping)
        else []
    )
    if isinstance(baseline_samples, list) and isinstance(optimized_samples, list) and baseline_samples:
        lines.extend(["", "### 逐样本对比", ""])
        optimized_by_id = {
            str(row.get("id")): row
            for row in optimized_samples
            if isinstance(row, Mapping)
        }
        sample_rows: list[list[Any]] = []
        for base in baseline_samples:
            if not isinstance(base, Mapping):
                continue
            sample_id = str(base.get("id", ""))
            opt = optimized_by_id.get(sample_id, {})
            sample_rows.append(
                [
                    sample_id,
                    base.get("overall_score"),
                    opt.get("overall_score"),
                    base.get("recall"),
                    opt.get("recall"),
                    base.get("cleanliness"),
                    opt.get("cleanliness"),
                    base.get("structure"),
                    opt.get("structure"),
                ]
            )
        lines.extend(
            _md_table(
                [
                    "样本",
                    "baseline 综合",
                    "optimized 综合",
                    "baseline Recall",
                    "optimized Recall",
                    "baseline 清洁度",
                    "optimized 清洁度",
                    "baseline 结构",
                    "optimized 结构",
                ],
                sample_rows,
            )
        )
    lines.append("")
    return lines


def _markdown_pages(report: Mapping[str, Any]) -> list[str]:
    pages = report.get("pages")
    if not isinstance(pages, Mapping):
        return []
    lines = ["## JS 页面与质量门控（离线夹具）", ""]
    lines.append(f"- 数据集：`{pages.get('dataset', '')}`")
    lines.extend(["", "### 总体对比", ""])
    metrics_rows: list[list[Any]] = []
    for label in ("baseline", "optimized"):
        suite = pages.get(label)
        if not isinstance(suite, Mapping):
            continue
        metrics = suite.get("metrics")
        if not isinstance(metrics, Mapping):
            continue
        metrics_rows.append(
            [
                label,
                metrics.get("detection_rate"),
                metrics.get("false_positive_rate"),
                metrics.get("precision"),
                metrics.get("accuracy"),
                metrics.get("tp"),
                metrics.get("fp"),
                metrics.get("tn"),
                metrics.get("fn"),
                metrics.get("samples"),
            ]
        )
    lines.extend(
        _md_table(
            ["运行", "检出率", "误报率", "精确率", "准确率", "TP", "FP", "TN", "FN", "样本数"],
            metrics_rows,
        )
    )
    base_samples = (
        pages.get("baseline", {}).get("samples", [])
        if isinstance(pages.get("baseline"), Mapping)
        else []
    )
    opt_samples = (
        pages.get("optimized", {}).get("samples", [])
        if isinstance(pages.get("optimized"), Mapping)
        else []
    )
    if isinstance(base_samples, list) and isinstance(opt_samples, list) and base_samples:
        optimized_by_id = {
            str(row.get("id")): row for row in opt_samples if isinstance(row, Mapping)
        }
        sample_rows: list[list[Any]] = []
        for base in base_samples:
            if not isinstance(base, Mapping):
                continue
            sample_id = str(base.get("id", ""))
            opt = optimized_by_id.get(sample_id, {})
            reasons = opt.get("reasons")
            reason_text = ", ".join(str(reason) for reason in reasons) if isinstance(reasons, list) else ""
            sample_rows.append(
                [
                    sample_id,
                    base.get("category"),
                    base.get("expected"),
                    base.get("verdict"),
                    opt.get("verdict"),
                    reason_text,
                ]
            )
        lines.extend(["", "### 逐样本判定", ""])
        lines.extend(
            _md_table(
                ["样本", "类别", "期望", "baseline 判定", "optimized 判定", "optimized 原因"],
                sample_rows,
            )
        )
    lines.append("")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    """把结构化基准报告渲染为可直接阅读的 Markdown 中文摘要。"""
    if not isinstance(report, Mapping):
        raise ValueError("report 必须是对象")
    if report.get("benchmark") == "smart3w-live-benchmark" or report.get("mode") == "live":
        from smart3w_live_benchmark import render_live_markdown

        return render_live_markdown(report)
    lines = ["# Smart3W 离线质量基准报告", ""]
    disclaimer = report.get("disclaimer") or DISCLAIMER
    lines.append(f"> {disclaimer}")
    lines.append("")
    version = report.get("smart3w_version")
    if version:
        lines.append(f"- Smart3W 版本：{version}")
    suites = report.get("suites_run")
    if isinstance(suites, list):
        lines.append(f"- 运行套件：{', '.join(str(item) for item in suites)}")
    lines.append(
        f"- 运行模式：离线（offline={bool(report.get('offline', True))}, "
        f"network_used={bool(report.get('network_used', False))}）"
    )
    lines.append("")
    lines.extend(_markdown_search(report))
    lines.extend(_markdown_extraction(report))
    lines.extend(_markdown_pages(report))
    lines.extend(
        [
            "---",
            "> 说明：以上数字来自离线夹具上的真实模块回归，仅用于可复现的实现对比，不代表实时公网检索或任意网站抓取质量。",
            "",
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smart3w_benchmark",
        description="Smart3W 离线检索/抓取质量基准（完全离线，不访问网络或第三方 API）",
    )
    parser.add_argument(
        "--suite",
        choices=("all", *SUITE_NAMES),
        default="all",
        help="要运行的套件（默认 all）",
    )
    parser.add_argument("--k", type=int, default=None, help="覆盖搜索排序基准的 k（1-100）")
    parser.add_argument("--search-data", metavar="FILE", default=None, help="搜索基准数据 JSON")
    parser.add_argument("--extraction-data", metavar="FILE", default=None, help="抽取基准数据 JSON")
    parser.add_argument("--pages-data", metavar="FILE", default=None, help="页面门控基准数据 JSON")
    parser.add_argument(
        "--runs",
        action="append",
        default=[],
        metavar="FILE",
        help="额外搜索运行结果 JSON，可重复传入（仅 search/all）",
    )
    parser.add_argument(
        "--json",
        dest="json_path",
        default=None,
        metavar="PATH",
        help="写入 JSON 报告的路径；'-' 表示标准输出",
    )
    parser.add_argument(
        "--markdown",
        dest="markdown_path",
        default=None,
        metavar="PATH",
        help="写入 Markdown 报告的路径；'-' 表示标准输出",
    )
    parser.add_argument(
        "--live",
        "--allow-live",
        dest="live",
        action="store_true",
        default=False,
        help="显式启用真实公网基准（默认离线；只有此开关才联网）",
    )
    parser.add_argument(
        "--live-manifest",
        metavar="FILE",
        default=None,
        help="live 基准 manifest（默认 eval/live_benchmark_manifest.json，仅 --live 时可用）",
    )
    parser.add_argument(
        "--record-fixtures",
        metavar="DIR",
        default=None,
        help="录制公开页面脱敏截断 fixture 的目录（仅 --live 且 manifest 标记 public_fixture 时写入）",
    )
    parser.add_argument(
        "--write-report",
        metavar="PATH",
        default=None,
        help="便捷写报告：PATH 以 .md 结尾时写 Markdown；否则 JSON 写 PATH、Markdown 写同目录同名 .md；显式 --json/--markdown 优先",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        report = run_benchmark(
            args.suite,
            k=args.k,
            search_data=args.search_data,
            extraction_data=args.extraction_data,
            pages_data=args.pages_data,
            extra_runs=args.runs or (),
            live=args.live,
            allow_live=args.live,
            live_manifest=args.live_manifest,
            record_fixtures=args.record_fixtures,
        )
        markdown = render_markdown(report)
        json_path = args.json_path
        markdown_path = args.markdown_path
        if args.write_report is not None:
            if args.write_report == "-":
                raise ValueError("--write-report 需要文件路径；标准输出请用 --json - 或 --markdown -")
            write_target = Path(args.write_report)
            if write_target.suffix.lower() in (".md", ".markdown"):
                if markdown_path is None:
                    markdown_path = str(write_target)
            else:
                if json_path is None:
                    json_path = str(write_target)
                if markdown_path is None:
                    markdown_path = str(write_target.with_suffix(".md"))
        if json_path == "-" and markdown_path == "-":
            raise ValueError("--json 与 --markdown 不能同时输出到标准输出 '-'")
        wrote_stdout = False
        if json_path is not None:
            json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            if json_path == "-":
                sys.stdout.write(json_text)
                wrote_stdout = True
            else:
                Path(json_path).write_text(json_text, encoding="utf-8")
        if markdown_path is not None:
            if markdown_path == "-":
                sys.stdout.write(markdown)
                wrote_stdout = True
            else:
                Path(markdown_path).write_text(markdown, encoding="utf-8")
        if json_path is None and markdown_path is None and not wrote_stdout:
            sys.stdout.write(markdown)
    except (ValueError, OSError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
