"""Per-project WARP releases: the pin, the upgrade report and page, the checks
that keep pins approved, and the cap on persistent WARP workers."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.warp import checks, pins

OLD, NEW = "a" * 40, "b" * 40
OLD_GROUPS = ["causal", "cost", "criteria"]
NEW_GROUPS = ["causal", "criteria", "pollination"]


def facts(version, groups):
    return {"schema_version": version, "groups": groups, "rule_versions": {}}


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """Two approved releases, OLD the default, both acquired (manifests only)."""
    for commit, version, groups in (
        (OLD, "0.7.0", OLD_GROUPS),
        (NEW, "0.8.0", NEW_GROUPS),
    ):
        root = tmp_path / "snapshots" / commit
        root.mkdir(parents=True)
        (root / "manifest.json").write_text(
            json.dumps({"commit": commit, "groups": [{"group": g} for g in groups]})
        )
    registry = {
        "format": "warp-registry/1",
        "repository": "https://example.invalid/warp",
        "default": OLD,
        "snapshot_root": "snapshots",
        "approved": [
            {"commit": OLD, "tag": "v0.7", "facts": facts("0.7.0", OLD_GROUPS)},
            {"commit": NEW, "tag": "v0.8", "facts": facts("0.8.0", NEW_GROUPS)},
        ],
    }
    (tmp_path / "registry.yaml").write_text(yaml.safe_dump(registry))
    monkeypatch.setenv("WARP_CONFIG_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def owner(django_user_model):
    return django_user_model.objects.create_user("owner", password="pw")


@pytest.fixture
def project(config_dir, owner):
    from apps.projects.models import Project

    return Project.objects.create(
        name="Pinned",
        created_by=owner,
        interstitial_settings={"predicate_group": "cost"},
    )


def paper(project, owner, group, commit):
    from apps.interstitial.models import InterstitialPaper
    from apps.projects.models import Assignment, Document

    document = Document.objects.create(project=project, source="manual", title=group)
    assignment = Assignment.objects.create(
        project=project,
        document=document,
        annotator=owner,
        assigned_by=owner,
        workflow="interstitial",
    )
    return InterstitialPaper.objects.create(
        identifier=f"{assignment.pk:032x}",
        assignment=assignment,
        predicate_group=group,
        warp_commit=commit,
    )


@pytest.mark.django_db
def test_a_new_project_pins_the_default_release(project):
    assert project.warp_commit == OLD
    assert pins.groups_for(project) == OLD_GROUPS
    assert [r["commit"] for r in pins.releases()] == [OLD, NEW]


@pytest.mark.django_db
def test_upgrade_report_names_what_moves_and_what_stays(project, owner):
    paper(project, owner, "cost", OLD)
    paper(project, owner, "causal", OLD)
    report = pins.upgrade_report(project, NEW)
    assert report["changes"] == [
        "schema_version: 0.7.0 -> 0.8.0",
        "group added: pollination",
        "group removed: cost",
    ]
    assert report["papers"] == 2 and report["papers_on_other_releases"] == 2
    assert report["papers_losing_group"] == ["cost"]
    assert report["default_group_lost"]


@pytest.mark.django_db
def test_upgrade_moves_the_project_not_its_papers(project, owner):
    old_paper = paper(project, owner, "cost", OLD)
    pins.upgrade_pin(project, NEW, owner)
    project.refresh_from_db()
    old_paper.refresh_from_db()
    assert project.warp_commit == NEW
    assert "predicate_group" not in project.interstitial_settings
    assert old_paper.warp_commit == OLD
    event = AuditEvent.objects.get(action="project.warp.upgrade")
    assert event.diff["from"] == OLD and event.diff["to"] == NEW


@pytest.mark.django_db
def test_upgrade_moves_untouched_interstitial_papers_and_keeps_started_ones(
    project, owner, monkeypatch
):
    from types import SimpleNamespace

    from apps.interstitial import services as interstitial_services
    from apps.interstitial.engine import review_state

    untouched = paper(project, owner, "cost", OLD)
    untouched.state = review_state.new_state(
        untouched.identifier,
        "a.pdf",
        schema={"kind": "warp", "dependency": {"commit": OLD}},
        models={"extract": "m", "annotate": "m", "judge": "none"},
        conversion="docling+font",
    )
    untouched.state["busy"] = False
    untouched.state["predicate_group"] = "cost"
    untouched.save(update_fields=["state"])

    started = paper(project, owner, "causal", OLD)
    started.state = review_state.new_state(
        started.identifier,
        "b.pdf",
        schema={"kind": "warp", "dependency": {"commit": OLD}},
        models={"extract": "m", "annotate": "m", "judge": "none"},
        conversion="docling+font",
    )
    started.state["busy"] = False
    started.state["predicate_group"] = "causal"
    started.state["extraction"] = {"model": {"model": "m"}}
    started.save(update_fields=["state"])

    fake_warp = SimpleNamespace(
        provenance=lambda: {"commit": NEW, "schema_version": "0.8.0"},
        schema=SimpleNamespace(groups=[SimpleNamespace(name=g) for g in NEW_GROUPS]),
    )
    monkeypatch.setattr(
        interstitial_services,
        "warp_release",
        lambda commit: fake_warp if commit == NEW else None,
    )
    fake_service = interstitial_services.build_service(
        config={
            "models": {
                "m": {"model": "m", "backend": "ollama", "base_url": "http://x"}
            },
            "defaults": {"extract": "m", "annotate": "m", "judge": "none"},
        },
        warp=fake_warp,
        warp_for=lambda commit: fake_warp if commit == NEW else None,
        engine=SimpleNamespace(),
    )
    interstitial_services.set_service(fake_service)
    try:
        report = pins.upgrade_report(project, NEW)
        assert report["papers_moving"] == 1
        assert report["papers_staying"] == 1
        pins.upgrade_pin(project, NEW, owner)
    finally:
        interstitial_services.set_service(None)

    untouched.refresh_from_db()
    started.refresh_from_db()
    assert untouched.warp_commit == NEW
    assert untouched.predicate_group == ""
    assert untouched.state["schema"]["dependency"]["commit"] == NEW
    assert started.warp_commit == OLD
    assert started.predicate_group == "causal"


@pytest.mark.django_db
def test_behind_default_flags_older_project_pin(project, config_dir):
    assert pins.behind_default(project) is None
    project.warp_commit = NEW
    project.save(update_fields=["warp_commit"])
    info = pins.behind_default(project)
    assert info is not None
    assert info["current"] == NEW
    assert info["default"] == OLD


@pytest.mark.django_db
def test_upgrade_refuses_an_unapproved_release(project, owner):
    from apps.warp.core.warp_snapshot import SnapshotError

    with pytest.raises(SnapshotError, match="not approved"):
        pins.upgrade_pin(project, "c" * 40, owner)
    project.refresh_from_db()
    assert project.warp_commit == OLD


@pytest.mark.django_db
def test_owner_reviews_and_confirms_an_upgrade(client, project, owner):
    url = reverse("project-warp-settings", args=[project.pk])
    client.force_login(owner)
    page = client.get(url, {"to": NEW})
    assert page.status_code == 200
    assert b"group removed: cost" in page.content
    response = client.post(url, {"commit": NEW})
    assert response.status_code == 302
    project.refresh_from_db()
    assert project.warp_commit == NEW


@pytest.mark.django_db
def test_only_the_owner_may_move_the_release(client, project, django_user_model):
    from apps.projects.models import ProjectMembership

    admin = django_user_model.objects.create_user("other-admin")
    ProjectMembership.objects.create(project=project, user=admin, role="admin")
    client.force_login(admin)
    url = reverse("project-warp-settings", args=[project.pk])
    assert client.post(url, {"commit": NEW}).status_code == 403


@pytest.mark.django_db
def test_checks_flag_a_pin_the_registry_does_not_approve(project, config_dir):
    assert checks.check_project_pins(databases=["default"]) == []
    project.warp_commit = "c" * 40
    project.save(update_fields=["warp_commit"])
    found = checks.check_project_pins(databases=["default"])
    assert [problem.id for problem in found] == ["warp.E002"]


def test_checks_warn_when_the_default_is_not_acquired(config_dir):
    assert checks.check_registry() == []
    (config_dir / "snapshots" / OLD / "manifest.json").unlink()
    (config_dir / "snapshots" / OLD).rmdir()
    assert [problem.id for problem in checks.check_registry()] == ["warp.W002"]


def test_workers_are_capped_least_recently_used_first(tmp_path, monkeypatch):
    from apps.warp.core.worker import warp_worker

    monkeypatch.setattr(warp_worker, "MAX_WORKERS", 2)
    monkeypatch.setattr(warp_worker, "_WORKERS", type(warp_worker._WORKERS)())
    closed = []
    monkeypatch.setattr(
        warp_worker.WorkerClient, "close", lambda self: closed.append(self.root.name)
    )
    for name in ("one", "two", "one", "three"):
        (tmp_path / name).mkdir(exist_ok=True)
        warp_worker.worker_for(tmp_path / name)
    assert [Path(p).name for p in warp_worker._WORKERS] == ["one", "three"]
    for _ in range(100):  # eviction closes off the calling thread
        if closed:
            break
        time.sleep(0.01)
    assert closed == ["two"]
