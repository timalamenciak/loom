"""Adapters: faithful where the schema allows it, explicit where it does not.

The mapping tests run offline. The schema validation tests build a CAMO
`CausalGraph` from a controlled sentence and validate it against the real
`causalmosaic.yaml` with LinkML, and build a WARP `CausalStatement` against the
pinned release's own enum; both skip where that asset is not on the machine.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine import paths
from apps.interstitial.engine.research import corpus_cnl_adapters as ad

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")

# The CAMO clone the app writes on `--camo`, where the engine's paths module
# puts the cache (it imports nothing heavy, unlike web_pipeline).
HERE = Path(__file__).resolve().parent
CACHE = paths.default_cache_dir()
CAMO_SCHEMA = CACHE / "camo" / "causalmosaic.yaml"

CASES = {
    "influence": "[canopy thinning | ecoskos:0000111] OBSERVED INCREASES "
                 "[seedling density | ecoskos:0000222] WHERE [a degraded woodlot] "
                 "WHEN [three growing seasons] AMOUNT [34%] VERSUS [unthinned controls] "
                 "IF [the canopy closes] NOTE [two blocks pooled] .",
    "decrease": "[grazing | ecoskos:1] MEASURED DECREASES [shrub cover | ecoskos:2] .",
    "unspecified": "[soil disturbance | ecoskos:1] OBSERVED INFLUENCES "
                   "[seed bank composition | ecoskos:2] .",
    "association": "[mean soil moisture | ecoskos:1] OBSERVED POSITIVELY_ASSOCIATED_WITH "
                   "[seedling survival | ecoskos:2] AMOUNT [r = 0.62, P = 0.01] .",
    "bare_association": "[mean soil moisture | ecoskos:1] OBSERVED ASSOCIATED_WITH "
                        "[seedling survival | ecoskos:2] .",
    "hedged": "[fencing | ecoskos:1] MAY PREVENTS [browsing of culms | ecoskos:2] .",
    "null": "[fencing | ecoskos:1] MEASURED NO_DETECTED_EFFECT_ON "
            "[cover of Cakile edentula | ecoskos:2] VERSUS [unfenced plots] .",
    "denied": "[grazing | ecoskos:1] OBSERVED NOT CAUSES [shrub encroachment | ecoskos:2] .",
    "necessity": "[winter flooding | ecoskos:1] REPORTED REQUIRES [germination | ecoskos:2] .",
    "sufficiency": "[a single fire | ecoskos:1] REPORTED SUFFICIENT_FOR "
                   "[seed release | ecoskos:2] .",
    "enables": "[litter removal | ecoskos:1] OBSERVED ENABLES [seedling emergence | ecoskos:2] .",
}


def statement(text):
    parsed = cnl.parse(text)
    assert parsed["status"] == "parsed", parsed["errors"]
    return parsed["statement"]


def camo(name, **options):
    return ad.CamoAdapter(CAMO_SCHEMA if CAMO_SCHEMA.is_file() else None).convert(
        statement(CASES[name]), **options)


# --- the interface -----------------------------------------------------------------------------

def test_the_adapter_registry_offers_both_schemas():
    found = ad.adapters()
    assert set(found) == {"camo", "warp"}
    for adapter in found.values():
        provenance = adapter.provenance()
        assert provenance["adapter"] and provenance["target"]
        assert provenance["cnl_registry"] == cnl.REGISTRY_VERSION
        assert provenance["cnl_grammar"] == cnl.GRAMMAR_VERSION
        assert provenance["predicate_enum"] == "CausalPredicateEnum"


def test_the_core_language_knows_nothing_about_any_schema():
    """Schema independence, as an import check on the core module."""
    source = Path(cnl.__file__).read_text(encoding="utf-8")
    for forbidden in ("CausalEdge", "CausalStatement", "causalmosaic", "warp_adapter",
                      "causal_language", "CausalPredicateEnum"):
        assert forbidden not in source, forbidden


def test_every_predicate_in_the_registry_has_a_documented_mapping():
    table = {row["cnl"]: row for row in ad.mapping_table()}
    assert set(table) == set(cnl.REGISTRY)
    for name, row in table.items():
        assert row["predicate"] and row["causal_language"] and row["note"].strip()
        assert row["family"] == cnl.REGISTRY[name].family
    assert json.loads(json.dumps(ad.mapping_table())) == ad.mapping_table()


# --- the mapping, and what it does not collapse ---------------------------------------------------

def test_distinct_predicates_do_not_collapse_onto_one_target():
    """Where the schema can tell them apart, the mapping does too."""
    edges = {name: camo(name)["records"]["edge"] for name in CASES}
    assert edges["decrease"]["predicate"] == "disrupts"
    assert edges["unspecified"]["predicate"] == "regulates"
    assert edges["enables"]["predicate"] == "enables"
    assert edges["hedged"]["predicate"] == "prevents"
    assert edges["bare_association"]["predicate"] == "associated_with"
    # An association with a statistic is the schema's own correlated_with.
    assert edges["association"]["predicate"] == "correlated_with"
    assert edges["association"]["causal_language"] == "associational"
    # Necessity and sufficiency are slots, not predicates folded together.
    assert edges["necessity"]["necessity"] == "explicitly_asserted"
    assert edges["sufficiency"]["sufficiency"] == "explicitly_asserted"
    assert "sufficiency" not in edges["necessity"]
    assert edges["necessity"]["predicate"] == edges["sufficiency"]["predicate"] == "causes"


def test_where_the_schema_cannot_tell_them_apart_the_adapter_says_so():
    """The sign of an influence has no edge slot, so it is reported unmapped."""
    conversion = camo("influence")
    parts = {item["part"]: item for item in conversion["unmapped"]}
    assert parts["predicate_direction"]["value"] == "positive"
    assert "no edge slot for the sign" in parts["predicate_direction"]["reason"]
    assert conversion["lossy"] is True
    # A negative influence maps to a predicate whose own definition is negative,
    # so there is nothing left unmapped about its sign.
    assert "predicate_direction" not in {item["part"]
                                         for item in camo("decrease")["unmapped"]}
    # An association's sign has no slot either.
    assert "predicate_direction" in {item["part"] for item in camo("association")["unmapped"]}


def test_a_measured_null_and_a_denied_claim_land_together_and_that_is_reported():
    null, denied = camo("null"), camo("denied")
    assert null["records"]["edge"]["negated"] is True
    assert denied["records"]["edge"]["negated"] is True
    assert null["records"]["edge"]["causal_language"] == "no_relationship"
    assert denied["records"]["edge"]["causal_language"] == "no_relationship"
    # The controlled language keeps them apart; the schema cannot, and the note
    # on the conversion is where that is recorded.
    assert null["cnl_record"]["predicate"]["name"] != denied["cnl_record"]["predicate"]["name"]
    assert any("cannot distinguish a denied relationship" in note
               for note in denied["notes"])


def test_a_hedge_weakens_the_claim_strength_and_is_recorded():
    conversion = camo("hedged")
    assert conversion["records"]["edge"]["causal_language"] == "uncertain_causal"
    assert any("is a hedge" in note for note in conversion["notes"])
    # An unhedged epistemic status has nowhere to go, and says so.
    assert "modality" in {item["part"] for item in camo("influence")["unmapped"]}


def test_every_context_key_reaches_the_slot_the_schema_has_for_it():
    edge = camo("influence")["records"]["edge"]
    assert edge["scope"] == "contingent"                       # IF
    assert edge["context_dependence"]["scope_conditions"] == ["the canopy closes"]
    assert edge["context_dependence"]["geographic_scope"] == "a degraded woodlot"   # WHERE
    assert edge["temporal_extent"]["time_since_intervention_text"] == "three growing seasons"
    assert edge["strength"]["quantitative_value"] == "34%"     # AMOUNT, verbatim
    assert edge["comparator"][0]["comparator_description"] == "unthinned controls"
    assert edge["annotation_notes"] == "two blocks pooled"     # NOTE


def test_a_key_the_schema_has_no_slot_for_is_kept_verbatim_as_unmapped():
    conversion = ad.CamoAdapter().convert(
        statement("[grazing | ecoskos:1] OBSERVED DECREASES [cover | ecoskos:2] "
                  "POPULATION [Bouteloua gracilis] ATTRIBUTION [CITED: Smith 2001] ."))
    parts = {item["part"]: item["value"] for item in conversion["unmapped"]}
    assert parts["POPULATION"] == "Bouteloua gracilis"
    assert parts["ATTRIBUTION"] == "CITED: Smith 2001"
    assert conversion["lossy"] is True


# --- grounding, and the refusal to invent one -------------------------------------------------------

def test_a_grounded_filler_becomes_the_nodes_required_term():
    nodes = camo("influence")["records"]["nodes"]
    assert nodes[0] == {"id": "node_0", "name": "canopy thinning",
                        "entity_term": "ecoskos:0000111"}
    assert nodes[1]["entity_term"] == "ecoskos:0000222"


def test_an_unresolved_grounding_makes_the_conversion_incomplete_not_invented():
    conversion = ad.CamoAdapter().convert(
        statement("[canopy thinning] OBSERVED INCREASES [seedling density] ."),
        philosophical_accounts=["interventionist"])
    assert conversion["status"] == "incomplete"
    missing = {(item["slot"], item.get("role")) for item in conversion["missing"]}
    assert ("entity_term", "source") in missing and ("entity_term", "target") in missing
    for node in conversion["records"]["nodes"]:
        assert "entity_term" not in node          # nothing was made up
        assert node["name"]
    assert all("no identifier was invented" in item["reason"]
               for item in conversion["missing"])


def test_a_slot_the_schema_requires_and_the_language_lacks_is_named():
    conversion = camo("influence")
    assert conversion["status"] == "incomplete"
    assert [item["slot"] for item in conversion["missing"]] == ["philosophical_accounts"]
    assert "does not carry one" in conversion["missing"][0]["reason"]
    supplied = camo("influence", philosophical_accounts=["interventionist", "counterfactual"])
    assert supplied["status"] == "complete" and supplied["missing"] == []
    assert supplied["records"]["edge"]["philosophical_accounts"] == ["interventionist",
                                                                    "counterfactual"]


# --- schema validation --------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def camo_checker():
    if not CAMO_SCHEMA.is_file():
        pytest.skip(f"{CAMO_SCHEMA} is not on this machine; run the app with --camo once")
    from apps.interstitial.engine import model_support as support
    checker = support.LinkmlChecker(CAMO_SCHEMA)
    valid, messages = checker.check({"graph_id": "g", "schema_version": "0.10.0",
                                     "nodes": [], "edges": []})
    if valid is None:
        pytest.skip(f"linkml cannot run here: {messages}")
    return checker


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_complete_conversion_validates_against_the_real_camo_schema(name, camo_checker):
    adapter = ad.CamoAdapter(CAMO_SCHEMA)
    conversion = adapter.convert(statement(CASES[name]),
                                 philosophical_accounts=["interventionist"],
                                 original_sentence="the interstitial sentence")
    assert conversion["status"] == "complete", conversion["missing"]
    graph = adapter.graph(conversion)
    valid, messages = camo_checker.check(graph)
    assert valid is True, messages


def test_an_incomplete_conversion_really_is_invalid(camo_checker):
    """The honest consequence: incomplete means the graph does not validate."""
    adapter = ad.CamoAdapter(CAMO_SCHEMA)
    conversion = adapter.convert(statement("[thinning] OBSERVED INCREASES [density] ."))
    assert conversion["status"] == "incomplete"
    valid, messages = camo_checker.check(adapter.graph(conversion))
    assert valid is False and messages


def test_an_invented_slot_would_be_caught(camo_checker):
    adapter = ad.CamoAdapter(CAMO_SCHEMA)
    conversion = adapter.convert(statement(CASES["decrease"]),
                                 philosophical_accounts=["interventionist"])
    graph = adapter.graph(conversion)
    graph["edges"][0]["sign_of_effect"] = "negative"      # the slot the schema lacks
    valid, messages = camo_checker.check(graph)
    assert valid is False
    assert any("sign_of_effect" in message for message in messages)


# --- WARP -----------------------------------------------------------------------------------------------

def test_the_warp_adapter_reports_itself_unavailable_without_the_release():
    conversion = ad.WarpAdapter(None).convert(statement(CASES["influence"]))
    assert conversion["status"] == "unavailable" and conversion["records"] is None
    assert "interstitial warp_snapshot acquire" in conversion["missing"][0]["reason"]


def test_the_warp_adapter_uses_the_releases_own_predicate_enum(warp_schema):
    adapter = ad.WarpAdapter(warp_schema)
    assert adapter.available()
    allowed = set(warp_schema.enum_values("CausalPredicateEnum"))
    for name in CASES:
        conversion = adapter.convert(statement(CASES[name]))
        assert conversion["status"] == "complete", conversion["missing"]
        record = conversion["records"]["statement"]
        assert record["predicate"] in allowed
        assert record["causal_language"] in ("direct_causal", "uncertain_causal",
                                             "associational", "no_relationship")
        assert record["modality"] in ("observed", "inferred")
    assert adapter.provenance()["commit"]


def test_the_warp_record_carries_the_qualifiers_warp_has_slots_for(warp_schema):
    conversion = ad.WarpAdapter(warp_schema).convert(statement(CASES["influence"]))
    record = conversion["records"]["statement"]
    assert record["scope"] == "contingent"
    assert record["context"]["scope_conditions"] == ["the canopy closes"]
    assert record["temporal_extent"]["time_since_intervention_text"] == "three growing seasons"
    assert record["predicate_qualifiers"]["effect_strength"]["quantitative_value"] == "34%"
    assert record["comparator"]["comparator_description"] == "unthinned controls"
    assert any("written by warp_fit" in note for note in conversion["notes"])
    # What a statement's own provenance needs is not this adapter's to invent.
    assert {item["part"] for item in conversion["unmapped"]} >= {"WHERE", "NOTE"}


def test_a_warp_statement_validates_as_the_releases_own_class(warp_schema, warp_release):
    """Schema validation on the live release, not on a copy of its vocabulary."""
    adapter = ad.WarpAdapter(warp_schema)
    conversion = adapter.convert(statement(CASES["decrease"]), handle="s1",
                                 subject="node_1", object="node_2")
    record = dict(conversion["records"]["statement"])
    group = warp_schema.group("causal")
    record["type"] = group.statement_class
    for slot in ("original_text", "statementText"):
        record[slot] = "the interstitial sentence"
    found = warp_schema.slot(group.statement_class, "predicate")
    assert found is not None and record["predicate"] in set(
        warp_schema.enum_values(group.predicate_enum))
    # Every slot the adapter wrote is a slot the class actually has.
    for slot in record:
        assert warp_schema.slot(group.statement_class, slot) is not None, slot


# --- convert_all ------------------------------------------------------------------------------------------

def test_convert_all_runs_every_adapter_over_one_record():
    found = ad.convert_all(statement(CASES["null"]),
                           philosophical_accounts=["counterfactual"])
    assert set(found) == {"camo", "warp"}
    assert found["camo"]["status"] == "complete"
    assert found["warp"]["status"] == "unavailable"       # no release passed
    assert found["camo"]["records"]["edge"]["negated"] is True
    assert json.loads(json.dumps(found)) == found
