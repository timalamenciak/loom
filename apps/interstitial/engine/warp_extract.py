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
- an aim recorded as a result is flagged;
- the statement shape: a missing reading (`triple`), a relationship outside
  the selected group, a subject or object that lists several things, and a
  sentence that reports reasoning ("indicated that", "because") rather than
  one statement are flagged, so a person can split it;
- a list of values ("at 7, 9 and 11 ramets/m2") anywhere in the sentence is
  flagged too, and `suggest_split` proposes one sentence per value. Only a
  person splits: the suggestion is computed from the current wording and
  shown, never applied.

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
from apps.warp.core import policy

CODE_VERSION = "warp-extract/5"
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
# A sentence that reports how a claim was reached usually holds two statements
# (the observation and the inference) and is flagged for a person to split.
REASONING = ("indicated that", "indicates that", "indicating that", "means that", "meant that",
             "showed that", "shows that", "demonstrated that", "found that", "because")
# Several things joined in one role: "B, C and D", "B and C", "B or C".
SHAPE_FLAGS = ("triple_missing", "predicate_not_in_group", "subject_lists_several",
               "object_lists_several", "reasoning_phrase", "value_list")
LISTED = re.compile(r",[^,]+,|,\s*(?:and|or)\s|\s(?:and|or|as well as)\s", re.IGNORECASE)
# A list of numbers: "7, 9, 11, 15, and 20", "2016 and 2017", "5, 10, 20". A
# comma must be followed by a space, so "1,000" is one number, and a list must
# end with and/or or have three items, so "df = 1, 20" is not one.
SPLIT_RULE = "value-list-split/1"
_NUMBER = r"[-\u2212]?\d+(?:\.\d+)?"
VALUE_LIST = re.compile(
    rf"(?<![\w.,\u2212-])(?:{_NUMBER}(?:\s*,\s+{_NUMBER})*\s*,?\s+(?:and|or)\s+{_NUMBER}"
    rf"|{_NUMBER}(?:\s*,\s+{_NUMBER}){{2,}})(?![\d]|[.,]\d)")
# What a list must not follow: a range ("between 7 and 20") is one condition,
# and figure, table or equation numbers are references, not values.
NOT_A_LIST_AFTER = re.compile(
    r"(?:\bbetween|\bfrom|\b(?:fig(?:ure)?s?|tables?|appendi(?:x|ces)|eqs?|equations?|"
    r"refs?|references?|sections?)\.?)\s*$", re.IGNORECASE)
RESPECTIVELY = re.compile(r",?\s*\brespectively\b", re.IGNORECASE)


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
    # The shape of one statement, from the release: the parts every sentence
    # names, then the qualifiers this group adds to the frame's statement
    # (place, time and conditions are shared, and the system prompt asks for them).
    shared = {view.name for view in schema.authoring_slots(policy.STATEMENT_CLASS)}
    slots = schema.authoring_slots(group.statement_class)
    required = [view for view in slots if view.required]
    own = [view for view in slots if not view.required and view.name not in shared]
    lines.append("One statement of this group has:")
    lines += [f"- {view.name}: {_first_sentence(view.description)}" for view in required]
    if own:
        lines.append("and may also carry, when the source gives them:")
        lines += [f"- {view.name}: {_first_sentence(view.description)}" for view in own]
    return "\n".join(lines)


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", " ".join(str(text or "").split()), maxsplit=1)[0]


DEFAULT_CITED_INSTRUCTION = (
    "Focus on this study's own empirical findings (authors_data) and direct site-level "
    "inferences from this study's data (authors_claim). Omit claims that solely report "
    "other studies' findings or general textbook mechanisms credited to citations."
)
INCLUDE_CITED_INSTRUCTION = (
    "Include claims attributed to cited literature as well as this study's own findings; "
    "always mark cited claims with attribution 'cited' and name the cited work in cited_source."
)


def extract(caller: Any, sections: list[tuple[str, str]], depths: list[int] | None,
            include: Iterable[int] | None, citation: str, label: str = "",
            prompts: warp_prompts.WarpPrompts | None = None, *, predicate_group: str,
            schema=None, design_context: str = "", include_cited: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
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
    items = output["properties"]["findings"]["items"]["properties"]
    items["topics"]["items"] = {"enum": list(allowed)}
    predicates = list(schema.group(predicate_group).predicates)
    if predicates:
        items["triple"]["properties"]["predicate"] = {"enum": predicates}
    system = support.with_output_schema(stage.system, output)
    variables = {
        "citation": citation,
        "full_text": text,
        "predicate_group": predicate_group,
        "sentence_type": description,
        "topics": topic_lines(schema),
        "design_context": design_context or "None verified yet (use Methods sections if included).",
        "cited_instruction": INCLUDE_CITED_INSTRUCTION if include_cited else DEFAULT_CITED_INSTRUCTION,
    }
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
                                                  "include_cited": include_cited,
                                                  "topics": list(allowed),
                                                  "predicates": predicates,
                                                  "sentence_type": description,
                                                  "sections_sent": chosen,
                                                  "characters_sent": len(text)}


def postprocess(findings: list[dict[str, Any]], markdown: str,
                scope: Iterable[str] | None = None,
                duplicate_threshold: float = DUPLICATE_THRESHOLD,
                allowed_topics: Iterable[str] | None = None,
                allowed_predicates: Iterable[str] | None = None) -> dict[str, Any]:
    """The code checks, in place, and a coverage summary. Idempotent.

    `allowed_topics` (the release's, from `topics`) drops a topic the model
    invented; without it any topic named by a string is kept.
    `allowed_predicates` (the selected group's) flags a reading whose
    relationship is not one of them; without it any relationship passes."""
    allowed = None if allowed_topics is None else set(allowed_topics)
    predicates = None if allowed_predicates is None else set(allowed_predicates)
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
        # The model may copy the whole "[SECTION: results | heading: ...]"
        # marker; the section is its first part.
        cited = re.sub(r"^\[?SECTION:\s*", "", str(span.get("section", "")).strip(),
                       flags=re.IGNORECASE).split("|")[0].strip(" ]")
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
        flags += shape_flags(finding, predicates)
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


def shape_flags(finding: dict[str, Any], predicates: set[str] | None) -> list[str]:
    """Signs that a sentence holds more than one statement. Advice, never edits."""
    flags = []
    triple = finding.get("triple")
    if not isinstance(triple, dict) or not all(
            str(triple.get(part) or "").strip() for part in ("subject", "predicate", "object")):
        flags.append("triple_missing")
    else:
        if predicates is not None and triple["predicate"] not in predicates:
            flags.append(f"predicate_not_in_group:{triple['predicate']}")
        for part in ("subject", "object"):
            if LISTED.search(str(triple[part])):
                flags.append(f"{part}_lists_several")
    sentence = " ".join(str(finding.get("sentence", "")).lower().split())
    for phrase in REASONING:
        if re.search(rf"\b{phrase}\b", sentence):
            flags.append(f"reasoning_phrase:{phrase}")
    for found in value_lists(str(finding.get("sentence", ""))):
        flags.append("value_list:" + ", ".join(found["values"]))
    return flags


def value_lists(sentence: str) -> list[dict[str, Any]]:
    """The lists of values in a sentence: where each sits and its values."""
    out = []
    for match in VALUE_LIST.finditer(sentence):
        if NOT_A_LIST_AFTER.search(sentence[:match.start()]):
            continue
        values = re.findall(_NUMBER, match.group(0))
        if len(values) >= 2:
            out.append({"start": match.start(), "end": match.end(), "values": values})
    return out


def suggest_split(sentence: str) -> dict[str, Any] | None:
    """One sentence per value of the sentence's list, or None.

    A single list gives one sentence per value. Several lists split together
    only when they are parallel: the same length and the sentence says
    "respectively" (the word is dropped from each part). Anything else is left
    to the person, who sees the flag. A suggestion, never an edit: the wording
    of each part ("densities of 7 ramets/m2") is for the person to fix.
    """
    lists = value_lists(sentence)
    if not lists:
        return None
    respectively = RESPECTIVELY.search(sentence)
    if len(lists) > 1 and not (respectively and len({len(f["values"]) for f in lists}) == 1):
        return None
    if len(lists) == 1 and respectively:
        return None  # its partner list is words, which code does not split
    parts = []
    for index in range(len(lists[0]["values"])):
        text = sentence
        for found in reversed(lists):
            text = text[:found["start"]] + found["values"][index] + text[found["end"]:]
        if respectively:
            text = RESPECTIVELY.sub("", text, count=1)
        parts.append(" ".join(text.split()))
    return {"rule": SPLIT_RULE, "values": [found["values"] for found in lists],
            "sentences": parts}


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
            "near_duplicates": sum(1 for f in findings if (f.get("checks") or {}).get("near_duplicate_of")),
            "shape_flagged": sum(1 for f in findings
                                 if any(flag in SHAPE_FLAGS or flag.split(":")[0] in SHAPE_FLAGS
                                        for flag in (f.get("checks") or {}).get("flags") or []))}


def run(caller: Any, markdown: str, sections: list[tuple[str, str]], depths: list[int] | None,
        include: Iterable[int] | None, citation: str, *, label: str = "",
        scope: Iterable[str] | None = None, conversion: str = "flat",
        progress: Callable[[str], None] = lambda _: None,
        prompts: warp_prompts.WarpPrompts | None = None, predicate_group: str,
        schema=None, design_context: str = "", include_cited: bool = False) -> dict[str, Any]:
    """Extract and check: the record both the web app and the CLI store."""
    progress("Extracting findings.")
    findings, record = extract(caller, sections, depths, include, citation, label, prompts,
                               predicate_group=predicate_group, schema=schema,
                               design_context=design_context, include_cited=include_cited)
    coverage = postprocess(findings, markdown, scope, allowed_topics=record["topics"],
                           allowed_predicates=record["predicates"] or None)
    return {"findings": findings,
            "extraction": {"prompt_version": record["prompt_version"], "code_version": CODE_VERSION,
                           "prompt": record["prompt"],
                           "started_at": record["started_at"],
                           "completed_at": record["completed_at"],
                           "predicate_group": record["predicate_group"],
                           "include_cited": record.get("include_cited", False),
                           "sentence_type": record["sentence_type"],
                           "call": record["call"], "conversion": conversion,
                           "sections_synthesized": record["sections_sent"],
                           "characters_sent": record["characters_sent"],
                           "coverage": coverage}}
