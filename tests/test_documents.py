"""
Phase 3 tests: canonical-text extraction, span creation, highlight rendering.

Pure-Python tests run without Postgres.
DB tests (TestCreateSpan, TestSetAbstractAsCanonical, etc.) need:
  docker compose up -d db
"""

from html.parser import HTMLParser

import pytest

from apps.documents.services import (
    create_span,
    render_highlighted_text,
    set_abstract_as_canonical,
)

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


class TestSetAbstractAsCanonical:
    def test_sets_canonical_text_from_abstract(self, document):
        result = set_abstract_as_canonical(document)
        assert result is True
        document.refresh_from_db()
        assert document.canonical_text == document.abstract
        assert document.page_map == []

    def test_returns_false_when_no_abstract(self, document):
        document.abstract = ""
        document.save(update_fields=["abstract"])
        assert set_abstract_as_canonical(document) is False

    def test_abstract_already_set_in_ris_import(self, db, user):
        """RIS import sets canonical_text=abstract for PDF-less records."""
        import io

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
        assert len(created) == 1
        doc = created[0]
        assert (
            doc.canonical_text == "Nitrogen increases biomass in temperate grasslands."
        )


class TestCreateSpan:
    def test_creates_span_with_snapped_text(self, document, user):
        document.canonical_text = "The quick brown fox jumps."
        document.save(update_fields=["canonical_text"])

        span = create_span(document, 4, 9, created_by=user)
        assert span.pk is not None
        assert span.text == "quick"
        assert span.start_char == 4
        assert span.end_char == 9
        assert span.document == document
        assert span.created_by == user

    def test_span_text_snapped_accurately(self, document):
        document.canonical_text = "Nitrogen increases plant biomass."
        document.save(update_fields=["canonical_text"])

        span = create_span(document, 9, 18)
        assert span.text == "increases"

    def test_multiple_spans_ordered_by_start(self, document):
        document.canonical_text = "A B C D E F G"
        document.save(update_fields=["canonical_text"])

        create_span(document, 4, 5)  # C
        create_span(document, 0, 1)  # A
        create_span(document, 8, 9)  # E

        from apps.documents.models import TextSpan

        spans = list(TextSpan.objects.filter(document=document))
        assert [s.start_char for s in spans] == [0, 4, 8]

    def test_span_with_empty_canonical_text(self, document):
        document.canonical_text = ""
        document.save(update_fields=["canonical_text"])
        with pytest.raises(ValueError, match="offsets"):
            create_span(document, 0, 0)


class TestUpdateSpan:
    def test_rejects_anchored_edit_that_breaks_offsets(self, document, user):
        """An anchored span's text is its layer's [start:end] slice, so an
        edit (even a same-length one, like fixing an extraction typo) that
        would make exported offsets stop pointing at the exported text is
        refused. Corrected wording belongs in a free-text excerpt."""
        from apps.documents.services import update_span

        document.canonical_text = "The quikc brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

        with pytest.raises(ValueError, match="anchored"):
            update_span(span, "quick", user)
        span.refresh_from_db()
        assert span.text == "quikc"
        assert (span.start_char, span.end_char) == (4, 9)

    def test_free_text_edit_emits_audit(self, document, user):
        from apps.audit.models import AuditEvent
        from apps.documents.services import update_span

        span = create_span(
            document, 0, 5, created_by=user, text_source="free_text", text="quikc"
        )
        update_span(span, "quick", user)
        span.refresh_from_db()
        assert span.text == "quick"
        assert AuditEvent.objects.filter(
            action="span.update", target_type="TextSpan", target_id=str(span.pk)
        ).exists()

    def test_rejects_length_change_for_canonical_span(self, document, user):
        from apps.documents.services import update_span

        document.canonical_text = "The quikc brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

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


class TestExcerptBinTemplate:
    def test_show_in_text_available_to_read_only_viewers(self, document, user):
        """Reviewers viewing another annotator's excerpt bin (can_edit_spans
        False) must still be able to locate a highlight in the document."""
        from django.template.loader import render_to_string

        document.canonical_text = "The quick brown fox jumps."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

        html = render_to_string(
            "annotation/partials/excerpt_bin.html",
            {"spans": [span], "document": document, "can_edit_spans": False},
        )

        assert "Show in text" in html
        assert "Edit" not in html

    def test_show_in_text_hidden_for_free_text_excerpts(self, document, user):
        from django.template.loader import render_to_string

        span = create_span(
            document,
            0,
            len("A typed passage."),
            created_by=user,
            text_source="free_text",
            text="A typed passage.",
        )

        html = render_to_string(
            "annotation/partials/excerpt_bin.html",
            {"spans": [span], "document": document, "can_edit_spans": False},
        )

        assert "Show in text" not in html


class TestDocumentReaderView:
    def test_reader_returns_200_for_abstract_doc(self, db, user, document):
        from django.test import Client

        from apps.projects.models import ProjectMembership

        ProjectMembership.objects.create(
            project=document.project,
            user=user,
            role=ProjectMembership.ROLE_ANNOTATOR,
        )

        document.canonical_text = "Nitrogen deposition increases biomass."
        document.save(update_fields=["canonical_text"])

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
        document.canonical_text = "The quick brown fox."
        document.save(update_fields=["canonical_text"])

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

    def test_span_create_returns_refreshed_excerpt_bin(self, db, user, document):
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
        document.canonical_text = "The quick brown fox jumps."
        document.save(update_fields=["canonical_text"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"start_char": 4, "end_char": 9},
            HTTP_HX_REQUEST="true",
            HTTP_X_SPAN_SELECT="true",
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["span_pk"]
        assert 'id="excerpt-bin"' in payload["excerpt_bin_html"]
        assert "quick" in payload["excerpt_bin_html"]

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
        document.canonical_text = "Unrelated canonical text."
        document.save(update_fields=["canonical_text"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/?surface=excerpt-bin",
            {"text_source": "free_text", "source_text": "A typed passage."},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        span = TextSpan.objects.get(document=document)
        assert span.text_source == "free_text"
        assert span.text == "A typed passage."
        assert (span.start_char, span.end_char) == (0, len("A typed passage."))
        # A free-text span is never rendered as an in-text highlight.
        assert b'id="excerpt-bin"' in response.content

    def test_free_text_spans_keep_creation_order(self, db, user, document):
        """Two free-text excerpts share start_char=0; the list must not
        reorder between requests (start_char is not a unique tiebreaker)."""
        from django.test import Client

        self._assign(user, document)
        client = Client()
        client.force_login(user)

        client.post(
            f"/reader/{document.pk}/spans/?surface=excerpt-bin",
            {"text_source": "free_text", "source_text": "First excerpt."},
            HTTP_HX_REQUEST="true",
        )
        response = client.post(
            f"/reader/{document.pk}/spans/?surface=excerpt-bin",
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
            f"/reader/{document.pk}/spans/?surface=excerpt-bin",
            {"text_source": "free_text", "source_text": "   "},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        assert not TextSpan.objects.filter(document=document).exists()

    def test_span_edit_refuses_to_detach_an_anchored_span(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        document.canonical_text = "The quikc brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/?surface=excerpt-bin",
            {"text": "quick"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        assert b"anchored" in response.content
        span.refresh_from_db()
        assert span.text == "quikc"
        assert (span.start_char, span.end_char) == (4, 9)

    def test_span_edit_updates_free_text(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        span = create_span(
            document, 0, 5, created_by=user, text_source="free_text", text="quikc"
        )

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/?surface=excerpt-bin",
            {"text": "quick brown"},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 200
        span.refresh_from_db()
        assert span.text == "quick brown"
        assert (span.start_char, span.end_char) == (0, 11)

    def test_span_edit_rejects_empty(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        document.canonical_text = "The quick brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/?surface=excerpt-bin",
            {"text": ""},
            HTTP_HX_REQUEST="true",
        )

        assert response.status_code == 400
        span.refresh_from_db()
        assert span.text == "quick"

    def test_span_edit_rejects_length_change(self, db, user, document):
        from django.test import Client

        self._assign(user, document)
        document.canonical_text = "The quikc brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

        client = Client()
        client.force_login(user)
        response = client.post(
            f"/reader/{document.pk}/spans/{span.pk}/edit/?surface=excerpt-bin",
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

        document.canonical_text = "The quick brown fox."
        document.save(update_fields=["canonical_text"])
        span = create_span(document, 4, 9, created_by=user)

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
            f"/reader/{document.pk}/spans/{span.pk}/edit/?surface=excerpt-bin",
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
        document.canonical_text = "The quick brown fox."
        document.save(update_fields=["canonical_text"])
        client = Client()
        client.force_login(user)

        response = client.post(
            f"/reader/{document.pk}/spans/",
            {"start_char": 4, "end_char": 9},
        )

        assert response.status_code == 403
        assert not TextSpan.objects.filter(document=document).exists()
