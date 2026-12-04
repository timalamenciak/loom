"""Adapters: faithful where the schema allows it, explicit where it does not.

The tests build a WARP `CausalStatement` from a controlled sentence against
the pinned release's own enum and classes; they skip where the release is not
on the machine.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine.research import corpus_cnl_adapters as ad

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")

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


def warp(name, warp_schema, **options):
    return ad.WarpAdapter(warp_schema).convert(statement(CASES[name]), **options)


# --- the interface -----------------------------------------------------------------------------

def test_the_adapter_registry_offers_warp():
    found = ad.adapters()
    assert set(found) == {"warp"}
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

def test_distinct_predicates_do_not_collapse_onto_one_target(warp_schema):
    """Where the schema can tell them apart, the mapping does too."""
    records = {name: warp(name, warp_schema)["records"]["statement"] for name in CASES}
    assert records["decrease"]["predicate"] == "disrupts"
    assert records["unspecified"]["predicate"] == "regulates"
    assert records["enables"]["predicate"] == "enables"
    assert records["hedged"]["predicate"] == "prevents"
    assert records["bare_association"]["predicate"] == "associated_with"
    # An association with a statistic is the schema's own correlated_with.
    assert records["association"]["predicate"] == "correlated_with"
    assert records["association"]["causal_language"] == "associational"
    # Necessity and sufficiency are slots, not predicates folded together.
    assert records["necessity"]["necessity"] == "explicitly_asserted"
    assert records["sufficiency"]["sufficiency"] == "explicitly_asserted"
    assert "sufficiency" not in records["necessity"]
    assert records["necessity"]["predicate"] == records["sufficiency"]["predicate"] == "causes"


def test_where_the_schema_cannot_tell_them_apart_the_adapter_says_so(warp_schema):
    """The sign of an influence has no slot, so it is reported unmapped."""
    conversion = warp("influence", warp_schema)
    parts = {item["part"]: item for item in conversion["unmapped"]}
    assert parts["predicate_direction"]["value"] == "positive"
    assert conversion["lossy"] is True
    # A negative influence maps to a predicate whose own definition is negative,
    # so there is nothing left unmapped about its sign.
    assert "predicate_direction" not in {item["part"]
                                         for item in warp("decrease", warp_schema)["unmapped"]}
    # An association's sign has no slot either.
    assert "predicate_direction" in {item["part"]
                                     for item in warp("association", warp_schema)["unmapped"]}


def test_a_measured_null_and_a_denied_claim_land_together_and_that_is_reported(warp_schema):
    null, denied = warp("null", warp_schema), warp("denied", warp_schema)
    for conversion in (null, denied):
        assert conversion["records"]["statement"]["negated"] is True
        assert conversion["records"]["statement"]["causal_language"] == "no_relationship"
    # The controlled language keeps them apart; the schema cannot, and the note
    # on the conversion is where that is recorded.
    assert null["cnl_record"]["predicate"]["name"] != denied["cnl_record"]["predicate"]["name"]
    assert any("cannot distinguish a denied relationship" in note
               for note in denied["notes"])


def test_a_hedge_weakens_the_claim_strength_and_is_recorded(warp_schema):
    conversion = warp("hedged", warp_schema)
    assert conversion["records"]["statement"]["causal_language"] == "uncertain_causal"
    assert conversion["records"]["statement"]["modality"] == "inferred"
    assert any("is a hedge" in note for note in conversion["notes"])


# --- WARP -----------------------------------------------------------------------------------------------

def test_the_warp_adapter_reports_itself_unavailable_without_the_release():
    conversion = ad.WarpAdapter(None).convert(statement(CASES["influence"]))
    assert conversion["status"] == "unavailable" and conversion["records"] is None
    assert "warp acquire" in conversion["missing"][0]["reason"]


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

def test_convert_all_runs_every_adapter_over_one_record(warp_schema):
    assert ad.convert_all(statement(CASES["null"]))["warp"]["status"] == "unavailable"
    found = ad.convert_all(statement(CASES["null"]), warp_schema=warp_schema)
    assert set(found) == {"warp"}
    assert found["warp"]["status"] == "complete"
    assert found["warp"]["records"]["statement"]["negated"] is True
    assert json.loads(json.dumps(found)) == found
