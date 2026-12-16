#!/usr/bin/env python3
"""Smart3W 学术检索 CLI：与 MCP smart3w_scholar 共用同一实现，stdout 仅输出 JSON。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_mcp_tools.scholar import smart3w_scholar  # noqa: E402
from smart3w_scholar import SCHOLAR_ACTIONS, SCHOLAR_FETCH_MODES, SCHOLAR_SORTS, SCHOLAR_SOURCES  # noqa: E402
from smart3w_version import __version__  # noqa: E402


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smart3w_scholar",
        description="Smart3W 学术检索（OpenAlex/Crossref 元数据与开放全文安全抓取）；输出 JSON",
    )
    parser.add_argument("--version", action="version", version=f"smart3w-scholar {__version__}")
    parser.add_argument("action", choices=SCHOLAR_ACTIONS, help="search/work/citations/references/fulltext")
    parser.add_argument("target", nargs="?", default="", help="search 的查询词；其他 action 的 DOI 或 OpenAlex Work ID")
    parser.add_argument(
        "--source",
        choices=SCHOLAR_SOURCES,
        default="auto",
        help="学术元数据来源，默认 auto（OpenAlex 失败回退 Crossref）",
    )
    parser.add_argument("--count", type=int, default=10, help="每页结果数 1-25（默认 10）")
    parser.add_argument("--page", type=int, default=1, help="从 1 开始的页码（最大 50）")
    parser.add_argument("--year-from", type=int, default=0, help="起始发表年份，0 表示不限")
    parser.add_argument("--year-to", type=int, default=0, help="结束发表年份，0 表示不限")
    parser.add_argument("--open-access-only", action="store_true", help="仅开放获取作品（OpenAlex）")
    parser.add_argument("--sort", choices=SCHOLAR_SORTS, default="relevance", help="relevance/cited/newest")
    parser.add_argument("--no-abstract", action="store_true", help="不返回摘要")
    parser.add_argument("--fetch-mode", choices=SCHOLAR_FETCH_MODES, default="smart", help="fulltext 的抓取策略")
    parser.add_argument("--timeout", type=int, default=20, help="每次 HTTP 请求超时秒数 1-120（默认 20）")
    parser.add_argument("--max-chars", type=int, default=20000, help="全文最大字符数，0 表示不截断（上限 200000）")
    parser.add_argument("--content-query", default="", help="按相关度筛选全文段落")
    parser.add_argument("--max-tokens", type=int, default=0, help="全文的大致 token 预算，0 表示不限")
    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = _parser().parse_args(argv)
    result = smart3w_scholar(
        action=args.action,
        query=args.target if args.action == "search" else "",
        identifier=args.target if args.action != "search" else "",
        source=args.source,
        count=args.count,
        page=args.page,
        year_from=args.year_from,
        year_to=args.year_to,
        open_access_only=args.open_access_only,
        sort=args.sort,
        include_abstract=not args.no_abstract,
        fetch_mode=args.fetch_mode,
        timeout=args.timeout,
        max_chars=args.max_chars,
        content_query=args.content_query,
        max_tokens=args.max_tokens,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("success") is True else 1


if __name__ == "__main__":
    sys.exit(main())
