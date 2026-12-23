#!/usr/bin/env python3
"""page_quality.py — fetch.sh 的页面质量门控 CLI（0=正常，3=疑似低质量页面，2=错误）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smart3w_page_quality import main

if __name__ == "__main__":
    raise SystemExit(main())
