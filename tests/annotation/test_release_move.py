"""Moving a project to another WARP release takes its open manual annotations
with it when everything in them binds against the new release."""

from __future__ import annotations

import pytest

from apps.annotation import services
from apps.annotation.models import AnnotationSet, Statement
from apps.audit.models import AuditEvent
from apps.projects.models import Assignment, Project
from apps.warp import pins
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db

EARLIER = "a" * 40  # a release the set was made on, no longer in the registry


def annotate(aset, user):
    make = services.create_node
    a = make(aset, user, {"name": "nitrogen addition", "entity_term": "TODO:n"})
    b = make(aset, user, {"name": "grass biomass", "entity_term": "TODO:g"})
    return services.create_statement(
        aset,
        user,
        "causal",
        {"subject": a.handle, "predicate": "causes", "object": b.handle},
        [span(aset, user, "Nitrogen addition increased").pk],
    )


@pytest.fixture
def earlier(project, aset, people):
    """The project and its annotation, made on an earlier release."""
    statement = annotate(aset, people["annie"])
    release = project.warp_commit
    Project.objects.filter(pk=project.pk).update(warp_commit=EARLIER)
    AnnotationSet.objects.filter(pk=aset.pk).update(warp_commit=EARLIER)
    project.refresh_from_db()
    aset.refresh_from_db()
    return release, statement


def test_an_open_annotation_moves_and_is_checked_again(project, aset, people, earlier):
    release, statement = earlier
    report = pins.upgrade_report(project, release)
    assert [e["set"] for e in report["manual_moving"]] == [aset.pk]
    assert report["manual_staying"] == []
    pins.upgrade_pin(project, release, people["owner"])
    aset.refresh_from_db()
    statement.refresh_from_db()
    assert aset.warp_commit == release
    assert statement.validation["warp_commit"] == release
    assert services.check_is_current(statement)
    assert aset.check_status == AnnotationSet.CHECK_PENDING
    event = AuditEvent.objects.get(action="annotation.release.move")
    assert event.diff == {"from": EARLIER, "to": release}


def test_what_no_longer_binds_keeps_its_release(project, aset, people, earlier):
    release, statement = earlier
    Statement.objects.filter(pk=statement.pk).update(group="not-a-group")
    report = pins.upgrade_report(project, release)
    (entry,) = report["manual_staying"]
    assert entry["set"] == aset.pk and entry["annotator"] == "annie"
    assert any("not-a-group" in p for p in entry["problems"]), entry
    pins.upgrade_pin(project, release, people["owner"])
    aset.refresh_from_db()
    assert aset.warp_commit == EARLIER


def test_submitted_work_keeps_its_release(project, aset, people, earlier):
    release, _ = earlier
    Assignment.objects.filter(pk=aset.assignment_id).update(status="submitted")
    report = pins.upgrade_report(project, release)
    (entry,) = report["manual_staying"]
    assert entry["problems"] == ["submitted work stays"]
    pins.upgrade_pin(project, release, people["owner"])
    aset.refresh_from_db()
    assert aset.warp_commit == EARLIER


def test_the_settings_page_lists_what_stays(client, project, aset, people, earlier):
    from django.urls import reverse

    release, statement = earlier
    Statement.objects.filter(pk=statement.pk).update(group="not-a-group")
    client.force_login(people["owner"])
    page = client.get(
        reverse("project-warp-settings", args=[project.pk]), {"to": release}
    )
    body = page.content.decode()
    assert "0 manual annotations move" in body
    assert "Manual annotations that stay" in body and "not-a-group" in body
