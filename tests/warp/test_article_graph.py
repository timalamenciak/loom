"""Tests for apps.warp.core.article_graph (NetworkX MultiDiGraph + exports)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import networkx as nx
import pytest

from apps.warp.core import article_graph, warp_adapter, warp_snapshot


def _any_snapshot():
    root = Path(__file__).resolve().parents[2] / "config" / "warp" / "snapshots"
    for commit in (
        "3b2d0153adc67906b59876bc7fa9cd8ce6e89c22",
        "711ae33e5c21d1d47b9309d2fa74e99a6fb7dfda",
    ):
        if (root / commit).is_dir():
            return warp_snapshot.load(commit=commit)
    pytest.skip("No local WARP snapshot available")


def _sample_state():
    return {
        "id": "23b6c56f4f84459991117db91d2d616c",
        "filename": "Desserud2013.pdf",
        "citation": "Desserud & Naeth (2013)",
        "source_document": {
            "record": {"doi": "10.1016/j.jenvman.2012.11.001", "year": 2013}
        },
        "findings": [
            {
                "finding_id": "f3",
                "sentence": "High straw treatment (1 kg/m2) increased Festuca hallii shoot biomass.",
                "source_span": {
                    "text": "F. hallii biomass was greater.",
                    "section": "results",
                },
                "checks": {"span_status": "exact"},
                "freshness": {"status": "accepted", "reasons": []},
                "annotation": {
                    "format": "interstitial-annotation/1",
                    "fragment_hash": "hash-f3",
                    "review": {"decision": "accepted"},
                    "validation": {"valid": True, "layers": []},
                    "rendering": {
                        "terms": {
                            "NCBITaxon:1234500": {
                                "label": "Festuca hallii",
                                "source": "ols",
                            },
                            "ENVO:00003869": {"label": "straw", "source": "ols"},
                        },
                        "statements": {
                            "@s1": {
                                "sentence": "Straw increased Festuca hallii shoot biomass."
                            }
                        },
                    },
                    "grounding": {
                        "nodes": [],
                        "gaps": [
                            {
                                "key": "gapbiomass123456",
                                "label": "shoot biomass",
                                "why": "no match",
                                "target": {
                                    "path": "template:attribute_of_population.attribute"
                                },
                            }
                        ],
                    },
                    "fragment": {
                        "records": {
                            "nodes": [
                                {
                                    "id": "node:h1",
                                    "name": "High straw treatment",
                                    "entity_type": "management_intervention",
                                    "entity_term": "ENVO:00003869",
                                },
                                {
                                    "id": "node:h2",
                                    "name": "Festuca hallii shoot biomass",
                                    "entity_type": "taxon",
                                    "entity_term": "NCBITaxon:1234500",
                                },
                            ],
                            "node_definitions": [
                                {
                                    "node": "node:h2",
                                    "template": "attribute_of_population",
                                    "fillers": [
                                        {
                                            "var": "attribute",
                                            "label": "shoot biomass",
                                            "value": "TODO:gap-gapbiomass123456",
                                        },
                                        {
                                            "var": "taxon",
                                            "label": "Festuca hallii",
                                            "value": "NCBITaxon:1234500",
                                        },
                                    ],
                                }
                            ],
                            "causal_statements": [
                                {
                                    "id": "@s1",
                                    "subject": "node:h1",
                                    "predicate": "causes",
                                    "object": "node:h2",
                                    "scope": "assertional",
                                    "modality": "observed",
                                    "negated": False,
                                    "causal_language": "direct_causal",
                                }
                            ],
                        }
                    },
                },
            },
            {
                "finding_id": "f23",
                "sentence": "Festuca hallii shoot biomass was negatively correlated with prior-year pH.",
                "source_span": {
                    "text": "negatively correlated with pH",
                    "section": "results",
                },
                "checks": {"span_status": "not_found"},
                "freshness": {"status": "invalid", "reasons": ["validation failed"]},
                "annotation": {
                    "format": "interstitial-annotation/1",
                    "fragment_hash": "hash-f23",
                    "validation": {
                        "valid": False,
                        "layers": [
                            {
                                "check": "source_fidelity",
                                "messages": [
                                    {
                                        "severity": "error",
                                        "message": "the source quotation was not found in the article",
                                    }
                                ],
                            }
                        ],
                    },
                    "rendering": {
                        "terms": {
                            "NCBITaxon:1234500": {
                                "label": "Festuca hallii",
                                "source": "ols",
                            }
                        },
                        "statements": {},
                    },
                    "grounding": {"nodes": [], "gaps": []},
                    "fragment": {
                        "records": {
                            "nodes": [
                                {
                                    "id": "node:h1",
                                    "name": "Festuca hallii shoot biomass",
                                    "entity_type": "taxon",
                                    "entity_term": "NCBITaxon:1234500",
                                },
                                {
                                    "id": "node:h2",
                                    "name": "prior-year soil pH",
                                    "entity_type": "environmental_variable",
                                    "entity_term": "ENVO:00001998",
                                },
                            ],
                            "node_definitions": [
                                {
                                    "node": "node:h1",
                                    "template": "attribute_of_population",
                                    "fillers": [
                                        {
                                            "var": "attribute",
                                            "label": "shoot biomass",
                                            "value": "TODO:gap-gapbiomass123456",
                                        },
                                        {
                                            "var": "taxon",
                                            "label": "Festuca hallii",
                                            "value": "NCBITaxon:1234500",
                                        },
                                    ],
                                }
                            ],
                            "causal_statements": [
                                {
                                    "id": "@s1",
                                    "subject": "node:h2",
                                    "predicate": "correlated_with",
                                    "object": "node:h1",
                                    "scope": "assertional",
                                    "negated": False,
                                    "causal_language": "associational",
                                }
                            ],
                        }
                    },
                },
            },
        ],
    }


def test_build_interstitial_graph_merges_canonical_nodes_and_exports():
    schema = warp_adapter.open_schema(_any_snapshot())
    state = _sample_state()
    G = article_graph.build_interstitial_graph(schema, state)

    # 4 raw nodes across 2 findings collapse to 3 canonical nodes because
    # Festuca hallii shoot biomass shares the identical template + fillers.
    assert G.number_of_nodes() == 3
    assert G.number_of_edges() == 2

    payload = article_graph.to_ui_payload(
        G, skos_counts={"skos_candidates": 1, "skos_synonyms": 0}
    )
    assert payload["format"] == article_graph.FORMAT
    assert payload["summary"]["node_count"] == 3
    assert payload["summary"]["edge_count"] == 2
    assert payload["summary"]["edges_accepted"] == 1
    assert payload["summary"]["edges_invalid"] == 1
    assert payload["summary"]["nodes_with_gaps"] == 1

    merged = next(n for n in payload["nodes"] if "shoot biomass" in n["label"])
    assert len(merged["occurrences"]) == 2
    assert merged["has_gaps"] is True
    assert isinstance(merged["x"], float) and isinstance(merged["y"], float)

    bad_edge = next(e for e in payload["edges"] if e["finding_id"] == "f23")
    assert bad_edge["source_fidelity_failed"] is True
    assert bad_edge["polarity"] == "-"

    pos_edge = next(e for e in payload["edges"] if e["finding_id"] == "f3")
    assert pos_edge["polarity"] == "+"

    # Node-link JSON round-trip
    raw_json = article_graph.to_node_link_json(G)
    parsed = json.loads(raw_json.decode("utf-8"))
    rebuilt = nx.node_link_graph(parsed, edges="edges")
    assert rebuilt.number_of_nodes() == 3
    assert rebuilt.number_of_edges() == 2

    # GraphML round-trip
    raw_gml = article_graph.to_graphml(G)
    rebuilt_gml = nx.read_graphml(io.BytesIO(raw_gml))
    assert rebuilt_gml.number_of_nodes() == 3
    assert rebuilt_gml.number_of_edges() == 2
