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


def look_up(document, markdown: str) -> dict:
    """The bibliographic pass over the document's converted text. Never raises:
    Crossref being unreachable leaves a warning, not a failed conversion. The
    answers are cached on disk beside the document's conversion."""
    from apps.interstitial.engine.extract_findings import split_sections
    from apps.interstitial.engine.pipeline import lookup_source

    return lookup_source(media_dir(document), markdown, split_sections(markdown))


def _value(field: str, value):
    if field == "authors":
        return [str(name) for name in value] if isinstance(value, list) else None
    if field == "year":
        return value if isinstance(value, int) else None
    if field == "doi":
        return str(value).lower()[:512]
    if field == "journal":
        return str(value)[:512]
    return str(value)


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
