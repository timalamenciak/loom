"""projects.0006: the workflow moves from members and assignments to the
project, without stranding work done in the other workflow."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("projects", "0005_document_text_moves")]
AFTER = [("projects", "0006_project_workflow")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
def test_each_project_takes_its_majority_workflow():
    old = _migrate(BEFORE)
    User = old.get_model("accounts", "User")
    Project = old.get_model("projects", "Project")
    Document = old.get_model("projects", "Document")
    Assignment = old.get_model("projects", "Assignment")
    owner = User.objects.create(username="owner")
    people = [User.objects.create(username=f"p{i}") for i in range(3)]

    def project(name, switch, workflows, started=()):
        made = Project.objects.create(
            name=name, created_by=owner, interstitial_enabled=switch
        )
        document = Document.objects.create(project=made, source="manual", title=name)
        for i, workflow in enumerate(workflows):
            Assignment.objects.create(
                project=made,
                document=document,
                annotator=people[i],
                assigned_by=owner,
                workflow=workflow,
                status="in_progress" if i in started else "assigned",
            )
        return made.pk

    mostly_sentences = project(
        "A", True, ["interstitial", "interstitial", "manual"], started={2}
    )
    switched_off = project("B", False, ["interstitial", "interstitial"], started={0})
    tied = project("C", True, ["interstitial", "manual"])

    new = _migrate(AFTER)
    Project = new.get_model("projects", "Project")
    Assignment = new.get_model("projects", "Assignment")
    AuditEvent = new.get_model("audit", "AuditEvent")

    def workflows(pk):
        rows = Assignment.objects.filter(project_id=pk).order_by("annotator__username")
        return [a.workflow for a in rows]

    assert Project.objects.get(pk=mostly_sentences).workflow == "interstitial"
    # The started manual assignment keeps the workflow its work was done in.
    assert workflows(mostly_sentences) == ["interstitial", "interstitial", "manual"]
    # A switched-off project is manual; only its untouched assignment moves.
    assert Project.objects.get(pk=switched_off).workflow == "manual"
    assert workflows(switched_off) == ["interstitial", "manual"]
    assert Project.objects.get(pk=tied).workflow == "manual"
    assert workflows(tied) == ["manual", "manual"]

    event = AuditEvent.objects.get(
        action="project.workflow.migrate", target_id=str(switched_off)
    )
    assert event.diff["after"] == {"workflow": "manual"}
    assert event.diff["assignments_moved"] == 1
    assert event.diff["assignments_kept_in_other_workflow"] == 1
