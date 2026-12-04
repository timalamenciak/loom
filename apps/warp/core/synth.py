"""Minimal records: the least a class's form can hold and still bind.

For the contract tests (tests/warp/test_contract.py, `manage.py warp
contract`): every required slot gets a value of its widget's kind, nested
classes recursively, so a group added in WARP is exercised through the form
spec, binding and fragment checks without anyone writing a fixture for it.
The values are placeholders (`TODO:` terms, the first enum value), never data.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Sequence

from apps.warp.core import formspec

PLACEHOLDER_PREFIX = "TODO"
# Tried in order against a slot's pattern; a release whose pattern none fits
# fails the contract, which is the point: Loom has no value to propose.
PATTERNED = ("2020", "2020-01-01", "2020-01-01T00:00:00Z", "TODO:x", "XXX", "x", "1")


def _value(spec: formspec.Field, handles: Mapping[str, Iterable[str]]) -> Any:
    widget = spec.widget
    if spec.pattern and widget in ("text", "textarea", "term", "date", "datetime"):
        for candidate in PATTERNED:
            if re.search(spec.pattern, candidate):
                return candidate
        raise LookupError(f"no placeholder fits {spec.path}'s pattern {spec.pattern}")
    if widget in ("select", "autocomplete"):
        return spec.choices[0][0]
    if widget == "checkbox":
        return False
    if widget == "integer":
        return 1
    if widget == "number":
        return 1.5
    if widget == "date":
        return "2020"
    if widget == "datetime":
        return "2020-01-01T00:00"
    if widget == "term":
        if spec.free_text and PLACEHOLDER_PREFIX not in spec.allowed_prefixes:
            return f"placeholder {spec.name}"
        return f"{PLACEHOLDER_PREFIX}:{spec.name}"
    if widget in ("node", "statement", "record", "node_or_value"):
        known = list(handles.get(spec.target or "", ()))
        if known:
            return known[0]
        if spec.choices:
            return spec.choices[0][0]
        raise LookupError(f"no {spec.target} handle to give {spec.path}")
    if widget == "fieldset":
        return _record(spec.fields, handles, spec.alternatives)
    if widget == "json":
        return {}
    return f"placeholder {spec.name}"


def _record(
    fields: list[formspec.Field],
    handles: Mapping[str, Iterable[str]],
    alternatives: Sequence[tuple[str, tuple[str, ...]]] = (),
) -> dict[str, Any]:
    by_name = {spec.name: spec for spec in fields}
    wanted = {spec.name for spec in fields if spec.required}
    for _, slots in alternatives:  # the first of each "one of these is required"
        if not wanted & set(slots):
            wanted.add(next(s for s in slots if s in by_name))
    record = {}
    for spec in fields:
        if spec.name in wanted:
            value = _value(spec, handles)
            record[spec.name] = [value] if spec.multivalued else value
    return record


def minimal_record(
    schema: Any, class_name: str, handles: Mapping[str, Iterable[str]] | None = None
) -> dict[str, Any]:
    """`class_name`'s required authorable slots, each with a placeholder."""
    return _record(
        formspec.form_spec(schema, class_name),
        handles or {},
        schema.required_alternatives(class_name),
    )
