"""Extraction for the WARP path: atomic claims of the selected predicate group.

Shared by the web app (`pipeline.Pipeline.extract_warp`) and the command
line (`warp_cli.py extract`), so a finding means the same thing in both. The
model call uses the `extract` stage of `warp_mode_prompts.md`; everything after
it is code and costs nothing to re-run (`postprocess`).

What the code adds to each finding, never removing one:

- the quotation check against the whole converted article (exact, fuzzy,
  not found) and the section the quotation actually sits in;
- attribution flags: a cited finding is kept and marked, and a span that
  cites other work while claiming the authors' voice is flagged for a look;
- hedging checks both ways: a hedge in the quotation that the sentence lost,
  and a certainty word the sentence added;
- near-duplicates, flagged for a person (similarity cannot tell a sibling
  outcome from a repetition);
- an aim recorded as a result is flagged.

Section scope: in the web app the reviewer's section choice is the authority
and nothing is excluded after extraction. On the command line
`DEFAULT_SECTIONS` includes methods, because work carried out, resources used
and sites treated are reported there; the abstract is left out because it
restates the results.
"""
from __future__ import annotations

import copy
import difflib
import re
from collections import Counter
from typing import Any, Callable, Iterable

from apps.interstitial.engine import corpus, warp_prompts
from apps.interstitial.engine import model_support as support
from apps.interstitial.engine.extract_findings import (
    CERTAINTY_WORDS,
    build_article_text,
    section_of_span,
    section_overview,
    section_spans,
    split_sentences,
    verify_span,
)

CODE_VERSION = "warp-extract/3"
DEFAULT_SECTIONS = ("methods", "results", "discussion", "conclusion")
DUPLICATE_THRESHOLD = 0.90
SCOPE_EXEMPT_KINDS = ("aim",)
HEDGES = ("may", "might", "could", "suggest", "suggests", "suggested", "possibly", "perhaps",
          "appear", "appears", "appeared", "likely", "unlikely", "probably", "potentially",
          "seem", "seems", "seemed", "indicate", "indicates", "presumably", "putative")
# A span that names other work in the usual citation shapes.
CITATION = re.compile(r"\(([A-Z][A-Za-z'\-]+(?: et al\.?| and [A-Z][A-Za-z'\-]+)?,? (?:19|20)\d\d[a-z]?)"
                      r"(?:[;,] ?[^)]*)?\)|\b[A-Z][A-Za-z'\-]+ et al\.? \((?:19|20)\d\d[a-z]?\)")
KINDS = ("result", "null_result", "association", "mechanism", "prediction", "general_claim",
         "guidance", "method_report", "aim", "other")
OTHER_TOPIC = "other"


def topics(schema) -> tuple[str, ...]:
    """What a finding may also bear on: the release's predicate groups, and other."""
    return tuple(g.name for g in schema.groups) + (OTHER_TOPIC,)


def topic_lines(schema) -> str:
    """Each topic for the prompt: a group and the first sentence of its class."""
    lines = []
    for group in schema.groups:
        description = schema.class_description(group.statement_class) or group.name
        lines.append(f"- {group.name}: {re.split(r'(?<=[.!?])\s', description.strip(), 1)[0]}")
    lines.append(f"- {OTHER_TOPIC}: none of these")
    return "\n".join(lines)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def article_text(sections: list[tuple[str, str]], depths: list[int] | None,
                 include: Iterable[int] | None) -> tuple[str, list[dict[str, Any]]]:
    """The text to send, and a record of exactly which sections it holds.

    With a selection, the checkboxes are the authority, references included if
    they were left checked. Without one (the command line), every section but
    the reference list is sent and the scope is applied afterwards.
    """
    chosen = None if include is None else set(include)
    text = build_article_text(sections, chosen is not None, chosen, depths)
    record = [dict(index=entry["index"], heading=entry["heading"], section=entry["section"],
                   depth=entry["depth"], words=entry["words"])
              for entry in section_overview(sections, depths)
              if chosen is None or entry["index"] in chosen]
    return text, record


def group_description(predicate_group: str, schema=None) -> str:
    """Describe the requested sentence type from the same schema used for fitting."""
    if schema is None:
        from apps.warp.core.warp_adapter import open_schema
        schema = open_schema()
    group = schema.group(predicate_group)
    lines = [f"Predicate group: {group.name}", schema.class_description(group.statement_class)]
    if group.predicate_enum:
        lines.append("Relationships in this group:")
        for name, value in schema.enum_values(group.predicate_enum).items():
            lines.append(f"- {name}: {value.get('description') or name}")
    return "\n".join(lines)


def extract(caller: Any, sections: list[tuple[str, str]], depths: list[int] | None,
            include: Iterable[int] | None, citation: str, label: str = "",
            prompts: warp_prompts.WarpPrompts | None = None, *, predicate_group: str,
            schema=None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One model call over the chosen sections. Returns raw findings and the call record."""
    prompts = prompts or warp_prompts.load()
    stage = prompts.stage("extract")
    if schema is None:
        from apps.warp.core.warp_adapter import open_schema
        schema = open_schema()
    text, chosen = article_text(sections, depths, include)
    description = group_description(predicate_group, schema)
    # The topic vocabulary is the release's groups, so the output schema the
    # model is held to is filled in here rather than written in the prompt file.
    allowed = topics(schema)
    output = copy.deepcopy(stage.schema)
    output["properties"]["findings"]["items"]["properties"]["topics"]["items"] = {
        "enum": list(allowed)}
    system = support.with_output_schema(stage.system, output)
    variables = {"citation": citation, "full_text": text, "predicate_group": predicate_group,
                 "sentence_type": description, "topics": topic_lines(schema)}
    user = support.fill(stage.user, variables, where="warp extraction")
    # The exact prompt, recorded before the call: a run that fails still says
    # what it asked, and the corpus keeps the prompt that produced a sentence
    # rather than whichever version of the file is installed when it is read.
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    started = corpus.now()
    payload, info = caller.call("extract", system, user, output, label)
    return list(payload.get("findings") or []), {"call": info, "prompt_version": stage.stage_version,
                                                  "prompt": prompt,
                                                  "started_at": started,
                                                  "completed_at": corpus.now(),
                                                  "predicate_group": predicate_group,
                                                  "topics": list(allowed),
                                                  "sentence_type": description,
                                                  "sections_sent": chosen,
                                                  "characters_sent": len(text)}


def postprocess(findings: list[dict[str, Any]], markdown: str,
                scope: Iterable[str] | None = None,
                duplicate_threshold: float = DUPLICATE_THRESHOLD,
                allowed_topics: Iterable[str] | None = None) -> dict[str, Any]:
    """The code checks, in place, and a coverage summary. Idempotent.

    `allowed_topics` (the release's, from `topics`) drops a topic the model
    invented; without it any topic named by a string is kept."""
    allowed = None if allowed_topics is None else set(allowed_topics)
    doc_norm = support.normalize(markdown)
    sentences = [support.normalize(s) for s in split_sentences(markdown)]
    spans = section_spans(markdown)
    scope = tuple(scope) if scope is not None else None
    norms: list[str] = []
    for index, finding in enumerate(findings, 1):
        finding["finding_id"] = f"f{index}"
        finding.setdefault("original_sentence", finding.get("sentence", ""))
        finding.setdefault("review", "pending")
        finding.setdefault("revision", 0)
        finding.setdefault("annotation", None)
        finding["topics"] = [t for t in finding.get("topics") or []
                             if isinstance(t, str) and (allowed is None or t in allowed)
                             ] or [OTHER_TOPIC]
        span = finding.get("source_span") or {}
        quoted = span.get("text", "")
        status, ratio = verify_span(quoted, doc_norm, sentences)
        cited = str(span.get("section", "")).strip()
        resolved = section_of_span(quoted, markdown, spans)
        flags: list[str] = []
        if status not in ("exact", "fuzzy"):
            flags.append("source_span_not_in_article")
        elif status == "fuzzy":
            flags.append("source_span_inexact")
        if resolved and cited and resolved != cited:
            flags.append(f"section_from_span_is_{resolved}_not_{cited}")
        attribution = finding.get("attribution")
        if attribution == "cited":
            flags.append("attributed_to_cited_source")
            if not finding.get("cited_source"):
                flags.append("cited_source_not_named")
        elif CITATION.search(quoted):
            flags.append("quotation_cites_other_work")
        sentence_words, span_words = _words(finding.get("sentence", "")), _words(quoted)
        for hedge in sorted(set(HEDGES) & span_words - sentence_words):
            flags.append(f"hedge_not_in_sentence:{hedge}")
        for word in sorted(set(CERTAINTY_WORDS) & sentence_words - span_words):
            flags.append(f"certainty_word_not_in_source:{word}")
        if finding.get("kind") not in KINDS:
            flags.append(f"unknown_kind:{finding.get('kind')}")
        section = resolved or cited or None
        excluded = None
        # Aims sit in the introduction and are the study results' stated goals,
        # so the section scope never holds them back.
        if scope is not None and section not in scope and finding.get("kind") not in SCOPE_EXEMPT_KINDS:
            excluded = f"section_not_in_scope ({section or 'unstated'})"
        norms.append(support.normalize(finding.get("sentence", "")))
        best, twin = 0.0, None
        for earlier in range(index - 1):
            ratio_here = difflib.SequenceMatcher(None, norms[-1], norms[earlier]).ratio()
            if ratio_here > best:
                best, twin = ratio_here, findings[earlier]["finding_id"]
        checks = {"code_version": CODE_VERSION, "span_status": status, "span_match_ratio": ratio,
                  "section_cited": cited, "section_resolved": resolved, "section": section,
                  "flags": flags, "excluded": excluded}
        if twin and best >= duplicate_threshold:
            checks.update(near_duplicate_of=twin, near_duplicate_ratio=round(best, 3))
            flags.append(f"near_duplicate_of_{twin}")
        finding["checks"] = checks
    return summarize(findings, scope)


def summarize(findings: list[dict[str, Any]], scope: tuple[str, ...] | None) -> dict[str, Any]:
    kinds = Counter(f.get("kind", "?") for f in findings)
    topics = Counter(t for f in findings for t in f.get("topics") or [])
    sections = Counter((f.get("checks") or {}).get("section") or "unplaced" for f in findings)
    return {"code_version": CODE_VERSION, "findings": len(findings), "by_kind": dict(kinds),
            "by_topic": dict(topics), "by_section": dict(sections),
            "scope": list(scope) if scope is not None else "reviewer selection",
            "excluded": sum(1 for f in findings if (f.get("checks") or {}).get("excluded")),
            "span_not_found": sum(1 for f in findings
                                  if (f.get("checks") or {}).get("span_status") not in ("exact", "fuzzy")),
            "cited": sum(1 for f in findings if f.get("attribution") == "cited"),
            "near_duplicates": sum(1 for f in findings if (f.get("checks") or {}).get("near_duplicate_of"))}


def run(caller: Any, markdown: str, sections: list[tuple[str, str]], depths: list[int] | None,
        include: Iterable[int] | None, citation: str, *, label: str = "",
        scope: Iterable[str] | None = None, conversion: str = "flat",
        progress: Callable[[str], None] = lambda _: None,
        prompts: warp_prompts.WarpPrompts | None = None, predicate_group: str,
        schema=None) -> dict[str, Any]:
    """Extract and check: the record both the web app and the CLI store."""
    progress("Extracting findings.")
    findings, record = extract(caller, sections, depths, include, citation, label, prompts,
                               predicate_group=predicate_group, schema=schema)
    coverage = postprocess(findings, markdown, scope, allowed_topics=record["topics"])
    return {"findings": findings,
            "extraction": {"prompt_version": record["prompt_version"], "code_version": CODE_VERSION,
                           "prompt": record["prompt"],
                           "started_at": record["started_at"],
                           "completed_at": record["completed_at"],
                           "predicate_group": record["predicate_group"],
                           "sentence_type": record["sentence_type"],
                           "call": record["call"], "conversion": conversion,
                           "sections_synthesized": record["sections_sent"],
                           "characters_sent": record["characters_sent"],
                           "coverage": coverage}}
