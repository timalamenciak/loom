"""Step 7: paper-level assembly, identity and WARP's own derivation (offline).

Ontology identifiers are test fixtures in a 9000000 range.
"""
from __future__ import annotations

import copy

import pytest
import yaml

from apps.warp.core import warp_assemble as wa
from apps.warp.core import warp_fragment
from apps.warp.core.worker import warp_worker

CREATED = "2026-11-24T12:00:00+00:00"


def paper():
    return {"id": "b" * 32, "filename": "dune.pdf",
            "source_document": {"record": {"doi": "10.9999/Dune", "title": "Restoring a dune",
                                           "authors": ["A. Author"], "year": 2019}}}


def node_grounding(*nodes):
    """nodes: (label, template or None, fillers)."""
    drafts, definitions = [], []
    for i, (label, template, fillers) in enumerate(nodes, 1):
        drafts.append({"id": f"node:h{i}", "name": label, "entity_term": label})
        if template:
            definitions.append({"node": f"node:h{i}", "template": template,
                                "fillers": [{"var": v, "value": value, "label": v} for v, value in fillers]})
    return {"node_drafts": drafts, "node_definitions": definitions, "selected_terms": [], "slot_values": []}


PLANTING = ("planting Ammophila", "intervention", [("action", "ELMO:9000001"), ("target", "ENVO:9000002")])
HEIGHT = ("dune height", "attribute_of_environmental_material",
          [("attribute", "PATO:9000003"), ("material", "ENVO:9000004")])


def fragment(schema, finding_id, statements, grounding, attribution="authors_data", **payload):
    finding = {"finding_id": finding_id, "sentence": f"Sentence of {finding_id}.", "attribution": attribution,
               "source_span": {"section": "results", "text": f"Quotation of {finding_id}."}}
    groups = sorted({s["group"] for s in statements})
    body = {"fit": "lossy", "residue": [], "statements": statements, **payload}
    return warp_fragment.build_fragment(schema, paper(), finding, body, {"status": "routed", "groups": groups},
                             grounding, created=CREATED)


def causal(handle="@s1", scope="assertional", **extra):
    return {"handle": handle, "group": "causal", "record": {
        "subject": "node:h1", "predicate": "causes", "object": "node:h2", "scope": scope, **extra}}


def build(schema, fragments, **kw):
    return wa.build(schema, paper(), fragments, model="mock-model", **kw)


def check_refs(schema, statement_set, tmp_path):
    path = tmp_path / "final.yaml"
    path.write_text(yaml.safe_dump(statement_set, sort_keys=False, allow_unicode=True), encoding="utf-8")
    result = warp_worker.worker_for(schema.snapshot).run("check_refs", [path])
    return result


def props(statement_set, slot="causal_propositions"):
    return statement_set.get(slot) or []


def test_single_fragment_derives_and_every_reference_resolves(warp_schema, tmp_path):
    fragments = {"f1": fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))}
    result = build(warp_schema, fragments)
    final = result["statement_set"]
    statement = final["causal_statements"][0]
    assert statement["id"] == "warp:statement/doi-10.9999-dune/p-bbbbbbbbbbbb/f1-s1"
    assert statement["proposition"].startswith("warp:prop/")
    assert statement["reportedIn"] == ["warp:doc/doi-10.9999-dune"]
    assert statement["contributions"][0]["contributor"] == "warp:agent/doi-10.9999-dune/author-1"
    assert statement["recordMetadata"]["contributions"][0]["contributor"] == "warp:agent/tool/mock-model"
    assert {n["id"] for n in final["nodes"]} == {d["node"] for d in final["node_definitions"]}
    assert all(n["id"].startswith("node:d-") for n in final["nodes"])
    assert warp_schema.validate(final)[0] is True
    refs = check_refs(warp_schema, final, tmp_path)
    assert refs.ok and "0 unresolved" in refs.stdout, refs.stdout + refs.stderr
    assert [r["script"] for r in result["derivation"]] == list(warp_schema.derivation_plan.scripts)


def test_assembly_is_idempotent_and_order_independent(warp_schema):
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))
    f2 = fragment(warp_schema, "f2", [causal(scope="prototypical")], node_grounding(PLANTING, HEIGHT))
    first = build(warp_schema, {"f1": f1, "f2": f2})
    second = build(warp_schema, {"f2": copy.deepcopy(f2), "f1": copy.deepcopy(f1)})
    assert first["statement_set"] == second["statement_set"]
    assert first["inputs_hash"] == second["inputs_hash"]
    rederived = wa.derive(warp_schema, first["statement_set"])["statement_set"]
    assert rederived == first["statement_set"]  # derivation is a fixed point


def test_two_sources_share_a_proposition_but_keep_their_statements(warp_schema):
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))
    f2 = fragment(warp_schema, "f2", [causal()], node_grounding(PLANTING, HEIGHT))
    final = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    statements = final["causal_statements"]
    assert len(statements) == 2 and statements[0]["id"] != statements[1]["id"]
    assert statements[0]["proposition"] == statements[1]["proposition"]
    assert len(props(final)) == 1
    assert len(final["nodes"]) == 2  # same definitions, one node each


def test_differing_scope_gives_two_propositions(warp_schema):
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))
    f2 = fragment(warp_schema, "f2", [causal(scope="prototypical")], node_grounding(PLANTING, HEIGHT))
    final = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    assert len(props(final)) == 2


def test_dose_and_context_do_not_split_a_proposition(warp_schema):
    # Non-identity slots (such as hedging/context) never split a proposition.
    f1 = fragment(warp_schema, "f1", [causal(causal_language="direct_causal")], node_grounding(PLANTING, HEIGHT))
    f2 = fragment(warp_schema, "f2", [causal(causal_language="uncertain_causal")], node_grounding(PLANTING, HEIGHT))
    final = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    assert len(props(final)) == 1  # WARP's identity rule is untouched
    # `dose` splits propositions iff declared in warp_identity_conditions (warp-prop-identity/6+).
    cls = warp_schema.sv.get_class("CausalStatement")
    cond_ann = (cls.annotations or {}).get("warp_identity_conditions") if cls else None
    conds = (getattr(cond_ann, "value", cond_ann) or "").split() if cond_ann else []
    d1 = fragment(warp_schema, "f1", [causal(dose={"numeric_value": 2})], node_grounding(PLANTING, HEIGHT))
    d2 = fragment(warp_schema, "f2", [causal(dose={"numeric_value": 9})], node_grounding(PLANTING, HEIGHT))
    dose_final = build(warp_schema, {"f1": d1, "f2": d2})["statement_set"]
    assert len(props(dose_final)) == (2 if "dose" in conds else 1)


def test_iri_and_curie_fillers_are_one_node(warp_schema):
    iri = ("dune height", "attribute_of_environmental_material",
           [("attribute", "http://purl.obolibrary.org/obo/PATO_9000003"), ("material", "ENVO:9000004")])
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))
    f2 = fragment(warp_schema, "f2", [causal()], node_grounding(PLANTING, iri))
    final = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    assert len(final["nodes"]) == 2 and len(props(final)) == 1
    fillers = [f["value"] for d in final["node_definitions"] for f in d["fillers"]]
    assert "PATO:9000003" in fillers and not any(v.startswith("http") for v in fillers)


def test_undefined_nodes_merge_only_when_identical(warp_schema):
    text = node_grounding(("burial", None, []), ("tiller production", None, []))
    other = node_grounding(("burial", None, []), ("tiller density", None, []))
    f1 = fragment(warp_schema, "f1", [causal()], text)
    f2 = fragment(warp_schema, "f2", [causal()], other)
    final = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    names = sorted(n["name"] for n in final["nodes"])
    assert names == ["burial", "tiller density", "tiller production"]


def test_cross_group_links_resolve_to_derived_propositions(warp_070_schema):
    f1 = fragment(warp_070_schema, "f1", [causal(scope="contingent")], node_grounding(PLANTING, HEIGHT))
    recommendation = {"handle": "@s1", "group": "recommendation", "record": {
        "subject": "node:h1", "predicate": "suggested_to", "object": "node:h2", "scope": "contingent",
        "predicate_qualifiers": {"guidance": "do"}, "justified_by": ["f1/@s1"]}}
    f2 = fragment(warp_070_schema, "f2", [recommendation], node_grounding(PLANTING, HEIGHT))
    final = build(warp_070_schema, {"f1": f1, "f2": f2})["statement_set"]
    cause = final["causal_statements"][0]
    assert final["recommendation_statements"][0]["justified_by"] == [cause["proposition"]]
    assert final["recommendation_propositions"]


def test_ungrouped_statement_is_reported_and_its_link_removed(warp_070_schema):
    f1 = fragment(warp_070_schema, "f1", [causal(scope="unclear")], node_grounding(PLANTING, HEIGHT))
    tolerance = {"handle": "@s1", "group": "tolerance", "record": {
        "subject": "node:h1", "predicate": "tolerates", "object": "node:h2", "scope": "prototypical",
        "explained_by": ["f1/@s1"]}}
    f2 = fragment(warp_070_schema, "f2", [tolerance], node_grounding(PLANTING, HEIGHT))
    result = build(warp_070_schema, {"f1": f1, "f2": f2})
    assert result["ungrouped"][0]["statement"].endswith("f1-s1")
    assert "explained_by" not in result["statement_set"]["tolerance_statements"][0]
    assert "scope is missing or unclear" in result["removed_links"][0]["reason"]


def test_subset_excludes_dependents_with_reasons_and_prunes_support(warp_070_schema, tmp_path):
    f1 = fragment(warp_070_schema, "f1", [causal()], node_grounding(PLANTING, ("only in f1", None, [])))
    recommendation = {"handle": "@s1", "group": "recommendation", "record": {
        "subject": "node:h1", "predicate": "suggested_to", "object": "node:h2", "scope": "contingent",
        "predicate_qualifiers": {"guidance": "do"}, "justified_by": ["f1/@s1"]}}
    f2 = fragment(warp_070_schema, "f2", [recommendation, {**causal("@s2", scope="prototypical")}],
                  node_grounding(PLANTING, HEIGHT))
    result = build(warp_070_schema, {"f1": f1, "f2": f2}, include=["f2"])
    final = result["statement_set"]
    assert "recommendation_statements" not in final
    assert result["excluded"][0]["statement"].endswith("f2-s1")
    assert "not in this assembly" in result["excluded"][0]["reason"]
    assert "only in f1" not in {n["name"] for n in final["nodes"]}
    assert check_refs(warp_070_schema, final, tmp_path).ok


def test_unresolved_dependency_is_excluded(warp_070_schema):
    cost = {"handle": "@s1", "group": "cost", "record": {
        "subject": "node:h1", "predicate": "incurs_cost", "object": "total", "scope": "assertional",
        "predicate_qualifiers": {"amount": {"value": 10, "currency": "USD"}, "phase": "initial"},
        "outcome_reported": ["f9/@s1"]}}
    result = build(warp_070_schema, {"f1": fragment(warp_070_schema, "f1", [cost], node_grounding(PLANTING, HEIGHT))})
    assert "cost_statements" not in result["statement_set"]
    assert "f9/@s1" in result["excluded"][0]["reason"]


def test_removal_retires_obsolete_support(warp_schema):
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, ("f1 only", None, [])))
    f2 = fragment(warp_schema, "f2", [causal()], node_grounding(PLANTING, HEIGHT))
    both = build(warp_schema, {"f1": f1, "f2": f2})["statement_set"]
    alone = build(warp_schema, {"f2": f2})["statement_set"]
    assert "f1 only" in {n["name"] for n in both["nodes"]}
    assert "f1 only" not in {n["name"] for n in alone["nodes"]}
    assert all("f1-" not in s["id"] for s in alone["causal_statements"])


def test_strategy_and_project_derivation(warp_070_schema, tmp_path):
    grounding = node_grounding(PLANTING, ("fencing", "intervention", [("action", "ELMO:9000005"),
                                                                       ("target", "ENVO:9000002")]),
                               ("planting then fencing", None, []))
    implementation = {"handle": "@s1", "group": "implementation", "record": {
        "subject": "node:h3", "predicate": "carried_out_at", "object": "site:h1", "scope": "assertional",
        "modality": "observed", "predicate_qualifiers": {"period": {"start": "2019"}, "status": "completed"}}}
    payload = {"nodes": [{"id": "site:h1", "name": "Site 12", "entity_term": "site"}],
               "site_definitions": [{"node": "site:h1", "template": "site", "label": "Site 12",
                                     "geometry_precision": "withheld"}],
               "strategy_definitions": [{"node": "node:h3", "template": "management_strategy",
                                         "components": [{"action": "node:h1", "step": 1},
                                                        {"action": "node:h2", "step": 2}]}]}
    f1 = fragment(warp_070_schema, "f1", [implementation], grounding, **payload)
    result = build(warp_070_schema, {"f1": f1})
    final = result["statement_set"]
    statement = final["implementation_statements"][0]
    assert statement["subject"].startswith("node:strategy-")  # canonical strategy
    assert statement["object"] == "site:doi-10.9999-dune-p-bbbbbbbbbbbb-f1-1"
    project = final["implementation_propositions"][0]
    assert project["about_project"].startswith("proj:")
    assert statement["proposition"] == project["id"]
    assert check_refs(warp_070_schema, final, tmp_path).ok


def test_colliding_identities_are_refused():
    ids = wa.Identities()
    ids.mint("node:d-x", {"template": "a"})
    ids.mint("node:d-x", {"template": "a"})  # the same record twice is fine
    with pytest.raises(wa.AssemblyError, match="minted from two different records"):
        ids.mint("node:d-x", {"template": "b"})
    assert ids.collisions[0]["id"] == "node:d-x"


def test_sites_are_not_merged_by_label(warp_070_schema):
    def implementation(fid):
        return fragment(warp_070_schema, fid, [{"handle": "@s1", "group": "implementation", "record": {
            "subject": "node:h1", "predicate": "carried_out_at", "object": "site:h1", "scope": "assertional",
            "predicate_qualifiers": {"period": {"start": "2019"}, "status": "completed"}}}],
            node_grounding(PLANTING), nodes=[{"id": "site:h1", "name": "Site 12", "entity_term": "site"}],
            site_definitions=[{"node": "site:h1", "template": "site", "label": "Site 12",
                               "geometry_precision": "withheld"}])
    final = build(warp_070_schema, {"f1": implementation("f1"), "f2": implementation("f2")})["statement_set"]
    assert len(final["site_definitions"]) == 2


def test_accepted_findings_carry_the_reviewer(warp_schema):
    f1 = fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))
    final = build(warp_schema, {"f1": f1}, accepted=["f1"], reviewer="Local Reviewer")["statement_set"]
    roles = [c["role"] for c in final["causal_statements"][0]["recordMetadata"]["contributions"]]
    assert roles == ["annotator", "reviewer"]
    assert "warp:agent/reviewer/local-reviewer" in {a["id"] for a in final["agents"]}


def test_two_annotations_of_one_paper_never_share_a_statement_id(warp_schema):
    """warp-tool-identity/2: the same finding and handle in two annotators'
    work (one paper, one DOI) mint different IDs."""
    fragments = {"f1": fragment(warp_schema, "f1", [causal()], node_grounding(PLANTING, HEIGHT))}
    first = wa.Assembler(warp_schema, paper()).assemble(fragments)
    second = wa.Assembler(warp_schema, paper(), annotation="Assignment 42").assemble(fragments)
    ids = [r["statement_set"]["causal_statements"][0]["id"] for r in (first, second)]
    assert ids == ["warp:statement/doi-10.9999-dune/p-bbbbbbbbbbbb/f1-s1",
                   "warp:statement/doi-10.9999-dune/assignment-42/f1-s1"]
