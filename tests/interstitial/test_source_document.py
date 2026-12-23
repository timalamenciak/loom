"""RIS inheritance, manual editing, verification and Crossref DOI pull for source_document."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apps.interstitial.engine import paper_store, review_service, source_lookup


def test_normalize_doi_strips_prefixes_and_rejects_bad_input():
    assert source_lookup.normalize_doi("https://doi.org/10.1038/S44185-024-00043-9.") == (
        "10.1038/s44185-024-00043-9"
    )
    assert source_lookup.normalize_doi("doi: 10.1186/s13750-025-00362-9") == (
        "10.1186/s13750-025-00362-9"
    )
    with pytest.raises(ValueError, match="Invalid DOI"):
        source_lookup.normalize_doi("not-a-doi")


def test_from_document_and_merge_converted_preserve_ris_and_warn_on_mismatch():
    ris = source_lookup.from_document(
        {
            "title": "Clean RIS Title",
            "authors": ["Jane Doe", "John Roe"],
            "year": 2024,
            "journal": "Restoration Ecology",
            "doi": "https://doi.org/10.1111/rec.12345",
            "pmid": "38123456",
        },
        source="ris",
    )
    assert ris["record"]["doi"] == "10.1111/rec.12345"
    assert ris["provenance"]["title"]["source"] == "ris"
    assert ris["review"] == "pending"

    converted = {
        "version": source_lookup.VERSION,
        "record": {
            "title": "Garbled OCR Title",
            "doi": "10.9999/wrong.doi",
            "year": 2020,
        },
        "provenance": {"title": {"source": "article"}, "doi": {"source": "article"}},
        "article": {"doi": "10.9999/wrong.doi", "title": "Garbled OCR Title"},
        "crossref": {"matched_on": None, "record": {}, "retrievals": []},
        "warnings": [],
    }
    merged = source_lookup.merge_converted(ris, converted)
    assert merged["record"]["title"] == "Clean RIS Title"
    assert merged["record"]["doi"] == "10.1111/rec.12345"
    assert merged["record"]["year"] == 2024
    assert merged["record"]["pmid"] == "38123456"
    assert any("10.9999/wrong.doi" in w for w in merged["warnings"])


def test_lookup_by_doi_reconciles_crossref_and_keeps_pmid(tmp_path, monkeypatch):
    def fake_by_doi(self, doi):
        assert doi == "10.1038/s44185-024-00043-9"
        return {
            "DOI": "10.1038/s44185-024-00043-9",
            "title": ["Testing LLM Extraction"],
            "author": [{"given": "Andrew", "family": "Gougherty"}],
            "issued": {"date-parts": [[2024, 5, 1]]},
            "container-title": ["npj Biodiversity"],
        }

    monkeypatch.setattr(source_lookup.Crossref, "by_doi", fake_by_doi)
    existing = source_lookup.from_document({"pmid": "99887766"}, source="human")
    res = source_lookup.lookup_by_doi(tmp_path, "10.1038/s44185-024-00043-9", existing=existing)
    assert res["found"] is True
    assert res["record"]["title"] == "Testing LLM Extraction"
    assert res["record"]["authors"] == ["Andrew Gougherty"]
    assert res["record"]["year"] == 2024
    assert res["record"]["journal"] == "npj Biodiversity"
    assert res["record"]["pmid"] == "99887766"
    assert res["provenance"]["title"]["source"] == "crossref"


def _make_service(tmp_path: Path):
    fake_warp = SimpleNamespace(
        provenance=lambda: {"commit": "a" * 40, "schema_version": "0.8.1", "prompt_version": "warp-mode/8"},
        schema=SimpleNamespace(groups=[SimpleNamespace(name="causal", statements_slot="causal_statements")]),
        context=lambda state, profile: None,
    )
    config = {
        "models": {"m": {"model": "m", "backend": "ollama", "base_url": "http://x"}},
        "defaults": {"extract": "m", "annotate": "m", "judge": "none"},
    }
    return review_service.ReviewService(
        config=config,
        store=paper_store.FileStore(tmp_path / "papers"),
        engine=SimpleNamespace(),
        submit=lambda *args: None,
        warp=fake_warp,
    )


def test_review_service_seed_edit_verify_and_crossref(tmp_path, monkeypatch):
    svc = _make_service(tmp_path)
    state = svc.upload("paper.pdf", b"%PDF-1.4\n")
    pid = state["id"]

    seeded = svc.seed_source(
        pid,
        {"title": "RIS Paper", "authors": ["A. Author"], "year": 2023, "journal": "Ecology"},
        source="ris",
    )
    assert seeded["source_document"]["record"]["title"] == "RIS Paper"
    assert seeded["source_document"]["review"] == "pending"

    verified = svc.verify_source(pid, {"version": seeded["version"], "review": "verified"}, by="Tim")
    assert verified["source_document"]["review"] == "verified"
    assert verified["source_document"]["verified_by"] == "Tim"

    edited = svc.update_source(
        pid,
        {"version": verified["version"], "journal": "Conservation Biology", "pmid": "1234567"},
        by="Tim",
    )
    assert edited["source_document"]["record"]["journal"] == "Conservation Biology"
    assert edited["source_document"]["record"]["pmid"] == "1234567"
    assert edited["source_document"]["provenance"]["journal"]["source"] == "human"
    assert edited["source_document"]["review"] == "pending"

    monkeypatch.setattr(
        source_lookup.Crossref,
        "by_doi",
        lambda self, doi: {
            "DOI": doi,
            "title": ["Crossref Title"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "issued": {"date-parts": [[2025]]},
            "container-title": ["Nature"],
        },
    )
    pulled = svc.lookup_source_doi(
        pid, {"version": edited["version"], "doi": "10.1234/test.5"}, by="Tim"
    )
    assert pulled["crossref_found"] is True
    assert pulled["source_document"]["record"]["title"] == "Crossref Title"
    assert pulled["source_document"]["record"]["pmid"] == "1234567"


def test_merge_converted_preserves_crossref_and_ignores_empty_converted():
    existing = {
        "version": source_lookup.VERSION,
        "record": {
            "doi": "10.1038/s44185-024-00043-9",
            "title": "Crossref Authoritative Title",
            "authors": ["Andrew Gougherty"],
            "year": 2024,
            "journal": "npj Biodiversity",
        },
        "provenance": {
            "doi": {"source": "crossref"},
            "title": {"source": "crossref"},
            "authors": {"source": "crossref"},
            "year": {"source": "crossref"},
            "journal": {"source": "crossref"},
        },
        "article": {},
        "crossref": {"matched_on": "doi", "record": {"title": "Crossref Authoritative Title"}, "retrievals": []},
        "warnings": [],
        "review": "pending",
        "history": [],
    }
    # Empty converted dict (e.g. extract_warp returns no source_document) must never wipe existing.
    merged_empty = source_lookup.merge_converted(existing, {})
    assert merged_empty["record"]["title"] == "Crossref Authoritative Title"
    assert merged_empty["crossref"]["matched_on"] == "doi"

    # A later PDF conversion with garbled OCR / empty Crossref must not overwrite Crossref fields.
    converted = {
        "version": source_lookup.VERSION,
        "record": {"title": "OCR Garbage"},
        "provenance": {"title": {"source": "article"}},
        "article": {"title": "OCR Garbage"},
        "crossref": {"matched_on": None, "record": {}, "retrievals": []},
        "warnings": ["No DOI is printed outside the article's reference list."],
    }
    merged = source_lookup.merge_converted(existing, converted)
    assert merged["record"]["title"] == "Crossref Authoritative Title"
    assert merged["record"]["authors"] == ["Andrew Gougherty"]
    assert merged["crossref"]["matched_on"] == "doi"
