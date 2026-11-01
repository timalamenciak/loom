from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.models import AuditEvent

from . import terminology
from .loaders import (
    list_ontology_names,
    load_ontology_release,
    ontology_config,
    ontology_entries,
)
from .models import (
    OntologyLoadItem,
    OntologyLoadRequest,
    OntologyRelease,
    OntologySnapshot,
)


def _ready_release(name: str):
    return (
        OntologyRelease.objects.filter(name=name, status=OntologyRelease.STATUS_READY)
        .order_by("-loaded_at")
        .first()
    )


def _remote_entry(name: str) -> dict | None:
    entry = ontology_config(name)
    return entry if terminology.is_remote(entry) else None


def _satisfied(name: str) -> bool:
    """A remote (TS4NFDI) ontology needs no load; a local one a ready release."""
    return _remote_entry(name) is not None or _ready_release(name) is not None


def _remote_version(entry: dict) -> str:
    try:
        return terminology.ontology_version(entry)
    except terminology.TerminologyUnavailable:
        return "unknown"


def compose_snapshot(names: list[str]) -> OntologySnapshot:
    """The snapshot for *names*: local releases plus remote version pins.

    A local ontology contributes its release (``PREFIX:<sha256>``); a remote
    one the version its TS4NFDI service reports now
    (``PREFIX:remote:<service>:<version>``). The manifest digest
    content-addresses both, so a remote version change yields a new snapshot.
    """
    names = sorted(set(names))
    remote = {name: _remote_entry(name) for name in names}
    local_names = [name for name in names if remote[name] is None]
    releases = [_ready_release(name) for name in local_names]
    if any(release is None for release in releases):
        missing = [
            name for name, release in zip(local_names, releases) if release is None
        ]
        raise ValueError("Ontologies are not loaded: " + ", ".join(missing))

    source_versions = {
        release.prefix: {
            "name": release.name,
            "url": release.source_url,
            "sha256": release.source_sha256,
            "term_count": release.term_count,
            "loaded_at": release.loaded_at.isoformat(),
        }
        for release in releases
    }
    lines = [f"{release.prefix}:{release.source_sha256}" for release in releases]
    for name in names:
        entry = remote[name]
        if entry is None:
            continue
        version = _remote_version(entry)
        service = terminology.service_name(entry)
        source_versions[entry["prefix"]] = {
            "name": name,
            "backend": entry["backend"],
            "service": service,
            "remote_id": entry.get("ols_id") or entry.get("database") or name,
            "version": version,
        }
        lines.append(f"{entry['prefix']}:remote:{service}:{version}")

    # Local lines first in name order — the pre-TS4NFDI manifest, so existing
    # local-only snapshots keep their digest.
    digest = hashlib.sha256("\n".join(lines).encode()).hexdigest()
    existing = OntologySnapshot.objects.filter(manifest_sha256=digest).first()
    if existing:
        return existing

    snapshot = OntologySnapshot.objects.create(
        name="project-" + ("-".join(names) or "empty"),
        source_versions=source_versions,
        manifest_sha256=digest,
    )
    snapshot.releases.set(releases)
    return snapshot


def request_project_ontologies(project, actor, names: list[str]):
    valid = set(list_ontology_names())
    names = sorted(set(names))
    unknown = set(names) - valid
    if unknown:
        raise ValueError("Unknown ontologies: " + ", ".join(sorted(unknown)))

    superseded = project.ontology_load_requests.filter(
        status=OntologyLoadRequest.STATUS_PENDING
    )
    superseded_ids = list(superseded.values_list("pk", flat=True))
    superseded.update(
        status=OntologyLoadRequest.STATUS_FAILED, error="Superseded by newer settings"
    )
    OntologyLoadItem.objects.filter(
        request_id__in=superseded_ids,
        status=OntologyLoadItem.STATUS_PENDING,
    ).update(
        status=OntologyLoadItem.STATUS_FAILED, error="Superseded by newer settings"
    )
    request = OntologyLoadRequest.objects.create(
        project=project,
        requested_by=actor,
        ontology_names=names,
    )
    prefixes = {entry["name"]: entry["prefix"] for entry in ontology_entries()}
    OntologyLoadItem.objects.bulk_create(
        [
            OntologyLoadItem(
                request=request,
                name=name,
                prefix=prefixes.get(name, name),
            )
            for name in names
        ]
    )
    if all(_satisfied(name) for name in names):
        process_load_request(request, allow_download=False)
        request.refresh_from_db()
    return request


def register_discovered_prefixes(project, actor, unresolved: list[dict]) -> list[dict]:
    """Register each schema prefix TS4NFDI serves as an ``ols`` source.

    *unresolved* is :func:`~apps.schemas.ontology_inference.infer_ontologies`'
    ``unresolved`` list. Prefixes are probed concurrently; ones no OLS service
    serves (project-local namespaces such as ``camo``) or that can't be
    reached stay unresolved for manual registration. Returns the registered
    ``{name, prefix, service, version}`` items; the caller adds the names to
    the project.
    """
    from .models import AdHocOntologySource

    if not unresolved:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(unresolved))) as pool:
        found = list(
            pool.map(
                lambda item: terminology.discover(
                    item["schema_prefix"], item.get("namespace", "")
                ),
                unresolved,
            )
        )
    registered = []
    for item, hit in zip(unresolved, found):
        taken = (
            AdHocOntologySource.objects.filter(
                Q(name=hit["ols_id"]) | Q(prefix__iexact=item["schema_prefix"])
            )
            if hit
            else None
        )
        if not hit or taken.exists():
            continue
        source = AdHocOntologySource.objects.create(
            prefix=item["schema_prefix"],
            name=hit["ols_id"],
            backend=terminology.BACKEND_OLS,
            ols_id=hit["ols_id"],
            service=hit["service"],
            iri_prefix=item.get("namespace", ""),
            description=hit["title"][:500],
            created_by=actor,
        )
        AuditEvent.objects.create(
            actor=actor,
            action="ontology.source.auto_registered",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "prefix": source.prefix,
                "name": source.name,
                "backend": source.backend,
                "service": source.service,
                "iri_prefix": source.iri_prefix,
                "version": hit["version"],
                "reasons": item["reasons"],
            },
        )
        registered.append(
            {
                "name": source.name,
                "prefix": source.prefix,
                "service": source.service,
                "version": hit["version"],
            }
        )
    return registered


def include_schema_ontologies(project, actor) -> list[dict]:
    """On project creation: add the active schema's ontologies to *project*.

    With ``auto_infer_ontologies`` on, registry entries the schema names are
    added and unresolved prefixes TS4NFDI serves are registered
    (:func:`register_discovered_prefixes`). When that changes the project's
    ontologies, a load request rebuilds its snapshot. Returns the newly
    registered sources.
    """
    from apps.schemas.ontology_inference import infer_ontologies

    if not (project.auto_infer_ontologies and project.active_schema):
        return []
    inferred = infer_ontologies(project.active_schema)
    discovered = register_discovered_prefixes(project, actor, inferred["unresolved"])
    names = set(project.ontology_names or [])
    names.update(item["name"] for item in inferred["matched"] + discovered)
    if names != set(project.ontology_names or []):
        project.ontology_names = sorted(names)
        project.save(update_fields=["ontology_names", "updated_at"])
        request_project_ontologies(project, actor, project.ontology_names)
    return discovered


def sync_ready_project_ontology_snapshots(names: list[str] | None = None) -> int:
    """Refresh project snapshots now satisfiable from ready ontology releases.

    Manual cache loads (``manage.py load_ontology``) create reusable releases but
    do not go through Project Settings. Projects still need their current
    snapshot rebuilt from those releases before autocomplete can see the newly
    loaded prefixes. Graphs remain pinned until a human explicitly upgrades
    them from the annotation page.
    """

    from apps.projects.models import Project

    changed_names = set(names or [])
    updated = 0
    projects = Project.objects.exclude(ontology_names=[]).select_related("created_by")
    for project in projects:
        project_names = sorted(set(project.ontology_names or []))
        if not project_names:
            continue
        if changed_names and not changed_names.intersection(project_names):
            continue
        try:
            snapshot = compose_snapshot(project_names)
        except ValueError:
            continue
        if project.ontology_snapshot_id == snapshot.pk:
            continue
        old_snapshot_id = project.ontology_snapshot_id
        project.ontology_snapshot = snapshot
        project.save(update_fields=["ontology_snapshot", "updated_at"])
        AuditEvent.objects.create(
            actor=project.created_by,
            action="project.ontology_snapshot.sync",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "old_snapshot_id": old_snapshot_id,
                "new_snapshot_id": snapshot.pk,
                "ontology_names": project_names,
            },
        )
        updated += 1
    return updated


def refresh_projects_for_ready_ontologies(names: list[str]) -> tuple[int, int]:
    """Retry satisfied project load requests, then sync matching projects."""

    if not names:
        return 0, 0

    changed_names = set(names)
    retried = 0
    requests = OntologyLoadRequest.objects.filter(
        status__in=[
            OntologyLoadRequest.STATUS_PENDING,
            OntologyLoadRequest.STATUS_FAILED,
        ]
    ).select_related("project", "requested_by")
    for request in requests:
        request_names = set(request.ontology_names or [])
        if changed_names and not changed_names.intersection(request_names):
            continue
        if not request_names or not all(_satisfied(name) for name in request_names):
            continue
        before = request.status
        process_load_request(request, allow_download=False)
        request.refresh_from_db()
        if (
            before != request.status
            or request.status == OntologyLoadRequest.STATUS_COMPLETE
        ):
            retried += 1

    synced = sync_ready_project_ontology_snapshots(list(changed_names))
    return retried, synced


def process_load_request(request, *, allow_download: bool = True):
    with transaction.atomic():
        request = (
            OntologyLoadRequest.objects.select_for_update()
            .select_related("project", "requested_by")
            .get(pk=request.pk)
        )
        if request.status not in {
            OntologyLoadRequest.STATUS_PENDING,
            OntologyLoadRequest.STATUS_FAILED,
        }:
            return request
        request.status = OntologyLoadRequest.STATUS_RUNNING
        request.error = ""
        request.started_at = timezone.now()
        request.save(update_fields=["status", "error", "started_at"])

        prefixes = {entry["name"]: entry["prefix"] for entry in ontology_entries()}
        for name in request.ontology_names:
            OntologyLoadItem.objects.get_or_create(
                request=request,
                name=name,
                defaults={"prefix": prefixes.get(name, name)},
            )

    active_item = None
    try:
        for name in request.ontology_names:
            active_item = request.items.get(name=name)
            active_item.status = OntologyLoadItem.STATUS_RUNNING
            active_item.error = ""
            active_item.started_at = timezone.now()
            active_item.finished_at = None
            active_item.save(
                update_fields=["status", "error", "started_at", "finished_at"]
            )

            if _remote_entry(name) is not None:
                # Served by TS4NFDI: nothing to download or index.
                active_item.status = OntologyLoadItem.STATUS_COMPLETE
                active_item.finished_at = timezone.now()
                active_item.save(update_fields=["status", "finished_at"])
                active_item = None
                continue
            release = _ready_release(name)
            if not release:
                if not allow_download:
                    raise ValueError(f"Ontology '{name}' has not been loaded yet")
                release, _count = load_ontology_release(name)
            active_item.status = OntologyLoadItem.STATUS_COMPLETE
            active_item.term_count = release.term_count
            active_item.finished_at = timezone.now()
            active_item.save(update_fields=["status", "term_count", "finished_at"])
            active_item = None
        snapshot = compose_snapshot(request.ontology_names)
        with transaction.atomic():
            project = (
                type(request.project)
                .objects.select_for_update()
                .get(pk=request.project_id)
            )
            old_snapshot_id = project.ontology_snapshot_id
            project.ontology_snapshot = snapshot
            project.save(update_fields=["ontology_snapshot", "updated_at"])
            request.status = OntologyLoadRequest.STATUS_COMPLETE
            request.finished_at = timezone.now()
            request.save(update_fields=["status", "finished_at"])
            AuditEvent.objects.create(
                actor=request.requested_by,
                action="project.ontologies.loaded",
                target_type="Project",
                target_id=str(project.pk),
                diff={
                    "old_snapshot_id": old_snapshot_id,
                    "new_snapshot_id": snapshot.pk,
                    "ontology_names": request.ontology_names,
                },
            )
    except Exception as exc:
        finished_at = timezone.now()
        if active_item is not None:
            active_item.status = OntologyLoadItem.STATUS_FAILED
            active_item.error = str(exc)
            active_item.finished_at = finished_at
            active_item.save(update_fields=["status", "error", "finished_at"])
        request.items.filter(status=OntologyLoadItem.STATUS_PENDING).update(
            status=OntologyLoadItem.STATUS_FAILED,
            error="Not attempted because another ontology failed to load.",
            finished_at=finished_at,
        )
        request.status = OntologyLoadRequest.STATUS_FAILED
        request.error = str(exc)
        request.finished_at = finished_at
        request.save(update_fields=["status", "error", "finished_at"])
    return request


def project_ontology_status(project) -> list[dict]:
    """Return display-ready status rows for the project's selected ontologies."""

    entries = {entry["name"]: entry for entry in ontology_entries()}
    snapshot_releases = {}
    if project.ontology_snapshot_id:
        snapshot_releases = {
            release.name: release
            for release in project.ontology_snapshot.releases.all()
        }

    latest = project.ontology_load_requests.prefetch_related("items").first()
    latest_items = {item.name: item for item in latest.items.all()} if latest else {}
    rows = []
    for name in project.ontology_names or []:
        entry = entries.get(name, {"name": name, "prefix": name, "description": ""})
        release = snapshot_releases.get(name)
        item = latest_items.get(name)
        if item is not None and item.status in {
            item.STATUS_PENDING,
            item.STATUS_RUNNING,
        }:
            status = item.status
            term_count = release.term_count if release else item.term_count
            error = item.error
        elif release is not None:
            status = "complete"
            term_count = release.term_count
            error = (
                f"Latest reload failed: {item.error}"
                if item and item.status == item.STATUS_FAILED
                else ""
            )
        elif item is not None:
            status = item.status
            term_count = item.term_count
            error = item.error
        else:
            status = "pending"
            term_count = 0
            error = "Waiting for an ontology load request."
        remote = None
        if terminology.is_remote(entry):
            pinned = {}
            if project.ontology_snapshot_id:
                pinned = project.ontology_snapshot.source_versions.get(
                    entry["prefix"], {}
                )
            remote = {
                "service": terminology.service_name(entry),
                "version": pinned.get("version", ""),
            }
        rows.append(
            {
                "name": name,
                "prefix": entry.get("prefix", name),
                "description": entry.get("description", ""),
                "status": status,
                "term_count": term_count,
                "error": error,
                "remote": remote,
            }
        )
    return rows
