"""Regression tests for Loom's operator-facing management commands."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.projects.models import Document, Project, ProjectMembership


@pytest.fixture
def operator(db):
    return get_user_model().objects.create_user("operator")


@pytest.fixture
def project(operator):
    project = Project.objects.create(name="Command project", created_by=operator)
    ProjectMembership.objects.create(
        project=project,
        user=operator,
        role=ProjectMembership.ROLE_ADMIN,
    )
    return project


def test_create_project_command_makes_the_admin_a_member(operator):
    output = StringIO()

    call_command(
        "create_project",
        "Created by command",
        "--admin",
        operator.username,
        "--description",
        "Description",
        stdout=output,
    )

    project = Project.objects.get(name="Created by command")
    assert project.description == "Description"
    assert project.member_role(operator) == ProjectMembership.ROLE_ADMIN
    assert "Created project" in output.getvalue()


def test_create_project_rejects_unknown_admin(db):
    with pytest.raises(CommandError, match="No user"):
        call_command("create_project", "No owner", "--admin", "missing")


def test_import_ris_command_success_and_failures(project, tmp_path):
    ris = tmp_path / "records.ris"
    ris.write_text("TY  - JOUR\nTI  - Imported title\nER  -\n", encoding="utf-8")
    output = StringIO()
    call_command("import_ris", project.pk, ris, stdout=output)
    assert project.documents.filter(title="Imported title").exists()
    assert "Imported 1 record" in output.getvalue()

    with pytest.raises(CommandError, match="No project"):
        call_command("import_ris", 999999, ris)
    with pytest.raises(CommandError, match="File not found"):
        call_command("import_ris", project.pk, tmp_path / "absent.ris")
    with patch(
        "apps.projects.management.commands.import_ris.import_ris_file",
        side_effect=ValueError("unsafe RIS"),
    ):
        with pytest.raises(CommandError, match="unsafe RIS"):
            call_command("import_ris", project.pk, ris)


def test_attach_pdf_command_success_and_failures(project, tmp_path, settings):
    settings.MEDIA_ROOT = tmp_path / "media"
    document = Document.objects.create(
        project=project,
        source=Document.SOURCE_MANUAL,
        title="Needs PDF",
    )
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\nsmall test file")
    output = StringIO()

    with patch(
        "apps.projects.management.commands.attach_pdf.extract_pdf_text_for_document",
        return_value=True,
    ):
        call_command("attach_pdf", document.pk, pdf, stdout=output)
    document.refresh_from_db()
    assert document.has_pdf
    assert "Attached PDF" in output.getvalue()
    assert "Extracted text" in output.getvalue()

    with pytest.raises(CommandError, match="No document"):
        call_command("attach_pdf", 999999, pdf)
    with pytest.raises(CommandError, match="File not found"):
        call_command("attach_pdf", document.pk, tmp_path / "absent.pdf")


def test_extract_text_command_reports_success_failure_and_missing(project):
    document = Document.objects.create(
        project=project,
        source=Document.SOURCE_PDF_UPLOAD,
        title="Extract me",
        pdf_file="pdfs/fake.pdf",
    )
    output = StringIO()

    def extracted(doc):
        doc.canonical_text = "Extracted"
        doc.page_map = [{"page": 1}]
        return True

    with patch("apps.documents.services.extract_text_from_pdf", side_effect=extracted):
        call_command("extract_text", "--document", document.pk, stdout=output)
    assert "1/1 documents extracted" in output.getvalue()

    output = StringIO()
    with patch("apps.documents.services.extract_text_from_pdf", return_value=False):
        call_command("extract_text", "--project", project.pk, stdout=output)
    assert "extraction failed" in output.getvalue()

    with pytest.raises(CommandError, match="not found"):
        call_command("extract_text", "--document", 999999)
