"""Pass 0 deterministic helpers (coordinates, ISO 3166-2, study design preview,
dataset DOIs) and EcoStudy assembly + derive_studies integration."""

from __future__ import annotations

import pytest

from apps.warp.core import (
    coordinates,
    places,
    study_design,
    warp_adapter,
    warp_assemble,
    warp_snapshot,
)


def test_parse_coordinates_dms_ddm_decimal_and_bbox():
    dms = coordinates.parse_coordinates("43°15'51\"N, 79°51'12\"W (120 m)")
    assert not dms["warnings"]
    assert len(dms["coordinates"]) == 1
    assert dms["coordinates"][0]["latitude"] == pytest.approx(43.264167, abs=1e-4)
    assert dms["coordinates"][0]["longitude"] == pytest.approx(-79.853333, abs=1e-4)
    assert dms["coordinates"][0]["elevation_m"] == 120.0

    ddm = coordinates.parse_coordinates("43°15.85' N, 79°51.20' W")
    assert not dms["warnings"]
    assert ddm["coordinates"][0]["latitude"] == pytest.approx(43.264167, abs=1e-3)
    assert ddm["coordinates"][0]["longitude"] == pytest.approx(-79.853333, abs=1e-3)

    signed = coordinates.parse_coordinates("43.2642, -79.9192")
    assert signed["coordinates"] == [{"latitude": 43.2642, "longitude": -79.9192}]

    bbox = coordinates.parse_coordinates("43.1°N to 43.5°N, 79.8°W to 79.2°W")
    assert len(bbox["coordinates"]) == 1
    assert bbox["coordinates"][0]["bbox_south"] == 43.1
    assert bbox["coordinates"][0]["bbox_north"] == 43.5
    assert bbox["coordinates"][0]["bbox_west"] == -79.8
    assert bbox["coordinates"][0]["bbox_east"] == -79.2

    bad = coordinates.parse_coordinates("near the northern river bend")
    assert bad["coordinates"] == []
    assert bad["warnings"]


def test_resolve_iso3166_2_country_and_subdivision():
    assert places.resolve_iso3166_2("Canada", "Ontario") == "ISO3166-2:CA-ON"
    assert places.resolve_iso3166_2("United States", "California") == "ISO3166-2:US-CA"
    assert places.resolve_iso3166_2("USA", "NY") == "ISO3166-2:US-NY"
    assert places.resolve_iso3166_2("Brazil", "São Paulo") == "ISO3166-2:BR-SP"
    assert places.resolve_iso3166_2("France", "Unknown Valley") == "ISO3166-2:FR"
    assert places.resolve_iso3166_2(None, "Ontario") == "ISO3166-2:CA-ON"
    assert places.resolve_iso3166_2("Atlantis", None) is None


def test_derive_study_design_preview_matches_warp_rule():
    assert (
        study_design.derive_study_design_preview(
            {"has_comparator": "yes", "has_before_period": "yes", "randomised": "yes"}
        )
        == "randomised_before_after_control_impact"
    )
    assert (
        study_design.derive_study_design_preview(
            {"has_comparator": "yes", "has_before_period": "no", "randomised": "no"}
        )
        == "control_impact"
    )
    assert (
        study_design.derive_study_design_preview(
            {"has_comparator": "no", "has_before_period": "yes", "randomised": "no"}
        )
        == "before_after"
    )
    assert (
        study_design.derive_study_design_preview(
            {"has_comparator": "no", "has_before_period": "no", "randomised": "yes"}
        )
        == "other"
    )
    assert (
        study_design.derive_study_design_preview(
            {
                "has_comparator": "yes",
                "has_before_period": "unclear",
                "randomised": "yes",
            }
        )
        is None
    )


def test_extract_dataset_dois_skips_references_and_article_doi():
    md = (
        "# Title\n"
        "Article DOI: 10.1111/rec.10001.\n"
        "## Methods\n"
        "Data archived on Dryad (10.5061/dryad.abc123).\n"
        "## References\n"
        "Smith 2020. 10.1111/other.99999. Dryad 10.5061/dryad.citedonly.\n"
        "## Data Availability\n"
        "All data are available at https://doi.org/10.5281/zenodo.7654321.\n"
    )
    found = study_design.extract_dataset_dois(md, exclude_dois=["10.1111/rec.10001"])
    assert found == ["10.5061/dryad.abc123", "10.5281/zenodo.7654321"]


def test_study_only_assembly_mints_id_and_derives_study_design():
    commit = "3b2d0153adc67906b59876bc7fa9cd8ce6e89c22"
    try:
        snapshot = warp_snapshot.load(commit=commit)
    except warp_snapshot.SnapshotError:
        pytest.skip("WARP 0.8.1 snapshot not acquired")
    schema = warp_adapter.open_schema(snapshot)
    assert "derive_studies" in schema.derivation_plan.scripts

    state = {
        "id": "abcdef0123456789abcdef0123456789",
        "filename": "murphy2005.pdf",
        "source_document": {
            "record": {
                "title": "Murphy 2005 Test",
                "doi": "10.1111/rec.2005",
                "year": 2005,
                "authors": ["Stephen Murphy"],
            }
        },
    }
    study = {
        "id": "@study-1",
        "label": "Murphy 2005 plots",
        "study_country": "Canada",
        "study_state_or_province": "Ontario",
        "place": ["ISO3166-2:CA-ON"],
        "study_period": {"start": "2001", "end": "2004"},
        "has_comparator": "yes",
        "has_before_period": "yes",
        "randomised": "yes",
        "treatments_applied": "yes",
        "units_lost": "unclear",
        "inferential_statistics": "yes",
        "_verified": True,
        "_model": "gemma4:31b",
    }
    built = warp_assemble.build(
        schema,
        state,
        {},
        reviewer="Tim",
        studies=[study],
    )
    ss = built["statement_set"]
    assert len(ss["studies"]) == 1
    out_study = ss["studies"][0]
    assert out_study["id"] == "warp:study/doi-10.1111-rec.2005/s1"
    assert out_study["reportedIn"] == ["warp:doc/doi-10.1111-rec.2005"]
    assert out_study["study_design"] == "randomised_before_after_control_impact"
    assert out_study["canonical_study"] == out_study["id"]
    assert "warp-study-design/1" in out_study["derived_by"]
    # Model credited as annotator, human credited as reviewer in recordMetadata.
    roles = {c["role"] for c in out_study["recordMetadata"]["contributions"]}
    assert roles == {"annotator", "reviewer"}
    # LinkML closed-world validation passes on a study-only StatementSet!
    inspected = schema.inspect(ss)
    assert inspected.valid is True, inspected.validation_messages
