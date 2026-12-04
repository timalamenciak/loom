"""The graph preview of a manual annotation, from its rows (no worker call).

Each node is a node; each statement with a subject and an object is an edge
between them, coloured by its group and dashed until a person has finished
it. An object that is a value rather than a node (`node_or_value` slots)
becomes a value node; a handle that names nothing becomes a "missing" node.
graph-preview.js draws the payload.
"""

from __future__ import annotations

from typing import Any

from apps.warp.core import formspec

from .models import AnnotationSet, Statement

FORMAT = "loom-graph-preview/2"
ENDS = ("subject", "object")  # EcoStatement's frame slots


def payload(aset: AnnotationSet) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    for node in aset.nodes.all():
        nodes[node.handle] = {
            "id": node.handle,
            "label": node.name or node.handle,
            "group": node.template or node.record.get("entity_type") or "node",
            "properties": {
                "id": node.handle,
                **node.record,
                **({"definition": node.definition} if node.definition else {}),
            },
        }
    known_statements = {s.handle for s in aset.statements.all()}
    edges = []
    for statement in aset.statements.all():
        ends = []
        for end in ENDS:
            value = statement.record.get(end)
            if not isinstance(value, str) or not value:
                break
            if value not in nodes:
                kind = (
                    "statement"
                    if value in known_statements
                    else "missing" if value.startswith(("node:", "@")) else "value"
                )
                nodes[value] = {
                    "id": value,
                    "label": value,
                    "group": kind,
                    "properties": {"id": value},
                }
            ends.append(value)
        if len(ends) != len(ENDS):
            continue
        edges.append(
            {
                "id": statement.handle,
                "from": ends[0],
                "to": ends[1],
                "label": statement.predicate,
                "group": formspec.label(statement.group),
                "dashed": statement.status == Statement.STATUS_DRAFT,
                "properties": {
                    "statement": statement.handle,
                    "group": statement.group,
                    "status": statement.status,
                    "predicate": statement.predicate,
                    "warp_sentence": (statement.rendering or {}).get("text", ""),
                    "record": statement.record,
                },
            }
        )
    node_counts: dict[str, int] = {}
    for node in nodes.values():
        node_counts[node["group"]] = node_counts.get(node["group"], 0) + 1
    edge_counts: dict[str, int] = {}
    for edge in edges:
        edge_counts[edge["group"]] = edge_counts.get(edge["group"], 0) + 1
    return {
        "format": FORMAT,
        "nodes": list(nodes.values()),
        "edges": edges,
        "node_groups": sorted(g for g in node_counts if g != "missing"),
        "edge_groups": sorted(edge_counts),
        "node_group_counts": node_counts,
        "edge_group_counts": edge_counts,
    }
