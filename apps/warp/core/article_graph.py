"""Framework-free NetworkX article graph builder for WARP annotations.

Constructs a `networkx.MultiDiGraph` from WARP's frame (`CausalNode`,
`NodeDefinition`, and every predicate group's `EcoStatement` `subject` ->
`object` edges) without naming any specific predicate group.

Capabilities:
- Canonical cross-statement node merging using `warp_assemble.Assembler.node_id`
  (`warp-tool-identity/2`), so 10 statements about the same ecological entity
  share one node in the graph and a reviewer can ground or flag its terms once.
- Deterministic server-side layered layout (`nx.multipartite_layout` from
  driver/source -> intermediate -> outcome/sink nodes) so the browser renders
  a clean, readable network immediately.
- Standard exports:
  - `to_ui_payload`: JSON payload for the interactive Stage 5 workbench
    (`vis-network` + sticky Node/Edge Inspector + Reviewer Checklist).
  - `to_node_link_json`: `nx.node_link_data` JSON (`loom-article-graph/1`).
  - `to_graphml`: GraphML XML with scalar-safe attributes for Gephi/Cytoscape.
"""

from __future__ import annotations

import io
import json
import re
from typing import Any

import networkx as nx

from apps.warp.core import formspec, warp_adapter, warp_assemble

FORMAT = "loom-article-graph/1"
ENDS = ("subject", "object")  # EcoStatement frame slots

_NEG_POLARITY_RE = re.compile(
    r"\b(negativ\w*|invers\w*|decreas\w*|reduc\w*|lower\w*|suppress\w*|inhibit\w*|declin\w*|advers\w*|less)\b",
    re.I,
)
_POS_POLARITY_RE = re.compile(
    r"\b(positiv\w*|increas\w*|greater|higher|enhanc\w*|improv\w*|promot\w*|more|longer)\b",
    re.I,
)


def _infer_polarity(statement: dict[str, Any], sentence: str) -> str:
    """Best-effort visual polarity marker ('+', '-', '0', or '') for edge labels."""
    if statement.get("negated") is True:
        return "0"
    if statement.get("causal_language") == "no_relationship":
        return "0"
    pred = str(statement.get("predicate") or "").lower()
    if pred in ("prevents", "disrupts"):
        return "-"
    # Check structured qualitative direction if present, then reviewed sentence wording.
    text = str(sentence or "")
    has_neg = bool(_NEG_POLARITY_RE.search(text))
    has_pos = bool(_POS_POLARITY_RE.search(text))
    if has_neg and not has_pos:
        return "-"
    if has_pos and not has_neg:
        return "+"
    return ""


def _validation_messages(
    validation: dict[str, Any] | None, statement_handle: str | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Return (errors, warnings, source_fidelity_failed) from a validation envelope."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    fidelity_failed = False
    val = validation or {}
    for layer in val.get("layers") or []:
        check = layer.get("check") or layer.get("layer") or "check"
        for msg in layer.get("messages") or []:
            sev = str(msg.get("severity") or "error").lower()
            entry = {
                "check": check,
                "severity": sev,
                "message": str(msg.get("message") or ""),
                "path": msg.get("path"),
            }
            if sev == "error":
                errors.append(entry)
                if check == "source_fidelity":
                    fidelity_failed = True
            else:
                warnings.append(entry)
    for prob in val.get("identifier_problems") or []:
        errors.append(
            {
                "check": "identifiers",
                "severity": "error",
                "message": f"{prob.get('path')}: {prob.get('value')} ({prob.get('category')})",
                "path": prob.get("path"),
            }
        )
    return errors, warnings, fidelity_failed


def _active_judgement(envelope: dict[str, Any]) -> dict[str, Any] | None:
    judged = envelope.get("judgement")
    if not isinstance(judged, dict):
        return None
    if judged.get("fragment_hash") != envelope.get("fragment_hash"):
        return None
    return judged


def _compute_layout(graph: nx.MultiDiGraph) -> dict[str, tuple[float, float]]:
    """Compute clean, deterministic (x, y) coordinates using NetworkX.

    Partitions nodes into 3 ecological flow layers:
    - layer 0: pure drivers / sources (in_degree == 0, out_degree > 0)
    - layer 1: intermediate / mediating variables (in_degree > 0 and out_degree > 0)
      or isolated nodes
    - layer 2: response / outcome variables (in_degree > 0, out_degree == 0)
    """
    if graph.number_of_nodes() == 0:
        return {}
    layers_present: set[int] = set()
    for node_id in graph.nodes():
        indeg = graph.in_degree(node_id)
        outdeg = graph.out_degree(node_id)
        if indeg == 0 and outdeg > 0:
            layer = 0
        elif indeg > 0 and outdeg > 0:
            layer = 1
        elif indeg > 0 and outdeg == 0:
            layer = 2
        else:
            layer = 1
        graph.nodes[node_id]["layer"] = layer
        layers_present.add(layer)

    if len(layers_present) >= 2:
        raw_pos = nx.multipartite_layout(
            graph, subset_key="layer", align="vertical", scale=380.0
        )
        # Spread nodes gently on Y if a single layer is crowded.
        by_layer: dict[int, list[str]] = {}
        for nid in graph.nodes():
            by_layer.setdefault(graph.nodes[nid]["layer"], []).append(nid)
        pos: dict[str, tuple[float, float]] = {}
        layer_xs = {0: -420.0, 1: 0.0, 2: 420.0}
        for layer, nids in by_layer.items():
            ordered = sorted(
                nids,
                key=lambda n: (-graph.degree(n), str(graph.nodes[n].get("label", n))),
            )
            step = max(92.0, min(140.0, 760.0 / max(1, len(ordered))))
            offset = (len(ordered) - 1) * step / 2.0
            for idx, nid in enumerate(ordered):
                x = float(layer_xs.get(layer, raw_pos[nid][0]))
                y = float(idx * step - offset)
                pos[nid] = (round(x, 1), round(y, 1))
        return pos

    raw_pos = nx.spring_layout(graph, seed=42, scale=320.0, k=1.4)
    return {
        nid: (round(float(xy[0]), 1), round(float(xy[1]), 1))
        for nid, xy in raw_pos.items()
    }


def build_interstitial_graph(
    schema: warp_adapter.WarpSchema,
    state: dict[str, Any],
    *,
    synonyms: list[dict[str, Any]] | None = None,
) -> nx.MultiDiGraph:
    """Build a canonical NetworkX `MultiDiGraph` from an interstitial paper's state."""
    assembler = warp_assemble.Assembler(schema, state)
    graph = nx.MultiDiGraph(
        format=FORMAT,
        paper_id=str(state.get("id") or ""),
        filename=str(state.get("filename") or ""),
        citation=str(state.get("citation") or ""),
        doi=str(
            ((state.get("source_document") or {}).get("record") or {}).get("doi") or ""
        ),
        warp_commit=schema.snapshot.commit,
        schema_version=schema.version,
    )

    syn_by_iri: dict[str, list[dict[str, Any]]] = {}
    for syn in synonyms or []:
        for key in (syn.get("target_iri"), syn.get("target_curie")):
            if key:
                syn_by_iri.setdefault(str(key), []).append(syn)

    # Canonical node accumulator keyed by canonical id.
    node_acc: dict[str, dict[str, Any]] = {}

    for finding in state.get("findings") or []:
        envelope = finding.get("annotation")
        if not isinstance(envelope, dict) or not envelope.get("fragment"):
            continue
        finding_id = str(finding.get("finding_id") or "")
        fragment = envelope["fragment"]
        records = fragment.get("records") or {}
        grounding = envelope.get("grounding") or {}
        rendering = envelope.get("rendering") or {}
        render_terms = rendering.get("terms") or {}
        errors, warnings, fidelity_failed = _validation_messages(
            envelope.get("validation")
        )
        definitions_by_handle = {
            d["node"]: d for d in records.get("node_definitions") or [] if d.get("node")
        }
        planned_by_handle = {
            n["handle"]: n for n in grounding.get("nodes") or [] if n.get("handle")
        }
        gaps_by_key = {g["key"]: g for g in grounding.get("gaps") or [] if g.get("key")}

        handle_to_canonical: dict[str, str] = {}
        for node in records.get("nodes") or []:
            handle = str(node.get("id") or "")
            if not handle:
                continue
            definition = definitions_by_handle.get(handle)
            planned = planned_by_handle.get(handle) or {}
            try:
                cid = assembler.node_id(node, definition)
            except warp_assemble.AssemblyError:
                # Distinct records hashed identically; fall back to paper+finding handle
                cid = f"node:{finding_id}-{handle.replace(':', '-')}"
            handle_to_canonical[handle] = cid

            template = (
                (definition or {}).get("template") or planned.get("template") or ""
            )
            raw_fillers = (definition or {}).get("fillers") or [
                {
                    "var": f.get("var"),
                    "label": f.get("label") or "",
                    "value": f.get("value")
                    or (f"TODO:gap-{f['gap']}" if f.get("gap") else ""),
                }
                for f in planned.get("fillers") or []
            ]
            filler_entries: list[dict[str, Any]] = []
            for f in raw_fillers:
                var = str(f.get("var") or "")
                val = str(f.get("value") or "")
                is_gap = (not val) or val.startswith("TODO:")
                gap_key = (
                    val.removeprefix("TODO:gap-") if val.startswith("TODO:gap-") else ""
                )
                gap_info = gaps_by_key.get(gap_key) or {}
                term_meta = render_terms.get(val) or {}
                target_path = f"template:{template}.{var}" if template and var else ""
                filler_entries.append(
                    {
                        "var": var,
                        "label": str(f.get("label") or ""),
                        "value": val,
                        "target": target_path,
                        "is_gap": is_gap,
                        "gap_key": gap_key,
                        "gap_why": str(gap_info.get("why") or ""),
                        "term_label": str(term_meta.get("label") or ""),
                        "term_definition": str(term_meta.get("definition") or ""),
                        "term_source": str(term_meta.get("source") or ""),
                        "synonyms": syn_by_iri.get(val, []),
                    }
                )

            node_errors = [
                e["message"]
                for e in errors
                if cid in e["message"]
                or handle in e["message"]
                or e["check"] == "node_definitions"
            ]

            acc = node_acc.get(cid)
            occurrence = {
                "finding_id": finding_id,
                "node_handle": handle,
                "name": str(node.get("name") or handle),
                "sentence": str(finding.get("sentence") or ""),
            }
            if acc is None:
                node_acc[cid] = {
                    "id": cid,
                    "label": str(node.get("name") or cid),
                    "names": [str(node.get("name") or cid)],
                    "entity_type": str(node.get("entity_type") or ""),
                    "entity_term": str(node.get("entity_term") or ""),
                    "template": template,
                    "group": template or str(node.get("entity_type") or "node"),
                    "fillers": filler_entries,
                    "occurrences": [occurrence],
                    "validation_errors": list(dict.fromkeys(node_errors)),
                }
            else:
                acc["occurrences"].append(occurrence)
                nm = str(node.get("name") or cid)
                if nm not in acc["names"]:
                    acc["names"].append(nm)
                    if len(nm) < len(acc["label"]):
                        acc["label"] = nm
                for err in node_errors:
                    if err not in acc["validation_errors"]:
                        acc["validation_errors"].append(err)
                # Prefer fuller filler metadata if an occurrence has grounded labels.
                if filler_entries and not acc["fillers"]:
                    acc["fillers"] = filler_entries

        # Add nodes for this finding before adding edges.
        for cid, acc in node_acc.items():
            if cid not in graph:
                graph.add_node(cid)

        # Add directed statement edges across every group in the pinned WARP release.
        freshness = finding.get("freshness") or {}
        review = envelope.get("review") or {}
        judged = _active_judgement(envelope)
        for group in schema.groups:
            for statement in records.get(group.statements_slot) or []:
                stmt_handle = str(statement.get("id") or "@s1")
                ends: list[str] = []
                for end_slot in ENDS:
                    raw_end = statement.get(end_slot)
                    if not isinstance(raw_end, str) or not raw_end:
                        break
                    resolved = handle_to_canonical.get(raw_end)
                    if resolved is None:
                        kind = (
                            "missing" if raw_end.startswith(("node:", "@")) else "value"
                        )
                        resolved = f"{kind}:{raw_end}"
                        if resolved not in node_acc:
                            node_acc[resolved] = {
                                "id": resolved,
                                "label": raw_end,
                                "names": [raw_end],
                                "entity_type": kind,
                                "entity_term": "",
                                "template": "",
                                "group": kind,
                                "fillers": [],
                                "occurrences": [
                                    {
                                        "finding_id": finding_id,
                                        "node_handle": raw_end,
                                        "name": raw_end,
                                        "sentence": str(finding.get("sentence") or ""),
                                    }
                                ],
                                "validation_errors": [],
                            }
                            graph.add_node(resolved)
                    ends.append(resolved)
                if len(ends) != len(ENDS):
                    continue

                edge_key = f"{finding_id}:{stmt_handle}"
                sentence_text = str(finding.get("sentence") or "")
                polarity = _infer_polarity(statement, sentence_text)
                predicate = str(statement.get("predicate") or "")
                readback = (rendering.get("statements") or {}).get(stmt_handle) or {}
                graph.add_edge(
                    ends[0],
                    ends[1],
                    key=edge_key,
                    id=edge_key,
                    finding_id=finding_id,
                    statement_handle=stmt_handle,
                    group=group.name,
                    group_label=formspec.label(group.name),
                    predicate=predicate,
                    polarity=polarity,
                    negated=bool(statement.get("negated")),
                    scope=str(statement.get("scope") or ""),
                    modality=str(statement.get("modality") or ""),
                    sentence=sentence_text,
                    source_span=dict(finding.get("source_span") or {}),
                    span_status=str(
                        (finding.get("checks") or {}).get("span_status") or "none"
                    ),
                    freshness_status=str(freshness.get("status") or "none"),
                    freshness_reasons=list(freshness.get("reasons") or []),
                    review_decision=str(review.get("decision") or "pending"),
                    validation_valid=(envelope.get("validation") or {}).get("valid"),
                    validation_errors=errors,
                    validation_warnings=warnings,
                    source_fidelity_failed=fidelity_failed,
                    readback=readback,
                    residue=list(envelope.get("residue") or []),
                    metrics=dict(envelope.get("metrics") or {}),
                    judgement=judged,
                    record=statement,
                    records=records,
                    manual_edits_count=len(envelope.get("manual_edits") or []),
                    drafts_count=len(envelope.get("drafts") or []),
                )

    # Finalize node attributes and status.
    for cid, acc in node_acc.items():
        if cid not in graph:
            graph.add_node(cid)
        gap_count = sum(1 for f in acc["fillers"] if f.get("is_gap"))
        has_errors = bool(acc["validation_errors"])
        status = "error" if has_errors else ("gap" if gap_count > 0 else "ok")
        graph.nodes[cid].update(
            **acc,
            gap_count=gap_count,
            has_gaps=gap_count > 0,
            status=status,
            degree=graph.degree(cid),
            in_degree=graph.in_degree(cid),
            out_degree=graph.out_degree(cid),
        )

    pos = _compute_layout(graph)
    for cid, (x, y) in pos.items():
        graph.nodes[cid]["x"] = x
        graph.nodes[cid]["y"] = y

    return graph


def to_ui_payload(
    graph: nx.MultiDiGraph,
    *,
    synonyms: list[dict[str, Any]] | None = None,
    skos_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Serialize the NetworkX graph into the Stage 5 interactive workbench payload."""
    nodes = []
    node_group_counts: dict[str, int] = {}
    for _, data in graph.nodes(data=True):
        grp = str(data.get("group") or "node")
        node_group_counts[grp] = node_group_counts.get(grp, 0) + 1
        nodes.append(dict(data))

    edges = []
    edge_group_counts: dict[str, int] = {}
    for u, v, _, data in graph.edges(keys=True, data=True):
        grp = str(data.get("group_label") or data.get("group") or "statement")
        edge_group_counts[grp] = edge_group_counts.get(grp, 0) + 1
        edges.append({"from": u, "to": v, **data})

    nodes_with_gaps = sum(1 for n in nodes if n.get("has_gaps"))
    nodes_with_errors = sum(1 for n in nodes if n.get("status") == "error")
    edges_invalid = sum(
        1
        for e in edges
        if e.get("freshness_status") == "invalid" or e.get("validation_valid") is False
    )
    edges_accepted = sum(1 for e in edges if e.get("freshness_status") == "accepted")
    edges_needs_review = sum(
        1
        for e in edges
        if e.get("freshness_status")
        in ("needs_review", "current", "unvalidated", "stale")
    )

    return {
        "format": FORMAT,
        "paper": {
            "id": graph.graph.get("paper_id", ""),
            "filename": graph.graph.get("filename", ""),
            "citation": graph.graph.get("citation", ""),
            "doi": graph.graph.get("doi", ""),
            "warp_commit": graph.graph.get("warp_commit", ""),
            "schema_version": graph.graph.get("schema_version", ""),
        },
        "summary": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "nodes_with_gaps": nodes_with_gaps,
            "nodes_with_errors": nodes_with_errors,
            "edges_invalid": edges_invalid,
            "edges_needs_review": edges_needs_review,
            "edges_accepted": edges_accepted,
            "components": nx.number_weakly_connected_components(graph) if nodes else 0,
            "synonyms_count": len(synonyms or []),
            **(skos_counts or {}),
        },
        "nodes": nodes,
        "edges": edges,
        "node_groups": sorted(g for g in node_group_counts if g != "missing"),
        "edge_groups": sorted(edge_group_counts),
        "node_group_counts": node_group_counts,
        "edge_group_counts": edge_group_counts,
    }


def to_node_link_json(graph: nx.MultiDiGraph) -> bytes:
    """Export the article graph as standard NetworkX node-link JSON."""
    payload = nx.node_link_data(graph, edges="edges")
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str).encode(
        "utf-8"
    )


def _graphml_safe(value: Any) -> str | int | float | bool:
    if isinstance(value, (str, int, float, bool)):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, default=str)


def to_graphml(graph: nx.MultiDiGraph) -> bytes:
    """Export the article graph as GraphML XML (compatible with Gephi, Cytoscape, NetworkX)."""
    export_g = nx.MultiDiGraph()
    for k, v in graph.graph.items():
        export_g.graph[str(k)] = _graphml_safe(v)
    for nid, attrs in graph.nodes(data=True):
        safe_attrs = {
            str(k): _graphml_safe(v)
            for k, v in attrs.items()
            if k not in ("occurrences", "fillers", "names", "validation_errors")
        }
        safe_attrs["fillers_json"] = _graphml_safe(attrs.get("fillers") or [])
        safe_attrs["occurrences_count"] = len(attrs.get("occurrences") or [])
        export_g.add_node(nid, **safe_attrs)
    for u, v, key, attrs in graph.edges(keys=True, data=True):
        safe_attrs = {
            str(k): _graphml_safe(val)
            for k, val in attrs.items()
            if k
            not in (
                "record",
                "records",
                "readback",
                "judgement",
                "residue",
                "metrics",
                "validation_errors",
                "validation_warnings",
                "source_span",
                "freshness_reasons",
            )
        }
        safe_attrs["readback_sentence"] = str(
            (attrs.get("readback") or {}).get("sentence") or ""
        )
        safe_attrs["source_quotation"] = str(
            (attrs.get("source_span") or {}).get("text") or ""
        )
        safe_attrs["record_json"] = _graphml_safe(attrs.get("record") or {})
        export_g.add_edge(u, v, key=key, **safe_attrs)
    buf = io.BytesIO()
    nx.write_graphml(export_g, buf, encoding="utf-8")
    return buf.getvalue()
