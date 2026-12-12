"""Step 8: layered validation, WARP's own readback, fit metrics. Offline.

Ontology identifiers are test fixtures in a 9000000 range.
"""
from __future__ import annotations

import copy

import pytest

from apps.warp.core import warp_assemble as wa
from apps.warp.core import warp_fragment
from apps.warp.core import warp_validate as wv
from apps.warp.core.worker import warp_worker
from tests.interstitial.test_warp_assemble import (
    CREATED,
    HEIGHT,
    PLANTING,
    causal,
    node_grounding,
    paper,
)

SOIL_PH = ("pH of soil", "quality_of_environmental_material", [("quality", "PATO:9000006"),
                                                                ("material", "ENVO:9000007")])
SPECIES = ("Ammophila breviligulata", "taxon", [("taxon", "NCBITaxon:9000008")])
TERMS = ["ELMO:9000001", "ENVO:9000002", "PATO:9000003", "ENVO:9000004", "PATO:9000006", "ENVO:9000007",
         "NCBITaxon:9000008"]
COST = {"handle": "@s2", "group": "cost", "record": {
    "subject": "node:h1", "predicate": "incurs_cost", "object": "total", "scope": "assertional",
    "predicate_qualifiers": {"amount": {"value": 18400, "currency": "USD", "price_year": 2019},
                             "includes_categories": ["unknown"], "phase": "whole_project",
                             "scale": [{"value": 4.2, "unit": "TODO:hectare"}]}}}
TOLERANCE = {"handle": "@s1", "group": "tolerance", "record": {
    "subject": "node:h1", "predicate": "tolerates", "object": "node:h2", "scope": "prototypical",
    "predicate_qualifiers": {"range": {"min": 5.5, "max": 8, "unit": "TODO:pH"}}}}


def finding(fid, sentence=None, status="exact"):
    return {"finding_id": fid, "sentence": sentence or f"Sentence of {fid}.", "attribution": "authors_data",
            "source_span": {"section": "results", "text": f"Quotation of {fid}."},
            "checks": {"span_status": status}}


def make(schema, fid, statements, grounding):
    groups = sorted({s["group"] for s in statements})
    return warp_fragment.build_fragment(schema, paper(), finding(fid), {"fit": "lossy", "residue": [], "statements": statements},
                             {"status": "routed", "groups": groups}, grounding, created=CREATED)


@pytest.fixture(scope="module")
def assembled(warp_070_schema):
    g1 = {**node_grounding(PLANTING, HEIGHT), "selected_terms": [{"id": t} for t in TERMS]}
    g2 = {**node_grounding(SPECIES, SOIL_PH), "selected_terms": [{"id": t} for t in TERMS]}
    fragments = {"f1": make(warp_070_schema, "f1", [causal(), COST], g1),
                 "f2": make(warp_070_schema, "f2", [TOLERANCE], g2)}
    built = wa.build(warp_070_schema, paper(), fragments, model="mock-model")
    return built, {"f1": finding("f1"), "f2": finding("f2")}, {"f1": g1, "f2": g2}


def run(schema, assembled, mutate=None, findings=None):
    built, base_findings, groundings = assembled
    data = copy.deepcopy(built["statement_set"])
    if mutate:
        mutate(data)
    return wv.validate(schema, data, statement_findings=built["statement_findings"],
                       findings=findings or base_findings, groundings=groundings)


def messages(result, check=None):
    return [m for layer in result["layers"] if check in (None, layer["check"]) for m in layer["messages"]
            if m["severity"] == "error"]


def test_a_correct_paper_passes_every_layer(warp_070_schema, assembled):
    result = run(warp_070_schema, assembled)
    assert result["valid"] is True, messages(result)
    assert result["not_run"] == []
    checks = {layer["check"] for layer in result["layers"]}
    assert {"output_schema", "StatementSet", "check_statements", "check_refs", "check_values",
            "check_tolerance", "check_cost", "check_sites", "node_definitions", "identifiers",
            "source_fidelity"} <= checks
    assert all(layer["ran"] and layer["version"] for layer in result["layers"])


def test_default_081_paper_passes_every_layer_and_renders(warp_schema):
    g1 = {**node_grounding(PLANTING, HEIGHT), "selected_terms": [{"id": t} for t in TERMS]}
    fragments = {"f1": make(warp_schema, "f1", [causal()], g1)}
    built = wa.build(warp_schema, paper(), fragments, model="mock-model")
    result = wv.validate(warp_schema, built["statement_set"], statement_findings=built["statement_findings"],
                         findings={"f1": finding("f1")}, groundings={"f1": g1})
    assert result["valid"] is True, messages(result)
    assert result["not_run"] == []
    checks = {layer["check"] for layer in result["layers"]}
    assert {"output_schema", "StatementSet", "check_statements", "check_refs", "check_values",
            "node_definitions", "identifiers", "source_fidelity"} <= checks
    rendered = wv.render(warp_schema, built["statement_set"], {"f1": g1})
    assert rendered["config_problems"] == []
    assert set(rendered["statements"]) == set(built["statement_findings"])


def first_statement(data, slot="causal_statements"):
    return data[slot][0]


@pytest.mark.parametrize("label, mutate, check, words", [
    ("assertion mode", lambda d: first_statement(d).update(direction="supports"),
     "check_statements", "Assertion Mode"),
    ("statement strength is not evidence strength", lambda d: first_statement(d).update(strength="moderate"),
     "check_statements", "strength"),
    ("contribution roles", lambda d: first_statement(d)["contributions"][0].update(role="annotator"),
     "check_statements", "belongs on a record, not a statement"),
    ("causal negation", lambda d: first_statement(d).update(negated=True, causal_language="direct_causal"),
     "check_statements", "negated is true"),
    ("references", lambda d: first_statement(d, "tolerance_statements").update(object="node:missing"),
     "check_refs", "does not resolve"),
    ("cost rule", lambda d: d["cost_statements"][0]["predicate_qualifiers"]["amount"].pop("price_year"),
     "check_cost", "price_year"),
    ("tolerance object kind", lambda d: first_statement(d, "tolerance_statements").update(
        object=d["causal_statements"][0]["object"]), "check_tolerance", "quality_of_environmental_material"),
    ("invalid unit", lambda d: d["cost_statements"][0]["predicate_qualifiers"]["scale"][0].update(unit="kg"),
     "check_values", "not a CURIE"),
    ("evidence direction is required", lambda d: first_statement(d).update(hasEvidenceLines=[
        {"id": "warp:el/x", "type": "EcoEvidenceLine", "evidence_type": "not_stated"}]),
     "StatementSet", "directionOfEvidenceProvided"),
])
def test_each_rule_is_reported_against_its_statement(warp_070_schema, assembled, label, mutate, check, words):
    result = run(warp_070_schema, assembled, mutate)
    assert result["valid"] is False, label
    found = [m for m in messages(result, check) if words in m["message"]]
    assert found, (label, messages(result))
    if check not in ("StatementSet", "check_refs", "check_values"):
        assert found[0]["statement_id"].startswith("warp:statement/") and found[0]["finding_id"] in ("f1", "f2")


def test_criteria_verdict_is_required(warp_070_schema):
    sentence = "Under the standard (version 2) issued by the Province, Site 12 was assessed as degraded in 2018."
    payload = {"fit": "full", "residue": [],
               "nodes": [{"id": "site:h1", "name": "Site 12", "entity_term": "site"}],
               "site_definitions": [{"node": "site:h1", "template": "site", "label": "Site 12",
                                     "geometry_precision": "withheld"}],
               "agents": [{"id": "@agent-1", "name": "the Province"}],
               "criteria_sets": [{"id": "@c1", "operationalizes": "degraded_area", "issued_by": "@agent-1",
                                  "version": "2"}],
               "statements": [{"handle": "@s1", "group": "criteria", "record": {
                   "subject": "site:h1", "predicate": "qualifies_as", "object": "degraded_area",
                   "direction": "supports", "scope": "assertional",
                   "predicate_qualifiers": {"criteria_set": "@c1", "assessed_period": {"start": "2018"}}}}]}
    f = {**finding("f1", sentence), "source_span": {"section": "results", "text": sentence}}
    fragment = warp_fragment.build_fragment(warp_070_schema, paper(), f, payload, {"status": "routed", "groups": ["criteria"]},
                                 node_grounding(), created=CREATED)
    built = wa.build(warp_070_schema, paper(), {"f1": fragment}, model="m")
    ok = wv.validate(warp_070_schema, built["statement_set"], statement_findings=built["statement_findings"],
                     findings={"f1": f})
    assert ok["valid"] is True, messages(ok)
    data = copy.deepcopy(built["statement_set"])
    data["criteria_statements"][0].pop("direction")
    missing = wv.validate(warp_070_schema, data, statement_findings=built["statement_findings"], findings={"f1": f})
    assert missing["valid"] is False


def test_source_fidelity(warp_070_schema, assembled):
    def tamper(data):
        first_statement(data)["original_text"] = "Paraphrased quotation."
        first_statement(data)["statementText"] = "Something the reviewer did not write."
    result = run(warp_070_schema, assembled, tamper)
    found = {m["message"] for m in messages(result, "source_fidelity")}
    assert found == {"original_text is not the verbatim source quotation"}  # f1 holds two statements
    lost = run(warp_070_schema, assembled, findings={"f1": finding("f1", status="not_found"), "f2": finding("f2")})
    assert any("not found in the article" in m["message"] for m in messages(lost, "source_fidelity"))
    single = run(warp_070_schema, assembled,
                 lambda d: first_statement(d, "tolerance_statements").update(statementText="Not reviewed."))
    assert any("not the reviewed sentence" in m["message"] for m in messages(single, "source_fidelity"))


class BrokenWorker:
    def run(self, script, argv):
        raise warp_worker.WorkerError("worker unavailable")


def test_a_validator_that_did_not_run_is_not_a_pass(warp_070_schema, assembled):
    built, findings, groundings = assembled
    result = wv.validate(warp_070_schema, built["statement_set"], statement_findings=built["statement_findings"],
                         findings=findings, groundings=groundings, worker=BrokenWorker())
    assert result["valid"] is None
    assert set(result["not_run"]) == {"check_statements", "check_refs", "check_values", "check_tolerance",
                                      "check_cost", "check_sites", "node_definitions"}
    assert all(layer["ok"] is None for layer in result["layers"] if not layer["ran"])


# --- rendering -------------------------------------------------------------------------------

def test_readback_is_warps_own_and_accounts_for_every_value(warp_070_schema, assembled):
    built, _, groundings = assembled
    rendered = wv.render(warp_070_schema, built["statement_set"], groundings)
    assert rendered["rule"] == "warp-rosetta/2" and rendered["config_problems"] == []
    statements = rendered["statements"]
    assert set(statements) == set(built["statement_findings"])
    for readback in statements.values():
        assert readback["sentence"].endswith(".")
        assert readback["missing"] == []  # every value rendered or set aside with a reason
    tolerance = next(r for r in statements.values() if r["group"] == "tolerance")
    assert any(a["reason"] == "quoted" for a in tolerance["aside"])
    texts = {p["text"] for p in rendered["propositions"].values()}
    assert texts and not texts & {r["sentence"] for r in statements.values()}  # kept distinct
    assert rendered["terms"]["ENVO:9000007"]["source"] == "retrieved"
    assert all(term["label"] is None or isinstance(term["label"], str) for term in rendered["terms"].values())


def test_renderer_failure_is_raised_not_hidden(warp_070_schema, assembled):
    class NoTask:
        def task(self, name, **args):
            raise warp_worker.WorkerError("task render failed: boom")
    with pytest.raises(warp_worker.WorkerError, match="boom"):
        wv.render(warp_070_schema, assembled[0]["statement_set"], worker=NoTask())


# --- fit metrics -------------------------------------------------------------------------------

def test_metrics_distinguish_structure_wording_prose_and_omission(warp_schema):
    g = {**node_grounding(PLANTING, HEIGHT), "selected_terms": [{"id": t} for t in TERMS], "unresolved": []}
    structured = make(warp_schema, "f1", [causal()], g)
    metrics = wv.fit_metrics(warp_schema, structured, valid=True, grounding=g,
                             versions={"prompt": "warp-mode/1"})
    assert metrics["computed_fit"] == "full"
    assert metrics["counts"]["wording_provenance"] >= 3  # sentence and quotation are not residue
    assert metrics["counts"]["prose"] == 0 and metrics["by_group"]["causal"]["structured"] >= 3
    prose = make(warp_schema, "f1", [causal(comparator=[{"comparator_description": "unplanted plots"}])], g)
    prose_metrics = wv.fit_metrics(warp_schema, prose, valid=True, grounding=g)
    assert prose_metrics["computed_fit"] == "lossy" and prose_metrics["counts"]["prose"] == 1
    dropped = copy.deepcopy(structured)
    dropped["residue"] = [{"text": "after two seasons", "placed_in": "dropped", "label": "timing"}]
    assert wv.fit_metrics(warp_schema, dropped, valid=True, grounding=g)["computed_fit"] == "lossy"
    assert wv.fit_metrics(warp_schema, structured, valid=False, grounding=g)["computed_fit"] == "lossy"
    unresolved = {**g, "unresolved": [{"label": "x", "target": "t"}]}
    assert wv.fit_metrics(warp_schema, structured, valid=True, grounding=unresolved)["counts"][
        "unresolved_terminology"] == 1


def test_metrics_compare_only_within_versions(warp_schema):
    g = {**node_grounding(PLANTING, HEIGHT), "selected_terms": [{"id": t} for t in TERMS]}
    fragment = make(warp_schema, "f1", [causal()], g)
    one = wv.fit_metrics(warp_schema, fragment, valid=True, grounding=g, versions={"prompt": "warp-mode/1"})
    two = wv.fit_metrics(warp_schema, fragment, valid=True, grounding=g, versions={"prompt": "warp-mode/2"})
    assert wv.aggregate([one, one])["computed_fit"] == {"full": 2}
    with pytest.raises(ValueError, match="not comparable"):
        wv.aggregate([one, two])


def test_full_validation_of_a_fragment(warp_070_schema):
    g = {**node_grounding(PLANTING, HEIGHT), "selected_terms": [{"id": t} for t in TERMS], "unresolved": []}
    fragment = make(warp_070_schema, "f1", [causal(), COST], g)
    result = wv.validate_fragment(warp_070_schema, paper(), finding("f1"), fragment, g, model="m")
    assert result["valid"] is True, result
    broken = copy.deepcopy(fragment)
    broken["records"]["cost_statements"][0]["predicate_qualifiers"]["amount"].pop("price_year")
    result = wv.validate_fragment(warp_070_schema, paper(), finding("f1"), broken, g, model="m")
    assert result["valid"] is False and result["errors"]
