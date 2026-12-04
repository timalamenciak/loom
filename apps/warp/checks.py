"""System checks: the registry is readable, its default release is acquired,
and every project pins an approved release."""

from django.core.checks import Error, Tags, Warning, register
from django.db import DatabaseError

from apps.warp.core import warp_snapshot

ACQUIRE = "Run `python manage.py warp acquire --revision {commit}`."


@register()
def check_registry(app_configs=None, **kwargs):
    try:
        registry = warp_snapshot.load_registry()
    except warp_snapshot.SnapshotError as exc:
        return [Error(str(exc), id="warp.E001")]
    if not registry.default:
        return [
            Warning(
                "No default WARP release: new projects pin nothing and the "
                "interstitial workflow refuses new papers.",
                hint="Acquire a release, then `python manage.py warp approve "
                "<commit> --default`.",
                id="warp.W001",
            )
        ]
    if not (registry.snapshot_root / registry.default).is_dir():
        return [
            Warning(
                f"The default WARP release {registry.default[:12]} is not acquired.",
                hint=ACQUIRE.format(commit=registry.default),
                id="warp.W002",
            )
        ]
    return []


@register(Tags.database)
def check_project_pins(app_configs=None, databases=None, **kwargs):
    if not databases:
        return []
    from apps.projects.models import Project

    try:
        registry = warp_snapshot.load_registry()
        pinned = set(
            Project.objects.exclude(warp_commit="").values_list(
                "warp_commit", flat=True
            )
        )
    except (warp_snapshot.SnapshotError, DatabaseError):
        return []  # reported by check_registry, or no tables yet
    problems = []
    for commit in sorted(pinned):
        if registry.entry(commit) is None:
            problems.append(
                Error(
                    f"Projects pin WARP {commit[:12]}, which the registry does not approve.",
                    hint=f"Approve it (`python manage.py warp approve {commit}`) or "
                    "move those projects to an approved release.",
                    id="warp.E002",
                )
            )
        elif not (registry.snapshot_root / commit).is_dir():
            problems.append(
                Warning(
                    f"Projects pin WARP {commit[:12]}, which is not acquired here.",
                    hint=ACQUIRE.format(commit=commit),
                    id="warp.W003",
                )
            )
    return problems
