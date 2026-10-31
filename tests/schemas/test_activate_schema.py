"""activate_schema: a new CAMO version is for new projects; existing projects
keep theirs unless an admin explicitly includes them."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(db):
    from django.contrib.auth import get_user_model

    from apps.projects.models import Project
    from apps.schemas.models import SchemaVersion

    user = get_user_model().objects.create_user("owner", password="pw")
    old = SchemaVersion.objects.create(version="0.7.4", linkml_yaml="x", is_active=True)
    new = SchemaVersion.objects.create(version="0.8.0", linkml_yaml="y")
    follower = Project.objects.create(name="Follows system", created_by=user)
    pinned = Project.objects.create(
        name="Own schema", created_by=user, active_schema=new
    )
    return old, new, follower, pinned, user


def test_existing_projects_keep_their_schema(setup):
    from apps.annotation.views import get_schema_version
    from apps.projects.models import Project

    old, new, follower, pinned, user = setup
    out = StringIO()
    call_command("activate_schema", "0.8.0", stdout=out)

    follower.refresh_from_db()
    new.refresh_from_db()
    old.refresh_from_db()
    assert new.is_active and not old.is_active
    assert follower.active_schema == old
    assert get_schema_version(follower) == old
    fresh = Project.objects.create(name="New", created_by=user)
    assert get_schema_version(fresh) == new
    assert "Follows system" in out.getvalue()


def test_dry_run_changes_nothing(setup):
    old, new, follower, _pinned, _user = setup
    out = StringIO()
    call_command("activate_schema", "0.8.0", "--dry-run", stdout=out)
    follower.refresh_from_db()
    new.refresh_from_db()
    assert follower.active_schema is None and not new.is_active
    assert "Dry run" in out.getvalue()


def test_include_existing_projects(setup):
    old, new, follower, _pinned, _user = setup
    call_command(
        "activate_schema", "0.8.0", "--include-existing-projects", stdout=StringIO()
    )
    follower.refresh_from_db()
    assert follower.active_schema is None


def test_already_active_and_unknown(setup):
    out = StringIO()
    call_command("activate_schema", "0.7.4", stdout=out)
    assert "already active" in out.getvalue()
    with pytest.raises(CommandError, match="not loaded"):
        call_command("activate_schema", "9.9.9")
