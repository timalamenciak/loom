#!/usr/bin/env python
"""Fail if the exporter or renderers name a CAMO slot in code.

Loom is driven by the LinkML schema: the serializer and renderers must reach
every slot through loom_ui.yaml ``bindings`` and SchemaView, never through a
string literal. This collects every slot name and alias declared by every
bundled schema (config/schema/camo-*.yaml) and reports each non-docstring
string constant in the checked files that equals one.

    python scripts/check_slot_literals.py [files...]

Defaults to apps/export/serializer.py and apps/export/renderers.py. Exit 0
when clean, 1 with one line per offending literal otherwise. Run by
validate.sh.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILES = ("apps/export/serializer.py", "apps/export/renderers.py")


def schema_slot_names(schema_dir: Path) -> set[str]:
    from linkml_runtime.utils.schemaview import SchemaView

    names: set[str] = set()
    for path in sorted(schema_dir.glob("camo-*.yaml")):
        view = SchemaView(str(path))
        for slot_name, slot in view.all_slots().items():
            names.add(str(slot_name))
            names.update(str(a) for a in (slot.aliases or []))
        for class_name in view.all_classes():
            for slot in view.class_induced_slots(class_name):
                names.add(str(slot.name))
                names.update(str(a) for a in (slot.aliases or []))
    return names


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def offending_literals(path: Path, slot_names: set[str]) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings = _docstring_nodes(tree)
    hits = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and node.value in slot_names
        ):
            hits.append((node.lineno, node.value))
    return sorted(hits)


def main(argv: list[str]) -> int:
    files = [ROOT / f for f in (argv or DEFAULT_FILES)]
    slot_names = schema_slot_names(ROOT / "config" / "schema")
    failures = 0
    for path in files:
        for lineno, literal in offending_literals(path, slot_names):
            rel = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
            print(
                f"{rel}:{lineno}: CAMO slot name {literal!r} as a string literal "
                "— resolve it through loom_ui.yaml bindings instead."
            )
            failures += 1
    if failures:
        return 1
    print(
        f"No CAMO slot-name literals in {', '.join(str(f) for f in argv or DEFAULT_FILES)}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
