"""Tests for ecoskos-compliant SKOS Turtle export (candidate terms + synonyms)."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

from rdflib import BNode, Graph, URIRef
from rdflib.namespace import DCTERMS, RDF, SKOS

from apps.ecoskos import skos_export


def test_expand_term_iri_variants():
    assert str(skos_export.expand_term_iri("ecoskos:0000003")) == (
        "https://w3id.org/ecoskos/ECOSKOS_0000003"
    )
    assert str(skos_export.expand_term_iri("ENVO:00001998")) == (
        "http://purl.obolibrary.org/obo/ENVO_00001998"
    )
    assert str(skos_export.expand_term_iri("wd:Q5004045")) == (
        "http://www.wikidata.org/entity/Q5004045"
    )
    assert str(skos_export.expand_term_iri("https://example.org/x")) == (
        "https://example.org/x"
    )


def test_export_paper_skos_emits_valid_ecoskos_turtle_without_minting(monkeypatch):
    fake_release = SimpleNamespace(version="0.3.0")
    monkeypatch.setattr(skos_export, "active_release", lambda: fake_release)

    fake_cand = [
        {
            "key": "abc12345def67890",
            "label": "straw application",
            "alt_labels": ["high straw treatment"],
            "definition": "A soil amendment process that incorporates chopped straw into soil.",
            "notes": ["Observed in Alberta grassland restoration."],
            "slot_paths": ["template:intervention_with_level.action"],
            "sentences": [
                "High straw treatment (1 kg/m2) increased Festuca hallii shoot biomass."
            ],
            "target_ontology": "ELMO",
            "broad_matches": ["ELMO:3620502"],
            "created": dt.date(2026, 12, 22),
            "creator": SimpleNamespace(orcid="0000-0001-2345-6789"),
        }
    ]
    fake_syns = [
        SimpleNamespace(
            target_curie="CHEBI:28938",
            target_iri="http://purl.obolibrary.org/obo/CHEBI_28938",
            target_label="ammonium",
            synonym_label="NH4+",
        ),
        SimpleNamespace(
            target_curie="ecoskos:0000003",
            target_iri="https://w3id.org/ecoskos/ECOSKOS_0000003",
            target_label="shoot biomass",
            synonym_label="aboveground dry biomass",
        ),
    ]
    monkeypatch.setattr(
        skos_export,
        "collect_paper_candidates",
        lambda paper, state: (fake_cand, fake_syns),
    )

    state = {
        "id": "paper-1",
        "filename": "Desserud2013.pdf",
        "citation": "Desserud & Naeth (2013)",
        "source_document": {"record": {"doi": "10.1016/j.jenvman.2012.11.001"}},
    }
    raw, summary = skos_export.export_paper_skos(None, state)
    assert summary["candidate_concepts"] == 1
    assert summary["added_synonyms"] == 2
    assert summary["ecoskos_version"] == "0.3.0"

    g = Graph()
    g.parse(data=raw.decode("utf-8"), format="turtle")

    # No blank nodes allowed (matches ecoskos/scripts/ecoskos.py rule)
    assert not any(isinstance(s, BNode) for s in g.subjects())

    # ConceptScheme present
    assert (skos_export.SCHEME, RDF.type, SKOS.ConceptScheme) in g

    # Candidate uses provisional URI, never mints ecoskos:NNNNNNN
    cand_uri = URIRef("urn:loom:candidate:abc12345def67890")
    assert (cand_uri, RDF.type, SKOS.Concept) in g
    assert (cand_uri, SKOS.inScheme, skos_export.SCHEME) in g
    assert str(g.value(cand_uri, SKOS.prefLabel)) == "straw application"
    assert str(g.value(cand_uri, skos_export.META_NS.targetOntology)) == "ELMO"
    assert g.value(cand_uri, skos_export.ADMS.status) == skos_export.META_NS.proposed
    assert str(g.value(cand_uri, DCTERMS.identifier)) == "TODO:gap-abc12345def67890"
    assert not any(
        str(s).startswith("https://w3id.org/ecoskos/ECOSKOS_")
        and (s, RDF.type, SKOS.Concept) in g
        for s in g.subjects()
    )

    # Added synonyms attached to authoritative IRIs
    chebi = URIRef("http://purl.obolibrary.org/obo/CHEBI_28938")
    assert "NH4+" in {str(o) for o in g.objects(chebi, SKOS.altLabel)}
    eco = URIRef("https://w3id.org/ecoskos/ECOSKOS_0000003")
    assert "aboveground dry biomass" in {str(o) for o in g.objects(eco, SKOS.altLabel)}
