"""Focused branch coverage for service boundaries and smaller Django views."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.http import Http404
from django.urls import reverse

from apps.documents.models import TextSpan
from apps.documents.services import (
    ensure_canonical_text,
    extract_text_from_pdf,
    pdf_text_needs_extraction,
)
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
        canonical_text="Alpha causes beta.",
        page_map=[],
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


def test_document_extraction_and_fallback_branches(workspace):
    document = workspace.document
    document.pdf_file = "pdfs/fake.pdf"
    document.canonical_text = ""
    assert pdf_text_needs_extraction(document)

    pages = [
        SimpleNamespace(extract_text=lambda: "Page one"),
        SimpleNamespace(extract_text=lambda: None),
    ]
    opened = MagicMock()
    opened.__enter__.return_value.pages = pages
    with patch("pdfplumber.open", return_value=opened):
        assert extract_text_from_pdf(document)
    assert document.canonical_text == "Page one\n"
    assert document.page_map[-1]["page"] == 2

    with patch("pdfplumber.open", side_effect=OSError("broken")):
        assert not extract_text_from_pdf(document)

    document.pdf_file = None
    assert not extract_text_from_pdf(document)
    document.canonical_text = ""
    assert ensure_canonical_text(document)
    assert document.canonical_text == document.abstract
    document.abstract = ""
    document.canonical_text = ""
    assert not ensure_canonical_text(document)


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
