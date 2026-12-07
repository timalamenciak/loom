"""The migrations that take an upgraded database from CAMO-era Loom to WARP-only
Loom, and the check that refuses a database the squash can't take over."""

import importlib

import pytest
from django.apps import apps
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from apps.audit.models import AuditEvent
from apps.projects.checks import check_camo_era_migrations, partially_migrated
from apps.projects.models import Assignment, Document, Project

drop = importlib.import_module("apps.projects.migrations.0002_drop_camo_data")
manual = importlib.import_module("apps.projects.migrations.0003_workflow_manual")


class _WithoutMembershipWorkflow:
    """The current models, for a migration written when memberships had a
    workflow: projects.0006 removed it, so its update matches nothing."""

    class _NoMemberships:
        class objects:
            @staticmethod
            def filter(**_):
                return Assignment.objects.none()

    def get_model(self, app_label, name):
        if name == "ProjectMembership":
            return self._NoMemberships
        return apps.get_model(app_label, name)


@pytest.fixture
def owner(django_user_model):
    return django_user_model.objects.create_user("owner")


def _camo_leftovers():
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE schemas_schemaversion (id integer PRIMARY KEY)")
        cursor.execute(
            "CREATE TABLE annotation_node (id integer PRIMARY KEY, name text)"
        )
        cursor.execute("INSERT INTO annotation_node (id, name) VALUES (1, 'Buckthorn')")
        cursor.execute("ALTER TABLE projects_project ADD COLUMN hidden_slots text")
    MigrationRecorder(connection).record_applied("schemas", "0001_initial")


def _tables():
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor))


def _columns(table):
    with connection.cursor() as cursor:
        return {
            column.name
            for column in connection.introspection.get_table_description(cursor, table)
        }


@pytest.mark.django_db(transaction=True)
def test_drop_refuses_unarchived_data_then_drops_everything(monkeypatch):
    _camo_leftovers()
    monkeypatch.delenv("LOOM_CAMO_DATA_ARCHIVED", raising=False)
    with connection.schema_editor() as editor:
        with pytest.raises(RuntimeError, match=r"annotation_node \(1\)"):
            drop.drop_camo_data(apps, editor)
    assert "annotation_node" in _tables()

    monkeypatch.setenv("LOOM_CAMO_DATA_ARCHIVED", "1")
    with connection.schema_editor() as editor:
        drop.drop_camo_data(apps, editor)
    assert not {"annotation_node", "schemas_schemaversion"} & _tables()
    assert "hidden_slots" not in _columns("projects_project")
    assert not MigrationRecorder.Migration.objects.filter(app="schemas").exists()


@pytest.mark.django_db(transaction=True)
def test_drop_does_nothing_on_a_new_database():
    before = _tables()
    with connection.schema_editor() as editor:
        drop.drop_camo_data(apps, editor)
    assert _tables() == before


@pytest.mark.django_db
def test_graph_assignments_become_manual_and_start_again(owner):
    project = Project.objects.create(name="Old", created_by=owner)
    document = Document.objects.create(project=project, source="manual", title="P")
    old = Assignment.objects.create(
        project=project,
        document=document,
        annotator=owner,
        assigned_by=owner,
        status=Assignment.STATUS_SUBMITTED,
        has_validation_issues=True,
        validation_issues=["edge e1: missing predicate"],
    )
    Assignment.objects.filter(pk=old.pk).update(workflow="graph")

    manual.to_manual(_WithoutMembershipWorkflow(), None)

    old.refresh_from_db()
    assert (old.workflow, old.status) == ("manual", "assigned")
    assert old.validation_issues == [] and not old.has_validation_issues
    event = AuditEvent.objects.get(action="assignment.reset_for_warp")
    assert event.target_id == str(old.pk)
    assert event.diff["before"]["status"] == "submitted"


@pytest.mark.django_db
def test_check_names_old_migrations_a_partial_database_lacks():
    recorder = MigrationRecorder(connection)
    assert partially_migrated(connection) == {}

    # Django records an applied squash under its own name and the names it
    # replaces; a database that stopped after 0002 has only the first two.
    for name in (
        "0001_squashed_warp",
        "0003_textspan_text_source",
        "0004_span_node_edge_m2m",
        "0005_alter_textspan_options",
    ):
        recorder.record_unapplied("documents", name)
    missing = partially_migrated(connection)
    assert missing == {
        "documents": [
            "0003_textspan_text_source",
            "0004_span_node_edge_m2m",
            "0005_alter_textspan_options",
        ]
    }
    errors = check_camo_era_migrations(databases=["default"])
    assert [error.id for error in errors] == ["projects.E001"]
