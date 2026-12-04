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
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin

from apps.projects.models import Document, ProjectMembership
from apps.projects.policies import (
    assignment_is_editable,
    require_editable_assignment,
)

from . import text as document_text
from .models import TextSpan
from .services import (
    create_span,
    delete_span,
    render_highlighted_text,
    update_span,
)


def _user_spans(document, user):
    return TextSpan.objects.filter(document=document, created_by=user).order_by(
        "start_char", "created_at"
    )


def _spans_partial_response(request, document, spans):
    """Re-render the span list after a span create/update/delete request."""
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
        # Opening the reader asks for the text, so a document uploaded before
        # conversions were queued on upload gets one.
        requested = document_text.request(document, actor=request.user)
        current = document_text.current(document)

        assignment = document.assignments.filter(annotator=request.user).first()
        can_edit_spans = bool(assignment and assignment_is_editable(assignment))
        spans = TextSpan.objects.filter(
            document=document, created_by=request.user
        ).order_by("start_char", "created_at")
        text_spans = spans.filter(document_text=current) if current else []
        highlighted = render_highlighted_text(
            current.canonical_text if current else "", text_spans
        )

        return render(
            request,
            self.template_name,
            {
                "document": document,
                "spans": spans,
                "highlighted_text": mark_safe(highlighted),
                "has_pdf": bool(document.pdf_file),
                "has_text": current is not None,
                "text_state": requested,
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


def _search_canonical(
    needle: str, haystack: str
) -> tuple[int, int] | tuple[None, None]:
    """Find needle in haystack with progressive normalisation.

    Handles typography differences between Marker (LLM-assisted) and pdfplumber:
    ligatures (ﬁ→fi), curly quotes, en/em-dashes, non-breaking spaces, and
    whitespace collapsing.  Returns (start, end) character offsets into the
    ORIGINAL haystack, or (None, None) when no match is found.
    """

    def _norm(s: str) -> str:
        s = unicodedata.normalize("NFKC", s)
        s = s.replace("‘", "'").replace("’", "'")
        s = s.replace("“", '"').replace("”", '"')
        s = s.replace("–", "-").replace("—", "-").replace("−", "-")
        s = s.replace(" ", " ")
        s = re.sub(r"\s+", " ", s).strip()
        return s

    for n, h in [
        (needle.strip(), haystack),
        (re.sub(r"\s+", " ", needle).strip(), haystack),
        (_norm(needle), haystack),
        (_norm(needle), _norm(haystack)),
    ]:
        if not n:
            continue
        idx = h.find(n)
        if idx != -1:
            return idx, idx + len(n)

    return None, None


class SpanCreateView(LoginRequiredMixin, View):
    """Create a TextSpan from char offsets; returns HTMX partial on XHR."""

    def post(self, request, doc_pk):
        document = get_object_or_404(Document, pk=doc_pk)
        require_editable_assignment(document, request.user)

        text_source = request.POST.get("text_source", "canonical_text")
        if text_source not in ("canonical_text", "free_text"):
            text_source = "canonical_text"
        current = document_text.current(document)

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
        elif current is None:
            return HttpResponseBadRequest(
                "The document's text is not ready yet; try again shortly."
            )
        elif source_text:
            # Text-search path: a selection made outside the text pane.
            start, end = _search_canonical(source_text, current.canonical_text)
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
                document, start, end, created_by=request.user, document_text=current
            )
        else:
            # Offset path: text-pane selections (offsets computed by the JS).
            try:
                start = int(request.POST["start_char"])
                end = int(request.POST["end_char"])
            except (KeyError, ValueError):
                messages.error(request, "Invalid span offsets.")
                return redirect("document-read", doc_pk=doc_pk)

            if not (0 <= start < end <= len(current.canonical_text)):
                messages.error(request, "Offsets out of range.")
                return redirect("document-read", doc_pk=doc_pk)
            span = create_span(
                document, start, end, created_by=request.user, document_text=current
            )

        spans = _user_spans(document, request.user)

        if request.headers.get("HX-Request"):
            # The span-select flow wants JSON so it can mark the new range
            # client-side.
            if request.headers.get("X-Span-Select") == "true":
                return JsonResponse(
                    {"span_pk": span.pk, "start_char": start, "end_char": end}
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

        if (
            span.text_source != "free_text"
            and len(text) != span.end_char - span.start_char
        ):
            error = (
                "Edited text must be the same length as the original highlight "
                f"({span.end_char - span.start_char} characters). Delete this "
                "excerpt and re-select the passage if you need different text."
            )
            if request.headers.get("HX-Request"):
                return HttpResponseBadRequest(error)
            messages.error(request, error)
            return redirect("document-read", doc_pk=doc_pk)

        update_span(span, text, request.user)
        spans = _user_spans(document, request.user)

        if request.headers.get("HX-Request"):
            return _spans_partial_response(request, document, spans)

        return redirect("document-read", doc_pk=doc_pk)
