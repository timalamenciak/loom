"""Service layer for annotation writes. All ORM mutations go through here."""

import re
import uuid
from contextlib import nullcontext

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.text import slugify

from .models import CausalGraph, Edge, Node, WorkSession

# Slots managed by Loom itself (identity/linking), never posted by a form or
# accepted from an import row. Shared by the live annotation form
# (apps/annotation/views.py) and the bulk importer (apps/export/graph_import.py)
# so there is exactly one definition to keep in sync with bind_form_data calls.
NODE_MANAGED_SLOTS = frozenset({"node_id", "source_spans", "id"})
EDGE_MANAGED_SLOTS = frozenset({"edge_id", "subject", "object", "source_spans", "id"})

# ── Graph ─────────────────────────────────────────────────────────────────────


@transaction.atomic
def update_graph_source_document(graph: CausalGraph, data: dict, actor) -> CausalGraph:
    pin_graph_ontology_snapshot(graph, actor)
    graph.source_document = data
    graph.save(update_fields=["source_document"])
    emit_audit(actor, "graph.source_document", "CausalGraph", graph.pk, data)
    return graph


@transaction.atomic
def create_graph(
    document, annotator, schema_version, ontology_snapshot=None
) -> CausalGraph:
    graph = CausalGraph.objects.create(
        document=document,
        annotator=annotator,
        schema_version=schema_version,
        ontology_snapshot=ontology_snapshot,
    )
    emit_audit(annotator, "graph.create", "CausalGraph", graph.pk)
    return graph


def pin_graph_ontology_snapshot(graph: CausalGraph, actor) -> CausalGraph:
    """Pin an unversioned graph to its project's current ontology snapshot."""

    if graph.ontology_snapshot_id:
        return graph
    snapshot_id = graph.document.project.ontology_snapshot_id
    if not snapshot_id:
        return graph
    graph.ontology_snapshot_id = snapshot_id
    graph.save(update_fields=["ontology_snapshot"])
    emit_audit(
        actor or graph.annotator,
        "graph.ontology_snapshot.pin",
        "CausalGraph",
        graph.pk,
        {"ontology_snapshot_id": snapshot_id},
    )
    return graph


@transaction.atomic
def upgrade_graph_ontology_snapshot(graph: CausalGraph, snapshot, actor) -> CausalGraph:
    """Explicitly move a graph to a newer project ontology snapshot."""

    if snapshot is None or graph.ontology_snapshot_id == snapshot.pk:
        return graph
    old_snapshot_id = graph.ontology_snapshot_id
    graph.ontology_snapshot = snapshot
    graph.save(update_fields=["ontology_snapshot"])
    emit_audit(
        actor or graph.annotator,
        "graph.ontology_snapshot.upgrade",
        "CausalGraph",
        graph.pk,
        {
            "old_snapshot_id": old_snapshot_id,
            "new_snapshot_id": snapshot.pk,
        },
    )
    return graph


# ── Nodes ─────────────────────────────────────────────────────────────────────


class DuplicateNodeIdError(ValueError):
    """A node identifier is already used by another node in the graph."""


@transaction.atomic
def create_node(
    graph: CausalGraph,
    data: dict,
    origin: str = Node.ORIGIN_HUMAN,
    actor=None,
    node_id: str | None = None,
    agent: str | None = None,
) -> Node:
    """Create a node. Its CAMO identifier (the node class's identifier slot,
    stored in ``data`` and mirrored in ``Node.node_id``) is *node_id* or the
    identifier already in *data*, else one generated from the graph and node
    — never from entity_term, which many nodes legitimately share. Raises
    DuplicateNodeIdError when the identifier is already used in *graph*.
    *agent* (a model id) marks an automated proposer as the annotator."""
    pin_graph_ontology_snapshot(graph, actor)
    bindings = _bindings(graph)
    name = data.get("name", "").strip() or _derive_name(data)
    category_slot = bindings.slot("node", "category")
    category = data.get(category_slot, "") if category_slot else ""
    id_slot = bindings.identifier("node")
    identifier = str(node_id or (data.get(id_slot) if id_slot else "") or "").strip()
    if identifier:
        if Node.objects.filter(graph=graph, node_id=identifier).exists():
            raise DuplicateNodeIdError(
                f"Node id {identifier!r} is already used in this graph."
            )
    else:
        identifier = generate_node_id(graph, name, bindings)
    if id_slot:
        data[id_slot] = identifier
    data = _annotate_with_orcid(data, actor or graph.annotator, agent=agent)
    node = Node.objects.create(
        graph=graph,
        node_id=identifier,
        name=name,
        category=category,
        data=data,
        origin=origin,
        schema_version=graph.schema_version,
    )
    emit_audit(actor or graph.annotator, "node.create", "Node", node.pk, data)
    return node


@transaction.atomic
def update_node(node: Node, data: dict, actor=None) -> Node:
    """Replace a node's data. Its identifier is kept as it was: an existing
    id only changes through an explicit, audited rewrite (migrate_graph)."""
    pin_graph_ontology_snapshot(node.graph, actor)
    bindings = _bindings(node.graph)
    node.name = data.get("name", "").strip() or _derive_name(data)
    category_slot = bindings.slot("node", "category")
    if category_slot:
        node.category = data.get(category_slot, node.category)
    id_slot = bindings.identifier("node")
    if id_slot:
        data[id_slot] = node.data.get(id_slot) or node.node_id
    data = _annotate_with_orcid(data, actor or node.graph.annotator)
    node.data = data
    node.save(update_fields=["name", "category", "data"])
    emit_audit(actor or node.graph.annotator, "node.update", "Node", node.pk, data)
    return node


@transaction.atomic
def set_node_source_spans(node: Node, spans, actor) -> None:
    """Set the excerpts grounding *node* to exactly *spans*.

    A span may ground any number of nodes at once, so linking/unlinking here
    only ever touches this node's own membership in each span's `nodes` set —
    it never affects that span's links to other nodes or to edges.
    """
    requested = {span.pk for span in spans}
    current = set(node.spans.values_list("pk", flat=True))

    for span_pk in current - requested:
        node.spans.remove(span_pk)
        emit_audit(actor, "span.unlink", "TextSpan", span_pk, {"node_id": node.pk})

    for span_pk in requested - current:
        node.spans.add(span_pk)
        emit_audit(actor, "span.link", "TextSpan", span_pk, {"node_id": node.pk})


# ── Edges ─────────────────────────────────────────────────────────────────────


def _annotate_with_orcid(data: dict, user, *, agent: str | None = None) -> dict:
    """Stamp the annotator slot (bindings node/edge ``annotator_id``) with
    :func:`annotator_id` — ``orcid:<ORCID>``, or ``camo_agent:<id>`` for a
    user without one or an automated proposer. The same key is used for nodes
    and edges; a schema without the slot gets nothing written."""
    value = annotator_id(user, agent=agent)
    if value:
        data[ANNOTATOR_KEY] = value
    return data


@transaction.atomic
def create_edge(
    graph: CausalGraph,
    subject: Node,
    object_node: Node,
    data: dict,
    origin: str = Edge.ORIGIN_HUMAN,
    actor=None,
    edge_id: str | None = None,
    agent: str | None = None,
) -> Edge:
    pin_graph_ontology_snapshot(graph, actor)
    if subject.graph_id != graph.pk or object_node.graph_id != graph.pk:
        raise ValueError("Edge endpoints must belong to the edge graph.")
    bindings = _bindings(graph)
    data = _annotate_with_orcid(data, actor or graph.annotator, agent=agent)
    kwargs = dict(
        graph=graph,
        subject=subject,
        object=object_node,
        **_promoted_columns(data, bindings),
        data=data,
        origin=origin,
        schema_version=graph.schema_version,
    )
    id_slot = bindings.identifier("edge")
    edge_id = (
        edge_id
        or (data.get(id_slot) if id_slot else None)
        or generate_edge_id(bindings)
    )
    if id_slot:
        data[id_slot] = edge_id
    kwargs["edge_id"] = edge_id
    edge = Edge.objects.create(**kwargs)
    emit_audit(actor or graph.annotator, "edge.create", "Edge", edge.pk, data)
    return edge


@transaction.atomic
def update_edge(
    edge: Edge,
    data: dict,
    subject: Node | None = None,
    object_node: Node | None = None,
    actor=None,
) -> Edge:
    pin_graph_ontology_snapshot(edge.graph, actor)
    if subject is not None and subject.graph_id != edge.graph_id:
        raise ValueError("Edge subject must belong to the edge graph.")
    if object_node is not None and object_node.graph_id != edge.graph_id:
        raise ValueError("Edge object must belong to the edge graph.")
    if subject is not None:
        edge.subject = subject
    if object_node is not None:
        edge.object = object_node
    bindings = _bindings(edge.graph)
    for column, value in _promoted_columns(data, bindings, default=edge).items():
        setattr(edge, column, value)
    id_slot = bindings.identifier("edge")
    if id_slot:
        data[id_slot] = edge.data.get(id_slot) or edge.edge_id
    data = _annotate_with_orcid(data, actor or edge.graph.annotator)
    edge.data = data
    edge.save()
    emit_audit(actor or edge.graph.annotator, "edge.update", "Edge", edge.pk, data)
    return edge


@transaction.atomic
def set_edge_source_spans(edge: Edge, spans, actor) -> None:
    """Set the excerpts grounding *edge* to exactly *spans*.

    A span may ground any number of edges at once, so linking/unlinking here
    only ever touches this edge's own membership in each span's `edges` set —
    it never affects that span's links to other edges or to nodes.
    """
    requested = {span.pk for span in spans}
    current = set(edge.spans.values_list("pk", flat=True))

    for span_pk in current - requested:
        edge.spans.remove(span_pk)
        emit_audit(actor, "span.unlink", "TextSpan", span_pk, {"edge_id": edge.pk})

    for span_pk in requested - current:
        edge.spans.add(span_pk)
        emit_audit(actor, "span.link", "TextSpan", span_pk, {"edge_id": edge.pk})


@transaction.atomic
def delete_node(node: Node, actor) -> None:
    """Delete a node and its connected edges, recording every graph mutation."""
    connected = Edge.objects.filter(graph=node.graph).filter(
        Q(subject=node) | Q(object=node)
    )
    for edge in connected:
        emit_audit(actor, "edge.delete", "Edge", edge.pk)
        edge.delete()
    emit_audit(actor, "node.delete", "Node", node.pk)
    node.delete()


@transaction.atomic
def delete_edge(edge: Edge, actor) -> None:
    """Delete a single edge, leaving its endpoint nodes untouched."""
    emit_audit(actor, "edge.delete", "Edge", edge.pk)
    edge.delete()


def advance_edge_status(edge: Edge, actor) -> Edge:
    """Human-only status advancement: draft→complete."""
    transitions = {
        Edge.STATUS_DRAFT: Edge.STATUS_COMPLETE,
    }
    context = transaction.atomic() if actor is not None else nullcontext()
    with context:
        if edge.status in transitions:
            old_status = edge.status
            edge.status = transitions[edge.status]
            edge.save(update_fields=["status"])
            if actor is not None:
                emit_audit(
                    actor,
                    "edge.advance",
                    "Edge",
                    edge.pk,
                    {"from": old_status, "to": edge.status},
                )
    return edge


def adjudicate_edge(edge: Edge, actor) -> Edge:
    """Reviewer-only advancement: complete→reviewed or reviewed→gold."""
    transitions = {
        Edge.STATUS_COMPLETE: Edge.STATUS_REVIEWED,
        Edge.STATUS_REVIEWED: Edge.STATUS_GOLD,
    }
    context = transaction.atomic() if actor is not None else nullcontext()
    with context:
        if edge.status in transitions:
            old_status = edge.status
            edge.status = transitions[edge.status]
            edge.save(update_fields=["status"])
            if actor is not None:
                emit_audit(
                    actor,
                    "edge.adjudicate",
                    "Edge",
                    edge.pk,
                    {"from": old_status, "to": edge.status},
                )
    return edge


# ── Schema migration ──────────────────────────────────────────────────────────


@transaction.atomic
def migrate_graph_record(
    record,
    data: dict,
    actor,
    *,
    target_bindings,
    notes: list[str],
    to_version: str,
    node_id: str | None = None,
) -> None:
    """Write schema-migration output for one Node, Edge or CausalGraph
    (its source_document). Unlike update_node/update_edge this keeps the
    stored annotator — a migration doesn't re-author a claim — and records
    before/after plus the migration's notes in the AuditEvent."""
    before = record.source_document if isinstance(record, CausalGraph) else record.data
    if isinstance(record, CausalGraph):
        record.source_document = data
        record.save(update_fields=["source_document"])
        target_type, action = "CausalGraph", "graph.source_document.migrate"
    elif isinstance(record, Edge):
        record.data = data
        for column, value in _promoted_columns(data, target_bindings).items():
            setattr(record, column, value)
        record.save()
        target_type, action = "Edge", "edge.migrate"
    else:
        record.data = data
        fields = ["data"]
        category_slot = target_bindings.slot("node", "category")
        if category_slot and category_slot in data:
            record.category = data[category_slot] or ""
            fields.append("category")
        if node_id:
            record.node_id = node_id
            fields.append("node_id")
        record.save(update_fields=fields)
        target_type, action = "Node", "node.migrate"
    emit_audit(
        actor,
        action,
        target_type,
        record.pk,
        {"to_version": to_version, "notes": notes, "before": before, "after": data},
    )


@transaction.atomic
def repin_graph_schema(graph: CausalGraph, schema_version, actor) -> CausalGraph:
    """Pin *graph* (and its nodes/edges) to *schema_version*. Called by the
    migration only once the migrated graph validates against it."""
    old = graph.schema_version
    graph.schema_version = schema_version
    graph.save(update_fields=["schema_version"])
    Node.objects.filter(graph=graph).update(schema_version=schema_version)
    Edge.objects.filter(graph=graph).update(schema_version=schema_version)
    emit_audit(
        actor,
        "graph.schema_version.repin",
        "CausalGraph",
        graph.pk,
        {"from": old.version, "to": schema_version.version},
    )
    return graph


# ── Sessions ──────────────────────────────────────────────────────────────────


@transaction.atomic
def open_session(assignment, annotator) -> "WorkSession":
    """Return the current open WorkSession, creating one if needed."""
    if assignment.annotator_id != annotator.pk:
        raise ValueError("WorkSession annotator must own the assignment.")
    assignment = type(assignment).objects.select_for_update().get(pk=assignment.pk)
    session = WorkSession.objects.filter(
        assignment=assignment,
        annotator=annotator,
        ended_at__isnull=True,
    ).first()
    if session is None:
        session = WorkSession.objects.create(assignment=assignment, annotator=annotator)
        emit_audit(annotator, "session.open", "WorkSession", session.pk)
    return session


def heartbeat(session, active_delta: int, idle_delta: int) -> None:
    """Accumulate time deltas sent by the client heartbeat."""
    from django.db.models import F

    WorkSession.objects.filter(pk=session.pk, ended_at__isnull=True).update(
        active_seconds=F("active_seconds") + max(0, active_delta),
        idle_seconds=F("idle_seconds") + max(0, idle_delta),
    )
    session.refresh_from_db()


@transaction.atomic
def close_session(session) -> None:
    """Mark a session ended and record wall-clock open_seconds."""
    from django.utils import timezone

    session.refresh_from_db()
    if session.ended_at is not None:
        return
    now = timezone.now()
    open_sec = int((now - session.started_at).total_seconds())
    WorkSession.objects.filter(pk=session.pk).update(
        ended_at=now,
        open_seconds=open_sec,
    )
    session.refresh_from_db()
    emit_audit(
        session.annotator,
        "session.close",
        "WorkSession",
        session.pk,
        {
            "active_seconds": session.active_seconds,
            "open_seconds": session.open_seconds,
        },
    )


# ── Audit ─────────────────────────────────────────────────────────────────────


def emit_audit(
    actor, action: str, target_type: str, target_id="", diff: dict | None = None
) -> None:
    from apps.audit.models import AuditEvent

    AuditEvent.objects.create(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        diff=diff or {},
    )


def emit_import_audit(
    actor, graph: CausalGraph, *, format: str, full_sync: bool, counts: dict
) -> None:
    """One wrapping audit event per applied bulk import.

    Individual node/edge create/update/delete calls already emit their own
    events via emit_audit() above — this just makes "was this graph
    bulk-imported" discoverable without diffing hundreds of them.
    """
    emit_audit(
        actor,
        "graph.import",
        "CausalGraph",
        graph.pk,
        {"format": format, "full_sync": full_sync, **counts},
    )


# ── Identity ──────────────────────────────────────────────────────────────────

# JSONB key the annotator identifier is stored under (Loom-managed; the
# serializer maps it onto the schema's bound annotator slot on export).
ANNOTATOR_KEY = "annotator"
_AGENT_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_ORCID_BARE = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$")


def _bindings(graph):
    from apps.schemas.bindings import get_bindings

    return get_bindings(graph.schema_version)


def _annotator_config() -> dict:
    from apps.schemas.bindings import load_ui_yaml

    return dict((load_ui_yaml().get("bindings") or {}).get("agents") or {})


def _agent_id(local: str) -> str:
    cfg = _annotator_config()
    prefix = cfg.get("agent_prefix", "camo_agent")
    return f"{prefix}:{_AGENT_SAFE.sub('-', local).strip('-') or 'unknown'}"


def annotator_id(user=None, *, agent: str | None = None) -> str | None:
    """The CAMO annotator identifier for *user* (or for automated *agent*).

    ``orcid:<ORCID>`` for a user with an ORCID, ``camo_agent:loom-user-<name>``
    for one without, ``camo_agent:<model>`` for an LLM proposer. Prefixes and
    templates come from loom_ui.yaml's ``bindings.agents``.
    """
    cfg = _annotator_config()
    if agent:
        template = cfg.get("llm_agent", "{model}")
        return _agent_id(template.format(model=agent))
    orcid = getattr(user, "orcid", None)
    if orcid:
        return f"{cfg.get('orcid_prefix', 'orcid')}:{orcid}"
    username = getattr(user, "username", None)
    if username:
        template = cfg.get("user_agent", "loom-user-{username}")
        return _agent_id(template.format(username=username))
    return None


def normalize_annotator(value):
    """Rewrite a legacy stored annotator into the current form: a bare or
    URL-form ORCID → ``orcid:<ORCID>``, Loom's old ``user:<name>`` →
    ``camo_agent:loom-user-<name>``. Anything else is returned unchanged
    (and left for schema validation to judge)."""
    if not isinstance(value, str) or not value:
        return value
    cfg = _annotator_config()
    orcid_prefix = cfg.get("orcid_prefix", "orcid")
    agent_prefix = cfg.get("agent_prefix", "camo_agent")
    if value.startswith((f"{orcid_prefix}:", f"{agent_prefix}:")):
        return value
    match = _ORCID_BARE.search(value)
    if match and (value == match.group(1) or "orcid.org/" in value):
        return f"{orcid_prefix}:{match.group(1)}"
    if value.startswith("user:"):
        template = cfg.get("user_agent", "loom-user-{username}")
        return _agent_id(template.format(username=value[len("user:") :]))
    return value


def document_key(document) -> str:
    """Short, stable per-document key for generated ids: first author's
    surname + year (``stover2017``), else ``doc<pk>``."""
    authors = list(document.authors or [])
    surname = ""
    if authors:
        first = str(authors[0])
        surname = first.split(",")[0] if "," in first else first.split()[-1]
    key = slugify(f"{surname}{document.year or ''}").replace("-", "")
    return key or f"doc{document.pk}"


def generate_node_id(graph, name: str, bindings=None) -> str:
    """``<node_prefix>:<doc-key>_<slug>``, unique within *graph* (a numeric
    suffix is appended on collision). Never derived from entity_term."""
    bindings = bindings or _bindings(graph)
    prefix = bindings.section_config("ids").get("node_prefix", "node")
    slug = slugify(name)[:40].replace("-", "_") or "node"
    base = f"{prefix}:{document_key(graph.document)}_{slug}"
    taken = set(
        Node.objects.filter(graph=graph, node_id__startswith=base).values_list(
            "node_id", flat=True
        )
    )
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = f"{base}_{n}"
    return candidate


def generate_edge_id(bindings) -> str:
    prefix = bindings.section_config("ids").get("edge_prefix", "causal_mosaic")
    return f"{prefix}:edge_{uuid.uuid4().hex[:8]}"


def _promoted_columns(data: dict, bindings, default=None) -> dict:
    """Edge DB column values mirrored from *data* (loom_ui.yaml
    ``bindings.promoted_slots``). With *default* (an Edge), an absent slot
    keeps that edge's current column value; otherwise it is blank."""
    out = {}
    for column in bindings.roles.get("promoted", {}):
        slot = bindings.promoted_slot(column)
        fallback = getattr(default, column, "") if default is not None else ""
        value = data.get(slot, fallback) if slot else fallback
        out[column] = "" if value is None else str(value)
    return out


# ── Helpers ───────────────────────────────────────────────────────────────────


def _derive_name(data: dict) -> str:
    parts = [
        data.get("entity_type", ""),
        data.get("entity_term", ""),
        data.get("measured_attribute", ""),
    ]
    name = " — ".join(p for p in parts if p)
    return name or "Unnamed node"


def _unflatten_post(post_dict: dict) -> dict:
    """Convert __ -separated POST keys to nested dicts.

    {'mediation__has_mediator': 'true'} → {'mediation': {'has_mediator': 'true'}}
    """
    result: dict = {}
    for key, value in post_dict.items():
        if "__" in key:
            parent, child = key.split("__", 1)
            if parent not in result:
                result[parent] = {}
            if isinstance(result[parent], dict):
                result[parent][child] = value
        else:
            result[key] = value
    return result


def _preprocess_source_document(data: dict) -> dict:
    """Preprocess source document data, calculating derived fields."""
    result = data.copy()
    start = data.get("study_period_start", "")
    end = data.get("study_period_end", "")
    duration = data.get("study_duration_months")

    if start and end and not duration:
        from apps.annotation.utils import calculate_study_duration_months

        result["study_duration_months"] = calculate_study_duration_months(start, end)

    # Fallback GeoNames lookup: the coordinate_list widget (static/js/
    # coordinate-list.js) already fills study_country / study_state_or_province
    # client-side when a location is saved. This covers the case where the
    # form was submitted before that fetch resolved, or with JS disabled.
    coordinates = data.get("study_coordinates") or []
    first_coord = coordinates[0] if coordinates else None
    if (
        settings.GEONAMES_USERNAME
        and isinstance(first_coord, dict)
        and not result.get("study_country")
        and not result.get("study_state_or_province")
    ):
        lat = first_coord.get("latitude")
        lon = first_coord.get("longitude")
        if lat is not None and lon is not None:
            from apps.annotation.utils import get_geographic_context

            geo = get_geographic_context(
                float(lat), float(lon), settings.GEONAMES_USERNAME
            )
            if geo.get("study_country"):
                result["study_country"] = geo["study_country"]
            if geo.get("study_state_or_province"):
                result["study_state_or_province"] = geo["study_state_or_province"]

    return result
