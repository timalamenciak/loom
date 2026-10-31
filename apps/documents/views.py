"""Document reader and span management views."""

import re
import unicodedata

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import (
    FileResponse,
    Http404,
    HttpResponseBadRequest,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin

from apps.annotation.policies import (
    assignment_is_editable,
    require_editable_assignment,
)
from apps.projects.models import Document, ProjectMembership

from .models import TextSpan
from .services import (
    create_span,
    delete_span,
    ensure_canonical_text,
    markdown_plain_text,
    render_highlighted_text,
    update_span,
)


def _user_spans(document, user):
    return (
        TextSpan.objects.filter(document=document, created_by=user)
        .prefetch_related("nodes", "edges")
        .order_by("start_char", "created_at")
    )


def _spans_partial_response(request, document, spans):
    """Re-render the surface that issued a span create/update/delete request."""
    if request.GET.get("surface") == "excerpt-bin":
        return render(
            request,
            "annotation/partials/excerpt_bin.html",
            {"spans": spans, "document": document, "can_edit_spans": True},
        )
    return render(
        request,
        "documents/partials/span_list.html",
        {"spans": spans, "document": document, "can_edit_spans": True},
    )


def _require_member(request, document):
    """Raise PermissionDenied if the user is not a member of the document's project."""
    if request.user.is_superuser:
        return
    if not ProjectMembership.objects.filter(
        project=document.project, user=request.user
    ).exists():
        raise PermissionDenied


class DocumentReaderView(LoginRequiredMixin, View):
    """Canonical-text pane + PDF.js viewer; span selection and creation."""

    template_name = "documents/reader.html"

    def get(self, request, doc_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        _require_member(request, document)
        ensure_canonical_text(document)

        assignment = document.assignments.filter(annotator=request.user).first()
        can_edit_spans = bool(assignment and assignment_is_editable(assignment))
        spans = (
            TextSpan.objects.filter(document=document, created_by=request.user)
            .prefetch_related("nodes", "edges")
            .order_by("start_char", "created_at")
        )
        text_spans = spans.filter(text_source="canonical_text")
        highlighted = render_highlighted_text(document.canonical_text or "", text_spans)

        return render(
            request,
            self.template_name,
            {
                "document": document,
                "spans": spans,
                "highlighted_text": mark_safe(highlighted),
                "page_map": document.page_map or [],
                "has_pdf": bool(document.pdf_file),
                "has_text": bool(document.canonical_text),
                "can_edit_spans": can_edit_spans,
            },
        )


@method_decorator(xframe_options_sameorigin, name="dispatch")
class DocumentPdfView(LoginRequiredMixin, View):
    """Permission-checked inline PDF response for embedded readers."""

    def get(self, request, doc_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        _require_member(request, document)
        if not document.pdf_file:
            raise Http404("No PDF is attached to this document.")

        try:
            pdf = document.pdf_file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("PDF file not found.") from exc

        filename = document.pdf_file.name.rsplit("/", 1)[-1]
        response = FileResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response


_markdown_plain_text = markdown_plain_text


def _normalise_with_map(s: str, collapse: bool) -> tuple[str, list[int]]:
    """Typography-normalise *s*, returning the result and, for each output
    character, the index of the input character it came from — so a match
    found in the normalised string maps back to offsets in the original."""
    out: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(s):
        norm = unicodedata.normalize("NFKC", char)
        norm = norm.replace("‘", "'").replace("’", "'")
        norm = norm.replace("“", '"').replace("”", '"')
        norm = norm.replace("–", "-").replace("—", "-").replace("−", "-")
        norm = norm.replace("\u00a0", " ")
        for piece in norm:
            if collapse and piece.isspace():
                if out and out[-1] == " ":
                    continue
                piece = " "
            out.append(piece)
            origin.append(index)
    return "".join(out), origin


def _search_canonical(
    needle: str, haystack: str
) -> tuple[int, int] | tuple[None, None]:
    """Find needle in haystack with progressive normalisation.

    Handles typography differences between Marker (LLM-assisted) and pdfplumber:
    ligatures (ﬁ→fi), curly quotes, en/em-dashes, non-breaking spaces, and
    whitespace collapsing.  Returns (start, end) character offsets into the
    ORIGINAL haystack, or (None, None) when no match is found. (A match in the
    normalised haystack is mapped back through _normalise_with_map; earlier
    versions returned offsets into the normalised string, which pointed at
    the wrong text.)
    """
    for n in (needle.strip(), re.sub(r"\s+", " ", needle).strip()):
        if n:
            idx = haystack.find(n)
            if idx != -1:
                return idx, idx + len(n)

    norm_needle, _ = _normalise_with_map(needle, collapse=True)
    norm_needle = norm_needle.strip()
    if not norm_needle:
        return None, None
    norm_haystack, origin = _normalise_with_map(haystack, collapse=True)
    idx = norm_haystack.find(norm_needle)
    if idx == -1:
        return None, None
    return origin[idx], origin[idx + len(norm_needle) - 1] + 1


class SpanCreateView(LoginRequiredMixin, View):
    """Create a TextSpan from char offsets; returns HTMX partial on XHR."""

    def post(self, request, doc_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        require_editable_assignment(document, request.user)

        text_source = request.POST.get("text_source", "canonical_text")
        if text_source not in ("canonical_text", "canonical_markdown", "free_text"):
            text_source = "canonical_text"

        source_text = request.POST.get("source_text", "").strip()
        if text_source == "free_text":
            # Manually typed excerpt — no position in the article. Dummy offsets
            # (0..len) satisfy the DB constraint; span.text is the payload.
            if not source_text:
                return HttpResponseBadRequest("Excerpt text is required.")
            span = create_span(
                document,
                0,
                len(source_text),
                created_by=request.user,
                text_source=text_source,
                text=source_text,
            )
            start, end = 0, len(source_text)
        elif source_text and text_source == "canonical_markdown":
            # Markdown-view selection: the user highlighted rendered HTML, so the
            # selected text won't match the raw markdown (which has ** / ## / etc.).
            # Try a best-effort position search so offsets aren't completely bogus,
            # but ALWAYS create the span — the text content is what matters here.
            plain = _markdown_plain_text(document.canonical_markdown or "")
            start, end = _search_canonical(source_text, plain)
            if start is None:
                # No position found: keep the excerpt, but honestly as a
                # free-text one (no offsets exported) rather than with dummy
                # 0..len offsets that point at unrelated text.
                text_source = "free_text"
                start, end = 0, len(source_text)
                span = create_span(
                    document,
                    start,
                    end,
                    created_by=request.user,
                    text_source=text_source,
                    text=source_text,
                )
            else:
                # Anchored: the span's text is the layer's own [start:end].
                span = create_span(
                    document,
                    start,
                    end,
                    created_by=request.user,
                    text_source=text_source,
                )
        elif source_text:
            # Text-search path for canonical_text (used by document-reader view).
            start, end = _search_canonical(source_text, document.canonical_text or "")
            if start is None:
                if request.headers.get("X-Span-Select") == "true":
                    return JsonResponse(
                        {"error": "passage_not_found"},
                        status=422,
                    )
                messages.error(
                    request,
                    "Passage not found. Try selecting a more distinctive phrase.",
                )
                return redirect("document-read", doc_pk=doc_pk)
            span = create_span(
                document, start, end, created_by=request.user, text_source=text_source
            )
        else:
            # Offset path: used for text-view selections (precomputed by JS).
            text_source = "canonical_text"
            canonical = document.canonical_text or ""
            try:
                start = int(request.POST["start_char"])
                end = int(request.POST["end_char"])
            except (KeyError, ValueError):
                messages.error(request, "Invalid span offsets.")
                return redirect("document-read", doc_pk=doc_pk)

            if not (0 <= start < end <= len(canonical)):
                messages.error(request, "Offsets out of range.")
                return redirect("document-read", doc_pk=doc_pk)
            span = create_span(
                document, start, end, created_by=request.user, text_source=text_source
            )

        spans = _user_spans(document, request.user)

        if request.headers.get("HX-Request"):
            # The span-select flow wants JSON so it can refresh its excerpt bin
            # and mark the new range client-side.
            if request.headers.get("X-Span-Select") == "true":
                return JsonResponse(
                    {
                        "span_pk": span.pk,
                        "start_char": start,
                        "end_char": end,
                        "excerpt_bin_html": render_to_string(
                            "annotation/partials/excerpt_bin.html",
                            {
                                "spans": spans,
                                "document": document,
                                "can_edit_spans": True,
                            },
                            request=request,
                        ),
                    }
                )
            return _spans_partial_response(request, document, spans)

        return redirect("document-read", doc_pk=doc_pk)


class SpanDeleteView(LoginRequiredMixin, View):
    def post(self, request, doc_pk, span_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        require_editable_assignment(document, request.user)
        span = get_object_or_404(
            TextSpan,
            pk=span_pk,
            document=document,
            created_by=request.user,
        )
        delete_span(span, request.user)
        spans = _user_spans(document, request.user)

        if request.headers.get("HX-Request"):
            return _spans_partial_response(request, document, spans)

        return redirect("document-read", doc_pk=doc_pk)


class SpanUpdateView(LoginRequiredMixin, View):
    """Edit a span's snippet text (offsets and highlight are left in place)."""

    def post(self, request, doc_pk, span_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        require_editable_assignment(document, request.user)
        span = get_object_or_404(
            TextSpan,
            pk=span_pk,
            document=document,
            created_by=request.user,
        )

        text = request.POST.get("text", "").strip()
        if not text:
            if request.headers.get("HX-Request"):
                return HttpResponseBadRequest("Excerpt text is required.")
            messages.error(request, "Excerpt text is required.")
            return redirect("document-read", doc_pk=doc_pk)

        try:
            update_span(span, text, request.user)
        except ValueError as exc:
            if request.headers.get("HX-Request"):
                return HttpResponseBadRequest(str(exc))
            messages.error(request, str(exc))
            return redirect("document-read", doc_pk=doc_pk)
        spans = _user_spans(document, request.user)

        if request.headers.get("HX-Request"):
            return _spans_partial_response(request, document, spans)

        return redirect("document-read", doc_pk=doc_pk)
