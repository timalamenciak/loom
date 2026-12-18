"""A second model as judge, over extraction and over annotation.

Two stages, both in `warp_judge_prompts.md`, both reached with their own model
profile so the judge need not be - and by default is not - the model that did
the work:

    judge_extraction   a handful of findings of one paper -> a verdict each
    judge_annotation   one fitted annotation              -> one verdict

What a judgement is, and is not. It is evidence a reviewer reads: a verdict, an
assessment per criterion, concerns with verbatim evidence, and (on extraction)
a reworded sentence offered as a suggestion. It is never a decision. Nothing in
the pipeline accepts, rejects, edits, re-runs or discards anything because of a
judgement; `warp_judge` imports neither `warp_pipeline` nor `web_app`, and no
function here writes a sentence, a review decision or a fragment.

The model's own verdict label is kept as `model_verdict`, and `verdict` is the
one this code computes from the severities it gave (`computed_verdict`). The
two disagree often enough to be worth seeing: a judge that lists a blocking
concern and then labels the item "accept" has told you two things, and the
record keeps both rather than resolving them.

Three deterministic checks run on every reply, in the same spirit as the
alignment checks (`corpus_align.py`): a criterion name the prompt does not
define is dropped and named; a quotation given as evidence is looked for
verbatim in the texts the judge was actually shown, and recorded as unfound
when it is not there; and a suggested sentence is run through the extraction's
own hedging and certainty lists, so a suggestion that drops a hedge or adds a
certainty word says so.

Self-judging is recorded, never refused: when the judge profile and the profile
that did the work name the same model at the same endpoint, `self_judged` is
true on the judgement and in the run record, and the judge is told so in its
prompt. A self-judgement is weaker evidence than an independent one; the tool's
job is to say which one you have.

Staleness. An extraction judgement is keyed to the wording it judged
(`finding_revision`, `sentence_sha256`), exactly as an alignment is, so editing
a sentence makes its judgement stale instead of silently describing a sentence
that no longer exists. An annotation judgement is stored through
`review_state.record_result`, so it carries the `fragment_hash` it was made
from and stops applying the moment a reviewer corrects the fit. The judge model
is deliberately *not* part of `review_state.annotation_inputs`: changing it
must not make an annotation stale, because the judgement is about the fit, not
an input to it.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import yaml

from apps.interstitial.engine import corpus, corpus_text
from apps.interstitial.engine import model_support as support

# The extraction's own word lists, so a hedge is a hedge in both places and a
# reviewer does not meet two of them.
from apps.interstitial.engine.extract_findings import CERTAINTY_WORDS
from apps.interstitial.engine.warp_extract import HEDGES

JUDGE_VERSION = "warp-judge/1"
JUDGEMENT_FORMAT = "warp-judgement/1"
DEFAULT_PROMPTS = Path(__file__).resolve().parent / "warp_judge_prompts.md"

# How many findings go into one extraction-judging call. Smaller than the
# alignment chunk: a judgement carries eight criteria and its concerns, so the
# reply is several times the size of an alignment's.
CHUNK = 4

VERDICTS = ("accept", "revise", "reject")
SEVERITIES = ("blocking", "concern", "note")
MET = ("yes", "no", "unclear")
FIT_GRADES = ("agrees", "full", "lossy", "none")

# The criteria, filled into the system prompts so the prompt and this code
# cannot drift apart. The `criterion` enums in warp_judge_prompts.md repeat
# these names; test_warp_judge.py fails if the two stop matching.
EXTRACTION_CRITERIA: dict[str, str] = {
    "supported": "Every part of the sentence's claim is present in the quoted passage. "
                 "Nothing has been added, strengthened, reversed or generalized.",
    "atomic": "The sentence asserts one single claim of the selected predicate group "
              "(one subject, one relationship, one object, one condition level), not "
              "several treatments, mixes, taxa, outcomes, clauses, or values bundled "
              "together (for example, 'seed mixes 1, 2, and 3 increased Y' must be "
              "three separate sentences, unless the paper only tested them pooled).",
    "standalone": "No pronoun, demonstrative or deictic phrase (\"we\", \"this treatment\", "
                  "\"the site\", \"these plots\") is left for a reader to resolve.",
    "complete": "Every quantity, unit, condition, comparator, timeframe, place, life stage, "
                "sample size and statistic the passage attaches to the claim is still there, "
                "unrounded and unsimplified.",
    "hedging": "The source's hedging is preserved exactly, and no certainty the source did "
               "not express has been added.",
    "attribution": "A finding the passage credits to other work is marked cited and names "
                   "that work; the authors' own result is not marked cited, and the reverse.",
    "group_match": "The claim belongs to the selected predicate group, rather than being a "
                   "claim of another group reworded to fit it.",
    "quotation_verbatim": "The quotation is a continuous, verbatim stretch of the article "
                          "with no ellipsis or paraphrase, and it is the passage the claim "
                          "comes from.",
}

ANNOTATION_CRITERIA: dict[str, str] = {
    "says_the_same": "The statements assert what the reviewed sentence asserts: the same "
                     "subject, the same relationship, the same object.",
    "no_overclaim": "Nothing is asserted that the sentence does not - no direction, strength "
                    "or score the sentence does not state, no causal reading of an "
                    "association, no evidence line the source did not provide.",
    "negation_and_direction": "A null or negative result is negated, and an association is "
                              "marked associational rather than causal.",
    "placement": "Each value sits in the slot WARP keeps it in - a quantity in dose, a named "
                 "level in dose_level, effect size and significance in effect_strength, "
                 "timing in temporal_extent - and is not merged into another.",
    "grounding_fits": "Each node and identifier stands for what the sentence is actually "
                      "about, not for the closest match that happened to be available.",
    "residue_honest": "The fit grade and residue report what the schema could not hold. "
                      "Nothing lost is left unreported, and nothing reported as lost is in "
                      "fact present in a slot.",
    "readback": "WARP's readback of these records can be read as the reviewed sentence: a "
                "person reading only the readback would draw the same conclusion.",
    "invented_nothing": "No person, organization, site, date, amount, criteria set or "
                        "identifier appears that the sentence and its quotation do not name.",
}

CRITERIA = {"extraction": EXTRACTION_CRITERIA, "annotation": ANNOTATION_CRITERIA}
STAGES = {"extraction": "judge_extraction", "annotation": "judge_annotation"}

# What makes two profiles the same judge: the model at the endpoint. A different
# temperature or token budget is the same model answering, which is still a
# self-judgement.
IDENTITY_FIELDS = ("backend", "model", "base_url")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_prompts(path: Path | str = DEFAULT_PROMPTS):
    from apps.interstitial.engine import warp_prompts
    return warp_prompts.load(path)


def criteria_block(criteria: dict[str, str]) -> str:
    return "\n".join(f"- {name}: {description}" for name, description in criteria.items())


# --- who judged whom ----------------------------------------------------------------------

def model_name(profile: dict[str, Any] | None) -> str:
    profile = profile or {}
    return str(profile.get("label") or profile.get("model") or "an unnamed model")


def self_judged(judge: dict[str, Any] | None, judged: dict[str, Any] | None) -> bool:
    """Whether the judge is the model whose work it is judging.

    Unknown on either side is not a match: a judgement of work whose model was
    never recorded is marked independent, and the missing record is the thing to
    fix. Said plainly rather than guessed at.
    """
    if not judge or not judged:
        return False
    return all((judge.get(field) or None) == (judged.get(field) or None) for field in IDENTITY_FIELDS)


def self_judged_note(judge: dict[str, Any] | None, judged: dict[str, Any] | None) -> str:
    if self_judged(judge, judged):
        return ("You are that same model. Judge the work as if another model had done it; "
                "this judgement is recorded as a self-assessment.")
    return "You did not do this work."


# --- the deterministic checks on a reply ---------------------------------------------------

def _found_verbatim(quotation: str, texts: Sequence[str]) -> bool:
    """Whether a quotation appears, normalized, in one of the texts shown."""
    wanted = support.normalize(quotation or "")
    if not wanted:
        return False
    return any(wanted in support.normalize(text or "") for text in texts)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def check_suggestion(suggested: str, sentence: str, span_text: str) -> list[str]:
    """The extraction's own hedging and certainty checks, run on a suggestion.

    A judge offering a reworded sentence is doing the extracting model's job for
    a moment, so the suggestion meets the same two checks the extraction does.
    Nothing here applies the suggestion.
    """
    problems: list[str] = []
    if not (suggested or "").strip():
        return problems
    if support.normalize(suggested) == support.normalize(sentence):
        problems.append("suggestion_is_unchanged")
    suggested_words, span_words = _words(suggested), _words(span_text)
    for hedge in sorted(set(HEDGES) & span_words - suggested_words):
        problems.append(f"suggestion_drops_hedge:{hedge}")
    for word in sorted(set(CERTAINTY_WORDS) & suggested_words - span_words):
        problems.append(f"suggestion_adds_certainty:{word}")
    return problems


def computed_verdict(concerns: Sequence[dict[str, Any]], criteria: Sequence[dict[str, Any]]) -> str:
    """This code's verdict, from the severities and the unmet criteria.

    A blocking concern is a reject; a concern-level one, or a criterion the
    judge says was not met, is a revise. An "unclear" criterion changes nothing
    on its own - it is recorded as unclear and left to a reader - because a
    judge that cannot tell has not found a problem.
    """
    severities = {str(concern.get("severity")) for concern in concerns}
    if "blocking" in severities:
        return "reject"
    if "concern" in severities or any(entry.get("met") == "no" for entry in criteria):
        return "revise"
    return "accept"


def check(stage: str, payload: dict[str, Any], texts: Sequence[str], *,
          sentence: str = "", span_text: str = "") -> dict[str, Any]:
    """One judgement's criteria and concerns, checked and cleaned.

    Returns the kept criteria and concerns, the computed verdict, and the
    problems found with the reply itself. An unknown criterion name is dropped
    and named rather than passed on, and a quotation that is not in the texts
    the judge was shown is marked `found: false` and counted: that is the
    cheapest available signal that a concern was invented.
    """
    known = CRITERIA[stage]
    problems: list[str] = []
    criteria: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in payload.get("criteria") or []:
        name = str(entry.get("criterion") or "")
        if name not in known:
            problems.append(f"unknown_criterion:{name or 'unnamed'}")
            continue
        if name in seen:
            problems.append(f"criterion_judged_twice:{name}")
            continue
        seen.add(name)
        met = entry.get("met") if entry.get("met") in MET else "unclear"
        if entry.get("met") not in MET:
            problems.append(f"unknown_assessment:{name}")
        criteria.append({"criterion": name, "met": met, "note": str(entry.get("note") or "")})
    for name in known:
        if name not in seen:
            problems.append(f"criterion_not_judged:{name}")
    concerns: list[dict[str, Any]] = []
    for raw in payload.get("concerns") or []:
        name = str(raw.get("criterion") or "")
        if name not in known:
            problems.append(f"unknown_criterion:{name or 'unnamed'}")
            continue
        severity = raw.get("severity") if raw.get("severity") in SEVERITIES else "note"
        if raw.get("severity") not in SEVERITIES:
            problems.append(f"unknown_severity:{name}")
        concern = {"criterion": name, "severity": severity, "note": str(raw.get("note") or "")}
        quotation = str(raw.get("quotation") or "")
        if quotation.strip():
            concern["quotation"] = quotation
            concern["found"] = _found_verbatim(quotation, texts)
            if not concern["found"]:
                problems.append(f"quotation_not_found:{name}")
        concerns.append(concern)
    # A criterion the judge marked unmet but raised no concern for: the verdict
    # already counts it, and a reviewer should see that it was left unexplained.
    explained = {concern["criterion"] for concern in concerns}
    for entry in criteria:
        if entry["met"] == "no" and entry["criterion"] not in explained:
            problems.append(f"unmet_without_concern:{entry['criterion']}")
    result = {"version": JUDGE_VERSION, "criteria": criteria, "concerns": concerns,
              "problems": problems,
              "unclear": [e["criterion"] for e in criteria if e["met"] == "unclear"],
              "verdict": computed_verdict(concerns, criteria)}
    if stage == "extraction":
        suggested = str(payload.get("suggested_sentence") or "")
        if suggested.strip():
            result["suggested_sentence"] = suggested
            result["problems"] = problems + check_suggestion(suggested, sentence, span_text)
    return result


# --- the stored record --------------------------------------------------------------------

def envelope(stage: str, payload: dict[str, Any], checked: dict[str, Any], *,
             judge_model: dict[str, Any] | None = None,
             judged_model: dict[str, Any] | None = None,
             prompt: dict[str, Any] | None = None, call: dict[str, Any] | None = None,
             keys: dict[str, Any] | None = None, error: str | None = None,
             previous: dict[str, Any] | None = None, draft: Any = None) -> dict[str, Any]:
    """A judgement as it is stored, with what made it and what checked it.

    `keys` carries whatever ties the judgement to the thing judged - the
    finding's revision and sentence hash for extraction; nothing for annotation,
    where `review_state.record_result` adds the fragment hash. Earlier runs'
    raw replies are kept as drafts, as the annotation envelope keeps its own.
    """
    drafts = list((previous or {}).get("drafts") or [])
    if draft is not None:
        drafts.append({"created": now(), "reply": copy.deepcopy(draft)})
    record: dict[str, Any] = {
        "format": JUDGEMENT_FORMAT,
        "version": JUDGE_VERSION,
        "stage": stage,
        "created": now(),
        "judge_model": copy.deepcopy(judge_model),
        "judged_model": copy.deepcopy(judged_model),
        "self_judged": self_judged(judge_model, judged_model),
        "prompt": copy.deepcopy(prompt),
        "call": copy.deepcopy(call),
        # The model's own label, and the verdict this code computes from the
        # severities it gave. Kept apart on purpose; neither overwrites the other.
        "model_verdict": payload.get("verdict") if payload.get("verdict") in VERDICTS else None,
        "verdict": checked.get("verdict") if not error else None,
        "summary": str(payload.get("summary") or ""),
        "criteria": checked.get("criteria") or [],
        "concerns": checked.get("concerns") or [],
        "checks": {"version": JUDGE_VERSION, "problems": checked.get("problems") or [],
                   "unclear": checked.get("unclear") or []},
        "drafts": drafts,
        # A new judgement needs a new verdict from a person: an acceptance of
        # the previous one says nothing about this one.
        "review": None,
        "error": error,
    }
    if checked.get("suggested_sentence"):
        record["suggested_sentence"] = checked["suggested_sentence"]
    if stage == "annotation":
        record["fit_grade"] = payload.get("fit_grade") if payload.get("fit_grade") in FIT_GRADES else None
    record.update(keys or {})
    if record["model_verdict"] and record["verdict"] and record["model_verdict"] != record["verdict"]:
        record["checks"]["verdict_disagreement"] = {
            "model": record["model_verdict"], "computed": record["verdict"],
            "note": "the judge's own label and the verdict computed from the severities it "
                    "gave do not agree; both are kept"}
    return record


# --- extraction: staleness and what is worth a call ----------------------------------------

def staleness(finding: dict[str, Any]) -> dict[str, Any]:
    """Whether a finding's judgement still describes its sentence.

    The only inputs are the sentence and its revision: a judgement of a wording
    nobody kept is not evidence about anything. The judge model is not an input,
    so swapping judges does not make the judgement you already have stale - it
    makes a second one worth asking for, which is a different thing.
    """
    found = finding.get("judgement")
    if not isinstance(found, dict):
        return {"status": "none", "reasons": ["not judged"]}
    if found.get("error"):
        return {"status": "failed", "reasons": [found["error"]]}
    reasons = []
    if found.get("finding_revision") != finding.get("revision", 0):
        reasons.append("the sentence was edited after this judgement")
    if found.get("sentence_sha256") != corpus_text.text_sha256(finding.get("sentence") or ""):
        reasons.append("the sentence's wording no longer matches this judgement")
    if reasons:
        return {"status": "stale", "reasons": sorted(set(reasons))}
    review = found.get("review") or {}
    if review.get("decision") == "accepted" and \
            review.get("sentence_sha256") == found.get("sentence_sha256"):
        return {"status": "accepted", "reasons": []}
    if review.get("decision") == "rejected":
        return {"status": "rejected", "reasons": ["a reviewer set this judgement aside"]}
    verdict = found.get("verdict") or "unknown"
    return {"status": verdict, "reasons": [c["note"] for c in found.get("concerns") or []
                                           if c.get("severity") in ("blocking", "concern")]}


def needs_judgement(finding: dict[str, Any]) -> bool:
    """Whether judging this finding is worth a model call.

    An ignored sentence is not: the reviewer has set it aside. Everything else
    is, verified or not - a judgement is evidence about the extraction, and the
    extraction happened whether or not the wording was approved.
    """
    if finding.get("review") == "ignored":
        return False
    if not (finding.get("sentence") or "").strip():
        return False
    return staleness(finding)["status"] in ("none", "failed", "stale")


def review(finding: dict[str, Any], *, by: str, decision: str) -> dict[str, Any]:
    """A person's verdict on the judgement. Optional, and never required."""
    if decision not in ("accepted", "rejected", "pending"):
        raise ValueError("decision must be accepted, rejected or pending")
    found = finding["judgement"]
    if decision == "pending":
        found["review"] = None
    else:
        found["review"] = {"decision": decision, "by": by, "at": now(),
                           "sentence_sha256": found.get("sentence_sha256")}
    return found


# --- extraction: what the judge is shown ---------------------------------------------------

def items_for(findings: Sequence[dict[str, Any]]) -> str:
    """The findings as YAML: each sentence, its quotation and what was said about it.

    The deterministic checks are passed on so the judge is not asked to
    rediscover what the tool already measured, and can say whether a flag it
    disagrees with was right. The article is not sent: a claim the extraction
    never quoted is out of this stage's scope.
    """
    items = []
    for finding in findings:
        span = finding.get("source_span") or {}
        checks = finding.get("checks") or {}
        items.append({
            "finding_id": finding["finding_id"],
            "interstitial_sentence": finding.get("sentence") or "",
            "source_quotation": span.get("text") or "",
            "section": checks.get("section") or span.get("section") or "",
            "kind": finding.get("kind") or "",
            "topics": list(finding.get("topics") or []),
            "attribution": finding.get("attribution") or "",
            "cited_source": finding.get("cited_source") or "",
            "hedging_reported_kept": list(finding.get("hedging") or []),
            "tool_checks": {"quotation_match": checks.get("span_status") or "unchecked",
                            "flags": list(checks.get("flags") or [])},
        })
    return yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=100)


def texts_for(finding: dict[str, Any]) -> list[str]:
    """The texts a concern about this finding may quote from."""
    return [finding.get("sentence") or "", (finding.get("source_span") or {}).get("text") or ""]


def group_context(state: dict[str, Any], schema: Any = None) -> tuple[str, str]:
    """The predicate group and its description, as the extraction was given them.

    A paper extracted before group selection existed has none; said plainly
    rather than filled in with a guess.
    """
    extraction = state.get("extraction") or {}
    group = state.get("predicate_group") or extraction.get("predicate_group") or ""
    description = extraction.get("sentence_type") or ""
    if group and not description:
        try:
            from apps.interstitial.engine import warp_extract
            description = warp_extract.group_description(group, schema)
        except Exception:
            description = ""
    if not group:
        return ("not specified",
                "This paper was extracted before a predicate group was selected, so there is "
                "no selected sentence type. Judge group_match as unclear.")
    return group, description or f"No description of the {group} group was recorded for this run."


# --- extraction: the run -------------------------------------------------------------------

def judge_chunk(caller: Any, state: dict[str, Any], findings: Sequence[dict[str, Any]], *,
                judge_model: dict[str, Any] | None = None,
                judged_model: dict[str, Any] | None = None,
                prompts: Any = None, schema: Any = None,
                label: str = "") -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """One model call over a handful of findings. Returns replies by finding id."""
    prompts = prompts or load_prompts()
    stage = prompts.stage(STAGES["extraction"])
    group, description = group_context(state, schema)
    items = items_for(findings)
    variables = {"criteria": criteria_block(EXTRACTION_CRITERIA), "citation": state.get("citation") or "",
                 "predicate_group": group, "sentence_type": description, "items": items,
                 "judged_model": model_name(judged_model),
                 "self_judged_note": self_judged_note(judge_model, judged_model)}
    system = support.with_output_schema(
        support.fill(stage.system, {"criteria": variables["criteria"]}, where="extraction judging"),
        stage.schema)
    user = support.fill(stage.user, {k: v for k, v in variables.items() if k != "criteria"},
                        where="extraction judging")
    # The exact prompt, recorded before the call: a judgement says what it asked.
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    payload, info = caller.call(stage.name, system, user, stage.schema, label)
    replies: dict[str, dict[str, Any]] = {}
    for reply in payload.get("judgements") or []:
        replies[str(reply.get("finding_id"))] = reply
    return replies, {"prompt": prompt, "call": info, "raw": payload}


def run(caller: Any, state: dict[str, Any], *, findings: Iterable[str] | None = None,
        refresh: bool = False, chunk: int = CHUNK, judge_model: dict[str, Any] | None = None,
        judged_model: dict[str, Any] | None = None, prompts: Any = None, schema: Any = None,
        progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Judge a paper's extracted sentences, in place. Returns a run report.

    Each chunk is written onto its findings as it returns, and a chunk that
    fails records the failure on its own findings and leaves the others alone:
    judging is evidence collection, so a partial result is worth keeping.
    """
    judged_model = judged_model if judged_model is not None else \
        ((state.get("extraction") or {}).get("model") or None)
    chosen = set(findings) if findings is not None else None
    todo = [finding for finding in state.get("findings") or []
            if (chosen is None or finding["finding_id"] in chosen)
            and (refresh or needs_judgement(finding))
            and finding.get("review") != "ignored"
            and (finding.get("sentence") or "").strip()]
    report: dict[str, Any] = {"version": JUDGE_VERSION, "format": JUDGEMENT_FORMAT, "stage": "extraction",
              "created": now(), "judge_model": copy.deepcopy(judge_model),
              "judged_model": copy.deepcopy(judged_model),
              "self_judged": self_judged(judge_model, judged_model),
              "findings": len(todo), "judged": 0, "failed": 0,
              "by_verdict": {verdict: 0 for verdict in VERDICTS},
              "by_criterion": {}, "concerns": 0, "blocking": 0, "suggestions": 0,
              "problems": {}, "error": None}
    if not todo:
        return report
    batches = [todo[at:at + max(1, chunk)] for at in range(0, len(todo), max(1, chunk))]
    for number, batch in enumerate(batches, 1):
        progress(f"Judging sentences {number} of {len(batches)} "
                 f"({', '.join(f['finding_id'] for f in batch)}).")
        try:
            replies, info = judge_chunk(caller, state, batch, judge_model=judge_model,
                                        judged_model=judged_model, prompts=prompts, schema=schema,
                                        label=f"{state.get('id', '')}-judge{number}")
        except Exception as exc:
            for finding in batch:
                finding["judgement"] = _extraction_envelope(
                    finding, {}, {}, judge_model=judge_model, judged_model=judged_model,
                    error=str(exc))
                report["failed"] += 1
            continue
        for finding in batch:
            reply = replies.get(finding["finding_id"])
            previous = finding.get("judgement") if isinstance(finding.get("judgement"), dict) else None
            if reply is None:
                finding["judgement"] = _extraction_envelope(
                    finding, {}, {}, judge_model=judge_model, judged_model=judged_model,
                    prompt=info["prompt"], call=info["call"], previous=previous,
                    error="the judge returned no assessment for this sentence")
                report["failed"] += 1
                continue
            span = (finding.get("source_span") or {}).get("text") or ""
            checked = check("extraction", reply, texts_for(finding),
                            sentence=finding.get("sentence") or "", span_text=span)
            found = _extraction_envelope(finding, reply, checked, judge_model=judge_model,
                                         judged_model=judged_model, prompt=info["prompt"],
                                         call=info["call"], previous=previous, draft=reply)
            finding["judgement"] = found
            report["judged"] += 1
            report["by_verdict"][found["verdict"]] = report["by_verdict"].get(found["verdict"], 0) + 1
            report["concerns"] += len(found["concerns"])
            report["blocking"] += sum(1 for c in found["concerns"] if c["severity"] == "blocking")
            report["suggestions"] += bool(found.get("suggested_sentence"))
            for entry in found["criteria"]:
                counts = report["by_criterion"].setdefault(entry["criterion"],
                                                           {met: 0 for met in MET})
                counts[entry["met"]] += 1
            for problem in found["checks"]["problems"]:
                name = problem.split(":", 1)[0]
                report["problems"][name] = report["problems"].get(name, 0) + 1
    return report


def _extraction_envelope(finding: dict[str, Any], payload: dict[str, Any],
                         checked: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return envelope("extraction", payload, checked,
                    keys={"finding_id": finding["finding_id"],
                          "run_id": finding.get("run_id"),
                          "finding_revision": finding.get("revision", 0),
                          "sentence_sha256": corpus_text.text_sha256(finding.get("sentence") or "")},
                    **kwargs)


# --- annotation ---------------------------------------------------------------------------

def readback_of(annotation: dict[str, Any]) -> str:
    """WARP's own readback of this annotation's statements, as the judge sees it."""
    rendering = annotation.get("rendering") or {}
    if rendering.get("error"):
        return f"(WARP could not render these records: {rendering['error']})"
    statements = rendering.get("statements") or {}
    if not statements:
        return "(no readback was produced for these records)"
    return "\n".join(f"{handle}: {text}" for handle, text in statements.items())


def annotation_texts(finding: dict[str, Any], annotation: dict[str, Any]) -> list[str]:
    """The texts a concern about this annotation may quote from."""
    fragment = annotation.get("fragment") or {}
    return [finding.get("sentence") or "",
            (finding.get("source_span") or {}).get("text") or "",
            json.dumps(fragment.get("records") or {}, ensure_ascii=False),
            json.dumps(fragment.get("residue") or [], ensure_ascii=False),
            readback_of(annotation)]


def judge_annotation(caller: Any, state: dict[str, Any], finding: dict[str, Any],
                     annotation: dict[str, Any], *, judge_model: dict[str, Any] | None = None,
                     judged_model: dict[str, Any] | None = None,
                     prompts: Any = None, label: str = "") -> dict[str, Any]:
    """Judge one fitted annotation. Returns the judgement; writes nothing.

    The caller stores it with `review_state.record_result(envelope, "judgement",
    ...)`, which keys it to the fragment it judged. A failure is returned as a
    judgement carrying the error, never raised: a paid-for fit is not lost to a
    judge that could not answer.
    """
    prompts = prompts or load_prompts()
    stage = prompts.stage(STAGES["annotation"])
    judged_model = judged_model if judged_model is not None else (annotation.get("model") or None)
    fragment = annotation.get("fragment") or {}
    span = (finding.get("source_span") or {}).get("text") or ""
    groups = ", ".join((fragment.get("routing") or {}).get("groups") or []) or "none"
    open_items = (annotation.get("validation") or {}).get("open_items") or []
    variables = {
        "criteria": criteria_block(ANNOTATION_CRITERIA),
        "finding_id": finding["finding_id"], "kind": finding.get("kind") or "",
        "attribution": finding.get("attribution") or "", "sentence": finding.get("sentence") or "",
        "span_text": span, "groups": groups,
        "judged_model": model_name(judged_model),
        "self_judged_note": self_judged_note(judge_model, judged_model),
        "fit_grade": str(fragment.get("fit") or "not stated"),
        "records": json.dumps(fragment.get("records") or {}, ensure_ascii=False, indent=1),
        "residue": json.dumps(fragment.get("residue") or [], ensure_ascii=False, indent=1),
        "readback": readback_of(annotation),
        "open_items": "\n".join(f"- {item}" for item in open_items) or "(none)",
    }
    system = support.with_output_schema(
        support.fill(stage.system, {"criteria": variables["criteria"]}, where="annotation judging"),
        stage.schema)
    user = support.fill(stage.user, {k: v for k, v in variables.items() if k != "criteria"},
                        where="annotation judging")
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    previous = annotation.get("judgement") if isinstance(annotation.get("judgement"), dict) else None
    try:
        payload, info = caller.call(stage.name, system, user, stage.schema,
                                    label or finding["finding_id"])
    except Exception as exc:
        return envelope("annotation", {}, {}, judge_model=judge_model, judged_model=judged_model,
                        prompt=prompt, keys={"finding_id": finding["finding_id"]},
                        previous=previous, error=str(exc))
    checked = check("annotation", payload, annotation_texts(finding, annotation))
    return envelope("annotation", payload, checked, judge_model=judge_model,
                    judged_model=judged_model, prompt=prompt, call=info,
                    keys={"finding_id": finding["finding_id"],
                          "fit_grade_given": fragment.get("fit")},
                    previous=previous, draft=payload)


def annotation_applies(annotation: dict[str, Any]) -> bool:
    """Whether the stored judgement was made from the fragment that is there now.

    `review_state.record_result` stamps the fragment hash, so a reviewer's
    correction leaves the judgement in place and no longer applying - the same
    rule validation and rendering follow.
    """
    judgement = annotation.get("judgement")
    if not judgement:
        return False
    return judgement.get("fragment_hash") == annotation.get("fragment_hash")


def run_annotations(caller: Any, state: dict[str, Any], *, findings: Iterable[str] | None = None,
                    refresh: bool = False, judge_model: dict[str, Any] | None = None,
                    prompts: Any = None,
                    progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Judge a paper's current annotations, in place. Returns a run report.

    Only an annotation that exists, did not fail and has not been superseded is
    judged; `refresh` re-judges one that already carries an applying judgement.
    """
    from apps.interstitial.engine import review_state
    chosen = set(findings) if findings is not None else None
    todo = []
    for finding in state.get("findings") or []:
        if chosen is not None and finding["finding_id"] not in chosen:
            continue
        annotation = finding.get("annotation")
        if not isinstance(annotation, dict) or annotation.get("error") or not annotation.get("fragment"):
            continue
        if not refresh and annotation_applies(annotation):
            continue
        todo.append(finding)
    report: dict[str, Any] = {"version": JUDGE_VERSION, "format": JUDGEMENT_FORMAT, "stage": "annotation",
              "created": now(), "judge_model": copy.deepcopy(judge_model),
              "annotations": len(todo), "judged": 0, "failed": 0,
              "by_verdict": {verdict: 0 for verdict in VERDICTS}, "by_criterion": {},
              "concerns": 0, "blocking": 0, "fit_grade_disputed": 0,
              "self_judged": 0, "problems": {}, "error": None}
    for number, finding in enumerate(todo, 1):
        progress(f"Judging annotation {number} of {len(todo)} ({finding['finding_id']}).")
        annotation = finding["annotation"]
        judgement = judge_annotation(caller, state, finding, annotation, judge_model=judge_model,
                                     prompts=prompts)
        review_state.record_result(annotation, "judgement", judgement)
        if judgement.get("error"):
            report["failed"] += 1
            continue
        report["judged"] += 1
        report["self_judged"] += bool(judgement.get("self_judged"))
        report["by_verdict"][judgement["verdict"]] = report["by_verdict"].get(judgement["verdict"], 0) + 1
        report["concerns"] += len(judgement["concerns"])
        report["blocking"] += sum(1 for c in judgement["concerns"] if c["severity"] == "blocking")
        if judgement.get("fit_grade") and judgement["fit_grade"] != "agrees":
            report["fit_grade_disputed"] += 1
        for entry in judgement["criteria"]:
            counts = report["by_criterion"].setdefault(entry["criterion"], {met: 0 for met in MET})
            counts[entry["met"]] += 1
        for problem in judgement["checks"]["problems"]:
            name = problem.split(":", 1)[0]
            report["problems"][name] = report["problems"].get(name, 0) + 1
    return report


# --- reading a report ---------------------------------------------------------------------

def summary_line(report: dict[str, Any]) -> str:
    """One line for a job message or a terminal."""
    if report.get("error"):
        return f"No judgement: {report['error']}"
    total = report.get("judged", 0)
    unit = "sentence" if report.get("stage") == "extraction" else "annotation"
    if not total and not report.get("failed"):
        return f"Judgements are current ({JUDGE_VERSION})."
    verdicts = report.get("by_verdict") or {}
    line = (f"Judged {total} {unit}{'s' if total != 1 else ''} with "
            f"{model_name(report.get('judge_model'))}: "
            f"{verdicts.get('accept', 0)} accept, {verdicts.get('revise', 0)} revise, "
            f"{verdicts.get('reject', 0)} reject")
    if report.get("blocking"):
        line += f"; {report['blocking']} blocking concern(s)"
    if report.get("problems"):
        line += f"; {sum(report['problems'].values())} problem(s) with the judge's own reply"
    if report.get("failed"):
        line += f"; {report['failed']} failed"
    if report.get("self_judged"):
        line += ". The judge was the model that did the work, so this is a self-assessment"
    return line + "."
