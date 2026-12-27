#!/usr/bin/env python3
"""evidence_audit.py — 确定性证据审计 CLI：读取 Markdown 报告与 sources JSON，输出 JSON。

用法示例：
    python scripts/evidence_audit.py --report answer.md --sources sources.json
    python scripts/evidence_audit.py --report answer.md --sources sources.json --fail-on-flagged

--fail-on-flagged：审计未通过（存在 flagged claim、未知/未抓取 URL 或未知证据 ID）时退出码 1；
输入/解析错误退出码 2。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_evidence_audit import audit_report


def _load_sources(path: Path) -> list[dict[str, Any]]:
    data: Any = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and "sources" in data:
        data = data["sources"]
    if not isinstance(data, list):
        raise ValueError('sources JSON 必须是数组，或 {"sources": [...]}')
    if not all(isinstance(item, dict) for item in data):
        raise ValueError("sources JSON 数组的每一项都必须是对象")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="确定性证据审计（零 LLM、纯标准库）")
    parser.add_argument("--report", required=True, help="Markdown 报告文件路径（- 表示标准输入）")
    parser.add_argument("--sources", required=True, help='sources JSON 文件路径（数组或 {"sources": [...]}）')
    parser.add_argument(
        "--evidence-id",
        action="append",
        default=[],
        dest="evidence_ids",
        help="额外已知证据 ID，可重复指定",
    )
    parser.add_argument(
        "--fail-on-flagged",
        action="store_true",
        help="审计未通过（存在 flagged/未知或未抓取引用）时退出码 1",
    )
    args = parser.parse_args(argv)
    try:
        if args.report == "-":
            report = sys.stdin.read()
        else:
            report = Path(args.report).read_text(encoding="utf-8-sig")
        sources = _load_sources(Path(args.sources))
    except (OSError, ValueError) as exc:
        print(f"evidence_audit: {exc}", file=sys.stderr)
        return 2
    result = audit_report(report, sources, evidence_ids=args.evidence_ids or None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.fail_on_flagged and not result["success"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
