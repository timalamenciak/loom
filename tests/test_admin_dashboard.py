"""Project administration: dashboard, bulk assignment, unassignment, and the
side-by-side comparison of several annotators' work on one document."""

import pytest
from django.urls import reverse

from tests import test_review

# Reuse the review-test fixtures (a project with roles and one submitted graph).
project_with_roles = test_review.project_with_roles
schema_version = test_review.schema_version
submitted_graph = test_review.submitted_graph


@pytest.fixture
def second_annotation(submitted_graph, schema_version):
    """A second annotator on the same document: one shared claim, one of their own."""
    from django.contrib.auth import get_user_model

    from apps.annotation.models import CausalGraph, Edge, Node
    from apps.projects.models import Assignment, ProjectMembership

    project, admin, annotator, reviewer, doc, assignment, graph, edge = submitted_graph
    other = get_user_model().objects.create_user("second_u", password="pw")
    ProjectMembership.objects.create(project=project, user=other, role="annotator")
    graph2 = CausalGraph.objects.create(
        document=doc, annotator=other, schema_version=schema_version
    )
    Assignment.objects.create(
        project=project,
        document=doc,
        annotator=other,
        assigned_by=admin,
        status=Assignment.STATUS_SUBMITTED,
        graph=graph2,
    )
    # Same claim, different capitalisation and spacing: must still line up.
    a = Node.objects.create(
        graph=graph2, name="buckthorn ", schema_version=schema_version
    )
    b = Node.objects.create(graph=graph2, name="soil  n", schema_version=schema_version)
    c = Node.objects.create(graph=graph2, name="Shade", schema_version=schema_version)
    Edge.objects.create(
        graph=graph2,
        subject=a,
        object=b,
        predicate="positively_regulates",
        status=Edge.STATUS_COMPLETE,
        schema_version=schema_version,
    )
    Edge.objects.create(
        graph=graph2,
        subject=a,
        object=c,
        predicate="negatively_regulates",
        status=Edge.STATUS_COMPLETE,
        schema_version=schema_version,
    )
    return other


def test_duration_filter():
    from apps.annotation.templatetags.annotation_extras import duration

    assert duration(0) == ""
    assert duration(30) == "< 1 min"
    assert duration(125) == "2 min"
    assert duration(3900) == "1 h 05 min"


def test_dashboard_lists_every_annotator(client, submitted_graph, second_annotation):
    project, admin, *_ = submitted_graph
    client.force_login(admin)
    resp = client.get(reverse("project-detail", args=[project.pk]))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "annotator_u" in body and "second_u" in body
    stages = {s["key"]: s["count"] for s in resp.context["stages"]}
    assert stages["needs_review"] == 1


def test_bulk_assign_skips_existing_work(client, submitted_graph):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, assignment, *_ = submitted_graph
    doc2 = Document.objects.create(project=project, source="manual", title="Second")
    client.force_login(admin)
    resp = client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc.pk, doc2.pk], "annotators": [annotator.pk, reviewer.pk]},
    )
    assert resp.status_code == 302
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_SUBMITTED  # not reset
    assert Assignment.objects.filter(document=doc2).count() == 2
    assert Assignment.objects.filter(document=doc).count() == 2


def test_bulk_assign_ignores_non_members(client, submitted_graph):
    from django.contrib.auth import get_user_model

    from apps.projects.models import Assignment

    project, admin, *_rest = submitted_graph
    doc = _rest[3]
    outsider = get_user_model().objects.create_user("outsider", password="pw")
    client.force_login(admin)
    client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc.pk], "annotators": [outsider.pk]},
    )
    assert not Assignment.objects.filter(annotator=outsider).exists()


def test_bulk_assign_requires_admin(client, submitted_graph):
    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    client.force_login(reviewer)
    resp = client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc.pk], "annotators": [reviewer.pk]},
    )
    assert resp.status_code == 403


def test_assign_form_offers_only_unassigned_members(client, submitted_graph):
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    client.force_login(admin)
    url = reverse("document-assign", args=[project.pk, doc.pk])
    offered = set(
        resp_user.username
        for resp_user in client.get(url).context["form"].fields["annotators"].queryset
    )
    assert "annotator_u" not in offered
    assert {"admin_u", "reviewer_u"} <= offered

    resp = client.post(url, {"annotators": [admin.pk, reviewer.pk]})
    assert resp.status_code == 302
    assert Assignment.objects.filter(document=doc).count() == 3


def test_unassign_only_before_work_starts(client, submitted_graph):
    from apps.audit.models import AuditEvent
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, assignment, *_ = submitted_graph
    fresh = Assignment.objects.create(
        project=project, document=doc, annotator=reviewer, assigned_by=admin
    )
    client.force_login(admin)

    client.post(reverse("assignment-remove", args=[project.pk, doc.pk, assignment.pk]))
    assert Assignment.objects.filter(pk=assignment.pk).exists()

    client.post(reverse("assignment-remove", args=[project.pk, doc.pk, fresh.pk]))
    assert not Assignment.objects.filter(pk=fresh.pk).exists()
    assert AuditEvent.objects.filter(
        action="assignment.delete", target_id=str(fresh.pk)
    ).exists()


def test_review_lines_up_claims_across_annotators(
    client, submitted_graph, second_annotation
):
    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    client.force_login(reviewer)
    resp = client.get(reverse("review-document", args=[project.pk, doc.pk]))
    assert resp.status_code == 200
    cmp = resp.context["comparison"]
    assert len(cmp["columns"]) == 2
    assert len(cmp["claims"]) == 2
    shared = cmp["claims"][0]
    assert shared["unanimous"] and shared["agreement"] == 2
    assert cmp["unanimous_count"] == 1
    assert cmp["pairs"][0]["percent"] == 50
    names = {e["name"].strip().lower(): e["agreement"] for e in cmp["entities"]}
    assert names["shade"] == 1
    assert b"Compare claims" in resp.content


def test_adjudicate_returns_to_the_same_row(client, submitted_graph):
    project, admin, annotator, reviewer, doc, assignment, graph, edge = submitted_graph
    client.force_login(admin)
    url = reverse(
        "adjudicate-edge",
        kwargs={
            "pk": project.pk,
            "doc_pk": doc.pk,
            "graph_pk": graph.pk,
            "edge_pk": edge.pk,
        },
    )
    resp = client.post(url, {"return_to": "claim-3"})
    assert resp["Location"].endswith("/review/#claim-3")
    resp = client.post(url, {"return_to": "javascript:alert(1)"})
    assert resp["Location"].endswith("/review/")


def test_document_detail_shows_review_link_for_admin(client, submitted_graph):
    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    client.force_login(admin)
    resp = client.get(reverse("document-detail", args=[project.pk, doc.pk]))
    assert resp.status_code == 200
    assert b"Review annotations" in resp.content
    assert resp.context["assignments"][0].can_unassign is False


# ── Workflows (graph vs interstitial sentences) ──────────────────────────────


def test_bulk_assign_reports_interstitial_without_pdf(client, submitted_graph):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    project.interstitial_enabled = True
    project.save(update_fields=["interstitial_enabled"])
    no_pdf = Document.objects.create(project=project, source="manual", title="No PDF")
    client.force_login(admin)
    resp = client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {
            "documents": [no_pdf.pk],
            "annotators": [reviewer.pk],
            "workflow": "interstitial",
        },
        follow=True,
    )
    assert not Assignment.objects.filter(document=no_pdf).exists()
    assert "attach one first" in resp.content.decode()


def test_bulk_assign_ignores_unknown_workflow(client, submitted_graph):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    doc2 = Document.objects.create(project=project, source="manual", title="Second")
    client.force_login(admin)
    client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc2.pk], "annotators": [reviewer.pk], "workflow": "bogus"},
    )
    assert Assignment.objects.get(document=doc2).workflow == "graph"


def test_assign_view_shows_workflow_error(client, submitted_graph):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    no_pdf = Document.objects.create(project=project, source="manual", title="No PDF")
    client.force_login(admin)
    resp = client.post(
        reverse("document-assign", args=[project.pk, no_pdf.pk]),
        {"annotators": [reviewer.pk], "workflow": "interstitial"},
    )
    assert resp.status_code == 200  # form shown again with the reason
    assert "turned off for this project" in resp.content.decode()
    assert not Assignment.objects.filter(document=no_pdf).exists()


def test_interstitial_work_is_listed_apart_from_the_comparison(client, submitted_graph):
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, *_ = submitted_graph
    other = Assignment.objects.create(
        project=project,
        document=doc,
        annotator=reviewer,
        assigned_by=admin,
        status=Assignment.STATUS_IN_PROGRESS,
        workflow="interstitial",
    )
    client.force_login(admin)
    resp = client.get(reverse("review-document", args=[project.pk, doc.pk]))
    assert [a.pk for a in resp.context["interstitial_assignments"]] == [other.pk]
    assert all(
        row["assignment"].pk != other.pk for row in resp.context["annotator_data"]
    )
    assert reverse("interstitial-reviewer", args=[other.pk]).encode() in resp.content

    dash = client.get(reverse("project-detail", args=[project.pk]))
    doc_row = next(d for d in dash.context["documents"] if d.pk == doc.pk)
    urls = {a.annotator.username: a.review_url for a in doc_row.assignment_list}
    assert urls["reviewer_u"] == reverse("interstitial-reviewer", args=[other.pk])
    assert urls["annotator_u"].endswith(f"/documents/{doc.pk}/review/")


def test_member_row_updates_role_and_workflow(client, submitted_graph):
    from apps.projects.models import ProjectMembership

    project, admin, annotator, *_ = submitted_graph
    client.force_login(admin)
    client.post(
        reverse("project-members", args=[project.pk]),
        {"username": "annotator_u", "role": "reviewer", "workflow": "interstitial"},
    )
    m = ProjectMembership.objects.get(project=project, user=annotator)
    assert (m.role, m.workflow) == ("reviewer", "interstitial")
