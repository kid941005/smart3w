"""打包完整性回归测试：pyproject 声明的顶层模块必须覆盖所有源码模块。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _declared_modules() -> list[str]:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"^py-modules = \[(.*?)\]", text, re.MULTILINE | re.DOTALL)
    assert match, "pyproject.toml 缺少 [tool.setuptools] py-modules"
    return re.findall(r'"([^"]+)"', match.group(1))


def test_all_top_level_modules_are_declared():
    declared = set(_declared_modules())
    source = {path.stem for path in ROOT.glob("smart3w_*.py")}
    source.add("mcp_server")
    missing = source - declared
    assert not missing, f"顶层模块未在 pyproject.toml py-modules 声明，不会进入 wheel/镜像: {sorted(missing)}"


def test_declared_modules_exist():
    missing = [name for name in _declared_modules() if not (ROOT / f"{name}.py").is_file()]
    assert not missing, f"pyproject.toml 声明的模块文件不存在: {missing}"


def test_entry_point_module_declared():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'smart3w-mcp = "mcp_server:main"' in text
    assert "mcp_server" in _declared_modules()
