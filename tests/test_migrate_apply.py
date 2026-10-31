"""migrate_graph --apply / --dry-run (CAMO 0.8.0 upgrade brief, Part 1.4).

The 0.7.4 regression graph (built through the annotation views) is given
the legacy state the old code stored — a node id equal to a shared WD: QID,
a bare ORCID, an enum value stored as its label, ``unspecified``, a
free-text sample size, ``negated: false`` alongside ``no_relationship`` —
then migrated to 0.8.0.
"""

from io import StringIO

import pytest
from django.core.management import call_command

from tests.regression_fixtures import (
    REGRESSION_ORCID,
    SHARED_QID,
    build_regression_graph,
)
from tests.schema_fixtures import frozen_schema_path

pytestmark = pytest.mark.django_db


def _load(version, text=None):
    from apps.schemas.models import SchemaVersion

    return SchemaVersion.objects.create(
        version=version,
        linkml_yaml=text or frozen_schema_path(version).read_text(encoding="utf-8"),
    )


def _legacy(graph, *, semantic=True):
    """Write back what pre-fix Loom stored for the gold set."""
    from apps.annotation.models import Edge, Node

    for node in graph.nodes.all():
        node.data["id"] = SHARED_QID
        node.data["annotator"] = REGRESSION_ORCID
        Node.objects.filter(pk=node.pk).update(data=node.data)
    grazing = graph.nodes.get(name="Bison grazing")
    grazing.data["state_or_change_qualifier"] = "unspecified"
    Node.objects.filter(pk=grazing.pk).update(data=grazing.data)

    edge = graph.edges.get()
    edge.data["claim_strength"] = "no_relationship"
    edge.data["negated"] = False
    edge.data["context_dependence"] = {
        "status": "explicitly_asserted",
        "ecosystem_scope": "T4.5 Temperate subhumid grasslands",
    }
    Edge.objects.filter(pk=edge.pk).update(
        data=edge.data, claim_strength="no_relationship"
    )

    if semantic:
        graph.source_document = {"study_sample_size": "about 40 plots"}
        graph.save(update_fields=["source_document"])
        forage = graph.nodes.get(name="Forage biomass")
        forage.data["state_or_change_qualifier"] = "unchanged"
        Node.objects.filter(pk=forage.pk).update(data=forage.data)
    return graph


@pytest.fixture
def schemas(db):
    return _load("0.7.4"), _load("0.8.0")


@pytest.fixture
def admin(db):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user("migrator", password="pw")


def _migrate(graph, *args):
    out = StringIO()
    call_command("migrate_graph", graph.pk, "--to-version", "0.8.0", *args, stdout=out)
    return out.getvalue()


def test_dry_run_reports_and_changes_nothing(schemas):
    from apps.audit.models import AuditEvent

    graph = _legacy(build_regression_graph(schemas[0]))
    before = {n.pk: dict(n.data) for n in graph.nodes.all()}
    events = AuditEvent.objects.count()

    report = _migrate(graph, "--dry-run")

    assert "renamed 'claim_strength' → 'causal_language'" in report
    assert "folded 'taxonomic_scope' into 'applied_to'" in report
    assert "dropped 'unspecified'" in report
    assert "label 'T4.5 Temperate subhumid grasslands' → key" in report
    assert "set 'negated'" in report
    assert "[duplicate-id]" in report
    assert "[removed-slot] source document: 'study_sample_size'" in report
    assert "[null-result]" in report
    assert "Validation against CAMO 0.8.0" in report
    assert "Dry run: nothing was changed." in report
    graph.refresh_from_db()
    assert graph.schema_version == schemas[0]
    assert {n.pk: n.data for n in graph.nodes.all()} == before
    assert AuditEvent.objects.count() == events


def test_apply_writes_mechanical_changes_flags_review_and_keeps_pin(schemas, admin):
    from apps.audit.models import AuditEvent
    from apps.projects.models import Assignment

    graph = _legacy(build_regression_graph(schemas[0]))
    report = _migrate(graph, "--apply", "--actor", "migrator")

    graph.refresh_from_db()
    assert graph.schema_version == schemas[0], "review items must block the re-pin"
    assert "stays pinned to CAMO 0.7.4" in report

    edge = graph.edges.get()
    assert edge.data["causal_language"] == "no_relationship"
    assert "claim_strength" not in edge.data
    assert edge.data["negated"] is True
    assert edge.claim_strength == "no_relationship"
    assert (
        edge.data["context_dependence"]["ecosystem_scope"]
        == "temperate_subhumid_grasslands"
    )
    forage = graph.nodes.get(name="Forage biomass")
    assert "taxonomic_scope" not in forage.data
    assert {"entity_term": SHARED_QID, "entity_type": "taxon"} in forage.data[
        "applied_to"
    ]
    assert {"entity_term": "native grasses"} in forage.data["applied_to"]
    assert forage.data["annotator"] == f"orcid:{REGRESSION_ORCID}"
    grazing = graph.nodes.get(name="Bison grazing")
    assert "state_or_change_qualifier" not in grazing.data
    # Semantic items are untouched and queued for reviewers
    assert graph.source_document == {"study_sample_size": "about 40 plots"}
    assert forage.data["state_or_change_qualifier"] == "unchanged"
    assert len({n.data["id"] for n in graph.nodes.all()}) == 1  # not approved
    assignment = Assignment.objects.get(document=graph.document)
    assert assignment.has_validation_issues
    issues = "\n".join(assignment.validation_issues)
    assert "migration to CAMO 0.8.0" in issues and "[duplicate-id]" in issues

    assert AuditEvent.objects.filter(action="edge.migrate").count() == 1
    assert AuditEvent.objects.filter(action="node.migrate").count() == 2
    assert AuditEvent.objects.filter(action="graph.migrate", actor=admin).exists()


def test_resolved_graph_validates_repins_and_rerun_is_a_noop(schemas, admin):
    from apps.annotation.models import Node
    from apps.audit.models import AuditEvent
    from apps.export.validators import validate_graph

    graph = _legacy(build_regression_graph(schemas[0]), semantic=False)
    report = _migrate(graph, "--apply", "--actor", "migrator", "--approve-id-rewrites")

    graph.refresh_from_db()
    assert graph.schema_version == schemas[1], report
    assert "re-pinned to CAMO 0.8.0" in report
    ids = [n.data["id"] for n in graph.nodes.all()]
    assert len(set(ids)) == 2 and SHARED_QID in ids
    rewritten = Node.objects.get(graph=graph, node_id__in=ids)
    assert rewritten.data["id"] == rewritten.node_id
    is_valid, messages = validate_graph(graph)
    assert is_valid, messages
    assert AuditEvent.objects.filter(action="graph.schema_version.repin").count() == 1

    events = AuditEvent.objects.count()
    data = {n.pk: dict(n.data) for n in graph.nodes.all()}
    again = _migrate(graph, "--apply", "--actor", "migrator")
    assert "Mechanical changes: none" in again
    assert {n.pk: n.data for n in graph.nodes.all()} == data
    # Only the run's own summary event; no record writes, no second re-pin
    assert AuditEvent.objects.count() == events + 1
    assert AuditEvent.objects.filter(action="graph.schema_version.repin").count() == 1


def test_apply_requires_an_actor(schemas):
    from django.core.management.base import CommandError

    graph = build_regression_graph(schemas[0])
    with pytest.raises(CommandError, match="--actor"):
        _migrate(graph, "--apply")


def test_negated_with_other_language_is_reported_not_changed(schemas):
    from apps.annotation.models import Edge
    from apps.export.migration import plan_migration

    graph = build_regression_graph(schemas[0])
    edge = graph.edges.get()
    edge.data["negated"] = True
    Edge.objects.filter(pk=edge.pk).update(data=edge.data)
    plan = plan_migration(graph, schemas[1])
    assert any(
        item.kind == "invariant" and "'negated' is true" in item.message
        for item in plan.review
    )
    edge_change = next(c for c in plan.changes if c.kind == "edge")
    assert edge_change.after["negated"] is True


def test_next_schema_rename_needs_no_python_changes(schemas, admin):
    """Done-when 5: a hypothetical next schema — 0.8.0 with causal_language
    renamed again, the old names kept as aliases — loads, migrates and
    exports without touching Python: aliases drive the rename, bindings the
    promoted column, closed-world output the key."""
    from apps.export.serializer import build_export

    text = frozen_schema_path("0.8.0").read_text(encoding="utf-8")
    text = text.replace("causal_language", "causal_strength")
    text = text.replace(
        "aliases: [claim_strength]", "aliases: [causal_language, claim_strength]"
    )
    text = text.replace("\nversion: 0.8.0", "\nversion: 0.9.0")
    out = StringIO()
    path = frozen_schema_path("0.8.0").parent.parent.parent / "scratch_next.yaml"
    try:
        path.write_text(text, encoding="utf-8")
        call_command("load_schema", str(path), stdout=out)
    finally:
        path.unlink(missing_ok=True)

    graph = build_regression_graph(schemas[0])
    _migrate(graph, "--apply", "--actor", "migrator")
    graph.refresh_from_db()
    assert graph.schema_version == schemas[1]

    out = StringIO()
    call_command(
        "migrate_graph",
        graph.pk,
        "--to-version",
        "0.9.0",
        "--apply",
        "--actor",
        "migrator",
        stdout=out,
    )
    graph.refresh_from_db()
    assert graph.schema_version.version == "0.9.0", out.getvalue()
    edge = graph.edges.get()
    assert edge.data["causal_strength"] == "direct_causal"
    assert edge.claim_strength == "direct_causal"
    export = build_export(graph)
    assert export.is_valid, export.messages
    assert export.data["edges"][0]["causal_strength"] == "direct_causal"
    assert "causal_language" not in export.data["edges"][0]
