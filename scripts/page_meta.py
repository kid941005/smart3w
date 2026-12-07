#!/usr/bin/env python3
"""从已下载的 HTML 文件提取页面发布时间，输出 JSON（供 fetch.sh/MCP 使用）。

用法: page_meta.py <html-file> [--url URL] [--content-type TYPE]
输出: {"published_at": "...", "published_at_source": "..."}；无法识别时输出 {}。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_dates import extract_page_metadata  # noqa: E402


def _read_html(path: str) -> str:
    raw = Path(path).read_bytes()[:2_000_000]
    if raw.startswith(b"%PDF") or raw.startswith(b"PK"):
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract publication time from HTML")
    parser.add_argument("path")
    parser.add_argument("--url", default="")
    parser.add_argument("--content-type", default="")
    args = parser.parse_args(argv)

    try:
        content_type = (args.content_type or "").lower()
        if content_type and not any(token in content_type for token in ("html", "xml", "text/plain")):
            print("{}")
            return 0
        meta = extract_page_metadata(_read_html(args.path), args.url)
        print(json.dumps(meta, ensure_ascii=False))
        return 0
    except Exception as exc:  # 元数据提取失败不能影响抓取主流程
        print(f"page_meta 失败: {exc}", file=sys.stderr)
        print("{}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
