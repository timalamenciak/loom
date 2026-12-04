"""The committed rule library: what it does, and a guard against it getting worse.

`rule_library.yaml` is project data, not a fixture: it is the starter set of
executable extraction rules, and these tests are its specification. Three jobs:

- **Say what each rule does**, as a table of sentences and the controlled
  sentences they produce. A rule library nobody can see the behaviour of is not
  inspectable, whatever its documentation says.
- **Hold the line on promotion.** Nothing in the committed library is
  `validated`, so `warp_cli.py apply-rules` will not run it without being told
  to. Promotion needs an evaluation on a corpus of distinct documents, which
  this repository does not have yet.
- **Fail when the library gets worse.** `rule_library_baseline.json` is the
  evaluation of this library over the corpus below. A change that lowers
  precision, recall, or any preservation metric fails
  `test_the_library_has_not_regressed`, and a change that alters any rule fails
  `test_the_baseline_belongs_to_this_library` until somebody looks at the new
  numbers and refreshes the baseline on purpose:

      REFRESH_RULE_BASELINE=1 python -m pytest test_rule_library.py

The corpus is eight sentences built in this test, parsed by the real parser. It
is small enough to read and large enough to catch a reversed direction, a lost
negation, a causal reading of a correlation and a rule that fires on a methods
sentence. It is not a benchmark and no number from it should be quoted as one.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apps.interstitial.engine import corpus_cnl as cnl
from apps.interstitial.engine.research import corpus_rules as rules
from apps.interstitial.engine.research import corpus_rules_eval as ev
from tests.interstitial.test_corpus_rules_eval import corpus_of

pytestmark = pytest.mark.skipif(not cnl.available(),
                                reason="Lark is not installed (pip install lark)")

# Anchored to this file rather than the working directory: `pytest` started
# from anywhere else would otherwise look for the library there and skip.
HERE = Path(__file__).resolve().parent
RESEARCH = Path(rules.__file__).resolve().parent
LIBRARY_PATH = RESEARCH / "rule_library.yaml"
BASELINE_PATH = RESEARCH / "rule_library_baseline.json"
REFRESH = "REFRESH_RULE_BASELINE"

# The corpus: a sentence, and the claim a careful reader would write from it.
# Written before the library was run against them, which is the only way this
# measures the rules rather than describing them.
CORPUS = [
    ("doc:a", "Ecology", "The grazing treatment increased plant diversity.",
     "[The grazing treatment] OBSERVED INCREASES [plant diversity] ."),
    ("doc:a", "Ecology", "The fire treatment reduced shrub cover.",
     "[The fire treatment] OBSERVED DECREASES [shrub cover] ."),
    ("doc:b", "Ecology", "The grazing treatment did not increase plant diversity.",
     "[The grazing treatment] OBSERVED NOT INCREASES [plant diversity] ."),
    ("doc:b", "Ecology", "Plant diversity was increased by the grazing treatment.",
     "[The grazing treatment] OBSERVED INCREASES [plant diversity] ."),
    ("doc:c", "Oikos", "Soil moisture was associated with seedling survival.",
     "[Soil moisture] OBSERVED ASSOCIATED_WITH [seedling survival] ."),
    ("doc:c", "Oikos", "Litter depth was correlated with seedling emergence.",
     "[Litter depth] OBSERVED ASSOCIATED_WITH [seedling emergence] ."),
    # The two the library is expected to miss. They stay in the corpus because
    # recall measured only over the sentences the rules can do is not recall.
    ("doc:d", "Oikos", "Grazing caused an increase in plant diversity.",
     "[Grazing] OBSERVED INCREASES [plant diversity] ."),
    ("doc:d", "Oikos", "Fencing prevented browsing of culms.",
     "[Fencing] OBSERVED PREVENTS [browsing of culms] ."),
]

# Paragraphs a reader would mark `confirmed_absent`. The third is the library's
# own documented weakness, recorded as a known failure on rule:core:0001: it has
# no notion of what a study entity is, so a sentence about the study design
# reads as a finding. (A pronoun subject - "We increased the sampling effort" -
# is already excluded by the rule's NOUN/PROPN constraint. A noun one is not,
# which is why this sentence and not that one is the negative here.)
NEGATIVES = [
    ("txt:f/s3/p1", "Soil moisture was measured every week."),
    ("txt:f/s3/p2", "All analyses were performed in R version 4.2.1."),
    ("txt:f/s3/p3", "The revised protocol increased the sampling effort."),
]

# What each rule is for, as behaviour. `None` means the library abstains.
BEHAVIOUR = [
    ("The grazing treatment increased plant diversity.",
     "[The grazing treatment] OBSERVED INCREASES [plant diversity] ."),
    ("The mowing treatment lowered litter depth.",
     "[The mowing treatment] OBSERVED DECREASES [litter depth] ."),
    ("The grazing treatment did not increase plant diversity.",
     "[The grazing treatment] OBSERVED NOT INCREASES [plant diversity] ."),
    ("Plant diversity was increased by the grazing treatment.",
     "[the grazing treatment] OBSERVED INCREASES [Plant diversity] ."),
    ("Shrub cover was reduced by fire.",
     "[fire] OBSERVED DECREASES [Shrub cover] ."),
    ("Soil moisture was associated with seedling survival.",
     "[Soil moisture] OBSERVED ASSOCIATED_WITH [seedling survival] ."),
    ("Litter depth was correlated with seedling emergence.",
     "[Litter depth] OBSERVED ASSOCIATED_WITH [seedling emergence] ."),
    # Abstentions, each for a stated reason.
    ("Grazing caused an increase in plant diversity.", None),
    ("Fencing prevented browsing of culms.", None),
    ("Plant diversity was increased.", None),
    ("Soil moisture was not associated with seedling survival.", None),
    ("Plant diversity increased.", None),
    ("We increased the sampling effort in the uplands.", None),
    # And the one it gets wrong, in the table with everything else.
    ("The revised protocol increased the sampling effort.",
     "[The revised protocol] OBSERVED INCREASES [the sampling effort] ."),
]


@pytest.fixture(scope="module")
def library():
    assert LIBRARY_PATH.exists(), f"{LIBRARY_PATH} is project data and should be committed"
    return rules.load_library(LIBRARY_PATH)


@pytest.fixture(scope="module")
def live(library):
    """The rules as the evaluation runs them: every experimental one."""
    chosen = rules.rules_of(library, statuses=("experimental", "validated"))
    assert chosen, "the committed library has no runnable rule"
    return chosen


@pytest.fixture(scope="module")
def parse(spacy_parser):
    def analyse(text):
        return spacy_parser.analyse(text, unit_id="passage")
    return analyse


@pytest.fixture(scope="module")
def items(parse):
    findings = corpus_of(parse, [(doc, journal, text, controlled)
                                 for doc, journal, text, controlled in CORPUS])
    chosen, gaps = ev.items_of(findings)
    assert gaps["usable"] == len(CORPUS), gaps
    return chosen


@pytest.fixture(scope="module")
def negatives(parse):
    return [{"unit_id": unit_id, "doc_id": "doc:f", "status": "confirmed_absent",
             "analysis": parse(text)} for unit_id, text in NEGATIVES]


@pytest.fixture(scope="module", autouse=True)
def refreshed(live, items, negatives):
    """Rewrite the baseline first when asked, so every test reads the same one."""
    if os.environ.get(REFRESH):
        ev.save_baseline(BASELINE_PATH, measure(live, items, negatives))
    return bool(os.environ.get(REFRESH))


# --- the library as data ----------------------------------------------------------------

def test_every_committed_rule_validates(library):
    assert library["format"] == rules.LIBRARY_FORMAT
    assert library["name"] == "starter"
    for rule_id in library["rules"]:
        rule = rules.current(library, rule_id)
        assert rules.validate_rule(rule) == [], rule_id
        assert rule["provenance"]["author"] == "human"
        assert rule["notes"], f"{rule_id} has no note saying what it is for"
        assert rules.readable(rule)


def test_nothing_in_the_committed_library_is_validated(library):
    """A rule is promoted on evidence, and there is none yet."""
    statuses = {rule_id: rules.current(library, rule_id)["status"]
                for rule_id in library["rules"]}
    assert set(statuses.values()) == {"experimental"}
    # So the default `apply-rules` and `evaluate` runs find nothing to run.
    assert rules.rules_of(library) == []
    assert len(rules.rules_of(library, statuses=("experimental",))) == len(statuses)


def test_every_rule_records_what_it_is_known_to_get_wrong(library):
    for rule_id in library["rules"]:
        rule = rules.current(library, rule_id)
        failures = rule["provenance"]["known_failures"]
        assert failures, f"{rule_id} records no known failure"
        for entry in failures:
            assert entry["case"] and entry["expected"] and entry["produced"]
            assert entry["version"] == rule["version"]


def test_the_library_covers_four_distinct_structures(library):
    names = {rule_id: rules.current(library, rule_id)["name"]
             for rule_id in library["rules"]}
    assert set(names) == {"rule:core:0001", "rule:core:0002", "rule:core:0003",
                          "rule:core:0004"}
    # The association rule must never produce a causal predicate, and the
    # directed ones must never fire on association wording.
    association = rules.current(library, "rule:core:0004")
    assert association["predicate"] == {"normalize": "ASSOCIATED_WITH"}
    assert cnl.REGISTRY["ASSOCIATED_WITH"].causal is False
    for rule_id in ("rule:core:0001", "rule:core:0002", "rule:core:0003"):
        excluded = rules.current(library, rule_id)["match"]["exclude"]
        assert any("associate" in (entry.get("lemma_anywhere") or [])
                   for entry in excluded), rule_id


def test_the_negated_rule_and_the_positive_one_cannot_both_fire(library):
    positive = rules.current(library, "rule:core:0001")["match"]["require"]
    negated = rules.current(library, "rule:core:0002")["match"]["require"]
    assert positive["negation"] is False and negated["negation"] is True


def test_the_passive_rule_reads_the_agent_as_the_source(library):
    """Reading the subject as the source here would reverse every claim."""
    rule = rules.current(library, "rule:core:0003")
    arcs = {arc.get("bind"): arc for arc in rule["match"]["dependency"]}
    assert arcs["source"]["dep"] == "pobj" and arcs["source"]["from"] == "via"
    assert arcs["via"]["dep"] == "agent"
    assert arcs["target"]["dep"] == "nsubjpass"
    assert rule["assign"]["source_entity"]["from"] == "source"
    assert rule["assign"]["target_entity"]["from"] == "target"


# --- the library as behaviour -------------------------------------------------------------

@pytest.mark.parametrize("text, expected", BEHAVIOUR)
def test_what_the_library_does_with_a_sentence(live, parse, text, expected):
    analysis = parse(text)
    out = rules.apply_rules(live, analysis)
    if expected is None:
        assert out["candidates"] == [], out["candidates"]
        assert out["abstentions"], "an abstention should say which condition failed"
        assert all(entry.get("reasons") or entry.get("reason")
                   for entry in out["abstentions"])
        return
    assert len(out["candidates"]) == 1, [entry["reasons"] for entry in out["abstentions"]]
    assert out["candidates"][0]["controlled_sentence"] == expected
    assert out["conflicts"] == []


def test_no_two_rules_ever_conflict_on_this_corpus(live, parse):
    for text, _ in BEHAVIOUR:
        out = rules.apply_rules(live, parse(text))
        assert out["conflicts"] == [], text


def test_the_library_fires_on_a_methods_sentence_and_says_so(live, parse, library):
    """A documented weakness, held in place by a test so it cannot be forgotten."""
    out = rules.apply_rules(live, parse("The revised protocol increased the sampling "
                                        "effort."))
    assert len(out["candidates"]) == 1
    assert out["candidates"][0]["controlled_sentence"] == (
        "[The revised protocol] OBSERVED INCREASES [the sampling effort] .")
    recorded = rules.current(library, "rule:core:0001")["provenance"]["known_failures"]
    assert any("methods sentence" in entry["case"] for entry in recorded)
    # A pronoun subject is excluded, which is why the weakness is about nouns.
    assert rules.apply_rules(live, parse("We increased the sampling effort."))[
        "candidates"] == []


def test_a_contextual_qualifier_is_dropped_and_recorded_as_dropped(live, parse, library):
    """No rule in this library writes a context, and each one says so."""
    out = rules.apply_rules(live, parse("The grazing treatment increased plant diversity "
                                        "in the uplands."))
    assert out["candidates"][0]["controlled_sentence"] == (
        "[The grazing treatment] OBSERVED INCREASES [plant diversity] .")
    assert out["candidates"][0]["record"]["contexts"] == []
    for rule_id in library["rules"]:
        recorded = rules.current(library, rule_id)["provenance"]["known_failures"]
        assert any("context" in entry["produced"] for entry in recorded), rule_id


# --- the standing evaluation --------------------------------------------------------------

def measure(live, items, negatives):
    return ev.evaluate(live, items, name="rule_library fixture corpus",
                       negatives=negatives, examples=3,
                       note="the eight-sentence fixture corpus in test_rule_library.py, "
                            "parsed by the installed parser. Not a benchmark.")


def test_the_library_measures_as_the_baseline_says(live, items, negatives):
    report = measure(live, items, negatives)
    assert report["items"] == 8 and report["documents"] == 4
    assert report["produced"] == 6
    assert report["programmatic_coverage"] == 0.75
    assert report["precision_strict"] == 1.0
    assert report["recall_strict"] == 0.75
    assert report["false_negative_strict"] == 2
    assert report["predicate_accuracy"] == 1.0
    assert report["direction_accuracy"] == 1.0
    assert report["direction_reversals"] == 0
    assert report["negation_accuracy"] == 1.0
    assert report["modality_accuracy"] == 1.0
    # Two of the three confirmed-empty paragraphs are left alone; the methods
    # sentence is not, and the number says so.
    assert report["specificity"] == 0.6667      # 2 of 3 left alone
    assert report["negatives"]["false_positive"] == 1
    # The two misses are the two the corpus expects to be missed.
    missed = {entry["sentence"] for entry in report["examples"]["missed"]}
    assert missed == {"Grazing caused an increase in plant diversity.",
                      "Fencing prevented browsing of culms."}


def test_every_rule_carries_its_share_of_the_result(live, items, negatives):
    report = measure(live, items, negatives)
    fired = {rule_id: entry["fired"] for rule_id, entry in report["by_rule"].items()}
    assert fired == {"rule:core:0001": 2, "rule:core:0002": 1, "rule:core:0003": 1,
                     "rule:core:0004": 2}
    for entry in report["by_rule"].values():
        assert entry["correct_strict"] == entry["fired"]
        assert entry["precision_strict"] == 1.0


def test_the_baseline_belongs_to_this_library(live, library):
    baseline = ev.load_baseline(BASELINE_PATH)
    assert baseline is not None, (
        f"{BASELINE_PATH} is missing; refresh it with {REFRESH}=1")
    current = ev.digest([[rule["rule_id"], rule["version"]] for rule in live])[:16]
    assert baseline["library_digest"] == current, (
        "the committed library has changed since the baseline was written. Read the new "
        f"numbers, then refresh it on purpose: {REFRESH}=1 python -m pytest "
        "test_rule_library.py")


def test_the_library_has_not_regressed(live, items, negatives, refreshed):
    if refreshed:
        pytest.skip(f"{REFRESH} was set, so the baseline was rewritten from this run")
    report = measure(live, items, negatives)
    baseline = ev.load_baseline(BASELINE_PATH)
    assert baseline is not None, f"no baseline; write one with {REFRESH}=1"
    checked = ev.regression(baseline, report)
    assert checked["comparable"], checked["comparability_note"]
    assert checked["passed"], (
        "the committed library got worse: " + "; ".join(
            checked["degradations"] + checked["unmeasured"]))
    assert checked["improvements"] == [], (
        "the library got better, which is good news the baseline has not caught up with: "
        + "; ".join(checked["improvements"]) + f". Refresh it with {REFRESH}=1.")


def test_the_baseline_is_readable_and_says_what_it_is(live):
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    assert "rows" not in baseline and "examples" not in baseline
    assert baseline["reference_validated"] is True
    assert baseline["note"].startswith("the eight-sentence fixture corpus")
    assert baseline["caveats"]
    assert baseline["precision_strict"] == 1.0
