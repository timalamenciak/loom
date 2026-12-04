"""Semantic alignments: which words of the article became which words of the sentence.

A parallel corpus says *that* a sentence was written from a passage. An
alignment says *how*: for each semantic role the sentence carries - the
influencing factor, the affected attribute, the relationship, the direction, the
hedging, the negation, the conditions, the place, the time, the taxa, the
treatment, the attribution, the numbers - which exact characters of the article
it came from, and what was done to them on the way.

That is the training signal for the long-term work. A rule induction or program
synthesis system cannot learn from "this sentence came from this paragraph"; it
can learn from "this clause is a COPY of these characters, that one is a
RESOLVE_COREFERENCE of a pronoun and its antecedent two sentences earlier, and
this adverb is an INFER with no source at all".

Three things make an alignment evidence rather than a story:

1. **The model never counts characters.** It returns verbatim quotations; every
   offset here is computed by searching for them (`corpus_text.locate` on the
   article, an exact-then-whitespace search on the sentence). A quotation that
   cannot be found is `invalid`, not relocated.
2. **A label is a proposal.** The operations are what the model says it did,
   not a record of what it did. Each alignment is checked against the two texts
   deterministically, and the checks - not the labels - decide its status.
3. **Explication and inference are kept apart.** Resolving "it" to a taxon the
   paper names is supported by the text; deciding that an association is a
   cause is not. The guards below refuse to let the second pass as the first:
   a certainty word the article never used, a hedge the sentence dropped, a
   negation that changed sides, or causal wording over an association, all
   leave a mark that no label can clear.

Nothing here asks anything of the annotator. Alignments are proposed by the
model, validated by code, and shown as highlights for inspection; a person may
accept or reject a finding's alignments, and never has to build one.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import yaml

from apps.interstitial.engine import corpus, corpus_text, review_state
from apps.interstitial.engine import model_support as support
from apps.interstitial.engine.extract_findings import (
    CERTAINTY_WORDS,
    DIRECTION_VERBS,
    NEGATION_TOKENS,
)

# Hedges, as the extraction checks already define them, so one word is a hedge
# in both places and a reviewer does not meet two lists.
from apps.interstitial.engine.warp_extract import HEDGES

ALIGNMENT_FORMAT = "corpus-alignment/1"
RECORD_FORMAT = "corpus-alignment-record/1"
# The version of this layer - the vocabularies and the checks. The prompt that
# proposed an alignment carries its own version in the envelope's `prompt`, and
# the two move independently: a prompt can be rewritten without changing what a
# record means, and a check can be added without reproposing anything.
ALIGN_VERSION = "corpus-align/1"
DEFAULT_PROMPTS = Path(__file__).resolve().parent / "corpus_align_prompts.md"

# How many findings go into one model call. Small enough that the output schema
# stays within a single response, large enough that a paper is a handful of
# calls rather than one per sentence.
CHUNK = 6
# Characters of the article around a finding's passages that the model may
# quote from. The alignment is only as good as the evidence it was shown, and a
# cross-sentence antecedent is usually within a paragraph or two.
SOURCE_WINDOW = 900

# --- the controlled vocabularies ---------------------------------------------------------

# Each role is a question about the sentence. A sentence answers some of them
# and not others; a role it does not carry simply has no alignment.
ROLES: dict[str, str] = {
    "source_entity": "the source entity or influencing factor: what acts, is applied, "
                     "varies or is present",
    "target_entity": "the target entity or affected attribute: what is acted on, measured "
                     "or changed",
    "predicate": "the relationship itself: the verb or nominalisation that joins source "
                 "and target",
    "direction": "the direction of change: increase, decrease, no change, or a comparative",
    "modality": "modality and uncertainty: hedges, epistemic verbs, confidence or its absence",
    "negation": "negation: what the sentence denies, and the words that deny it",
    "conditionality": "conditionality: the conditions, qualifications or scope restrictions "
                      "the claim holds under",
    "spatial_context": "spatial context: sites, regions, coordinates, habitats, depths",
    "temporal_context": "temporal context: dates, seasons, durations, lags, study periods",
    "population_context": "population or taxonomic context: taxa, life stages, cohorts, "
                          "communities",
    "experimental_context": "experimental or environmental context: treatments, designs, "
                            "controls, comparators, ambient conditions",
    "attribution": "attribution: whose finding it is - these authors' data, their claim, "
                   "or a cited work",
    "quantity": "quantitative information: values, units, intervals, statistics, sample sizes",
}

# What the model may say it did. `evidence` says what kind of claim the
# operation makes about the source text, which is what keeps explication and
# inference apart: `copied` and `explicated` are supported by the text,
# `inferred` goes beyond it and is counted and filterable everywhere.
OPERATIONS: dict[str, dict[str, str]] = {
    "COPY": {
        "evidence": "copied",
        "use": "the sentence uses the article's own words for this role, unchanged apart "
               "from whitespace. The safest label and the most useful one: a COPY is a "
               "deterministic rule waiting to be read off.",
    },
    "NORMALIZE": {
        "evidence": "copied",
        "use": "the same words in a regularised surface form: inflection, capitalisation, "
               "number formatting, unit spelling, a symbol written out. Nothing is added "
               "and nothing is decided.",
    },
    "REMOVE_DISCOURSE": {
        "evidence": "copied",
        "use": "discourse material around the claim is dropped - \"Interestingly,\", "
               "\"As shown in Fig. 3,\", \"In contrast,\" - with the claim itself untouched. "
               "Dropping a hedge is never this; that is a modality change.",
    },
    "REORDER": {
        "evidence": "copied",
        "use": "the same material in a different order, including a passive turned active "
               "or a clause moved. Use it with the roles whose words moved, so a syntactic "
               "transformation is visible as one.",
    },
    "RESOLVE_COREFERENCE": {
        "evidence": "explicated",
        "use": "a pronoun, demonstrative or elliptical reference is replaced by its "
               "antecedent **as the article states it**. The antecedent is itself a source "
               "span, usually in another sentence; give both spans.",
    },
    "RESOLVE_ABBREVIATION": {
        "evidence": "explicated",
        "use": "an abbreviation, acronym, code or symbol is replaced by the expansion the "
               "article gives. Include the span where the article defines it when there is "
               "one.",
    },
    "SPLIT": {
        "evidence": "copied",
        "use": "one source statement was divided, and this sentence carries one part of it. "
               "The other parts are other findings.",
    },
    "MERGE": {
        "evidence": "copied",
        "use": "material from several source spans was brought together into this role - a "
               "treatment named in the methods with a result in the results section.",
    },
    "EXPLICITATE": {
        "evidence": "explicated",
        "use": "something the article states elsewhere, or states implicitly in a way the "
               "text settles, is made explicit here: the units of a bare number, the "
               "comparator of \"higher\", the site of \"the plots\". It must be recoverable "
               "from the source spans given; if it is not, it is INFER.",
    },
    "PRESERVE_MODALITY": {
        "evidence": "copied",
        "use": "the article's hedging or certainty is deliberately carried over unchanged. "
               "Use it on the modality role so that keeping uncertainty is recorded as a "
               "decision rather than looking like an accident.",
    },
    "GENERALIZE": {
        "evidence": "inferred",
        "use": "the sentence states something broader than the source span: a species "
               "becomes a genus, one site becomes a habitat, one season becomes a rule. "
               "Always inference, never explication, and always worth a person's look.",
    },
    "INFER": {
        "evidence": "inferred",
        "use": "the sentence asserts something the source spans do not state, including a "
               "causal reading of an association, a direction the text does not give, or a "
               "confidence the authors did not express. Declaring it is honest; it does not "
               "make it supported.",
    },
    "OTHER": {
        "evidence": "unclassified",
        "use": "a transformation none of the above describes. Say what it was in `note`; "
               "it is a candidate for a new operation rather than a catch-all to hide in.",
    },
}
EVIDENCE_CLASSES = ("copied", "explicated", "inferred", "unclassified")
# The operations that claim the source text supports what the sentence says.
SUPPORTED = tuple(name for name, entry in OPERATIONS.items()
                  if entry["evidence"] in ("copied", "explicated"))
INFERRING = tuple(name for name, entry in OPERATIONS.items() if entry["evidence"] == "inferred")

STATUSES = ("valid", "unverified", "invalid")

# Words that mark a claim as an association rather than a cause. Used only to
# notice a strengthening: association wording in the source and causal wording
# in the sentence is the exact move this layer exists to catch.
ASSOCIATION_WORDS = ("associated", "association", "associations", "correlated", "correlation",
                     "correlations", "linked", "related", "relationship", "co-occurred",
                     "co-occurrence", "covaried", "covariation", "predicted", "predictor")
CAUSAL_MARKERS = ("caused", "causes", "cause", "causing", "because", "led", "resulted",
                  "resulting", "due", "drove", "driven", "drives", "induced", "triggered",
                  "responsible") + DIRECTION_VERBS

WORD = re.compile(r"[a-z']+")


def now() -> str:
    return review_state.now()


def words(text: str) -> set[str]:
    return set(WORD.findall((text or "").lower()))


def negations(text: str) -> list[str]:
    """Which negation tokens a text carries.

    `NEGATION_TOKENS` mixes words with fragments ("no ", "n't"), so a word set
    cannot answer this: each token is matched as the extraction checks match
    it, on the text.
    """
    folded = flatten(text)
    found = []
    for token in NEGATION_TOKENS:
        stripped = token.strip()
        pattern = re.escape(stripped) if not stripped.isalpha() else rf"\b{stripped}\b"
        if re.search(pattern, folded):
            found.append(stripped)
    return found


def flatten(text: str) -> str:
    """Whitespace-insensitive, case-insensitive form, for comparing two spans."""
    return " ".join((text or "").lower().split())


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def alignment_id(sentence_id: str, role: str, source_spans: Sequence[dict[str, Any]],
                 sentence_spans: Sequence[dict[str, Any]]) -> str:
    """A stable identifier: the sentence, the role and the exact spans aligned.

    Derived, so re-running alignment over an unchanged sentence and article
    produces the same ids and a diff of two runs is readable.
    """
    key = [sentence_id, role,
           sorted(span.get("passage_id") or f"{span.get('start')}-{span.get('end')}"
                  for span in source_spans),
           sorted(f"{span.get('start')}-{span.get('end')}" for span in sentence_spans)]
    return "algn:" + digest(key)[:16]


# --- the stored record -------------------------------------------------------------------

# The alignment record, validated as written (model_support.validate_against),
# so a malformed record is caught here and not three steps downstream.
RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["format", "alignment_id", "role", "source_spans", "sentence_spans",
                 "operations", "evidence_class", "implicit", "status", "problems"],
    "additionalProperties": True,
    "properties": {
        "format": {"const": RECORD_FORMAT},
        "alignment_id": {"type": "string"},
        "role": {"enum": list(ROLES)},
        "operations": {"type": "array", "items": {"enum": list(OPERATIONS)}, "minItems": 1},
        "evidence_class": {"enum": list(EVIDENCE_CLASSES)},
        "implicit": {"type": "boolean"},
        "implicit_reason": {"type": ["string", "null"]},
        "status": {"enum": list(STATUSES)},
        "problems": {"type": "array", "items": {"type": "string"}},
        "note": {"type": ["string", "null"]},
        "source_spans": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["quotation", "start", "end", "passage_id", "resolution"],
                "additionalProperties": True,
                "properties": {
                    "quotation": {"type": "string"},
                    "text": {"type": ["string", "null"]},
                    "start": {"type": ["integer", "null"]},
                    "end": {"type": ["integer", "null"]},
                    "passage_id": {"type": ["string", "null"]},
                    "text_id": {"type": ["string", "null"]},
                    "resolution": {"type": "object"},
                },
            },
        },
        "sentence_spans": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["quotation", "start", "end"],
                "additionalProperties": True,
                "properties": {
                    "quotation": {"type": "string"},
                    "text": {"type": ["string", "null"]},
                    "start": {"type": ["integer", "null"]},
                    "end": {"type": ["integer", "null"]},
                    "resolution": {"type": "object"},
                },
            },
        },
    },
}

# What the model is asked for: quotations and labels, never offsets.
PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["alignments"],
    "additionalProperties": False,
    "properties": {
        "alignments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["finding_id", "role", "operations"],
                "additionalProperties": False,
                "properties": {
                    "finding_id": {"type": "string"},
                    "role": {"enum": list(ROLES)},
                    "source_quotations": {
                        "type": "array", "items": {"type": "string"},
                        "description": "verbatim from the supplied source text; may be "
                                       "several, including from different sentences"},
                    "sentence_quotations": {
                        "type": "array", "items": {"type": "string"},
                        "description": "verbatim from the interstitial sentence"},
                    "operations": {"type": "array", "items": {"enum": list(OPERATIONS)},
                                   "minItems": 1},
                    "implicit": {"type": "boolean",
                                 "description": "true when this role has no source span at all"},
                    "implicit_reason": {"type": "string"},
                    "note": {"type": "string"},
                },
            },
        },
    },
}


# --- resolving one proposal into a record -------------------------------------------------

def locate_in_sentence(sentence: str, quotation: str) -> dict[str, Any]:
    """Where a quotation sits in the interstitial sentence.

    Exact first, then whitespace- and case-tolerant, because a model asked to
    quote a sentence back routinely re-wraps it. Nothing fuzzier: a sentence is
    one line of text, and a quotation that is not in it is not a quotation of
    it.
    """
    text = (quotation or "").strip()
    if not text:
        return {"mode": "empty", "start": None, "end": None, "ratio": 0.0}
    at = sentence.find(text)
    if at >= 0:
        return {"mode": "exact", "start": at, "end": at + len(text), "ratio": 1.0}
    found = re.findall(r"\w[\w'-]*", text)
    if found:
        pattern = r"\W+".join(re.escape(word) for word in found)
        match = re.search(pattern, sentence, re.IGNORECASE)
        if match:
            return {"mode": "whitespace", "start": match.start(), "end": match.end(),
                    "ratio": 1.0}
    return {"mode": "not_found", "start": None, "end": None, "ratio": 0.0}


def locate_in_windows(text: str, quotation: str,
                      windows: Sequence[dict[str, int]] | None) -> dict[str, Any]:
    """Locate a quotation inside the stretches the model was shown, then anywhere.

    Searching the windows first does two things a whole-document search cannot.
    It stops a short quotation ("increased") from resolving to the first
    occurrence in the paper rather than the one in front of the model. And it
    makes "quote only from the supplied source text" checkable: a quotation
    found only outside the windows is recorded with `outside_source_window`,
    which is the model quoting material it was not given.
    """
    for window in windows or []:
        low, high = window["start"], window["end"]
        found = corpus_text.locate(text[low:high], quotation)
        if found["start"] is not None:
            return {**found, "start": found["start"] + low, "end": found["end"] + low,
                    "window": True}
    found = corpus_text.locate(text, quotation)
    return {**found, "window": False}


def source_span(state: dict[str, Any], structure: dict[str, Any], quotation: str, *,
                windows: Sequence[dict[str, int]] | None = None,
                register: bool = True) -> dict[str, Any]:
    """One source span: the quotation located in the canonical text, with its passage.

    The passage identifier is not taken from the model either: it is the
    character range the quotation resolved to, registered in the paper's passage
    store so that every passage an alignment references really exists. Evidence
    from a sentence the extraction never quoted therefore becomes a passage of
    the corpus the first time an alignment cites it.
    """
    text = structure["text"]
    found = locate_in_windows(text, quotation, windows)
    if found["start"] is None:
        return {"quotation": quotation, "text": None, "start": None, "end": None,
                "passage_id": None, "text_id": structure.get("text_id"),
                "resolution": {"mode": found["mode"], "ratio": found["ratio"],
                               "verbatim": False, "in_source_window": False},
                "section_id": None, "section": None, "paragraph_id": None,
                "sentence_ids": []}
    record = corpus.passage_at(text, structure, found, quotation,
                               doc_id=structure.get("doc_id"))
    if register and record["passage_id"]:
        corpus.ensure(state)["passages"].setdefault(record["passage_id"], record)
    return {"quotation": quotation, "text": record["text"], "start": record["start"],
            "end": record["end"], "passage_id": record["passage_id"],
            "text_id": record["text_id"],
            "resolution": {**record["resolution"], "in_source_window": bool(found["window"])},
            "section_id": record["section_id"], "section": record["section"],
            "paragraph_id": record["paragraph_id"], "sentence_ids": record["sentence_ids"]}


def resolve(state: dict[str, Any], structure: dict[str, Any], finding: dict[str, Any],
            proposal: dict[str, Any], *, sentence_id: str,
            windows: Sequence[dict[str, int]] | None = None) -> dict[str, Any]:
    """One proposed alignment, located in both texts and checked. Never raises.

    Everything the model said is kept: a quotation that could not be found stays
    in the record as the model wrote it, beside the reason it did not resolve.
    """
    sentence = finding.get("sentence") or ""
    role = proposal.get("role")
    problems: list[str] = []
    operations: list[str] = []
    for name in proposal.get("operations") or []:
        if name in OPERATIONS:
            if name not in operations:
                operations.append(name)
        else:
            problems.append(f"unknown_operation:{name}")
            if "OTHER" not in operations:
                operations.append("OTHER")
    if not operations:
        operations = ["OTHER"]
        problems.append("no_operation_given")
    if role not in ROLES:
        problems.append(f"unknown_role:{role}")
        role = "predicate" if role is None else str(role)

    implicit = bool(proposal.get("implicit"))
    source_spans = [source_span(state, structure, quotation, windows=windows)
                    for quotation in proposal.get("source_quotations") or [] if quotation]
    sentence_spans = []
    for quotation in proposal.get("sentence_quotations") or []:
        if not quotation:
            continue
        found = locate_in_sentence(sentence, quotation)
        sentence_spans.append({"quotation": quotation, "start": found["start"],
                               "end": found["end"],
                               "text": sentence[found["start"]:found["end"]]
                               if found["start"] is not None else None,
                               "resolution": found})

    for span in source_spans:
        mode = span["resolution"]["mode"]
        if mode == "not_found":
            problems.append(f"source_span_not_in_article:{flatten(span['quotation'])[:60]}")
        elif mode == "fuzzy":
            problems.append("source_span_inexact")
        if span["start"] is not None and not span["resolution"].get("in_source_window"):
            # Rule 1 of the prompt: quote only from the text supplied for this
            # finding. Found elsewhere in the paper is a different claim.
            problems.append("outside_source_window")
    for span in sentence_spans:
        if span["resolution"]["mode"] == "not_found":
            problems.append(f"sentence_span_not_in_sentence:{flatten(span['quotation'])[:60]}")

    placed = [span for span in source_spans if span["start"] is not None]
    in_sentence = [span for span in sentence_spans if span["start"] is not None]
    if implicit and source_spans:
        problems.append("implicit_with_source_span")
    if not implicit and not placed:
        problems.append("no_source_span" if not source_spans else "no_source_span_resolved")
    if implicit and not (proposal.get("implicit_reason") or "").strip():
        problems.append("implicit_without_reason")
    # An alignment may legitimately have one side only: a role the sentence
    # added has no source span, and a hedge the sentence dropped has no
    # sentence span. Having neither aligns nothing.
    if not placed and not in_sentence:
        problems.append("no_span")
    elif not in_sentence:
        problems.append("nothing_in_the_sentence")

    # A COPY claims the article's own words. Checking it is one string compare,
    # and it is the single most valuable claim in the record, so it is checked.
    if set(operations) <= {"COPY"} and placed and in_sentence:
        source_text = flatten(" ".join(span["text"] or "" for span in placed))
        written = flatten(" ".join(span["text"] or span["quotation"] for span in in_sentence))
        if source_text != written:
            problems.append("copy_is_not_verbatim")

    evidence = evidence_class(operations)
    status = "valid"
    # A fabricated quotation, a span in neither text and an unknown role are
    # failures of the record itself; everything else needs a person's eye, not
    # a rejection.
    hard = ("source_span_not_in_article", "sentence_span_not_in_sentence", "no_source_span",
            "no_source_span_resolved", "unknown_role", "no_span")
    for problem in problems:
        if problem.split(":")[0] in hard:
            status = "invalid"
            break
    else:
        if problems:
            status = "unverified"
    record: dict[str, Any] = {
        "format": RECORD_FORMAT,
        "alignment_id": alignment_id(sentence_id, role, source_spans, sentence_spans),
        "sentence_id": sentence_id,
        "finding_id": finding.get("finding_id"),
        "role": role,
        "source_spans": source_spans,
        "sentence_spans": sentence_spans,
        "normalized_text": "interstitial_sentence",
        "operations": operations,
        "evidence_class": evidence,
        "implicit": implicit,
        "implicit_reason": (proposal.get("implicit_reason") or None) if implicit else None,
        "note": proposal.get("note") or None,
        "proposed_by": "llm",
        "status": status,
        "problems": sorted(set(problems)),
    }
    schema_problems = support.validate_against(record, RECORD_SCHEMA)
    if schema_problems:
        record["problems"] = sorted(set(record["problems"] +
                                        [f"schema:{m}" for m in schema_problems[:3]]))
        record["status"] = "invalid"
    return record


def evidence_class(operations: Iterable[str]) -> str:
    """The weakest claim the operations make, which is the one that counts.

    An alignment that both copies and infers is an inference: the inference is
    the part a person has to check, and averaging it away would be the whole
    failure this layer is meant to prevent.
    """
    classes = {OPERATIONS[name]["evidence"] for name in operations if name in OPERATIONS}
    for candidate in ("inferred", "unclassified", "explicated", "copied"):
        if candidate in classes:
            return candidate
    return "unclassified"


# --- the checks that span a whole sentence ------------------------------------------------

def guards(finding: dict[str, Any], records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The checks that only make sense over the whole sentence.

    A hedge in the source may be carried by the modality alignment rather than
    by the one whose span it sat in, so modality, negation, certainty and causal
    strengthening are judged against the sentence as a whole and the union of
    everything the alignments cite. Each returns what it saw, so a reviewer can
    disagree with the check rather than with a verdict.
    """
    sentence = finding.get("sentence") or ""
    cited = " ".join(span["text"] or span["quotation"]
                     for record in records for span in record["source_spans"])
    said, source = words(sentence), words(cited)
    declared = {name for record in records for name in record["operations"]}
    found: list[dict[str, Any]] = []

    lost = sorted(set(HEDGES) & source - said)
    if lost:
        found.append({"check": "modality_lost", "severity": "problem", "words": lost,
                      "message": "the source spans hedge with " + ", ".join(lost)
                                 + " and the sentence does not; a dropped hedge strengthens "
                                   "the claim"})
    added = sorted(set(CERTAINTY_WORDS) & said - source)
    if added:
        found.append({"check": "certainty_added",
                      "severity": "problem" if not (declared & set(INFERRING)) else "declared",
                      "words": added,
                      "message": "the sentence is more certain than the source spans ("
                                 + ", ".join(added) + ")"})
    negated_source, negated_said = negations(cited), negations(sentence)
    if negated_source and not negated_said:
        found.append({"check": "negation_dropped", "severity": "problem",
                      "words": negated_source,
                      "message": "the cited source spans deny something ("
                                 + ", ".join(negated_source) + ") and the sentence does not; a "
                                 "dropped negation reverses the claim"})
    elif negated_said and not negated_source:
        # Either the sentence denies something the article does not, or the
        # negation was never aligned. Both need a look, and the record cannot
        # tell them apart on its own.
        found.append({"check": "negation_unsourced", "severity": "problem",
                      "words": negated_said,
                      "message": "the sentence denies something (" + ", ".join(negated_said)
                                 + ") that no aligned source span denies; align the negation "
                                   "or check that the article states it"})
    associated = sorted(set(ASSOCIATION_WORDS) & source)
    causal = sorted(set(CAUSAL_MARKERS) & said - source)
    if associated and causal:
        found.append({"check": "causal_strengthening",
                      "severity": "problem" if not (declared & set(INFERRING)) else "declared",
                      "words": associated + causal,
                      "message": "the source spans state an association ("
                                 + ", ".join(associated) + ") and the sentence uses causal "
                                 "wording (" + ", ".join(causal) + ")"})
    if declared & {"GENERALIZE"}:
        found.append({"check": "generalization_declared", "severity": "declared", "words": [],
                      "message": "an alignment generalizes beyond its source spans"})
    if declared & {"INFER"}:
        found.append({"check": "inference_declared", "severity": "declared", "words": [],
                      "message": "an alignment asserts more than its source spans state"})
    return found


def coverage(finding: dict[str, Any], records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """How much of the sentence the alignments account for.

    A rule induction set wants sentences that are fully accounted for; a
    sentence with half of itself unaligned is a weaker example, and saying so is
    cheaper than discovering it later.
    """
    sentence = finding.get("sentence") or ""
    marked = [False] * len(sentence)
    for record in records:
        for span in record["sentence_spans"]:
            if span["start"] is None:
                continue
            for index in range(span["start"], min(span["end"], len(sentence))):
                marked[index] = True
    letters = [index for index, character in enumerate(sentence) if character.isalnum()]
    covered = sum(1 for index in letters if marked[index])
    return {"characters": len(sentence), "aligned_characters": sum(marked),
            "alphanumeric": len(letters), "aligned_alphanumeric": covered,
            "fraction": round(covered / len(letters), 3) if letters else 0.0,
            "unaligned": _gaps(sentence, marked)}


def _gaps(sentence: str, marked: list[bool]) -> list[str]:
    """The stretches of the sentence no alignment claims, for a reviewer to read."""
    out, start = [], None
    for index, flag in enumerate(marked):
        if not flag and start is None:
            start = index
        elif flag and start is not None:
            piece = sentence[start:index].strip()
            if len(piece) > 3:
                out.append(piece)
            start = None
    if start is not None:
        piece = sentence[start:].strip()
        if len(piece) > 3:
            out.append(piece)
    return out


def validate(finding: dict[str, Any], records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The envelope's validation: per-record statuses, the guards and the coverage."""
    checks = guards(finding, records)
    counts = {status: sum(1 for record in records if record["status"] == status)
              for status in STATUSES}
    classes = {name: sum(1 for record in records if record["evidence_class"] == name)
               for name in EVIDENCE_CLASSES}
    problems = [check for check in checks if check["severity"] == "problem"]
    status = "valid"
    if counts["invalid"]:
        status = "invalid"
    elif counts["unverified"] or problems:
        status = "unverified"
    if not records:
        status = "invalid"
    return {
        "version": ALIGN_VERSION, "status": status, "alignments": len(records),
        "by_status": counts, "by_evidence_class": classes,
        "by_role": {role: sum(1 for record in records if record["role"] == role)
                    for role in ROLES
                    if any(record["role"] == role for record in records)},
        "operations": sorted({name for record in records for name in record["operations"]}),
        "record_problems": sorted({problem.split(":")[0] for record in records
                                   for problem in record["problems"]}),
        "roles_absent": [role for role in ROLES
                         if not any(record["role"] == role for record in records)],
        "implicit": sum(1 for record in records if record["implicit"]),
        "inference_used": bool(classes["inferred"]),
        "checks": checks,
        "problems": [check["check"] for check in problems],
        "coverage": coverage(finding, records),
    }


# --- the envelope ------------------------------------------------------------------------

def envelope(state: dict[str, Any], finding: dict[str, Any], records: Sequence[dict[str, Any]],
             *, prompt: dict[str, Any] | None = None, model: dict[str, Any] | None = None,
             call: dict[str, Any] | None = None, error: str | None = None,
             previous: dict[str, Any] | None = None,
             draft: Any = None) -> dict[str, Any]:
    """A finding's alignments, with what proposed them and what checked them.

    Keyed to the wording it describes (`finding_revision`, `sentence_sha256`),
    so an edited sentence makes the alignments stale instead of silently
    describing a sentence that no longer exists. Earlier runs' raw proposals are
    kept, as the annotation envelope keeps its drafts.
    """
    drafts = list((previous or {}).get("drafts") or [])
    if draft is not None:
        drafts.append({"created": now(), "proposals": copy.deepcopy(draft)})
    return {
        "format": ALIGNMENT_FORMAT,
        "version": ALIGN_VERSION,
        "created": now(),
        "run_id": finding.get("run_id"),
        "finding_revision": finding.get("revision", 0),
        "sentence_sha256": corpus_text.text_sha256(finding.get("sentence") or ""),
        "text_sha256": ((state.get("corpus") or {}).get("document") or {}).get(
            "text", {}).get("sha256"),
        "proposed_by": "llm",
        "model": copy.deepcopy(model),
        "prompt": copy.deepcopy(prompt),
        "call": copy.deepcopy(call),
        "alignments": [copy.deepcopy(record) for record in records],
        "validation": validate(finding, records),
        "drafts": drafts,
        # A new set of proposals needs a new verdict: an acceptance of the
        # previous ones says nothing about these.
        "review": None,
        "error": error,
    }


def staleness(finding: dict[str, Any]) -> dict[str, Any]:
    """Whether a finding's alignments still describe its sentence.

    The only inputs are the sentence and the article text, so this is the whole
    rule: no model configuration, no schema release. An alignment of a wording
    nobody kept is not evidence about anything.
    """
    found = finding.get("alignments")
    if not isinstance(found, dict):
        return {"status": "none", "reasons": ["not aligned"]}
    if found.get("error"):
        return {"status": "failed", "reasons": [found["error"]]}
    reasons = []
    if found.get("finding_revision") != finding.get("revision", 0):
        reasons.append("the sentence was edited after these alignments")
    if found.get("sentence_sha256") != corpus_text.text_sha256(finding.get("sentence") or ""):
        reasons.append("the sentence's wording no longer matches these alignments")
    if reasons:
        return {"status": "stale", "reasons": sorted(set(reasons))}
    review = found.get("review") or {}
    validation = found.get("validation") or {}
    if review.get("decision") == "accepted" and \
            review.get("sentence_sha256") == found.get("sentence_sha256"):
        return {"status": "accepted", "reasons": []}
    if review.get("decision") == "rejected":
        return {"status": "rejected", "reasons": ["a reviewer rejected these alignments"]}
    return {"status": validation.get("status") or "unverified",
            "reasons": list(validation.get("problems") or [])}


def needs_alignment(finding: dict[str, Any]) -> bool:
    """Whether aligning this finding is worth a model call.

    An ignored sentence is not: the reviewer has set it aside. Everything else
    is, verified or not - an alignment is evidence about the extraction, and the
    extraction happened whether or not the wording was approved.
    """
    if finding.get("review") == "ignored":
        return False
    return staleness(finding)["status"] in ("none", "failed", "stale")


def review(finding: dict[str, Any], *, by: str, decision: str) -> dict[str, Any]:
    """A person's verdict on the proposals. Optional, and never required."""
    if decision not in ("accepted", "rejected", "pending"):
        raise ValueError("decision must be accepted, rejected or pending")
    found = finding["alignments"]
    if decision == "pending":
        found["review"] = None
    else:
        found["review"] = {"decision": decision, "by": by, "at": now(),
                           "sentence_sha256": found.get("sentence_sha256")}
    return found


# --- what the model is shown --------------------------------------------------------------

def source_text_for(state: dict[str, Any], structure: dict[str, Any], finding: dict[str, Any],
                    *, window: int = SOURCE_WINDOW) -> dict[str, Any]:
    """The stretch of article a finding's alignments may quote from.

    The paragraphs its passages sit in, plus a window either side, so a
    coreference antecedent in the sentence before is available to be cited and
    a quotation from somewhere else in the paper is not. Bounding what may be
    quoted is what makes "verbatim from the supplied source text" a checkable
    instruction rather than a hope.
    """
    text = structure["text"]
    spans = []
    for passage in corpus.passages_of(state, finding):
        if passage.get("start") is None:
            continue
        spans.append((passage["start"], passage["end"]))
    if not spans:
        single = (finding.get("source_span") or {}).get("text") or ""
        found = corpus_text.locate(text, single)
        if found["start"] is not None:
            spans.append((found["start"], found["end"]))
    if not spans:
        return {"text": "", "windows": []}
    windows: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        low, high = max(0, start - window), min(len(text), end + window)
        paragraph = corpus_text.unit_at(structure["paragraphs"], start, end)
        if paragraph:
            low, high = min(low, paragraph["start"]), max(high, paragraph["end"])
        if windows and low <= windows[-1][1]:
            windows[-1] = (windows[-1][0], max(windows[-1][1], high))
        else:
            windows.append((low, high))
    pieces = []
    for low, high in windows:
        pieces.append(f"[{section_label(structure, low, high)}]\n" + text[low:high])
    return {"text": "\n\n...\n\n".join(pieces),
            "windows": [{"start": low, "end": high} for low, high in windows]}


def section_label(structure: dict[str, Any], low: int, high: int) -> str:
    """Every section a window touches, not just the one it overlaps most.

    A window that spans a heading really does come from two sections, and
    labelling it with one of them would misdescribe where half of it sits.
    """
    touched = corpus_text.units_between(structure["sections"], low, high)
    names = [section.get("section") or section.get("heading") for section in touched]
    return ", ".join(name for name in names if name) or "article"


def items_for(state: dict[str, Any], structure: dict[str, Any],
              findings: Sequence[dict[str, Any]]) -> tuple[str, dict[str, list[dict[str, int]]]]:
    """The findings to align, and the windows each may quote from.

    Returns the block the prompt shows and, per finding, the exact character
    ranges that block was cut from, so the validation searches the same text the
    model read rather than the whole article.
    """
    items, windows = [], {}
    for finding in findings:
        source = source_text_for(state, structure, finding)
        windows[finding["finding_id"]] = source["windows"]
        items.append({"finding_id": finding["finding_id"],
                      "interstitial_sentence": finding.get("sentence"),
                      "kind": finding.get("kind"),
                      "attribution": finding.get("attribution"),
                      "source_text": source["text"]})
    return yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=100), windows


def roles_block() -> str:
    return "\n".join(f"- {name}: {description}" for name, description in ROLES.items())


def operations_block() -> str:
    return "\n".join(f"- {name} ({entry['evidence']}): {entry['use']}"
                     for name, entry in OPERATIONS.items())


def load_prompts(path: Path | str = DEFAULT_PROMPTS):
    from apps.interstitial.engine import warp_prompts
    return warp_prompts.load(path)


# --- the run ------------------------------------------------------------------------------

def align_chunk(caller: Any, state: dict[str, Any], structure: dict[str, Any],
                findings: Sequence[dict[str, Any]], *, prompts: Any = None,
                label: str = "") -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """One model call over a handful of findings. Returns proposals by finding id."""
    prompts = prompts or load_prompts()
    stage = prompts.stage("align")
    # The vocabularies are filled into the system prompt from the code's own
    # definitions, so the prompt and `ROLES`/`OPERATIONS` cannot drift apart.
    items, windows = items_for(state, structure, findings)
    variables = {"roles": roles_block(), "operations": operations_block(), "items": items}
    system = support.with_output_schema(
        support.fill(stage.system, {"roles": variables["roles"],
                                    "operations": variables["operations"]},
                     where="semantic alignment"), stage.schema)
    user = support.fill(stage.user, {"items": variables["items"]}, where="semantic alignment")
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    payload, info = caller.call("align", system, user, stage.schema, label)
    proposals: dict[str, list[dict[str, Any]]] = {}
    for proposal in payload.get("alignments") or []:
        proposals.setdefault(str(proposal.get("finding_id")), []).append(proposal)
    return proposals, {"prompt": prompt, "call": info, "raw": payload, "windows": windows}


def run(caller: Any, state: dict[str, Any], directory: Path, *,
        findings: Iterable[str] | None = None, refresh: bool = False, chunk: int = CHUNK,
        model: dict[str, Any] | None = None, prompts: Any = None,
        progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Propose, resolve and check alignments for a paper's findings, in place.

    Each chunk is saved by the caller as it returns, and a chunk that fails
    records the failure on its findings and leaves the others alone: alignment
    is evidence collection, so a partial result is worth keeping.
    """
    structure = corpus.load_structure(Path(directory), state)
    if structure is None:
        return {"version": ALIGN_VERSION, "error": "this paper has no converted text, so there "
                                                   "is nothing to align against",
                "aligned": 0, "findings": 0, "failed": 0}
    chosen = set(findings) if findings is not None else None
    todo = [finding for finding in state.get("findings") or []
            if (chosen is None or finding["finding_id"] in chosen)
            and (refresh or needs_alignment(finding))
            and finding.get("review") != "ignored"
            and (finding.get("sentence") or "").strip()]
    report: dict[str, Any] = {"version": ALIGN_VERSION, "findings": len(todo), "aligned": 0, "failed": 0,
              "alignments": 0, "by_status": {status: 0 for status in STATUSES},
              "problems": {}, "error": None}
    if not todo:
        return report
    batches = [todo[at:at + max(1, chunk)] for at in range(0, len(todo), max(1, chunk))]
    for number, batch in enumerate(batches, 1):
        progress(f"Aligning sentences {number} of {len(batches)} "
                 f"({', '.join(f['finding_id'] for f in batch)}).")
        try:
            proposals, info = align_chunk(caller, state, structure, batch, prompts=prompts,
                                          label=f"{state.get('id', '')}-align{number}")
        except Exception as exc:
            for finding in batch:
                finding["alignments"] = envelope(
                    state, finding, [], error=str(exc), model=model,
                    previous=finding.get("alignments")
                    if isinstance(finding.get("alignments"), dict) else None)
                report["failed"] += 1
            continue
        for finding in batch:
            sentence_id = corpus.sentence_id(corpus.doc_id_of(state),
                                             finding.get("run_id") or "", finding["finding_id"])
            mine = proposals.get(finding["finding_id"]) or []
            windows = (info.get("windows") or {}).get(finding["finding_id"])
            records = [resolve(state, structure, finding, proposal, sentence_id=sentence_id,
                               windows=windows)
                       for proposal in mine]
            previous = finding.get("alignments") if isinstance(finding.get("alignments"), dict) \
                else None
            found = envelope(state, finding, records, prompt=info["prompt"], model=model,
                             call=info["call"], previous=previous, draft=mine,
                             error=None if mine else "the model proposed no alignment for "
                                                     "this sentence")
            finding["alignments"] = found
            report["aligned"] += 1
            report["alignments"] += len(records)
            for record in records:
                report["by_status"][record["status"]] += 1
            for problem in found["validation"]["problems"]:
                report["problems"][problem] = report["problems"].get(problem, 0) + 1
    return report


# --- inspection ---------------------------------------------------------------------------

def display(state: dict[str, Any], finding: dict[str, Any],
            structure: dict[str, Any]) -> dict[str, Any]:
    """One finding's alignments as two texts and the spans to highlight in them.

    The browser gets offsets relative to the text it is given, so it only has to
    wrap characters in a mark - no offset arithmetic, no second copy of the
    article. Source spans are grouped into the paragraphs they fall in, which is
    also what makes cross-sentence evidence readable: two windows, two
    highlights, one role.
    """
    found = finding.get("alignments")
    sentence = finding.get("sentence") or ""
    if not isinstance(found, dict):
        return {"sentence": sentence, "sentence_spans": [], "windows": [], "alignments": [],
                "status": staleness(finding), "validation": None}
    text = structure["text"]
    records = found.get("alignments") or []
    wanted: list[tuple[int, int]] = []
    for record in records:
        for span in record["source_spans"]:
            if span["start"] is None:
                continue
            paragraph = corpus_text.unit_at(structure["paragraphs"], span["start"], span["end"])
            bounds = ((paragraph["start"], paragraph["end"]) if paragraph
                      else (max(0, span["start"] - 200), min(len(text), span["end"] + 200)))
            if bounds not in wanted:
                wanted.append(bounds)
    windows = []
    for start, end in sorted(wanted):
        spans = []
        for record in records:
            for span in record["source_spans"]:
                if span["start"] is None or not (start <= span["start"] < end):
                    continue
                spans.append({"alignment_id": record["alignment_id"], "role": record["role"],
                              "status": record["status"],
                              "evidence_class": record["evidence_class"],
                              "start": span["start"] - start, "end": span["end"] - start})
        windows.append({"start": start, "end": end, "text": text[start:end],
                        "section": section_label(structure, start, end),
                        "spans": sorted(spans, key=lambda span: span["start"])})
    sentence_spans = []
    for record in records:
        for span in record["sentence_spans"]:
            if span["start"] is None:
                continue
            sentence_spans.append({"alignment_id": record["alignment_id"],
                                   "role": record["role"], "status": record["status"],
                                   "evidence_class": record["evidence_class"],
                                   "start": span["start"], "end": span["end"]})
    return {
        "sentence": sentence,
        "sentence_spans": sorted(sentence_spans, key=lambda span: span["start"]),
        "windows": windows,
        "alignments": [{key: record[key] for key in
                        ("alignment_id", "role", "operations", "evidence_class", "implicit",
                         "implicit_reason", "note", "status", "problems")}
                       for record in records],
        "status": staleness(finding),
        "validation": found.get("validation"),
        "roles": ROLES, "operations": {name: entry["evidence"]
                                       for name, entry in OPERATIONS.items()},
    }


# --- export ------------------------------------------------------------------------------

def records_for(state: dict[str, Any], finding: dict[str, Any], *,
                sentence_id: str) -> list[dict[str, Any]]:
    """A finding's alignment records as the corpus exports them, one per line."""
    found = finding.get("alignments")
    if not isinstance(found, dict):
        return []
    shared = {"doc_id": corpus.doc_id_of(state), "paper_id": state.get("id"),
              "sentence_id": sentence_id, "finding_id": finding.get("finding_id"),
              "run_id": found.get("run_id"), "alignment_version": found.get("version"),
              "proposed_by": found.get("proposed_by"),
              "proposed_at": found.get("created"),
              "model": (found.get("model") or {}).get("model"),
              "prompt_id": (found.get("prompt") or {}).get("id"),
              "sentence_revision": found.get("finding_revision"),
              "reviewed": found.get("review"),
              "alignment_status": staleness(finding)["status"]}
    return [{**shared, **copy.deepcopy(record)} for record in found.get("alignments") or []]


def summary_for(finding: dict[str, Any]) -> dict[str, Any] | None:
    """The one-line account of a sentence's alignments, for its corpus record."""
    found = finding.get("alignments")
    if not isinstance(found, dict):
        return None
    validation = found.get("validation") or {}
    return {"version": found.get("version"), "status": staleness(finding)["status"],
            "alignments": validation.get("alignments", 0),
            "by_status": validation.get("by_status"),
            "by_evidence_class": validation.get("by_evidence_class"),
            "roles": sorted(validation.get("by_role") or {}),
            "operations": validation.get("operations"),
            "inference_used": validation.get("inference_used"),
            "problems": validation.get("problems"),
            "coverage": (validation.get("coverage") or {}).get("fraction"),
            "reviewed": (found.get("review") or {}).get("decision"),
            "error": found.get("error")}
