"""Find and delete ontology cache rows that nothing references any more.

Since public ontologies moved to TS4NFDI, bulk releases of ENVO, PATO, GO, …
stay in the database only while some graph or project is pinned to a
snapshot containing them. This module identifies what can go:

* **Snapshots** that are not active and are pinned by no project and no graph
  (a pinned snapshot is a reproducibility record and is always kept).
* **Bulk releases** in no kept snapshot, except the newest ready release of
  each ontology still served locally (``compose_snapshot`` builds from it, so
  deleting it would force a re-download).
* **Update-check records** for ontologies that are now served remotely.

Picks releases (Wikidata / TS4NFDI terms annotators chose) belong to their
project and are never pruned here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Count, Q

from .loaders import ontology_entries
from .models import OntologyRelease, OntologySnapshot, OntologyTerm


@dataclass
class PrunePlan:
    snapshots: list[OntologySnapshot] = field(default_factory=list)
    releases: list[OntologyRelease] = field(default_factory=list)
    update_checks: list = field(default_factory=list)

    @property
    def term_count(self) -> int:
        snapshot_ids = [s.pk for s in self.snapshots]
        release_ids = [r.pk for r in self.releases]
        return OntologyTerm.objects.filter(
            Q(release_id__in=release_ids) | Q(snapshot_id__in=snapshot_ids)
        ).count()

    def __bool__(self) -> bool:
        return bool(self.snapshots or self.releases or self.update_checks)


def plan_prune() -> PrunePlan:
    from apps.schemas.models import UpdateCheckRecord

    snapshots = list(
        OntologySnapshot.objects.annotate(
            n_projects=Count("projects", distinct=True),
            n_graphs=Count("graphs", distinct=True),
        )
        .filter(is_active=False, n_projects=0, n_graphs=0)
        .order_by("pk")
    )
    dropped = {s.pk for s in snapshots}
    kept_snapshot_releases = set(
        OntologySnapshot.releases.through.objects.exclude(
            ontologysnapshot_id__in=dropped
        ).values_list("ontologyrelease_id", flat=True)
    )

    entries = ontology_entries()
    local_names = {e["name"] for e in entries if e.get("backend", "local") == "local"}
    newest_local = {
        OntologyRelease.objects.filter(name=name, status=OntologyRelease.STATUS_READY)
        .order_by("-loaded_at")
        .values_list("pk", flat=True)
        .first()
        for name in local_names
    } - {None}

    releases = list(
        OntologyRelease.objects.filter(source_kind=OntologyRelease.SOURCE_KIND_BULK)
        .exclude(pk__in=kept_snapshot_releases | newest_local)
        .order_by("name", "loaded_at")
    )

    remote_names = {e["name"] for e in entries} - local_names
    update_checks = list(
        UpdateCheckRecord.objects.filter(
            module_type=UpdateCheckRecord.MODULE_ONTOLOGY,
            module_name__in=remote_names,
        )
    )
    return PrunePlan(snapshots, releases, update_checks)


def apply_prune(plan: PrunePlan, actor) -> dict:
    """Delete everything in *plan* in one transaction; returns the counts."""
    from apps.audit.models import AuditEvent

    snapshot_ids = [s.pk for s in plan.snapshots]
    release_ids = [r.pk for r in plan.releases]
    with transaction.atomic():
        terms = plan.term_count
        # OntologyTerm.release is PROTECT, so terms go first.
        OntologyTerm.objects.filter(release_id__in=release_ids).delete()
        OntologySnapshot.objects.filter(pk__in=snapshot_ids).delete()
        OntologyRelease.objects.filter(pk__in=release_ids).delete()
        for record in plan.update_checks:
            record.delete()
        summary = {
            "snapshot_ids": snapshot_ids,
            "releases": [
                {"id": r.pk, "name": r.name, "sha256": r.source_sha256}
                for r in plan.releases
            ],
            "update_checks": [r.module_name for r in plan.update_checks],
            "term_count": terms,
        }
        AuditEvent.objects.create(
            actor=actor,
            action="ontology.cache.prune",
            target_type="OntologyRelease",
            diff=summary,
        )
    return summary
