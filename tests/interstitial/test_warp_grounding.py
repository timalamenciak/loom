"""Step 5: template-aware grounding. A fake gateway and a mocked model; no network.

Identifiers here are test fixtures under a 9000000-range, not real terms.
"""
from __future__ import annotations

import copy
import json

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import warp_grounding as wg
from apps.warp.core import warp_identifiers

SENTENCE = ("Hand-pulling Alliaria petiolata reduced the population density of Alliaria "
            "petiolata in Ontario woodlots of the northern Great Plains.")
FINDING = {"finding_id": "f1", "sentence": SENTENCE,
           "source_span": {"section": "results", "text": SENTENCE}}

RECORDS = {
    "hand-pulling": [{"id": "ELMO:9000001", "label": "hand pulling", "provider": "ts4nfdi",
                      "definition": "Removing plants by hand, roots included.", "ontology": "elmo"}],
    "alliaria petiolata": [
        {"id": "NCBITaxon:9000002", "label": "Alliaria petiolata", "provider": "ts4nfdi",
         "definition": "", "ontology": "ncbitaxon"},
        {"id": "ENVO:9000003", "label": "Alliaria petiolata stand", "provider": "ts4nfdi",
         "definition": "An area dominated by Alliaria petiolata.", "ontology": "envo"}],
    "population density": [
        {"id": "PATO:9000004", "label": "population density", "provider": "ts4nfdi",
         "definition": "Old.", "obsolete": True, "ontology": "pato"},
        {"id": "PATO:9000005", "label": "population density", "provider": "ts4nfdi",
         "definition": "", "ontology": "pato"},
        {"id": "http://purl.obolibrary.org/obo/OBA_9000006", "label": "population density",
         "provider": "ts4nfdi", "ontology": "oba",
         "definition": "The number of individuals of a population per unit area."}],
    "ontario": [{"id": "ISO3166-2:CA-ON", "label": "Ontario", "provider": "ts4nfdi",
                 "definition": "A province of Canada.", "ontology": "iso"}],
}

PLAN = {
    "nodes": [
        {"handle": "n1", "label": "hand-pulling of Alliaria petiolata", "entity_type": "management_intervention",
         "template": "intervention_involving_taxon",
         "fillers": [{"var": "action", "label": "hand-pulling", "definition": "Removing by hand.",
                      "kind": "intervention", "evidence_text": "Hand-pulling"},
                     {"var": "taxon", "label": "Alliaria petiolata", "definition": "Garlic mustard.",
                      "kind": "taxon", "evidence_text": "Alliaria petiolata"}]},
        {"handle": "n2", "label": "population density of Alliaria petiolata", "entity_type": "taxon",
         "template": "attribute_of_population",
         "fillers": [{"var": "attribute", "label": "population density", "definition": "Individuals per area.",
                      "kind": "quality", "evidence_text": "population density"},
                     {"var": "taxon", "label": "Alliaria petiolata", "definition": "Garlic mustard.",
                      "kind": "taxon", "evidence_text": "Alliaria petiolata"}]}],
    "terms": [{"target": "place", "label": "Ontario", "definition": "A Canadian province.",
               "evidence_text": "Ontario"},
              {"target": "place", "label": "northern Great Plains", "definition": "A region.",
               "evidence_text": "northern Great Plains"}],
}

BEST = {"hand-pulling": ("match", "ELMO:9000001"), "alliaria petiolata": ("match", "NCBITaxon:9000002"),
        "population density": ("match", "OBA:9000006"), "ontario": ("match", "ISO3166-2:CA-ON"),
        "northern great plains": ("local", "wplace:northern-great-plains")}


class FakeGateway:
    def __init__(self, records=RECORDS, errors=()):
        self.records, self.errors, self.queries = records, list(errors), []

    def search(self, concept, target=None):
        self.queries.append(concept["label"])
        found = copy.deepcopy(self.records.get(concept["label"].lower(), []))
        return {"candidates": found, "errors": list(self.errors), "searched": [concept["label"]]}


def make(tmp_path, warp_schema, plan=PLAN, choose=None, gateway=None, calls=None):
    calls = calls if calls is not None else []
    choose = choose or (lambda label, item: BEST.get(label.lower(), ("hold", "")))

    def ground(user):
        calls.append("ground")
        return copy.deepcopy(plan)

    def reconcile(user):
        calls.append("reconcile")
        items = json.loads(user)
        rows = []
        for item in items:
            action, target = choose(item["concept"]["label"], item)
            rows.append({"item_id": item["item_id"], "action": action, "target_id": target,
                         "reason": "test", "definition": item["concept"]["definition"]})
        return {"decisions": rows}

    caller = support.MockCaller({"ground": ground, "reconcile": reconcile})
    return wg.WarpGrounder(tmp_path, caller, {"model": "mock"}, warp_schema,
                           gateway=gateway or FakeGateway()), calls


def test_complete_grounding_builds_nodes_and_definitions(tmp_path, warp_schema):
    grounder, _ = make(tmp_path, warp_schema)
    result = grounder.ground(FINDING)
    assert result["status"] == "complete", result["warnings"]
    assert [d["id"] for d in result["node_drafts"]] == ["node:h1", "node:h2"]
    assert result["node_drafts"][0]["entity_term"] == "ELMO:9000001"
    assert result["node_drafts"][0]["entity_type"] == "management_intervention"
    definitions = {d["node"]: d for d in result["node_definitions"]}
    assert definitions["node:h1"]["template"] == "intervention_involving_taxon"
    assert definitions["node:h1"]["fillers"] == [
        {"var": "action", "value": "ELMO:9000001", "label": "hand-pulling"},
        {"var": "taxon", "value": "NCBITaxon:9000002", "label": "Alliaria petiolata"}]
    assert definitions["node:h2"]["fillers"][0]["value"] == "OBA:9000006"  # IRI compacted
    assert {v["value"] for v in result["slot_values"]} == {"ISO3166-2:CA-ON", "wplace:northern-great-plains"}
    assert result["version"] == wg.GROUNDING_VERSION


def test_obsolete_records_never_reach_the_model(tmp_path, warp_schema):
    grounder, _ = make(tmp_path, warp_schema)
    result = grounder.ground(FINDING)
    density = next(c for c in result["concepts"] if c["concept"]["label"] == "population density")
    assert "PATO:9000004" in density["search"]["obsolete_dropped"]
    assert "PATO:9000004" not in {c["id"] for c in density["search"]["candidates"]}


def test_prefix_mismatch_is_refused_for_the_target(tmp_path, warp_schema):
    choose = lambda label, item: ("match", "ENVO:9000003") if label == "Alliaria petiolata" \
        else BEST.get(label.lower(), ("hold", ""))
    grounder, _ = make(tmp_path, warp_schema, choose=choose)
    result = grounder.ground(FINDING)
    taxon = [c for c in result["concepts"] if c["concept"]["label"] == "Alliaria petiolata"]
    assert all(c["decision"]["action"] == "hold" for c in taxon)
    assert any("prefix ENVO not allowed" in p for p in taxon[0]["problems"])
    # The held taxon is a gap in its own variable; the rest stays grounded.
    fillers = {f["var"]: f["value"] for f in result["node_definitions"][0]["fillers"]}
    assert fillers["action"] == "ELMO:9000001" and fillers["taxon"].startswith("TODO:gap-")
    assert result["status"] == "needs_review"
    eligible = {c["id"]: c["ineligible"] for c in taxon[0]["search"]["candidates"]}
    assert eligible["NCBITaxon:9000002"] == [] and eligible["ENVO:9000003"]


def test_missing_definition_holds_except_for_taxa(tmp_path, warp_schema):
    choose = lambda label, item: ("match", "PATO:9000005") if label == "population density" \
        else BEST.get(label.lower(), ("hold", ""))
    grounder, _ = make(tmp_path, warp_schema, choose=choose)
    result = grounder.ground(FINDING)
    density = next(c for c in result["concepts"] if c["concept"]["label"] == "population density")
    assert density["decision"]["action"] == "hold"
    assert "no retrieved definition" in density["decision"]["reason"]
    taxon = next(c for c in result["concepts"] if c["concept"]["label"] == "Alliaria petiolata")
    assert taxon["decision"]["action"] == "match"  # NCBITaxon record without a definition


def test_no_match_is_a_gap_never_a_proposal(tmp_path, warp_schema):
    records = {k: v for k, v in RECORDS.items() if k not in ("hand-pulling", "ontario")}
    choose = lambda label, item: ("propose", "") if label in ("hand-pulling", "Ontario") \
        else BEST.get(label.lower(), ("hold", ""))
    grounder, _ = make(tmp_path, warp_schema, choose=choose, gateway=FakeGateway(records))
    result = grounder.ground(FINDING)
    assert result["proposals"] == []
    for label in ("hand-pulling", "Ontario"):
        decided = next(c for c in result["concepts"] if c["concept"]["label"] == label)
        assert decided["decision"]["action"] == "hold"
        assert "definition" not in decided["decision"]
    gaps = {g["label"]: g for g in result["gaps"]}
    assert set(gaps) == {"hand-pulling", "Ontario"}
    assert gaps["hand-pulling"]["node"] == "node:h1"
    assert gaps["hand-pulling"]["target"]["path"] == "template:intervention_involving_taxon.action"
    assert SENTENCE[gaps["hand-pulling"]["start"]:gaps["hand-pulling"]["end"]] == "Hand-pulling"
    assert gaps["Ontario"]["node"] is None
    unresolved = {u["label"]: u for u in result["unresolved"]}
    assert unresolved["hand-pulling"]["lookup_complete"] is True
    assert unresolved["Ontario"]["gap"] == gaps["Ontario"]["key"]
    # Only the missing variable is a gap: the taxon is grounded as usual.
    definition = next(d for d in result["node_definitions"] if d["node"] == "node:h1")
    assert definition["fillers"] == [
        {"var": "action", "value": "TODO:gap-" + gaps["hand-pulling"]["key"], "label": "hand-pulling"},
        {"var": "taxon", "value": "NCBITaxon:9000002", "label": "Alliaria petiolata"}]


def test_a_gap_keeps_the_candidates_seen_with_scores(tmp_path, warp_schema):
    choose = lambda label, item: ("hold", "") if label == "population density" \
        else BEST.get(label.lower(), ("hold", ""))
    grounder, _ = make(tmp_path, warp_schema, choose=choose)
    result = grounder.ground(FINDING)
    density = next(g for g in result["gaps"] if g["label"] == "population density")
    assert density["node"] == "node:h2"
    assert density["candidates"] and all("score" in c for c in density["candidates"])
    assert density["candidates"][0]["score"] >= density["candidates"][-1]["score"]
    assert "PATO:9000004" not in {c["id"] for c in density["candidates"]}  # obsolete
    again, _ = make(tmp_path / "again", warp_schema, choose=choose)
    assert [g["key"] for g in again.ground(FINDING)["gaps"]] == [g["key"] for g in result["gaps"]]


def test_service_failure_is_not_evidence_of_absence(tmp_path, warp_schema):
    choose = lambda label, item: ("propose", "")
    grounder, _ = make(tmp_path, warp_schema, choose=choose,
                       gateway=FakeGateway({}, errors=["TS4NFDI reported incomplete backend responses"]))
    result = grounder.ground(FINDING)
    assert result["proposals"] == []
    assert all(u["lookup_complete"] is False for u in result["unresolved"])
    assert any("incomplete" in c["decision"]["reason"] for c in result["concepts"])
    assert result["node_drafts"][1]["entity_term"] == "population density of Alliaria petiolata"
    # Every variable is a gap of its own; the definitions hold placeholders.
    assert all(f["value"].startswith("TODO:gap-")
               for d in result["node_definitions"] for f in d["fillers"])


def test_cached_retry_makes_no_new_calls(tmp_path, warp_schema):
    calls = []
    grounder, _ = make(tmp_path, warp_schema, calls=calls)
    first = grounder.ground(FINDING)
    assert calls == ["ground", "reconcile"]
    again, _ = make(tmp_path, warp_schema, calls=calls)
    second = again.ground(FINDING)
    assert calls == ["ground", "reconcile"]
    assert wg.signature(first) == wg.signature(second)


def test_register_concepts_are_values_not_classes(tmp_path, warp_schema):
    plan = copy.deepcopy(PLAN)
    plan["nodes"][1]["fillers"][0].update(label="degraded area", evidence_text="population density")
    records = dict(RECORDS)
    choose = lambda label, item: ("local", "concept:degraded_area") if label == "degraded area" \
        else BEST.get(label.lower(), ("hold", ""))
    grounder, _ = make(tmp_path, warp_schema, plan=plan, choose=choose, gateway=FakeGateway(records))
    result = grounder.ground(FINDING)
    held = next(c for c in result["concepts"] if c["concept"]["label"] == "degraded area")
    assert held["decision"]["action"] == "hold"
    assert any("SKOS concept cannot fill" in p for p in held["problems"])
    place = next(c for c in result["concepts"] if c["concept"]["label"] == "northern Great Plains")
    assert place["decision"]["action"] == "local" and place["value"] == "wplace:northern-great-plains"


def test_templates_are_never_invented_or_stretched(tmp_path, warp_schema):
    plan = copy.deepcopy(PLAN)
    plan["nodes"][0]["template"] = "management_strategy"
    plan["nodes"][1]["template"] = "made_up_template"
    plan["nodes"][1]["fillers"] = []
    grounder, _ = make(tmp_path, warp_schema, plan=plan)
    result = grounder.ground(FINDING)
    problems = [p for n in result["nodes"] for p in n["problems"]]
    assert any("strategies and sites have their own structures" in p for p in problems)
    assert any("'made_up_template' is not a node template" in p for p in problems)
    assert result["node_definitions"] == []
    assert [d["entity_term"] for d in result["node_drafts"]] == [
        "hand-pulling of Alliaria petiolata", "population density of Alliaria petiolata"]


def test_evidence_must_be_in_the_reviewed_sentence(tmp_path, warp_schema):
    plan = copy.deepcopy(PLAN)
    plan["terms"].append({"target": "unit", "label": "plants per square metre",
                          "definition": "A density unit.", "evidence_text": "plants m-2"})
    grounder, _ = make(tmp_path, warp_schema, plan=plan)
    result = grounder.ground(FINDING)
    unit = next(c for c in result["concepts"] if c["concept"]["label"] == "plants per square metre")
    assert unit["problems"] == ["evidence is not in the reviewed sentence"]


# --- identifiers -------------------------------------------------------------------------

def fragment():
    return {
        "id": "draft", "nodes": [
            {"id": "node:h1", "name": "hand-pulling", "entity_term": "ELMO:9000001"},
            {"id": "node:h2", "name": "density", "entity_term": "density of garlic mustard: 3:1 ratio"}],
        "node_definitions": [{"node": "node:h1", "template": "intervention_involving_taxon",
                              "fillers": [{"var": "action", "value": "ELMO:9000001"},
                                          {"var": "taxon", "value": "TODO:garlic-mustard"}]}],
        "causal_statements": [{
            "id": "@s1", "type": "CausalStatement", "subject": "node:h1", "predicate": "decreases",
            "object": "node:h2", "scope": "assertional", "statementText": "Ratio 3:1 held.",
            "place": ["ISO3166-2:CA-ON", "wplace:northern-great-plains"],
            "reportedIn": ["@source"],
            "contributions": [{"id": "c1", "type": "EcoContribution", "role": "author",
                               "contributor": "warp:agent/ecoweaver-synthesis"}]}],
    }


GROUNDED = {"selected_terms": [{"id": "ELMO:9000001"}, {"id": "ISO3166-2:CA-ON"}]}


def categories(problems):
    return sorted((p.path, p.category) for p in problems)


def test_legitimate_references_and_selected_terms_pass(warp_schema):
    assert warp_identifiers.check_identifiers(fragment(), warp_schema, GROUNDED) == []


def test_invented_identifiers_are_caught_by_slot(warp_schema):
    data = fragment()
    statement = data["causal_statements"][0]
    statement["subject"] = "ENVO:01000177"
    statement["place"] = ["wd:Q9000009", "ELMO:9000001"]
    data["nodes"][1]["entity_term"] = "PATO:9000005"
    data["node_definitions"][0]["fillers"] = [{"var": "action", "value": "ELMO:TODO_planting"},
                                              {"var": "taxon", "value": "ENVO:9000003"}]
    data["causal_statements"][0]["place"].append("wplace:not-in-register")
    problems = categories(warp_identifiers.check_identifiers(data, warp_schema, GROUNDED))
    assert problems == [
        ("causal_statements[0].place[0]", "unverified_term"),
        ("causal_statements[0].place[1]", "prefix_not_allowed"),
        ("causal_statements[0].place[2]", "unregistered_local_term"),
        ("causal_statements[0].subject", "reference_not_a_record"),
        ("node_definitions[0].fillers[0].value", "placeholder_under_real_prefix"),
        ("node_definitions[0].fillers[1].value", "prefix_not_allowed"),
        ("nodes[1].entity_term", "unverified_term"),
    ]


def test_contributor_orcid_and_documents_are_records(warp_schema):
    data = fragment()
    data["causal_statements"][0]["contributions"][0]["contributor"] = "orcid:0000-0000-0000-0000"
    data["causal_statements"][0]["reportedIn"] = ["doi:10.9999/test"]
    assert warp_identifiers.check_identifiers(data, warp_schema, GROUNDED) == []
