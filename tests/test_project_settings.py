import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.projects.models import Assignment, Document, Project, ProjectMembership

User = get_user_model()


@pytest.fixture
def owner(db):
    return User.objects.create_user("project-owner", password="password")


@pytest.fixture
def configured_project(owner):
    project = Project.objects.create(name="Settings Test", created_by=owner)
    ProjectMembership.objects.create(project=project, user=owner, role="admin")
    return project


def test_owner_can_update_project_settings(client, owner, configured_project):
    client.force_login(owner)
    response = client.post(
        reverse("project-settings", args=[configured_project.pk]),
        {"name": "Renamed project", "description": "Updated", "workflow": "manual"},
    )
    assert response.status_code == 302
    configured_project.refresh_from_db()
    assert configured_project.name == "Renamed project"
    assert AuditEvent.objects.filter(
        action="project.settings.update", target_id=str(configured_project.pk)
    ).exists()


@pytest.mark.django_db
def test_project_admin_who_is_not_owner_cannot_open_settings(
    client, configured_project
):
    admin = User.objects.create_user("other-admin", password="password")
    ProjectMembership.objects.create(
        project=configured_project, user=admin, role="admin"
    )
    client.force_login(admin)
    response = client.get(reverse("project-settings", args=[configured_project.pk]))
    assert response.status_code == 403


@pytest.mark.django_db
def test_owner_can_delete_populated_project(client, owner, configured_project):
    document = Document.objects.create(
        project=configured_project,
        source=Document.SOURCE_MANUAL,
        title="Deletion paper",
    )
    Assignment.objects.create(
        project=configured_project,
        document=document,
        annotator=owner,
        assigned_by=owner,
    )
    project_pk = configured_project.pk

    client.force_login(owner)
    response = client.post(
        reverse("project-delete", args=[project_pk]),
        {"confirmation": configured_project.name},
    )
    assert response.status_code == 302
    assert not Project.objects.filter(pk=project_pk).exists()
    assert AuditEvent.objects.filter(
        action="project.delete", target_id=str(project_pk)
    ).exists()


@pytest.mark.django_db
def test_delete_requires_exact_project_name(client, owner, configured_project):
    client.force_login(owner)
    response = client.post(
        reverse("project-delete", args=[configured_project.pk]),
        {"confirmation": "wrong"},
    )
    assert response.status_code == 200
    assert Project.objects.filter(pk=configured_project.pk).exists()
