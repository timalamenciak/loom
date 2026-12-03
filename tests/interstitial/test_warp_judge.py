"""A second model as judge, over extraction and over annotation (warp_judge.py).

Mocked replies only. Nothing here measures a judge: the fixtures are chosen so
that the paths worth testing are the ones where a reply is *not* clean - an
invented quotation, a verdict label that contradicts the severities it came
with, a criterion left unjudged, a suggestion that drops a hedge.

The property most of these tests exist to protect is that a judgement decides
nothing: no sentence, review decision, acceptance or fragment is written by
anything in this module.
"""
from __future__ import annotations

import copy
import io
import json
import re
from pathlib import Path

import pytest

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import review_state as rs
from apps.interstitial.engine import warp_judge as wj
from tests.interstitial import warp_fixtures as fx

JUDGE = {"backend": "anthropic", "model": "claude-sonnet-5-5", "label": "Claude Sonnet"}
WORKER = {"backend": "openai", "model": "fixture-model", "base_url": "http://127.0.0.1:9/v1"}


def finding(finding_id="f1", sentence=None, quotation=None, **extra):
    sentence = sentence or fx.CAUSAL
    return {"finding_id": finding_id, "sentence": sentence, "revision": 0, "review": "pending",
            "kind": "result", "topics": ["cause_effect"], "attribution": "authors_data",
            "source_span": {"section": "results", "text": quotation or sentence},
            "checks": {"span_status": "exact", "flags": [], "section": "results"}, **extra}


def paper(*findings):
    return {"format": rs.STATE_FORMAT, "id": "a" * 32, "citation": "Restoring a dune",
            "predicate_group": "causal",
            "extraction": {"predicate_group": "causal", "sentence_type": "Predicate group: causal",
                           "model": copy.deepcopy(WORKER)},
            "findings": [copy.deepcopy(f) for f in findings]}


def reply(verdict="accept", criteria=None, concerns=(), **extra):
    """One extraction judgement, every criterion met unless overridden."""
    overrides = criteria or {}
    return {"verdict": verdict,
            "criteria": [{"criterion": name, "met": overrides.get(name, "yes"), "note": "test"}
                         for name in wj.EXTRACTION_CRITERIA],
            "concerns": [dict(c) for c in concerns], **extra}


def caller_returning(by_finding, calls=None):
    def handler(user):
        if calls is not None:
            calls.append(user)
        import yaml
        items = yaml.safe_load(user[user.index("- finding_id:"):])
        return {"judgements": [{"finding_id": item["finding_id"],
                                **copy.deepcopy(by_finding[item["finding_id"]])}
                               for item in items if item["finding_id"] in by_finding]}

    return support.MockCaller({"judge_extraction": handler})


# --- the prompts are the contract ---------------------------------------------------------

def test_prompt_file_has_both_stages_at_one_version():
    prompts = wj.load_prompts()
    assert prompts.version == wj.JUDGE_VERSION
    assert set(prompts.stages) == set(wj.STAGES.values())
    for stage in prompts.stages.values():
        assert "{{criteria}}" in stage.system
        assert stage.stage_version == f"{wj.JUDGE_VERSION}#{stage.name}"


@pytest.mark.parametrize("stage,criteria", [("extraction", wj.EXTRACTION_CRITERIA),
                                            ("annotation", wj.ANNOTATION_CRITERIA)])
def test_schema_enums_match_the_criteria_in_code(stage, criteria):
    """The prompt file repeats the criterion names; a drift makes the judge's
    own replies undroppable in one place and unparseable in the other."""
    schema = json.dumps(wj.load_prompts().stage(wj.STAGES[stage]).schema)
    enums = re.findall(r'"criterion": \{"enum": \[([^\]]+)\]', schema)
    assert enums, "the output schema does not constrain the criterion names"
    for found in enums:
        assert set(json.loads("[" + found + "]")) == set(criteria)


def test_the_judge_module_cannot_reach_the_pipeline_or_the_app():
    """The structural half of "a judgement decides nothing": there is no import
    through which this module could accept, re-fit or assemble anything."""
    import ast
    tree = ast.parse(Path(wj.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            # `from apps.interstitial.engine import warp_pipeline` names the
            # module as an alias, so both halves count.
            imported.add(node.module.rsplit(".", 1)[-1])
            imported |= {alias.name for alias in node.names}
    assert not imported & {"warp_pipeline", "web_app", "web_pipeline", "warp_assemble",
                           "warp_validate"}


def test_the_annotation_judge_is_shown_no_digest_and_asked_for_no_records():
    """A judge that writes records is a second fitter, not a check on the first."""
    stage = wj.load_prompts().stage("judge_annotation")
    assert "{{digest}}" not in stage.user and "DIGEST" not in stage.user
    assert set(stage.schema["properties"]) <= {"verdict", "summary", "fit_grade", "criteria",
                                               "concerns"}


# --- the verdict this code computes -------------------------------------------------------

@pytest.mark.parametrize("concerns,criteria,expected", [
    ([], [], "accept"),
    ([{"severity": "note"}], [], "accept"),
    ([{"severity": "concern"}], [], "revise"),
    ([{"severity": "note"}, {"severity": "blocking"}], [], "reject"),
    ([{"severity": "concern"}, {"severity": "blocking"}], [], "reject"),
    ([], [{"met": "no"}], "revise"),
    ([], [{"met": "unclear"}], "accept"),
])
def test_computed_verdict_reads_the_severities_not_the_label(concerns, criteria, expected):
    assert wj.computed_verdict(concerns, criteria) == expected


def test_a_label_that_contradicts_its_severities_is_recorded_not_resolved():
    payload = reply(verdict="accept", criteria={"supported": "no"},
                    concerns=[{"criterion": "supported", "severity": "blocking",
                               "note": "unsupported", "quotation": "increased mean dune height"}])
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    record = wj.envelope("extraction", payload, checked, judge_model=JUDGE, judged_model=WORKER)
    assert record["model_verdict"] == "accept"
    assert record["verdict"] == "reject"
    assert record["checks"]["verdict_disagreement"] == {
        "model": "accept", "computed": "reject",
        "note": record["checks"]["verdict_disagreement"]["note"]}


def test_agreeing_verdicts_record_no_disagreement():
    payload = reply(verdict="accept")
    record = wj.envelope("extraction", payload, wj.check("extraction", payload, [fx.CAUSAL]))
    assert record["verdict"] == record["model_verdict"] == "accept"
    assert "verdict_disagreement" not in record["checks"]


# --- the checks on a reply ----------------------------------------------------------------

def test_an_unknown_criterion_is_dropped_and_named():
    payload = reply()
    payload["criteria"].append({"criterion": "writing_quality", "met": "no"})
    payload["concerns"].append({"criterion": "vibes", "severity": "blocking", "note": "no"})
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert [e["criterion"] for e in checked["criteria"]] == list(wj.EXTRACTION_CRITERIA)
    assert checked["concerns"] == []
    assert "unknown_criterion:writing_quality" in checked["problems"]
    assert "unknown_criterion:vibes" in checked["problems"]
    # The dropped concern cannot be allowed to change the verdict either.
    assert checked["verdict"] == "accept"


def test_a_criterion_left_unjudged_or_judged_twice_is_named():
    payload = reply()
    dropped = payload["criteria"].pop()["criterion"]
    payload["criteria"].append(dict(payload["criteria"][0]))
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert f"criterion_not_judged:{dropped}" in checked["problems"]
    assert f"criterion_judged_twice:{payload['criteria'][0]['criterion']}" in checked["problems"]


def test_an_unknown_assessment_or_severity_is_normalized_and_named():
    payload = reply(concerns=[{"criterion": "atomic", "severity": "catastrophic", "note": "x"}])
    payload["criteria"][0]["met"] = "probably"
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert checked["criteria"][0]["met"] == "unclear"
    assert checked["concerns"][0]["severity"] == "note"
    assert f"unknown_assessment:{payload['criteria'][0]['criterion']}" in checked["problems"]
    assert "unknown_severity:atomic" in checked["problems"]


def test_a_quotation_is_looked_for_in_what_the_judge_was_shown():
    shown = [fx.CAUSAL, "We planted Ammophila breviligulata in twelve plots"]
    payload = reply(concerns=[
        {"criterion": "supported", "severity": "concern", "note": "in the sentence",
         "quotation": "mean dune height"},
        {"criterion": "complete", "severity": "concern", "note": "in the passage",
         "quotation": "in twelve plots"},
        {"criterion": "atomic", "severity": "concern", "note": "nowhere",
         "quotation": "the authors measured biomass"}])
    checked = wj.check("extraction", payload, shown)
    assert [c["found"] for c in checked["concerns"]] == [True, True, False]
    assert checked["problems"] == ["quotation_not_found:atomic"]


def test_a_quotation_matches_through_the_tools_own_normalization():
    payload = reply(concerns=[{"criterion": "supported", "severity": "note", "note": "x",
                               "quotation": "MEAN   dune  height"}])
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert checked["concerns"][0]["found"] is True


def test_a_concern_with_no_quotation_is_kept_without_a_found_flag():
    payload = reply(concerns=[{"criterion": "supported", "severity": "concern",
                               "note": "I cannot quote this"}])
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert "found" not in checked["concerns"][0]
    assert checked["problems"] == []
    assert checked["verdict"] == "revise"


def test_an_unmet_criterion_with_no_concern_is_named():
    payload = reply(criteria={"hedging": "no"})
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert "unmet_without_concern:hedging" in checked["problems"]
    assert checked["verdict"] == "revise"


def test_unclear_criteria_are_listed_and_change_no_verdict():
    payload = reply(criteria={"group_match": "unclear", "complete": "unclear"})
    checked = wj.check("extraction", payload, [fx.CAUSAL])
    assert sorted(checked["unclear"]) == ["complete", "group_match"]
    assert checked["verdict"] == "accept"


# --- a suggested rewording meets the extraction's own checks -------------------------------

def test_a_suggestion_that_drops_a_hedge_or_adds_certainty_says_so():
    span = "Fencing may reduce browsing of the culms."
    assert wj.check_suggestion("Fencing reduces browsing of the culms.", "x", span) == \
        ["suggestion_drops_hedge:may"]
    assert wj.check_suggestion("Fencing clearly may reduce browsing.", "x", span) == \
        ["suggestion_adds_certainty:clearly"]


def test_a_suggestion_identical_to_the_sentence_says_so():
    assert wj.check_suggestion(fx.CAUSAL, fx.CAUSAL, fx.CAUSAL) == ["suggestion_is_unchanged"]
    assert wj.check_suggestion("", fx.CAUSAL, fx.CAUSAL) == []


def test_a_suggestion_is_stored_as_a_suggestion_and_never_applied():
    one = finding()
    state = paper(one)
    payload = reply(verdict="revise", criteria={"atomic": "no"},
                    concerns=[{"criterion": "atomic", "severity": "concern", "note": "two claims"}],
                    suggested_sentence="Planting Ammophila breviligulata increased mean dune height.")
    wj.run(caller_returning({"f1": payload}), state, judge_model=JUDGE)
    judged = state["findings"][0]
    assert judged["sentence"] == fx.CAUSAL, "the judge must not rewrite the sentence"
    assert judged["review"] == "pending", "the judge must not review the sentence"
    assert judged["revision"] == 0
    assert judged["judgement"]["suggested_sentence"].endswith("mean dune height.")


# --- who judged whom ----------------------------------------------------------------------

def test_the_same_model_at_the_same_endpoint_is_a_self_judgement():
    assert wj.self_judged(WORKER, dict(WORKER)) is True
    assert wj.self_judged({**WORKER, "temperature": 0.7}, WORKER) is True, \
        "a different temperature is the same model answering"
    assert wj.self_judged(JUDGE, WORKER) is False
    assert wj.self_judged({**WORKER, "base_url": "http://elsewhere/v1"}, WORKER) is False


def test_an_unrecorded_model_is_not_claimed_as_a_match():
    assert wj.self_judged(WORKER, None) is False
    assert wj.self_judged(WORKER, {}) is False
    assert "did not do this work" in wj.self_judged_note(JUDGE, WORKER)
    assert "same model" in wj.self_judged_note(WORKER, WORKER)


def test_a_self_judgement_is_marked_on_the_record_and_in_the_report():
    state = paper(finding())
    report = wj.run(caller_returning({"f1": reply()}), state, judge_model=copy.deepcopy(WORKER))
    assert report["self_judged"] is True
    assert state["findings"][0]["judgement"]["self_judged"] is True
    assert "self-assessment" in wj.summary_line(report)


def test_the_judge_is_told_which_model_did_the_work():
    calls = []
    wj.run(caller_returning({"f1": reply()}, calls), paper(finding()), judge_model=JUDGE)
    assert "fixture-model" in calls[0]
    assert "You did not do this work." in calls[0]


# --- the run ------------------------------------------------------------------------------

def test_a_run_judges_every_sentence_and_counts_what_it_found():
    state = paper(finding("f1"), finding("f2", sentence=fx.GUIDANCE),
                  finding("f3", sentence=fx.NULL))
    report = wj.run(fx.mock_caller(), state, judge_model=JUDGE)
    assert report["findings"] == report["judged"] == 3
    assert report["by_verdict"] == {"accept": 1, "revise": 1, "reject": 1}
    assert report["blocking"] == 1 and report["suggestions"] == 1
    assert report["problems"] == {"quotation_not_found": 1}
    assert report["by_criterion"]["supported"] == {"yes": 2, "no": 1, "unclear": 0}
    assert [f["judgement"]["verdict"] for f in state["findings"]] == ["accept", "revise", "reject"]


def test_the_exact_prompt_is_recorded_with_every_judgement():
    state = paper(finding())
    wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE)
    prompt = state["findings"][0]["judgement"]["prompt"]
    assert prompt["id"] == f"{wj.JUDGE_VERSION}#judge_extraction"
    assert prompt["version"] == wj.JUDGE_VERSION
    assert set(wj.EXTRACTION_CRITERIA) <= set(re.findall(r"- (\w+):", prompt["variables"]["criteria"]))
    assert prompt["rendered_sha256"] and prompt["system_sha256"] and prompt["user_sha256"]


def test_a_failed_call_is_recorded_on_its_own_findings_and_nothing_else_is_lost():
    def explode(user):
        raise RuntimeError("the judge endpoint timed out")

    state = paper(finding("f1"), finding("f2", sentence=fx.GUIDANCE))
    report = wj.run(support.MockCaller({"judge_extraction": explode}), state, judge_model=JUDGE,
                    chunk=1)
    assert report["failed"] == 2 and report["judged"] == 0
    for one in state["findings"]:
        assert one["judgement"]["error"] == "the judge endpoint timed out"
        assert one["judgement"]["verdict"] is None
        assert wj.staleness(one)["status"] == "failed"
        assert wj.needs_judgement(one) is True


def test_a_reply_that_skips_a_finding_fails_only_that_finding():
    state = paper(finding("f1"), finding("f2", sentence=fx.GUIDANCE))
    report = wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE, chunk=5)
    assert (report["judged"], report["failed"]) == (1, 1)
    assert state["findings"][0]["judgement"]["verdict"] == "accept"
    assert "no assessment" in state["findings"][1]["judgement"]["error"]


def test_chunking_sends_every_finding_exactly_once():
    calls = []
    state = paper(*[finding(f"f{n}") for n in range(1, 8)])
    wj.run(caller_returning({f"f{n}": reply() for n in range(1, 8)}, calls), state,
           judge_model=JUDGE, chunk=3)
    assert len(calls) == 3
    sent = [f"f{n}" for n in range(1, 8)]
    assert sorted(re.findall(r"finding_id: (f\d+)", "".join(calls))) == sorted(sent)


def test_an_ignored_or_empty_sentence_is_not_worth_a_call():
    calls = []
    state = paper(finding("f1", review="ignored"), finding("f2", sentence="   "))
    report = wj.run(caller_returning({}, calls), state, judge_model=JUDGE)
    assert report["findings"] == 0 and calls == []
    assert "judgement" not in state["findings"][0]


def test_a_second_run_keeps_the_first_runs_reply_as_a_draft():
    state = paper(finding())
    wj.run(caller_returning({"f1": reply(verdict="accept")}), state, judge_model=JUDGE)
    wj.run(caller_returning({"f1": reply(verdict="revise", criteria={"atomic": "no"},
                                         concerns=[{"criterion": "atomic", "severity": "concern",
                                                    "note": "two claims"}])}),
           state, judge_model=JUDGE, refresh=True)
    judged = state["findings"][0]["judgement"]
    assert judged["verdict"] == "revise"
    assert len(judged["drafts"]) == 2
    assert judged["drafts"][0]["reply"]["verdict"] == "accept"


def test_only_the_named_findings_are_judged():
    state = paper(finding("f1"), finding("f2", sentence=fx.GUIDANCE))
    wj.run(fx.mock_caller(), state, findings=["f2"], judge_model=JUDGE)
    assert "judgement" not in state["findings"][0]
    assert state["findings"][1]["judgement"]["verdict"] == "revise"


def test_a_paper_without_a_predicate_group_says_so_rather_than_guessing():
    calls = []
    state = paper(finding())
    state.pop("predicate_group")
    state["extraction"].pop("predicate_group")
    wj.run(caller_returning({"f1": reply()}, calls), state, judge_model=JUDGE)
    assert "not specified" in calls[0]
    assert "Judge group_match as unclear" in calls[0]


# --- staleness ----------------------------------------------------------------------------

def test_editing_the_sentence_makes_its_judgement_stale():
    state = paper(finding())
    wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE)
    one = state["findings"][0]
    assert wj.staleness(one)["status"] == "accept" and wj.needs_judgement(one) is False
    one["sentence"] = "Planting Ammophila breviligulata increased dune height."
    one["revision"] = 1
    status = wj.staleness(one)
    assert status["status"] == "stale" and len(status["reasons"]) == 2
    assert wj.needs_judgement(one) is True


def test_changing_the_judge_does_not_make_an_existing_judgement_stale():
    """A second judge is a second opinion worth asking for, not a reason to
    call the first one out of date."""
    state = paper(finding())
    wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE)
    assert wj.needs_judgement(state["findings"][0]) is False


def test_the_judge_model_is_not_an_input_a_fit_depends_on():
    state = paper(finding())
    context = rs.AnnotationContext(model=WORKER)
    before = rs.annotation_inputs(state, state["findings"][0], context)
    state["models"] = {"judge": "some-other-model"}
    after = rs.annotation_inputs(state, state["findings"][0], context)
    assert before == after
    assert "judge" not in json.dumps(before)


def test_a_person_can_accept_or_set_aside_a_judgement():
    state = paper(finding())
    wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE)
    one = state["findings"][0]
    wj.review(one, by="A. Reviewer", decision="accepted")
    assert wj.staleness(one)["status"] == "accepted"
    wj.review(one, by="A. Reviewer", decision="rejected")
    assert wj.staleness(one)["status"] == "rejected"
    wj.review(one, by="A. Reviewer", decision="pending")
    assert wj.staleness(one)["status"] == "accept"
    with pytest.raises(ValueError):
        wj.review(one, by="A. Reviewer", decision="shrug")


def test_accepting_a_judgement_does_not_verify_the_sentence():
    state = paper(finding())
    wj.run(caller_returning({"f1": reply()}), state, judge_model=JUDGE)
    one = state["findings"][0]
    wj.review(one, by="A. Reviewer", decision="accepted")
    assert one["review"] == "pending"
    assert one["sentence"] == fx.CAUSAL


# --- annotation judging --------------------------------------------------------------------

def annotated(fit="lossy", readback="Planting Ammophila breviligulata increases dune height."):
    one = finding()
    envelope = rs.upgrade_envelope({
        "format": rs.ANNOTATION_FORMAT, "model": copy.deepcopy(WORKER),
        "fragment": {"finding_id": "f1", "fit": fit,
                     "routing": {"status": "routed", "groups": ["causal"]},
                     "records": {"causal_statements": [{"id": "@s1", "predicate": "causes"}]},
                     "residue": [{"text": "the interval", "placed_in": "dropped", "label": "ci"}]}})
    envelope["fragment_hash"] = rs.digest(envelope["fragment"])
    envelope["rendering"] = {"statements": {"@s1": readback},
                             "fragment_hash": envelope["fragment_hash"]}
    envelope["validation"] = {"open_items": ["terminology: dune height has no node definition"],
                              "fragment_hash": envelope["fragment_hash"]}
    one["annotation"] = envelope
    one["review"] = "verified"
    return one


def annotation_caller(payload, calls=None):
    def handler(user):
        if calls is not None:
            calls.append(user)
        return copy.deepcopy(payload)

    return support.MockCaller({"judge_annotation": handler})


def annotation_reply(verdict="accept", criteria=None, concerns=(), **extra):
    overrides = criteria or {}
    return {"verdict": verdict,
            "criteria": [{"criterion": name, "met": overrides.get(name, "yes"), "note": "test"}
                         for name in wj.ANNOTATION_CRITERIA],
            "concerns": [dict(c) for c in concerns], **extra}


def test_an_annotation_judgement_is_stored_against_the_fragment_it_judged():
    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    report = wj.run_annotations(annotation_caller(annotation_reply(fit_grade="agrees")), state,
                               judge_model=JUDGE)
    assert report["judged"] == 1 and report["by_verdict"]["accept"] == 1
    judged = one["annotation"]["judgement"]
    assert judged["stage"] == "annotation"
    assert judged["fragment_hash"] == one["annotation"]["fragment_hash"]
    assert judged["fit_grade_given"] == "lossy" and judged["fit_grade"] == "agrees"
    assert wj.annotation_applies(one["annotation"]) is True


def test_correcting_the_fit_leaves_its_judgement_in_place_and_not_applying():
    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    wj.run_annotations(annotation_caller(annotation_reply()), state, judge_model=JUDGE)
    rs.apply_manual_edit(one["annotation"], {**one["annotation"]["fragment"], "fit": "full"},
                         by="A. Reviewer")
    assert one["annotation"]["judgement"] is not None
    assert wj.annotation_applies(one["annotation"]) is False
    report = wj.run_annotations(annotation_caller(annotation_reply()), state, judge_model=JUDGE)
    assert report["annotations"] == 1, "a corrected fit is worth judging again"


def test_an_applying_judgement_is_not_judged_again_without_refresh():
    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    wj.run_annotations(annotation_caller(annotation_reply()), state, judge_model=JUDGE)
    again = wj.run_annotations(annotation_caller(annotation_reply()), state, judge_model=JUDGE)
    assert again["annotations"] == 0
    forced = wj.run_annotations(annotation_caller(annotation_reply()), state, judge_model=JUDGE,
                                refresh=True)
    assert forced["judged"] == 1


def test_a_failed_or_missing_annotation_is_not_judged():
    missing = finding("f1")
    failed = finding("f2", sentence=fx.GUIDANCE)
    failed["annotation"] = {"format": rs.ANNOTATION_FORMAT, "error": "the fit failed",
                            "fragment": None}
    state = paper(missing, failed)
    calls = []
    report = wj.run_annotations(annotation_caller(annotation_reply(), calls), state,
                                judge_model=JUDGE)
    assert report["annotations"] == 0 and calls == []


def test_the_annotation_judge_sees_the_sentence_the_records_and_the_readback():
    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    calls = []
    wj.run_annotations(annotation_caller(annotation_reply(), calls), state, judge_model=JUDGE)
    sent = calls[0]
    assert fx.CAUSAL in sent
    assert "causal_statements" in sent and "the interval" in sent
    assert "increases dune height" in sent
    assert "dune height has no node definition" in sent
    assert "Fitted by: fixture-model" in sent


def test_a_disputed_fit_grade_is_counted():
    one = annotated(fit="full")
    state = paper(one)
    state["findings"][0] = one
    report = wj.run_annotations(
        annotation_caller(annotation_reply(
            verdict="revise", criteria={"residue_honest": "no"}, fit_grade="lossy",
            concerns=[{"criterion": "residue_honest", "severity": "concern",
                       "note": "the interval was dropped, not reported"}])),
        state, judge_model=JUDGE)
    assert report["fit_grade_disputed"] == 1
    assert report["by_verdict"]["revise"] == 1
    assert one["annotation"]["judgement"]["fit_grade"] == "lossy"


def test_judging_an_annotation_changes_neither_the_fit_nor_its_acceptance():
    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    before = copy.deepcopy(one["annotation"]["fragment"])
    wj.run_annotations(
        annotation_caller(annotation_reply(
            verdict="reject", criteria={"no_overclaim": "no"},
            concerns=[{"criterion": "no_overclaim", "severity": "blocking",
                       "note": "a direction the sentence does not state"}])),
        state, judge_model=JUDGE)
    assert one["annotation"]["fragment"] == before
    assert one["annotation"]["review"] is None
    assert one["annotation"]["validation"]["open_items"] == [
        "terminology: dune height has no node definition"]


def test_a_failed_annotation_call_becomes_a_judgement_carrying_the_error():
    def explode(user):
        raise RuntimeError("the judge endpoint timed out")

    one = annotated()
    state = paper(one)
    state["findings"][0] = one
    report = wj.run_annotations(support.MockCaller({"judge_annotation": explode}), state,
                                judge_model=JUDGE)
    assert report["failed"] == 1 and report["judged"] == 0
    assert one["annotation"]["judgement"]["error"] == "the judge endpoint timed out"
    assert one["annotation"]["fragment"] is not None


def test_a_readback_failure_is_described_rather_than_hidden():
    one = annotated()
    one["annotation"]["rendering"] = {"error": "the renderer exited 1",
                                      "fragment_hash": one["annotation"]["fragment_hash"]}
    assert "could not render" in wj.readback_of(one["annotation"])
    one["annotation"]["rendering"] = {"statements": {},
                                      "fragment_hash": one["annotation"]["fragment_hash"]}
    assert "no readback" in wj.readback_of(one["annotation"])


# --- the one-line summary -----------------------------------------------------------------

def test_the_summary_line_says_what_happened():
    state = paper(finding("f1"), finding("f2", sentence=fx.NULL))
    line = wj.summary_line(wj.run(fx.mock_caller(), state, judge_model=JUDGE))
    assert "Judged 2 sentences with Claude Sonnet" in line
    assert "1 accept" in line and "1 reject" in line
    assert "blocking concern" in line and "problem(s) with the judge's own reply" in line
    assert wj.summary_line({"stage": "extraction", "judged": 0, "failed": 0}).startswith(
        "Judgements are current")
    assert wj.summary_line({"error": "no judge"}) == "No judgement: no judge"


# --- the command line ----------------------------------------------------------------------

def test_the_cli_judges_a_mocked_paper(tmp_path, warp_release, monkeypatch, capsys):
    from apps.interstitial.engine.research import warp_cli
    directory = tmp_path / "paper"
    directory.mkdir()
    state = paper(annotated(), finding("f2", sentence=fx.GUIDANCE))
    state["schema"] = {"kind": "warp", "dependency": {"commit": warp_release.commit}}
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    assert warp_cli.main(["judge", str(directory), "--mock"]) == 0
    saved = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    assert saved["extraction_judgement"]["judged"] == 2
    assert saved["annotation_judgement"]["judged"] == 1
    assert [f["judgement"]["verdict"] for f in saved["findings"]] == ["accept", "accept"]
    assert saved["findings"][0]["annotation"]["judgement"]["verdict"] == "accept"
    out = capsys.readouterr().out
    assert "Judged 2 sentences" in out and "Judged 1 annotation" in out


def test_the_cli_refuses_to_judge_with_no_judge_named(tmp_path, warp_release):
    from apps.interstitial.engine.research import warp_cli
    directory = tmp_path / "paper"
    directory.mkdir()
    state = paper(finding())
    state["schema"] = {"kind": "warp", "dependency": {"commit": warp_release.commit}}
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML, encoding="utf-8")
    with pytest.raises(SystemExit, match="Name a judge"):
        warp_cli.main(["judge", str(directory), "--models", str(models)])


def test_judge_model_none_turns_judging_off(tmp_path):
    from apps.interstitial.engine.research import warp_cli
    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML.replace("judge: none", "judge: fixture"), encoding="utf-8")
    args = warp_cli.parse_args(["fit", "paper", "--models", str(models)])
    assert wj.model_name(warp_cli.load_judge_profile(args)) == "Fixture model (no calls)"
    args = warp_cli.parse_args(["fit", "paper", "--models", str(models), "--judge-model", "none"])
    assert warp_cli.load_judge_profile(args) is None
    args = warp_cli.parse_args(["fit", "paper", "--models", str(models),
                                "--judge-model", "not-a-model"])
    with pytest.raises(SystemExit, match="must name a profile"):
        warp_cli.load_judge_profile(args)


# --- the web interface ----------------------------------------------------------------------

def models_yaml(judge):
    return fx.MODELS_YAML.replace("judge: none", f"judge: {judge}")


class Client:
    def __init__(self, app):
        self.app = app
        self.http = app.test_client()
        page = self.http.get("/").get_data(as_text=True)
        self.headers = {"X-CSRF-Token": re.search('name="csrf-token" content="([^"]+)"', page)[1]}

    def wait(self):
        self.app.extensions["review_executor"].submit(lambda: None).result(timeout=300)

    def get(self, identifier):
        return self.http.get(f"/api/documents/{identifier}").get_json()

    def post(self, path, body, status=None):
        response = self.http.post(path, headers=self.headers, json=body)
        if status is not None:
            assert response.status_code == status, response.get_json()
        return response

    def patch(self, identifier, body, status=200):
        response = self.http.patch(f"/api/documents/{identifier}", headers=self.headers, json=body)
        assert response.status_code == status, response.get_json()
        return response.get_json()


def web_client(tmp_path, judge="other", **overrides):
    models = tmp_path / "models.yaml"
    models.write_text(models_yaml(judge), encoding="utf-8")
    calls = []
    client = Client(fx.make_app(tmp_path, models_path=models, calls=calls, **overrides))
    client.calls = calls
    return client


def extracted(client):
    state = client.http.post("/api/documents", headers=client.headers,
                             data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    client.wait()
    state = client.get(state["id"])
    state = client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"})
    client.post(f"/api/documents/{state['id']}/convert", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    client.post(f"/api/documents/{state['id']}/extract", {"version": state["version"]}, 202)
    client.wait()
    return client.get(state["id"])


@pytest.fixture()
def judging(tmp_path, warp_release):
    return web_client(tmp_path)


@pytest.fixture()
def unjudging(tmp_path, warp_release):
    return web_client(tmp_path, judge="none")


def test_the_extract_job_judges_when_a_judge_is_configured(judging):
    state = extracted(judging)
    assert "judge_extraction" in judging.calls
    assert state["models"]["judge"] == "other"
    assert state["extraction_judgement"]["judged"] == len(state["findings"])
    assert all(f["judgement"]["verdict"] in wj.VERDICTS for f in state["findings"])
    assert "Judged" in state["message"]


def test_the_extract_job_judges_nothing_when_the_judge_is_none(unjudging):
    state = extracted(unjudging)
    assert "judge_extraction" not in unjudging.calls
    assert "extraction_judgement" not in state
    assert all("judgement" not in f for f in state["findings"])
    assert "not judged" in state["message"]


def test_the_annotate_job_judges_the_fits_it_made(judging):
    state = extracted(judging)
    state = judging.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": f["finding_id"], "review": "verified"} for f in state["findings"]]})
    judging.post(f"/api/documents/{state['id']}/annotate", {"version": state["version"]}, 202)
    judging.wait()
    state = judging.get(state["id"])
    assert "judge_annotation" in judging.calls
    assert state["annotation_judgement"]["judged"] == len(state["findings"])
    for one in state["findings"]:
        judged = one["annotation"]["judgement"]
        assert judged["fragment_hash"] == one["annotation"]["fragment_hash"]
        assert judged["verdict"] in wj.VERDICTS
        # The verdict decides nothing: acceptance is still nobody's but a person's.
        assert one["annotation"]["review"] is None


def test_the_judge_step_runs_on_work_that_already_exists(judging):
    state = extracted(judging)
    judging.calls.clear()
    judging.post(f"/api/documents/{state['id']}/judge", {"version": state["version"]}, 202)
    judging.wait()
    state = judging.get(state["id"])
    assert "judge_extraction" in judging.calls
    assert state["extraction_judgement"]["judged"] == len(state["findings"])
    assert state["annotation_judgement"]["annotations"] == 0


def test_the_judge_step_needs_sentences_and_a_judge(judging, unjudging):
    fresh = judging.http.post("/api/documents", headers=judging.headers,
                              data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    judging.wait()
    fresh = judging.get(fresh["id"])
    judging.post(f"/api/documents/{fresh['id']}/judge", {"version": fresh["version"]}, 400)
    state = extracted(unjudging)
    unjudging.post(f"/api/documents/{state['id']}/judge", {"version": state["version"]}, 400)


def test_the_judge_can_be_switched_off_and_on_but_not_misnamed(judging):
    state = extracted(judging)
    state = judging.patch(state["id"], {"version": state["version"], "models": {"judge": "none"}})
    assert state["models"]["judge"] == "none"
    judging.post(f"/api/documents/{state['id']}/judge", {"version": state["version"]}, 400)
    state = judging.patch(state["id"], {"version": state["version"], "models": {"judge": "fixture"}})
    assert state["models"]["judge"] == "fixture"
    judging.patch(state["id"], {"version": state["version"], "models": {"judge": "nope"}}, status=400)
    # Extraction and annotation have no work to do without a model, so only the
    # judge may be `none`.
    judging.patch(state["id"], {"version": state["version"], "models": {"extract": "none"}},
                  status=400)


def test_a_person_can_accept_a_judgement_through_the_api(judging):
    state = extracted(judging)
    one = state["findings"][0]["finding_id"]
    path = f"/api/documents/{state['id']}/findings/{one}/judgement/review"
    state = judging.post(path, {"version": state["version"], "decision": "accepted"},
                         200).get_json()
    judged = next(f for f in state["findings"] if f["finding_id"] == one)
    assert judged["judgement"]["review"]["decision"] == "accepted"
    assert judged["review"] == "pending", "accepting a judgement does not verify the sentence"
    judging.post(path, {"version": state["version"], "decision": "shrug"}, 400)


def test_a_judgement_of_an_edited_sentence_cannot_be_accepted(judging):
    state = extracted(judging)
    one = state["findings"][0]["finding_id"]
    state = judging.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": one, "sentence": "A different sentence entirely."}]})
    judging.post(f"/api/documents/{state['id']}/findings/{one}/judgement/review",
                 {"version": state["version"], "decision": "accepted"}, 409)


def test_the_review_bundle_carries_the_judgements(judging):
    """The bundle is what explains an export, and "the judge said reject and the
    reviewer verified it anyway" is part of that explanation."""
    import yaml as pyyaml

    from apps.interstitial.engine import warp_export
    state = extracted(judging)
    response = judging.http.get(f"/api/documents/{state['id']}/download")
    bundle = pyyaml.safe_load(response.get_data())
    assert bundle["format"] == warp_export.BUNDLE_FORMAT
    assert bundle["judgement_runs"]["extraction"]["judged"] == len(state["findings"])
    assert bundle["judgement_runs"]["annotation"] is None
    for one in bundle["findings"]:
        assert one["judgement"]["verdict"] in wj.VERDICTS
        assert one["judgement"]["format"] == wj.JUDGEMENT_FORMAT


def test_the_config_says_which_judge_the_server_would_use(judging):
    config = judging.http.get("/api/config").get_json()
    assert config["judge"]["default"] == "other" and config["judge"]["off"] == "none"
    assert config["judge"]["prompt_version"] == wj.JUDGE_VERSION
    assert set(config["judge"]["extraction_criteria"]) == set(wj.EXTRACTION_CRITERIA)
    assert set(config["judge"]["annotation_criteria"]) == set(wj.ANNOTATION_CRITERIA)


def test_a_judge_default_that_names_nothing_stops_the_server(tmp_path):
    from tests.interstitial.harness import load_models
    models = tmp_path / "models.yaml"
    models.write_text(models_yaml("not-a-model"), encoding="utf-8")
    with pytest.raises(ValueError, match="defaults.judge"):
        load_models(models)
    models.write_text(fx.MODELS_YAML.replace(", judge: none", ""), encoding="utf-8")
    assert load_models(models)["defaults"]["judge"] == "none", \
        "a models file written before judging existed stays valid"
