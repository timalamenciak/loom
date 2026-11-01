"""Per-project persistence of terms picked from live sources.

When an annotator selects a live result — a Wikidata ``WD:Q*`` CURIE, or a
term from an ontology served remotely by TS4NFDI (``backend: ols|gateway`` in
ontologies.yaml) — this module get-or-creates a backing ``OntologyTerm`` row
before the graph save commits, so the CURIE is not left dangling and export
can fingerprint exactly what was picked (label and ontology version).

Validation strategy
-------------------
The frontend round-trips ``_term_label`` and ``_term_def`` hints via hidden
form inputs.  The server ALWAYS asks the source for the authoritative label
and description first (``wbgetentities`` for a Wikidata QID,
:func:`apps.ontology.terminology.lookup` for a TS4NFDI term), so a compromised
browser cannot inject an arbitrary label for a real term.  If the network call
fails, the server falls back to the frontend hint; if neither is available, the
OntologyTerm row is skipped silently and the CURIE is still stored in the node's
JSONB payload — annotation work must never block on a live source.

OntologyRelease provenance
--------------------------
Each project gets one ``OntologyRelease`` with ``source_kind="wikidata_adhoc"``
and ``prefix="WD"``, and one ``source_kind="remote_picks"`` release per
remotely served prefix.  Unlike bulk releases (immutable once loaded),
``source_sha256`` on a picks release is recomputed from the sorted
``(curie, label)`` set every time a new term is added.  This is expected: the
hash is a rolling fingerprint of accumulated picks, not a content-address for a
fixed snapshot.
"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from urllib.error import URLError

from django.db import IntegrityError, transaction

from . import terminology
from .models import OntologyRelease, OntologyTerm
from .wikidata_search import _TIMEOUT, _USER_AGENT, _WIKIDATA_API

# Spelling of the Wikidata prefix in Loom's local ontology index (OntologyTerm
# curie/prefix, autocomplete results). Matching is case-insensitive, so a
# schema-spelled ``wd:Q…`` value (CAMO 0.8.0 declares ``wd``) is recognised
# too; exports re-spell it via apps.schemas.schema_engine.normalize_curie.
WIKIDATA_PREFIX = "WD"


def wikidata_qid(value) -> str | None:
    """``Q<n>`` when *value* is a Wikidata item CURIE in any prefix case."""
    if not isinstance(value, str) or ":" not in value:
        return None
    prefix, _, local = value.partition(":")
    if prefix.lower() == WIKIDATA_PREFIX.lower() and local[:1] in ("Q", "q"):
        return "Q" + local[1:]
    return None


def index_curie(value: str) -> str:
    """*value* in the local index's spelling (``WD:Q…``) if it is a
    Wikidata CURIE, else unchanged."""
    qid = wikidata_qid(value)
    return f"{WIKIDATA_PREFIX}:{qid}" if qid else value


# ── Public API ────────────────────────────────────────────────────────────────


def resolve_picked_curies_in_data(project, data: dict, post) -> None:
    """Scan *data* (a ``BindingResult.data`` dict) for live-source CURIEs.

    Each ``WD:Q*`` CURIE goes to ``get_or_create_adhoc_wikidata_term`` and each
    CURIE whose prefix is served remotely to ``get_or_create_remote_term``,
    with the hint label/definition read from *post* (a Django ``QueryDict``).
    Nested dicts are traversed recursively; list items that are strings or
    dicts are handled too. Locally indexed CURIEs and free text are ignored.
    """
    from .loaders import entries_by_prefix

    _scan_dict(project, data, post, "", entries_by_prefix())


def get_or_create_remote_term(
    project,
    curie: str,
    entry: dict,
    *,
    hint_label: str = "",
    hint_definition: str = "",
) -> OntologyTerm | None:
    """Get or create the project's picked ``OntologyTerm`` for a remote CURIE.

    Same steps as :func:`get_or_create_adhoc_wikidata_term`, with
    :func:`terminology.lookup` as the authority. The ontology version the
    service reports is stored on the term. Returns ``None`` when neither the
    service nor the hint supplies a label (the save still proceeds).
    """
    with transaction.atomic():
        release = _get_or_create_picks_release(project, entry)
        existing = OntologyTerm.objects.filter(release=release, curie=curie).first()
        if existing:
            return existing

    # Network calls happen outside the transaction (see the Wikidata path).
    try:
        found = terminology.lookup(curie, entry, label=hint_label)
        version = terminology.ontology_version(entry)
    except terminology.TerminologyUnavailable:
        found, version = None, "unknown"

    label = (found or {}).get("label") or hint_label
    if not label:
        return None
    if found is None:
        version = "unverified"

    with transaction.atomic():
        release = _get_or_create_picks_release(project, entry)
        try:
            term, created = OntologyTerm.objects.get_or_create(
                release=release,
                curie=curie,
                defaults={
                    "prefix": entry["prefix"],
                    "label": label,
                    "synonyms": (found or {}).get("synonyms", []),
                    "synonym_labels": " ".join((found or {}).get("synonyms", [])),
                    "definition": (found or {}).get("definition") or hint_definition,
                    "iri": (found or {}).get("iri")
                    or terminology.iri_for(curie, entry),
                    "source_version": version,
                    "obsolete": False,
                },
            )
        except IntegrityError:
            term = OntologyTerm.objects.get(release=release, curie=curie)
            created = False
        if created:
            _update_release_hash(release)
        return term


def get_or_create_adhoc_wikidata_term(
    project,
    curie: str,
    *,
    hint_label: str = "",
    hint_definition: str = "",
) -> OntologyTerm | None:
    """Get or create an ``OntologyTerm`` row for a ``WD:Q*`` CURIE.

    Steps:
    1. If the term already exists in the project's adhoc release, return it
       immediately — no network call.
    2. Otherwise, call ``wbgetentities`` for the authoritative label/description.
    3. Fall back to *hint_label* / *hint_definition* if the network call fails.
    4. Create the term (and the release if this is the first pick for the project).
    5. Recompute ``source_sha256`` on the release.

    Returns the ``OntologyTerm``, or ``None`` if neither the network nor the
    hint could supply a label (the node save still proceeds without a backing row).
    """
    qid = wikidata_qid(curie)
    if qid is None:
        return None
    curie = index_curie(curie)

    # Fast path: term already exists — skip network call entirely.
    with transaction.atomic():
        release = _get_or_create_adhoc_release(project)
        existing = OntologyTerm.objects.filter(release=release, curie=curie).first()
        if existing:
            return existing

    # Authoritative label/def from Wikidata — done OUTSIDE the save transaction
    # so we do not hold a DB lock open during the network round-trip.
    auth_label, auth_definition = _wbgetentities(qid)

    label = auth_label or hint_label
    definition = auth_definition or hint_definition

    if not label:
        return None

    with transaction.atomic():
        release = _get_or_create_adhoc_release(project)
        try:
            term, created = OntologyTerm.objects.get_or_create(
                release=release,
                curie=curie,
                defaults={
                    "prefix": WIKIDATA_PREFIX,
                    "label": label,
                    "synonyms": [],
                    "synonym_labels": "",
                    "definition": definition,
                    "obsolete": False,
                },
            )
        except IntegrityError:
            # Concurrent insert race — re-fetch.
            term = OntologyTerm.objects.get(release=release, curie=curie)
            created = False

        if created:
            _update_release_hash(release)
        return term


# ── Internals ─────────────────────────────────────────────────────────────────


def _resolve_value(project, value, post, key: str, entries: dict) -> bool:
    """Persist *value* if it is a live-source CURIE; True when it was one."""
    if not isinstance(value, str):
        return False
    hint_label = post.get(f"{key}_term_label", "")
    hint_def = post.get(f"{key}_term_def", "")
    if wikidata_qid(value):
        get_or_create_adhoc_wikidata_term(
            project, value, hint_label=hint_label, hint_definition=hint_def
        )
        return True
    prefix, sep, _ = value.partition(":")
    entry = entries.get(prefix.upper()) if sep else None
    if terminology.is_remote(entry):
        get_or_create_remote_term(
            project, value, entry, hint_label=hint_label, hint_definition=hint_def
        )
        return True
    return False


def _scan_dict(project, data: dict, post, prefix: str, entries: dict) -> None:
    for key, value in data.items():
        full_key = f"{prefix}{key}" if prefix else key
        if _resolve_value(project, value, post, full_key, entries):
            continue
        if isinstance(value, dict):
            _scan_dict(project, value, post, f"{full_key}__", entries)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if _resolve_value(project, item, post, full_key, entries):
                    continue
                if isinstance(item, dict):
                    _scan_dict(project, item, post, f"{full_key}__{i}__", entries)


def _get_or_create_adhoc_release(project) -> OntologyRelease:
    """Return (finding or creating) the per-project adhoc WD release."""
    release, _ = OntologyRelease.objects.get_or_create(
        project=project,
        prefix=WIKIDATA_PREFIX,
        source_kind=OntologyRelease.SOURCE_KIND_WIKIDATA_ADHOC,
        defaults={
            "name": f"Wikidata ad hoc picks — {project.name}",
            "source_url": "https://www.wikidata.org/",
            "source_sha256": hashlib.sha256(b"").hexdigest(),
            "status": OntologyRelease.STATUS_READY,
        },
    )
    return release


def _get_or_create_picks_release(project, entry: dict) -> OntologyRelease:
    """Return (finding or creating) the project's picks release for *entry*."""
    release, _ = OntologyRelease.objects.get_or_create(
        project=project,
        prefix=entry["prefix"],
        source_kind=OntologyRelease.SOURCE_KIND_REMOTE_PICKS,
        defaults={
            "name": f"{entry['name']} picks — {project.name}",
            "source_url": terminology.service_name(entry),
            "source_sha256": hashlib.sha256(b"").hexdigest(),
            "status": OntologyRelease.STATUS_READY,
        },
    )
    return release


def picks_fingerprint(project) -> str:
    """SHA-256 over every term *project* has picked from live sources.

    Rows are ``curie, label, source_version`` sorted by prefix then CURIE, so
    the value is stable across re-exports and changes whenever a pick is
    added. Empty-string hash when nothing has been picked.
    """
    rows = (
        OntologyTerm.objects.filter(
            release__project=project,
            release__source_kind__in=OntologyRelease.PICK_KINDS,
        )
        .order_by("prefix", "curie")
        .values_list("curie", "label", "source_version")
    )
    manifest = "\n".join("\t".join(row) for row in rows)
    return hashlib.sha256(manifest.encode()).hexdigest()


def picked_terms(project, curies: list[str]) -> list[OntologyTerm]:
    """The project's persisted picks for *curies* (any live source)."""
    return list(
        OntologyTerm.objects.filter(
            release__project=project,
            release__source_kind__in=OntologyRelease.PICK_KINDS,
            curie__in=curies,
        )
    )


def _update_release_hash(release: OntologyRelease) -> None:
    """Recompute ``source_sha256`` and ``term_count`` from the current term set.

    Sorted by CURIE so the hash is deterministic regardless of insertion order.
    The hash changes with every new term addition — this is expected behaviour
    for an accumulating adhoc release (see module docstring).
    """
    rows = list(release.terms.order_by("curie").values_list("curie", "label"))
    manifest = "\n".join(f"{curie}\t{label}" for curie, label in rows)
    new_hash = hashlib.sha256(manifest.encode()).hexdigest()
    OntologyRelease.objects.filter(pk=release.pk).update(
        source_sha256=new_hash,
        term_count=len(rows),
    )


def _wbgetentities(qid: str) -> tuple[str, str]:
    """Return (label, description) for *qid* from wbgetentities, or ("", "").

    Uses the same User-Agent and timeout as ``wikidata_search`` so both modules
    present identically to Wikidata's rate-limiter.
    """
    params = urllib.parse.urlencode(
        {
            "action": "wbgetentities",
            "ids": qid,
            "props": "labels|descriptions",
            "languages": "en",
            "format": "json",
        }
    )
    req = urllib.request.Request(
        f"{_WIKIDATA_API}?{params}",
        headers={"User-Agent": _USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
    except (URLError, OSError, ValueError):
        return "", ""

    entity = data.get("entities", {}).get(qid, {})
    if entity.get("missing"):
        return "", ""

    label = entity.get("labels", {}).get("en", {}).get("value", "")
    description = entity.get("descriptions", {}).get("en", {}).get("value", "")
    return label, description
