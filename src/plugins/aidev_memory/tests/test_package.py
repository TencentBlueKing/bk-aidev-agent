from __future__ import annotations

import ast
from pathlib import Path

import aidev_memory

FORBIDDEN_TOP_LEVEL_IMPORTS = frozenset(
    {
        "django",
        "aidev_agent",
        "aidev_bkplugin",
        "aidev_wxbot",
        "aidev_ai_blueking",
    }
)


def test_package_exposes_version() -> None:
    assert isinstance(aidev_memory.__version__, str)
    assert aidev_memory.__version__


def test_zero_framework_dependency_boundary() -> None:
    package_root = Path(aidev_memory.__file__).resolve().parent
    violations: list[str] = []

    for py_file in sorted(package_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_module = alias.name.split(".", 1)[0]
                    if top_module in FORBIDDEN_TOP_LEVEL_IMPORTS:
                        violations.append(f"{py_file.relative_to(package_root)}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_module = node.module.split(".", 1)[0]
                if top_module in FORBIDDEN_TOP_LEVEL_IMPORTS:
                    violations.append(f"{py_file.relative_to(package_root)}: from {node.module} import ...")

    assert violations == [], f"检测到越界框架依赖：{violations}"
