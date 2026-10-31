"""Schema-driven fixture graphs for export tests.

``build_minimal_graph(schema_version)`` creates a small graph — two nodes,
one edge, a span grounding both — whose payloads are synthesised from the
schema itself: every required slot of the node/edge class gets a value
derived from its range (first permissible value of an enum, a typed
placeholder for primitives, a recursively synthesised object for an inlined
class). Nothing names a CAMO slot, so the same builder works for every
bundled schema version — which is what lets the golden-export test be
parametrised over all of them.
"""

from __future__ import annotations

TEXT = "Prescribed fire increased native forb cover in tallgrass prairie."

_PRIMITIVE_VALUES = {
    "string": "placeholder",
    "str": "placeholder",
    "integer": 1,
    "int": 1,
    "float": 0.5,
    "double": 0.5,
    "decimal": 0.5,
    "boolean": False,
    "bool": False,
    "uriorcurie": "ENVO:00000106",
    "curie": "ENVO:00000106",
    "uri": "https://example.org/x",
    "date": "2020-01-01",
    "datetime": "2020-01-01T00:00:00",
}


def synthesize(lsv, class_name: str, skip: set[str] = frozenset()) -> dict:
    """Values for every required slot of *class_name* not in *skip*."""
    out: dict = {}
    for name, slot in lsv.induced_slots(class_name).items():
        if name in skip or not slot.required or slot.identifier:
            continue
        value = _value_for(lsv, slot)
        if value is not None:
            out[name] = [value] if slot.multivalued else value
    return out


def _value_for(lsv, slot):
    sv = lsv.schema_view
    ranges = [slot.range] + [e.range for e in (slot.any_of or [])]
    for rng in [r for r in ranges if r]:
        enum = sv.get_enum(rng)
        if enum is not None:
            return next(iter(enum.permissible_values))
        cls = sv.get_class(rng)
        if cls is not None:
            if lsv.identifier_slot(rng):
                return None  # a reference — the caller wires these
            return synthesize(lsv, rng)
        if str(rng).lower() in _PRIMITIVE_VALUES:
            return _PRIMITIVE_VALUES[str(rng).lower()]
    return _PRIMITIVE_VALUES["string"]


def build_minimal_graph(schema_version, *, username="fixture_user", orcid=None):
    """Create a project/document/graph pinned to *schema_version* with two
    nodes and one edge through the annotation service layer."""
    from django.contrib.auth import get_user_model

    from apps.annotation.services import (
        create_edge,
        create_graph,
        create_node,
        set_edge_source_spans,
        set_node_source_spans,
    )
    from apps.documents.services import create_span
    from apps.projects.models import Document, Project
    from apps.schemas.bindings import get_bindings

    user = get_user_model().objects.create_user(username, password="pw", orcid=orcid)
    project = Project.objects.create(
        name=f"Fixture {schema_version.version}",
        created_by=user,
        active_schema=schema_version,
    )
    document = Document.objects.create(
        project=project,
        source="manual",
        title="Fire and forbs",
        authors=["Fixture, A."],
        year=2020,
        doi="10.5555/fixture.2020",
        canonical_text=TEXT,
    )
    graph = create_graph(document, user, schema_version)
    b = get_bindings(schema_version)
    lsv = b.lsv
    span = create_span(document, 0, TEXT.index(" in "), created_by=user)

    node_skip = {b.slot("node", "grounding")}
    nodes = []
    for name in ("Prescribed fire", "Native forb cover"):
        data = synthesize(lsv, b.class_for("node"), node_skip)
        label = b.slot("node", "display_name")
        if label:
            data[label] = name
        node = create_node(graph, data, actor=user)
        set_node_source_spans(node, [span], user)
        nodes.append(node)

    edge_skip = {
        b.slot("edge", "cause"),
        b.slot("edge", "effect"),
        b.slot("edge", "grounding"),
        b.slot("edge", "document_ref"),
    }
    edge = create_edge(
        graph,
        nodes[0],
        nodes[1],
        synthesize(lsv, b.class_for("edge"), edge_skip),
        actor=user,
    )
    set_edge_source_spans(edge, [span], user)
    return graph
