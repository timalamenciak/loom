"""Service layer for annotation writes. All ORM mutations go through here."""

from contextlib import nullcontext

from django.conf import settings
from django.db import transaction
from django.db.models import Q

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


@transaction.atomic
def create_node(
    graph: CausalGraph,
    data: dict,
    origin: str = Node.ORIGIN_HUMAN,
    actor=None,
    node_id: str | None = None,
) -> Node:
    pin_graph_ontology_snapshot(graph, actor)
    name = data.get("name", "").strip() or _derive_name(data)
    category = data.get("entity_type", "")
    data = _annotate_with_orcid(data, actor or graph.annotator)
    kwargs = dict(
        graph=graph,
        name=name,
        category=category,
        data=data,
        origin=origin,
        schema_version=graph.schema_version,
    )
    if node_id:
        kwargs["node_id"] = node_id
    node = Node.objects.create(**kwargs)
    emit_audit(actor or graph.annotator, "node.create", "Node", node.pk, data)
    return node


@transaction.atomic
def update_node(node: Node, data: dict, actor=None) -> Node:
    pin_graph_ontology_snapshot(node.graph, actor)
    node.name = data.get("name", "").strip() or _derive_name(data)
    node.category = data.get("entity_type", node.category)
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


def _annotate_with_orcid(data: dict, user) -> dict:
    """Add ORCID to annotation data if available."""
    if hasattr(user, "orcid") and user.orcid:
        data["annotator"] = user.orcid
    elif hasattr(user, "username"):
        data["annotator"] = f"user:{user.username}"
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
) -> Edge:
    pin_graph_ontology_snapshot(graph, actor)
    if subject.graph_id != graph.pk or object_node.graph_id != graph.pk:
        raise ValueError("Edge endpoints must belong to the edge graph.")
    data = _annotate_with_orcid(data, actor or graph.annotator)
    kwargs = dict(
        graph=graph,
        subject=subject,
        object=object_node,
        predicate=data.get("predicate", ""),
        claim_strength=data.get("claim_strength", ""),
        data=data,
        origin=origin,
        schema_version=graph.schema_version,
    )
    if edge_id:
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
    before = (edge.subject_id, edge.object_id, edge.data)
    if subject is not None:
        edge.subject = subject
    if object_node is not None:
        edge.object = object_node
    edge.predicate = data.get("predicate", edge.predicate)
    edge.claim_strength = data.get("claim_strength", edge.claim_strength)
    data = _annotate_with_orcid(data, actor or edge.graph.annotator)
    edge.data = data
    actor = actor or edge.graph.annotator
    # A reviewer's judgement covers the content it saw: changing a reviewed or
    # gold edge sends it back to complete, to be adjudicated again.
    reset_from = None
    if edge.status in {Edge.STATUS_REVIEWED, Edge.STATUS_GOLD} and before != (
        edge.subject_id,
        edge.object_id,
        edge.data,
    ):
        reset_from = edge.status
        edge.status = Edge.STATUS_COMPLETE
    edge.save()
    emit_audit(actor, "edge.update", "Edge", edge.pk, data)
    if reset_from:
        emit_audit(
            actor,
            "edge.review_reset",
            "Edge",
            edge.pk,
            {"from": reset_from, "to": edge.status},
        )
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
        delete_edge(edge, actor)
    emit_audit(actor, "node.delete", "Node", node.pk)
    node.delete()


@transaction.atomic
def delete_edge(edge: Edge, actor) -> None:
    """Delete an edge; its spans stay in the excerpt bin, unlinked."""
    emit_audit(
        actor,
        "edge.delete",
        "Edge",
        edge.pk,
        {"edge_id": edge.edge_id, "status": edge.status, "data": edge.data},
    )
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


# ── Helpers ───────────────────────────────────────────────────────────────────


def _derive_name(data: dict) -> str:
    parts = [
        data.get("entity_type", ""),
        data.get("entity_term", ""),
        data.get("measured_attribute", ""),
    ]
    name = " — ".join(p for p in parts if p)
    return name or "Unnamed node"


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
