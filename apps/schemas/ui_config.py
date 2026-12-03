"""Detect config/loom_ui.yaml entries that no longer resolve against the
active schema.

LoomSchemaView.form_spec() silently drops any ui_layers slot name the schema
doesn't define (see schema_engine.py) — a CAMO rename/removal otherwise just
makes a field vanish from the annotation form with no signal. This module
surfaces that drift instead.
"""

from __future__ import annotations

import functools
from pathlib import Path


@functools.lru_cache(maxsize=1)
def load_ui_config() -> dict:
    """Return config/loom_ui.yaml as a dict ({} when the file is absent).

    Cached for the life of the process: restart after editing the file.
    """
    import yaml
    from django.conf import settings

    config_path = Path(settings.BASE_DIR) / "config" / "loom_ui.yaml"
    try:
        with config_path.open(encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        return {}


def claim_strength_values(schema_view, edge_class: str = "CausalEdge") -> set[str]:
    """Permissible values of the enum CausalEdge.claim_strength draws from."""
    sv = schema_view._sv
    if sv.get_class(edge_class) is None:
        return set()
    for slot in sv.class_induced_slots(edge_class):
        if slot.name == "claim_strength":
            enum = sv.get_enum(slot.range or "")
            return set(enum.permissible_values) if enum else set()
    return set()


def check_ui_config_drift(
    schema_view,
    ui_config: dict,
    *,
    edge_class: str = "CausalEdge",
) -> list[str]:
    """Return a warning string for each loom_ui.yaml slot reference the
    active schema no longer defines. Empty list means no drift detected.

    `layers` lays out the CausalEdge form specifically, so those entries are
    checked against CausalEdge's own slots. `ontology_routing` and
    `widget_overrides` apply across whichever class's form happens to render
    that slot (e.g. entity_term is a CausalNode slot), so those are checked
    against the union of slots across every class in the schema.
    """
    edge_slots = set(schema_view.slot_names(edge_class))
    any_class_slots: set[str] = set(edge_slots)
    for class_name in schema_view.class_names():
        any_class_slots.update(schema_view.slot_names(class_name))

    warnings: list[str] = []

    for layer in ui_config.get("layers") or []:
        for slot_name in layer.get("slots") or []:
            if slot_name not in edge_slots:
                warnings.append(
                    f"layers: {layer.get('id')!r} references slot {slot_name!r}, "
                    f"which is not defined on {edge_class} in the active schema."
                )

    for slot_name in ui_config.get("ontology_routing") or {}:
        if slot_name not in any_class_slots:
            warnings.append(
                f"ontology_routing references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )

    for slot_name in ui_config.get("widget_overrides") or {}:
        if slot_name not in any_class_slots:
            warnings.append(
                f"widget_overrides references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )

    for slot_name, autofill in (ui_config.get("geonames_autofill") or {}).items():
        if slot_name not in any_class_slots:
            warnings.append(
                f"geonames_autofill references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )
        for key in ("country_slot", "state_slot"):
            sibling = (autofill or {}).get(key)
            if sibling and sibling not in any_class_slots:
                warnings.append(
                    f"geonames_autofill[{slot_name!r}][{key!r}] references slot "
                    f"{sibling!r}, which is not defined on any class in the "
                    "active schema."
                )

    rendering = ui_config.get("export_rendering") or {}
    strengths = claim_strength_values(schema_view, edge_class)
    for key in ("fcm_claim_strength_weights", "rosetta_hedged_claim_strengths"):
        for value in rendering.get(key) or []:
            if value not in strengths:
                warnings.append(
                    f"export_rendering.{key} references claim strength {value!r}, "
                    "which is not a permissible value of claim_strength in the "
                    "active schema."
                )
    for value in strengths - set(rendering.get("fcm_claim_strength_weights") or {}):
        warnings.append(
            f"export_rendering.fcm_claim_strength_weights has no weight for claim "
            f"strength {value!r}; FCM export uses fcm_default_strength for it."
        )

    return warnings
