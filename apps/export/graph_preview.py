"""
Graph preview — turns serialize_graph() output into a vis-network payload for
the workbench preview pane. A read-only visualization adapter: the same
category of deterministic computed output as the Rosetta/FCM renderers.

Pass the graph's ``Bindings`` (apps/schemas/bindings.py) so node identifiers,
labels, groups and edge endpoints are read from the slots the pinned schema
actually uses (a node's ``id`` under CAMO 0.7+/0.8, ``node_id`` under 0.4.0).
Without bindings it falls back to probing common key names, so an arbitrary
LinkML-ish dict still renders.

This module is deliberately outside validate.sh's slot-literal check
(scripts/check_slot_literals.py): its *output* keys are vis-network's API
(``id``, ``label``, ``from``, ``to``, ``group``), which happen to coincide
with CAMO slot names. Every *read* of CAMO data goes through the bindings.
"""

from __future__ import annotations

from collections import Counter

# Schema-agnostic on purpose (CLAUDE.md principle 1): no CAMO slot is
# required — node grouping and edge labelling fall back through ordered
# key-probe lists to a generic "unspecified", so an in-progress graph with
# half-filled nodes/edges still renders. Ported in structure from the
# standalone linkml-graph-viewer tool. The fallback probes below are used
# only after the bound slot names.

_PREVIEW_NODE_GROUP_KEYS = ("entity_type", "category", "node_type", "type", "class")
_PREVIEW_EDGE_LABEL_KEYS = ("predicate", "relation", "relationship", "edge_type")
_PREVIEW_SUBJECT_KEYS = ("subject", "source", "from")
_PREVIEW_OBJECT_KEYS = ("object", "target", "to")
_PREVIEW_UNSPECIFIED = "unspecified"
_PREVIEW_MISSING = "missing"


def _first_present(record: dict, keys: tuple[str, ...]) -> str:
    """First key in *keys* whose value is a non-empty scalar."""
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return ""


def _compact_id(value: str) -> str:
    """Human-ish short form of a CURIE / URI / slug identifier."""
    value = str(value)
    if ":" in value:
        value = value.rsplit(":", 1)[-1]
    if "/" in value:
        value = value.rstrip("/").rsplit("/", 1)[-1]
    return value or str(value)


def _bound(bindings, section: str, role: str) -> tuple[str, ...]:
    if bindings is None:
        return ()
    slot = bindings.slot(section, role)
    return (slot,) if slot else ()


def _bound_id(bindings, section: str) -> tuple[str, ...]:
    if bindings is None:
        return ()
    slot = bindings.identifier(section)
    return (slot,) if slot else ()


def render_graph_preview(data: dict, bindings=None) -> dict:
    """Adapt a serialize_graph() dict into a JSON-ready vis-network payload.

    Returns nodes/edges lists plus group vocabularies + counts and a list of
    human-readable warnings (dangling endpoints, empty graph, malformed
    records). Never raises on a partial/in-progress graph.
    """
    node_id_keys = _bound_id(bindings, "node") + ("id", "node_id")
    node_label_keys = _bound(bindings, "node", "display_name") + ("name",)
    node_group_keys = _bound(bindings, "node", "category") + _PREVIEW_NODE_GROUP_KEYS
    edge_id_keys = _bound_id(bindings, "edge") + ("id", "edge_id")
    edge_label_keys = _bound(bindings, "edge", "relation") + _PREVIEW_EDGE_LABEL_KEYS
    subject_keys = _bound(bindings, "edge", "cause") + _PREVIEW_SUBJECT_KEYS
    object_keys = _bound(bindings, "edge", "effect") + _PREVIEW_OBJECT_KEYS
    nodes_key = (_bound(bindings, "graph", "node_list") or ("nodes",))[0]
    edges_key = (_bound(bindings, "graph", "edge_list") or ("edges",))[0]
    warnings: list[str] = []
    node_group_counts: Counter[str] = Counter()
    edge_group_counts: Counter[str] = Counter()

    nodes_out: list[dict] = []
    node_index: dict[str, int] = {}

    for raw in data.get(nodes_key, []):
        if not isinstance(raw, dict):
            warnings.append("Skipped a node that was not a mapping.")
            continue
        nid = _first_present(raw, node_id_keys + node_label_keys)
        if not nid:
            warnings.append("Skipped a node with no identifier.")
            continue
        nid = str(nid)
        group = _first_present(raw, node_group_keys) or _PREVIEW_UNSPECIFIED
        label = _first_present(raw, node_label_keys) or _compact_id(nid)
        node = {
            "id": nid,
            "label": str(label),
            "group": group,
            "properties": raw,
            "placeholder": False,
        }
        if nid in node_index:
            warnings.append(f"Duplicate node id '{nid}' — showing the last one.")
            prev = nodes_out[node_index[nid]]
            node_group_counts[prev["group"]] -= 1
            nodes_out[node_index[nid]] = node
        else:
            node_index[nid] = len(nodes_out)
            nodes_out.append(node)
        node_group_counts[group] += 1

    edges_out: list[dict] = []

    for i, raw in enumerate(data.get(edges_key, [])):
        if not isinstance(raw, dict):
            warnings.append("Skipped an edge that was not a mapping.")
            continue
        edge_ref = _first_present(raw, edge_id_keys) or f"#{i + 1}"
        subject = _first_present(raw, subject_keys)
        obj = _first_present(raw, object_keys)
        if not subject or not obj:
            warnings.append(f"Skipped edge {edge_ref}: missing subject or object.")
            continue

        for endpoint in (subject, obj):
            if endpoint not in node_index:
                node_index[endpoint] = len(nodes_out)
                nodes_out.append(
                    {
                        "id": endpoint,
                        "label": _compact_id(endpoint),
                        "group": _PREVIEW_MISSING,
                        "properties": {
                            "id": endpoint,
                            "note": "Referenced by an edge but not defined as a node.",
                        },
                        "placeholder": True,
                    }
                )
                node_group_counts[_PREVIEW_MISSING] += 1
                warnings.append(
                    f"Edge {edge_ref} references undefined node '{endpoint}'."
                )

        predicate = _first_present(raw, edge_label_keys) or _PREVIEW_UNSPECIFIED
        edges_out.append(
            {
                "id": _first_present(raw, edge_id_keys) or f"edge-{i + 1}",
                "from": subject,
                "to": obj,
                "label": predicate,
                "group": predicate,
                "properties": raw,
            }
        )
        edge_group_counts[predicate] += 1

    if not nodes_out and not edges_out:
        warnings.append("This graph is empty — add nodes and edges to see a preview.")

    graph_id_key = (_bound_id(bindings, "graph") or ("graph_id",))[0]
    return {
        "graph_id": data.get(graph_id_key),
        "nodes": nodes_out,
        "edges": edges_out,
        "node_groups": sorted(g for g, c in node_group_counts.items() if c > 0),
        "edge_groups": sorted(edge_group_counts),
        "node_group_counts": {
            g: c for g, c in sorted(node_group_counts.items()) if c > 0
        },
        "edge_group_counts": dict(sorted(edge_group_counts.items())),
        "counts": {"nodes": len(nodes_out), "edges": len(edges_out)},
        "warnings": warnings,
    }
