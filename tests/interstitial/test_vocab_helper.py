"""Offline regression tests for vocabulary safety and input adapters."""
import argparse
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.interstitial.engine import vocab_helper as helper
from apps.interstitial.engine.vocab_sources import (
    HttpCache,
    LookupError,
    Sources,
    digest,
    write_json,
)


class AtomicWriteTests(unittest.TestCase):
    def test_transient_lock_retries_then_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "review.tsv"
            target.write_text("original", encoding="utf-8")
            replace = Path.replace
            attempts = []

            def locked_once(source, destination):
                attempts.append(source)
                if len(attempts) == 1:
                    raise PermissionError("file locked")
                return replace(source, destination)

            with patch.object(Path, "replace", locked_once), patch.object(helper.time, "sleep"):
                helper.atomic_text(target, "updated")
            self.assertEqual(target.read_text(encoding="utf-8"), "updated")
            self.assertEqual(len(attempts), 2)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_persistent_lock_preserves_original_and_explains_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "review.tsv"
            target.write_text("original", encoding="utf-8")
            with patch.object(Path, "replace", side_effect=PermissionError("file locked")) as replace, \
                    patch.object(helper.time, "sleep"):
                with self.assertRaisesRegex(PermissionError, "rerun the same command"):
                    helper.atomic_text(target, "updated")
            self.assertEqual(replace.call_count, 5)
            self.assertEqual(target.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        # These exercise the real build_vocab.py and the real schema, so they
        # need the CAMO checkout. Skip, naming the fix, where it is not on
        # this machine: crashing in setUp says nothing useful.
        camo = helper.default_repo()
        for relative in ("vocab/build_vocab.py", "causalmosaic.yaml"):
            if not (camo / relative).is_file():
                self.skipTest(f"no CAMO checkout at {camo} (missing {relative}); "
                              f"clone it and set ${helper.CAMO_REPO_ENV}")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo, self.out = self.root / "repo", self.root / "run"
        (self.repo / "vocab").mkdir(parents=True)
        (self.repo / "docs/ecoskos").mkdir(parents=True)
        self.out.mkdir()
        shutil.copy(camo / "vocab/build_vocab.py", self.repo / "vocab/build_vocab.py")
        shutil.copy(camo / "causalmosaic.yaml", self.repo / "causalmosaic.yaml")
        self.module = helper.builder(self.repo)
        self.fields = self.module.REQUIRED_COLUMNS + self.module.OPTIONAL_COLUMNS
        self.source = self.repo / "vocab/ecoskos_terms.tsv"
        self.term = dict.fromkeys(self.fields, "")
        self.term.update(id="ecoskos:0000007", label="test intervention", definition="A management intervention used in fixtures.",
                         broader="elmo:3620650", status="proposed", proposed_by="Fixture", proposed_on="2026-01-01",
                         source="original paper", synonyms="original synonym")
        helper.atomic_text(self.source, helper.table_text([self.term], self.fields))
        terms, _ = self.module.read_terms(self.source)
        prefixes = self.module.load_prefixes(self.repo / "causalmosaic.yaml")
        ttl = self.module.render_ttl(terms, prefixes)
        (self.repo / "docs/ecoskos/ecoskos.ttl").write_text(ttl, encoding="utf-8")
        (self.repo / "docs/ecoskos/index.html").write_text(self.module.render_html(ttl), encoding="utf-8")
        self.concept = {"label": "new label", "definition": "A distinct intervention.", "kind": "intervention",
                        "slot": "entity_term", "synonyms": [], "parent_query": "intervention", "evidence_text": "new label",
                        "candidate_id": "candidate1", "occurrences": [{"paper": "paper1", "source": "paper1",
                        "finding_id": "f1", "sentence": "new label reduced cover.", "source_span": {"text": "new label"}}]}
        self.row = dict.fromkeys(helper.REVIEW_FIELDS, "")
        self.row.update(candidate_id="candidate1", decision="approve", action="synonym", target_id=self.term["id"],
                        label="new label", definition=self.concept["definition"], kind="intervention", reason="same meaning",
                        source="paper1", example_usage="new label reduced cover.", reusable="yes")
        self.manifest = {"complete": True, "repo": str(self.repo), "source_sha256": digest(self.source.read_bytes()),
                         "schema_sha256": digest((self.repo / "causalmosaic.yaml").read_bytes()),
                         "candidate_ids": ["candidate1"], "elmo": None}
        write_json(self.out / "run.json", self.manifest)
        self.proposal = {"concept": self.concept, "search": {"errors": [], "searched": [], "candidates": []}}
        self.save()
        self.args = argparse.Namespace(out=self.out, proposed_by="Tester", write=True, offline=True)

    def save(self):
        helper.atomic_text(self.out / "review.tsv", helper.table_text([self.row], helper.REVIEW_FIELDS))
        write_json(self.out / "proposals/candidate1.json", self.proposal)

    def terms(self):
        return self.module.read_terms(self.source)[0]

    def external(self, curie):
        return {"id": curie, "label": "verified parent", "provider": "elmo", "obsolete": False}

    def test_terms_only_batches_and_preserves_evidence(self):
        findings = [{"paper": "p", "finding_id": str(i), "sentence": f"new label reduced cover in plot {i}.",
                     "source_span": {"text": "new label reduced cover."}, "source": "p"}
                    for i in range(17)]
        class Caller:
            def __init__(self):
                self.calls = []
            def call(inner, stage, system, user, schema):
                inner.calls.append(stage)
                items = json.loads(user)["items"]
                result = []
                for item in items:
                    if stage == "vocab_concepts_batch":
                        value = {"concepts": [{k: self.concept[k] for k in helper.prompts.CONCEPT["required"]}]}
                    else:
                        value = {"action": "new", "target_id": "", "broader": "elmo:3620650",
                                 "definition": self.concept["definition"], "synonyms": [], "reason": "Gap"}
                    result.append({"item_id": item["item_id"], "result": value})
                return {"results": list(reversed(result))}, {}
        args = helper.parse_args(["run", "unused.json", "--terms-only", "--repo", str(self.repo),
                                  "-o", str(self.out)])
        caller = Caller()
        search = {"candidates": [self.external("elmo:3620650")], "errors": [], "searched": []}
        before = self.source.read_bytes()
        with patch.object(helper, "collect", return_value=findings), patch.object(Sources, "search", return_value=search):
            helper.run(args, caller)
            self.assertEqual(caller.calls.count("vocab_concepts_batch"), 3)
            self.assertEqual(caller.calls.count("vocab_reconcile_batch"), 1)
            concepts = helper.read_json(self.out / "concepts.json")
            self.assertEqual(len(concepts[0]["occurrences"]), 17)
            helper.run(args, caller)
            self.assertEqual(len(caller.calls), 4)  # cached on resume
        self.assertEqual(before, self.source.read_bytes())
        self.assertEqual(helper.read_json(self.out / "run.json")["mode"], "terms-only")

    def test_batch_rejects_missing_or_duplicate_results(self):
        from unittest.mock import Mock
        for results in ([], [{"item_id": "0", "result": {}}, {"item_id": "0", "result": {}}]):
            model = Mock()
            model.call.return_value = {"results": results}
            with self.assertRaisesRegex(ValueError, "batch item_id"):
                helper.batch_results(model, "test", "", [{}, {}], {})

    def test_new_term_collision_with_synonym_and_batch_peer_is_held(self):
        from unittest.mock import Mock
        terms, _ = self.module.read_terms(self.source)
        sources = Sources(HttpCache(self.out / "http"), {}, terms)
        concepts = [dict(self.concept, label="ORIGINAL SYNONYM"), dict(self.concept), dict(self.concept)]
        decision = {"action": "new", "target_id": "", "broader": "elmo:3620650",
                    "definition": "New concept.", "synonyms": [], "reason": "gap"}
        model = Mock()
        model.call.return_value = {"results": [{"item_id": str(i), "result": decision} for i in range(3)]}
        args = argparse.Namespace(terms_only=True, term_batch_size=8)
        with patch.object(sources, "search", return_value={"candidates": [], "errors": [], "searched": []}):
            output = helper.reconcile_concepts(concepts, args, model, sources)
            self.assertEqual(next(output)[2]["action"], "hold")
            self.assertEqual(next(output)[2]["action"], "new")
            sources.local["draft:first"] = {"id": "draft:first", "label": "new label", "synonyms": []}
            self.assertEqual(next(output)[2]["action"], "hold")

    def test_synonym_preserves_id_and_definition_and_rebuilds(self):
        helper.apply(self.args)
        terms = self.terms()
        self.assertEqual(len(terms), 1)
        self.assertEqual(terms[0].id, self.term["id"])
        self.assertEqual(terms[0].definition, self.term["definition"])
        self.assertEqual(terms[0].synonyms, ["original synonym", "new label"])
        self.assertIn('"new label"@en', (self.repo / "docs/ecoskos/ecoskos.ttl").read_text())
        before = self.source.read_bytes()
        helper.apply(self.args)
        self.assertEqual(before, self.source.read_bytes())

    def test_preview_does_not_modify_source(self):
        self.args.write = False
        before = self.source.read_bytes()
        helper.apply(self.args)
        self.assertEqual(before, self.source.read_bytes())
        self.assertTrue((self.out / "preview/ecoskos.ttl").exists())

    def test_new_allocates_after_existing_and_published_ids(self):
        self.row.update(action="new", target_id="", broader="elmo:3620650")
        self.save()
        with patch.object(Sources, "verify", side_effect=self.external):
            helper.apply(self.args)
        self.assertEqual([t.id for t in self.terms()], ["ecoskos:0000007", "ecoskos:0000008"])

    def test_existing_synonym_blocks_new_term(self):
        self.row.update(action="new", label="ORIGINAL SYNONYM", target_id="", broader="elmo:3620650")
        self.save()
        with self.assertRaisesRegex(ValueError, "already exists"):
            helper.apply(self.args)

    def test_incomplete_lookup_blocks_new_term(self):
        self.row.update(action="new", target_id="", broader="elmo:3620650")
        self.proposal["search"]["errors"] = ["timeout"]
        self.save()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            helper.apply(self.args)

    def test_taxon_cannot_be_minted_even_if_review_kind_edited(self):
        self.row.update(action="new", target_id="", broader="elmo:3620650")
        self.concept["kind"] = "taxon"
        self.save()
        with self.assertRaisesRegex(ValueError, "Taxa"):
            helper.apply(self.args)

    def test_reuse_retired_term_fails(self):
        self.term["status"] = "deprecated"
        helper.atomic_text(self.source, helper.table_text([self.term], self.fields))
        with self.assertRaisesRegex(ValueError, "active unmapped"):
            helper.apply(self.args)

    def test_invalid_existing_vocab_never_written(self):
        self.term["broader"] = ""
        helper.atomic_text(self.source, helper.table_text([self.term], self.fields))
        before = self.source.read_bytes()
        with self.assertRaisesRegex(ValueError, "validation failed"):
            helper.apply(self.args)
        self.assertEqual(before, self.source.read_bytes())
        self.assertFalse(self.source.with_suffix(".tsv.lock").exists())

    def test_lock_prevents_concurrent_writer(self):
        self.source.with_suffix(".tsv.lock").touch()
        with self.assertRaisesRegex(ValueError, "lock exists"):
            helper.apply(self.args)

    def test_incomplete_run_not_applied(self):
        self.manifest["complete"] = False
        write_json(self.out / "run.json", self.manifest)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            helper.apply(self.args)

    def test_fabricated_id_is_held(self):
        decision = dict(action="match", target_id="ENVO:9999999", broader="", definition="", synonyms=[], reason="guess")
        result, problems = helper.guard_decision(self.concept, decision, {"candidates": [], "errors": []})
        self.assertEqual(result["action"], "hold")
        self.assertTrue(problems)

    def test_homonyms_kept_separate(self):
        other = copy.deepcopy(self.concept)
        other["definition"] = "A completely different meaning."
        self.assertEqual(len(helper.group_concepts([self.concept, other])), 2)
        self.assertEqual(len(helper.group_concepts([self.concept, self.concept])[0]["occurrences"]), 1)

    def test_findings_adapter_excludes_unverified_and_excluded(self):
        data = {"paper": {"paper_id": "paper"}, "findings": []}
        for i, checks in enumerate([{"span_status": "exact"}, {"span_status": "not_found"},
                                   {"span_status": "exact", "excluded": "abstract"}]):
            data["findings"].append({"finding_id": str(i), "sentence": "A finding", "source_span": {"text": "quote"}, "checks": checks})
        write_json(self.root / "findings.json", data)
        self.assertEqual(len(helper.load_findings(self.root / "findings.json")), 1)

    def test_http_offline_miss_not_cached_as_no_match(self):
        cache = HttpCache(self.root / "http", offline=True)
        with self.assertRaises(LookupError):
            cache.get("https://example.invalid/test")
        self.assertFalse(list(cache.directory.glob("*.json")))

    def test_write_failure_rolls_back(self):
        before = self.source.read_bytes()
        real = helper.atomic_text
        def fail_html(path, text):
            if Path(path) == self.repo / "docs/ecoskos/index.html":
                raise OSError("simulated disk failure")
            return real(path, text)
        with patch.object(helper, "atomic_text", side_effect=fail_html):
            with self.assertRaises(OSError):
                helper.apply(self.args)
        self.assertEqual(before, self.source.read_bytes())
        self.assertFalse((self.out / "applied.json").exists())

    def test_audit_repair_preserves_existing_id(self):
        self.concept["existing_id"] = self.term["id"]
        self.row.update(action="repair", target_id=self.term["id"], broader="elmo:3620650")
        self.term["broader"] = ""
        helper.atomic_text(self.source, helper.table_text([self.term], self.fields))
        self.save()
        with patch.object(Sources, "verify", side_effect=self.external):
            helper.apply(self.args)
        self.assertEqual(self.terms()[0].broader, "elmo:3620650")
        self.assertEqual(self.terms()[0].id, self.term["id"])

    def test_audit_mapping_keeps_local_concept_and_mapping_precision(self):
        self.concept["existing_id"] = self.term["id"]
        self.row.update(action="map", target_id="elmo:3620650", mapping_type="broad")
        self.save()
        with patch.object(Sources, "verify", side_effect=self.external):
            helper.apply(self.args)
        self.assertEqual(self.terms()[0].id, self.term["id"])
        self.assertEqual(self.terms()[0].mapping_type, "broad")
        self.assertIn("skos:broadMatch", (self.repo / "docs/ecoskos/ecoskos.ttl").read_text())

    def test_draft_dependencies_resolve_to_one_new_id(self):
        self.row.update(action="new", target_id="", broader="elmo:3620650")
        self.save()
        second = dict(self.row, candidate_id="candidate2", action="synonym", target_id="draft:candidate1", label="equivalent wording")
        helper.atomic_text(self.out / "review.tsv", helper.table_text([self.row, second], helper.REVIEW_FIELDS))
        self.manifest["candidate_ids"].append("candidate2")
        write_json(self.out / "run.json", self.manifest)
        write_json(self.out / "proposals/candidate2.json", self.proposal)
        with patch.object(Sources, "verify", side_effect=self.external):
            helper.apply(self.args)
        self.assertEqual(len(self.terms()), 2)
        self.assertIn("equivalent wording", self.terms()[1].synonyms)
        ids = helper.read_json(self.out / "applied.json")["ids"]
        self.assertEqual(ids["candidate1"], ids["candidate2"])

    def test_unapproved_draft_dependency_blocks_apply(self):
        self.row.update(target_id="draft:missing")
        self.save()
        with self.assertRaisesRegex(ValueError, "referenced draft"):
            helper.apply(self.args)

    def test_source_edit_during_validation_is_detected(self):
        real = self.module.render_html
        # apply loads a fresh module, so patch the loader's returned object.
        def changed(text):
            self.source.write_bytes(self.source.read_bytes() + b"\n")
            return real(text)
        self.module.render_html = changed
        with patch.object(helper, "builder", return_value=self.module):
            with self.assertRaisesRegex(ValueError, "changed while applying"):
                helper.apply(self.args)

    def test_new_term_requires_fresh_local_reconciliation(self):
        self.row.update(action="new", target_id="", broader="elmo:3620650")
        self.save()
        self.source.write_bytes(self.source.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "changed since reconciliation"):
            helper.apply(self.args)

    def test_full_run_reuses_local_term_and_preserves_review_edits(self):
        path = self.root / "input.findings.json"
        write_json(path, {"paper": {"paper_id": "paper1"}, "findings": [
            {"finding_id": "f1", "sentence": "new label reduced cover.",
             "source_span": {"text": "new label reduced cover."}, "checks": {"span_status": "exact"}}]})
        args = helper.parse_args(["run", str(path), "--repo", str(self.repo), "-o", str(self.out)])
        def model_call(stage, system, data, schema):
            if stage == "concepts":
                return {"concepts": [{k: self.concept[k] for k in helper.prompts.CONCEPT["required"]}]}
            return dict(action="synonym", target_id=self.term["id"], broader="", definition="", synonyms=["new label"], reason="same concept")
        search = {"candidates": [{"id": self.term["id"], "provider": "ecoskos", "status": "proposed"}],
                  "errors": [], "searched": []}
        with patch.object(helper.Model, "call", side_effect=model_call), patch.object(Sources, "search", return_value=search):
            helper.run(args)
            rows = helper.read_table(self.out / "review.tsv")
            self.assertEqual(rows[0]["action"], "synonym")
            rows[0]["decision"] = "approve"
            helper.atomic_text(self.out / "review.tsv", helper.table_text(rows, helper.REVIEW_FIELDS))
            helper.run(args)
            self.assertEqual(helper.read_table(self.out / "review.tsv")[0]["decision"], "approve")
        helper.apply(self.args)
        self.assertIn("new label", self.terms()[0].synonyms)

    def test_pdf_adapter_uses_real_span_verification(self):
        pdf = self.root / "same-name.pdf"
        pdf.write_bytes(b"fixture PDF; converter is mocked")
        args = helper.parse_args(["run", str(pdf), "--repo", str(self.repo), "-o", str(self.out)])
        markdown = "# Results\n\nPlanting reduced cover.\n"
        class FakeModel:
            def call(self, *args):
                return {"findings": [{"finding_id": "f1", "sentence": "Planting reduced cover.",
                                     "kind": "causal", "source_span": {"text": "Planting reduced cover.", "section": "results"}}]}
        with patch("apps.interstitial.engine.extract_findings.convert_pdf", return_value=markdown):
            findings = helper.extract_pdf(pdf, args, FakeModel())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["checks"]["span_status"], "exact")
        self.assertEqual(findings[0]["paper"], digest(pdf.read_bytes()))

    def test_ungrounded_concept_is_held_without_losing_the_corpus(self):
        # Regression: a single unverifiable concept used to raise and lose every
        # paper already decomposed. "antennule length" is a correct concept drawn
        # from a coordination, so it must survive; the fabricated one must not.
        path = self.root / "coordination.findings.json"
        sentence = "Bosmina antennule and carapace lengths showed little change."
        write_json(path, {"paper": {"paper_id": "paper1"}, "findings": [
            {"finding_id": "f1", "sentence": sentence,
             "source_span": {"text": sentence}, "checks": {"span_status": "exact"}}]})
        args = helper.parse_args(["run", str(path), "--repo", str(self.repo), "-o", str(self.out)])

        def concept(label, evidence):
            return {"label": label, "definition": f"A {label} used in fixtures.", "synonyms": [],
                    "kind": "quality", "slot": "measured_attribute",
                    "parent_query": "morphological trait", "evidence_text": evidence}

        def model_call(stage, system, data, schema):
            if stage == "concepts":
                return {"concepts": [concept("antennule length", "antennule length"),
                                     concept("phosphorus concentration", "phosphorus concentration")]}
            return dict(action="hold", target_id="", broader="", definition="",
                        synonyms=[], reason="fixture")

        search = {"candidates": [], "errors": [], "searched": []}
        with patch.object(helper.Model, "call", side_effect=model_call), \
                patch.object(Sources, "search", return_value=search):
            helper.run(args)

        kept = json.loads((self.out / "concepts.json").read_text(encoding="utf-8"))
        held = json.loads((self.out / "ungrounded_concepts.json").read_text(encoding="utf-8"))
        self.assertEqual([c["label"] for c in kept], ["antennule length"])
        self.assertEqual(kept[0]["evidence_status"], "distributed")
        self.assertEqual([h["label"] for h in held], ["phosphorus concentration"])
        self.assertEqual(held[0]["finding_id"], "f1")


class EvidenceStatusTests(unittest.TestCase):
    def grade(self, evidence, sentence, span=None):
        finding = {"sentence": sentence, "source_span": {"text": span if span is not None else sentence}}
        return helper.evidence_status(evidence, finding)

    def test_contiguous_quote_is_exact(self):
        self.assertEqual(self.grade("carapace length", "Bosmina carapace lengths fell."), "exact")

    def test_coordination_is_distributed_not_rejected(self):
        self.assertEqual(self.grade("antennule length",
                                    "Bosmina antennule and carapace lengths fell."), "distributed")

    def test_case_and_whitespace_differences_still_match(self):
        self.assertEqual(self.grade("Bosmina   Antennule", "bosmina antennule fell."), "exact")

    def test_evidence_absent_from_finding_is_rejected(self):
        self.assertEqual(self.grade("phosphorus concentration", "Bosmina antennule lengths fell."), "")

    def test_recombined_words_pass_as_distributed(self):
        # A known limit of the word-set test, recorded so it is a decision and
        # not a surprise: words that are all present but were never adjacent
        # grade "distributed". The check catches invented vocabulary, not
        # invented pairings; "distributed" is carried on the concept so a
        # reviewer can sort on it.
        self.assertEqual(self.grade("antennule decline", "Antennule lengths showed a carapace decline."),
                         "distributed")

    def test_empty_evidence_is_rejected(self):
        self.assertEqual(self.grade("", "Bosmina antennule lengths fell."), "")

    def test_span_is_searched_when_sentence_is_a_paraphrase(self):
        self.assertEqual(self.grade("antennule length", "The trait was stable.",
                                    "Bosmina antennule and carapace lengths were stable."), "distributed")


class SourcePrecedenceTests(unittest.TestCase):
    """A Wikidata item must not outrank a retrieved ontology record."""

    def concept(self, label, kind="chemical", synonyms=()):
        return {"label": label, "kind": kind, "synonyms": list(synonyms),
                "definition": "d", "candidate_id": "c1"}

    def decision(self, **overrides):
        base = {"action": "match", "target_id": "", "broader": "", "definition": "",
                "synonyms": [], "reason": "r"}
        return {**base, **overrides}

    def search(self, *candidates):
        return {"candidates": list(candidates), "errors": [], "searched": []}

    def ontology(self, curie, label, synonyms=()):
        return {"id": curie, "label": label, "synonyms": list(synonyms),
                "provider": "ols", "source_tier": 1}

    def wikidata(self, curie, label):
        return {"id": curie, "label": label, "synonyms": [], "provider": "wikidata",
                "source_tier": 3}

    def test_wikidata_match_is_held_when_an_ontology_record_matches(self):
        search = self.search(self.ontology("CHEBI:28659", "phosphorus atom", ["Phosphorus"]),
                             self.wikidata("wd:Q674", "phosphorus"))
        result, problems = helper.guard_decision(
            self.concept("phosphorus"), self.decision(target_id="wd:Q674"), search)
        self.assertEqual(result["action"], "hold")
        self.assertIn("CHEBI:28659", "; ".join(problems))

    def test_wikidata_match_survives_when_the_reason_rejects_the_ontology_record(self):
        search = self.search(self.ontology("CHEBI:28659", "phosphorus atom", ["Phosphorus"]),
                             self.wikidata("wd:Q674", "phosphorus"))
        result, problems = helper.guard_decision(
            self.concept("phosphorus"),
            self.decision(target_id="wd:Q674",
                          reason="CHEBI:28659 is the atom, not the measured nutrient."),
            search)
        self.assertEqual(result["action"], "match")
        self.assertEqual(problems, [])

    def test_wikidata_match_stands_when_no_ontology_record_was_retrieved(self):
        search = self.search(self.wikidata("wd:Q2512035", "plant litter"))
        result, problems = helper.guard_decision(
            self.concept("plant litter"), self.decision(target_id="wd:Q2512035"), search)
        self.assertEqual(result["action"], "match")
        self.assertEqual(problems, [])

    def test_wikidata_cannot_be_a_broader_parent(self):
        search = self.search(self.wikidata("wd:Q336019", "abundance"))
        result, problems = helper.guard_decision(
            self.concept("total abundance", kind="quality"),
            self.decision(action="new", broader="wd:Q336019", definition="An amount."), search)
        self.assertEqual(result["action"], "hold")
        self.assertIn("not Wikidata", "; ".join(problems))

    def test_unused_broader_on_a_match_is_cleared_not_held(self):
        search = self.search(self.ontology("ENVO:00001998", "soil"))
        result, problems = helper.guard_decision(
            self.concept("soil", kind="environment"),
            self.decision(target_id="ENVO:00001998", broader="wd:Q36133"), search)
        self.assertEqual((result["action"], result["broader"]), ("match", ""))
        self.assertEqual(problems, [])

    def test_an_invented_synonym_does_not_discard_an_external_match(self):
        # An external match records only the target ID, so an unsupported
        # synonym must not cost a correct ontology match.
        search = self.search(self.ontology("PCO:0000010", "community species richness"))
        result, problems = helper.guard_decision(
            self.concept("richness", kind="quality"),
            self.decision(target_id="PCO:0000010", synonyms=["richness", "species richness"]),
            search)
        self.assertEqual((result["action"], result["synonyms"]), ("match", []))
        self.assertEqual(problems, [])

    def test_an_invented_synonym_still_blocks_a_new_term(self):
        search = self.search(self.ontology("PATO:0000070", "amount"))
        result, problems = helper.guard_decision(
            self.concept("richness", kind="quality"),
            self.decision(action="new", broader="PATO:0000070", definition="A count.",
                          synonyms=["species richness"]), search)
        self.assertEqual(result["action"], "hold")
        self.assertIn("Suggested synonym", "; ".join(problems))

    def test_held_taxon_records_the_ncbitaxon_record_it_ignored(self):
        search = self.search(self.ontology("NCBITaxon:3335", "Picea mariana", ["black spruce"]))
        result, problems = helper.guard_decision(
            self.concept("Picea mariana", kind="taxon", synonyms=["black spruce"]),
            self.decision(action="hold", reason="Taxa never receive new EcoSKOS terms."), search)
        self.assertEqual(result["action"], "hold")
        self.assertIn("NCBITaxon:3335", "; ".join(problems))

    def test_held_taxon_without_a_taxonomy_record_is_not_second_guessed(self):
        search = self.search(self.ontology("NCBITaxon:3208", "Bryophyta"))
        _, problems = helper.guard_decision(
            self.concept("Alona rustica", kind="taxon"),
            self.decision(action="hold", reason="No taxonomic record retrieved."), search)
        self.assertEqual(problems, [])


class CompositeLabelTests(unittest.TestCase):
    """A measured attribute and the organism it was measured on are two nodes."""

    def split(self, label, kind="quality"):
        return helper.composite_split({"label": label, "kind": kind})

    def test_organism_qualified_attribute_is_split(self):
        self.assertEqual(self.split("bird total abundance"), ("total abundance", "bird"))

    def test_multiword_organism_stays_whole(self):
        self.assertEqual(self.split("woody plant cover"), ("cover", "woody plant"))
        self.assertEqual(self.split("non-native forb abundance"), ("abundance", "non-native forb"))

    def test_measurement_qualifiers_are_not_organisms(self):
        for label in ("species richness", "relative abundance", "effective species richness",
                      "coefficient of variation", "mean depth"):
            self.assertIsNone(self.split(label), label)

    def test_bare_attribute_is_not_a_composite(self):
        self.assertIsNone(self.split("abundance"))

    def test_entities_and_taxa_are_not_split(self):
        self.assertIsNone(self.split("woody debris", kind="environment"))
        self.assertIsNone(self.split("bird species", kind="taxon"))

    def test_composite_decision_is_held_with_the_split_named(self):
        concept = {"label": "bird total abundance", "kind": "quality", "synonyms": [],
                   "definition": "d", "candidate_id": "c1"}
        decision = {"action": "new", "target_id": "", "broader": "PATO:0000070",
                    "definition": "An amount.", "synonyms": [], "reason": "gap"}
        search = {"candidates": [{"id": "PATO:0000070", "label": "amount", "synonyms": [],
                                  "provider": "ols", "source_tier": 1}], "errors": [],
                  "searched": []}
        result, problems = helper.guard_decision(concept, decision, search)
        self.assertEqual(result["action"], "hold")
        self.assertIn("applied_to.entity_term", "; ".join(problems))


class TaxonRetrievalTests(unittest.TestCase):
    """Taxon queries NCBITaxon can actually answer, and the Wikidata bridge."""

    def test_authority_and_open_nomenclature_are_stripped(self):
        from apps.interstitial.engine.vocab_sources import taxon_queries
        self.assertEqual(taxon_queries(["Festuca campestris Rydb."]),
                         ["Festuca campestris Rydb.", "Festuca campestris", "Festuca"])
        self.assertEqual(taxon_queries(["Rosa spp."]), ["Rosa spp.", "Rosa"])
        self.assertEqual(taxon_queries(["Daphnia longispina complex"]),
                         ["Daphnia longispina complex", "Daphnia longispina", "Daphnia"])

    def test_vernacular_name_keeps_no_false_genus(self):
        from apps.interstitial.engine.vocab_sources import taxon_queries
        self.assertEqual(taxon_queries(["black spruce"]), ["black spruce"])

    def test_wikidata_bridge_verifies_the_ncbi_id_it_is_given(self):
        calls = []

        class Stub:
            def get(self, url):
                calls.append(url)
                if "wbsearchentities" in url:
                    return {"search": [{"id": "Q576050"}]}
                if "wbgetentities" in url and "claims" in url:
                    return {"entities": {"Q576050": {"claims": {
                        "P685": [{"mainsnak": {"datavalue": {"value": "73321"}}}],
                        "P225": [{"mainsnak": {"datavalue": {"value": "Regulus calendula"}}}]}}}}
                raise LookupError("unexpected " + url)

        sources = Sources(Stub(), {"NCBITaxon": "http://purl.obolibrary.org/obo/NCBITaxon_"}, [])
        with patch.object(Sources, "verify", return_value={
                "id": "NCBITaxon:73321", "label": "Regulus calendula", "synonyms": []}):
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

        sources = Sources(Stub(), {"NCBITaxon": "http://purl.obolibrary.org/obo/NCBITaxon_"}, [])
        concept = {"label": "Alder Flycatcher", "kind": "taxon", "synonyms": [],
                   "parent_query": "bird"}
        with patch.object(Sources, "ols_candidates", side_effect=LookupError("OLS down")), \
             patch.object(Sources, "ncbi_from_wikidata") as bridge:
            result = sources.search(concept)
        bridge.assert_not_called()
        self.assertTrue(result["errors"])

    def test_identifier_match_outranks_a_closer_string_match(self):
        sources = Sources(None, {}, [])
        ordered = sources.order([
            {"id": "NCBITaxon:9999", "label": "Gracilaria birdiae", "synonyms": [],
             "provider": "ols"},
            {"id": "NCBITaxon:73321", "label": "Regulus calendula", "synonyms": [],
             "provider": "ols", "via": "wikidata:Q576050 P685", "identifier_match": True},
        ], ["Ruby-crowned Kinglet"])
        self.assertEqual(ordered[0]["id"], "NCBITaxon:73321")

    def test_a_close_ontology_record_beats_weak_local_lookalikes(self):
        ordered = Sources(None, {}, []).order([
            {"id": "ecoskos:0000004", "label": "native species", "synonyms": [],
             "provider": "ecoskos"},
            {"id": "ecoskos:0000005", "label": "shade-tolerant species", "synonyms": [],
             "provider": "ecoskos"},
            {"id": "PCO:0000010", "label": "community species richness", "synonyms": [],
             "provider": "ols"},
        ], ["species richness"])
        self.assertEqual(ordered[0]["id"], "PCO:0000010")

    def test_an_exact_local_match_still_leads_an_exact_ontology_match(self):
        ordered = Sources(None, {}, []).order([
            {"id": "PCO:0000010", "label": "species richness", "synonyms": [],
             "provider": "ols"},
            {"id": "ecoskos:0000009", "label": "species richness", "synonyms": [],
             "provider": "ecoskos"},
        ], ["species richness"])
        self.assertEqual(ordered[0]["id"], "ecoskos:0000009")

    def test_wikidata_trails_the_ontologies_and_is_capped(self):
        from apps.interstitial.engine.vocab_sources import TIER_CAPS
        candidates = [{"id": "wd:Q%d" % i, "label": "abundance", "synonyms": [],
                       "provider": "wikidata"} for i in range(TIER_CAPS[3] + 4)]
        candidates.append({"id": "PATO:0000070", "label": "amount", "synonyms": [],
                           "provider": "ols"})
        ordered = Sources(None, {}, []).order(candidates, ["abundance"])
        self.assertEqual(ordered[0]["id"], "PATO:0000070")
        self.assertEqual(sum(1 for c in ordered if c["id"].startswith("wd:")), TIER_CAPS[3])


if __name__ == "__main__":
    unittest.main()
