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


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(".") if part.isdigit())


def test_certifi_pinned_at_or_above_fixed_version():
    """certifi security advisory (CVE-2026-144304): needs >= 2026.10.19."""
    fixed = _version_tuple("2026.10.19")
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    lock_match = re.search('name = "certifi"\nversion = "([^"]+)"', lock)
    assert lock_match, "uv.lock 缺少 certifi"
    assert _version_tuple(lock_match.group(1)) >= fixed
    for name in ("requirements.txt", "requirements-dev.txt"):
        text = (ROOT / name).read_text(encoding="utf-8")
        match = re.search(r"^certifi==([^\s;]+)", text, re.MULTILINE)
        assert match, f"{name} 缺少 certifi 固定版本"
        assert _version_tuple(match.group(1)) >= fixed, f"{name} 中 certifi 低于修复版本"
        assert match.group(1) == lock_match.group(1), f"{name} 与 uv.lock 的 certifi 版本不一致"
