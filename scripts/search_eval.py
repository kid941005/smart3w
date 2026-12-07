#!/usr/bin/env python3
"""运行 Smart3W 搜索质量评估集，输出 hit@k / MRR 等指标。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from smart3w_core import search_web  # noqa: E402
from smart3w_eval import DEFAULT_DATASET, load_queries, run_evaluation  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET), help="评估集 JSON 路径")
    parser.add_argument("--provider", default="", help="provider，留空读环境变量")
    parser.add_argument("--fallback", default="", help="fallback 链，留空读环境变量")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0 表示全部）")
    parser.add_argument("--k", type=int, default=10, help="hit@k 的 k，默认 10")
    parser.add_argument("--fail-under", type=float, default=None, help="hit_rate 低于该值时退出码 2")
    args = parser.parse_args()

    if args.k < 1 or args.k > 100:
        parser.error("--k 必须是 1-100")
    if args.limit < 0:
        parser.error("--limit 不能为负数")
    queries = load_queries(args.dataset)
    if args.limit:
        queries = queries[: args.limit]

    def search_one(spec: dict) -> dict:
        return search_web(
            spec["query"],
            spec.get("count", 10),
            provider=args.provider,
            fallback=args.fallback,
            intent=spec.get("note", ""),
        )

    total = len(queries)

    def progress(spec: dict, row: dict) -> None:
        index = queries.index(spec) + 1
        print(
            f"[{index}/{total}] {spec['id']}: hit={row['hit_at_k']} "
            f"mrr={row['mrr']:.3f} provider={row['provider'] or '-'}",
            file=sys.stderr,
        )

    report = run_evaluation(queries, search_one, k=args.k, progress=progress)
    print(json.dumps(report, ensure_ascii=False, indent=2))

    summary = report["summary"]
    print(
        f"hit_rate={summary['hit_rate']} mrr={summary['mrr']} "
        f"domain_hit_rate={summary['domain_hit_rate']} "
        f"term_hit_rate={summary['term_hit_rate']} "
        f"success_rate={summary['success_rate']}",
        file=sys.stderr,
    )
    if args.fail_under is not None and summary["hit_rate"] < args.fail_under:
        print(
            f"hit_rate {summary['hit_rate']} 低于阈值 {args.fail_under}",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
