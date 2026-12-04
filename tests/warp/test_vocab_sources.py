"""Auditable ontology retrieval (apps.warp.core.vocab_sources).

Moved from the former EcoSKOS curation tests when that tool was removed; these
exercise only the retrieval half, which WARP grounding and warp_vocab share.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.warp.core.vocab_sources import HttpCache, LookupError, Sources


class HttpCacheTests(unittest.TestCase):
    def test_http_offline_miss_not_cached_as_no_match(self):
        with tempfile.TemporaryDirectory() as root:
            cache = HttpCache(Path(root) / "http", offline=True)
            with self.assertRaises(LookupError):
                cache.get("https://example.invalid/test")
            self.assertFalse(list(cache.directory.glob("*.json")))


class TaxonRetrievalTests(unittest.TestCase):
    """Taxon queries NCBITaxon can actually answer, and the Wikidata bridge."""

    def test_authority_and_open_nomenclature_are_stripped(self):
        from apps.warp.core.vocab_sources import taxon_queries

        self.assertEqual(
            taxon_queries(["Festuca campestris Rydb."]),
            ["Festuca campestris Rydb.", "Festuca campestris", "Festuca"],
        )
        self.assertEqual(taxon_queries(["Rosa spp."]), ["Rosa spp.", "Rosa"])
        self.assertEqual(
            taxon_queries(["Daphnia longispina complex"]),
            ["Daphnia longispina complex", "Daphnia longispina", "Daphnia"],
        )

    def test_vernacular_name_keeps_no_false_genus(self):
        from apps.warp.core.vocab_sources import taxon_queries

        self.assertEqual(taxon_queries(["black spruce"]), ["black spruce"])

    def test_wikidata_bridge_verifies_the_ncbi_id_it_is_given(self):
        calls = []

        class Stub:
            def get(self, url):
                calls.append(url)
                if "wbsearchentities" in url:
                    return {"search": [{"id": "Q576050"}]}
                if "wbgetentities" in url and "claims" in url:
                    return {
                        "entities": {
                            "Q576050": {
                                "claims": {
                                    "P685": [
                                        {"mainsnak": {"datavalue": {"value": "73321"}}}
                                    ],
                                    "P225": [
                                        {
                                            "mainsnak": {
                                                "datavalue": {
                                                    "value": "Regulus calendula"
                                                }
                                            }
                                        }
                                    ],
                                }
                            }
                        }
                    }
                raise LookupError("unexpected " + url)

        sources = Sources(
            Stub(), {"NCBITaxon": "http://purl.obolibrary.org/obo/NCBITaxon_"}, []
        )
        with patch.object(
            Sources,
            "verify",
            return_value={
                "id": "NCBITaxon:73321",
                "label": "Regulus calendula",
                "synonyms": [],
            },
        ):
            bridge = sources.ncbi_from_wikidata(["Ruby-crowned Kinglet"])
        self.assertIn("NCBITaxon:73321", bridge["candidates"])
        self.assertTrue(bridge["candidates"]["NCBITaxon:73321"]["identifier_match"])
        self.assertEqual(bridge["names"], ["Regulus calendula"])

    def test_a_failed_taxonomy_search_does_not_trigger_the_bridge(self):
        # "Alder Flycatcher" is in NCBITaxon as Empidonax alnorum. When that
        # search fails, bridging on the untranslated name reaches Wikidata's
        # alder tree instead, so a failure must stop the detour.
        class Stub:
            def get(self, url):
                return {"search": []}

        sources = Sources(
            Stub(), {"NCBITaxon": "http://purl.obolibrary.org/obo/NCBITaxon_"}, []
        )
        concept = {
            "label": "Alder Flycatcher",
            "kind": "taxon",
            "synonyms": [],
            "parent_query": "bird",
        }
        with (
            patch.object(
                Sources, "ols_candidates", side_effect=LookupError("OLS down")
            ),
            patch.object(Sources, "ncbi_from_wikidata") as bridge,
        ):
            result = sources.search(concept)
        bridge.assert_not_called()
        self.assertTrue(result["errors"])

    def test_identifier_match_outranks_a_closer_string_match(self):
        sources = Sources(None, {}, [])
        ordered = sources.order(
            [
                {
                    "id": "NCBITaxon:9999",
                    "label": "Gracilaria birdiae",
                    "synonyms": [],
                    "provider": "ols",
                },
                {
                    "id": "NCBITaxon:73321",
                    "label": "Regulus calendula",
                    "synonyms": [],
                    "provider": "ols",
                    "via": "wikidata:Q576050 P685",
                    "identifier_match": True,
                },
            ],
            ["Ruby-crowned Kinglet"],
        )
        self.assertEqual(ordered[0]["id"], "NCBITaxon:73321")

    def test_a_close_ontology_record_beats_weak_local_lookalikes(self):
        ordered = Sources(None, {}, []).order(
            [
                {
                    "id": "ecoskos:0000004",
                    "label": "native species",
                    "synonyms": [],
                    "provider": "ecoskos",
                },
                {
                    "id": "ecoskos:0000005",
                    "label": "shade-tolerant species",
                    "synonyms": [],
                    "provider": "ecoskos",
                },
                {
                    "id": "PCO:0000010",
                    "label": "community species richness",
                    "synonyms": [],
                    "provider": "ols",
                },
            ],
            ["species richness"],
        )
        self.assertEqual(ordered[0]["id"], "PCO:0000010")

    def test_an_exact_local_match_still_leads_an_exact_ontology_match(self):
        ordered = Sources(None, {}, []).order(
            [
                {
                    "id": "PCO:0000010",
                    "label": "species richness",
                    "synonyms": [],
                    "provider": "ols",
                },
                {
                    "id": "ecoskos:0000009",
                    "label": "species richness",
                    "synonyms": [],
                    "provider": "ecoskos",
                },
            ],
            ["species richness"],
        )
        self.assertEqual(ordered[0]["id"], "ecoskos:0000009")

    def test_wikidata_trails_the_ontologies_and_is_capped(self):
        from apps.warp.core.vocab_sources import TIER_CAPS

        candidates = [
            {
                "id": "wd:Q%d" % i,
                "label": "abundance",
                "synonyms": [],
                "provider": "wikidata",
            }
            for i in range(TIER_CAPS[3] + 4)
        ]
        candidates.append(
            {"id": "PATO:0000070", "label": "amount", "synonyms": [], "provider": "ols"}
        )
        ordered = Sources(None, {}, []).order(candidates, ["abundance"])
        self.assertEqual(ordered[0]["id"], "PATO:0000070")
        self.assertEqual(
            sum(1 for c in ordered if c["id"].startswith("wd:")), TIER_CAPS[3]
        )
