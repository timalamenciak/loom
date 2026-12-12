"""The manual WARP annotation pages: access, forms, and saving through them."""

from __future__ import annotations

import pytest
from django.urls import reverse

from apps.annotation import services
from apps.annotation.models import Node, Statement
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db


def login(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def page(client, assignment, document, project, people):
    login(client, people["annie"])
    return client.get(reverse("annotate", args=[project.pk, document.pk]))


def test_the_page_shows_the_text_and_every_group(page, assignment, document):
    assert page.status_code == 200
    body = page.content.decode()
    assert "Nitrogen addition increased grass biomass" in body
    schema = services.schema_of(assignment.annotation_set)
    for group in schema.groups:
        assert f"/statements/new/{group.name}/" in body


def test_the_text_pane_adds_no_characters(page, assignment):
    """span-select.js counts characters over the pane's text nodes."""
    import re
    from html import unescape

    body = page.content.decode()
    pane = re.search(
        r'<div id="canonical-text" class="ap-text">(.*?)</div>', body, re.S
    )
    text = unescape(re.sub(r"<[^>]+>", "", pane.group(1)))
    assert text == assignment.annotation_set.document_text.canonical_text


def test_others_cannot_open_or_write(client, page, assignment, people):
    aset = assignment.annotation_set
    login(client, people["outsider"])
    assert client.get(reverse("annotation-panel", args=[aset.pk])).status_code == 403
    login(client, people["rita"])  # a reviewer reads, does not write
    assert client.get(reverse("annotation-panel", args=[aset.pk])).status_code == 200
    posted = client.post(reverse("annotation-node-new", args=[aset.pk]), {"name": "x"})
    assert posted.status_code == 403


def test_every_group_and_collection_form_draws(client, page, assignment):
    aset = assignment.annotation_set
    schema = services.schema_of(aset)
    for group in schema.groups:
        got = client.get(
            reverse("annotation-statement-new", args=[aset.pk, group.name])
        )
        assert got.status_code == 200, group.name
        assert 'name="predicate"' in got.content.decode()
    for collection in schema.supporting:
        got = client.get(
            reverse("annotation-record-new", args=[aset.pk, collection.name])
        )
        assert got.status_code == 200, collection.name
    assert client.get(reverse("annotation-node-new", args=[aset.pk])).status_code == 200
    assert (
        client.get(
            reverse("annotation-statement-new", args=[aset.pk, "folklore"])
        ).status_code
        == 404
    )


def test_a_node_and_a_statement_are_saved_through_the_forms(
    client, page, assignment, people
):
    aset = assignment.annotation_set
    new_node = reverse("annotation-node-new", args=[aset.pk])
    for name in ("nitrogen addition", "grass biomass"):
        saved = client.post(new_node, {"name": name, "entity_term": "TODO:x"})
        assert saved.status_code == 200 and saved["HX-Trigger"] == "loom-set-changed"
    a, b = Node.objects.filter(annotation_set=aset)
    passage = span(aset, people["annie"], "Nitrogen addition increased")
    url = reverse("annotation-statement-new", args=[aset.pk, "causal"])
    refused = client.post(
        url, {"subject": a.handle, "predicate": "nope", "spans": passage.pk}
    )
    assert "is not one of the allowed values" in refused.content.decode()
    assert not Statement.objects.exists()
    saved = client.post(
        url,
        {
            "subject": a.handle,
            "predicate": "causes",
            "object": b.handle,
            "spans": passage.pk,
        },
    )
    assert "Passes its check" in saved.content.decode()
    statement = Statement.objects.get()
    done = client.post(
        reverse("annotation-statement-status", args=[aset.pk, statement.pk]),
        {"to": "complete"},
    )
    assert done.status_code == 200
    statement.refresh_from_db()
    assert statement.status == "complete"
    edit = client.get(reverse("annotation-statement", args=[aset.pk, statement.pk]))
    assert f'value="{a.handle}" selected' in edit.content.decode()


def test_a_template_redraws_the_node_form_and_names_the_node(client, page, assignment):
    from apps.warp.core import warp_identifiers

    aset = assignment.annotation_set
    templates = warp_identifiers.node_templates(services.schema_of(aset))
    template_id = next(k for k, t in templates.items() if len(t.get("vars") or []) == 1)
    var = templates[template_id]["vars"][0]["name"]
    url = reverse("annotation-node-new", args=[aset.pk])
    drawn = client.get(url, {"definition__template": template_id, "name": ""})
    assert f'name="definition__fillers__0__var" value="{var}"' in drawn.content.decode()
    client.post(
        url,
        {
            "entity_term": "TODO:poa",
            "definition__template": template_id,
            "definition__fillers__0__var": var,
            "definition__fillers__0__value": "TODO:poa",
            "definition__fillers__0__label": "Poa",
        },
    )
    node = Node.objects.get()
    assert node.template == template_id and "Poa" in node.name


def test_term_lookup_offline_marks_what_a_slot_cannot_take(client, page, assignment):
    aset = assignment.annotation_set
    url = reverse("annotation-terms", args=[aset.pk])
    found = client.get(
        url, {"target": "CausalNode.entity_term", "q": "a", "online": "0"}
    )
    assert found.status_code == 200 and "candidates" in found.json()
    bad = client.get(url, {"target": "Nope.nothing", "q": "a", "online": "0"})
    assert bad.status_code == 400
    chosen = client.post(
        reverse("annotation-term-select", args=[aset.pk]),
        {"id": "NCBITaxon:9606", "label": "Homo sapiens"},
    )
    assert chosen.json() == {"ok": True}
    aset.refresh_from_db()
    assert aset.selected_terms == [{"id": "NCBITaxon:9606", "label": "Homo sapiens"}]


def test_sidebar_hides_appraisal_collections(page):
    body = page.content.decode()
    assert "/records/new/studies/" in body
    for hidden in ("study_links", "study_appraisals", "appraisal_schemes"):
        assert f"/records/new/{hidden}/" not in body


def test_term_fields_are_not_wrapped_in_label(client, page, assignment):
    import re

    aset = assignment.annotation_set
    html = client.get(reverse("annotation-node-new", args=[aset.pk])).content.decode()
    assert 'class="term-field"' in html
    assert not re.search(
        r"<label[^>]*>(?:(?!</label>).)*class=\"term-field\"", html, re.S
    )


def test_preparing_page_does_not_loop_or_wipe_conversion_errors(
    client, project, people, tmp_path, settings
):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.documents.models import DocumentText
    from apps.projects.models import Assignment, Document

    settings.MEDIA_ROOT = tmp_path
    # Document with neither PDF nor abstract: no refresh loop.
    empty_doc = Document.objects.create(project=project, title="Bare RIS record")
    Assignment.objects.create(
        project=project,
        document=empty_doc,
        annotator=people["annie"],
        assigned_by=people["owner"],
    )
    login(client, people["annie"])
    resp = client.get(reverse("annotate", args=[project.pk, empty_doc.pk]))
    assert resp.status_code == 200
    assert 'http-equiv="refresh"' not in resp.content.decode()
    assert "no PDF and no abstract" in resp.content.decode()

    # Failed PDF conversion: shows error, keeps STATUS_FAILED on GET, retries on POST.
    pdf_doc = Document.objects.create(
        project=project,
        title="Broken PDF",
        pdf_file=SimpleUploadedFile("broken.pdf", b"%PDF-1.4\n"),
    )
    Assignment.objects.create(
        project=project,
        document=pdf_doc,
        annotator=people["annie"],
        assigned_by=people["owner"],
    )
    dt = DocumentText.objects.create(
        document=pdf_doc,
        conversion="docling+font",
        status=DocumentText.STATUS_FAILED,
        error="docling crashed",
    )
    resp = client.get(reverse("annotate", args=[project.pk, pdf_doc.pk]))
    body = resp.content.decode()
    assert 'http-equiv="refresh"' not in body
    assert "docling crashed" in body
    dt.refresh_from_db()
    assert dt.status == DocumentText.STATUS_FAILED and dt.error == "docling crashed"

    retry = client.post(reverse("annotate", args=[project.pk, pdf_doc.pk]))
    assert retry.status_code == 302
    dt.refresh_from_db()
    assert dt.status == DocumentText.STATUS_PENDING and dt.error == ""


def test_span_create_returns_json_422_on_bad_offsets_for_span_select(
    client, page, assignment, document
):
    url = reverse("span-create", args=[document.pk])
    bad = client.post(
        url,
        {"start_char": "not-an-int", "end_char": "10"},
        HTTP_HX_REQUEST="true",
        HTTP_X_SPAN_SELECT="true",
    )
    assert bad.status_code == 422 and bad.json() == {"error": "invalid_offsets"}
    oob = client.post(
        url,
        {"start_char": "0", "end_char": "999999"},
        HTTP_HX_REQUEST="true",
        HTTP_X_SPAN_SELECT="true",
    )
    assert oob.status_code == 422 and oob.json() == {"error": "offsets_out_of_range"}
