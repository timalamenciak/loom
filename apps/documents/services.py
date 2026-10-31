"""Phase 3 document services: PDF text extraction, span management."""

import html as _html
import logging as _logging
import os as _os
from collections.abc import Iterable
from pathlib import Path as _Path

from django.conf import settings as _django_settings
from django.db import transaction

from .models import TextSpan

_logger = _logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------


def extract_text_from_pdf(document) -> bool:
    """Extract canonical text from document.pdf_file using pdfplumber.

    Populates document.canonical_text and document.page_map in-place (and saves).
    Returns True on success, False if the document has no PDF or extraction fails.
    """
    try:
        import pdfplumber
    except ImportError:
        return False

    if not document.pdf_file:
        return False

    pages_text: list[str] = []
    page_map: list[dict] = []
    char_offset = 0

    try:
        with pdfplumber.open(document.pdf_file.path) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                text = page.extract_text() or ""
                page_map.append(
                    {
                        "page": page_num,
                        "start_char": char_offset,
                        "end_char": char_offset + len(text),
                    }
                )
                pages_text.append(text)
                char_offset += len(text) + 1  # +1 for inter-page newline
    except Exception:
        return False

    document.canonical_text = "\n".join(pages_text)
    document.page_map = page_map
    document.save(update_fields=["canonical_text", "page_map"])
    return True


def pdf_text_needs_extraction(document) -> bool:
    """Return True when a PDF is attached but full-text extraction is not done."""
    if not document.pdf_file:
        return False
    if not document.canonical_text:
        return True
    if (
        document.abstract
        and document.canonical_text.strip() == document.abstract.strip()
    ):
        return not bool(document.page_map)
    return False


def set_abstract_as_canonical(document) -> bool:
    """Use the RIS abstract as canonical text for PDF-less records."""
    if not document.abstract:
        return False
    document.canonical_text = document.abstract
    document.page_map = []
    document.save(update_fields=["canonical_text", "page_map"])
    return True


def _extract_markdown_with_marker(pdf_path: str) -> str | None:
    """Convert a PDF to Markdown using marker-pdf (>=1.0).

    Respects MARKER_LLM_* settings for an optional OpenAI-compatible LLM boost
    (e.g. a local Qwen endpoint). Returns the Markdown string, or None when
    marker-pdf is not installed or conversion fails.

    LLM service env vars (OPENAI_BASE_URL, OPENAI_API_KEY) are set temporarily
    around the call and restored on exit so they don't leak to other threads.
    Marker 1.x passes these to its internal litellm-backed OpenAI service.
    """
    # DISABLED: Marker runs off-process on a separate GPU machine.
    # Use helper-scripts/marker_convert.py to produce .md sidecars, then run
    # python manage.py extract_markdown to ingest them.
    #
    # TO RE-ENABLE in-process Marker:
    #   1. Delete the "return None" line immediately below.
    #   2. Un-comment the MARKER_* settings block in loom/settings/base.py.
    #   3. Un-comment the pip install step in Dockerfile.
    return None

    # --- original in-process body (preserved for re-enable) ---
    try:
        from marker.config.parser import ConfigParser
        from marker.converters.pdf import PdfConverter
        from marker.models import create_model_dict
    except ImportError:
        _logger.warning(
            "MARKER_ENABLED=True but marker-pdf is not installed. "
            "Run: pip install 'loom[marker]'"
        )
        return None
    except Exception:
        _logger.exception("marker-pdf import failed unexpectedly (version mismatch?)")
        return None

    config: dict = {"force_ocr": False}
    env_overrides: dict[str, str] = {}

    if getattr(_django_settings, "MARKER_LLM_ENABLED", False) and getattr(
        _django_settings, "MARKER_LLM_BASE_URL", ""
    ):
        config["use_llm"] = True
        config["default_llm_service"] = "marker.services.openai.OpenAIService"
        env_overrides["OPENAI_BASE_URL"] = _django_settings.MARKER_LLM_BASE_URL
        env_overrides["OPENAI_API_KEY"] = _django_settings.MARKER_LLM_API_KEY or "nokey"
        if model := getattr(_django_settings, "MARKER_LLM_MODEL", ""):
            config["openai_model"] = model

    old_env = {k: _os.environ.get(k) for k in env_overrides}
    try:
        _os.environ.update(env_overrides)
        config_parser = ConfigParser(config)
        converter = PdfConverter(
            config=config_parser.generate_config_dict(),
            artifact_dict=create_model_dict(),
        )
        rendered = converter(pdf_path)
        return rendered.markdown
    except Exception:
        _logger.exception("marker-pdf conversion failed for %s", pdf_path)
        return None
    finally:
        for k, v in old_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v


def extract_markdown_from_pdf(document) -> bool:
    """Convert PDF to Markdown, saving to document.canonical_markdown.

    Checks for a .md sidecar alongside the PDF first (produced by
    helper-scripts/marker_convert.py on a separate machine). Falls back to
    pdfplumber for basic page-by-page text. Does NOT replace canonical_text.
    Returns True on success.
    """
    if not document.pdf_file:
        return False

    # Sidecar produced by helper-scripts/marker_convert.py: same stem, .md ext.
    sidecar = _Path(document.pdf_file.path).with_suffix(".md")
    if sidecar.exists():
        document.canonical_markdown = sidecar.read_text(encoding="utf-8")
        document.save(update_fields=["canonical_markdown"])
        return True

    # TO RE-ENABLE in-process Marker: un-comment the block below and follow
    # the instructions at the top of _extract_markdown_with_marker().
    #
    # if getattr(_django_settings, "MARKER_ENABLED", False):
    #     markdown = _extract_markdown_with_marker(document.pdf_file.path)
    #     if markdown is not None:
    #         document.canonical_markdown = markdown
    #         document.save(update_fields=["canonical_markdown"])
    #         return True
    #     _logger.warning(
    #         "Marker extraction returned nothing for document %s; falling back to pdfplumber.",
    #         document.pk,
    #     )

    # pdfplumber fallback
    try:
        import pdfplumber
    except ImportError:
        return False

    try:
        with pdfplumber.open(document.pdf_file.path) as pdf:
            sections = []
            for i, page in enumerate(pdf.pages, start=1):
                try:
                    text = page.extract_text(layout=True) or ""
                except TypeError:
                    text = page.extract_text() or ""
                text = text.strip()
                if text:
                    sections.append(f"## Page {i}\n\n{text}")
            document.canonical_markdown = "\n\n---\n\n".join(sections)
            document.save(update_fields=["canonical_markdown"])
            return True
    except Exception:
        return False


def ensure_canonical_text(document) -> bool:
    """Guarantee canonical_text is populated; return True if text is now available."""
    if pdf_text_needs_extraction(document) and extract_text_from_pdf(document):
        return True
    if document.canonical_text:
        return True
    return set_abstract_as_canonical(document)


# ---------------------------------------------------------------------------
# Span management
# ---------------------------------------------------------------------------


# Span text sources whose offsets index into a stored document text layer.
# A ``free_text`` excerpt has no position in the document at all.
ANCHORED_TEXT_SOURCES = ("canonical_text", "canonical_markdown")


def markdown_plain_text(raw_markdown: str) -> str:
    """Convert markdown to approximate plain text matching what the browser renders.

    This is the text layer ``canonical_markdown`` span offsets index into:
    text selected in the rendered markdown view is located in this string,
    not in the raw markdown (which carries ``**``/``##``/... markers).
    """
    import re as _re

    try:
        import html as _html_std

        import markdown as _md

        html_str = _md.markdown(raw_markdown, extensions=["tables", "fenced_code"])
        # Replace each tag with a space so word boundaries between adjacent block
        # elements (e.g. </h2><p>) are preserved in the resulting plain text.
        plain = _re.sub(r"<[^>]+>", " ", html_str)
        return _html_std.unescape(plain)
    except Exception:
        # Fallback: strip the most common inline markers without the markdown lib
        text = _re.sub(r"\*{1,3}(.*?)\*{1,3}", r"\1", raw_markdown, flags=_re.DOTALL)
        text = _re.sub(r"_{1,2}(.*?)_{1,2}", r"\1", text, flags=_re.DOTALL)
        text = _re.sub(r"^#+\s+", "", text, flags=_re.MULTILINE)
        return text


def span_text_layer(document, text_source: str) -> str | None:
    """The exact string a span's ``start_char``/``end_char`` index into for
    *text_source*, or None for a source with no position (``free_text``)."""
    if text_source == "canonical_text":
        return document.canonical_text or ""
    if text_source == "canonical_markdown":
        return markdown_plain_text(document.canonical_markdown or "")
    return None


def text_layer_sha256(layer: str) -> str:
    import hashlib

    return hashlib.sha256(layer.encode("utf-8")).hexdigest()


def span_matches_layer(span, layer: str | None) -> bool:
    """True when *span* is anchored and ``layer[start:end] == span.text``."""
    if layer is None:
        return False
    return (
        0 <= span.start_char < span.end_char <= len(layer)
        and layer[span.start_char : span.end_char] == span.text
    )


@transaction.atomic
def create_span(
    document,
    start_char: int,
    end_char: int,
    created_by=None,
    text_source: str = "canonical_text",
    text: str | None = None,
) -> TextSpan:
    """Create a TextSpan.

    An anchored span (``canonical_text`` / ``canonical_markdown``) must point
    at real text: its offsets must lie inside that source's text layer
    (:func:`span_text_layer`), and its text is that layer's ``[start:end]``
    slice — taken from the layer when *text* is omitted, and refused with
    ValueError when a passed *text* differs. That keeps every exported span
    reproducible (``layer[start:end] == text``). A ``free_text`` excerpt has
    no position: *text* is required and its offsets are placeholders that
    the exporter never emits.
    """
    if text_source in ANCHORED_TEXT_SOURCES:
        layer = span_text_layer(document, text_source) or ""
        if not (0 <= start_char < end_char <= len(layer)):
            raise ValueError(f"Span offsets must identify text within {text_source}.")
        snapped = layer[start_char:end_char]
        if text is not None and text != snapped:
            raise ValueError(
                f"Span text does not match {text_source} at "
                f"[{start_char}:{end_char}]."
            )
        text = snapped
    elif not text:
        raise ValueError("A free-text excerpt needs its text.")
    span = TextSpan.objects.create(
        document=document,
        start_char=start_char,
        end_char=end_char,
        text=text,
        text_source=text_source,
        created_by=created_by,
    )
    if created_by is not None:
        from apps.annotation.services import emit_audit

        emit_audit(
            created_by,
            "span.create",
            "TextSpan",
            span.pk,
            {
                "start_char": start_char,
                "end_char": end_char,
                "text_source": text_source,
            },
        )
    return span


@transaction.atomic
def update_span(span: TextSpan, text: str, actor) -> TextSpan:
    """Edit a span's snippet text through the audited service boundary.

    A free-text excerpt has no position in the document — its placeholder
    offsets (``0..len(text)``) are recomputed to match the new length. An
    anchored span's text *is* its layer's ``[start:end]`` slice (see
    :func:`create_span`), so an edit that would make them disagree is
    refused with ValueError rather than letting exported offsets stop
    pointing at the exported text.
    """
    if span.text_source in ANCHORED_TEXT_SOURCES:
        layer = span_text_layer(span.document, span.text_source)
        if layer is None or layer[span.start_char : span.end_char] != text:
            raise ValueError(
                "This excerpt is anchored to the document text, so its wording "
                "must match the document exactly. Delete it and re-select the "
                "passage, or add the corrected wording as a free-text excerpt."
            )
    else:
        span.end_char = span.start_char + len(text)
    span.text = text
    span.save(update_fields=["text", "start_char", "end_char"])
    from apps.annotation.services import emit_audit

    emit_audit(
        actor,
        "span.update",
        "TextSpan",
        span.pk,
        {"text_source": span.text_source},
    )
    return span


@transaction.atomic
def delete_span(span: TextSpan, actor) -> None:
    """Delete a span through the audited document service boundary."""
    from apps.annotation.services import emit_audit

    emit_audit(actor, "span.delete", "TextSpan", span.pk)
    span.delete()


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def render_highlighted_text(canonical_text: str, spans: Iterable[TextSpan]) -> str:
    """Return escaped HTML with valid, non-nested marks for span regions."""
    if not canonical_text:
        return ""

    valid_spans: list[tuple[int, int, TextSpan]] = []
    boundaries = {0, len(canonical_text)}
    for span in spans:
        s, e = span.start_char, span.end_char
        if s < 0 or e <= s or s > len(canonical_text):
            continue
        e = min(e, len(canonical_text))
        valid_spans.append((s, e, span))
        boundaries.update((s, e))

    parts: list[str] = []
    ordered = sorted(boundaries)
    for start, end in zip(ordered, ordered[1:]):
        if end <= start:
            continue
        text = _html.escape(canonical_text[start:end])
        active = [span for s, e, span in valid_spans if s < end and e > start]
        if not active:
            parts.append(text)
            continue
        primary = active[0]
        span_ids = ",".join(str(span.pk) for span in active)
        titles = " | ".join(span.text[:80] for span in active)
        parts.append(
            f'<mark class="span-highlight" data-span-pk="{primary.pk}"'
            f' data-span-pks="{_html.escape(span_ids, quote=True)}"'
            f' title="{_html.escape(titles, quote=True)}"'
            f' data-href="#span-{primary.pk}">{text}</mark>'
        )

    return "".join(parts)
