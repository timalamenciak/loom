"""Focused branch coverage for service boundaries and smaller Django views."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.http import Http404
from django.urls import reverse

from apps.documents.models import DocumentText, TextSpan
from apps.projects.models import Assignment, Document, Project, ProjectMembership


@pytest.fixture
def workspace(db):
    user = get_user_model().objects.create_user("branch-user")
    other = get_user_model().objects.create_user("branch-other")
    project = Project.objects.create(name="Branch project", created_by=user)
    ProjectMembership.objects.create(
        project=project, user=user, role=ProjectMembership.ROLE_ANNOTATOR
    )
    document = Document.objects.create(
        project=project,
        source=Document.SOURCE_MANUAL,
        title="Branch paper",
        abstract="Abstract text",
    )
    DocumentText.objects.create(
        document=document,
        conversion=DocumentText.ABSTRACT,
        status=DocumentText.STATUS_DONE,
        canonical_text="Alpha causes beta.",
    )
    assignment = Assignment.objects.create(
        project=project,
        document=document,
        annotator=user,
        assigned_by=user,
        status=Assignment.STATUS_IN_PROGRESS,
    )
    return SimpleNamespace(
        user=user,
        other=other,
        project=project,
        document=document,
        assignment=assignment,
    )


def test_document_reader_pdf_and_span_htmx_paths(client, workspace, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path
    client.force_login(workspace.user)
    read_url = reverse("document-read", args=[workspace.document.pk])
    assert client.get(read_url).status_code == 200

    pdf_url = reverse("document-pdf", args=[workspace.document.pk])
    with pytest.raises(Http404):
        from apps.documents.views import DocumentPdfView

        request = MagicMock(user=workspace.user)
        DocumentPdfView().get(request, workspace.document.pk)

    workspace.document.pdf_file.save("paper.pdf", ContentFile(b"%PDF-1.4 test"))
    # With a PDF, spans index its conversion, not the abstract.
    from apps.documents import text as document_text

    DocumentText.objects.create(
        document=workspace.document,
        conversion=document_text.default_conversion(),
        status=DocumentText.STATUS_DONE,
        canonical_text="Alpha causes beta.",
    )
    response = client.get(pdf_url)
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'inline; filename="paper.pdf"'
    assert b"%PDF-1.4" in b"".join(response.streaming_content)

    create_url = reverse("span-create", args=[workspace.document.pk])
    bad = client.post(create_url, {"start_char": "bad", "end_char": 2})
    assert bad.status_code == 302
    out_of_range = client.post(create_url, {"start_char": 0, "end_char": 999})
    assert out_of_range.status_code == 302

    partial = client.post(
        create_url,
        {"start_char": 0, "end_char": 5},
        HTTP_HX_REQUEST="true",
    )
    assert partial.status_code == 200
    selected = client.post(
        create_url,
        {"start_char": 6, "end_char": 12},
        HTTP_HX_REQUEST="true",
        HTTP_X_SPAN_SELECT="true",
    )
    assert selected.status_code == 200
    assert selected.json()["start_char"] == 6

    span = TextSpan.objects.filter(created_by=workspace.user).first()
    delete_url = reverse("span-delete", args=[workspace.document.pk, span.pk])
    assert client.post(delete_url, HTTP_HX_REQUEST="true").status_code == 200


def test_document_member_and_missing_file_permissions(client, workspace):
    from apps.documents.views import _require_member

    request = SimpleNamespace(user=workspace.other)
    with pytest.raises(PermissionDenied):
        _require_member(request, workspace.document)
    workspace.other.is_superuser = True
    _require_member(request, workspace.document)

    client.force_login(workspace.user)
    workspace.document.pdf_file = "pdfs/missing.pdf"
    workspace.document.save(update_fields=["pdf_file"])
    assert (
        client.get(reverse("document-pdf", args=[workspace.document.pk])).status_code
        == 404
    )


def test_project_model_fallbacks_and_display_values(workspace):
    document = workspace.document
    assert workspace.project.member_role(workspace.other) is None
    membership = workspace.project.memberships.get(user=workspace.user)
    assert workspace.user.username in str(membership)
    assert str(document) == document.title

    document.pdf_file = "pdfs/paper.pdf"
    assert document.text_source == "pdf"
    document.pdf_file = None
    document.authors = ["One"]
    assert document.short_authors == "One"
    document.authors = ["One", "Two"]
    assert document.short_authors == "One & Two"
    document.authors = ["One", "Two", "Three"]
    assert document.short_authors == "One et al."
    assert workspace.user.username in str(workspace.assignment)


# ── Work-session heartbeat ───────────────────────────────────────────────────


def _beat(client, session, body):
    import json

    return client.post(
        reverse("heartbeat", args=[session.pk]),
        body if isinstance(body, str) else json.dumps(body),
        content_type="application/json",
    )


def test_heartbeat_accrues_active_time_and_closes(client, workspace):
    from django.db import transaction

    from apps.projects.sessions import open_session

    with transaction.atomic():
        session = open_session(workspace.assignment, workspace.user)
    client.force_login(workspace.user)
    response = _beat(client, session, {"active_delta": 30, "idle_delta": 5})
    assert response.status_code == 200 and response.json()["active_seconds"] == 30
    session.refresh_from_db()
    assert (session.active_seconds, session.idle_seconds) == (30, 5)

    response = _beat(client, session, {"active_delta": 10, "ended": True})
    session.refresh_from_db()
    assert response.status_code == 200 and session.ended_at is not None
    assert _beat(client, session, {"active_delta": 10}).status_code == 409
    session.refresh_from_db()
    assert session.active_seconds == 40  # nothing accrues once it has ended


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        [1, 2],
        {"active_delta": -1},
        {"active_delta": True},
        {"idle_delta": "many"},
        {"ended": "yes"},
    ],
)
def test_heartbeat_refuses_malformed_time(client, workspace, body):
    from django.db import transaction

    from apps.projects.sessions import open_session

    with transaction.atomic():
        session = open_session(workspace.assignment, workspace.user)
    client.force_login(workspace.user)
    assert _beat(client, session, body).status_code == 400
    session.refresh_from_db()
    assert session.active_seconds == 0


def test_heartbeat_is_the_annotators_own_and_stops_when_read_only(client, workspace):
    from django.db import transaction

    from apps.projects.sessions import open_session

    with transaction.atomic():
        session = open_session(workspace.assignment, workspace.user)
    client.force_login(workspace.other)
    assert _beat(client, session, {"active_delta": 5}).status_code == 404
    client.force_login(workspace.user)
    Assignment.objects.filter(pk=workspace.assignment.pk).update(
        status=Assignment.STATUS_SUBMITTED
    )
    assert _beat(client, session, {"active_delta": 5}).status_code == 409


# ── Members and PDFs (admin) ─────────────────────────────────────────────────


def test_members_page_removes_members_but_never_the_owner(client, workspace):
    ProjectMembership.objects.filter(project=workspace.project).update(
        role=ProjectMembership.ROLE_ADMIN
    )
    ProjectMembership.objects.create(
        project=workspace.project,
        user=workspace.other,
        role=ProjectMembership.ROLE_ANNOTATOR,
    )
    url = reverse("project-members", args=[workspace.project.pk])
    client.force_login(workspace.other)
    assert client.get(url).status_code == 403
    client.force_login(workspace.user)
    assert client.get(url).status_code == 200

    client.post(url, {"remove_user": workspace.user.pk})
    assert ProjectMembership.objects.filter(
        project=workspace.project, user=workspace.user
    ).exists()
    client.post(url, {"remove_user": workspace.other.pk})
    assert not ProjectMembership.objects.filter(
        project=workspace.project, user=workspace.other
    ).exists()


def test_attaching_a_pdf_checks_the_file(client, workspace, settings, tmp_path):
    from django.core.files.uploadedfile import SimpleUploadedFile

    settings.MEDIA_ROOT = str(tmp_path / "media")
    ProjectMembership.objects.filter(project=workspace.project).update(
        role=ProjectMembership.ROLE_ADMIN
    )
    url = reverse(
        "document-attach-pdf", args=[workspace.project.pk, workspace.document.pk]
    )
    client.force_login(workspace.user)
    assert client.get(url).status_code == 200
    refused = client.post(
        url, {"pdf_file": SimpleUploadedFile("paper.pdf", b"not a pdf")}
    )
    assert refused.status_code == 200 and refused.context["form"].errors
    workspace.document.refresh_from_db()
    assert not workspace.document.pdf_file
