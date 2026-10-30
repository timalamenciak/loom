"""Detect config/loom_ui.yaml entries that no longer resolve against the
active schema.

LoomSchemaView.form_spec() silently drops any ui_layers slot name the schema
doesn't define (see schema_engine.py) — a CAMO rename/removal otherwise just
makes a field vanish from the annotation form with no signal. This module
surfaces that drift instead.

A sidecar name counts as defined when it is a slot *or an alias of one*
(``resolve_slot``), so a rename the schema records in ``aliases`` is not
drift. Names listed under ``version_specific_slots`` (present in only some
bundled schema versions) are reported as notes, not drift.
"""

from __future__ import annotations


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
    return check_ui_config(schema_view, ui_config, edge_class=edge_class)[0]


def check_ui_config(
    schema_view,
    ui_config: dict,
    *,
    edge_class: str = "CausalEdge",
) -> tuple[list[str], list[str]]:
    """Return (drift, notes). *drift* is what check_ui_config_drift returns;
    *notes* lists version_specific_slots names this schema doesn't define."""
    legacy = set(ui_config.get("version_specific_slots") or [])
    class_names = list(schema_view.class_names())
    notes: list[str] = []

    def on_edge(name: str) -> bool:
        return schema_view.resolve_slot(edge_class, name) is not None

    def on_any_class(name: str) -> bool:
        return on_edge(name) or any(
            schema_view.resolve_slot(c, name) is not None for c in class_names
        )

    def is_drift(name: str, defined: bool) -> bool:
        if defined:
            return False
        if name in legacy:
            note = (
                f"version-specific slot {name!r} is not defined in CAMO "
                f"{getattr(schema_view, 'version', '?')} (kept for other pinned versions)."
            )
            if note not in notes:
                notes.append(note)
            return False
        return True

    warnings: list[str] = []

    for layer in ui_config.get("layers") or []:
        for slot_name in layer.get("slots") or []:
            if is_drift(slot_name, on_edge(slot_name)):
                warnings.append(
                    f"layers: {layer.get('id')!r} references slot {slot_name!r}, "
                    f"which is not defined on {edge_class} in the active schema."
                )

    for slot_name in ui_config.get("ontology_routing") or {}:
        if is_drift(slot_name, on_any_class(slot_name)):
            warnings.append(
                f"ontology_routing references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )

    for slot_name in ui_config.get("widget_overrides") or {}:
        if is_drift(slot_name, on_any_class(slot_name)):
            warnings.append(
                f"widget_overrides references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )

    for slot_name, autofill in (ui_config.get("geonames_autofill") or {}).items():
        if is_drift(slot_name, on_any_class(slot_name)):
            warnings.append(
                f"geonames_autofill references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )
        for key in ("country_slot", "state_slot"):
            sibling = (autofill or {}).get(key)
            if sibling and is_drift(sibling, on_any_class(sibling)):
                warnings.append(
                    f"geonames_autofill[{slot_name!r}][{key!r}] references slot "
                    f"{sibling!r}, which is not defined on any class in the "
                    "active schema."
                )

    for list_key in ("globally_hidden_slots",):
        for slot_name in ui_config.get(list_key) or []:
            if is_drift(slot_name, on_any_class(slot_name)):
                warnings.append(
                    f"{list_key} references slot {slot_name!r}, which is not "
                    "defined on any class in the active schema."
                )
    for slot_name in ui_config.get("slot_help_text") or {}:
        if is_drift(slot_name, on_any_class(slot_name)):
            warnings.append(
                f"slot_help_text references slot {slot_name!r}, which is not "
                "defined on any class in the active schema."
            )

    return warnings, notes
