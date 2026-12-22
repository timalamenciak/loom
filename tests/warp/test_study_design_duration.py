"""Tests for study duration auto-calculation and Study Data field help."""

from __future__ import annotations

from apps.interstitial.engine import warp_design
from apps.warp.core import study_design


def test_compute_duration_months_formats():
    assert study_design.compute_duration_months("2007-06", "2009-07") == 26.0
    assert study_design.compute_duration_months("2008-01", "2008-01") == 1.0
    assert study_design.compute_duration_months("2020-01-01", "2020-07-01") == 6.0
    assert study_design.compute_duration_months("2009-07", "2007-06") is None
    assert study_design.compute_duration_months("2007", "2009") is None
    assert study_design.compute_duration_months(None, "2009-07") is None


def test_study_field_help_covers_every_pass1_field():
    missing = set(warp_design.STUDY_FIELDS) - set(study_design.STUDY_FIELD_HELP)
    assert not missing, f"Missing help entries for: {missing}"


def test_enrich_study_pass0_auto_calculates_and_respects_manual_override():
    design = warp_design.manual_container()
    warp_design.update(
        design,
        {
            "studies": [
                {
                    "study_id": "@study-1",
                    "fields": {
                        "study_period_start": "2007-06",
                        "study_period_end": "2009-07",
                    },
                }
            ]
        },
        by="tester",
    )
    study = design["studies"][0]
    assert study["derived"]["computed_duration_months"] == 26.0
    assert study["fields"]["study_duration_months"]["value"] == 26.0
    assert study["fields"]["study_duration_months"]["auto_calculated"] is True

    # Explicit manual override is preserved even after re-enrichment.
    warp_design.update(
        design,
        {
            "studies": [
                {
                    "study_id": "@study-1",
                    "fields": {"study_duration_months": 12},
                }
            ]
        },
        by="tester",
    )
    assert study["fields"]["study_duration_months"]["value"] == 12.0
    assert study["fields"]["study_duration_months"]["auto_calculated"] is False


def test_for_extract_propagates_verified_design_facts():
    state = {"design": None}
    assert "None verified" in warp_design.for_extract(state)
    design = warp_design.manual_container()
    design["summary"] = (
        "Three Alberta sites with high (1 kg/m2) and low (0.5 kg/m2) straw."
    )
    design["review"] = "verified"
    design["studies"][0]["review"] = "verified"
    state["design"] = design
    out = warp_design.for_extract(state)
    assert "1 kg/m2" in out
