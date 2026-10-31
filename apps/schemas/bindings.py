"""Structural bindings between Loom and a graph's pinned CAMO schema.

Loom's serializer, renderers and migration need a handful of structural roles
(where nodes live on a graph, which node slot is its label, which span slot
holds the text, ...) that SchemaView can't infer on its own. Those roles are
declared in the ``bindings:`` block of ``config/loom_ui.yaml`` and resolved
here, per schema version, through :func:`apps.schemas.schema_engine.resolve_slot`
— so a binding may name a slot *or an alias of one*, and may list several
candidate names (the first that resolves wins).

Everything class-shaped comes from SchemaView instead: the graph class is the
schema's ``tree_root``, the node/edge/span/source-document/provenance classes
are the ranges of the bound slots, and identifier slots, inlining and
multivaluedness are read off the slot definitions. A role that resolves to
nothing in a given schema version is ``None``, which switches that feature
off for graphs pinned to that version rather than emitting a key the schema
doesn't define.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

_LOOM_UI_YAML_PATH = Path(__file__).resolve().parents[2] / "config" / "loom_ui.yaml"
_raw_cache: dict[str, tuple[float, dict]] = {}

# Roles that must resolve for Loom to export a graph at all.
CORE_ROLES = (
    ("graph", "node_list"),
    ("graph", "edge_list"),
    ("edge", "cause"),
    ("edge", "effect"),
)


def load_ui_yaml(path: Path | None = None) -> dict:
    """Parse loom_ui.yaml once per modification time."""
    path = path or _LOOM_UI_YAML_PATH
    key = str(path)
    mtime = path.stat().st_mtime
    cached = _raw_cache.get(key)
    if cached is None or cached[0] != mtime:
        cached = (mtime, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        _raw_cache[key] = cached
    return cached[1]


def _candidates(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


@dataclass
class Bindings:
    """Roles resolved against one schema version (see module docstring)."""

    lsv: object  # LoomSchemaView
    version: str
    config: dict
    graph_class: str | None = None
    classes: dict[str, str | None] = field(default_factory=dict)
    roles: dict[str, dict[str, str | None]] = field(default_factory=dict)
    unresolved: list[str] = field(default_factory=list)

    # ── lookups ───────────────────────────────────────────────────────────

    def slot(self, section: str, role: str) -> str | None:
        return self.roles.get(section, {}).get(role)

    def class_for(self, section: str) -> str | None:
        """Class name for a section: graph, node, edge, span, document
        (SourceDocument), record (GraphProvenance)."""
        if section == "graph":
            return self.graph_class
        return self.classes.get(section)

    def identifier(self, section: str) -> str | None:
        class_name = self.class_for(section)
        return self.lsv.identifier_slot(class_name) if class_name else None

    def resolve(self, section: str, name_or_alias: str) -> str | None:
        class_name = self.class_for(section)
        if not class_name:
            return None
        return self.lsv.resolve_slot(class_name, name_or_alias)

    def promoted_slot(self, column: str) -> str | None:
        """The edge slot a promoted Edge DB column indexes (see
        ``bindings.promoted_slots`` in loom_ui.yaml)."""
        return self.roles.get("promoted", {}).get(column)

    def section_config(self, name: str) -> dict:
        return dict(self.config.get(name) or {})


def build_bindings(lsv, config: dict | None = None) -> Bindings:
    """Resolve loom_ui.yaml's ``bindings`` block against *lsv*'s schema."""
    if config is None:
        config = load_ui_yaml().get("bindings") or {}
    b = Bindings(lsv=lsv, version=lsv.version, config=config)
    sv = lsv.schema_view

    roots = [name for name, cls in sv.all_classes().items() if cls.tree_root]
    b.graph_class = roots[0] if roots else None

    def resolve_in(section: str, role: str, class_name: str | None):
        names = _candidates((config.get(section) or {}).get(role))
        found = None
        if class_name:
            for name in names:
                found = lsv.resolve_slot(class_name, name)
                if found:
                    break
        b.roles.setdefault(section, {})[role] = found
        if names and not found:
            b.unresolved.append(f"{section}.{role}")
        return found

    def range_of(class_name: str | None, slot_name: str | None) -> str | None:
        if not class_name or not slot_name:
            return None
        slot = lsv.induced_slots(class_name).get(slot_name)
        rng = getattr(slot, "range", None)
        return rng if rng and sv.get_class(rng) else None

    for role in config.get("graph") or {}:
        resolve_in("graph", role, b.graph_class)
    b.classes["node"] = range_of(b.graph_class, b.slot("graph", "node_list"))
    b.classes["edge"] = range_of(b.graph_class, b.slot("graph", "edge_list"))
    b.classes["record"] = range_of(b.graph_class, b.slot("graph", "record"))

    for section in ("node", "edge"):
        for role in config.get(section) or {}:
            resolve_in(section, role, b.classes[section])

    b.classes["span"] = range_of(b.classes["node"], b.slot("node", "grounding")) or (
        range_of(b.classes["edge"], b.slot("edge", "grounding"))
    )
    b.classes["document"] = range_of(
        b.graph_class, b.slot("graph", "document_list")
    ) or range_of(b.classes["edge"], b.slot("edge", "document_ref"))

    for section in ("span", "document", "record"):
        for role in config.get(section) or {}:
            resolve_in(section, role, b.classes[section])

    for entry in config.get("promoted_slots") or []:
        column = entry.get("column")
        if column:
            names = _candidates(entry.get("slot"))
            found = None
            for name in names:
                found = (
                    lsv.resolve_slot(b.classes["edge"], name)
                    if b.classes["edge"]
                    else None
                )
                if found:
                    break
            b.roles.setdefault("promoted", {})[column] = found
            if not found:
                b.unresolved.append(f"promoted_slots.{column}")
    return b


def get_bindings(schema_version) -> Bindings:
    """Cached Bindings for *schema_version* (cached on its LoomSchemaView, so
    load_schema's cache invalidation covers it too)."""
    from .schema_engine import get_schema_view

    lsv = get_schema_view(schema_version)
    cached = lsv.__dict__.get("_bindings")
    stamp = _LOOM_UI_YAML_PATH.stat().st_mtime
    if cached is None or cached[0] != stamp:
        cached = (stamp, build_bindings(lsv))
        lsv.__dict__["_bindings"] = cached
    return cached[1]


_yaml_cache: dict[str, Bindings] = {}


def bindings_for_schema_yaml(schema_yaml: str, version: str = "") -> Bindings:
    """Bindings for raw schema YAML (renderers receive YAML, not a
    SchemaVersion). Cached by content hash."""
    import hashlib

    from .schema_engine import LoomSchemaView

    key = hashlib.sha256(schema_yaml.encode("utf-8")).hexdigest()
    cached = _yaml_cache.get(key)
    if cached is None:
        if len(_yaml_cache) > 16:
            _yaml_cache.clear()

        class _Version:
            linkml_yaml = schema_yaml
            pk = None
            sha256 = key

        _Version.version = version or str(
            (yaml.safe_load(schema_yaml) or {}).get("version", "")
        )
        cached = _yaml_cache[key] = build_bindings(LoomSchemaView(_Version()))
    return cached


def check_bindings(bindings: Bindings) -> tuple[list[str], list[str]]:
    """Return (errors, notes) for the bindings against their schema.

    Errors: a core role doesn't resolve, or an id/annotator prefix Loom
    generates isn't declared in the schema's ``prefixes`` block. Notes: an
    optional role doesn't resolve in this version (its feature is off).
    """
    errors: list[str] = []
    notes: list[str] = []
    core = {f"{s}.{r}" for s, r in CORE_ROLES}
    for name in bindings.unresolved:
        if name in core:
            errors.append(
                f"bindings: core role {name!r} does not resolve against "
                f"CAMO {bindings.version}."
            )
        else:
            notes.append(
                f"bindings: {name!r} does not resolve against CAMO "
                f"{bindings.version}; that part of the export is skipped."
            )
    declared = bindings.lsv.declared_prefixes()
    for section in ("ids", "agents"):
        # Generated node/edge ids must use a declared prefix; an annotator
        # prefix only matters where the schema constrains the slot (a
        # pattern check catches that at validation), so it's a note.
        sink = errors if section == "ids" else notes
        for key, prefix in bindings.section_config(section).items():
            if not key.endswith("_prefix"):
                continue
            if str(prefix) not in declared.values():
                sink.append(
                    f"bindings.{section}.{key}: prefix {prefix!r} is not declared "
                    f"in CAMO {bindings.version}'s prefixes."
                )
    return errors, notes
