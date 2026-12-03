"""Executable rules: the schema, the executor, the hybrid modes, and induction.

Everything here runs without a model. The one place a model could appear - the
fallback in `rule-first` and the second arm of `parallel` - is a callable the
test supplies, which is exactly how the subsystem is meant to be wired.

The parser is real where the test is about matching a real parse, and skipped
where it is not installed.
"""
from __future__ import annotations

import copy
import json

import pytest

from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine.research import corpus_rules as rules
from apps.interstitial.engine.research import corpus_rules_induce as induce

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")

DIRECTED = {
    "match": {"voice": "active",
              "root": {"pos": ["VERB"], "lemma": ["increase", "reduce", "enhance"]},
              "dependency": [{"from": "root", "dep": "nsubj", "pos": ["NOUN", "PROPN"],
                              "bind": "source"},
                             {"from": "root", "dep": "dobj", "pos": ["NOUN", "PROPN"],
                              "bind": "target"}],
              "require": {"negation": False},
              "exclude": [{"lemma_anywhere": ["associate", "correlate"]}]},
    "assign": {"source_entity": {"from": "source", "span": "subtree"},
               "target_entity": {"from": "target", "span": "subtree"},
               "predicate": {"from": "root", "span": "token"}},
    "predicate": {"from": "root", "by": {"lemma": {"increase": "INCREASES",
                                                   "enhance": "INCREASES",
                                                   "reduce": "DECREASES"}}},
    "output": {"controlled_sentence": "built from the assigned roles",
               "sentence": "{source_entity} {predicate} {target_entity}."},
}


def directed(**overrides):
    document = copy.deepcopy(DIRECTED)
    document.update(overrides)
    return rules.new_rule("rule:0001", "active transitive directed effect",
                          pattern_families=["fam:dependency:demo"], **document)


@pytest.fixture()
def rule():
    return directed()


@pytest.fixture()
def parse(spacy_parser):
    def analyse(text):
        return spacy_parser.analyse(text, unit_id="passage")
    return analyse


# --- the rule document -------------------------------------------------------------------

def test_a_new_rule_starts_proposed_with_its_provenance(rule):
    assert rule["format"] == rules.RULE_FORMAT
    assert rule["status"] == "proposed" and rule["version"] == 1
    provenance = rule["provenance"]
    assert provenance["author"] == "human" and provenance["created"]
    assert provenance["revisions"][0]["reason"] == "created"
    assert provenance["status_history"][0]["status"] == "proposed"
    assert provenance["validation"] == [] and provenance["known_failures"] == []
    assert rules.validate_rule(rule) == []
    assert json.loads(json.dumps(rule)) == rule


def test_the_schema_is_data_a_reader_can_print():
    assert rules.SCHEMA["required"]
    assert set(rules.SCHEMA["match"]) >= {"voice", "root", "dependency", "require", "exclude",
                                          "entity", "context"}
    assert set(rules.SCHEMA["provenance"]) >= {"author", "created", "revisions",
                                               "source_examples", "positive_examples",
                                               "negative_examples", "validation",
                                               "known_failures", "status_history"}


@pytest.mark.parametrize("change, problem", [
    ({"status": "live"}, "status must be one of"),
    ({"version": 0}, "version must be an integer"),
    ({"match": {"voice": "middle"}}, "match.voice must be"),
    ({"assign": {"vibes": {"from": "root"}}}, "is not a semantic role"),
    ({"predicate": {"normalize": "FLURBLES"}}, "is not in"),
    ({"predicate": {}}, "needs either a normalize value"),
    ({"modality": {"default": "PERHAPS"}}, "is not a modality"),
    ({"output": {"sentence": "x"}}, "output.controlled_sentence is required"),
])
def test_a_malformed_rule_is_refused_with_a_reason(rule, change, problem):
    broken = {**rule, **change}
    problems = rules.validate_rule(broken)
    assert any(problem in message for message in problems), problems


def test_an_arc_chain_must_be_walkable(rule):
    broken = copy.deepcopy(rule)
    broken["match"]["dependency"] = [{"from": "nowhere", "dep": "pobj", "bind": "target"}]
    problems = rules.validate_rule(broken)
    assert any("no earlier arc binds" in message for message in problems)
    chained = copy.deepcopy(rule)
    chained["match"]["dependency"] = [
        {"from": "root", "dep": "prep", "bind": "via"},
        {"from": "via", "dep": "pobj", "pos": ["NOUN"], "bind": "target"}]
    chained["assign"] = {"source_entity": {"from": "root"},
                         "target_entity": {"from": "target"}}
    assert rules.validate_rule(chained) == []


def test_an_output_context_must_be_a_controlled_language_key(rule):
    broken = copy.deepcopy(rule)
    broken["output"]["contexts"] = [{"key": "SOMEWHERE", "from": "source"}]
    assert any("not in the controlled language" in message
               for message in rules.validate_rule(broken))


# --- provenance and status ------------------------------------------------------------------

def test_a_revision_keeps_every_earlier_version(rule):
    second = rules.revise(rule, {"name": "renamed"}, by="A. Author",
                          reason="clearer name")
    assert second["version"] == 2 and second["name"] == "renamed"
    assert rule["version"] == 1 and rule["name"] != "renamed"     # the original is untouched
    assert len(second["provenance"]["revisions"]) == 2
    assert second["provenance"]["revisions"][-1]["changed"] == ["name"]
    assert second["provenance"]["revisions"][-1]["reason"] == "clearer name"
    for field in ("rule_id", "version", "provenance"):
        with pytest.raises(ValueError):
            rules.revise(rule, {field: "x"}, by="A", reason="r")


def test_a_rule_never_promotes_itself(rule):
    experimental = rules.set_status(rule, "experimental", by="A. Author",
                                    reason="ready to evaluate")
    assert experimental["status"] == "experimental"
    assert experimental["provenance"]["status_history"][-1]["from"] == "proposed"
    validated = rules.set_status(experimental, "validated", by="A. Author",
                                 reason="evaluated on held-out documents")
    assert validated["status"] == "validated"
    # A proposed rule cannot jump straight to validated.
    with pytest.raises(ValueError, match="cannot become"):
        rules.set_status(rule, "validated", by="A", reason="skip the queue")
    with pytest.raises(ValueError, match="cannot become"):
        rules.set_status(validated, "proposed", by="A", reason="backwards")
    assert rules.set_status(validated, "deprecated", by="A",
                            reason="superseded")["status"] == "deprecated"


def test_validation_and_failures_are_recorded_against_the_version(rule):
    measured = rules.record_validation(rule, {"precision": 0.9, "recall": 0.4,
                                              "partition": "test"})
    assert measured["provenance"]["validation"][0]["version"] == 1
    assert measured["provenance"]["validation"][0]["precision"] == 0.9
    failed = rules.record_failure(measured, case="isent:1", expected="DECREASES",
                                  produced="INCREASES")
    assert failed["provenance"]["known_failures"][0]["case"] == "isent:1"
    assert failed["provenance"]["known_failures"][0]["version"] == 1


# --- the library ------------------------------------------------------------------------------

def test_a_library_keeps_every_version_and_serves_the_current_one(rule):
    library = rules.new_library("test")
    rules.add(library, rule)
    second = rules.revise(rule, {"name": "v2"}, by="A", reason="r")
    rules.add(library, second)
    assert len(library["rules"]["rule:0001"]["versions"]) == 2
    assert rules.current(library, "rule:0001")["version"] == 2
    assert rules.current(library, "nothing") is None
    assert library["library_version"] == 3
    assert [entry["action"] for entry in library["history"]] == ["added", "added"]
    with pytest.raises(ValueError, match="does not validate"):
        rules.add(library, {**rule, "status": "live"})


def test_the_library_serves_validated_rules_by_default(rule):
    library = rules.new_library()
    rules.add(library, rule)                                    # proposed
    assert rules.rules_of(library) == []
    promoted = rules.set_status(rules.set_status(rule, "experimental", by="A", reason="r"),
                                "validated", by="A", reason="r")
    rules.add(library, promoted)
    assert [found["rule_id"] for found in rules.rules_of(library)] == ["rule:0001"]
    assert len(rules.rules_of(library, statuses=("proposed", "validated"))) == 1
    provenance = rules.library_provenance(library)
    assert provenance["rules"] == 1 and provenance["by_status"]["validated"] == 1
    assert provenance["digest"]


@pytest.mark.parametrize("name", ["library.yaml", "library.json"])
def test_a_library_round_trips_through_disk(tmp_path, rule, name):
    library = rules.new_library()
    rules.add(library, rule)
    rules.save_library(tmp_path / name, library)
    assert rules.load_library(tmp_path / name) == library
    assert rules.load_library(tmp_path / "absent.json")["rules"] == {}
    if name.endswith(".yaml"):
        # A rule is meant to be read, so the YAML form is the readable one.
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "rule_id: rule:0001" in text and "nsubj" in text


# --- matching ---------------------------------------------------------------------------------

def test_a_rule_matches_the_structure_it_describes(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    sentence = analysis["sentences"][0]
    found = rules.match(rule, analysis, sentence)
    assert found["matched"] is True and found["reasons"] == []
    assert set(found["bindings"]) == {"root", "source", "target"}
    assert found["bindings"]["source"]["lemma"] == "treatment"
    assert found["bindings"]["target"]["lemma"] == "diversity"
    assert found["rule_id"] == "rule:0001" and found["rule_version"] == 1


@pytest.mark.parametrize("text, reason", [
    ("Plant diversity was increased by the grazing treatment.", "voice is passive"),
    ("The grazing treatment did not increase plant diversity.", "negation is True"),
    # "changed", not "altered": the small model tags "altered" as an adjective and
    # the sentence then has no verbal root at all, which is a parser limitation
    # rather than the condition this case is about.
    ("The grazing treatment changed plant diversity.", "does not satisfy match.root"),
    ("Plant diversity increased.", "no dobj of root satisfies the arc"),
])
def test_a_rule_that_does_not_apply_says_which_condition_failed(rule, parse, text, reason):
    analysis = parse(text)
    found = rules.match(rule, analysis, analysis["sentences"][0])
    assert found["matched"] is False
    assert any(reason in message for message in found["reasons"]), found["reasons"]


def test_an_exclusion_condition_stops_a_match(rule, parse):
    analysis = parse("Grazing increased the diversity associated with cover.")
    found = rules.match(rule, analysis, analysis["sentences"][0])
    assert found["matched"] is False and found.get("excluded") is True
    assert any("excluded by lemma_anywhere" in message for message in found["reasons"])


def test_two_candidates_for_one_arc_is_an_abstention_not_a_choice(parse):
    """The rule does not say which, so it does not pick one."""
    ambiguous = directed()
    ambiguous["match"].pop("voice")      # this sentence's voice the parser cannot tell
    ambiguous["match"]["root"] = {"pos": ["VERB"]}
    ambiguous["match"]["dependency"] = [
        {"from": "root", "dep": "dobj", "pos": ["NOUN", "PROPN"], "bind": "source"},
        {"from": "root", "dep": "prep", "bind": "target"}]
    ambiguous["assign"] = {"source_entity": {"from": "source"},
                           "target_entity": {"from": "target"}}
    ambiguous["predicate"] = {"normalize": "INFLUENCES"}
    analysis = parse("In the uplands, grazing increased diversity after two seasons.")
    found = rules.match(ambiguous, analysis, analysis["sentences"][0])
    assert found["matched"] is False and found.get("ambiguous") is True
    assert any("the rule does not say which" in message for message in found["reasons"])


def test_an_ontology_constraint_abstains_rather_than_inventing_a_grounding(rule, parse):
    constrained = copy.deepcopy(rule)
    constrained["match"]["entity"] = {"source": {"ontology_prefixes": ["ecoskos"]}}
    analysis = parse("The grazing treatment increased plant diversity.")
    sentence = analysis["sentences"][0]
    found = rules.match(constrained, analysis, sentence)
    assert found["matched"] is False
    assert any("has none" in message and "inventing" in message
               for message in found["reasons"])
    wrong = rules.match(constrained, analysis, sentence,
                        groundings={"source": {"identifier": "PATO:0000119"}})
    assert wrong["matched"] is False
    assert any("is not one of" in message for message in wrong["reasons"])
    right = rules.match(constrained, analysis, sentence,
                        groundings={"source": {"identifier": "ecoskos:0000111"}})
    assert right["matched"] is True


def test_an_entity_type_constraint_is_checked_against_the_grounding(rule, parse):
    constrained = copy.deepcopy(rule)
    constrained["match"]["entity"] = {"source": {"entity_types": ["management_intervention"]}}
    analysis = parse("The grazing treatment increased plant diversity.")
    sentence = analysis["sentences"][0]
    assert rules.match(constrained, analysis, sentence,
                       groundings={"source": {"entity_type": "taxon"}})["matched"] is False
    assert rules.match(constrained, analysis, sentence,
                       groundings={"source": {"entity_type": "management_intervention"}}
                       )["matched"] is True


# --- building the output ------------------------------------------------------------------------

def test_a_match_becomes_a_controlled_sentence_the_grammar_accepts(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    sentence = analysis["sentences"][0]
    found = rules.match(rule, analysis, sentence)
    built = rules.build(rule, analysis, sentence, found)
    assert built["built"] is True and built["parse_status"] == "parsed"
    assert built["controlled_sentence"] == ("[The grazing treatment] OBSERVED INCREASES "
                                            "[plant diversity] .")
    assert built["canonical_sentence"] == built["controlled_sentence"]
    assert built["record"]["predicate"]["name"] == "INCREASES"
    # The template fills from the parse, so the predicate keeps the author's
    # wording: this line is a reading aid, and the controlled sentence above is
    # the representation anything downstream consumes.
    assert built["sentence"] == "The grazing treatment increased plant diversity."
    assert built["decisions"]["predicate"].startswith("by lemma 'increase'")
    assert built["decisions"]["modality"].startswith("the rule's default")


def test_predicate_normalization_follows_the_rules_table(rule, parse):
    analysis = parse("The fire treatment reduced shrub cover.")
    sentence = analysis["sentences"][0]
    built = rules.build(rule, analysis, sentence, rules.match(rule, analysis, sentence))
    assert built["predicate"] == "DECREASES"
    assert built["record"]["predicate"]["direction"] == "negative"
    fixed = copy.deepcopy(rule)
    fixed["predicate"] = {"normalize": "INFLUENCES"}
    again = rules.build(fixed, analysis, sentence, rules.match(fixed, analysis, sentence))
    assert again["predicate"] == "INFLUENCES"
    assert again["decisions"]["predicate"] == "normalize: INFLUENCES"


def test_modality_and_negation_are_read_off_the_parse(parse):
    hedged = directed()
    hedged["match"]["require"] = {}
    analysis = parse("The grazing treatment may increase plant diversity.")
    sentence = analysis["sentences"][0]
    found = rules.match(hedged, analysis, sentence)
    built = rules.build(hedged, analysis, sentence, found)
    assert built["modality"] == "MAY" and built["negated"] is False
    assert "MAY" in built["controlled_sentence"]
    assert built["record"]["hedged"] is True
    assert "the modal 'may'" in built["decisions"]["modality"]


def test_a_rule_whose_output_the_grammar_refuses_has_failed(rule, parse):
    broken = copy.deepcopy(rule)
    broken["predicate"] = {"from": "root", "by": {"lemma": {"nothing": "CAUSES"}}}
    analysis = parse("The grazing treatment increased plant diversity.")
    sentence = analysis["sentences"][0]
    built = rules.build(broken, analysis, sentence, rules.match(broken, analysis, sentence))
    assert built["built"] is False
    assert built["abstention"] == "constraint_unmet"
    assert "no predicate rule applied" in built["reason"]


def test_an_output_context_reaches_the_controlled_sentence(parse):
    with_context = directed()
    with_context["match"]["dependency"] = DIRECTED["match"]["dependency"] + [
        {"from": "root", "dep": "prep", "lemma": ["in"], "bind": "place", "optional": True}]
    with_context["output"] = {**DIRECTED["output"],
                              "contexts": [{"key": "WHERE", "from": "place",
                                            "span": "subtree"}]}
    analysis = parse("The grazing treatment increased plant diversity in the uplands.")
    sentence = analysis["sentences"][0]
    built = rules.build(with_context, analysis, sentence,
                        rules.match(with_context, analysis, sentence))
    assert built["built"] is True
    assert "WHERE [in the uplands]" in built["controlled_sentence"]
    assert built["record"]["contexts"][0]["key"] == "WHERE"


# --- running a library --------------------------------------------------------------------------

def test_two_rules_that_agree_are_one_finding(rule, parse):
    twin = rules.revise(rule, {"name": "a twin"}, by="A", reason="r")
    twin["rule_id"] = "rule:0002"
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.apply_rules([rule, twin], analysis, passage_id="p1")
    assert len(out["candidates"]) == 1
    assert out["candidates"][0]["rules"] == ["rule:0001", "rule:0002"]
    assert out["candidates"][0]["duplicate_of"] == ["rule:0002"]
    assert out["conflicts"] == []


def test_two_rules_that_disagree_produce_nothing(rule, parse):
    other = copy.deepcopy(rule)
    other["rule_id"] = "rule:0003"
    other["predicate"] = {"normalize": "PREVENTS"}
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.apply_rules([rule, other], analysis, passage_id="p1")
    assert out["candidates"] == []
    assert len(out["conflicts"]) == 1
    conflict = out["conflicts"][0]
    assert conflict["abstention"] == "conflict"
    assert conflict["rules"] == ["rule:0001", "rule:0003"]
    assert "none was chosen" in conflict["reason"]
    assert len(conflict["claims"]) == 2


def test_a_passage_no_rule_matches_records_why(rule, parse):
    analysis = parse("Soil moisture was associated with seedling survival.")
    out = rules.apply_rules([rule], analysis, passage_id="p2")
    assert out["candidates"] == []
    assert out["abstentions"][0]["rule_id"] == "rule:0001"
    assert out["abstentions"][0]["abstention"] == "constraint_unmet"
    assert out["attempts"] == 1


# --- the hybrid pipeline -------------------------------------------------------------------------

def llm_returning(count=1):
    def call():
        return {"findings": [{"sentence": "a model's finding", "sentence_id": "other",
                              "record": None} for _ in range(count)],
                "calls": 1, "tokens": 1200}
    return call


def test_rule_only_never_calls_a_model(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.extract(analysis, rules=[rule], mode="rule-only", llm=llm_returning())
    assert out["llm_called"] is False and out["llm_result"] is None
    assert len(out["findings"]) == 1 and out["findings"][0]["pathway"] == "rule"
    assert out["findings"][0]["mode"] == "rule-only"
    assert out["llm_calls_avoided"] == 1


def test_llm_only_never_runs_a_rule(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.extract(analysis, rules=[rule], mode="llm-only", llm=llm_returning())
    assert out["rule_result"] is None and out["llm_called"] is True
    assert out["llm_result"]["tokens"] == 1200
    assert len(out["findings"]) == 1


def test_rule_first_skips_the_model_when_every_sentence_is_covered(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.extract(analysis, rules=[rule], mode="rule-first", llm=llm_returning())
    assert out["llm_called"] is False and out["llm_calls_avoided"] == 1
    assert out["coverage"]["programmatic_coverage"] == 1.0
    assert out["coverage"]["by_status"] == {"extracted": 1}


def test_rule_first_falls_back_for_what_the_rules_did_not_cover(rule, parse):
    analysis = parse("Soil moisture was associated with seedling survival.")
    out = rules.extract(analysis, rules=[rule], mode="rule-first", llm=llm_returning())
    assert out["llm_called"] is True
    assert [finding["pathway"] for finding in out["findings"]] == ["llm"]
    assert out["coverage"]["programmatic_coverage"] == 0.0
    assert out["llm_calls_avoided"] == 0


def test_rule_first_supports_partial_extraction(rule, parse):
    """A passage may hold several findings and the library may cover some."""
    analysis = parse("The grazing treatment increased plant diversity. "
                     "Soil moisture was associated with seedling survival.")
    out = rules.extract(analysis, rules=[rule], mode="rule-first", llm=llm_returning())
    pathways = [finding["pathway"] for finding in out["findings"]]
    assert "rule" in pathways and "llm" in pathways
    assert out["coverage"]["by_status"]["extracted"] == 1
    assert out["coverage"]["by_status"]["not_covered"] == 1
    assert out["coverage"]["programmatic_coverage"] == 0.5


def test_parallel_runs_both_and_compares_them(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.extract(analysis, rules=[rule], mode="parallel", llm=llm_returning())
    assert out["llm_called"] is True
    assert len(out["findings"]) == 1 and len(out["llm_findings"]) == 1
    agreement = out["agreement"]
    assert agreement["rule_findings"] == 1 and agreement["llm_findings"] == 1
    assert agreement["comparable"] is False       # the model finding has no record
    assert "cannot be compared" in agreement["note"]


def test_a_passage_with_no_rule_is_not_a_passage_with_no_finding(rule, parse):
    """The distinction the brief insists on, in the coverage record."""
    analysis = parse("Soil moisture was associated with seedling survival.")
    uncovered = rules.extract(analysis, rules=[rule], mode="rule-only")
    assert uncovered["coverage"]["by_status"] == {"not_covered": 1}
    assert uncovered["confirmed_empty"] is False
    empty = rules.extract(analysis, rules=[rule], mode="rule-only", confirmed_empty=True)
    assert empty["coverage"]["by_status"] == {"confirmed_empty": 1}
    assert empty["confirmed_empty"] is True
    assert "never merged" in empty["coverage"]["note"]


def test_a_conflicted_sentence_is_its_own_coverage_status(rule, parse):
    other = copy.deepcopy(rule)
    other["rule_id"] = "rule:0003"
    other["predicate"] = {"normalize": "PREVENTS"}
    analysis = parse("The grazing treatment increased plant diversity.")
    out = rules.extract(analysis, rules=[rule, other], mode="rule-only")
    assert out["coverage"]["by_status"] == {"conflicted": 1}
    assert out["coverage"]["abstention_rate"] == 1.0


def test_an_unknown_mode_is_refused(rule, parse):
    analysis = parse("The grazing treatment increased plant diversity.")
    with pytest.raises(ValueError, match="mode must be one of"):
        rules.extract(analysis, rules=[rule], mode="vibes")


def test_the_pipeline_works_with_no_model_supplied_at_all(rule, parse):
    analysis = parse("Soil moisture was associated with seedling survival.")
    out = rules.extract(analysis, rules=[rule], mode="rule-first", llm=None)
    assert out["llm_called"] is False
    assert out["llm_result"] is None or out["llm_result"]["called"] is False
    assert out["findings"] == []
    assert out["coverage"]["by_status"] == {"not_covered": 1}


# --- induction ----------------------------------------------------------------------------------

def induced_corpus(parse, sentences, *, accepted=True):
    """Findings with a real parse and alignments whose spans carry offsets."""
    from apps.interstitial.engine.research import corpus_discover as discover
    from tests.interstitial import test_corpus_discover as fixtures
    groups = []
    for index, (doc, text, source, target, predicate) in enumerate(sentences, 1):
        rows = fixtures.finding_records(doc, f"f{index}", dependency="A",
                                        surface=f"w{index}", predicate=predicate)
        sentence_id = rows["interstitial_sentences"][0]["sentence_id"]
        rows["interstitial_sentences"][0]["sentence"] = text
        analysis = parse(text)
        analysis = {**analysis, "unit": "interstitial_sentence", "sentence_id": sentence_id}
        rows["parses"] = [analysis]
        for record in rows["alignments"]:
            role = record["role"]
            phrase = source if role == "source_entity" else target
            at = text.index(phrase)
            record["sentence_spans"] = [{"text": phrase, "start": at, "end": at + len(phrase)}]
            record["reviewed"] = {"decision": "accepted"} if accepted else None
        groups.append(rows)
    return discover.from_records(fixtures.corpus(*groups))


SENTENCES = [
    ("doc:1", "The grazing treatment increased plant diversity.", "treatment", "diversity",
     {"name": "INCREASES", "family": "influence", "direction": "positive", "causal": True,
      "null_result": False}),
    ("doc:2", "The fire treatment increased shrub cover.", "treatment", "cover",
     {"name": "INCREASES", "family": "influence", "direction": "positive", "causal": True,
      "null_result": False}),
    ("doc:3", "The mowing treatment increased litter depth.", "treatment", "depth",
     {"name": "INCREASES", "family": "influence", "direction": "positive", "causal": True,
      "null_result": False}),
]


def test_only_validated_alignments_inform_a_rule_by_default(parse):
    findings = induced_corpus(parse, SENTENCES, accepted=False)
    assert induce.candidates(findings) == []
    assert len(induce.candidates(findings, require_validated=False)) == 3
    accepted = induced_corpus(parse, SENTENCES)
    assert len(induce.candidates(accepted)) == 3


def test_the_inducer_reads_the_path_the_roles_actually_sat_on(parse):
    findings = induced_corpus(parse, SENTENCES)
    arcs = induce.role_arcs(findings[0])
    assert set(arcs) == {"source_entity", "target_entity"}
    assert [step["dep"] for step in arcs["source_entity"]["path"]] == ["nsubj"]
    assert [step["dep"] for step in arcs["target_entity"]["path"]] == ["dobj"]
    assert arcs["source_entity"]["steps"] == 1


def test_a_rule_induced_from_a_group_validates_and_matches_its_group(parse):
    findings = induced_corpus(parse, SENTENCES)
    proposals = induce.induce(findings, minimum=2)
    assert len(proposals) == 1
    proposal = proposals[0]
    assert rules.validate_rule(proposal) == []
    assert proposal["status"] == "proposed"
    assert proposal["provenance"]["author"] == "induced"
    assert len(proposal["provenance"]["source_examples"]) == 3
    assert proposal["induction"]["members"] == 3
    assert proposal["induction"]["documents"] == ["doc:1", "doc:2", "doc:3"]
    assert "must not be promoted" in proposal["induction"]["caveat"]
    assert any("source_entity <- nsubj" in line
               for line in proposal["induction"]["generalisations"])
    # And it really does match what it was induced from.
    for _, text, _, _, _ in SENTENCES:
        analysis = parse(text)
        out = rules.apply_rules([proposal], analysis)
        assert len(out["candidates"]) == 1, out["abstentions"]
        assert out["candidates"][0]["predicate"] == "INCREASES"


def test_the_inducer_says_what_it_refused_to_generalise(parse):
    mixed = SENTENCES + [("doc:4", "Grazing reduced plant cover.", "Grazing", "cover",
                          {"name": "DECREASES", "family": "influence",
                           "direction": "negative", "causal": True, "null_result": False})]
    findings = induced_corpus(parse, mixed)
    found = induce.generalise(findings)
    refusals = " ".join(found["report"]["refusals"])
    assert "cannot choose between them" in refusals
    assert found["predicate"] == {}            # no predicate was written
    assert induce.induce(findings, minimum=2) == []


def test_a_group_whose_roles_share_one_path_gets_no_rule(parse):
    same = [("doc:1", "Diversity increased.", "Diversity", "Diversity",
             {"name": "INFLUENCES", "family": "influence", "direction": "unspecified",
              "causal": True, "null_result": False}),
            ("doc:2", "Cover increased.", "Cover", "Cover",
             {"name": "INFLUENCES", "family": "influence", "direction": "unspecified",
              "causal": True, "null_result": False})]
    findings = induced_corpus(parse, same)
    found = induce.generalise(findings)
    assert found["assign"] == {}
    assert any("cannot be both the source and the target" in reason
               for reason in found["report"]["refusals"])


def test_an_inducer_excludes_association_wording_from_a_causal_rule(parse):
    proposals = induce.induce(induced_corpus(parse, SENTENCES), minimum=2)
    exclude = proposals[0]["match"]["exclude"]
    assert any("associated" in (condition.get("lemma_anywhere") or [])
               for condition in exclude)
    analysis = parse("Grazing increased the diversity associated with cover.")
    out = rules.apply_rules([proposals[0]], analysis)
    assert out["candidates"] == [] and out["abstentions"][0]["abstention"] == "excluded"


def test_a_model_may_propose_a_rule_and_the_provenance_says_so():
    document = {"name": "proposed", "match": DIRECTED["match"], "assign": DIRECTED["assign"],
                "predicate": DIRECTED["predicate"], "output": DIRECTED["output"]}
    rule = induce.from_proposal(document, model="claude-opus-5", rule_id="rule:llm:0001")
    assert rule["provenance"]["author"] == "llm"
    assert rule["provenance"]["author_name"] == "claude-opus-5"
    assert rule["status"] == "proposed"
    assert rule["induction"]["schema_problems"] == []
    assert "promoted only by an explicit decision" in rule["induction"]["caveat"]
    broken = induce.from_proposal({"name": "bad", "match": {}, "assign": {}, "output": {}},
                                  model="a model")
    assert broken["induction"]["schema_problems"]


def test_an_induction_run_summarises_what_it_produced(parse):
    proposals = induce.induce(induced_corpus(parse, SENTENCES), minimum=2)
    summary = induce.summarize(proposals)
    assert summary["proposals"] == 1
    assert summary["statuses"] == {"proposed": 1}
    assert summary["by_view"] == {"dependency": 1}
    assert len(summary["findings_used"]) == 3
    assert "promotion is an explicit decision" in summary["caveat"]


# --- reading a rule, and the command line -----------------------------------------------------------

def test_a_rule_reads_as_prose_including_what_is_not_known(rule):
    text = rules.readable(rule)
    assert "[proposed]" in text
    assert "the voice is active" in text
    assert "root has a nsubj that is NOUN or PROPN, bound as source" in text
    assert "lemma_anywhere: associate, correlate" in text
    assert "source_entity <- the subtree of source" in text
    assert "predicate <- INCREASES when the root lemma is 'increase'" in text
    assert "never been evaluated" in text
    measured = rules.record_failure(
        rules.record_validation(rule, {"precision": 0.9, "partition": "test"}),
        case="isent:1", expected="DECREASES", produced="INCREASES")
    text = rules.readable(measured)
    assert "precision 0.9" in text and "Known failures" in text
    assert "never been evaluated" not in text


def namespace(**fields):
    import argparse
    return argparse.Namespace(**fields)


def test_the_command_line_will_not_promote_a_rule_without_a_reason(tmp_path, rule, capsys):
    from apps.interstitial.engine.research import warp_cli
    path = tmp_path / "library.yaml"
    library = rules.new_library()
    rules.add(library, rule)
    rules.save_library(path, library)
    code = warp_cli.cmd_rules(namespace(library=str(path), show=None,
                                        promote="rule:0001", to="experimental",
                                        by=None, reason=None), None)
    assert code == 2
    assert "needs --by and --reason" in capsys.readouterr().err
    assert rules.current(rules.load_library(path), "rule:0001")["status"] == "proposed"
    code = warp_cli.cmd_rules(namespace(library=str(path), show=None,
                                        promote="rule:0001", to="validated",
                                        by="A. Reviewer", reason="skip the queue"), None)
    assert code == 1                                   # proposed cannot jump to validated
    code = warp_cli.cmd_rules(namespace(library=str(path), show=None,
                                        promote="rule:0001", to="experimental",
                                        by="A. Reviewer", reason="ready to evaluate"), None)
    assert code == 0
    saved = rules.current(rules.load_library(path), "rule:0001")
    assert saved["status"] == "experimental" and saved["version"] == 1
    assert saved["provenance"]["status_history"][-1]["by"] == "A. Reviewer"


def test_the_command_line_runs_only_promoted_rules(tmp_path, rule, capsys):
    from apps.interstitial.engine.research import warp_cli
    path = tmp_path / "library.yaml"
    library = rules.new_library()
    rules.add(library, rule)                           # proposed
    rules.save_library(path, library)
    code = warp_cli.cmd_apply_rules(
        namespace(papers=[str(tmp_path)], library=str(path), mode="rule-only",
                  on="interstitial_sentence", statuses=["validated"], verbose=False), None)
    assert code == 1
    assert "not run until it is promoted" in capsys.readouterr().err


# --- the guarantee ---------------------------------------------------------------------------------

def test_nothing_in_the_subsystem_builds_a_model_client():
    """Execution, testing and evaluation must not depend on generative AI."""
    import pathlib

    from apps.interstitial.engine.research import corpus_rules, corpus_rules_induce
    for module in (corpus_rules, corpus_rules_induce):
        name = pathlib.Path(module.__file__).name
        source = pathlib.Path(module.__file__).read_text(encoding="utf-8")
        for forbidden in ("anthropic", "openai", "make_caller", "ModelCaller", "warp_prompts"):
            assert forbidden not in source, f"{name}: {forbidden}"
