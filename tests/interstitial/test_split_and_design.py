"""Splitting a sentence that holds several statements, and the paper's study
design record (warp_extract.suggest_split, ReviewService.split_finding,
warp_design). The Loom endpoints over them are tested in test_loom_workflow.py."""
from __future__ import annotations

import pytest

from apps.interstitial.engine import corpus, review_service, review_state, warp_design
from apps.interstitial.engine import warp_extract as wx
from tests.interstitial.test_review_service import make_service

BLOODROOT = ("Sanguinaria canadensis at densities of 7, 9, 11, 15, and 20 ramets/m2 "
             "significantly suppressed the number of siliques of Alliaria petiolata.")


# --- the suggestion ---------------------------------------------------------------

def test_a_list_of_values_is_split_one_sentence_per_value():
    found = wx.suggest_split(BLOODROOT)
    assert found["rule"] == wx.SPLIT_RULE
    assert found["values"] == [["7", "9", "11", "15", "20"]]
    assert found["sentences"][0] == (
        "Sanguinaria canadensis at densities of 7 ramets/m2 significantly suppressed the "
        "number of siliques of Alliaria petiolata.")
    assert len(found["sentences"]) == 5


def test_parallel_lists_split_together_only_when_the_sentence_says_respectively():
    found = wx.suggest_split("Cover fell by 20, 30 and 40% at densities of 7, 9 and 11 "
                             "ramets/m2, respectively.")
    assert found["sentences"] == ["Cover fell by 20% at densities of 7 ramets/m2.",
                                  "Cover fell by 30% at densities of 9 ramets/m2.",
                                  "Cover fell by 40% at densities of 11 ramets/m2."]
    # Without "respectively" two lists are not known to pair up.
    assert wx.suggest_split("Cover fell by 20, 30 and 40% at 7, 9 and 11 ramets/m2.") is None
    # A list paired with words ("in deer and rabbits, respectively") is left to a person.
    assert wx.suggest_split("Shoots fell by 7, 9 and 11%, in deer, hares and rabbits, "
                            "respectively.") is None


@pytest.mark.parametrize("sentence", [
    "Between 7 and 20 ramets/m2 reduced cover.",          # a range is one condition
    "Densities from 5 and up reduced cover.",
    "As shown in Figs. 2 and 3, cover fell.",             # references, not values
    "Biomass was 1,000 g.",                               # a thousands separator
    "F = 3.2, df = 1, 20, P < 0.05.",                     # statistics, no and/or
    "Cover fell at one density.",
])
def test_what_is_not_a_list_of_values(sentence):
    assert wx.value_lists(sentence) == []
    assert wx.suggest_split(sentence) is None


def test_years_and_negative_values_are_values():
    assert wx.suggest_split("Cover fell in 2016 and 2017.")["sentences"] == [
        "Cover fell in 2016.", "Cover fell in 2017."]
    assert wx.value_lists("Plants at −5, 0 and 5 °C grew.")[0]["values"] == [
        "−5", "0", "5"]


def test_a_value_list_is_flagged_wherever_it_sits():
    finding = {"sentence": BLOODROOT, "triple": {
        "subject": "Sanguinaria canadensis", "predicate": "prevents",
        "object": "number of siliques of Alliaria petiolata"}}
    assert "value_list:7, 9, 11, 15, 20" in wx.shape_flags(finding, None)


def test_bundled_treatment_mix_list_is_flagged_and_split_suggested():
    sentence = "Seeds of mix 1, 2, and 3 were effective on Y."
    finding = {"sentence": sentence, "triple": {
        "subject": "Seeds of mix 1, 2, AND 3", "predicate": "causes", "object": "Y"}}
    flags = wx.shape_flags(finding, None)
    assert "subject_lists_several" in flags
    assert "value_list:1, 2, 3" in flags
    suggestion = wx.suggest_split(sentence)
    assert suggestion is not None
    assert suggestion["sentences"] == [
        "Seeds of mix 1 were effective on Y.",
        "Seeds of mix 2 were effective on Y.",
        "Seeds of mix 3 were effective on Y.",
    ]


def test_the_extract_prompt_says_a_list_of_values_is_not_a_range():
    from apps.interstitial.engine import warp_prompts
    prompts = warp_prompts.parse()
    assert prompts.version == "warp-mode/10"
    assert "A list of values is not a range" in prompts.stage("extract").system
    assert "unmanipulated covariate" in prompts.stage("fit").system
    assert "{{design}}" in prompts.stage("fit").user


# --- splitting in the service ------------------------------------------------------

def extracted(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    identifier = state["id"]
    state = service.update(identifier, {"version": state["version"], "predicate_group": "causal"})
    service.start(identifier, "convert", {"version": state["version"]})
    state = service.document(identifier)
    service.start(identifier, "extract", {"version": state["version"]})
    return service, identifier, service.document(identifier)


def test_a_split_replaces_one_sentence_with_several_each_reviewed(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    parent = state["findings"][0]
    parts = [parent["sentence"] + " (part one)", parent["sentence"] + " (part two)"]
    state = service.split_finding(identifier, parent["finding_id"],
                                  {"version": state["version"], "sentences": parts},
                                  by="A. Annotator")
    ids = [f["finding_id"] for f in state["findings"]]
    first = ids.index(parent["finding_id"])
    assert ids[first + 1:first + 3] == ["f1a", "f1b"]  # the parts follow their parent
    old = state["findings"][first]
    assert old["review"] == "ignored" and old["split_into"] == ["f1a", "f1b"]
    assert old["revisions"][-1]["action"] == "split"
    assert old["split_suggestion"] is None
    for child, text in zip(state["findings"][first + 1:first + 3], parts):
        assert child["sentence"] == text and child["review"] == "pending"
        assert child["split_from"] == "f1"
        assert child["source_span"] == parent["source_span"]
        assert child["original_sentence"] == parent["original_sentence"]
        assert child["annotation"] is None and "triple" not in child
        assert child["revisions"] == [{**child["revisions"][0], "action": "split",
                                       "agent": "human", "by": "A. Annotator",
                                       "status": "corrected", "before": parent["sentence"],
                                       "after": text, "note": "split from f1"}]
    # The parent is set aside for good: it cannot be verified, edited or split again.
    for edit in ({"review": "verified"}, {"sentence": "Something else."}):
        with pytest.raises(review_service.ServiceError) as refused:
            service.update(identifier, {"version": state["version"],
                                        "findings": [{"finding_id": "f1", **edit}]})
        assert refused.value.status == 409
    with pytest.raises(review_service.ServiceError) as again:
        service.split_finding(identifier, "f1", {"version": state["version"], "sentences": parts})
    assert again.value.status == 409
    # A part can be split in turn.
    state = service.split_finding(identifier, "f1a", {"version": state["version"],
                                                     "sentences": ["One.", "Two."]})
    assert [f["finding_id"] for f in state["findings"]][first + 1:first + 4] == [
        "f1a", "f1aa", "f1ab"]


@pytest.mark.parametrize("sentences, why", [
    (["Only one."], "between 2"),
    ("Not a list.", "between 2"),
    (["Same.", "Same."], "the same"),
    (["One.", ""], "between 2"),
])
def test_a_split_must_make_distinct_sentences(tmp_path, warp_release, sentences, why):
    service, identifier, state = extracted(tmp_path, warp_release)
    with pytest.raises(review_service.ServiceError) as refused:
        service.split_finding(identifier, "f1", {"version": state["version"],
                                                 "sentences": sentences})
    assert refused.value.status == 400 and why in refused.value.message


def test_a_suggested_split_records_its_rule_only_when_taken_unchanged(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    state = service.update(identifier, {"version": state["version"], "findings": [
        {"finding_id": "f1", "sentence": BLOODROOT}, {"finding_id": "f2", "sentence": BLOODROOT}]})
    shown = next(f for f in state["findings"] if f["finding_id"] == "f1")
    suggestion = shown["split_suggestion"]
    assert len(suggestion["sentences"]) == 5
    state = service.split_finding(identifier, "f1", {
        "version": state["version"], "sentences": suggestion["sentences"],
        "suggested": suggestion["rule"]})
    child = next(f for f in state["findings"] if f["finding_id"] == "f1a")
    assert child["revisions"][0]["note"] == "split from f1 as suggested by value-list-split/1"
    edited = ["A reworded part.", *suggestion["sentences"][1:]]
    state = service.split_finding(identifier, "f2", {
        "version": state["version"], "sentences": edited, "suggested": suggestion["rule"]})
    child = next(f for f in state["findings"] if f["finding_id"] == "f2a")
    assert child["revisions"][0]["note"] == "split from f2"
    with pytest.raises(review_service.ServiceError) as unknown:
        service.split_finding(identifier, "f3", {"version": state["version"],
                                                 "sentences": ["A.", "B."], "suggested": "x/1"})
    assert unknown.value.status == 400


def test_the_corpus_records_a_split_as_a_correction_not_a_rejection(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    service.split_finding(identifier, "f1", {"version": state["version"],
                                             "sentences": ["One part.", "Another part."]})
    saved = service.store.read(identifier)
    structure = corpus.load_structure(service.store.directory(identifier), saved)
    parent = next(f for f in saved["findings"] if f["finding_id"] == "f1")
    child = next(f for f in saved["findings"] if f["finding_id"] == "f1a")
    record = corpus.sentence_record(saved, parent, structure)
    assert record["review_status"] == "corrected" and record["split_into"] == ["f1a", "f1b"]
    record = corpus.sentence_record(saved, child, structure)
    assert record["split_from"] == "f1" and record["edited"] is True
    assert record["passage_ids"] == parent["passage_ids"]


# --- the study design record ---------------------------------------------------------

def test_generating_sentences_also_reads_the_study_design(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    design = state["design"]
    assert design["format"] == warp_design.DESIGN_FORMAT and not design["error"]
    assert design["sections_sent"] == [{"index": 1, "heading": "Methods"}]
    assert design["review"] == "pending" and design["facts"]
    assert all(f["checks"]["span_status"] == "exact" for f in design["facts"])
    assert design["prompt_version"] == "warp-mode/10#design"
    assert "Study design:" in state["message"]


def test_the_design_is_edited_and_verified_with_its_history(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    state = service.review_design(identifier, {
        "version": state["version"], "summary": "A fencing experiment on a foredune.",
        "facts": [{"fact_id": "d1", "text": "Ammophila planted in 12 plots."},
                  {"fact_id": "d2", "included": False}],
        "review": "verified"}, by="A. Annotator")
    design = state["design"]
    assert design["review"] == "verified" and design["revision"] == 1
    assert design["facts"][0]["original_text"] != design["facts"][0]["text"]
    assert [r["action"] for r in design["revisions"]] == ["corrected", "verified"]
    assert design["revisions"][0]["by"] == "A. Annotator"
    shown = warp_design.for_fit(service.store.read(identifier))
    assert shown.startswith("Summary: A fencing experiment on a foredune.")
    assert "Ammophila planted in 12 plots." in shown
    assert "Six plots were fenced" not in shown  # left out
    # An edit after verifying makes it pending again, and pending reaches no fit.
    state = service.review_design(identifier, {"version": state["version"], "facts": [
        {"fact_id": "d2", "included": True}]})
    assert state["design"]["review"] == "pending"
    assert warp_design.for_fit(service.store.read(identifier)) == "None verified for this paper."


@pytest.mark.parametrize("body, why", [
    ({"facts": [{"fact_id": "d99", "text": "x"}]}, "Unknown design fact"),
    ({"facts": [{"fact_id": "d1", "text": "  "}]}, "leave it out"),
    ({"facts": [{"fact_id": "d1", "included": "no"}]}, "true or false"),
    ({"summary": 3}, "summary"),
    ({"review": "accepted"}, "Unknown review decision"),
    ({"summary": "", "facts": [{"fact_id": f"d{i}", "included": False} for i in (1, 2, 3)],
      "remove_study": "@study-1", "review": "verified"}, "before verifying"),
])
def test_the_design_refuses_bad_edits(tmp_path, warp_release, body, why):
    service, identifier, state = extracted(tmp_path, warp_release)
    with pytest.raises(review_service.ServiceError) as refused:
        service.review_design(identifier, {"version": state["version"], **body})
    assert refused.value.status == 400 and why in refused.value.message


def test_a_verified_design_is_a_fit_input_and_stales_earlier_fits(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    context = service.context_of(service.store.read(identifier))
    finding = service.store.read(identifier)["findings"][0]
    before = review_state.annotation_inputs(service.store.read(identifier), finding, context)
    assert "design" not in before  # no verified record: the inputs are as they were
    state = service.review_design(identifier, {"version": state["version"], "review": "verified"})
    saved = service.store.read(identifier)
    after = review_state.annotation_inputs(saved, finding, context)
    assert after["design"] == review_state.digest(review_state.verified_design(saved))
    assert review_state.changed_inputs(before, after) == [
        "the verified study design record changed"]


def test_the_design_step_reruns_and_keeps_the_record_it_replaces(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    state = service.review_design(identifier, {"version": state["version"], "review": "verified"})
    service.start(identifier, "design", {"version": state["version"]})
    state = service.document(identifier)
    assert state["design"]["review"] == "pending"
    saved = service.store.read(identifier)
    assert saved["design_history"][-1]["review"] == "verified"


def test_a_design_run_that_fails_is_saved_with_its_reason(tmp_path, warp_release):
    service, identifier, state = extracted(tmp_path, warp_release)
    service.caller_for = lambda profile, step: (_ for _ in ()).throw(RuntimeError("no endpoint"))
    message = service.design_paper(identifier, service.store.directory(identifier),
                                   {"model": "mock"})
    assert message == "Study design not extracted: no endpoint"
    design = service.store.read(identifier)["design"]
    assert design["error"] == "no endpoint" and design["facts"] == []
    with pytest.raises(review_service.ServiceError) as refused:
        service.review_design(identifier, {"version": service.document(identifier)["version"],
                                           "review": "verified"})
    assert refused.value.status == 400


def test_the_design_step_needs_a_converted_text(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    with pytest.raises(review_service.ServiceError) as refused:
        service.start(state["id"], "design", {"version": state["version"]})
    assert refused.value.status == 409


def test_generating_sentences_preserves_verified_study_design(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    identifier = state["id"]
    state = service.update(
        identifier, {"version": state["version"], "predicate_group": "causal"}
    )
    service.start(identifier, "convert", {"version": state["version"]})
    state = service.document(identifier)

    # Complete and verify study details in Stage 2 before generating sentences.
    state = service.review_design(
        identifier,
        {"version": state["version"], "add_study": True},
        by="A. Annotator",
    )
    state = service.review_design(
        identifier,
        {
            "version": state["version"],
            "studies": [
                {
                    "study_id": "@study-1",
                    "label": "Verified Foredune Experiment",
                    "fields": {
                        "study_country": "Canada",
                        "has_comparator": "yes",
                        "has_before_period": "yes",
                        "randomised": "yes",
                    },
                    "review": "verified",
                }
            ],
        },
        by="A. Annotator",
    )
    assert state["design"]["review"] == "verified"
    assert state["design"]["studies"][0]["review"] == "verified"

    # Generate sentences: verified study details must stay intact and not be overwritten.
    called_design = []
    original_design_paper = service.design_paper

    def spy_design_paper(*args, **kwargs):
        called_design.append(args)
        return original_design_paper(*args, **kwargs)

    service.design_paper = spy_design_paper
    service.start(identifier, "extract", {"version": state["version"]})
    after = service.document(identifier)

    assert not called_design
    assert after["findings"]
    assert after["design"]["review"] == "verified"
    assert len(after["design"]["studies"]) == 1
    study = after["design"]["studies"][0]
    assert study["label"] == "Verified Foredune Experiment"
    assert study["review"] == "verified"
    assert study["fields"]["study_country"]["value"] == "Canada"
    assert not service.store.read(identifier).get("design_history")


def test_generating_sentences_retries_failed_study_design(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    identifier = state["id"]
    state = service.update(
        identifier, {"version": state["version"], "predicate_group": "causal"}
    )
    service.start(identifier, "convert", {"version": state["version"]})
    # Simulate a previous failed design extraction.
    with service.store.lock:
        raw = service.store.read(identifier)
        raw["design"] = warp_design.failed("transient timeout")
        service.store.save(raw)
    state = service.document(identifier)

    service.start(identifier, "extract", {"version": state["version"]})
    after = service.document(identifier)
    assert after["design"]["error"] is None
    assert after["design"]["facts"]
