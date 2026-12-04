"""Target-aware retrieval regressions; no network or model calls."""
from types import SimpleNamespace

import pytest

from apps.warp.core.vocab_sources import LookupError, Sources
from apps.warp.core.warp_identifiers import Target
from apps.warp.core.warp_terms import TargetedGateway


class FakeSources:
    def __init__(self):
        self.calls = []
        self.records = {}
        self.terms = {}
        self.bridge = {"candidates": {}, "names": [], "errors": []}

    def ols_candidates(self, query, ontology, found, errors, **kwargs):
        self.calls.append((ontology, query))
        value = self.records.get((ontology, query), {})
        if isinstance(value, Exception):
            raise value
        found.update(value)

    def elmo(self):
        if isinstance(self.terms, Exception):
            raise self.terms
        return self.terms

    def ncbi_from_wikidata(self, queries):
        self.calls.append(("bridge", queries))
        return self.bridge

    def wikidata_search(self, query):
        self.calls.append(("wikidata", query))
        return ["Q9000001"]

    def verify(self, curie):
        return {"id": curie, "label": "Fixture place", "provider": "wikidata"}


def search(sources, label="soil", prefixes=("ENVO",), kind="environment"):
    gateway = TargetedGateway("unused", {}, sources=sources)
    return gateway.search({"label": label, "kind": kind}, Target("fixture", prefixes, "class"))


def test_only_target_ontologies_are_queried():
    sources = FakeSources()
    result = search(sources)
    assert sources.calls == [("envo", "soil")]
    assert result["candidates"] == [] and result["errors"] == []


def test_provider_failure_is_audited_and_other_ontologies_continue():
    sources = FakeSources()
    sources.records[("envo", "height")] = LookupError("ENVO unavailable")
    sources.records[("pato", "height")] = {"PATO:9000001": {"label": "height"}}
    result = search(sources, "height", ("ENVO", "PATO"), "quality")
    assert result["errors"] == ["ENVO unavailable"]
    assert result["candidates"][0]["id"] == "PATO:9000001"


def test_unrelated_taxon_hits_do_not_block_bridge():
    sources = FakeSources()
    sources.records[("ncbitaxon", "Ruby-crowned Kinglet")] = {
        "NCBITaxon:9000001": {"label": "unrelated organism"}}
    sources.bridge["candidates"] = {"NCBITaxon:9000002": {
        "label": "Corthylio calendula", "identifier_match": True}}
    result = search(sources, "Ruby-crowned Kinglet", ("NCBITaxon",), "taxon")
    assert ("bridge", ["Ruby-crowned Kinglet"]) in sources.calls
    assert any(c["id"] == "NCBITaxon:9000002" for c in result["candidates"])


def test_exact_taxon_does_not_need_bridge():
    sources = FakeSources()
    sources.records[("ncbitaxon", "Cakile edentula")] = {
        "NCBITaxon:9000001": {"label": "Cakile edentula"}}
    search(sources, "Cakile edentula", ("NCBITaxon",), "taxon")
    assert not any(provider == "bridge" for provider, _ in sources.calls)


def test_bridge_scientific_name_is_searched_without_ncbi_identifier():
    sources = FakeSources()
    sources.bridge["names"] = ["Corthylio calendula"]
    sources.records[("ncbitaxon", "Corthylio calendula")] = {
        "NCBITaxon:9000001": {"label": "Corthylio calendula"}}
    result = search(sources, "Ruby-crowned Kinglet", ("NCBITaxon",), "taxon")
    assert result["candidates"][0]["id"] == "NCBITaxon:9000001"
    assert ("ncbitaxon", "Corthylio calendula") in sources.calls


@pytest.mark.parametrize("label", ["fencing", "planting", "seeding", "fertilizer application"])
def test_elmo_actions_rank_without_process_suffix(label):
    sources = FakeSources()
    sources.terms = {"ELMO:9000001": {"id": "ELMO:9000001", "label": label + " process"},
                     "ENVO:9000002": {"id": "ENVO:9000002", "label": label}}
    result = search(sources, label, ("ELMO",), "intervention")
    assert [c["id"] for c in result["candidates"]] == ["ELMO:9000001"]
    assert sources.calls == []


@pytest.mark.parametrize("error", [LookupError("offline"), ValueError("invalid JSON"), OSError("missing file")])
def test_elmo_load_failure_is_not_a_vocabulary_gap(error):
    sources = FakeSources()
    sources.terms = error
    result = search(sources, "planting", ("ELMO",), "intervention")
    assert result["errors"] == [str(error)] and result["candidates"] == []


def test_place_uses_wikidata_only_when_allowed():
    sources = FakeSources()
    result = search(sources, "Ontario", ("wd", "place"), "other")
    assert sources.calls == [("wikidata", "Ontario")]
    assert result["candidates"][0]["id"] == "wd:Q9000001"


def test_unknown_provider_is_incomplete_but_local_prefix_is_not():
    result = search(FakeSources(), prefixes=("NEW", "term"))
    assert result["errors"] == ["No terminology provider configured for prefix NEW"]


def test_failed_detail_does_not_discard_later_search_hits():
    sources = Sources(SimpleNamespace(), {"ENVO": "http://example.org/ENVO_"}, [])
    sources.ols_search = lambda *args: [
        {"iri": "http://example.org/ENVO_9000001", "label": "soil"},
        {"iri": "http://example.org/ENVO_9000002", "label": "soil material"}]
    def verify(curie):
        if curie.endswith("1"):
            raise LookupError("missing detail")
        return {"id": curie, "label": "soil material"}
    sources.verify = verify
    found, errors = {}, []
    sources.ols_candidates("soil", "envo", found, errors)
    assert list(found) == ["ENVO:9000002"]
    assert errors == ["missing detail"]
