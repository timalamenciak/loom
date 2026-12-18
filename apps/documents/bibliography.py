"""A single PDF upload's bibliographic fields, filled in from Crossref.

An uploaded PDF starts with little more than its file name for a title. Once
its text is converted, the interstitial engine's bibliographic pass
(`source_lookup.bibliographic`, a framework-free library) finds the article's
DOI, or failing that its printed title, and asks Crossref what it is. The
fields Crossref established replace the document's own. A document imported
from RIS keeps the record it was imported with.
"""

from __future__ import annotations

import logging

from apps.audit.services import emit

from .text import media_dir

logger = logging.getLogger(__name__)

# The Document fields Crossref is authoritative for (source_lookup.BIBLIOGRAPHIC).
FIELDS = ("title", "authors", "year", "journal", "doi")
EDITABLE_FIELDS = ("title", "authors", "year", "journal", "doi", "pmid")


def look_up(document, markdown: str) -> dict:
    """The bibliographic pass over the document's converted text. Never raises:
    Crossref being unreachable leaves a warning, not a failed conversion. The
    answers are cached on disk beside the document's conversion."""
    from apps.interstitial.engine.extract_findings import split_sections
    from apps.interstitial.engine.pipeline import lookup_source

    return lookup_source(media_dir(document), markdown, split_sections(markdown))


def _value(field: str, value):
    if field == "authors":
        return (
            [str(name).strip() for name in value if str(name).strip()]
            if isinstance(value, list)
            else None
        )
    if field == "year":
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    if field == "doi":
        cleaned = str(value).strip().lower()[:512]
        return cleaned or None
    if field == "pmid":
        return str(value).strip()[:64]
    if field == "journal":
        return str(value).strip()[:512]
    return str(value).strip()


def _cited_doi(source: dict) -> bool:
    """The DOI found resolves to a different article: most likely one the paper
    cites, so nothing Crossref said about it describes this document."""
    from apps.interstitial.engine.source_lookup import title_agreement

    title = (source.get("provenance") or {}).get("title") or {}
    matched_on = (source.get("crossref") or {}).get("matched_on")
    said = title.get("article_said")
    found = (source.get("record") or {}).get("title")
    return bool(
        matched_on == "doi"
        and said
        and found
        and title_agreement(str(said), str(found)) < 0.5
    )


def apply(document, source: dict | None, actor=None) -> dict:
    """Write the fields Crossref established onto a PDF upload; return what
    changed, as {field: {"from": old, "to": new}}. Audited as
    `document.bibliography`; the actor defaults to the project's owner, since
    the worker acts for whoever uploaded the file."""
    from apps.projects.models import Document

    if document.source != Document.SOURCE_PDF_UPLOAD or not source:
        return {}
    if _cited_doi(source):
        return {}
    record = source.get("record") or {}
    provenance = source.get("provenance") or {}
    changes: dict = {}
    for field in FIELDS:
        if (provenance.get(field) or {}).get("source") != "crossref":
            continue
        if record.get(field) in (None, "", []):
            continue
        new = _value(field, record[field])
        old = getattr(document, field)
        if new is not None and new != old:
            changes[field] = {"from": old, "to": new}
    skipped = {}
    doi = (changes.get("doi") or {}).get("to")
    if doi:
        taken = (
            Document.objects.filter(project=document.project_id, doi=doi)
            .exclude(pk=document.pk)
            .first()
        )
        if taken:
            # The project already holds this article; the DOI stays unique.
            del changes["doi"]
            skipped["doi"] = {"value": doi, "held_by_document": taken.pk}
    if not changes:
        return {}
    for field, change in changes.items():
        setattr(document, field, change["to"])
    document.save(update_fields=[*changes, "updated_at"])
    emit(
        actor or document.project.created_by,
        "document.bibliography",
        "Document",
        document.pk,
        {
            "source": "crossref",
            "matched_on": (source.get("crossref") or {}).get("matched_on"),
            "lookup_version": source.get("version"),
            "changes": changes,
            **({"skipped": skipped} if skipped else {}),
        },
    )
    return changes


def fill_in(document, markdown: str, actor=None) -> dict:
    """Look the converted document up and apply what Crossref established.
    Only a PDF upload is looked up; any failure is logged, never raised."""
    from apps.projects.models import Document

    if document.source != Document.SOURCE_PDF_UPLOAD:
        return {}
    try:
        return apply(document, look_up(document, markdown), actor)
    except Exception:  # the worker must outlive any one document
        logger.exception("bibliographic lookup for document %s failed", document.pk)
        return {}


def update_document(
    document,
    fields: dict,
    *,
    actor,
    source: str = "human",
    matched_on: str | None = None,
) -> tuple[dict, dict]:
    """Update a Document's bibliographic fields from a human edit or Crossref
    DOI pull. Returns (changes, skipped); emits an audited `document.bibliography`
    event whenever at least one field changes."""
    from apps.projects.models import Document

    changes: dict = {}
    skipped: dict = {}
    for field in EDITABLE_FIELDS:
        if field not in fields:
            continue
        raw = fields[field]
        new: object
        if raw in (None, ""):
            new = (
                [] if field == "authors" else (None if field in ("year", "doi") else "")
            )
        else:
            new = _value(field, raw)
            if new is None and field not in ("year", "doi"):
                continue
        if field == "title" and not new:
            continue  # Document.title is required
        old = getattr(document, field)
        if new != old:
            changes[field] = {"from": old, "to": new}
    doi = (changes.get("doi") or {}).get("to")
    if doi:
        taken = (
            Document.objects.filter(project=document.project_id, doi=doi)
            .exclude(pk=document.pk)
            .first()
        )
        if taken:
            del changes["doi"]
            skipped["doi"] = {"value": doi, "held_by_document": taken.pk}
    if not changes:
        return {}, skipped
    for field, change in changes.items():
        setattr(document, field, change["to"])
    document.save(update_fields=[*changes, "updated_at"])
    emit(
        actor,
        "document.bibliography",
        "Document",
        document.pk,
        {
            "source": source,
            **({"matched_on": matched_on} if matched_on else {}),
            "changes": changes,
            **({"skipped": skipped} if skipped else {}),
        },
    )
    return changes, skipped


def lookup_doi_for_document(document, raw_doi: str, *, actor) -> dict:
    """Look up a user-supplied DOI in Crossref and apply established fields to
    `document`. Returns `{record, changes, skipped, warnings}`."""
    from apps.interstitial.engine import source_lookup

    result = source_lookup.lookup_by_doi(media_dir(document), raw_doi)
    record = result.get("record") or {}
    to_apply = {
        field: record[field]
        for field in FIELDS
        if record.get(field) not in (None, "", [])
    }
    changes, skipped = update_document(
        document,
        to_apply,
        actor=actor,
        source="crossref",
        matched_on=(result.get("crossref") or {}).get("matched_on"),
    )
    return {
        "record": record,
        "changes": changes,
        "skipped": skipped,
        "warnings": list(result.get("warnings") or []),
    }
