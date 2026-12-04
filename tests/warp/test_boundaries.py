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


def loom_imports(root: Path) -> list[tuple[str, str]]:
    return [
        (str(path.relative_to(LOOM_ROOT)), module)
        for path in sorted(root.rglob("*.py"))
        for module in imported_modules(path)
        if module.split(".")[0] in ("apps", "loom")
    ]


def test_the_interstitial_engine_imports_only_itself_and_the_warp_core():
    engine = LOOM_ROOT / "apps" / "interstitial" / "engine"
    problems = [
        f"{path}: {module}"
        for path, module in loom_imports(engine)
        if not module.startswith(("apps.warp.core", "apps.interstitial.engine"))
    ]
    assert not problems, problems


def test_the_two_workflows_do_not_import_each_other():
    pairs = (("annotation", "apps.interstitial"), ("interstitial", "apps.annotation"))
    problems = [
        f"{path}: {module}"
        for app, other in pairs
        for path, module in loom_imports(LOOM_ROOT / "apps" / app)
        if module.startswith(other)
    ]
    assert not problems, problems


def test_application_code_never_imports_the_tests():
    """The Docker image ships `apps/` and `loom/` without `tests/`, so a
    feature that imports a test module works in a checkout and fails there."""
    problems = [
        f"{path.relative_to(LOOM_ROOT)}: {module}"
        for package in ("apps", "loom")
        for path in sorted((LOOM_ROOT / package).rglob("*.py"))
        for module in imported_modules(path)
        if module.split(".")[0] == "tests"
    ]
    assert not problems, problems
