"""The open TS4NFDI gateway search (apps.warp.core.warp_terms.Gateway)."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.warp.core.vocab_sources import LookupError
from apps.warp.core.warp_terms import Gateway

CONCEPT = dict(
    label="canopy cover",
    definition="Area covered by plants",
    synonyms=[],
    kind="quality",
    slot="measured_attribute",
    parent_query="area",
    evidence_text="canopy cover",
)
TERM = dict(
    id="PATO:1",
    iri="http://purl.obolibrary.org/obo/PATO_1",
    label="canopy cover",
    definition="Area covered by plants",
    synonyms=[],
    obsolete=False,
    provider="ts4nfdi",
)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.gateway = Gateway(
            Path(self.temp.name), {"PATO": "http://purl.obolibrary.org/obo/PATO_"}
        )

    def test_gateway_parses_reified_synonyms_and_verifies_detail_iri(self):
        gateway = self.gateway
        raw = dict(
            iri=TERM["iri"],
            label="canopy cover",
            descriptions=["Area covered by plants"],
            synonyms=[{"value": "vegetation cover"}],
            obsolete=False,
            ontology="pato",
            source_name="ebi",
        )
        envelope = {
            "collection": [raw],
            "responseConfig": {"databases": [{"statusCode": 200}]},
        }
        with patch.object(gateway.http, "get", return_value=envelope) as fetch:
            result = gateway.search(CONCEPT)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result["candidates"][0]["id"], "PATO:1")
        self.assertIn("vegetation cover", result["candidates"][0]["synonyms"])
        self.assertIn("/artefacts/pato/resources/classes/", fetch.call_args.args[0])
        other = copy.deepcopy(envelope)
        other["collection"][0]["iri"] = "http://example.org/wrong"
        with patch.object(gateway.http, "get", side_effect=[envelope, other]):
            result = gateway.search(CONCEPT)
        self.assertFalse(result["candidates"])
        self.assertTrue(result["errors"])

    def test_empty_gateway_payload_is_reported_as_no_records(self):
        gateway = self.gateway
        with patch.object(gateway.http, "get", return_value=[]):
            with self.assertRaisesRegex(LookupError, "no records"):
                gateway.get("https://example.org/detail")

    def test_gateway_rejects_partial_or_malformed_payload(self):
        gateway = self.gateway
        for payload in (
            None,
            {"collection": []},
            {
                "collection": [],
                "responseConfig": {
                    "databases": [{"statusCode": 200}, {"statusCode": 503}]
                },
            },
        ):
            with (
                self.subTest(payload=payload),
                patch.object(gateway.http, "get", return_value=payload),
            ):
                with self.assertRaises(LookupError):
                    gateway.get("https://example.org/search")
