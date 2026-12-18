"""Django view & service integration tests for RIS inheritance, editable/verifiable
Source document + Crossref pull, DocumentBibliographyView, and Pass 1 study-only
project submission + Pass 2 reopening."""

from __future__ import annotations

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.interstitial import services
from apps.interstitial.engine import source_lookup
from apps.projects.models import AnnotationPass, Assignment, Document
from apps.projects.services import assign_document
from tests.interstitial.test_loom_workflow import (  # noqa: F401
    PDF,
    people,
    project,
    service,
    warp_engine,
)


@pytest.mark.django_db
def test_ris_source_is_inherited_verified_edited_and_pulled_via_api(
    client, people, project, service, monkeypatch  # noqa: F811
):
    doc = Document.objects.create(
        project=project,
        source=Document.SOURCE_RIS_IMPORT,
        title="Clean RIS Study",
        authors=["Jane Doe", "John Roe"],
        year=2024,
        journal="Restoration Ecology",
        doi="10.1111/rec.55555",
        pmid="39001122",
        pdf_file=SimpleUploadedFile("ris.pdf", PDF, content_type="application/pdf"),
    )
    assignment = assign_document(project, doc, people["writer"], people["owner"])
    paper = services.open_paper(assignment, people["writer"])

    # Inherited RIS fields are immediately present on the interstitial paper.
    client.force_login(people["writer"])
    doc_url = reverse("interstitial-api-document", args=[assignment.pk, paper.identifier])
    state = client.get(doc_url).json()
    assert state["source_document"]["record"]["title"] == "Clean RIS Study"
    assert state["source_document"]["record"]["pmid"] == "39001122"
    assert state["source_document"]["provenance"]["title"]["source"] == "ris"

    # One-click verify on inherited RIS record.
    verify_url = reverse(
        "interstitial-api-source", args=[assignment.pk, paper.identifier, "verify"]
    )
    resp = client.post(
        verify_url,
        data=json.dumps({"version": state["version"], "review": "verified"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    state = resp.json()
    assert state["source_document"]["review"] == "verified"

    # Edit source field via PATCH and confirm sync back to Loom Document.
    source_url = reverse("interstitial-api-source", args=[assignment.pk, paper.identifier])
    resp = client.patch(
        source_url,
        data=json.dumps(
            {
                "version": state["version"],
                "journal": "Journal of Applied Ecology",
                "year": 2025,
            }
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    state = resp.json()
    doc.refresh_from_db()
    assert doc.journal == "Journal of Applied Ecology"
    assert doc.year == 2025
    assert state["source_document"]["review"] == "pending"

    # Pull from Crossref by DOI via API.
    monkeypatch.setattr(
        source_lookup.Crossref,
        "by_doi",
        lambda self, doi: {
            "DOI": doi,
            "title": ["Crossref Canonical Title"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "issued": {"date-parts": [[2026]]},
            "container-title": ["Nature Ecology & Evolution"],
        },
    )
    cr_url = reverse(
        "interstitial-api-source", args=[assignment.pk, paper.identifier, "crossref"]
    )
    resp = client.post(
        cr_url,
        data=json.dumps({"version": state["version"], "doi": "10.1038/s41559-026-0001-1"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["crossref_found"] is True
    doc.refresh_from_db()
    assert doc.title == "Crossref Canonical Title"
    assert doc.doi == "10.1038/s41559-026-0001-1"
    assert doc.pmid == "39001122"
    assert AuditEvent.objects.filter(action="document.bibliography").exists()


@pytest.mark.django_db
def test_document_detail_bibliography_edit_and_crossref(
    client, people, project, monkeypatch  # noqa: F811
):
    doc = Document.objects.create(
        project=project, source=Document.SOURCE_PDF_UPLOAD, title="paper.pdf"
    )
    url = reverse("document-bibliography", args=[project.pk, doc.pk])

    # Outsider refused.
    client.force_login(people["outsider"])
    assert client.post(url, {"action": "save", "title": "Hack"}).status_code == 403

    # Admin edits manually.
    client.force_login(people["owner"])
    resp = client.post(
        url,
        {
            "action": "save",
            "title": "Edited Title",
            "authors": "First Author\nSecond Author",
            "year": "2022",
            "journal": "Ecology",
            "doi": "https://doi.org/10.1111/eco.999",
            "pmid": "12345678",
        },
    )
    assert resp.status_code == 302
    doc.refresh_from_db()
    assert doc.title == "Edited Title"
    assert doc.authors == ["First Author", "Second Author"]
    assert doc.doi == "10.1111/eco.999"
    assert doc.pmid == "12345678"

    # Admin pulls from Crossref by DOI.
    monkeypatch.setattr(
        source_lookup.Crossref,
        "by_doi",
        lambda self, doi: {
            "DOI": doi,
            "title": ["Pulled Title"],
            "author": [{"given": "Charles", "family": "Darwin"}],
            "issued": {"date-parts": [[1859]]},
            "container-title": ["John Murray"],
        },
    )
    resp = client.post(url, {"action": "crossref", "doi": "10.5962/bhl.title.68064"})
    assert resp.status_code == 302
    doc.refresh_from_db()
    assert doc.title == "Pulled Title"
    assert doc.year == 1859


@pytest.mark.django_db
def test_pass1_study_submission_review_and_reopen_for_pass2(
    client, people, project, service  # noqa: F811
):
    project.annotation_pass = AnnotationPass.PASS1_STUDY
    project.save(update_fields=["annotation_pass"])

    doc = Document.objects.create(
        project=project,
        source=Document.SOURCE_PDF_UPLOAD,
        title="Dune study",
        pdf_file=SimpleUploadedFile("dune.pdf", PDF, content_type="application/pdf"),
    )
    assignment = assign_document(project, doc, people["writer"], people["owner"])
    paper = services.open_paper(assignment, people["writer"])

    client.force_login(people["writer"])
    cfg = client.get(reverse("interstitial-api-config", args=[assignment.pk])).json()
    assert cfg["annotation_pass"] == AnnotationPass.PASS1_STUDY

    # Submission blocked until a study is verified.
    submit_url = reverse("interstitial-submit", args=[assignment.pk])
    client.post(submit_url)
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_IN_PROGRESS

    # Add & verify one study record (0 sentences).
    doc_url = reverse("interstitial-api-document", args=[assignment.pk, paper.identifier])
    state = client.get(doc_url).json()
    design_url = reverse("interstitial-api-design", args=[assignment.pk, paper.identifier])
    state = client.post(
        design_url,
        data=json.dumps({"version": state["version"], "add_study": True}),
        content_type="application/json",
    ).json()
    state = client.post(
        design_url,
        data=json.dumps(
            {
                "version": state["version"],
                "studies": [
                    {
                        "study_id": "@study-1",
                        "label": "Dune plots",
                        "fields": {
                            "study_country": "Canada",
                            "has_comparator": "yes",
                            "has_before_period": "yes",
                            "randomised": "yes",
                        },
                        "review": "verified",
                    }
                ],
            }
        ),
        content_type="application/json",
    ).json()
    assert state["design"]["studies"][0]["review"] == "verified"

    # Submit succeeds with 0 sentences in Pass 1 mode!
    client.post(submit_url)
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_SUBMITTED
    assert assignment.pass_status["pass1_study"] == "submitted"
    assert assignment.pass_status["pass2_statements"] == "not_started"

    # Reviewer marks reviewed, then project upgrades to Pass 2 and reviewer reopens.
    client.force_login(people["checker"])
    decision_url = reverse("interstitial-review-decision", args=[assignment.pk])
    client.post(decision_url, {"decision": "reviewed"})
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_REVIEWED
    assert assignment.pass_status["pass1_study"] == "reviewed"

    project.annotation_pass = AnnotationPass.PASS2_STATEMENTS
    project.save(update_fields=["annotation_pass"])
    client.post(decision_url, {"decision": "reopen_pass2"})
    assignment.refresh_from_db()
    assert assignment.status == Assignment.STATUS_IN_PROGRESS
    assert assignment.pass_status["pass1_study"] == "reviewed"
    assert assignment.pass_status["pass2_statements"] == "in_progress"
