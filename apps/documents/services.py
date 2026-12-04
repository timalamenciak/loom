"""Document services: span management and rendering. A document's text is
apps/documents/text.py's."""

import html as _html
from collections.abc import Iterable

from django.db import transaction

from apps.audit.services import emit

from .models import DocumentText, TextSpan

# ---------------------------------------------------------------------------
# Span management
# ---------------------------------------------------------------------------


@transaction.atomic
def create_span(
    document,
    start_char: int,
    end_char: int,
    created_by=None,
    text_source: str = "canonical_text",
    text: str | None = None,
    document_text: DocumentText | None = None,
) -> TextSpan:
    """Create a TextSpan. A canonical-text span indexes `document_text` (the
    document's converted text) and takes its snippet from it; a free-text
    excerpt carries its own `text` and no position."""
    if text_source == "canonical_text":
        if document_text is None or document_text.document_id != document.pk:
            raise ValueError("A span needs the document's converted text.")
        canonical = document_text.canonical_text
        if not (0 <= start_char < end_char <= len(canonical)):
            raise ValueError("Span offsets must identify text within the document.")
        text = canonical[start_char:end_char]
    elif text_source == "free_text":
        document_text = None
        if not text:
            raise ValueError("A free-text excerpt needs its text.")
    else:
        raise ValueError(f"Unknown text source {text_source!r}.")
    span = TextSpan.objects.create(
        document=document,
        document_text=document_text,
        start_char=start_char,
        end_char=end_char,
        text=text,
        text_source=text_source,
        created_by=created_by,
    )
    if created_by is not None:
        emit(
            created_by,
            "span.create",
            "TextSpan",
            span.pk,
            {
                "start_char": start_char,
                "end_char": end_char,
                "text_source": text_source,
                "document_text": document_text.pk if document_text else None,
            },
        )
    return span


@transaction.atomic
def update_span(span: TextSpan, text: str, actor) -> TextSpan:
    """Edit a span's snippet text through the audited service boundary.

    A free-text excerpt has no position in the document — its dummy offsets
    (``0..len(text)``) are recomputed to match the new length. A span anchored
    to canonical text keeps ``start_char``/``end_char`` fixed so the in-text
    highlight doesn't move; that only stays consistent if the edit preserves
    the highlighted length, so a length-changing edit is rejected rather than
    silently letting offsets and text drift apart (offsets are exported
    verbatim as the span's position — see WARP's ``TextSpan`` slots).
    """
    if span.text_source == "free_text":
        span.end_char = span.start_char + len(text)
    elif len(text) != span.end_char - span.start_char:
        raise ValueError(
            "Edited text must be the same length as the original highlight "
            f"({span.end_char - span.start_char} characters)."
        )
    span.text = text
    span.save(update_fields=["text", "start_char", "end_char"])
    emit(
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
    emit(actor, "span.delete", "TextSpan", span.pk)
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
