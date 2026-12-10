"""
Phase 6 tests: Project deletion with transactional file cleanup.

Verify the delete_project function cleans up files and generates audit
events transactionally. Tests use database fixtures.
"""

from unittest.mock import Mock

import pytest
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile

from apps.audit.models import AuditEvent
from apps.projects.models import Assignment, Document, Project, ProjectMembership
from apps.projects.services import delete_project

# ---------------------------------------------------------------------------
# Fixtures
# ------ ------ -----


@pytest.fixture
def project_with_file(db, tmp_path, settings):
    """Create a project with an attached PDF file."""
    # Override MEDIA_ROOT for test isolation
    settings.MEDIA_ROOT = str(tmp_path / "media")

    from django.contrib.auth import get_user_model

    User = get_user_model()
    user = User.objects.create(username="project_owner")

    project = Project.objects.create(name="Test Project", created_by=user)

    # Create a document with a PDF
    doc = Document.objects.create(
        project=project,
        title="Test Document",
        source=Document.SOURCE_RIS_IMPORT,
    )

    # Use save() to store the file
    doc.pdf_file.save("test.pdf", ContentFile(b"%PDF-1.4 fake content"), save=True)

    return project


class TestDeleteProject:
    """Verify delete_project function behavior."""

    def test_deletes_project(self, db):
        """Project is deleted from database."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")
        actor = User.objects.create(username="admin")

        project = Project.objects.create(name="Test Project", created_by=user)

        delete_project(project, actor)

        assert not Project.objects.filter(pk=project.pk).exists()

    def test_generates_audit_event(self, db):
        """Audit event is created for deletion."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)
        actor = User.objects.create(username="admin")

        delete_project(project, actor)

        audit = AuditEvent.objects.get(
            action="project.delete",
            target_type="Project",
            target_id=str(project.pk),
        )
        assert audit.actor == actor
        assert "documents" in audit.diff

    def test_cascades_to_memberships(self, db):
        """Project memberships are deleted with project."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        user = User.objects.create(username="member")

        ProjectMembership.objects.create(project=project, user=user)

        actor = User.objects.create(username="admin")
        delete_project(project, actor)

        assert not ProjectMembership.objects.filter(project=project).exists()

    def test_cascades_to_assignments(self, db):
        """Assignments are deleted with project."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        annotator = User.objects.create(username="annotator")

        doc = Document.objects.create(
            project=project,
            title="Doc",
            source=Document.SOURCE_RIS_IMPORT,
        )
        Assignment.objects.create(
            document=doc,
            project=project,
            annotator=annotator,
            assigned_by=user,
            status=Assignment.STATUS_ASSIGNED,
        )

        actor = User.objects.create(username="admin")
        delete_project(project, actor)

        assert not Assignment.objects.filter(project=project).exists()

    def test_summary_returned(self, db):
        """Delete returns summary dict."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        user = User.objects.create(username="member")

        ProjectMembership.objects.create(project=project, user=user)

        actor = User.objects.create(username="admin")
        result = delete_project(project, actor)

        assert "name" in result
        assert "documents" in result
        assert "members" in result
        assert "assignments" in result


class TestDeleteProjectTransactional:
    """Verify delete_project is truly transactional."""

    def test_rollback_on_error(self, db, monkeypatch):
        """Project not deleted if audit event fails."""
        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        # Mock audit to fail
        def mock_create(*args, **kwargs):
            raise Exception("Simulated failure")

        monkeypatch.setattr(AuditEvent, "objects", Mock(create=mock_create))

        actor = User.objects.create(username="admin")

        with pytest.raises(Exception):
            delete_project(project, actor)

        # Project should still exist (transaction rolled back)
        assert Project.objects.filter(pk=project.pk).exists()

    def test_files_deleted_after_commit(self, db, tmp_path, settings):
        """PDF files are deleted after database commit."""
        settings.MEDIA_ROOT = str(tmp_path / "media")

        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        doc = Document.objects.create(
            project=project,
            title="Doc",
            source=Document.SOURCE_RIS_IMPORT,
        )

        # Use save() to store the file (Django adds suffix to avoid collision)
        doc.pdf_file.save("test.pdf", ContentFile(b"fake"), save=True)

        # Get the actual stored path
        pdf_path = tmp_path / "media" / doc.pdf_file.name

        actor = User.objects.create(username="admin")
        delete_project(project, actor)

        # File should be deleted
        assert not pdf_path.exists()

    def test_files_not_deleted_before_commit(self, db, tmp_path, settings, monkeypatch):
        """Files not deleted if transaction rolls back."""
        settings.MEDIA_ROOT = str(tmp_path / "media")

        from django.contrib.auth import get_user_model

        User = get_user_model()
        user = User.objects.create(username="project_owner")

        project = Project.objects.create(name="Test Project", created_by=user)

        doc = Document.objects.create(
            project=project,
            title="Doc",
            source=Document.SOURCE_RIS_IMPORT,
        )

        # Use save() to store the file
        doc.pdf_file.save("test.pdf", ContentFile(b"fake"), save=True)

        # Get the actual stored path
        pdf_path = tmp_path / "media" / doc.pdf_file.name

        def fail_on_delete(*args, **kwargs):
            raise Exception("Simulated failure on delete_project")

        def mock_create(*args, **kwargs):
            raise Exception("Simulated failure")

        monkeypatch.setattr(AuditEvent.objects, "create", mock_create)

        with pytest.raises(Exception):
            delete_project(project, Mock(username="admin"))

        # File should still exist
        assert pdf_path.exists()


@pytest.mark.django_db
def test_return_notes_take_the_latest_return_of_returned_work():
    from apps.projects.services import return_notes

    User = get_user_model()
    owner = User.objects.create_user("notes-owner", password="pw")
    reviewer = User.objects.create_user("notes-reviewer", password="pw")
    project = Project.objects.create(name="Notes", created_by=owner)
    returned, submitted = (
        Assignment.objects.create(
            project=project,
            document=Document.objects.create(
                project=project, source=Document.SOURCE_MANUAL, title=title
            ),
            annotator=owner,
            assigned_by=owner,
            status=status,
        )
        for title, status in (
            ("Returned", Assignment.STATUS_RETURNED),
            ("Submitted", Assignment.STATUS_SUBMITTED),
        )
    )
    for assignment, note in ((returned, "first"), (returned, ""), (submitted, "old")):
        AuditEvent.objects.create(
            actor=reviewer,
            action="assignment.return",
            target_type="Assignment",
            target_id=str(assignment.pk),
            diff={"note": note},
        )
    notes = return_notes([returned, submitted])
    assert list(notes) == [returned.pk]
    assert (
        notes[returned.pk]["note"] == ""
        and notes[returned.pk]["by"] == "notes-reviewer"
    )
    assert return_notes([submitted]) == {}


@pytest.mark.django_db
def test_delete_project_with_annotation_set_and_spans():
    """A project whose document has a converted text, a manual annotation set
    and a span on that text deletes cleanly; the text alone stays protected."""
    from django.db.models import RestrictedError

    from apps.annotation.models import AnnotationSet
    from apps.documents.models import DocumentText, TextSpan

    owner = get_user_model().objects.create_user("delete-owner")
    project = Project.objects.create(name="Annotated", created_by=owner)
    document = Document.objects.create(
        project=project, source=Document.SOURCE_MANUAL, title="Paper"
    )
    text = DocumentText.objects.create(
        document=document,
        conversion=DocumentText.ABSTRACT,
        status=DocumentText.STATUS_DONE,
        canonical_text="Alpha causes beta.",
    )
    assignment = Assignment.objects.create(
        project=project,
        document=document,
        annotator=owner,
        assigned_by=owner,
        status=Assignment.STATUS_IN_PROGRESS,
    )
    AnnotationSet.objects.create(
        assignment=assignment, document_text=text, warp_commit="0" * 40
    )
    TextSpan.objects.create(
        document=document, document_text=text, start_char=0, end_char=5
    )

    with pytest.raises(RestrictedError):
        text.delete()

    delete_project(project, owner)

    assert not Project.objects.filter(pk=project.pk).exists()
    assert not DocumentText.objects.filter(pk=text.pk).exists()
    assert not AnnotationSet.objects.filter(assignment_id=assignment.pk).exists()
