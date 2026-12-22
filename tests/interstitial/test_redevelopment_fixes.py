"""Regression tests for Phase 0 & Phase 2 fixes uncovered by the Desserud (2013) audit."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.interstitial.engine import (
    model_support,
    warp_export,
    warp_grounding,
)
from apps.warp.core import warp_adapter, warp_fragment, warp_snapshot, warp_terms


def _any_snapshot():
    root = Path(__file__).resolve().parents[2] / "config" / "warp" / "snapshots"
    for commit in (
        "3b2d0153adc67906b59876bc7fa9cd8ce6e89c22",
        "711ae33e5c21d1d47b9309d2fa74e99a6fb7dfda",
    ):
        if (root / commit).is_dir():
            return warp_snapshot.load(commit=commit)
    pytest.skip("No local WARP snapshot available")


def test_ecoskos_prefix_does_not_trigger_missing_provider_error():
    assert "ecoskos" in warp_terms.NOT_SEARCHED


def test_normalize_folds_elsevier_ocr_equals_and_soft_hyphen():
    ocr = "pH (r\u00b2 \u00bc 0.52, p < 0.001) and roto\u00adtilled"
    clean = "pH (r2 = 0.52, p < 0.001) and rototilled"
    assert model_support.normalize(ocr) == model_support.normalize(clean)


def test_build_fragment_refuses_empty_statement_shells():
    schema = warp_adapter.open_schema(_any_snapshot())
    state = {"id": "p1", "filename": "paper.pdf", "source_document": {"record": {"title": "T", "year": 2013}}}
    finding = {
        "finding_id": "f22",
        "sentence": "Disturbed soil caused reduced recovery rate of Festuca hallii.",
        "source_span": {"text": "Negative effects were confirmed.", "section": "discussion"},
        "attribution": "authors_data",
    }
    grounding = {
        "node_drafts": [
            {"id": "node:h1", "name": "disturbed soil", "entity_type": "environmental_variable", "entity_term": "ENVO:00001998"},
            {"id": "node:h2", "name": "Festuca hallii recovery rate", "entity_type": "taxon", "entity_term": "NCBITaxon:1234500"},
        ],
        "node_definitions": [],
    }
    payload = {
        "statements": [
            {
                "handle": "@s1",
                "group": "causal",
                "record": {
                    "subject": "node:h1",
                    "predicate": "causes",
                    "object": "node:h2",
                    "scope": "assertional",
                },
            },
            {"handle": "@s2", "group": "causal", "record": {}},
            {"handle": "@s3", "group": "causal", "record": {}},
        ],
        "fit": "full",
        "residue": [],
    }
    frag = warp_fragment.build_fragment(
        schema,
        state,
        finding,
        payload,
        {"status": "routed", "groups": ["causal"]},
        grounding,
        created="2026-12-22T00:00:00+00:00",
    )
    assert len(frag["records"]["causal_statements"]) == 1
    assert len(frag["refused"]) == 2
    assert "empty CausalStatement shell" in frag["refused"][0]["reason"]


def test_grounder_enforces_template_entity_type_and_evidence_fallback(tmp_path):
    schema = warp_adapter.open_schema(_any_snapshot())

    class FakeGateway:
        def search(self, concept, target=None):
            if "Festuca" in concept["label"]:
                return {
                    "candidates": [
                        {
                            "id": "NCBITaxon:1234500",
                            "iri": "http://purl.obolibrary.org/obo/NCBITaxon_1234500",
                            "label": "Festuca hallii",
                            "definition": "",
                            "provider": "ols",
                            "kind": "class",
                        }
                    ],
                    "errors": [],
                    "searched": [],
                }
            return {"candidates": [], "errors": [], "searched": []}

    class FakeCaller:
        def call(self, stage, system, user, out_schema, label=""):
            if stage == "reconcile":
                return (
                    {
                        "decisions": [
                            {
                                "item_id": "0",
                                "action": "hold",
                                "target_id": "",
                                "reason": "no match",
                            },
                            {
                                "item_id": "1",
                                "action": "match",
                                "target_id": "NCBITaxon:1234500",
                                "reason": "exact taxon",
                            },
                        ]
                    },
                    {"attempts": 1},
                )
            raise AssertionError(f"unexpected stage {stage}")

    extra_called = []

    def fake_extra(concept, target, prefixes):
        extra_called.append(concept["label"])
        return []

    grounder = warp_grounding.WarpGrounder(
        tmp_path,
        FakeCaller(),
        {"model": "fake"},
        schema,
        gateway=FakeGateway(),
        extra_search=fake_extra,
    )
    finding = {
        "finding_id": "f41",
        "sentence": "Festuca hallii leaf length increased.",
        "source_span": {"text": "leaf length increased", "section": "results"},
    }
    # Deliberately give wrong entity_type ('environmental_variable' instead of 'taxon')
    # and paraphrased evidence_text so label fallback is exercised.
    plan = {
        "nodes": [
            {
                "handle": "n1",
                "label": "Festuca hallii leaf length",
                "entity_type": "environmental_variable",
                "template": "attribute_of_population",
                "fillers": [
                    {
                        "var": "attribute",
                        "label": "leaf length",
                        "definition": "length of leaves",
                        "kind": "quality",
                        "evidence_text": "length of leaves (paraphrased)",
                    },
                    {
                        "var": "taxon",
                        "label": "Festuca hallii",
                        "definition": "rough fescue",
                        "kind": "taxon",
                        "evidence_text": "F. hallii (abbreviated)",
                    },
                ],
            }
        ],
        "terms": [],
    }
    res = grounder.ground(finding, plan=plan)
    # Fallback matched both labels in sentence, so extra_search ran for both!
    assert "leaf length" in extra_called
    assert "Festuca hallii" in extra_called
    # entity_type was forced to template's expected camo_entity_type ('taxon')!
    assert res["node_drafts"][0]["entity_type"] == "taxon"
    assert any(t["id"] == "NCBITaxon:1234500" for t in res["selected_terms"])


def test_export_error_explains_accepted_findings_excluded_for_gaps():
    class FakePipeline:
        def assemble(self, state, **kwargs):
            return {
                "statement_set": None,
                "skipped": [
                    {"finding_id": "f3", "status": "accepted", "reasons": ["unresolved term gaps"]}
                ],
            }

    with pytest.raises(warp_export.ExportError) as exc:
        warp_export.statement_export(FakePipeline(), {})
    assert "1 accepted annotation(s) were excluded due to unresolved term gaps" in str(exc.value)
