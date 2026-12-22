"""Submitting, reviewing and exporting a manual WARP annotation, and WARP's
checks of the whole set (slow: they run WARP's scripts)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.annotation import checking, services
from apps.annotation.models import AnnotationSet, Statement
from apps.audit.models import AuditEvent
from apps.projects.models import Assignment
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db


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
def statement(aset, people):
    return annotate(aset, people["annie"])


def test_submitting_queues_the_check_and_records_what_is_unfinished(
    aset, people, statement
):
    issues = services.submit(aset, people["annie"])
    aset.refresh_from_db()
    assignment = aset.assignment
    assert assignment.status == "submitted" and assignment.has_validation_issues
    assert issues == [f"{statement.handle} is still a draft"]
    assert aset.check_status == AnnotationSet.CHECK_PENDING
    assert AuditEvent.objects.filter(action="assignment.submit").exists()


def test_a_submitted_annotation_is_read_only_for_its_annotator(
    client, aset, people, statement
):
    services.submit(aset, people["annie"])
    client.force_login(people["annie"])
    url = reverse("annotation-node-new", args=[aset.pk])
    assert client.post(url, {"name": "x"}).status_code == 403


def test_a_reviewer_reviews_and_adjudicates_statements(client, aset, people, statement):
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    url = reverse("annotation-review-statement", args=[aset.pk, statement.pk])
    client.force_login(people["rita"])
    early = client.post(url, {"to": "reviewed"})
    assert "once the annotation is submitted" in early.content.decode()
    services.submit(aset, people["annie"])
    client.post(url, {"to": "reviewed"})
    client.post(url, {"to": "gold"})
    statement.refresh_from_db()
    assert statement.status == "gold" and statement.reviewed_by == people["rita"]
    client.force_login(people["annie"])  # an annotator is not a reviewer
    assert client.post(url, {"to": "draft"}).status_code == 403


def test_the_review_page_lists_each_annotation(
    client, project, document, aset, people, statement
):
    client.force_login(people["rita"])
    page = client.get(reverse("review-document", args=[project.pk, document.pk]))
    assert page.status_code == 200
    assert statement.handle in page.content.decode()
    client.force_login(people["bert"])
    assert (
        client.get(
            reverse("review-document", args=[project.pk, document.pk])
        ).status_code
        == 403
    )


def test_deciding_on_a_submitted_assignment(client, aset, people, statement):
    services.submit(aset, people["annie"])
    client.force_login(people["rita"])
    client.post(
        reverse("annotation-review-decision", args=[aset.pk]),
        {"decision": "returned", "note": "add the evidence"},
    )
    assignment = Assignment.objects.get(pk=aset.assignment_id)
    assert assignment.status == "returned"
    event = AuditEvent.objects.get(action="assignment.return")
    assert event.diff["note"] == "add the evidence"
    with pytest.raises(services.Invalid):
        services.decide(assignment, people["rita"], "reviewed")


def test_the_annotator_sees_why_their_work_came_back(client, aset, people, statement):
    services.submit(aset, people["annie"])
    services.decide(aset.assignment, people["rita"], "returned", "add the evidence")
    client.force_login(people["annie"])
    page = client.get(
        reverse(
            "annotate", args=[aset.assignment.project_id, aset.assignment.document_id]
        )
    )
    assert page.context["return_note"]["note"] == "add the evidence"
    assert b"Returned for more work" in page.content
    assert b"add the evidence" in client.get(reverse("my-queue")).content

    # Once resubmitted, the note no longer applies.
    services.submit(aset, people["annie"])
    page = client.get(
        reverse(
            "annotate", args=[aset.assignment.project_id, aset.assignment.document_id]
        )
    )
    assert page.context["return_note"] is None


def test_nothing_finished_is_not_exported(client, aset, people, statement):
    client.force_login(people["annie"])
    refused = client.get(reverse("annotation-export", args=[aset.pk]))
    assert refused.status_code == 409
    assert "no statement or study record is ready yet" in refused.content.decode()
    with pytest.raises(checking.ExportError, match="Nothing"):
        checking.export(aset, people["annie"], gold_only=True)


def test_a_check_request_during_a_run_runs_it_again(aset, monkeypatch):
    checking.request(aset)
    claimed = checking.claim()
    assert claimed.pk == aset.pk and checking.claim() is None
    checking.request(aset)  # while it runs
    monkeypatch.setattr(checking, "check", lambda s: {"valid": True})
    checking.run(claimed)
    aset.refresh_from_db()
    assert aset.check_status == AnnotationSet.CHECK_PENDING


def test_a_failed_check_is_saved_not_raised(aset, monkeypatch):
    checking.request(aset)

    def broken(s):
        raise RuntimeError("worker gone")

    monkeypatch.setattr(checking, "check", broken)
    checking.run(checking.claim())
    aset.refresh_from_db()
    assert aset.check_status == AnnotationSet.CHECK_FAILED
    assert aset.check_result["error"] == "worker gone"


@pytest.mark.slow
def test_warps_checks_render_each_statement_and_the_export_passes(
    aset, people, statement
):
    from apps.warp.core import binding

    posted = binding.flatten(
        services.schema_of(aset), "CausalStatement", statement.record
    )
    statement = services.update_statement(
        statement, people["annie"], {**posted, "scope": "prototypical"}
    )
    checking.request(aset)
    checking.run(checking.claim())
    aset.refresh_from_db()
    result = aset.check_result
    assert aset.check_status == "done", result
    assert result["included"] == [statement.handle] and not result["error"], result
    statement.refresh_from_db()
    text = statement.rendering["text"].lower()
    assert "nitrogen addition" in text, statement.rendering
    assert "subject" not in statement.rendering["missing"]
    assert checking.rendering_is_current(statement) and checking.is_current(aset)
    services.advance(statement, people["annie"], "complete", as_role="annotator")
    payload, name = checking.export(aset, people["annie"])
    assert name.endswith(".warp.statements.yaml")
    assert b"causal_statements" in payload or b"statements" in payload
    event = AuditEvent.objects.get(action="annotation.export")
    assert (
        len(event.diff["sha256"]) == 64
        and event.diff["warp_commit"] == aset.warp_commit
    )
    assert Statement.objects.get().status == "complete"


def test_the_graph_draws_nodes_and_statements(client, aset, people, statement):
    from apps.annotation import graph

    found = graph.payload(aset)
    assert {n["label"] for n in found["nodes"]} == {
        "nitrogen addition",
        "grass biomass",
    }
    (edge,) = found["edges"]
    assert edge["label"] == "causes" and edge["dashed"] and edge["group"] == "Causal"
    client.force_login(people["rita"])
    page = client.get(reverse("annotation-graph", args=[aset.pk]))
    assert page.status_code == 200 and b'id="graph-data"' in page.content


def test_the_review_page_shows_warps_sentence(
    client, project, document, aset, people, statement
):
    statement.rendering = {
        "fragment_hash": statement.validation["fragment_hash"],
        "text": "Typically nitrogen addition causes grass biomass.",
        "missing": ["care"],
    }
    statement.save()
    client.force_login(people["rita"])
    body = client.get(
        reverse("review-document", args=[project.pk, document.pk])
    ).content
    assert b'<p class="rv-rendering">Typically nitrogen addition' in body
    assert b"Not in WARP's sentence: care" in body
