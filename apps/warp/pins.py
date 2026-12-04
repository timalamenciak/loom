"""Which WARP release each project annotates against.

A project pins one approved release (`Project.warp_commit`), chosen from the
registry's default when the project is made. Moving it to another approved
release is an owner's decision taken from an upgrade report; interstitial
papers stay on the release they were created against.
"""

from __future__ import annotations

import json

from django.db import transaction

from apps.audit.services import emit
from apps.warp.core import warp_snapshot


def registry() -> warp_snapshot.Registry | None:
    try:
        return warp_snapshot.load_registry()
    except warp_snapshot.SnapshotError:
        return None


def default_commit() -> str:
    """The registry's default release, or "" where there is none (a new
    install before `warp approve --default`)."""
    found = registry()
    return (found.default or "") if found else ""


def commit_for(project) -> str:
    """The project's release; the registry default while it has none."""
    return project.warp_commit or default_commit()


def snapshot_for(project) -> warp_snapshot.Snapshot:
    """The project's release, verified. Raises SnapshotError with the fix."""
    return warp_snapshot.load(commit=commit_for(project) or None)


def schema_for(project):
    from apps.warp.core import warp_adapter

    return warp_adapter.open_schema(snapshot_for(project))


def groups_of(commit: str) -> list[str]:
    """A release's predicate groups, from its snapshot's manifest (written at
    acquisition from the schema's own annotations) without loading the schema:
    settings pages must stay fast."""
    found = registry()
    if not found or not commit:
        return []
    try:
        manifest = json.loads(
            (found.snapshot_root / commit / "manifest.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return []
    return [g["group"] for g in manifest.get("groups") or [] if g.get("group")]


def groups_for(project) -> list[str]:
    return groups_of(commit_for(project))


def releases() -> list[dict]:
    """Approved releases, default first, each marked present or not."""
    found = registry()
    if not found:
        return []
    return [
        {
            "commit": commit,
            "tag": (found.entry(commit) or {}).get("tag"),
            "facts": (found.entry(commit) or {}).get("facts") or {},
            "default": commit == found.default,
            "acquired": (found.snapshot_root / commit).is_dir(),
        }
        for commit in found.commits
    ]


def upgrade_report(project, commit: str) -> dict:
    """What moving `project` to `commit` would change, for its owner to read.

    Raises SnapshotError when `commit` is not an approved, acquired release.
    """
    from apps.interstitial.models import InterstitialPaper

    found = warp_snapshot.load_registry()
    target = found.config(commit)  # refuses an unapproved commit
    if not target.snapshot_dir.is_dir():
        raise warp_snapshot.SnapshotError(
            f"WARP {commit[:12]} is approved but not acquired here.",
            [f"Run `python manage.py warp acquire --revision {commit}`."],
        )
    current = commit_for(project)
    old = (found.entry(current) or {}).get("facts") or {}
    new = target.expect
    groups = set(new.get("groups") or [])
    papers = InterstitialPaper.objects.filter(assignment__project=project)
    default_group = (project.interstitial_settings or {}).get("predicate_group")
    return {
        "from": current,
        "to": commit,
        "same": current == commit,
        "changes": warp_snapshot.facts_diff(old, new),
        "papers": papers.count(),
        "papers_on_other_releases": papers.exclude(warp_commit=commit).count(),
        "papers_losing_group": sorted(
            papers.exclude(predicate_group="")
            .exclude(predicate_group__in=groups)
            .values_list("predicate_group", flat=True)
            .distinct()
        ),
        "default_group_lost": bool(default_group) and default_group not in groups,
    }


@transaction.atomic
def upgrade_pin(project, commit: str, actor) -> dict:
    """Move the project to `commit`; returns the report it was moved on.

    New papers use the new release. Existing interstitial papers keep the
    release they were created against, so their fits stay reproducible. A
    default predicate group the new release lacks is cleared."""
    report = upgrade_report(project, commit)
    if report["same"]:
        return report
    project.warp_commit = commit
    fields = ["warp_commit", "updated_at"]
    if report["default_group_lost"]:
        settings = dict(project.interstitial_settings or {})
        settings.pop("predicate_group", None)
        project.interstitial_settings = settings
        fields.append("interstitial_settings")
    project.save(update_fields=fields)
    emit(actor, "project.warp.upgrade", "Project", project.pk, diff=report)
    return report
