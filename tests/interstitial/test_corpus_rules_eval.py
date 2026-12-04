"""Measuring the rule library: the partitions, the comparison, the metrics.

The corpora here are built in the test from real parses and real controlled
sentences, so every number below is exact and reproducible. Two tests matter
more than the rest:

- `test_a_library_that_reverses_a_direction_is_not_mostly_right`, because a
  reversed direction is the failure this whole subsystem exists to catch, and an
  evaluation that averaged it away would be worse than no evaluation.
- `test_specificity_is_unknown_rather_than_perfect_without_negatives`, because
  the easiest way to report a flattering number is to default an unmeasured one.
"""
from __future__ import annotations

import copy
import csv
import json

import pytest

from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine.research import corpus_rules_eval as ev
from tests.interstitial import test_corpus_rules as rule_tests

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")


# --- corpora built in the test ------------------------------------------------------------

SENTENCES = [
    ("doc:1", "Ecology", "The grazing treatment increased plant diversity.",
     "[The grazing treatment] OBSERVED INCREASES [plant diversity] ."),
    ("doc:2", "Ecology", "The fire treatment reduced shrub cover.",
     "[The fire treatment] OBSERVED DECREASES [shrub cover] ."),
    ("doc:3", "Oikos", "The mowing treatment increased litter depth.",
     "[The mowing treatment] OBSERVED INCREASES [litter depth] ."),
]


def corpus_of(parse, sentences=SENTENCES, *, accepted=True, status="parsed",
              dependency=None, contexts=""):
    """Findings with a real parse and a real controlled sentence as the reference."""
    from apps.interstitial.engine.research import corpus_discover as discover
    from tests.interstitial import test_corpus_discover as fixtures
    groups = []
    for index, (doc, journal, text, controlled) in enumerate(sentences, 1):
        rows = fixtures.finding_records(doc, f"f{index}", surface=f"w{index}",
                                        dependency=dependency or "A", journal=journal,
                                        predicate={"name": "INCREASES"})
        sentence_id = rows["interstitial_sentences"][0]["sentence_id"]
        rows["interstitial_sentences"][0]["sentence"] = text
        analysis = parse(text)
        rows["parses"] = [{**analysis, "unit": "interstitial_sentence",
                           "sentence_id": sentence_id}]
        whole = controlled.replace(" .", f" {contexts} .") if contexts else controlled
        parsed = cnl.parse(whole)
        assert parsed["status"] == "parsed", (whole, parsed["errors"])
        rows["controlled_sentences"] = [{
            "sentence_id": sentence_id, "finding_id": f"f{index}",
            "parse_status": status, "controlled_sentence": whole,
            "record": parsed["record"] if status == "parsed" else None,
            "reviewed": {"decision": "accepted", "by": "A. Reviewer"} if accepted else None,
        }]
        groups.append(rows)
    return discover.from_records(fixtures.corpus(*groups))


@pytest.fixture()
def parse(spacy_parser):
    def analyse(text):
        return spacy_parser.analyse(text, unit_id="passage")
    return analyse


@pytest.fixture()
def findings(parse):
    return corpus_of(parse)


@pytest.fixture()
def library():
    """A hand-written rule that gets these three sentences right."""
    rule = rule_tests.directed()
    rule["predicate"]["by"]["lemma"]["mow"] = "INCREASES"
    return [rule]


# --- the reference ------------------------------------------------------------------------

def test_the_reference_is_a_validated_controlled_sentence(findings):
    reference = ev.reference_of(findings[0], level="accepted")
    assert reference["predicate"]["name"] == "INCREASES"
    assert reference["source"]["text"] == "The grazing treatment"
    with pytest.raises(ValueError, match="reference_level must be"):
        ev.reference_of(findings[0], level="vibes")


def test_an_unreviewed_controlled_sentence_is_not_a_reference_by_default(parse):
    unreviewed = corpus_of(parse, accepted=False)
    assert ev.reference_of(unreviewed[0], level="accepted") is None
    assert ev.reference_of(unreviewed[0], level="parsed") is not None
    items, gaps = ev.items_of(unreviewed, level="accepted")
    assert items == [] and gaps["not_accepted"] == 3
    items, gaps = ev.items_of(unreviewed, level="parsed")
    assert len(items) == 3 and gaps["usable"] == 3


def test_a_sentence_the_grammar_refused_is_never_a_reference(parse):
    invalid = corpus_of(parse, status="invalid")
    assert ev.reference_of(invalid[0], level="parsed") is None
    items, gaps = ev.items_of(invalid, level="parsed")
    assert items == [] and gaps["not_parsed"] == 3


def test_the_census_says_why_each_finding_was_excluded(parse, findings):
    from apps.interstitial.engine.research import corpus_discover as discover
    from tests.interstitial import test_corpus_discover as fixtures
    bare = discover.from_records(fixtures.corpus(
        fixtures.finding_records("doc:9", "f9", dependency="A", surface="w9")))
    items, gaps = ev.items_of(list(findings) + bare, level="accepted")
    assert len(items) == 3
    assert gaps["usable"] == 3 and gaps["no_controlled_sentence"] == 1
    assert sum(gaps.values()) == 4


# --- partitions ---------------------------------------------------------------------------

def test_a_partition_splits_whole_documents_and_checks_itself(findings):
    found = ev.partition(findings, seed=7, ratios=(0.34, 0.33, 0.33))
    assert found["documents"] == 3 and found["items"] == 3
    assert found["leakage"]["clean"] is True
    assert sum(entry["items"] for entry in found["by_split"].values()) == 3
    # One document per split, and no document in two of them.
    seen = [doc for entry in found["by_split"].values() for doc in entry["documents"]]
    assert sorted(seen) == ["doc:1", "doc:2", "doc:3"]
    assert found["seed"] == 7 and found["reference_validated"] is True
    assert ev.partition(findings, seed=7, ratios=(0.34, 0.33, 0.33))["assignment"] \
        == found["assignment"]
    assert ev.partition(findings, seed=8, ratios=(0.34, 0.33, 0.33))["corpus_digest"] \
        == found["corpus_digest"]


def test_a_partition_says_when_a_corpus_cannot_be_divided(parse):
    one = corpus_of(parse, SENTENCES[:1])
    found = ev.partition(one)
    assert found["documents"] == 1
    assert found["by_split"]["train"]["items"] == 1
    assert found["by_split"]["test"]["items"] == 0
    assert any("validation split is empty" in warning for warning in found["warnings"])
    assert found["leakage"]["clean"] is True


def test_ratios_that_are_not_a_partition_are_refused(findings):
    for ratios in ((0.5, 0.5, 0.5), (0.5, 0.5), (1.0, 0.0)):
        with pytest.raises(ValueError, match="three numbers summing to 1"):
            ev.partition(findings, ratios=ratios)


def test_leakage_is_detected_rather_than_assumed_away(findings):
    found = ev.partition(findings, seed=7, ratios=(0.34, 0.33, 0.33))
    leaked = copy.deepcopy({"by_split": found["by_split"]})
    first = leaked["by_split"]["train"]
    leaked["by_split"]["test"]["documents"] = list(first["documents"])
    leaked["by_split"]["test"]["sentence_ids"] = list(first["sentence_ids"])
    checked = ev.leakage(leaked)
    assert checked["clean"] is False
    assert checked["documents_in_two_splits"] == first["documents"]
    assert checked["sentences_in_two_splits"] == first["sentence_ids"]


def test_folds_hold_out_one_journal_at_a_time(findings):
    folds = ev.folds_by(findings, key="journal")
    assert [fold["held_out"] for fold in folds] == ["Ecology", "Oikos"]
    assert folds[0]["items"] == 2 and folds[0]["remainder"] == 1
    assert folds[1]["items"] == 1 and folds[1]["remainder"] == 2
    # Nothing is both held out and in the remainder.
    for fold in folds:
        held = {item.sentence_id for item in fold["held_out_items"]}
        rest = {item.sentence_id for item in fold["remainder_items"]}
        assert not held & rest


def test_one_journal_cannot_be_evaluated_across_journals(parse):
    folds = ev.folds_by(corpus_of(parse, SENTENCES[:2]), key="journal")
    assert folds[0]["folds"] == 0
    assert "not possible" in folds[0]["reason"]


# --- comparing claims -----------------------------------------------------------------------

@pytest.mark.parametrize("left, right, score", [
    ("plant diversity", "plant diversity", 1.0),
    ("Plant Diversity.", "plant diversity", 1.0),
    ("plant diversity", "diversity", 0.6667),
    ("plant diversity", "shrub cover", 0.0),
    ("", "", 1.0),
    ("plant", "", 0.0),
])
def test_overlap_is_token_f1_over_folded_text(left, right, score):
    assert ev.overlap(left, right) == score


def test_a_perfect_reproduction_matches_on_every_component(findings):
    reference = ev.reference_of(findings[0])
    comparison = ev.compare(reference, copy.deepcopy(reference))
    assert comparison["strict"] and comparison["relaxed"]
    assert all(comparison["components"][name]["match"] for name in ev.COMPONENTS)
    assert comparison["components"]["contexts"]["fidelity"] == 1.0


def test_an_abstention_is_not_a_wrong_answer(findings):
    comparison = ev.compare(ev.reference_of(findings[0]), None)
    assert comparison["produced"] is False
    assert comparison["strict"] is False and comparison["relaxed"] is False
    assert all(not entry["compared"] for entry in comparison["components"].values())


def test_a_reversed_direction_fails_both_criteria(findings):
    reference = ev.reference_of(findings[0])
    wrong = copy.deepcopy(reference)
    wrong["predicate"] = {**reference["predicate"], "name": "DECREASES",
                          "direction": "negative"}
    comparison = ev.compare(reference, wrong)
    assert comparison["strict"] is False and comparison["relaxed"] is False
    assert comparison["components"]["predicate"]["match"] is False
    assert comparison["components"]["direction"]["match"] is False
    assert comparison["components"]["source_entity"]["match"] is True


def test_a_dropped_hedge_and_a_dropped_negation_are_each_caught(findings):
    reference = ev.reference_of(findings[0])
    hedged = copy.deepcopy(reference)
    hedged["modality"] = {"token": "MAY", "hedged": True}
    hedged["hedged"] = True
    comparison = ev.compare(hedged, reference)        # the hedge was lost
    assert comparison["components"]["modality"]["match"] is False
    assert comparison["components"]["modality"]["hedging_match"] is False
    assert comparison["strict"] is False
    negated = copy.deepcopy(reference)
    negated["negated"] = True
    comparison = ev.compare(negated, reference)
    assert comparison["components"]["negation"]["match"] is False
    assert comparison["strict"] is False and comparison["relaxed"] is False


def test_a_dropped_context_lowers_fidelity_without_failing_strictly(parse):
    """Contexts are reported, not folded into the pass mark."""
    with_context = corpus_of(parse,
                             contexts="WHERE [the uplands] ATTRIBUTION [AUTHORS_DATA]")
    reference = ev.reference_of(with_context[0])
    assert len(reference["contexts"]) == 2
    thinner = copy.deepcopy(reference)
    thinner["contexts"] = reference["contexts"][:1]
    comparison = ev.compare(reference, thinner)
    assert comparison["components"]["contexts"]["match"] is False
    assert comparison["components"]["contexts"]["fidelity"] == 0.5
    assert comparison["components"]["contexts"]["dropped"]
    assert comparison["strict"] is True            # STRICT does not include contexts


def test_the_relaxed_criterion_forgives_wording_and_nothing_else(findings):
    reference = ev.reference_of(findings[0])
    reworded = copy.deepcopy(reference)
    reworded["source"] = {"text": "grazing treatment", "grounding": {}}
    comparison = ev.compare(reference, reworded)
    assert comparison["strict"] is False and comparison["relaxed"] is True
    unrelated = copy.deepcopy(reference)
    unrelated["source"] = {"text": "soil moisture", "grounding": {}}
    assert ev.compare(reference, unrelated)["relaxed"] is False


# --- evaluating -----------------------------------------------------------------------------

def test_a_library_that_gets_everything_right_says_so(findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items, name="all")
    assert report["items"] == 3 and report["produced"] == 3
    assert report["programmatic_coverage"] == 1.0 and report["abstention_rate"] == 0.0
    assert report["precision_strict"] == 1.0 and report["recall_strict"] == 1.0
    assert report["f1_strict"] == 1.0
    assert report["true_positive_strict"] == 3
    assert report["false_positive_strict"] == 0 and report["false_negative_strict"] == 0
    assert report["predicate_accuracy"] == 1.0 and report["direction_accuracy"] == 1.0
    assert report["negation_accuracy"] == 1.0 and report["modality_accuracy"] == 1.0
    assert report["entity_accuracy"] == 1.0
    assert report["mode"] == "rule-only"
    assert report["reference_validated"] is True
    assert report["predicate_confusion"] == {}
    assert json.loads(json.dumps(report, default=str))


def test_a_library_that_abstains_has_no_precision_and_no_recall(findings):
    """Precision over nothing is not zero, and it is not one either."""
    silent = rule_tests.directed()
    silent["match"]["root"]["lemma"] = ["nothing"]
    items, _ = ev.items_of(findings)
    report = ev.evaluate([silent], items)
    assert report["produced"] == 0
    assert report["precision_strict"] is None
    assert report["recall_strict"] == 0.0
    assert report["false_negative_strict"] == 3
    assert report["programmatic_coverage"] == 0.0 and report["abstention_rate"] == 1.0
    assert report["predicate_accuracy"] is None
    assert any("does not satisfy match.root" in reason
               for reason in report["abstention_reasons"])


def test_a_library_that_reverses_a_direction_is_not_mostly_right(findings):
    """The failure the subsystem exists to catch, in the numbers."""
    reversed_rule = rule_tests.directed()
    reversed_rule["predicate"] = {"from": "root", "by": {"lemma": {
        "increase": "DECREASES", "reduce": "INCREASES", "mow": "DECREASES"}}}
    items, _ = ev.items_of(findings)
    report = ev.evaluate(reversed_rule and [reversed_rule], items)
    assert report["produced"] == 3
    assert report["programmatic_coverage"] == 1.0        # it covers everything
    assert report["precision_strict"] == 0.0             # and gets everything wrong
    assert report["recall_strict"] == 0.0
    assert report["direction_accuracy"] == 0.0
    assert report["direction_reversals"] == 3
    assert report["entity_accuracy"] == 1.0              # the entities were right
    assert report["predicate_confusion"] == {"INCREASES -> DECREASES": 2,
                                             "DECREASES -> INCREASES": 1}


def test_a_spurious_second_claim_counts_against_precision(findings, library, parse):
    """Two sentences, one reference: the extra claim is a false positive."""
    from apps.interstitial.engine.research import corpus_discover as discover
    from tests.interstitial import test_corpus_discover as fixtures
    rows = fixtures.finding_records("doc:4", "f4", dependency="A", surface="w4",
                                    journal="Ecology", predicate={"name": "INCREASES"})
    sentence_id = rows["interstitial_sentences"][0]["sentence_id"]
    text = ("The grazing treatment increased plant diversity. "
            "The fire treatment reduced shrub cover.")
    rows["interstitial_sentences"][0]["sentence"] = text
    rows["parses"] = [{**parse(text), "unit": "interstitial_sentence",
                       "sentence_id": sentence_id}]
    controlled = "[The grazing treatment] OBSERVED INCREASES [plant diversity] ."
    rows["controlled_sentences"] = [{
        "sentence_id": sentence_id, "finding_id": "f4", "parse_status": "parsed",
        "controlled_sentence": controlled, "record": cnl.parse(controlled)["record"],
        "reviewed": {"decision": "accepted", "by": "A. Reviewer"}}]
    items, _ = ev.items_of(discover.from_records(fixtures.corpus(rows)))
    report = ev.evaluate(library, items)
    assert report["items"] == 1 and report["produced"] == 1
    assert report["spurious"] == 1
    assert report["true_positive_strict"] == 1
    assert report["false_positive_strict"] == 1
    assert report["precision_strict"] == 0.5


def test_a_conflict_is_an_abstention_not_a_wrong_answer(findings, library):
    other = copy.deepcopy(library[0])
    other["rule_id"] = "rule:0099"
    other["predicate"] = {"normalize": "PREVENTS"}
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library + [other], items)
    assert report["conflicted"] == 3 and report["produced"] == 0
    assert report["false_positive_strict"] == 0
    assert report["false_negative_strict"] == 3
    assert report["precision_strict"] is None


def test_every_metric_is_broken_down_by_family_journal_and_rule(findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items)
    assert set(report["by_journal"]) == {"Ecology", "Oikos"}
    assert report["by_journal"]["Ecology"]["items"] == 2
    assert report["by_journal"]["Ecology"]["precision_strict"] == 1.0
    assert report["by_family"]["pat:depe:A"]["items"] == 3
    entry = report["by_rule"]["rule:0001"]
    assert entry["fired"] == 3 and entry["correct_strict"] == 3
    assert entry["precision_strict"] == 1.0 and entry["wrong"] == []
    assert set(report["by_section"]) == {"results"}


def test_examples_show_the_reference_beside_what_was_produced(findings):
    wrong = rule_tests.directed()
    wrong["predicate"] = {"normalize": "PREVENTS"}
    items, _ = ev.items_of(findings)
    report = ev.evaluate(wrong and [wrong], items, examples=2)
    assert len(report["examples"]["wrong"]) == 2
    shown = report["examples"]["wrong"][0]
    assert "INCREASES" in shown["reference"] or "DECREASES" in shown["reference"]
    assert "PREVENTS" in shown["produced"]
    assert report["examples"]["missed"] == []


# --- the negatives --------------------------------------------------------------------------

def test_specificity_is_unknown_rather_than_perfect_without_negatives(findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items)
    assert report["specificity"] is None
    assert report["negatives"]["items"] == 0
    assert "is not 1.0; it is unknown" in report["negatives"]["note"]


def test_a_rule_firing_on_a_confirmed_empty_paragraph_is_a_false_positive(findings, library,
                                                                         parse):
    items, _ = ev.items_of(findings)
    empty = [{"unit_id": "txt:x/s1/p1", "doc_id": "doc:1",
              "analysis": parse("The grazing treatment increased plant diversity.")},
             {"unit_id": "txt:x/s1/p2", "doc_id": "doc:1",
              "analysis": parse("Soil moisture was measured every week.")}]
    report = ev.evaluate(library, items, negatives=empty)
    assert report["precision_strict"] == 1.0          # perfect over the findings
    assert report["specificity"] == 0.5               # and wrong on half the negatives
    assert report["negatives"]["false_positive"] == 1
    assert report["negatives"]["true_negative"] == 1
    assert report["negatives"]["false_positives"][0]["unit_id"] == "txt:x/s1/p1"
    assert report["negatives"]["false_positives"][0]["rules"] == ["rule:0001"]


# --- calls and tokens ------------------------------------------------------------------------

def test_calls_avoided_is_counted_and_labelled_as_arithmetic(findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items)
    assert report["llm"]["calls_avoided"] == 3 and report["llm"]["items"] == 3
    assert report["llm"]["call_reduction"] == 1.0
    assert "not a measured saving" in report["llm"]["note"]
    assert report["llm"]["tokens_attributed"] is None
    assert "load_token_costs" in report["llm"]["tokens_note"]


def test_token_costs_are_attributed_across_the_findings_that_shared_a_call(findings, library):
    items, _ = ev.items_of(findings)
    costs = {item.sentence_id: {"input_tokens": 1000, "output_tokens": 100,
                                "shared_with": 3} for item in items}
    report = ev.evaluate(library, items, tokens=costs)
    attributed = report["llm"]["tokens_attributed"]
    assert attributed["items"] == 3 and attributed["missing"] == 0
    assert attributed["input_tokens"] == 3000 and attributed["output_tokens"] == 300
    assert "attributed" in report["llm"]["tokens_note"]


def test_a_chunk_of_three_divides_its_tokens_three_ways(tmp_path):
    state = {"id": "paper", "corpus": {"document": {"doc_id": "doc:abc"},
                                       "runs": [{"run_id": "run:1", "kind": "extraction",
                                                 "findings": ["f1", "f2", "f3"]}]},
             "findings": [{"finding_id": f"f{index}", "run_id": "run:1",
                           "cnl": {"call": {"input_tokens": 900, "output_tokens": 60}}}
                          for index in (1, 2, 3)]}
    costs = ev.load_token_costs([(state, tmp_path)])
    assert len(costs) == 3
    for entry in costs.values():
        assert entry["input_tokens"] == 300 and entry["output_tokens"] == 20
        assert entry["shared_with"] == 3
    # A finding whose call was its own keeps the whole cost.
    state["findings"][0]["cnl"]["call"] = {"input_tokens": 400, "output_tokens": 10}
    costs = ev.load_token_costs([(state, tmp_path)])
    assert sorted(entry["input_tokens"] for entry in costs.values()) == [400.0, 450.0, 450.0]


# --- regression -------------------------------------------------------------------------------

def test_an_unchanged_library_passes_its_own_regression_check(findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items)
    checked = ev.regression(report, report)
    assert checked["passed"] is True and checked["comparable"] is True
    assert checked["degradations"] == [] and checked["improvements"] == []


def test_a_library_that_loses_precision_fails_the_check(findings, library):
    items, _ = ev.items_of(findings)
    baseline = ev.evaluate(library, items)
    worse = copy.deepcopy(library[0])
    worse["predicate"] = {"normalize": "PREVENTS"}
    current = ev.evaluate([worse], items)
    checked = ev.regression(baseline, current)
    assert checked["passed"] is False
    assert any("precision_strict fell from 1.0 to 0.0" in line
               for line in checked["degradations"])
    assert checked["deltas"]["precision_strict"]["delta"] == -1.0
    # Coverage is reported, not guarded: both libraries cover everything.
    assert checked["coverage"] == {"baseline": 1.0, "current": 1.0,
                                   "note": checked["coverage"]["note"]}
    assert "may be a better library" in checked["coverage"]["note"]


def test_narrowing_a_rule_keeps_its_precision_and_costs_recall(findings, library):
    """Coverage is not guarded; recall is, because a finding that stops coming
    back is a loss however clean the remaining answers are."""
    items, _ = ev.items_of(findings)
    baseline = ev.evaluate(library, items)
    narrower = copy.deepcopy(library[0])
    narrower["match"]["root"]["lemma"] = ["increase"]
    current = ev.evaluate([narrower], items)
    assert current["programmatic_coverage"] < baseline["programmatic_coverage"]
    assert current["precision_strict"] == 1.0
    checked = ev.regression(baseline, current)
    assert checked["passed"] is False
    assert checked["deltas"]["precision_strict"]["delta"] == 0.0
    assert any("recall_strict fell" in line for line in checked["degradations"])
    assert not any("precision_strict fell" in line for line in checked["degradations"])
    assert checked["coverage"]["current"] < checked["coverage"]["baseline"]
    # With a tolerance a reviewer sets on purpose, the same change passes.
    assert ev.regression(baseline, current, tolerance=0.5)["passed"] is True


def test_a_metric_that_can_no_longer_be_measured_is_a_regression(findings, library):
    items, _ = ev.items_of(findings)
    baseline = ev.evaluate(library, items)
    silent = copy.deepcopy(library[0])
    silent["match"]["root"]["lemma"] = ["nothing"]
    current = ev.evaluate([silent], items)
    checked = ev.regression(baseline, current)
    assert checked["passed"] is False
    assert any("no longer measured" in line for line in checked["unmeasured"])


def test_two_reports_over_different_corpora_are_not_comparable(findings, library, parse):
    items, _ = ev.items_of(findings)
    baseline = ev.evaluate(library, items)
    other, _ = ev.items_of(corpus_of(parse, SENTENCES[:2]))
    current = ev.evaluate(library, other)
    checked = ev.regression(baseline, current)
    assert checked["comparable"] is False and checked["passed"] is False
    assert "not comparable" in checked["comparability_note"]


def test_a_baseline_round_trips_without_its_rows(tmp_path, findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items)
    path = tmp_path / "baseline.json"
    ev.save_baseline(path, report)
    loaded = ev.load_baseline(path)
    assert "rows" not in loaded and "examples" not in loaded
    assert loaded["precision_strict"] == report["precision_strict"]
    assert loaded["corpus_digest"] == report["corpus_digest"]
    assert ev.regression(loaded, report)["passed"] is True
    assert ev.load_baseline(tmp_path / "absent.json") is None


# --- longitudinal -----------------------------------------------------------------------------

def test_a_sweep_measures_every_corpus_size_and_reports_the_spread(findings, library):
    found = ev.sweep(library, findings, iterations=3, seed=11)
    assert found["documents_available"] == 3
    assert [entry["documents"] for entry in found["by_size"]] == [1, 2, 3]
    for entry in found["by_size"]:
        assert entry["iterations"] == 3
        assert entry["metrics"]["programmatic_coverage"]["mean"] == 1.0
        assert entry["metrics"]["precision_strict"]["mean"] == 1.0
    assert found["by_size"][2]["items_mean"] == 3.0
    assert any("spread per size" in caveat for caveat in found["caveats"])


def test_a_sweep_is_reproducible_from_its_seed(findings, library):
    first = ev.sweep(library, findings, iterations=2, seed=11)
    again = ev.sweep(library, findings, iterations=2, seed=11)
    assert [entry["runs"] for entry in first["by_size"]] == \
        [entry["runs"] for entry in again["by_size"]]
    different = ev.sweep(library, findings, iterations=2, seed=12)
    assert different["seed"] == 12
    assert [entry["documents"] for entry in different["by_size"]] == [1, 2, 3]


def test_library_versions_are_compared_against_the_one_before(findings, library):
    narrower = copy.deepcopy(library[0])
    narrower["match"]["root"]["lemma"] = ["increase"]
    items, _ = ev.items_of(findings)
    found = ev.across_versions([("one rule, narrow", [narrower]),
                                ("one rule, wider", library)], items)
    assert [entry["name"] for entry in found["versions"]] == ["one rule, narrow",
                                                              "one rule, wider"]
    assert found["versions"][0]["regression_against_previous"] is None
    assert found["versions"][0]["programmatic_coverage"] == pytest.approx(2 / 3, abs=1e-3)
    assert found["versions"][1]["programmatic_coverage"] == 1.0
    checked = found["versions"][1]["regression_against_previous"]
    assert checked["passed"] is True
    assert checked["coverage"]["current"] > checked["coverage"]["baseline"]


def test_the_longitudinal_report_covers_both_axes(findings, library):
    found = ev.longitudinal([("only version", library)], findings, iterations=2, seed=5)
    assert found["by_corpus_size"]["kind"] == "corpus_size"
    assert found["by_library_version"]["kind"] == "library_version"
    assert found["by_library_version"]["items"] == 3
    assert json.loads(json.dumps(found, default=str))


# --- machine-readable output --------------------------------------------------------------------

def test_the_whole_evaluation_is_written_as_data(tmp_path, findings, library):
    items, _ = ev.items_of(findings)
    report = ev.evaluate(library, items, name="test split")
    longitudinal = ev.longitudinal([("v1", library)], findings, iterations=1)
    manifest = ev.write(report, tmp_path, longitudinal_report=longitudinal)
    written = {entry["file"] for entry in manifest["files"]}
    assert written == {"items.jsonl", "items.csv", "report.json", "by_family.csv",
                       "by_journal.csv", "by_rule.csv", "longitudinal.json", "README.md"}
    for name in written:
        assert (tmp_path / name).exists()
    rows = [json.loads(line) for line in
            (tmp_path / "items.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3 and rows[0]["comparison"]["strict"] is True
    with (tmp_path / "items.csv").open(encoding="utf-8") as handle:
        table = list(csv.DictReader(handle))
    assert len(table) == 3
    assert table[0]["predicate_reference"] == table[0]["predicate_produced"]
    assert table[0]["reference_claim"].startswith("[The grazing treatment]")
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert "rows" not in saved and saved["precision_strict"] == 1.0
    assert manifest["headline"]["precision_strict"] == 1.0
    assert manifest["reference_validated"] is True
    assert manifest["caveats"]


def test_the_written_readme_says_what_it_does_not_support(tmp_path, parse, library):
    items, _ = ev.items_of(corpus_of(parse, accepted=False), level="parsed")
    report = ev.evaluate(library, items, name="exploratory", reference_level="parsed")
    ev.write(report, tmp_path)
    text = (tmp_path / "README.md").read_text(encoding="utf-8")
    assert "reference validated: **False**" in text
    assert "unreviewed" in text
    assert "## What this does not support" in text
    assert "not a measured saving" in text
    assert "specificity | not measured" in text
    assert "| `items.csv` |" in text


def test_the_summary_names_the_unmeasured_as_unmeasured(findings):
    silent = rule_tests.directed()
    silent["match"]["root"]["lemma"] = ["nothing"]
    items, _ = ev.items_of(findings)
    lines = ev.summarize(ev.evaluate([silent], items))
    text = "\n".join(lines)
    assert "P not measured" in text
    assert "specificity not measured" in text
    assert "why it declined:" in text
    assert "llm calls avoided 0 of 3" in text


# --- the guarantee -------------------------------------------------------------------------------

def test_evaluation_cannot_call_a_model():
    """Routine evaluation must not depend on generative AI."""
    import inspect
    import pathlib

    from apps.interstitial.engine.research import corpus_rules_eval
    source = pathlib.Path(corpus_rules_eval.__file__).read_text(encoding="utf-8")
    for forbidden in ("anthropic", "openai", "make_caller", "ModelCaller", "warp_prompts",
                      "corpus_cnl_generate"):
        assert forbidden not in source, forbidden
    # And the entry point has no way to accept one.
    assert "llm" not in inspect.signature(ev.evaluate).parameters
    assert ev.evaluate.__defaults__ is None or "llm" not in str(
        inspect.signature(ev.evaluate))
