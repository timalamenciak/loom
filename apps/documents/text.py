"""A document's canonical text: requested on upload, converted by the worker.

One docling conversion per (document, heading mode), shared: the manual
workflow's spans and the interstitial workflow's passages index the same
characters (`corpus_text.canonicalize` of docling's markdown, as the
interstitial corpus has always measured them). The conversion itself is the
interstitial engine's (`extract_findings.convert_pdf`), a framework-free
library this module calls; nothing here depends on the interstitial app.
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import DocumentText

logger = logging.getLogger(__name__)


def default_conversion() -> str:
    from apps.interstitial.engine.pipeline import DEFAULT_CONVERSION

    return DEFAULT_CONVERSION


def conversions() -> dict[str, str]:
    from apps.interstitial.engine.pipeline import CONVERSIONS

    return CONVERSIONS


def media_dir(document) -> Path:
    return Path(settings.MEDIA_ROOT) / "documents" / str(document.pk)


def canonical(markdown: str) -> tuple[str, str]:
    """(canonical text, its sha256), as the interstitial corpus measures them."""
    from apps.interstitial.engine import corpus_text

    text = corpus_text.canonicalize(markdown)
    return text, corpus_text.text_sha256(text)


def request(
    document, conversion: str | None = None, actor=None, *, retry_failed: bool = True
) -> DocumentText | None:
    """The document's text in `conversion`, queued if it needs converting.

    With no PDF the text is the abstract, made now; with neither there is no
    text. A failed conversion asked for again is queued again."""
    if not document.pdf_file:
        if not document.abstract:
            return None
        # Made once: spans index it, so a later call never rewrites it.
        text, sha256 = canonical(document.abstract)
        made, _ = DocumentText.objects.get_or_create(
            document=document,
            conversion=DocumentText.ABSTRACT,
            defaults={
                "status": DocumentText.STATUS_DONE,
                "canonical_text": text,
                "markdown": document.abstract,
                "sha256": sha256,
                "extractor_version": "abstract",
                "error": "",
            },
        )
        return made
    conversion = conversion or default_conversion()
    if conversion not in conversions():
        raise ValueError(f"unknown conversion {conversion!r}")
    made, created = DocumentText.objects.get_or_create(
        document=document,
        conversion=conversion,
        defaults={"requested_by": actor},
    )
    if not created and retry_failed and made.status == DocumentText.STATUS_FAILED:
        made.status, made.error = DocumentText.STATUS_PENDING, ""
        made.save(update_fields=["status", "error"])
    return made


def request_on_commit(document, actor=None) -> None:
    """Queue the default conversion once the upload's transaction commits."""
    transaction.on_commit(lambda: request(document, actor=actor))


def current(document, conversion: str | None = None) -> DocumentText | None:
    """The text a new annotation of `document` uses: its PDF's conversion in
    `conversion` (the default), else its abstract. None while it is not ready
    or when there is none."""
    wanted = (
        conversion or default_conversion()
        if document.pdf_file
        else DocumentText.ABSTRACT
    )
    return document.texts.filter(
        conversion=wanted, status=DocumentText.STATUS_DONE
    ).first()


def state(document, conversion: str | None = None) -> DocumentText | None:
    """The row for the text `current` would give, whatever its status."""
    wanted = (
        conversion or default_conversion()
        if document.pdf_file
        else DocumentText.ABSTRACT
    )
    return document.texts.filter(conversion=wanted).first()


def record(document, conversion: str, markdown: str, version: str = "") -> DocumentText:
    """A conversion made elsewhere (an interstitial paper's), kept as the
    document's text in that mode unless it already has one."""
    text, sha256 = canonical(markdown)
    made, created = DocumentText.objects.get_or_create(
        document=document,
        conversion=conversion,
        defaults={
            "status": DocumentText.STATUS_DONE,
            "canonical_text": text,
            "markdown": markdown,
            "sha256": sha256,
            "extractor_version": version,
            "finished_at": timezone.now(),
        },
    )
    if not created and not made.ready:
        made.status, made.error = DocumentText.STATUS_DONE, ""
        made.canonical_text, made.markdown, made.sha256 = text, markdown, sha256
        made.extractor_version, made.finished_at = version, timezone.now()
        made.save()
    return made


# ── worker side ──────────────────────────────────────────────────────────────


def recover_interrupted() -> int:
    return DocumentText.objects.filter(status=DocumentText.STATUS_RUNNING).update(
        status=DocumentText.STATUS_FAILED,
        error="Interrupted by a worker restart.",
        finished_at=timezone.now(),
    )


def claim() -> DocumentText | None:
    with transaction.atomic():
        text = (
            DocumentText.objects.select_for_update(skip_locked=True)
            .filter(status=DocumentText.STATUS_PENDING)
            .order_by("created_at")
            .first()
        )
        if text is None:
            return None
        text.status, text.started_at = DocumentText.STATUS_RUNNING, timezone.now()
        text.save(update_fields=["status", "started_at"])
        return text


def convert(text: DocumentText) -> DocumentText:
    """Convert one pending text to the end. Never raises: a failure is saved."""
    from apps.interstitial.engine import corpus
    from apps.interstitial.engine.extract_findings import conversion_path, convert_pdf

    document = text.document
    try:
        if not document.pdf_file:
            raise ValueError("the document has no PDF")
        directory = media_dir(document)
        directory.mkdir(parents=True, exist_ok=True)
        cache = conversion_path(directory / "article.docling.md", text.conversion)
        with document.pdf_file.open("rb") as source:
            pdf = directory / "article.pdf"
            pdf.write_bytes(source.read())
        markdown = convert_pdf(pdf, cache, heading_levels=text.conversion)
        canonical_text, sha256 = canonical(markdown)
        text.canonical_text, text.markdown, text.sha256 = (
            canonical_text,
            markdown,
            sha256,
        )
        text.extractor_version = f"docling {corpus.docling_version() or 'unknown'}"
        text.status, text.error = DocumentText.STATUS_DONE, ""
    except Exception as exc:  # the worker must outlive any one document
        logger.exception("converting document %s failed", document.pk)
        text.status, text.error = DocumentText.STATUS_FAILED, str(exc)[:2000]
    text.finished_at = timezone.now()
    text.save()
    if text.ready:
        from . import bibliography

        bibliography.fill_in(document, text.markdown, text.requested_by)
    return text
