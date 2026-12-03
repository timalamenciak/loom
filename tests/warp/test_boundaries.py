"""apps/warp/core is WARP's framework-free core: every workflow builds on it,
and it depends on none of them."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

LOOM_ROOT = Path(__file__).resolve().parents[2]
CORE = LOOM_ROOT / "apps" / "warp" / "core"
# The only Loom package core may import is itself.
ALLOWED_LOOM = ("apps.warp.core",)


def imported_modules(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def test_core_imports_no_django_and_no_workflow_app():
    problems = []
    for path in sorted(CORE.rglob("*.py")):
        for module in imported_modules(path):
            top = module.split(".")[0]
            if top == "django" or (
                top in ("apps", "loom") and not module.startswith(ALLOWED_LOOM)
            ):
                problems.append(f"{path.relative_to(LOOM_ROOT)}: {module}")
    assert not problems, problems


def test_importing_core_loads_no_django():
    modules = sorted(
        "apps.warp.core." + ".".join(path.relative_to(CORE).with_suffix("").parts)
        for path in CORE.rglob("*.py")
        if path.name != "__init__.py"
    )
    code = (
        "import importlib, sys\n"
        f"for name in {modules!r}: importlib.import_module(name)\n"
        "found = sorted(m for m in sys.modules if m.split('.')[0] == 'django')\n"
        "assert not found, found\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=LOOM_ROOT, check=True)
