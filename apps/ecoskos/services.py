"""Importing ecoskos releases: the only writes to the ecoskos tables.

`plan_import` reads a release and compares it with what is stored, without
writing; `import_release` applies a plan in one transaction and audits it.
Concepts are upserted by IRI and never deleted. Loom never mints ecoskos IRIs.
"""

from __future__ import annotations

import hashlib
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction

from apps.audit.services import emit

from . import contract
from .models import PrototypeConcept, VocabRelease

MAX_BYTES = 50 * 1024 * 1024
FETCH_TIMEOUT = 60
# Concept columns that hold loom.json fields under the same name.
FIELDS = tuple(name for name in contract.CONCEPT_FIELDS if name != "id")


class ReleaseError(ValueError):
    """The release cannot be imported; the message says why."""


def read_source(source: str) -> bytes:
    """The bytes at a path or an http(s) URL, at most MAX_BYTES."""
    if source.startswith(("http://", "https://")):
        request = urllib.request.Request(source, headers={"User-Agent": "loom"})
        try:
            # Only http(s), checked above: urlopen would also open file:// URLs.
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
                raw = response.read(MAX_BYTES + 1)
        except OSError as exc:
            raise ReleaseError(f"could not fetch {source}: {exc}") from exc
    else:
        path = Path(source)
        if not path.is_file():
            raise ReleaseError(f"no file at {source}")
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ReleaseError(f"{source} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return raw


def active_release() -> VocabRelease | None:
    """The release Loom grounds against: settings.ECOSKOS_VERSION if it names
    one, else the one marked active."""
    pinned = getattr(settings, "ECOSKOS_VERSION", "")
    if pinned:
        return VocabRelease.objects.filter(version=pinned).first()
    return VocabRelease.objects.filter(is_active=True).first()


@dataclass
class Plan:
    release: contract.Release
    source: str
    sha256: str
    # The stored release of the same version: a re-import of the same file.
    existing: VocabRelease | None
    new: list[dict[str, Any]] = field(default_factory=list)
    changed: list[tuple[PrototypeConcept, dict[str, Any], list[str]]] = field(
        default_factory=list
    )
    unchanged: list[PrototypeConcept] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        def became(name: str, value: Any) -> list[str]:
            return [
                old.curie
                for old, new, _ in self.changed
                if getattr(old, name) != value and new[name] == value
            ]

        return {
            "version": self.release.version,
            "sha256": self.sha256,
            "reimport": self.existing is not None,
            "concepts": len(self.release.concepts),
            "new": [(c["id"], c["status"]) for c in self.new],
            "status_changed": [
                (old.curie, old.status, new["status"])
                for old, new, _ in self.changed
                if old.status != new["status"]
            ],
            "newly_deprecated": sorted(
                set(became("deprecated", True)) | set(became("status", "deprecated"))
            ),
            "newly_accepted": became("status", "accepted"),
            "updated": [(old.curie, fields) for old, _, fields in self.changed],
            "unchanged": len(self.unchanged),
        }


def plan_import(source: str) -> Plan:
    """Read and check a release, and compare it with what is stored. No writes."""
    raw = read_source(source)
    sha256 = hashlib.sha256(raw).hexdigest()
    release = contract.parse(raw)
    existing = VocabRelease.objects.filter(version=release.version).first()
    if existing is not None and existing.sha256 != sha256:
        raise ReleaseError(
            f"ecoskos {release.version} was already imported with SHA-256 "
            f"{existing.sha256}; this file ({sha256}) differs. A changed release "
            "needs a new version."
        )
    newest = max(
        VocabRelease.objects.values_list("version", flat=True),
        key=contract.version_key,
        default=None,
    )
    if (
        existing is None
        and newest is not None
        and contract.version_key(release.version) < contract.version_key(newest)
    ):
        raise ReleaseError(
            f"ecoskos {release.version} is older than {newest}, already imported."
        )
    stored = {concept.iri: concept for concept in PrototypeConcept.objects.all()}
    incoming = {concept["iri"] for concept in release.concepts}
    missing = sorted(stored[iri].curie for iri in set(stored) - incoming)
    if missing:
        raise ReleaseError(
            f"ecoskos {release.version} lacks {len(missing)} concept(s) imported "
            f"before, and concepts are never deleted: {', '.join(missing)}"
        )
    plan = Plan(release, source, sha256, existing)
    for concept in release.concepts:
        old = stored.get(concept["iri"])
        if old is None:
            plan.new.append(concept)
            continue
        differs = [name for name in FIELDS if _stored(old, name) != concept[name]]
        if differs:
            plan.changed.append((old, concept, differs))
        else:
            plan.unchanged.append(old)
    return plan


def _stored(concept: PrototypeConcept, name: str) -> Any:
    value = getattr(concept, name)
    return value.isoformat() if name in ("created", "modified") and value else value


def check_activation(version: str) -> None:
    pinned = getattr(settings, "ECOSKOS_VERSION", "")
    if pinned and pinned != version:
        raise ReleaseError(
            f"settings.ECOSKOS_VERSION pins {pinned}; activating {version} would "
            "disagree with it. Change the setting instead."
        )


@transaction.atomic
def import_release(plan: Plan, *, by, activate: bool = False) -> VocabRelease:
    """Apply a plan: one release row, concepts upserted by IRI, one audit event."""
    release = plan.release
    if activate:
        check_activation(release.version)
    if plan.existing is not None:
        stored = plan.existing
    else:
        stored = VocabRelease.objects.create(
            version=release.version,
            scheme=release.scheme,
            generated=release.generated,
            source=plan.source,
            sha256=plan.sha256,
            concept_count=len(release.concepts),
            imported_by=by,
        )
    for concept in plan.new:
        PrototypeConcept.objects.create(
            curie=concept["id"],
            first_seen_in=stored,
            last_seen_in=stored,
            **{name: concept[name] for name in FIELDS},
        )
    # Written with update(), so the plan's rows keep the values it compared.
    for old, concept, fields in plan.changed:
        PrototypeConcept.objects.filter(pk=old.pk).update(
            last_seen_in=stored, **{name: concept[name] for name in fields}
        )
    PrototypeConcept.objects.filter(
        pk__in=[concept.pk for concept in plan.unchanged]
    ).update(last_seen_in=stored)
    if activate and not stored.is_active:
        VocabRelease.objects.filter(is_active=True).update(is_active=False)
        stored.is_active = True
        stored.save(update_fields=["is_active"])
    summary = plan.summary()
    # The audit records what changed, the file's SHA-256 and where it came from.
    emit(
        by,
        "ecoskos.import",
        "VocabRelease",
        stored.pk,
        {"source": plan.source, "activated": activate, **summary},
    )
    return stored
