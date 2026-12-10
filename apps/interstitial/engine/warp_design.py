"""The paper's study design record: how the study behind the sentences was done.

A sentence quotes a result; the design that result came from (the kind of
study, the treatments and their levels, the comparator, replication, timing,
site, the analysis) is usually written once, in Methods. A fit sees only the
sentence and its quotation, so without this record the fit has no basis for
an evidence line's kind of study, and a treatment level's unit or the
comparator are lost whenever the results sentence leaves them implicit.

One model call per paper (warp_mode_prompts.md, stage design) reads the
Methods sections and returns facts, each with a verbatim quotation the code
checks against the article. A person edits, leaves out and verifies them. Only
a verified record reaches the fit (`for_fit`) and its freshness inputs
(`review_state.verified_design`), so an
unverified or absent record changes nothing about a fit or its freshness.

Stored on the paper as `state["design"]` (format `interstitial-design/1`):

| field | meaning |
|---|---|
| `summary` | one sentence describing the study, editable |
| `facts` | `fact_id`, `aspect`, `text` (editable), `original_text`, `source_span`, `checks`, `included` |
| `review`, `revision`, `revisions` | pending/verified, bumped on every edit, the appended history |
| `prompt_version`, `code_version`, `prompt`, `call`, `model`, `sections_sent` | provenance of the run |
| `error` | why a run produced no record |

A rerun keeps the record it replaces in `state["design_history"]`.
"""
from __future__ import annotations

import copy
from typing import Any

from apps.interstitial.engine import corpus, review_state, warp_prompts
from apps.interstitial.engine import model_support as support
from apps.interstitial.engine.extract_findings import (
    build_article_text,
    section_overview,
    split_headed_sections,
    split_sentences,
    verify_span,
)

DESIGN_FORMAT = "interstitial-design/1"
CODE_VERSION = "warp-design/1"
TEXT_LIMIT = 4000
REVIEWS = ("pending", "verified")


def sections_for_design(markdown: str) -> tuple[list[tuple[str, str]], list[int], list[int]]:
    """The article's sections, their depths, and the indices to send.

    The Methods sections (as the heading classifier resolves them, subsections
    included). An article with none sends its body sections instead, so a
    paper whose methods sit under an unusual heading still gets a record.
    """
    headed = split_headed_sections(markdown)
    sections = [(heading, body) for heading, body, _ in headed]
    depths = [depth for _, _, depth in headed]
    overview = section_overview(sections, depths)
    chosen = [entry["index"] for entry in overview if entry["section"] == "methods"]
    if not chosen:
        chosen = [entry["index"] for entry in overview if entry["role"] in ("title", "body")]
    return sections, depths, chosen


def extract(caller: Any, markdown: str, *, citation: str = "", label: str = "",
            prompts: warp_prompts.WarpPrompts | None = None) -> dict[str, Any]:
    """One model call over the Methods; a new pending record, its quotations checked."""
    prompts = prompts or warp_prompts.load()
    stage = prompts.stage("design")
    sections, depths, chosen = sections_for_design(markdown)
    text = build_article_text(sections, keep_references=False, include=chosen, depths=depths)
    system = support.with_output_schema(stage.system, stage.schema)
    variables = {"citation": citation or "Uploaded article", "full_text": text}
    user = support.fill(stage.user, variables, where="warp design")
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    started = corpus.now()
    payload, info = caller.call("design", system, user, stage.schema, label)
    doc_norm = support.normalize(markdown)
    sentences = [support.normalize(s) for s in split_sentences(markdown)]
    facts = []
    for index, raw in enumerate(payload.get("facts") or [], 1):
        span = raw.get("source_span") or {}
        status, ratio = verify_span(str(span.get("text", "")), doc_norm, sentences)
        text_of = " ".join(str(raw.get("text", "")).split())[:TEXT_LIMIT]
        facts.append({"fact_id": f"d{index}", "aspect": str(raw.get("aspect", "other")),
                      "text": text_of, "original_text": text_of,
                      "source_span": {"text": str(span.get("text", "")),
                                      "section": str(span.get("section", ""))},
                      "checks": {"span_status": status, "span_match_ratio": ratio},
                      "included": True})
    summary = " ".join(str(payload.get("summary", "")).split())[:TEXT_LIMIT]
    return {"format": DESIGN_FORMAT, "code_version": CODE_VERSION,
            "prompt_version": stage.stage_version, "prompt": prompt, "call": info,
            "started_at": started, "completed_at": corpus.now(),
            "sections_sent": [{"index": i, "heading": sections[i][0]} for i in chosen],
            "characters_sent": len(text), "summary": summary, "original_summary": summary,
            "facts": facts, "review": "pending", "revision": 0, "revisions": [], "error": None}


def failed(error: str) -> dict[str, Any]:
    """A run that produced no record, kept so the page can say why."""
    return {"format": DESIGN_FORMAT, "code_version": CODE_VERSION, "error": error,
            "summary": "", "facts": [], "review": "pending", "revision": 0, "revisions": []}


def update(design: dict[str, Any], body: dict[str, Any], *, by: str) -> None:
    """A person's edits and decision, in place. Raises ValueError on a bad request.

    Any change to the wording or to what is left out makes a verified record
    pending again, as editing a sentence does. Every change is appended to
    `revisions`; nothing is overwritten without a record of what it was.
    """
    if not isinstance(design, dict) or design.get("format") != DESIGN_FORMAT or design.get("error"):
        raise ValueError("This paper has no study design record to edit.")
    before = copy.deepcopy({"summary": design.get("summary"),
                            "facts": [{k: f.get(k) for k in ("fact_id", "text", "included")}
                                      for f in design["facts"]]})
    if "summary" in body:
        summary = body["summary"]
        if not isinstance(summary, str) or len(summary) > TEXT_LIMIT:
            raise ValueError(f"The summary must be text of at most {TEXT_LIMIT} characters.")
        design["summary"] = " ".join(summary.split())
    by_id = {fact["fact_id"]: fact for fact in design["facts"]}
    for edit in body.get("facts") or []:
        if not isinstance(edit, dict) or edit.get("fact_id") not in by_id:
            raise ValueError("Unknown design fact.")
        fact = by_id[edit["fact_id"]]
        if "text" in edit:
            text = edit["text"]
            if not isinstance(text, str) or not text.strip() or len(text) > TEXT_LIMIT:
                raise ValueError(f"A design fact must contain between 1 and {TEXT_LIMIT} "
                                 "characters; leave it out instead of emptying it.")
            fact["text"] = " ".join(text.split())
        if "included" in edit:
            if not isinstance(edit["included"], bool):
                raise ValueError("`included` must be true or false.")
            fact["included"] = edit["included"]
    after = {"summary": design.get("summary"),
             "facts": [{k: f.get(k) for k in ("fact_id", "text", "included")}
                       for f in design["facts"]]}
    if after != before:
        design["revision"] = design.get("revision", 0) + 1
        design["review"] = "pending"
        corpus.log_revision(design, action="corrected", agent="human", by=by,
                            before=before, after=after, status="corrected")
    decision = body.get("review")
    if decision is not None:
        if decision not in REVIEWS:
            raise ValueError("Unknown review decision.")
        if decision == "verified" and not design.get("summary") and not any(
                fact.get("included") for fact in design["facts"]):
            raise ValueError("Keep a summary or at least one fact before verifying.")
        if decision != design.get("review"):
            design["review"] = decision
            corpus.log_revision(design, action="verified" if decision == "verified" else "reset",
                                agent="human", by=by,
                                status=corpus.sentence_review_status(decision))


def for_fit(state: dict[str, Any]) -> str:
    """The verified design as the fit prompt shows it."""
    design = review_state.verified_design(state)
    if design is None:
        return "None verified for this paper."
    lines = [f"Summary: {design['summary']}"] if design["summary"] else []
    for fact in design["facts"]:
        lines.append(f"- {fact['aspect'].replace('_', ' ')}: {fact['text']}"
                     + (f' (source: "{fact["quotation"]}")' if fact["quotation"] else ""))
    return "\n".join(lines)
