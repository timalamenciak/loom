"""Pipeline-stage wiring and Ollama transport regression tests (no network)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.interstitial.engine import schema_test as pipeline
from apps.interstitial.engine import schema_test_support as support
from apps.interstitial.engine import vocab_helper as vocab


class FakeCaller:
    model = "gemma4:31b"
    max_tokens = 1000
    structured = True
    def __init__(self):
        self.calls = []
    def usage_report(self):
        return {}
    def call(self, stage, system, user, schema, label=""):
        self.calls.append((stage, self.model, self.max_tokens))
        if stage == "vocab_concepts":
            return {"concepts": [{"label": "plant translocation", "definition": "Moving living plants to another site.",
                    "synonyms": [], "kind": "intervention", "slot": "entity_term",
                    "parent_query": "translocation", "evidence_text": "plant translocation"}]}, {}
        if stage == "vocab_reconcile":
            return {"action": "reuse", "target_id": "ecoskos:0000001", "broader": "", "definition": "",
                    "synonyms": [], "reason": "Equivalent existing local concept."}, {}
        return {}, {}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        # The real CAMO schema, so these need the checkout. Skip, naming the
        # fix, rather than failing on a machine that has not got it.
        self.camo = vocab.default_repo()
        if not (self.camo / "causalmosaic.yaml").is_file():
            self.skipTest(f"no CAMO checkout at {self.camo}; "
                          f"clone it and set ${vocab.CAMO_REPO_ENV}")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.schema = self.camo / "causalmosaic.yaml"
        self.argv = ["run", str(self.root / "run"), "--schema", str(self.schema),
                     "--backend", "ollama", "--base-url", "http://spark-1267:11434/v1",
                     "--model", "gemma4:31b", "--structured-output", "--with-vocab"]
        self.args = pipeline.parse_args(self.argv)
        self.run = pipeline.Run(self.root / "run")
        self.run.config = {"schema": str(self.schema)}
        self.run.papers_dir.mkdir(parents=True)
        self.paper = pipeline.Paper("paper1", str(self.root / "paper1.pdf"))
        pipeline.write_json(self.run.findings(self.paper), {"paper": {"paper_id": "paper1"}, "findings": [
            {"finding_id": "f1", "sentence": "plant translocation increased cover.",
             "source_span": {"text": "plant translocation increased cover."},
             "checks": {"span_status": "exact"}}]})
        self.fake = FakeCaller()
        self.caller = pipeline.StageCaller(self.fake, None, {})

    def test_ollama_thinking_control_and_schema(self):
        caller = support.OpenAICompatCaller(client=None, model="gemma4:31b", max_tokens=100,
                                            structured=True, backend="ollama")
        kwargs = caller._kwargs("system", "user", {"type": "object", "properties": {"x": {"type": "string"}}})
        self.assertEqual(kwargs["reasoning_effort"], "none")
        self.assertNotIn("extra_body", kwargs)
        caller.thinking = True
        self.assertEqual(caller._kwargs("s", "u")["reasoning_effort"], "medium")

    def test_other_endpoints_keep_existing_thinking_control(self):
        caller = support.OpenAICompatCaller(client=None, model="qwen", max_tokens=100)
        kwargs = caller._kwargs("s", "u")
        self.assertNotIn("reasoning_effort", kwargs)
        self.assertFalse(kwargs["extra_body"]["chat_template_kwargs"]["enable_thinking"])

    def test_ollama_needs_no_brine_key_in_both_entrypoints(self):
        with patch.dict(os.environ, {}, clear=True):
            caller = pipeline.build_caller(self.args, self.run)
            self.assertEqual(caller.client.api_key, "ollama")
            args = vocab.parse_args(["run", "input.json", "-o", str(self.root / "vocab"),
                                    "--backend", "ollama", "--base-url", "http://spark-1267:11434/v1"])
            self.assertEqual(vocab.make_caller(args).client.api_key, "ollama")

    def test_stage_override_does_not_leak_into_vocab(self):
        caller = pipeline.StageCaller(self.fake, None, {"fit": "fit-model"}, vocab_max_tokens=9000)
        caller.call("fit", "s", "u", {})
        caller.call("vocab_concepts", "s", "u", {})
        self.assertEqual(self.fake.calls[-1], ("vocab_concepts", "gemma4:31b", 9000))

    def test_vocab_stage_uses_shared_transport_and_writes_review_only(self):
        canonical = self.camo / "vocab/ecoskos_terms.tsv"
        before = canonical.read_bytes()
        search = {"candidates": [{"id": "ecoskos:0000001", "provider": "ecoskos", "status": "proposed"}],
                  "errors": [], "searched": []}
        with patch.object(vocab.Sources, "search", return_value=search):
            pipeline.stage5_vocab(self.run, self.caller, [self.paper], self.args)
            call_count = len(self.fake.calls)
            # Same saved inputs resume from the helper's model cache.
            pipeline.stage5_vocab(self.run, self.caller, [self.paper], self.args)
        self.assertEqual(len(self.fake.calls), call_count)
        self.assertEqual(self.run.config["vocabulary"]["status"], "complete")
        self.assertTrue((self.run.dir / "vocab/review.tsv").is_file())
        self.assertEqual(before, canonical.read_bytes())
        self.assertEqual([c[0] for c in self.fake.calls], ["vocab_concepts", "vocab_reconcile"])

    def test_vocab_failure_is_recorded_and_propagated(self):
        with patch.object(vocab, "run", side_effect=ValueError("fixture failure")):
            with self.assertRaisesRegex(RuntimeError, "Vocabulary stage failed"):
                pipeline.stage5_vocab(self.run, self.caller, [self.paper], self.args)
        self.assertEqual(pipeline.read_json(self.run.config_path)["vocabulary"]["status"], "failed")

    def test_dry_run_does_not_call_helper(self):
        self.args.dry_run = True
        with patch.object(vocab, "run") as helper:
            pipeline.stage5_vocab(self.run, self.caller, [self.paper], self.args)
            helper.assert_not_called()
        self.assertEqual(self.run.config["vocabulary"]["status"], "skipped_dry-run")

    def test_schema_mismatch_is_rejected_before_calls(self):
        other = self.root / "other.yaml"
        other.write_text("name: wrong", encoding="utf-8")
        self.run.config["schema"] = str(other)
        self.args.vocab_repo = self.camo
        with self.assertRaisesRegex(RuntimeError, "differs"):
            pipeline.vocab_repository(self.run, self.args)

    def test_full_pipeline_order_includes_vocab_before_report(self):
        order = []
        def stage(name):
            return lambda *a, **k: order.append(name)
        with patch.object(pipeline, "build_caller", return_value=self.fake), \
             patch.object(pipeline, "stage1_extract", side_effect=stage("extract")), \
             patch.object(pipeline, "stage2_fit", side_effect=stage("fit")), \
             patch.object(pipeline, "stage3_label", side_effect=stage("label")), \
             patch.object(pipeline, "stage4_roundtrip", side_effect=stage("roundtrip")), \
             patch.object(pipeline, "stage5_vocab", side_effect=stage("vocab")), \
             patch.object(pipeline.reporting, "build", side_effect=lambda *a: (order.append("report") or {"errors": {}})):
            self.assertEqual(pipeline.main(self.argv), 0)
        self.assertEqual(order, ["extract", "fit", "label", "roundtrip", "vocab", "report"])

    def test_standalone_vocab_subcommand(self):
        args = pipeline.parse_args(["vocab", str(self.run.dir), "--backend", "ollama",
                                    "--base-url", "http://spark-1267:11434/v1", "--model", "gemma4:31b"])
        self.assertEqual(args.command, "vocab")
        self.assertFalse(args.with_vocab)

    def test_repeating_verified_local_synonyms_is_allowed_but_invention_is_not(self):
        concept = {"label": "transplanting", "synonyms": [], "kind": "intervention"}
        target = {"id": "ecoskos:0000001", "label": "plant translocation", "provider": "ecoskos",
                  "status": "proposed", "synonyms": ["transplanting", "plant translocation process"]}
        result = {"action": "reuse", "target_id": target["id"], "broader": "", "definition": "",
                  "synonyms": target["synonyms"], "reason": "existing concept"}
        checked, problems = vocab.guard_decision(concept, result, {"candidates": [target], "errors": []})
        self.assertEqual(checked["action"], "reuse")
        self.assertEqual(problems, [])
        result["synonyms"] = ["invented unrelated synonym"]
        checked, problems = vocab.guard_decision(concept, result, {"candidates": [target], "errors": []})
        self.assertEqual(checked["action"], "hold")


class MintedIdentifierTests(unittest.TestCase):
    """Node and edge IDs have to survive two graphs being put side by side."""

    def graph(self, graph_id="paper-f1", name="plant cover"):
        return {"graph_id": graph_id, "schema_version": "0.10.0",
                "nodes": [{"id": "node_0", "name": name, "entity_type": "quality"},
                          {"id": "node_1", "name": "bird abundance", "entity_type": "quality"}],
                "edges": [{"id": "edge_0", "subject": "node_0", "predicate": "causes",
                           "object": "node_1",
                           "mediation": {"mediator_node_ids": ["node_1"]},
                           "comparator": [{"comparator_node_id": "node_0"}]}]}

    def test_local_ids_become_slug_and_hash(self):
        minted = support.mint_identifiers(self.graph())
        self.assertEqual(minted["nodes"][0]["id"], "causal_mosaic:plant_cover_"
                         + minted["nodes"][0]["id"].rsplit("_", 1)[1])
        self.assertRegex(minted["nodes"][0]["id"], r"^causal_mosaic:plant_cover_[0-9a-f]{4}$")
        self.assertRegex(minted["edges"][0]["id"], r"^causal_mosaic:edge_[0-9a-f]{8}$")

    def test_every_reference_slot_is_retargeted(self):
        minted = support.mint_identifiers(self.graph())
        names = {n["id"] for n in minted["nodes"]}
        edge = minted["edges"][0]
        self.assertIn(edge["subject"], names)
        self.assertIn(edge["object"], names)
        self.assertIn(edge["mediation"]["mediator_node_ids"][0], names)
        self.assertIn(edge["comparator"][0]["comparator_node_id"], names)
        self.assertNotIn("node_0", json.dumps(minted))

    def test_minting_is_idempotent(self):
        once = support.mint_identifiers(self.graph())
        self.assertEqual(support.mint_identifiers(once), once)

    def test_same_node_in_two_graphs_mints_one_id_but_edges_stay_apart(self):
        a = support.mint_identifiers(self.graph(graph_id="paper-f1"))
        b = support.mint_identifiers(self.graph(graph_id="paper-f2"))
        self.assertEqual(a["nodes"][0]["id"], b["nodes"][0]["id"])
        self.assertNotEqual(a["edges"][0]["id"], b["edges"][0]["id"])

    def test_a_differing_field_keeps_nodes_apart(self):
        other = self.graph()
        other["nodes"][0]["state_or_change_qualifier"] = "increased"
        self.assertNotEqual(support.mint_identifiers(self.graph())["nodes"][0]["id"],
                            support.mint_identifiers(other)["nodes"][0]["id"])

    def test_unmapped_reference_slot_is_refused(self):
        graph = self.graph()
        graph["edges"][0]["invented_node_ref"] = "node_0"
        with self.assertRaisesRegex(ValueError, "NODE_REFERENCE_SLOTS"):
            support.mint_identifiers(graph)


if __name__ == "__main__":
    unittest.main()
