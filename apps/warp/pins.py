"""Which WARP release each project annotates against.

A project pins one approved release (`Project.warp_commit`), chosen from the
registry's default when the project is made. Moving it to another approved
release is an owner's decision taken from an upgrade report. Manual
annotations still open for editing move with the project when everything in
them binds against the new release; submitted ones, and interstitial papers,
stay on the release they were made on.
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


def behind_default(project) -> dict | None:
    """Info about the default release when `project` is pinned to an older one
    and the default release is acquired locally; None otherwise."""
    found = registry()
    if not found or not found.default:
        return None
    current = commit_for(project)
    if not current or current == found.default:
        return None
    if not (found.snapshot_root / found.default).is_dir():
        return None
    current_facts = (found.entry(current) or {}).get("facts") or {}
    default_facts = (found.entry(found.default) or {}).get("facts") or {}
    return {
        "current": current,
        "current_version": current_facts.get("schema_version") or "",
        "current_groups": list(current_facts.get("groups") or []),
        "default": found.default,
        "default_version": default_facts.get("schema_version") or "",
        "default_groups": list(default_facts.get("groups") or []),
    }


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
    from apps.interstitial.services import paper_can_move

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
    papers = InterstitialPaper.objects.filter(
        assignment__project=project
    ).select_related("assignment")
    other_papers = [p for p in papers if p.warp_commit != commit]
    moving_papers = [p for p in other_papers if paper_can_move(p)]
    default_group = (project.interstitial_settings or {}).get("predicate_group")
    return {
        "from": current,
        "to": commit,
        "same": current == commit,
        "changes": warp_snapshot.facts_diff(old, new),
        "papers": papers.count(),
        "papers_on_other_releases": len(other_papers),
        "papers_moving": len(moving_papers),
        "papers_staying": len(other_papers) - len(moving_papers),
        "papers_losing_group": sorted(
            papers.exclude(predicate_group="")
            .exclude(predicate_group__in=groups)
            .values_list("predicate_group", flat=True)
            .distinct()
        ),
        "default_group_lost": bool(default_group) and default_group not in groups,
        **_manual_report(project, commit),
    }


def _manual_report(project, commit: str) -> dict:
    """Which manual annotations move: those still open for editing whose
    nodes, records and statements all bind against `commit`."""
    from apps.annotation import services as manual
    from apps.annotation.models import AnnotationSet
    from apps.projects.policies import EDITABLE_ASSIGNMENT_STATUSES
    from apps.warp.core import warp_adapter

    sets = (
        AnnotationSet.objects.filter(assignment__project=project)
        .exclude(warp_commit=commit)
        .select_related("assignment__document", "assignment__annotator")
        .order_by("pk")
    )
    moving: list[dict] = []
    staying: list[dict] = []
    schema = None
    for aset in sets:
        assignment = aset.assignment
        entry = {
            "set": aset.pk,
            "assignment": assignment.pk,
            "document": assignment.document.title,
            "annotator": assignment.annotator.username,
            "problems": [],
        }
        if assignment.status not in EDITABLE_ASSIGNMENT_STATUSES:
            entry["problems"] = [
                f"{assignment.get_status_display().lower()} work stays"
            ]
            staying.append(entry)
            continue
        if schema is None:
            schema = warp_adapter.open_schema(warp_snapshot.load(commit=commit))
        entry["problems"] = manual.rebinding_problems(aset, schema)
        (staying if entry["problems"] else moving).append(entry)
    return {"manual_moving": moving, "manual_staying": staying}


@transaction.atomic
def upgrade_pin(project, commit: str, actor) -> dict:
    """Move the project to `commit`; returns the report it was moved on.

    New papers and annotations use the new release. Open manual annotations
    that bind against it move with the project and are checked again;
    submitted ones and existing interstitial papers keep the release they were
    made on, so their reviews and fits stay reproducible. A default predicate
    group the new release lacks is cleared."""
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
    if report["manual_moving"]:
        from apps.annotation import services as manual
        from apps.annotation.models import AnnotationSet

        for aset in AnnotationSet.objects.filter(
            pk__in=[entry["set"] for entry in report["manual_moving"]]
        ):
            manual.move_release(aset, commit, actor)
    if report["papers_moving"]:
        from apps.interstitial.models import InterstitialPaper
        from apps.interstitial.services import move_paper_release, paper_can_move

        for item in (
            InterstitialPaper.objects.filter(assignment__project=project)
            .exclude(warp_commit=commit)
            .select_related("assignment")
        ):
            if paper_can_move(item):
                move_paper_release(item, commit, actor)
    emit(actor, "project.warp.upgrade", "Project", project.pk, diff=report)
    return report
