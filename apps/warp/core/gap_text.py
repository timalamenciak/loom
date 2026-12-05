"""Gaps a curator kept as text, as they leave Loom.

A flagged slot holds `TODO:gap-<key>`. When a curator decides a phrase does
not justify a term ("keep as text"), the slot stays unresolved in Loom, but
an export must not carry the placeholder into the graph: a node definition
with such a filler is left out (a template variable takes only a term), and
any other slot holding it gets the phrase as text. WARP's own checks then
decide whether that slot may hold text; if it may not, the export is refused
with the reason, as for anything else.
"""

from __future__ import annotations

import copy
from typing import Any

GAP = "TODO:gap-"


def keep_as_text(records: dict[str, Any], kept: dict[str, str]) -> dict[str, Any]:
    """A copy of a fragment's records without the kept-as-text placeholders.

    `kept` maps each placeholder (`TODO:gap-<key>`) to its phrase.
    """
    out = copy.deepcopy(records)
    if not kept:
        return out
    if isinstance(out.get("node_definitions"), list):
        out["node_definitions"] = [
            definition
            for definition in out["node_definitions"]
            if not any(
                filler.get("value") in kept
                for filler in definition.get("fillers") or []
                if isinstance(filler, dict)
            )
        ]

    return substitute(out, kept)


def substitute(value: Any, mapping: dict[str, str]) -> Any:
    """A copy of `value` with every string that is a key of `mapping`
    replaced by its value (exports: kept-as-text phrases, and replacement
    terms in place of retired prototype terms)."""
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, dict):
        return {k: substitute(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, mapping) for v in value]
    return value


def open_gaps(value: Any, kept: dict[str, str] | None = None) -> set[str]:
    """The gap placeholders in `value` a curator has not kept as text."""
    if isinstance(value, str):
        return {value} if value.startswith(GAP) and value not in (kept or {}) else set()
    if isinstance(value, dict):
        return {g for v in value.values() for g in open_gaps(v, kept)}
    if isinstance(value, list):
        return {g for v in value for g in open_gaps(v, kept)}
    return set()


def header(lines: list[str]) -> bytes:
    """YAML comment lines that go before an export (they do not change what
    it reads as)."""
    return "".join(f"# {line}\n" for line in lines).encode("utf-8")
