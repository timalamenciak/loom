"""
Deterministic rendering from a serialized CAMO graph dict.

Rosetta Statements — natural-language edge summaries derived from the
  `rosetta_template` annotation on the predicate enum's permissible values.

FCM weights — signed numeric weights derived from the `fcm_sign` annotation
  on the predicate enum and the causal-language value of each edge.

Graph preview — a JSON-ready node/edge payload for the in-workbench
  vis-network preview; see apps/export/graph_preview.py (re-exported here).

All operate on the plain-dict output of serialize_graph(), not Django models,
so they work equally for the web views and the management commands. They
reach every CAMO slot through loom_ui.yaml ``bindings`` resolved against the
graph's schema (apps/schemas/bindings.py) — the predicate enum itself is the
range of the bound ``relation`` slot — so a graph renders under whichever
schema version it is pinned to.
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.schemas.bindings import Bindings, bindings_for_schema_yaml

from .graph_preview import render_graph_preview  # noqa: F401 - public re-export


@dataclass
class RosettaStatement:
    edge_ref: str
    subject_name: str
    predicate: str
    object_name: str
    statement: str
    certainty: float | None


@dataclass
class FCMWeight:
    edge_ref: str
    predicate: str
    language: str  # the edge's causal language (claim strength before 0.8.0)
    sign: int  # +1, -1, or 0
    strength: float
    weight: float  # sign * strength, rounded to 4 dp


_STRENGTH_WEIGHT: dict[str, float] = {
    "necessary_condition": 1.0,
    "sufficient_condition": 1.0,
    "strong_tendency": 0.8,
    "tendency": 0.6,
    "weak_tendency": 0.3,
}
_STRENGTH_DEFAULT = 0.5

_FCM_SIGN_MAP = {"+": 1, "-": -1, "?": 0}


def _normalize_fcm_sign(ann: dict[str, str]) -> str:
    """Return a "+"/"-"/"?" sign glyph regardless of which CAMO generation
    the predicate enum comes from.

    CAMO 0.4.x annotated each PredicateEnum value with a single-character
    fcm_sign glyph directly. CAMO 0.7.x renamed the enum to
    CausalPredicateEnum and replaced fcm_sign with a numeric
    fcm_default_weight annotation instead — this derives the same glyph from
    that weight's sign so the rest of render_fcm doesn't need to care which
    schema generation produced it.
    """
    if "fcm_sign" in ann:
        return ann["fcm_sign"]
    weight_str = ann.get("fcm_default_weight")
    if weight_str is not None:
        try:
            weight = float(weight_str)
        except ValueError:
            return "?"
        if weight > 0:
            return "+"
        if weight < 0:
            return "-"
    return "?"


def _predicate_annotations(b: Bindings) -> dict[str, dict[str, str]]:
    """Per-predicate rosetta_template and a normalized fcm_sign, read from
    the enum that is the range of the bound edge ``relation`` slot.

    A graph stays pinned to whichever schema version it was annotated under
    (CausalGraph.schema_version), so this keeps rendering graphs annotated
    under the old PredicateEnum and the current CausalPredicateEnum alike —
    whichever enum that schema's predicate slot ranges over.
    """
    out: dict[str, dict[str, str]] = {}
    edge_class, relation = b.class_for("edge"), b.slot("edge", "relation")
    if not edge_class or not relation:
        return out
    slot = b.lsv.induced_slots(edge_class)[relation]
    enum = b.lsv.schema_view.get_enum(slot.range or "")
    if enum is None:
        return out
    for pv_name, pv in enum.permissible_values.items():
        ann: dict[str, str] = {}
        for k, v in (pv.annotations or {}).items():
            ann[str(k)] = str(v.value) if hasattr(v, "value") else str(v)
        ann["fcm_sign"] = _normalize_fcm_sign(ann)
        out[pv_name] = ann
    return out


def _records(data: dict, b: Bindings, section: str) -> list[dict]:
    key = b.slot("graph", f"{section}_list")
    items = data.get(key, []) if key else []
    return [item for item in items if isinstance(item, dict)]


def _node_names(data: dict, b: Bindings) -> dict[str, str]:
    id_slot, label = b.identifier("node"), b.slot("node", "display_name")
    names: dict[str, str] = {}
    for node in _records(data, b, "node"):
        node_ref = node.get(id_slot) if id_slot else None
        if node_ref is not None:
            names[str(node_ref)] = str(node.get(label) or node_ref)
    return names


def _edge_ref(edge: dict, b: Bindings) -> str:
    id_slot = b.identifier("edge")
    return str(edge.get(id_slot, "")) if id_slot else ""


def _get(record: dict, b: Bindings, section: str, role: str, default=None):
    slot = b.slot(section, role)
    return record.get(slot, default) if slot else default


def render_rosetta(data: dict, schema_yaml: str) -> list[RosettaStatement]:
    """Return a RosettaStatement for every edge with a rosetta_template."""
    b = bindings_for_schema_yaml(schema_yaml)
    pred_anns = _predicate_annotations(b)
    names = _node_names(data, b)
    out: list[RosettaStatement] = []

    for edge in _records(data, b, "edge"):
        predicate = _get(edge, b, "edge", "relation", "")
        template = pred_anns.get(predicate, {}).get("rosetta_template")
        if not template:
            continue

        cause = str(_get(edge, b, "edge", "cause", "?"))
        effect = str(_get(edge, b, "edge", "effect", "?"))
        subject_name = names.get(cause, cause)
        object_name = names.get(effect, effect)
        stmt = template.format(subject=subject_name, object=object_name)

        certainty = _get(edge, b, "edge", "certainty")
        if certainty is not None:
            try:
                if float(certainty) < 0.5:
                    stmt = f"Possibly: {stmt[0].lower()}{stmt[1:]}"
            except (ValueError, TypeError):
                pass

        out.append(
            RosettaStatement(
                edge_ref=_edge_ref(edge, b),
                subject_name=subject_name,
                predicate=predicate,
                object_name=object_name,
                statement=stmt,
                certainty=certainty,
            )
        )
    return out


def render_fcm(data: dict, schema_yaml: str) -> list[FCMWeight]:
    """Return FCMWeight for every edge that has a predicate."""
    b = bindings_for_schema_yaml(schema_yaml)
    pred_anns = _predicate_annotations(b)
    out: list[FCMWeight] = []

    for edge in _records(data, b, "edge"):
        predicate = _get(edge, b, "edge", "relation", "")
        if not predicate:
            continue
        fcm_sign_str = pred_anns.get(predicate, {}).get("fcm_sign", "?")
        sign = _FCM_SIGN_MAP.get(fcm_sign_str, 0)
        language = _get(edge, b, "edge", "language", "") or ""
        strength = _STRENGTH_WEIGHT.get(language, _STRENGTH_DEFAULT)
        out.append(
            FCMWeight(
                edge_ref=_edge_ref(edge, b),
                predicate=predicate,
                language=language,
                sign=sign,
                strength=strength,
                weight=round(sign * strength, 4),
            )
        )
    return out
