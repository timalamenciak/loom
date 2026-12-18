"""Pass 1 structured EcoStudy workflow: extract, edit, Pass 0 enrichment,
study-only assembly/export, and pilot evaluation metrics."""

from __future__ import annotations

import pytest

from apps.interstitial.engine import warp_design, warp_export
from apps.interstitial.engine.research import study_pilot_eval
from tests.interstitial.test_review_service import make_service


def test_pass1_study_only_convert_extract_verify_and_export(tmp_path):
    from apps.interstitial.engine import warp_pipeline
    from apps.warp.core import warp_snapshot

    commit = "3b2d0153adc67906b59876bc7fa9cd8ce6e89c22"
    try:
        snapshot = warp_snapshot.load(commit=commit)
    except warp_snapshot.SnapshotError:
        pytest.skip("WARP 0.8.1 snapshot not acquired")

    warp = warp_pipeline.WarpPipeline(snapshot)
    service = make_service(tmp_path, snapshot)
    service.warp = warp

    # Upload and convert in Pass 1 mode WITHOUT choosing a predicate group.
    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    pid = state["id"]
    service.start(pid, "convert", {"version": state["version"], "pass1_only": True})
    state = service.document(pid)
    assert state["sections"]

    # Extract study design (structured EcoStudy + context facts).
    service.start(pid, "design", {"version": state["version"]})
    state = service.document(pid)
    studies = state["design"]["studies"]
    assert len(studies) == 1
    assert studies[0]["derived"]["study_design"] == "randomised_control_impact"

    # Edit Pass 1 fields (country, province, printed coordinates, before-period) + verify.
    state = service.review_design(
        pid,
        {
            "version": state["version"],
            "studies": [
                {
                    "study_id": "@study-1",
                    "label": "Coastal dune fencing experiment",
                    "fields": {
                        "study_country": "Canada",
                        "study_state_or_province": "Ontario",
                        "printed_coordinates": "43°15'51\"N, 79°51'12\"W",
                        "study_period_start": "2021",
                        "study_period_end": "2023",
                        "has_before_period": "yes",
                        "units_lost": "unclear",
                    },
                    "review": "verified",
                }
            ],
        },
        by="Tim",
    )
    study = state["design"]["studies"][0]
    assert study["review"] == "verified"
    assert study["derived"]["place"] == "ISO3166-2:CA-ON"
    assert len(study["derived"]["study_coordinates"]) == 1
    assert study["derived"]["study_design"] == "randomised_before_after_control_impact"

    # Assemble & export study-only StatementSet (0 statements, 1 verified EcoStudy).
    data, assembly = warp_export.statement_export(
        warp, service.store.read(pid), reviewer="Tim"
    )
    assert assembly["validation"]["valid"] is True
    ss = assembly["statement_set"]
    assert len(ss["studies"]) == 1
    exported = ss["studies"][0]
    assert exported["id"].startswith("warp:study/")
    assert exported["study_design"] == "randomised_before_after_control_impact"
    assert exported["place"] == ["ISO3166-2:CA-ON"]
    assert data.startswith(b"id: warp:statementset/")

    # Pilot evaluation metrics over the verified state.
    report = study_pilot_eval.evaluate_states([service.store.read(pid)])
    assert report["studies_evaluated"] == 1
    assert report["coordinates"]["printed"] == 1
    assert report["coordinates"]["parsed_cleanly"] == 1
    assert report["fields"]["has_before_period"]["edited"] == 1
    assert report["fields"]["has_comparator"]["exact_match"] == 1


def test_manual_study_creation_without_llm_and_add_remove(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    state = service.upload("manual.pdf", b"%PDF-1.4\nfixture")
    pid = state["id"]
    state = service.review_design(
        pid, {"version": state["version"], "add_study": True}, by="Tim"
    )
    assert len(state["design"]["studies"]) == 1
    state = service.review_design(
        pid, {"version": state["version"], "add_study": True}, by="Tim"
    )
    assert len(state["design"]["studies"]) == 2
    state = service.review_design(
        pid, {"version": state["version"], "remove_study": "@study-2"}, by="Tim"
    )
    assert len(state["design"]["studies"]) == 1
    assert warp_design.verified_studies(state) == []
