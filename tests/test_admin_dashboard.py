"""Project administration: dashboard, bulk assignment, unassignment, and the
links from the dashboard to each workflow's review."""

import pytest
from django.urls import reverse


@pytest.fixture
def submitted_work(db):
    """A project with an admin, an annotator and a reviewer, and one document
    whose manual assignment has been submitted."""
    from django.contrib.auth import get_user_model

    from apps.projects.models import Assignment, Document, Project, ProjectMembership

    User = get_user_model()
    admin = User.objects.create_user("admin_u", password="pw")
    annotator = User.objects.create_user("annotator_u", password="pw")
    reviewer = User.objects.create_user("reviewer_u", password="pw")
    project = Project.objects.create(name="Review Test Project", created_by=admin)
    ProjectMembership.objects.create(project=project, user=admin, role="admin")
    ProjectMembership.objects.create(project=project, user=annotator, role="annotator")
    ProjectMembership.objects.create(project=project, user=reviewer, role="reviewer")
    doc = Document.objects.create(
        project=project,
        source="manual",
        title="Buckthorn paper",
        canonical_text="Rhamnus cathartica increases soil N.",
    )
    assignment = Assignment.objects.create(
        project=project,
        document=doc,
        annotator=annotator,
        assigned_by=admin,
        status=Assignment.STATUS_SUBMITTED,
    )
    return project, admin, annotator, reviewer, doc, assignment


def test_duration_filter():
    from apps.projects.templatetags.project_extras import duration

    assert duration(0) == ""
    assert duration(30) == "< 1 min"
    assert duration(125) == "2 min"
    assert duration(3900) == "1 h 05 min"


def test_dashboard_lists_every_annotator(client, submitted_work):
    project, admin, *_ = submitted_work
    client.force_login(admin)
    resp = client.get(reverse("project-detail", args=[project.pk]))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "annotator_u" in body
    stages = {s["key"]: s["count"] for s in resp.context["stages"]}
    assert stages["needs_review"] == 1


def test_bulk_assign_skips_existing_work(client, submitted_work):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, assignment, *_ = submitted_work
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


def test_bulk_assign_ignores_non_members(client, submitted_work):
    from django.contrib.auth import get_user_model

    from apps.projects.models import Assignment

    project, admin, *_rest = submitted_work
    doc = _rest[3]
    outsider = get_user_model().objects.create_user("outsider", password="pw")
    client.force_login(admin)
    client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc.pk], "annotators": [outsider.pk]},
    )
    assert not Assignment.objects.filter(annotator=outsider).exists()


def test_bulk_assign_requires_admin(client, submitted_work):
    project, admin, annotator, reviewer, doc, *_ = submitted_work
    client.force_login(reviewer)
    resp = client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc.pk], "annotators": [reviewer.pk]},
    )
    assert resp.status_code == 403


def test_assign_form_offers_only_unassigned_members(client, submitted_work):
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, *_ = submitted_work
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


def test_unassign_only_before_work_starts(client, submitted_work):
    from apps.audit.models import AuditEvent
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, assignment, *_ = submitted_work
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


def test_document_detail_shows_review_link_for_admin(client, submitted_work):
    project, admin, annotator, reviewer, doc, *_ = submitted_work
    client.force_login(admin)
    resp = client.get(reverse("document-detail", args=[project.pk, doc.pk]))
    assert resp.status_code == 200
    assert b"Review annotations" in resp.content
    assert resp.context["assignments"][0].can_unassign is False


# ── Workflows (manual vs interstitial sentences) ──────────────────────────────


def test_bulk_assign_reports_interstitial_without_pdf(client, submitted_work):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_work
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


def test_bulk_assign_ignores_unknown_workflow(client, submitted_work):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_work
    doc2 = Document.objects.create(project=project, source="manual", title="Second")
    client.force_login(admin)
    client.post(
        reverse("project-bulk-assign", args=[project.pk]),
        {"documents": [doc2.pk], "annotators": [reviewer.pk], "workflow": "bogus"},
    )
    assert Assignment.objects.get(document=doc2).workflow == "manual"


def test_assign_view_shows_workflow_error(client, submitted_work):
    from apps.projects.models import Assignment, Document

    project, admin, annotator, reviewer, doc, *_ = submitted_work
    no_pdf = Document.objects.create(project=project, source="manual", title="No PDF")
    client.force_login(admin)
    resp = client.post(
        reverse("document-assign", args=[project.pk, no_pdf.pk]),
        {"annotators": [reviewer.pk], "workflow": "interstitial"},
    )
    assert resp.status_code == 200  # form shown again with the reason
    assert "turned off for this project" in resp.content.decode()
    assert not Assignment.objects.filter(document=no_pdf).exists()


def test_each_workflow_links_to_its_own_review(client, submitted_work):
    from apps.projects.models import Assignment

    project, admin, annotator, reviewer, doc, *_ = submitted_work
    other = Assignment.objects.create(
        project=project,
        document=doc,
        annotator=reviewer,
        assigned_by=admin,
        status=Assignment.STATUS_IN_PROGRESS,
        workflow="interstitial",
    )
    client.force_login(admin)
    dash = client.get(reverse("project-detail", args=[project.pk]))
    doc_row = next(d for d in dash.context["documents"] if d.pk == doc.pk)
    urls = {a.annotator.username: a.review_url for a in doc_row.assignment_list}
    assert urls["reviewer_u"] == reverse("interstitial-reviewer", args=[other.pk])
    assert urls["annotator_u"].endswith(f"/documents/{doc.pk}/review/")


def test_member_row_updates_role_and_workflow(client, submitted_work):
    from apps.projects.models import ProjectMembership

    project, admin, annotator, *_ = submitted_work
    client.force_login(admin)
    client.post(
        reverse("project-members", args=[project.pk]),
        {"username": "annotator_u", "role": "reviewer", "workflow": "interstitial"},
    )
    m = ProjectMembership.objects.get(project=project, user=annotator)
    assert (m.role, m.workflow) == ("reviewer", "interstitial")
