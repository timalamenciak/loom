"""Phase 0 smoke tests: app boots and auth works."""

from unittest.mock import patch

import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_login_page(client):
    response = client.get(reverse("login"))
    assert response.status_code == 200
    assert b"Loom" in response.content


@pytest.mark.django_db
def test_unauthenticated_root_redirects_to_login(client):
    response = client.get("/")
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


@pytest.mark.django_db
def test_authenticated_home(client, superuser):
    client.force_login(superuser)
    response = client.get(reverse("home"))
    assert response.status_code == 200
    assert b"Loom" in response.content


@pytest.mark.django_db
def test_admin_accessible_to_superuser(client, superuser):
    client.force_login(superuser)
    response = client.get("/admin/")
    assert response.status_code == 200


@pytest.mark.django_db
def test_admin_blocked_for_anonymous(client):
    response = client.get("/admin/")
    assert response.status_code == 302


@pytest.mark.django_db
def test_custom_user_model():
    from django.contrib.auth import get_user_model

    User = get_user_model()
    assert User.__module__ == "apps.accounts.models"


def test_package_exposes_semantic_version():
    import re

    from loom import __version__

    assert re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", __version__)


def test_liveness_probe_is_public(client):
    response = client.get(reverse("health-live"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response["Cache-Control"] == "no-store"


@pytest.mark.django_db
def test_readiness_probe_checks_database(client):
    response = client.get(reverse("health-ready"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_probe_reports_database_failure(client):
    with patch("loom.health.connection.cursor", side_effect=RuntimeError("offline")):
        response = client.get(reverse("health-ready"))

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.django_db
def test_help_pages_describe_warp_annotation(client, superuser):
    client.force_login(superuser)
    index = client.get(reverse("docs-index"))
    guide = client.get(reverse("docs-annotating-first-paper"))
    assert index.status_code == 200 and guide.status_code == 200
    assert b"Statement status" in index.content
    assert b"WARP statements" in guide.content
    interstitial = client.get(reverse("docs-interstitial-sentences"))
    assert interstitial.status_code == 200
    assert b"Accept annotation" in interstitial.content
    assert reverse("docs-interstitial-sentences").encode() in index.content


@pytest.mark.django_db
def test_help_page_on_missing_terms(client, superuser):
    client.force_login(superuser)
    page = client.get(reverse("docs-finding-terms"))
    assert page.status_code == 200
    assert b"Flag it and move on" in page.content and b"Prototype term" in page.content
    assert (
        reverse("docs-finding-terms").encode()
        in client.get(reverse("docs-index")).content
    )
