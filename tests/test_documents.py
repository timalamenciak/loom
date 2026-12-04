"""Documents: their text (DocumentText), spans, and highlight rendering."""

from html.parser import HTMLParser

import pytest

from apps.documents.services import create_span, render_highlighted_text

# ---------------------------------------------------------------------------
# Pure-Python rendering tests — no DB, no pdfplumber
# ---------------------------------------------------------------------------


class _FakeSpan:
    def __init__(self, pk, start_char, end_char, text=""):
        self.pk = pk
        self.start_char = start_char
        self.end_char = end_char
        self.text = text


class TestRenderHighlightedText:
    def test_empty_text(self):
        assert render_highlighted_text("", []) == ""

    def test_no_spans_escapes_html(self):
        text = "Hello <world> & everyone"
        result = render_highlighted_text(text, [])
        assert "&lt;world&gt;" in result
        assert "&amp;" in result
        assert "<mark" not in result

    def test_single_span_wrapped_in_mark(self):
        text = "The quick brown fox"
        spans = [_FakeSpan(pk=1, start_char=4, end_char=9, text="quick")]
        result = render_highlighted_text(text, spans)
        assert '<mark class="span-highlight"' in result
        assert "quick" in result
        assert result.startswith("The ")

    def test_span_at_start(self):
        text = "Hello world"
        spans = [_FakeSpan(pk=1, start_char=0, end_char=5, text="Hello")]
        result = render_highlighted_text(text, spans)
        assert result.startswith("<mark")

    def test_span_at_end(self):
        text = "Hello world"
        spans = [_FakeSpan(pk=1, start_char=6, end_char=11, text="world")]
        result = render_highlighted_text(text, spans)
        assert result.endswith("</mark>")

    def test_multiple_non_overlapping_spans(self):
        text = "one two three"
        spans = [
            _FakeSpan(pk=1, start_char=0, end_char=3, text="one"),
            _FakeSpan(pk=2, start_char=8, end_char=13, text="three"),
        ]
        result = render_highlighted_text(text, spans)
        assert result.count("<mark") == 2
        assert result.count("</mark>") == 2
        # Text between spans is preserved
        assert " two " in result

    def test_span_text_escaped_in_title(self):
        text = "some text here"
        spans = [_FakeSpan(pk=1, start_char=5, end_char=9, text='te"xt')]
        result = render_highlighted_text(text, spans)
        assert "te&quot;xt" in result or 'te"xt' not in result  # title attr is escaped

    def test_out_of_range_span_skipped(self):
        text = "Hello"
        spans = [_FakeSpan(pk=1, start_char=0, end_char=100, text="x")]
        # end is clamped; should not raise
        result = render_highlighted_text(text, spans)
        assert "Hello" in result

    def test_data_span_pk_in_mark(self):
        text = "test text"
        spans = [_FakeSpan(pk=42, start_char=0, end_char=4, text="test")]
        result = render_highlighted_text(text, spans)
        assert 'data-span-pk="42"' in result

    def test_overlapping_spans_produce_valid_non_nested_marks(self):
        class MarkDepthParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.depth = 0
                self.max_depth = 0
                self.text = []

            def handle_starttag(self, tag, attrs):
                if tag == "mark":
                    self.depth += 1
                    self.max_depth = max(self.max_depth, self.depth)

            def handle_endtag(self, tag):
                if tag == "mark":
                    self.depth -= 1

            def handle_data(self, data):
                self.text.append(data)

        text = "abcdefgh"
        spans = [
            _FakeSpan(pk=1, start_char=0, end_char=5, text="abcde"),
            _FakeSpan(pk=2, start_char=2, end_char=8, text="cdefgh"),
        ]
        result = render_highlighted_text(text, spans)
        parser = MarkDepthParser()
        parser.feed(result)

        assert parser.depth == 0
        assert parser.max_depth == 1
        assert "".join(parser.text) == text
        assert 'data-span-pks="1,2"' in result


# ---------------------------------------------------------------------------
# DB-backed tests (need Postgres)
# ---------------------------------------------------------------------------


@pytest.fixture
def user(db):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user("reader_test", password="x")


@pytest.fixture
def document(db, user):
    from apps.projects.models import Document, Project

    proj = Project.objects.create(name="Reader Test", created_by=user)
    return Document.objects.create(
        project=proj,
        source=Document.SOURCE_MANUAL,
        title="Test paper about nitrogen",
        abstract="Nitrogen deposition increases plant biomass in temperate grasslands.",
    )


def give_text(document, canonical):
    """The document's text, as a conversion would leave it."""
    from apps.documents.models import DocumentText

    made, _ = DocumentText.objects.update_or_create(
        document=document,
        conversion=DocumentText.ABSTRACT,
        defaults={"status": DocumentText.STATUS_DONE, "canonical_text": canonical},
    )
    return made


@pytest.fixture
def pdf_document(db, user, tmp_path, settings):
    from django.core.files.base import ContentFile

    from apps.projects.models import Document, Project

    settings.MEDIA_ROOT = str(tmp_path)
    proj = Project.objects.create(name="PDF Test", created_by=user)
    document = Document.objects.create(
        project=proj, source=Document.SOURCE_PDF_UPLOAD, title="A PDF"
    )
    document.pdf_file.save("paper.pdf", ContentFile(b"%PDF-1.4 fake"), save=True)
    return document


class TestDocumentText:
    def test_an_abstract_only_document_gets_its_abstract_at_once(self, document):
        from apps.documents import text

        made = text.request(document)
        assert made.ready and made.conversion == "abstract"
        assert made.canonical_text.strip() == document.abstract
        assert text.current(document) == made

    def test_a_document_without_pdf_or_abstract_has_no_text(self, document):
        from apps.documents import text

        document.abstract = ""
        document.save(update_fields=["abstract"])
        assert text.request(document) is None
        assert text.current(document) is None

    def test_ris_import_makes_the_abstract_text(self, db, user):
        import io

        from apps.documents import text
        from apps.projects.models import Project
        from apps.projects.services import import_ris_file

        proj = Project.objects.create(name="RIS Test", created_by=user)
        ris_content = (
            "TY  - JOUR\n"
            "TI  - Grassland nitrogen study\n"
            "AB  - Nitrogen increases biomass in temperate grasslands.\n"
            "ER  -\n\n"
        )
        created, _ = import_ris_file(proj, io.BytesIO(ris_content.encode()))
        (doc,) = created
        current = text.current(doc)
        assert current.canonical_text.strip() == (
            "Nitrogen increases biomass in temperate grasslands."
        )

    def test_a_pdf_is_queued_and_converted_by_the_worker(
        self, pdf_document, monkeypatch
    ):
        from apps.documents import text
        from apps.documents.models import DocumentText
        from apps.interstitial.engine import extract_findings
        from apps.projects import jobs

        made = text.request(pdf_document)
        assert made.status == DocumentText.STATUS_PENDING
        assert made.conversion == text.default_conversion()
        assert text.current(pdf_document) is None

        def fake_convert(pdf, cache, heading_levels):
            assert pdf.read_bytes().startswith(b"%PDF")
            cache.write_text("# Title\n\nSoil carbon rose.\n", encoding="utf-8")
            return cache.read_text(encoding="utf-8")

        monkeypatch.setattr(extract_findings, "convert_pdf", fake_convert)
        name, ran = jobs.run_next()
        assert name == "conversion" and ran.ready, ran.error
        current = text.current(pdf_document)
        assert "Soil carbon rose." in current.canonical_text
        assert current.sha256 and current.markdown.startswith("# Title")
        assert jobs.run_next() is None

    def test_a_failed_conversion_is_saved_and_can_be_asked_again(
        self, pdf_document, monkeypatch
    ):
        from apps.documents import text
        from apps.documents.models import DocumentText
        from apps.interstitial.engine import extract_findings

        def broken(*args, **kwargs):
            raise RuntimeError("docling is not installed")

        monkeypatch.setattr(extract_findings, "convert_pdf", broken)
        text.request(pdf_document)
        failed = text.convert(text.claim())
        assert failed.status == DocumentText.STATUS_FAILED
        assert "docling is not installed" in failed.error
        assert text.request(pdf_document).status == DocumentText.STATUS_PENDING

    def test_attaching_a_pdf_queues_its_conversion(
        self, document, django_capture_on_commit_callbacks, settings, tmp_path
    ):
        import io

        from apps.documents.models import DocumentText
        from apps.projects.services import attach_pdf_to_document

        settings.MEDIA_ROOT = str(tmp_path)
        with django_capture_on_commit_callbacks(execute=True):
            attach_pdf_to_document(document, io.BytesIO(b"%PDF-1.4 x"), "a.pdf")
        assert document.texts.filter(status=DocumentText.STATUS_PENDING).exists()

    def test_a_worker_restart_fails_a_running_conversion(self, pdf_document):
        from apps.documents import text
        from apps.documents.models import DocumentText

        text.request(pdf_document)
        text.claim()
        assert text.recover_interrupted() == 1
        assert pdf_document.texts.get().status == DocumentText.STATUS_FAILED

    def test_a_conversion_made_elsewhere_is_kept(self, pdf_document):
        from apps.documents import text

        made = text.record(pdf_document, "flat", "Plain text.\n", "docling test")
        assert made.ready and made.canonical_text.startswith("Plain text.")
        again = text.record(pdf_document, "flat", "Other text.\n")
        assert again.pk == made.pk and again.canonical_text.startswith("Plain")


MURPHY = {
    "version": "source-document/2",
    "record": {
        "doi": "10.9999/murphy.2005",
        "title": "Beaver dams and stream invertebrates",
        "authors": ["A. Murphy", "B. Jones"],
        "year": 2005,
        "journal": "Journal of Fixtures",
    },
    "provenance": {
        "doi": {"source": "crossref", "status": "agreed"},
        "title": {"source": "crossref"},
        "authors": {"source": "crossref"},
        "year": {"source": "crossref"},
        "journal": {"source": "crossref"},
    },
    "crossref": {"matched_on": "doi", "record": {}, "retrievals": []},
    "warnings": [],
}


class TestBibliography:
    """A single PDF upload takes the fields Crossref established for it."""

    def convert(self, document, monkeypatch, source):
        from apps.documents import text
        from apps.interstitial.engine import extract_findings, source_lookup

        def fake_convert(pdf, cache, heading_levels):
            cache.write_text("# Murphy2005\n\nBeavers.\n", encoding="utf-8")
            return cache.read_text(encoding="utf-8")

        monkeypatch.setattr(extract_findings, "convert_pdf", fake_convert)
        monkeypatch.setattr(source_lookup, "bibliographic", lambda *a: source)
        text.request(document)
        return text.convert(text.claim())

    def test_a_converted_upload_takes_its_crossref_record(
        self, pdf_document, monkeypatch
    ):
        from apps.audit.models import AuditEvent

        assert self.convert(pdf_document, monkeypatch, MURPHY).ready
        pdf_document.refresh_from_db()
        assert pdf_document.title == "Beaver dams and stream invertebrates"
        assert pdf_document.authors == ["A. Murphy", "B. Jones"]
        assert (pdf_document.year, pdf_document.journal) == (
            2005,
            "Journal of Fixtures",
        )
        assert pdf_document.doi == "10.9999/murphy.2005"
        event = AuditEvent.objects.get(action="document.bibliography")
        assert event.target_id == str(pdf_document.pk)
        assert event.actor == pdf_document.project.created_by
        assert event.diff["changes"]["title"] == {
            "from": "A PDF",
            "to": "Beaver dams and stream invertebrates",
        }

    def test_fields_the_article_alone_supplied_are_not_applied(
        self, pdf_document, monkeypatch
    ):
        source = {**MURPHY, "provenance": {"title": {"source": "article"}}}
        self.convert(pdf_document, monkeypatch, source)
        pdf_document.refresh_from_db()
        assert pdf_document.title == "A PDF" and pdf_document.doi is None

    def test_a_cited_doi_is_not_taken_for_the_article(self, pdf_document, monkeypatch):
        provenance = {
            **MURPHY["provenance"],
            "title": {
                "source": "crossref",
                "status": "corrected",
                "article_said": "Soil carbon under grazing",
            },
        }
        self.convert(pdf_document, monkeypatch, {**MURPHY, "provenance": provenance})
        pdf_document.refresh_from_db()
        assert pdf_document.title == "A PDF"

    def test_a_doi_another_document_holds_is_left_off(self, pdf_document, monkeypatch):
        from apps.audit.models import AuditEvent
        from apps.projects.models import Document

        Document.objects.create(
            project=pdf_document.project,
            source=Document.SOURCE_RIS_IMPORT,
            title="Already here",
            doi="10.9999/murphy.2005",
        )
        self.convert(pdf_document, monkeypatch, MURPHY)
        pdf_document.refresh_from_db()
        assert pdf_document.title == "Beaver dams and stream invertebrates"
        assert pdf_document.doi is None
        event = AuditEvent.objects.get(action="document.bibliography")
        assert event.diff["skipped"]["doi"]["value"] == "10.9999/murphy.2005"

    def test_a_ris_record_keeps_its_own_fields(self, pdf_document, monkeypatch):
        from apps.projects.models import Document

        pdf_document.source = Document.SOURCE_RIS_IMPORT
        pdf_document.save()
        self.convert(pdf_document, monkeypatch, MURPHY)
        pdf_document.refresh_from_db()
        assert pdf_document.title == "A PDF"

    def test_an_unreachable_crossref_changes_nothing(self, pdf_document, monkeypatch):
        from apps.documents import text
        from apps.interstitial.engine import extract_findings

        def fake_convert(pdf, cache, heading_levels):
            cache.write_text("# Murphy2005\n\nBeavers.\n", encoding="utf-8")
            return cache.read_text(encoding="utf-8")

        monkeypatch.setattr(extract_findings, "convert_pdf", fake_convert)
        text.request(pdf_document)
        assert text.convert(text.claim()).ready
        pdf_document.refresh_from_db()
        assert pdf_document.title == "A PDF"


class TestCreateSpan:
    def test_creates_span_with_snapped_text(self, document, user):
        text = give_text(document, "The quick brown fox jumps.")

        span = create_span(document, 4, 9, created_by=user, document_text=text)
        assert span.pk is not None
        assert span.text == "quick"
        assert span.start_char == 4
        assert span.end_char == 9
        assert span.document == document
        assert span.created_by == user

    def test_span_text_snapped_accurately(self, document):
        text = give_text(document, "Nitrogen increases plant biomass.")

        span = create_span(document, 9, 18, document_text=text)
        assert span.text == "increases"

    def test_multiple_spans_ordered_by_start(self, document):
        text = give_text(document, "A B C D E F G")

        create_span(document, 4, 5, document_text=text)  # C
        create_span(document, 0, 1, document_text=text)  # A
        create_span(document, 8, 9, document_text=text)  # E

        from apps.documents.models import TextSpan

        spans = list(TextSpan.objects.filter(document=document))
        assert [s.start_char for s in spans] == [0, 4, 8]

    def test_span_with_empty_canonical_text(self, document):
        text = give_text(document, "")
        with pytest.raises(ValueError, match="offsets"):
            create_span(document, 0, 0, document_text=text)


class TestUpdateSpan:
    def test_edits_text_and_emits_audit(self, document, user):
        from apps.audit.models import AuditEvent
        from apps.documents.services import update_span

        text = give_text(document, "The quikc brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        update_span(span, "quick", user)
        span.refresh_from_db()
        assert span.text == "quick"
        # Offsets and highlight anchor are untouched.
        assert (span.start_char, span.end_char) == (4, 9)
        assert AuditEvent.objects.filter(
            action="span.update", target_type="TextSpan", target_id=str(span.pk)
        ).exists()

    def test_rejects_length_change_for_canonical_span(self, document, user):
        from apps.documents.services import update_span

        text = give_text(document, "The quikc brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        with pytest.raises(ValueError):
            update_span(span, "quicker", user)
        span.refresh_from_db()
        assert span.text == "quikc"
        assert (span.start_char, span.end_char) == (4, 9)

    def test_resyncs_offsets_for_free_text_span(self, document, user):
        from apps.documents.services import update_span

        span = create_span(
            document,
            0,
            len("A typed passage."),
            created_by=user,
            text_source="free_text",
            text="A typed passage.",
        )

        update_span(span, "A much longer typed passage.", user)
        span.refresh_from_db()
        assert span.text == "A much longer typed passage."
        assert (span.start_char, span.end_char) == (
            0,
            len("A much longer typed passage."),
        )


class TestDocumentReaderView:
    def test_reader_returns_200_for_abstract_doc(self, db, user, document):
        from django.test import Client

        from apps.projects.models import ProjectMembership

        ProjectMembership.objects.create(
            project=document.project,
            user=user,
            role=ProjectMembership.ROLE_ANNOTATOR,
        )

        give_text(document, "Nitrogen deposition increases biomass.")

        client = Client()
        client.force_login(user)
        resp = client.get(f"/reader/{document.pk}/")
        assert resp.status_code == 200
        assert b"canonical-text" in resp.content

    def test_reader_403_for_non_member(self, db, user, document):
        from django.test import Client

        other = __import__(
            "django.contrib.auth", fromlist=["get_user_model"]
        ).get_user_model()
        other_user = other.objects.create_user("outsider", password="x")

        client = Client()
        client.force_login(other_user)
        resp = client.get(f"/reader/{document.pk}/")
        assert resp.status_code == 403

    def test_span_create_persists(self, db, user, document):
        from django.test import Client

        from apps.documents.models import TextSpan
        from apps.projects.models import Assignment, ProjectMembership

        ProjectMembership.objects.create(
            project=document.project,
            user=user,
            role=ProjectMembership.ROLE_ANNOTATOR,
        )
        Assignment.objects.create(
            project=document.project,
            document=document,
            annotator=user,
            assigned_by=user,
        )
        give_text(document, "The quick brown fox.")

        client = Client()
        client.force_login(user)
        resp = client.post(
            f"/reader/{document.pk}/spans/",
            {"start_char": 4, "end_char": 9},
        )
        assert resp.status_code in (200, 302)
        span = TextSpan.objects.filter(document=document).first()
        assert span is not None
        assert span.text == "quick"
        assert span.start_char == 4
        assert span.end_char == 9

    def test_span_select_create_returns_the_new_span_as_json(self, db, user, document):
        from django.test import Client

        from apps.projects.models import Assignment, ProjectMembership

        ProjectMembership.objects.get_or_create(
            project=document.project, user=user, defaults={"role": "annotator"}
        )
        Assignment.objects.create(
            project=document.project,
            document=document,
            annotator=user,
            assigned_by=user,
        )
        give_text(document, "The quick brown fox jumps.")
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"start_char": 4, "end_char": 9},
            HTTP_HX_REQUEST="true",
            HTTP_X_SPAN_SELECT="true",
        )

        assert response.status_code == 200
        assert response.json() == {
            "span_pk": response.json()["span_pk"],
            "start_char": 4,
            "end_char": 9,
        }

    def _assign(self, user, document):
        from apps.projects.models import Assignment, ProjectMembership

        ProjectMembership.objects.get_or_create(
            project=document.project, user=user, defaults={"role": "annotator"}
        )
        Assignment.objects.get_or_create(
            project=document.project,
            document=document,
            annotator=user,
            defaults={"assigned_by": user},
        )

    def test_free_text_span_create(self, db, user, document):
        from django.test import Client

        from apps.documents.models import TextSpan

        self._assign(user, document)
        give_text(document, "Unrelated canonical text.")
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"text_source": "free_text", "source_text": "A typed passage."},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        span = TextSpan.objects.get(document=document)
        assert span.text_source == "free_text"
        assert span.text == "A typed passage."
        assert (span.start_char, span.end_char) == (0, len("A typed passage."))
        assert b"A typed passage." in response.content

    def test_free_text_spans_keep_creation_order(self, db, user, document):
        """Two free-text excerpts share start_char=0; the list must not
        reorder between requests (start_char is not a unique tiebreaker)."""
        from django.test import Client

        self._assign(user, document)
        client = Client()
        client.force_login(user)

        client.post(
            f"/reader/{document.pk}/spans/",
            {"text_source": "free_text", "source_text": "First excerpt."},
            HTTP_HX_REQUEST="true",
        )
        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"text_source": "free_text", "source_text": "Second excerpt."},
            HTTP_HX_REQUEST="true",
        )

        content = response.content.decode()
        assert content.index("First excerpt.") < content.index("Second excerpt.")

    def test_free_text_span_rejects_empty(self, db, user, document):
        from django.test import Client

        from apps.documents.models import TextSpan

        self._assign(user, document)
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"text_source": "free_text", "source_text": "   "},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        assert not TextSpan.objects.filter(document=document).exists()

    def test_span_edit_updates_text(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        text = give_text(document, "The quikc brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/",
            {"text": "quick"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        span.refresh_from_db()
        assert span.text == "quick"
        assert (span.start_char, span.end_char) == (4, 9)

    def test_span_edit_rejects_empty(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        text = give_text(document, "The quick brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/",
            {"text": ""},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        span.refresh_from_db()
        assert span.text == "quick"

    def test_span_edit_rejects_length_change(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        text = give_text(document, "The quikc brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/",
            {"text": "quicker"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        span.refresh_from_db()
        assert span.text == "quikc"
        assert (span.start_char, span.end_char) == (4, 9)

    def test_span_edit_rejects_other_users_span(self, db, user, document):
        from django.contrib.auth import get_user_model
        from django.test import Client

        from apps.projects.models import Assignment, ProjectMembership

        text = give_text(document, "The quick brown fox.")
        span = create_span(document, 4, 9, created_by=user, document_text=text)

        other = get_user_model().objects.create_user("other_annotator", password="x")
        ProjectMembership.objects.create(
            project=document.project, user=other, role="annotator"
        )
        Assignment.objects.create(
            project=document.project,
            document=document,
            annotator=other,
            assigned_by=other,
        )

        client = Client()
        client.force_login(other)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/",
            {"text": "hijacked"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 404
        span.refresh_from_db()
        assert span.text == "quick"

    def test_unassigned_member_cannot_create_span(self, db, user, document):
        from django.test import Client

        from apps.documents.models import TextSpan
        from apps.projects.models import ProjectMembership

        ProjectMembership.objects.create(
            project=document.project,
            user=user,
            role=ProjectMembership.ROLE_ANNOTATOR,
        )
        give_text(document, "The quick brown fox.")
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"start_char": 4, "end_char": 9},
        )

        assert response.status_code == 403
        assert not TextSpan.objects.filter(document=document).exists()
