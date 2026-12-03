"""
Deterministic rendering from a serialized CAMO graph dict.

Rosetta Statements — natural-language edge summaries derived from the
  `rosetta_template` annotation on PredicateEnum permissible values.

FCM weights — signed numeric weights: the predicate's sign (its `sign` or
  `fcm_sign` annotation, else the sign of `fcm_default_weight`) times a
  per-claim-strength weight from `export_rendering` in config/loom_ui.yaml.

Both operate on the plain-dict output of serialize_graph(), not Django models,
so they work equally for the web views and the management commands.
"""

from __future__ import annotations

from dataclasses import dataclass

from linkml_runtime.utils.schemaview import SchemaView


@dataclass
class RosettaStatement:
    edge_id: str
    subject_name: str
    predicate: str
    object_name: str
    statement: str
    certainty_grade: float | None


@dataclass
class FCMWeight:
    edge_id: str
    predicate: str
    claim_strength: str
    sign: int  # +1, -1, or 0
    strength: float
    weight: float  # sign * strength, rounded to 4 dp


_FCM_SIGN_MAP = {"+": 1, "-": -1, "?": 0}
_SIGN_WORDS = {"+": "+", "-": "-", "positive": "+", "negative": "-"}


def _rendering_config(rendering: dict | None) -> dict:
    if rendering is not None:
        return rendering
    from apps.schemas.ui_config import load_ui_config

    return load_ui_config().get("export_rendering") or {}


def _normalize_fcm_sign(ann: dict[str, str]) -> str:
    """Return a "+"/"-"/"?" sign glyph regardless of which CAMO generation
    the predicate enum comes from.

    An explicit `fcm_sign` (CAMO 0.4.x glyph) or `sign` (word: positive,
    negative, unspecified, variable, ...) annotation wins; anything but a
    positive or negative sign renders as "?" (weight 0). Without either, the
    sign of the numeric `fcm_default_weight` annotation is used.
    """
    for key in ("fcm_sign", "sign"):
        if key in ann:
            return _SIGN_WORDS.get(str(ann[key]).strip().lower(), "?")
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


def _predicate_annotations(schema_yaml: str) -> dict[str, dict[str, str]]:
    """Extract per-predicate rosetta_template and a normalized fcm_sign from
    the schema's predicate enum.

    A graph stays pinned to whichever schema version it was annotated under
    (CausalGraph.schema_version), so this must keep rendering graphs
    annotated under both the old PredicateEnum and the current
    CausalPredicateEnum indefinitely, not just the latest schema.
    """
    sv = SchemaView(schema_yaml)
    enum = sv.get_enum("CausalPredicateEnum") or sv.get_enum("PredicateEnum")
    out: dict[str, dict[str, str]] = {}
    if enum is None:
        return out
    for pv_name, pv in enum.permissible_values.items():
        ann: dict[str, str] = {}
        for k, v in (pv.annotations or {}).items():
            ann[str(k)] = str(v.value) if hasattr(v, "value") else str(v)
        ann["fcm_sign"] = _normalize_fcm_sign(ann)
        out[pv_name] = ann
    return out


def _node_names(data: dict) -> dict[str, str]:
    return {n["node_id"]: n.get("name", n["node_id"]) for n in data.get("nodes", [])}


def render_rosetta(
    data: dict, schema_yaml: str, rendering: dict | None = None
) -> list[RosettaStatement]:
    """Return a RosettaStatement for every edge with a rosetta_template.

    A statement is hedged ("Possibly: ...") when the edge's claim strength is
    listed in `rosetta_hedged_claim_strengths`, or, for graphs pinned to
    CAMO 0.4.0, when its numeric certainty_grade is below 0.5.
    """
    pred_anns = _predicate_annotations(schema_yaml)
    hedged = set(
        _rendering_config(rendering).get("rosetta_hedged_claim_strengths") or []
    )
    names = _node_names(data)
    out: list[RosettaStatement] = []

    for edge in data.get("edges", []):
        predicate = edge.get("predicate", "")
        template = pred_anns.get(predicate, {}).get("rosetta_template")
        if not template:
            continue

        subject_name = names.get(edge.get("subject", ""), edge.get("subject", "?"))
        object_name = names.get(edge.get("object", ""), edge.get("object", "?"))
        stmt = template.format(subject=subject_name, object=object_name)

        certainty = edge.get("certainty_grade")
        hedge = edge.get("claim_strength") in hedged
        if certainty is not None:
            try:
                hedge = hedge or float(certainty) < 0.5
            except (ValueError, TypeError):
                pass
        if hedge:
            stmt = f"Possibly: {stmt[0].lower()}{stmt[1:]}"

        out.append(
            RosettaStatement(
                edge_id=edge.get("edge_id", ""),
                subject_name=subject_name,
                predicate=predicate,
                object_name=object_name,
                statement=stmt,
                certainty_grade=certainty,
            )
        )
    return out


def render_fcm(
    data: dict, schema_yaml: str, rendering: dict | None = None
) -> list[FCMWeight]:
    """Return FCMWeight for every edge that has a predicate."""
    pred_anns = _predicate_annotations(schema_yaml)
    config = _rendering_config(rendering)
    weights = config.get("fcm_claim_strength_weights") or {}
    default_strength = float(config.get("fcm_default_strength", 0.5))
    out: list[FCMWeight] = []

    for edge in data.get("edges", []):
        predicate = edge.get("predicate", "")
        if not predicate:
            continue
        fcm_sign_str = pred_anns.get(predicate, {}).get("fcm_sign", "?")
        sign = _FCM_SIGN_MAP.get(fcm_sign_str, 0)
        claim_strength = edge.get("claim_strength", "")
        strength = float(weights.get(claim_strength, default_strength))
        out.append(
            FCMWeight(
                edge_id=edge.get("edge_id", ""),
                predicate=predicate,
                claim_strength=claim_strength,
                sign=sign,
                strength=strength,
                weight=round(sign * strength, 4),
            )
        )
    return out
