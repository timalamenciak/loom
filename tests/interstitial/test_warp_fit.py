"""Step 6: fitting statements, evidence and provenance. Mocked model responses only.

Ontology identifiers here are test fixtures in a 9000000 range.
"""
from __future__ import annotations

import copy

import pytest

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import review_state as rs
from apps.interstitial.engine import warp_fit as wf
from apps.warp.core import warp_fragment


def state():
    return {"format": rs.STATE_FORMAT, "id": "a" * 32, "filename": "dune.pdf", "citation": "Dune paper",
            "source_document": {"record": {"doi": "10.9999/dune", "title": "Restoring a dune",
                                           "authors": ["A. Author", "B. Author"], "year": 2019,
                                           "journal": "Journal of Dunes",
                                           "study_period_start": "2017"},
                                "provenance": {"journal": {"source": "crossref"},
                                               "study_period_start": {"source": "article"}}},
            "findings": []}


def finding(sentence, quotation=None, kind="result", attribution="authors_data", **extra):
    return {"finding_id": "f1", "sentence": sentence, "kind": kind, "attribution": attribution,
            "source_span": {"section": "results", "text": quotation or sentence},
            "revision": 0, "review": "verified", **extra}


def grounding(*nodes, terms=()):
    return {"version": "warp-grounding/1", "status": "complete", "warnings": [], "unresolved": [],
            "node_drafts": [{"id": f"node:h{i}", "name": n, "entity_term": n} for i, n in enumerate(nodes, 1)],
            "node_definitions": [], "selected_terms": [{"id": t} for t in terms], "slot_values": [],
            "calls": []}


def fitter(warp_schema, route, fit, seen=None):
    def route_handler(user):
        return copy.deepcopy(route)

    def fit_handler(user):
        if seen is not None:
            seen.append(user)
        return copy.deepcopy(fit)

    caller = support.MockCaller({"route": route_handler, "fit": fit_handler})
    return wf.WarpFitter(warp_schema, caller, {"backend": "anthropic", "model": "mock-model"})


def routed(*groups):
    return {"status": "routed", "groups": list(groups), "reason": "test"}


def statements(envelope, slot):
    return envelope["fragment"]["records"].get(slot, [])


def assert_valid(envelope):
    validation = envelope["validation"]
    assert validation["valid"] is True, validation
    return validation


# --- causal --------------------------------------------------------------------------

CAUSAL_SENTENCE = ("Planting Ammophila breviligulata at 4 culms per square metre increased mean dune height "
                   "by 0.4 m (95% CI 0.2 to 0.6; p = 0.01, ANOVA) relative to unplanted plots, "
                   "two growing seasons after planting.")
CAUSAL_FIT = {
    "fit": "lossy",
    "statements": [{"handle": "@s1", "group": "causal", "record": {
        "subject": "node:h1", "predicate": "causes", "object": "node:h2",
        "scope": "assertional", "modality": "observed", "causal_language": "direct_causal",
        "dose": {"numeric_value": 4, "unit_text": "culms per square metre",
                 "verbatim": "4 culms per square metre"},
        "comparator": [{"status": "explicitly_asserted", "comparator_type": "untreated_control",
                        "comparator_description": "unplanted plots",
                        "comparator_dose": {"numeric_value": 0, "verbatim": "unplanted"}}],
        "temporal_extent": {"time_since_intervention_months": 24,
                            "time_since_intervention_text": "two growing seasons after planting"},
        "predicate_qualifiers": {"effect_strength": {
            "status": "explicitly_asserted", "quantitative_value": "0.4 m", "quantitative_numeric": 0.4,
            "effect_metric": "raw_mean_difference", "interval_lower": 0.2, "interval_upper": 0.6,
            "interval_level": 0.95, "interval_type": "confidence", "significance": "significant",
            "p_value": 0.01, "analysis_method": "anova"}},
        # Things the model may not write:
        "direction": "supports", "strength": "moderate", "proposition": "warp:prop/abc123abc123",
        "original_text": "made up", "contributions": [{"role": "author", "contributor": "orcid:1"}]}}],
    "residue": [{"text": "mean", "placed_in": "quantitative_value", "label": "summary statistic"}],
}


def test_faithful_causal_fit(warp_schema):
    run = fitter(warp_schema, routed("causal"), CAUSAL_FIT)
    f = finding(CAUSAL_SENTENCE)
    envelope = run.annotate(state(), f, grounding("planting of Ammophila breviligulata", "dune height"))
    assert envelope["error"] is None
    assert_valid(envelope)
    statement = statements(envelope, "causal_statements")[0]
    assert statement["dose"]["numeric_value"] == 4
    assert statement["comparator"][0]["comparator_dose"]["numeric_value"] == 0
    strength = statement["predicate_qualifiers"]["effect_strength"]
    assert (strength["interval_lower"], strength["interval_upper"], strength["significance"],
            strength["p_value"], strength["analysis_method"]) == (0.2, 0.6, "significant", 0.01, "anova")
    assert statement["temporal_extent"]["time_since_intervention_months"] == 24
    # What code writes, from facts it holds.
    assert statement["statementText"] == CAUSAL_SENTENCE
    assert statement["original_text"] == CAUSAL_SENTENCE
    assert statement["source_spans"] == [{"text": CAUSAL_SENTENCE, "section": "results"}]
    assert statement["reportedIn"] == ["@source"] and statement["dateAuthored"] == "2019"
    assert [c["contributor"] for c in statement["contributions"]] == ["@author-1", "@author-2"]
    assert all(c["role"] == "author" for c in statement["contributions"])
    annotation = statement["recordMetadata"]["contributions"][0]
    assert annotation["role"] == "annotator" and annotation["contributor"] == "@annotator"
    # No judgement and nothing derived or tool-filled from the model.
    for slot in ("direction", "strength", "score", "proposition"):
        assert slot not in statement
    removed = {r["path"] for r in envelope["fragment"]["removed"]}
    assert {"@s1.direction", "@s1.strength", "@s1.proposition", "@s1.original_text",
            "@s1.contributions"} <= removed
    assert envelope["fragment"]["preserved"]["@s1"]["certainty_grade"] == "moderate"
    assert envelope["residue"][0]["label"] == "summary statistic"
    status = rs.freshness(state(), {**f, "annotation": envelope}, run.context())
    assert status["status"] == "needs_review"  # its nodes carry the source's words, no definition
    assert any("has no node definition" in reason for reason in status["reasons"])


def test_evidence_lines_are_never_filled_to_validate(warp_schema):
    fit = copy.deepcopy(CAUSAL_FIT)
    fit["statements"][0]["record"]["hasEvidenceLines"] = [
        {"evidence_type": "randomized_experiment", "directionOfEvidenceProvided": "supports"},
        {"evidence_object": "correlation"}]
    envelope = fitter(warp_schema, routed("causal"), fit).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("planting", "dune height"))
    lines = statements(envelope, "causal_statements")[0]["hasEvidenceLines"]
    assert len(lines) == 1 and lines[0]["directionOfEvidenceProvided"] == "supports"
    assert lines[0]["contributions"][0]["role"] == "evidence_assessor"
    assert "strengthOfEvidenceProvided" not in lines[0]
    assert any("dropped, not filled with neutral" in r["reason"] for r in envelope["fragment"]["removed"])
    assert any("judged by the model" in item for item in envelope["validation"]["open_items"])
    fit["statements"][0]["record"]["hasEvidenceLines"] = [{"directionOfEvidenceProvided": "supports"}]
    envelope = fitter(warp_schema, routed("causal"), fit).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("planting", "dune height"))
    assert statements(envelope, "causal_statements")[0]["hasEvidenceLines"][0]["evidence_type"] == "not_stated"


def test_absent_evidence_makes_no_evidence_line(warp_schema):
    envelope = fitter(warp_schema, routed("causal"), CAUSAL_FIT).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("planting", "dune height"))
    assert "hasEvidenceLines" not in statements(envelope, "causal_statements")[0]


def test_null_result(warp_schema):
    sentence = "Fencing did not change the cover of Cakile edentula."
    fit = {"fit": "full", "residue": [], "statements": [{"handle": "@s1", "group": "causal", "record": {
        "subject": "node:h1", "predicate": "causes", "object": "node:h2", "negated": True,
        "causal_language": "no_relationship", "scope": "assertional", "modality": "observed"}}]}
    envelope = fitter(warp_schema, routed("causal"), fit).annotate(
        state(), finding(sentence, kind="null_result"), grounding("fencing", "cover of Cakile edentula"))
    assert_valid(envelope)
    statement = statements(envelope, "causal_statements")[0]
    assert statement["negated"] is True and "direction" not in statement
    assert "hasEvidenceLines" not in statement


def test_prediction_modality(warp_schema):
    sentence = "Dune height will likely continue to increase as Ammophila breviligulata plantings mature."
    fit = {"fit": "lossy", "residue": [], "statements": [{"handle": "@s1", "group": "causal", "record": {
        "subject": "node:h1", "predicate": "causes", "object": "node:h2", "scope": "contingent",
        "modality": "anticipated", "causal_language": "uncertain_causal"}}]}
    envelope = fitter(warp_schema, routed("causal"), fit).annotate(
        state(), finding(sentence, kind="prediction"), grounding("maturation of plantings", "dune height"))
    assert_valid(envelope)
    assert statements(envelope, "causal_statements")[0]["modality"] == "anticipated"


def test_cited_finding_is_attributed_to_the_cited_work(warp_schema):
    sentence = "Grazing by Odocoileus virginianus reduced Ammophila breviligulata cover."
    fit = {"fit": "full", "residue": [], "statements": [{"handle": "@s1", "group": "causal", "record": {
        "subject": "node:h1", "predicate": "decreases", "object": "node:h2", "scope": "assertional"}}]}
    f = finding(sentence, quotation="Earlier work found that grazing reduced Ammophila cover (Smith et al., 2001).",
                attribution="cited", cited_source="Smith et al. 2001")
    envelope = fitter(warp_schema, routed("causal"), fit).annotate(state(), f, grounding("grazing", "cover"))
    assert_valid(envelope)
    statement = statements(envelope, "causal_statements")[0]
    assert [c["contributor"] for c in statement["contributions"]] == ["@cited-1"]
    assert statement["reportedIn"] == ["@source"]
    assert envelope["fragment"]["cited"] == {"handle": "@cited-1", "source": "Smith et al. 2001"}


def test_no_authors_means_no_invented_contribution(warp_schema):
    paper = state()
    paper["source_document"]["record"]["authors"] = []
    envelope = fitter(warp_schema, routed("causal"), CAUSAL_FIT).annotate(
        paper, finding(CAUSAL_SENTENCE), grounding("planting", "dune height"))
    statement = statements(envelope, "causal_statements")[0]
    assert statement["contributions"] == []
    assert any("No source authors" in note for note in envelope["fragment"]["notes"])


def test_source_metadata_without_a_warp_field_stays_out_of_the_document():
    source = warp_fragment.source_records(state())
    assert source["document"] == {"id": "@source", "type": "EcoDocument", "doi": "10.9999/dune",
                                  "title": "Restoring a dune", "dateAuthored": "2019"}
    assert source["unmapped"]["journal"] == {"value": "Journal of Dunes", "provenance": {"source": "crossref"}}
    assert source["unmapped"]["study_period_start"]["value"] == "2017"  # not the publication date
    assert [a["name"] for a in source["authors"]] == ["A. Author", "B. Author"]


# --- the other groups ---------------------------------------------------------------------

def one(group, record, **payload):
    return {"fit": "lossy", "residue": [], **payload,
            "statements": [{"handle": "@s1", "group": group, "record": record}]}


@pytest.mark.parametrize("group, sentence, record, extra, slot", [
    ("interaction", "Odocoileus virginianus browsed Ammophila breviligulata culms at unfenced plots.",
     {"subject": "node:h1", "predicate": "eats", "object": "node:h2", "scope": "assertional",
      "modality": "observed", "predicate_qualifiers": {"effect_on_object": "negative"}}, {},
     "interaction_statements"),
    ("tolerance", "Ammophila breviligulata tolerates burial of up to 1 m of sand per year.",
     {"subject": "node:h1", "predicate": "tolerates", "object": "node:h2", "scope": "prototypical",
      "predicate_qualifiers": {"range": {"max": 1, "unit": "TODO:metre_per_year"}, "response": "survival"}},
     {}, "tolerance_statements"),
    ("cost", "Planting and fencing at Site 12 cost USD 18,400 in total.",
     {"subject": "node:h1", "predicate": "incurs_cost", "object": "total", "scope": "assertional",
      "predicate_qualifiers": {"amount": {"value": 18400, "currency": "USD"}, "phase": "whole_project",
                               "reporting_level": "intervention"}}, {}, "cost_statements"),
    ("implementation", "Ammophila breviligulata was planted across 4.2 ha of Site 12 in spring 2019.",
     {"subject": "node:h1", "predicate": "carried_out_at", "object": "site:h1", "scope": "assertional",
      "modality": "observed", "predicate_qualifiers": {"period": {"start": "2019"}, "status": "completed",
                                                       "area_treated": {"value": 4.2, "unit": "TODO:hectare"}}},
     {"nodes": [{"id": "site:h1", "name": "Site 12", "entity_term": "site"}],
      "site_definitions": [{"node": "site:h1", "template": "site", "label": "Site 12",
                            "geometry_precision": "withheld"}]}, "implementation_statements"),
])
def test_one_valid_example_per_group(warp_070_schema, group, sentence, record, extra, slot):
    envelope = fitter(warp_070_schema, routed(group), one(group, record, **extra)).annotate(
        state(), finding(sentence), grounding("subject", "object"))
    assert_valid(envelope)
    assert statements(envelope, slot)[0]["type"] == warp_070_schema.group(group).statement_class


def test_interaction_fit_on_default_release(warp_schema):
    sentence = "Odocoileus virginianus browsed Ammophila breviligulata culms at unfenced plots."
    record = {"subject": "node:h1", "predicate": "eats", "object": "node:h2", "scope": "assertional",
              "modality": "observed", "predicate_qualifiers": {"effect_on_object": "negative"}}
    envelope = fitter(warp_schema, routed("interaction"), one("interaction", record)).annotate(
        state(), finding(sentence), grounding("subject", "object"))
    assert_valid(envelope)
    assert statements(envelope, "interaction_statements")[0]["type"] == "InteractionStatement"


CRITERIA_SENTENCE = ("Under the provincial dune-condition standard (version 2) issued by the Province, "
                     "Site 12 was assessed as degraded in 2018.")


def criteria_payload(**overrides):
    payload = {
        "fit": "full", "residue": [],
        "nodes": [{"id": "site:h1", "name": "Site 12", "entity_term": "site"}],
        "agents": [{"id": "@agent-1", "name": "the Province", "agent_kind": "organization"}],
        "criteria_sets": [{"id": "@c1", "operationalizes": "degraded_area", "issued_by": "@agent-1",
                           "version": "2", "criteria_text": "provincial dune-condition standard"}],
        "statements": [{"handle": "@s1", "group": "criteria", "record": {
            "subject": "site:h1", "predicate": "qualifies_as", "object": "degraded_area",
            "direction": "supports", "scope": "assertional", "modality": "observed",
            "predicate_qualifiers": {"criteria_set": "@c1", "assessed_period": {"start": "2018", "end": "2018"},
                                     "assessment_method": "field_assessment"}}}]}
    payload.update(overrides)
    return payload


def test_criteria_with_a_named_versioned_definition(warp_070_schema):
    envelope = fitter(warp_070_schema, routed("criteria"), criteria_payload()).annotate(
        state(), finding(CRITERIA_SENTENCE), grounding())
    assert_valid(envelope)
    statement = statements(envelope, "criteria_statements")[0]
    assert statement["direction"] == "supports"  # the verdict exception
    assert envelope["fragment"]["records"]["criteria_sets"][0]["id"] == "@c1"


def test_unsupported_criteria_are_not_manufactured(warp_070_schema):
    sentence = "Site 12 was degraded in 2018."
    payload = criteria_payload(agents=[{"id": "@agent-1", "name": "Provincial Ministry"}])
    payload["criteria_sets"][0].pop("version")
    envelope = fitter(warp_070_schema, routed("criteria"), payload).annotate(state(), finding(sentence), grounding())
    assert statements(envelope, "criteria_statements") == []
    reasons = [r["reason"] for r in envelope["fragment"]["refused"]]
    assert any("agent must be named" in r for r in reasons)
    assert any("a CriteriaSet needs operationalizes, issued_by and version" in r and "missing: version" in r
               for r in reasons)
    assert any("a CriteriaStatement needs a CriteriaSet established" in r for r in reasons)
    assert "no statement was produced" in envelope["validation"]["open_items"]
    assert rs.freshness(state(), {**finding(sentence), "annotation": envelope}, None)["status"] == "needs_review"


def test_mixed_group_decomposition_links_by_handle(warp_070_schema):
    sentence = ("Managers should avoid stocking predacious sportfish in the Milk River, because "
                "stocking reduces Mountain Sucker abundance.")
    payload = {"fit": "lossy", "residue": [], "statements": [
        {"handle": "@s1", "group": "causal", "record": {
            "subject": "node:h1", "predicate": "prevents", "object": "node:h2", "scope": "contingent",
            "modality": "inferred", "statementText": "Stocking predacious sportfish reduces Mountain Sucker abundance."}},
        {"handle": "@s2", "group": "recommendation", "record": {
            "subject": "node:h1", "predicate": "suggested_to", "object": "node:h3", "scope": "contingent",
            "predicate_qualifiers": {"guidance": "avoid"}, "justified_by": ["@s1", "warp:prop/0123456789ab"],
            "statementText": "Avoid stocking predacious sportfish in the Milk River."}}]}
    envelope = fitter(warp_070_schema, routed("causal", "recommendation"), payload).annotate(
        state(), finding(sentence, kind="guidance"),
        grounding("stocking", "Mountain Sucker abundance", "decrease in abundance"))
    assert_valid(envelope)
    recommendation = statements(envelope, "recommendation_statements")[0]
    assert recommendation["justified_by"] == ["@s1"]  # never a guessed proposition hash
    assert envelope["fragment"]["links"] == [{"from": "@s2", "slot": "justified_by", "to": "@s1"}]
    assert any("'warp:prop/0123456789ab' is not a statement handle" in r["reason"]
               for r in envelope["fragment"]["removed"])
    causal = statements(envelope, "causal_statements")[0]
    assert causal["statementText"].startswith("Stocking")  # a split keeps each part's wording
    assert causal["original_text"] == sentence


def test_unrouted_group_and_unresolved_routing(warp_schema):
    run = fitter(warp_schema, {"status": "unresolved", "groups": [], "reason": "ambiguous"}, CAUSAL_FIT)
    envelope = run.annotate(state(), finding(CAUSAL_SENTENCE), grounding("a", "b"))
    assert envelope["fragment"]["routing"]["status"] == "unresolved"
    assert any(item.startswith("routing unresolved") for item in envelope["validation"]["open_items"])
    payload = copy.deepcopy(CAUSAL_FIT)
    payload["statements"][0]["group"] = "cost"
    envelope = fitter(warp_schema, routed("causal"), payload).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("a", "b"))
    assert "group 'cost' was not routed" in envelope["fragment"]["refused"][0]["reason"]


def test_no_fit_result(warp_schema):
    run = fitter(warp_schema, {"status": "no_fit", "groups": [], "reason": "an aim"}, CAUSAL_FIT)
    envelope = run.annotate(state(), finding("The aim was to restore dune vegetation.", kind="aim"), grounding())
    assert envelope["fragment"]["fit"] == "none"
    assert envelope["validation"]["valid"] is True
    assert "routing no_fit: an aim" in envelope["validation"]["open_items"]


def test_reviewer_group_choice_skips_routing_and_only_sends_that_digest(warp_schema):
    seen = []
    run = fitter(warp_schema, {"status": "unresolved", "groups": [], "reason": "x"}, CAUSAL_FIT, seen)
    envelope = run.annotate(state(), finding(CAUSAL_SENTENCE), grounding("a", "b"), groups=["causal"])
    assert envelope["fragment"]["routing"]["by"] == "reviewer"
    assert "CausalStatement (group causal" in seen[0] and "(group cost," not in seen[0]
    assert envelope["inputs"]["choices"] == {"groups": ["causal"]}


def test_invented_identifier_fails_validation(warp_schema):
    payload = copy.deepcopy(CAUSAL_FIT)
    payload["statements"][0]["record"]["place"] = ["wd:Q9000099"]
    envelope = fitter(warp_schema, routed("causal"), payload).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("a", "b"))
    assert envelope["validation"]["valid"] is False
    assert envelope["validation"]["identifier_problems"][0]["category"] == "unverified_term"
    assert rs.freshness(state(), {**finding(CAUSAL_SENTENCE), "annotation": envelope}, None)["status"] == "invalid"


def test_a_failed_call_is_recorded_not_lost(warp_schema):
    def broken(user):
        raise RuntimeError("endpoint timed out")
    caller = support.MockCaller({"route": lambda u: routed("causal"), "fit": broken})
    envelope = wf.WarpFitter(warp_schema, caller, {"model": "m"}).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("a", "b"))
    assert envelope["error"] == "endpoint timed out"
    assert envelope["drafts"][0]["draft"]["routing"]["groups"] == ["causal"]


def test_inline_record_in_a_reference_slot_becomes_its_handle(warp_schema):
    """Seen on Spark in the smoke test: a whole node object as `subject`."""
    payload = copy.deepcopy(CAUSAL_FIT)
    record = payload["statements"][0]["record"]
    record["subject"] = {"id": "node:h1", "name": "planting", "entity_term": "planting"}
    record["object"] = {"name": "no handle at all"}
    envelope = fitter(warp_schema, routed("causal"), payload).annotate(
        state(), finding(CAUSAL_SENTENCE), grounding("planting", "dune height"))
    statement = statements(envelope, "causal_statements")[0]
    assert statement["subject"] == "node:h1" and "object" not in statement
    reasons = {r["reason"] for r in envelope["fragment"]["removed"]}
    assert "an inline record where a reference belongs; kept its handle" in reasons
    assert "a reference must be a handle" in reasons
    assert envelope["validation"]["valid"] is False  # object is required: reported, not crashed
