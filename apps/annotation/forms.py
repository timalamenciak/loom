"""A WARP form spec, filled in, as the templates draw it.

`tree` walks a form spec (apps/warp/core/formspec.py) with the values a form
holds (binding.flatten's keys) and the errors binding reported, and gives
each field its input name, its value and its error; a repeatable field gets
one row per item and a blank row for adding one. Nothing here knows a WARP
class or slot: a new predicate group's statements are drawn the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from apps.warp.core import binding, formspec


@dataclass
class Widget:
    """One field at one input name."""

    spec: formspec.Field
    key: str  # the input name: dotted path with __, items indexed
    path: str  # the path binding reports errors at, e.g. "comparator[0].dose"
    depth: int
    value: str = ""
    error: str = ""
    children: list["Widget"] = field(default_factory=list)  # a fieldset's
    items: list["Widget"] = field(default_factory=list)  # a repeatable's rows
    blank: "Widget | None" = None  # the row a repeatable adds
    next_index: int = 0

    @property
    def token(self) -> str:
        """The placeholder a blank row's index is written as (one per depth, so
        a row nested in a row keeps its own)."""
        return f"__N{self.depth}__"

    @property
    def filled(self) -> bool:
        return bool(
            self.value
            or any(c.filled for c in self.children)
            or any(i.filled for i in self.items)
        )


def _item(spec, key, path, depth, values, errors) -> Widget:
    widget = Widget(spec, key, path, depth, error=errors.get(path, ""))
    if spec.widget == "fieldset":
        widget.children = tree(spec.fields, values, errors, key, path, depth + 1)
    else:
        widget.value = str(values.get(key, ""))
    return widget


def tree(
    fields: list[formspec.Field],
    values: Mapping[str, Any],
    errors: Mapping[str, str],
    prefix: str = "",
    path: str = "",
    depth: int = 0,
) -> list[Widget]:
    widgets = []
    for spec in fields:
        key = f"{prefix}{binding.SEPARATOR}{spec.name}" if prefix else spec.name
        where = f"{path}.{spec.name}" if path else spec.name
        if not spec.multivalued:
            widgets.append(_item(spec, key, where, depth, values, errors))
            continue
        pattern = re.compile(rf"^{re.escape(key)}{binding.SEPARATOR}(\d+)(?:__|$)")
        indices = sorted(
            {int(m.group(1)) for k in values for m in [pattern.match(k)] if m}
        )
        if not indices and spec.required:
            indices = [0]
        row = Widget(spec, key, where, depth, error=errors.get(where, ""))
        row.items = [
            _item(
                spec,
                f"{key}{binding.SEPARATOR}{i}",
                f"{where}[{i}]",
                depth + 1,
                values,
                errors,
            )
            for i in indices
        ]
        row.next_index = (max(indices) + 1) if indices else 0
        token = f"__N{depth + 1}__"
        row.blank = _item(
            spec, f"{key}{binding.SEPARATOR}{token}", f"{where}[]", depth + 1, {}, {}
        )
        widgets.append(row)
    return widgets


def split(widgets: list[Widget]) -> tuple[list[Widget], list[Widget]]:
    """(the required and prominent fields, the rest): a form shows the first
    and folds the second, open when any of them is filled in."""
    first = [w for w in widgets if w.spec.required or w.spec.prominent]
    return first, [w for w in widgets if w not in first]


def unplaced(errors: Mapping[str, str], widgets: list[Widget]) -> dict[str, str]:
    """Errors no drawn field shows (a class's 'one of these', say)."""
    shown: set[str] = set()

    def walk(items):
        for w in items:
            shown.add(w.path)
            walk(w.children)
            walk(w.items)

    walk(widgets)
    return {k: v for k, v in errors.items() if k not in shown}
