"""A manual WARP annotation of an abstract-only paper, on the pinned release.

Tests that need the release skip, with the command that fixes it, when this
workstation has not acquired it.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from apps.projects.models import Assignment, Document, Project, ProjectMembership

ABSTRACT = (
    "Nitrogen addition increased grass biomass in temperate grasslands. "
    "Grazing reduced shrub cover."
)


@pytest.fixture(autouse=True)
def _workstation_paths_out_of_the_way(monkeypatch):
    for name in ("WARP_CHECKOUT", "WARP_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def warp_release():
    from apps.warp.core import warp_snapshot

    try:
        return warp_snapshot.load()
    except warp_snapshot.SnapshotError as exc:
        pytest.skip(
            f"WARP snapshot unavailable ({exc}); run `python manage.py warp acquire`"
        )


@pytest.fixture
def people(db):
    User = get_user_model()
    return {
        name: User.objects.create_user(name, password="pw", first_name=name.title())
        for name in ("owner", "annie", "bert", "rita", "outsider")
    }


@pytest.fixture
def project(people, warp_release):
    project = Project.objects.create(name="Grassland", created_by=people["owner"])
    for name, role in (
        ("owner", ProjectMembership.ROLE_ADMIN),
        ("annie", ProjectMembership.ROLE_ANNOTATOR),
        ("bert", ProjectMembership.ROLE_ANNOTATOR),
        ("rita", ProjectMembership.ROLE_REVIEWER),
    ):
        ProjectMembership.objects.create(project=project, user=people[name], role=role)
    return project


@pytest.fixture
def document(project):
    return Document.objects.create(
        project=project,
        source=Document.SOURCE_RIS_IMPORT,
        title="Nitrogen and grazing in grasslands",
        doi="10.9999/grass",
        year=2021,
        authors=["Ada Author", "Bo Builder"],
        abstract=ABSTRACT,
    )


def assign(project, document, people, name):
    return Assignment.objects.create(
        project=project,
        document=document,
        annotator=people[name],
        assigned_by=people["owner"],
    )


@pytest.fixture
def assignment(project, document, people):
    return assign(project, document, people, "annie")


@pytest.fixture
def aset(assignment, people):
    from apps.annotation import services

    return services.open_set(assignment, people["annie"])


def span(aset, user, phrase):
    from apps.documents.services import create_span

    text = aset.document_text.canonical_text
    start = text.index(phrase)
    return create_span(
        aset.assignment.document,
        start,
        start + len(phrase),
        created_by=user,
        document_text=aset.document_text,
    )
