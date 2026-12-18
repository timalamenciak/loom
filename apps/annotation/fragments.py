"""A manual annotation as WARP sees it: rows to a `warp-fragment/1`.

The set's nodes, supporting records and statements become one fragment
(`warp_fragment.build_manual_fragment`), with the document as the source and
the person as the annotator, so the same checks, assembly, derivation and
rendering serve this workflow and the interstitial one. A statement is
checked with only what it reaches (the nodes and records it names, and what
they name), so an unfinished node elsewhere in the set is not its problem.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from django.utils import timezone

from apps.warp.core import policy, warp_fragment

from .models import AnnotationSet, Statement


def source_state(aset: AnnotationSet) -> dict[str, Any]:
    """The document, as the assembler's paper state carries it. Its key is the
    document's, so every annotator's IDs for one paper share a paper part."""
    document = aset.assignment.document
    record = {
        "title": document.title,
        "doi": document.doi or None,
        "pmid": document.pmid or None,
        "year": document.year,
        "authors": list(document.authors or []),
    }
    return {
        "id": f"d{document.pk}",
        "citation": document.title,
        "source_document": {"record": {k: v for k, v in record.items() if v}},
    }


def source(aset: AnnotationSet) -> dict[str, Any]:
    return warp_fragment.source_records(source_state(aset))


def annotation_key(aset: AnnotationSet) -> str:
    """The annotation part of this set's statement IDs (identity rule /2)."""
    return f"assignment-{aset.assignment_id}"


def person(aset: AnnotationSet) -> dict[str, str]:
    user = aset.assignment.annotator
    return {"key": user.username, "name": user.get_full_name() or user.username}


def annotator(aset: AnnotationSet) -> dict[str, Any]:
    found = person(aset)
    return warp_fragment.person_agent(found["key"], found["name"])


def strings(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {s for v in value.values() for s in strings(v)}
    if isinstance(value, list):
        return {s for v in value for s in strings(v)}
    return {value} if isinstance(value, str) else set()


def statement_entry(statement: Statement) -> dict[str, Any]:
    return {
        "handle": statement.handle,
        "group": statement.group,
        "record": statement.record,
        "spans": [
            {"text": s.text, "start_char": s.start_char, "end_char": s.end_char}
            for s in statement.spans.order_by("start_char")
        ],
    }


def build(
    aset: AnnotationSet,
    schema: Any,
    statements: Iterable[Statement] | None = None,
    *,
    reach_only: bool = False,
    created: str | None = None,
) -> dict[str, Any]:
    """The fragment of `statements` (default: all of the set's). With
    `reach_only`, only the nodes and records they reach come along."""
    statements = list(aset.statements.all() if statements is None else statements)
    nodes = {n.handle: n for n in aset.nodes.all()}
    collections = {c.name: c for c in schema.supporting}
    records = [r for r in aset.records.all() if r.collection in collections]
    if reach_only:
        wanted: set[str] = set()
        frontier = strings([s.record for s in statements])
        by_handle = {r.handle: r for r in records}
        while frontier:
            handle = frontier.pop()
            if handle in wanted:
                continue
            wanted.add(handle)
            if handle in nodes:
                frontier |= strings(nodes[handle].definition or {})
            if handle in by_handle:
                frontier |= strings(by_handle[handle].record)
        nodes = {h: n for h, n in nodes.items() if h in wanted}
        records = [
            r
            for r in records
            if r.handle in wanted
            or collections[r.collection].class_name == policy.STUDY_CLASS
        ]
    supporting: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        key = collections[record.collection].key
        supporting.setdefault(record.collection, []).append(
            {**record.record, key: record.handle}
        )
    return warp_fragment.build_manual_fragment(
        schema,
        source(aset),
        statements=[statement_entry(s) for s in statements],
        nodes=[{**n.record, "id": n.handle} for n in nodes.values()],
        node_definitions=[
            {**n.definition, "node": n.handle} for n in nodes.values() if n.definition
        ],
        supporting=supporting,
        created=created or timezone.now().isoformat(timespec="seconds"),
    )


# Checks build their fragment as of this moment, so its hash says what was
# checked (the records), not when; exports use the time they are made.
CHECKED_AS_OF = "2000-01-01T00:00:00+00:00"


def fragment_hash(fragment: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(fragment, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
