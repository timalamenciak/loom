"""Prototype terms in the term picker: scoping, ranking, replacements, the
badge's data, and the release version recorded with a choice."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.urls import reverse

from apps.annotation import services
from apps.ecoskos import picker
from apps.warp import terms
from tests.annotation.conftest import span

pytestmark = pytest.mark.django_db

QUALITY = "template:attribute_of_population.attribute"  # PATO or OBA
TAXON = "template:attribute_of_population.taxon"  # NCBITaxon
LOOKUP_JS = Path(__file__).resolve().parents[3] / "static" / "js" / "term-lookup.js"


def upstream(identifier, label):
    return {
        "id": identifier,
        "label": label,
        "definition": f"An upstream term: {label}.",
        "provider": "ols",
    }


def ids(found):
    return [c["id"] for c in found["candidates"]]


@pytest.fixture
def schema(aset):
    return services.schema_of(aset)


@pytest.fixture
def offline(monkeypatch):
    """Upstream records the offline search returns, set per test."""
    records: list[dict] = []
    monkeypatch.setattr(terms, "_offline", lambda schema, query: list(records))
    return records


def test_a_prototype_term_is_offered_only_where_it_fits(schema, ecoskos_release):
    quality = ids(terms.lookup(schema, QUALITY, "garlic mustard", online=False))
    # As its CURIE: this release declares ecoskos: and the variable takes it.
    assert "ecoskos:0000011" in quality  # target_ontology PATO
    taxon = ids(terms.lookup(schema, TAXON, "garlic mustard", online=False))
    assert not {"ecoskos:0000011", "TODO:ecoskos-0000011"} & set(taxon)
    # An ENVO term is not offered for a quality.
    assert not ids(terms.lookup(schema, QUALITY, "woodlot edge", online=False))
    # broad_match under PATO places a term as target_ontology does.
    assert "ecoskos:0000014" in ids(
        terms.lookup(schema, QUALITY, "openness of the", online=False)
    )
    # A term that names no ontology is offered everywhere: as its placeholder
    # where the slot does not take ecoskos: (taxa are NCBITaxon only).
    assert "TODO:ecoskos-0000013" in ids(
        terms.lookup(schema, TAXON, "canopy openness", online=False)
    )


def test_alt_labels_and_definitions_are_searched(schema, ecoskos_release):
    found = terms.lookup(schema, QUALITY, "invasive plant", online=False)
    assert ids(found) == []  # the scope note is not searched, only shown
    found = terms.lookup(schema, QUALITY, "a test term: garlic", online=False)
    assert ids(found) == ["ecoskos:0000011"]


def test_exact_label_first_whatever_its_source(schema, ecoskos_release, offline):
    offline.append(upstream("PATO:9100002", "openness of canopy layer"))
    found = terms.lookup(schema, QUALITY, "openness of the canopy", online=False)
    assert ids(found)[:2] == ["ecoskos:0000014", "PATO:9100002"]
    assert found["candidates"][0]["exact"] is True


def test_ontology_terms_rank_above_prototype_terms_at_equal_relevance(
    schema, ecoskos_release, offline
):
    offline.append(upstream("PATO:9100003", "garlic mustard performance"))
    found = terms.lookup(schema, QUALITY, "garlic mustard performance", online=False)
    assert ids(found)[:2] == ["PATO:9100003", "ecoskos:0000011"]


def test_a_term_that_names_no_ontology_ranks_last(schema, ecoskos_release, offline):
    offline.append(upstream("PATO:9100004", "canopy cover"))
    found = terms.lookup(schema, QUALITY, "canopy", online=False)
    assert ids(found)[-1] == "ecoskos:0000013"
    assert found["candidates"][-1]["unscoped"] is True


def test_a_prototype_candidate_carries_what_the_badge_shows(schema, ecoskos_release):
    found = terms.lookup(schema, QUALITY, "garlic mustard", online=False)
    candidate = found["candidates"][0]
    assert candidate["prototype"] is True
    assert candidate["definition"] == "A test term: garlic mustard performance."
    assert candidate["scope_note"] == "How well an invasive plant does where it is"
    assert candidate["ecoskos"] == {
        "id": "ecoskos:0000011",
        "iri": "https://w3id.org/ecoskos/ECOSKOS_0000011",
        "status": "proposed",
        "version": "0.5.0",
    }
    # The picker draws the badge, and the definition and scope note on hover
    # or focus, tied to the option for a screen reader; no SKOS words.
    script = LOOKUP_JS.read_text(encoding="utf-8")
    assert "'Prototype term'" in script and "aria-describedby" in script
    assert "skos" not in script.lower().replace("ecoskos", "")


def test_a_replaced_term_offers_the_end_of_its_chain(
    schema, ecoskos_release, monkeypatch
):
    class Sources:
        @staticmethod
        def verify(curie):
            assert curie == "PATO:0000001"
            return {
                "label": "quality",
                "definition": "A dependent entity.",
                "provider": "ols",
            }

    class Gateway:
        sources = Sources()

        def search(self, concept, target):
            return {"candidates": [], "errors": []}

    monkeypatch.setattr(terms, "gateway", lambda schema: Gateway())
    # stem vigor -> stem vigour -> stem vigour index (accepted) -> PATO:0000001
    found = terms.lookup(schema, QUALITY, "stem vigor", online=True)
    assert ids(found) == ["PATO:0000001"]
    choice = found["candidates"][0]
    assert choice["label"] == "quality" and choice["ineligible"] == []
    assert choice["instead_of"] == {"id": "ecoskos:0000015", "label": "stem vigor"}
    # The accepted term itself is not offered either.
    assert ids(terms.lookup(schema, QUALITY, "stem vigour index", online=True)) == [
        "PATO:0000001"
    ]


def test_a_chain_to_a_prototype_term_offers_it(schema, ecoskos_release):
    found = terms.lookup(schema, QUALITY, "mustard performance", online=False)
    assert ids(found) == ["ecoskos:0000011"]
    assert found["candidates"][0]["instead_of"]["id"] == "ecoskos:0000018"


def test_a_rejected_term_offers_nothing(schema, ecoskos_release):
    assert ids(terms.lookup(schema, QUALITY, "restoration vibe", online=False)) == []


def test_without_a_release_ontology_search_is_unchanged(schema):
    query = "a"
    found = terms.lookup(schema, "CausalNode.entity_term", query, online=False)
    offline = {c["id"] for c in terms._offline(schema, query)}
    # The same records, each still marked with what the slot cannot take.
    assert set(ids(found)) <= offline
    assert len(found["candidates"]) == min(len(offline), terms.LIMIT)
    assert not any(c.get("prototype") for c in found["candidates"])
    assert all(isinstance(c["ineligible"], list) for c in found["candidates"])


def test_choosing_a_prototype_term_records_its_release(
    client, aset, people, ecoskos_release
):
    client.force_login(people["annie"])
    url = reverse("annotation-term-select", args=[aset.pk])
    chosen = client.post(url, {"id": "TODO:ecoskos-0000011", "label": "spoofed"})
    assert chosen.json() == {"ok": True}
    aset.refresh_from_db()
    entry = aset.selected_terms[-1]
    assert entry["label"] == "garlic mustard performance"  # from the database
    assert entry["ecoskos_version"] == "0.5.0"
    assert entry["iri"] == "https://w3id.org/ecoskos/ECOSKOS_0000011"
    refused = client.post(url, {"id": "TODO:ecoskos-0000017", "label": "accepted"})
    assert refused.status_code == 400


def test_a_saved_statement_records_the_release_of_its_prototype_terms(
    aset, people, ecoskos_release
):
    user = people["annie"]
    services.select_term(aset, user, {"id": "TODO:ecoskos-0000011"})
    subject = services.create_node(
        aset, user, {"name": "nitrogen addition", "entity_term": "TODO:nitrogen"}
    )
    obj = services.create_node(
        aset, user, {"name": "grass biomass", "entity_term": "TODO:ecoskos-0000011"}
    )
    statement = services.create_statement(
        aset,
        user,
        "causal",
        {"subject": subject.handle, "predicate": "causes", "object": obj.handle},
        [span(aset, user, "Nitrogen addition increased").pk],
    )
    assert statement.validation["valid"], statement.validation
    assert statement.validation["prototype_terms"] == [
        {
            "id": "TODO:ecoskos-0000011",
            "ecoskos_id": "ecoskos:0000011",
            "iri": "https://w3id.org/ecoskos/ECOSKOS_0000011",
            "ecoskos_version": "0.5.0",
        }
    ]


def test_placeholders_round_trip():
    assert picker.placeholder("ecoskos:0000011") == "TODO:ecoskos-0000011"
    assert picker.curie_of("TODO:ecoskos-0000011") == "ecoskos:0000011"
    assert picker.curie_of("TODO:garlic") is None
    assert picker.used_in({"a": ["TODO:ecoskos-0000011", "x"]}) == {
        "TODO:ecoskos-0000011"
    }
