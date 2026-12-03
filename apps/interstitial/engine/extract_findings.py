#!/usr/bin/env python3
"""Extract interstitial findings sentences from an ecological research article.

Pipeline:  PDF --docling--> sectioned markdown --Claude--> structured claims
           --> validation --> claims.json + claims.csv

Usage:
    python manage.py interstitial extract_findings paper.pdf
    python manage.py interstitial extract_findings paper.pdf -o out/ --effort max
    python manage.py interstitial extract_findings paper.pdf --dry-run      # convert only, no API call

Requires ANTHROPIC_API_KEY in the environment (see README.md).
"""

from __future__ import annotations

import argparse
import csv
import difflib
import inspect
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 64000
SPAN_FUZZY_THRESHOLD = 0.85
DUPLICATE_THRESHOLD = 0.95


# --------------------------------------------------------------------------- #
# Schema                                                                      #
# --------------------------------------------------------------------------- #

class InterventionComponent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    taxon: str | None = None
    rate: str | None = None


class OutcomePool(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target_taxa: str | None = None
    excluded_taxa: str | None = None
    sampling_unit: str | None = None
    nativeness_basis: str | None = None


class Statistics(BaseModel):
    """Statistics stay as reported - never coerced to numbers (rule 8)."""
    model_config = ConfigDict(extra="ignore")
    estimate: Any = None
    interval: Any = None
    p: Any = None
    test: Any = None
    model_comparison: Any = None


class SourceSpan(BaseModel):
    model_config = ConfigDict(extra="ignore")
    section: str
    text: str


class Claim(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sentence: str
    subject: str
    predicate: str
    object: str
    direction: Literal["increase", "decrease", "no_effect", "other"]
    negated: bool = False
    # Checked against the schema's ScopeEnum in validate_claim, not here, so an
    # off-vocabulary value is flagged on the claim rather than rejecting it.
    scope: str
    causal_language: str | None = None
    comparator: str | None = None
    ecosystem_context: str | None = None
    location: str | None = None
    temporal_extent: str | None = None
    moderators: list[str] = Field(default_factory=list)
    intervention_components: list[InterventionComponent] = Field(default_factory=list)
    outcome_pool: OutcomePool = Field(default_factory=OutcomePool)
    study_design: str | None = None
    statistics: Statistics = Field(default_factory=Statistics)
    source_span: SourceSpan
    extractor_note: str | None = None


CLAIM_FIELDS = set(Claim.model_fields)


# --------------------------------------------------------------------------- #
# Step 1 - PDF to sectioned text                                              #
# --------------------------------------------------------------------------- #

# Where a conversion gets its heading levels from. docling's PDF pipeline gives
# every heading level 1 - its layout model sees that a line is a heading, not
# what rank it holds - so nesting has to be recovered, and these differ in where
# they look for it.
HEADING_MODES = ("flat", "docling", "font", "docling+font")

# Font names carry the weight and slant that the PDF span flags often do not:
# the headings in Murphy 2005 all report flags=4 (serifed) whatever their face,
# while the names separate AdvP6EC5 from the italic AdvPSTIM10-I cleanly.


class ConverterUnavailable(RuntimeError):
    """The PDF front end is not installed. Carries the command that fixes it."""


def docling_converter(heading_levels: str = "flat"):
    """A DocumentConverter set up for one heading-level mode."""
    try:
        from docling.document_converter import DocumentConverter
    except ImportError as exc:
        raise ConverterUnavailable(
            "docling is not installed, so a PDF cannot be converted. Install the "
            'PDF front end with `pip install -e ".[pdf]"`, or start from text that '
            "has already been converted.") from exc
    if heading_levels not in HEADING_MODES:
        raise ValueError(f"Unknown heading level mode: {heading_levels}")
    if heading_levels in ("flat", "font"):
        return DocumentConverter()
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        HeadingHierarchyOptions,
        PdfPipelineOptions,
    )
    from docling.document_converter import PdfFormatOption
    options = PdfPipelineOptions()
    options.heading_hierarchy_options = HeadingHierarchyOptions(enabled=True)
    return DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def pdf_line_styles(pdf_path: Path) -> dict[str, tuple[float, str]]:
    """The type size and face of each line of the PDF, keyed by its text.

    Read from the PDF rather than from docling's output: the size a journal set
    a heading in is the one fact about its rank that is actually on the page.
    The first occurrence of a repeated line wins, which is what running heads
    and page numbers mostly are.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise ConverterUnavailable(
            "PyMuPDF is not installed, so the type each heading is set in cannot "
            'be read. Install the PDF front end with `pip install -e ".[pdf]"`, or '
            "use `--heading-levels docling` or `flat`, which do not read the "
            "fonts.") from exc

    styles: dict[str, tuple[float, str]] = {}
    with fitz.open(pdf_path) as document:
        for page in document:
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    spans = line.get("spans") or []
                    if not spans:
                        continue
                    text = normalize("".join(span["text"] for span in spans))
                    if text and text not in styles:
                        styles[text] = (round(spans[0]["size"], 1), spans[0]["font"])
    return styles


def is_flat(document) -> bool:
    """True when every heading in the document sits at the same level."""
    from docling_core.types.doc.document import SectionHeaderItem
    levels = {item.level for item in document.texts
              if isinstance(item, SectionHeaderItem)}
    return len(levels) < 2


def relevel_headings(document, pdf_path: Path, max_level: int = 6) -> int:
    """Rank docling's section headers by the type they are set in, in place.

    Size decides first, because size is what a journal varies between a section
    and its subsections: 9.5pt against 8.0pt in Murphy 2005, 11pt against 10pt
    in the Springer paper. Where two ranks share a size, the face separates
    them, and the face carrying more headings is taken to be the shallower one -
    which is what tells Murphy's real 8.0pt subsections from the italic 8.0pt
    table row docling mistook for a heading. Returns how many were ranked.
    """
    from docling_core.types.doc.document import SectionHeaderItem
    styles = pdf_line_styles(Path(pdf_path))
    headings = [item for item in document.texts
                if isinstance(item, SectionHeaderItem)]
    measured = {}
    for item in headings:
        style = styles.get(normalize(item.text or ""))
        if style:
            measured[id(item)] = style
    if len(set(measured.values())) < 2:
        return 0  # one style, or none readable: a level would be invented
    counts = Counter(measured.values())
    order = sorted(counts, key=lambda style: (-style[0], -counts[style], style[1]))
    level_of = {style: min(rank, max_level) for rank, style in enumerate(order, 1)}
    # A heading whose line could not be found in the PDF - wrapped, respaced, or
    # lifted out of a table - would otherwise keep docling's level 1 and so rank
    # above every heading that was measured. Give it the commonest level
    # instead, which reads it as an ordinary section rather than promoting it.
    ordinary = level_of[counts.most_common(1)[0][0]]
    for item in headings:
        item.level = level_of[measured[id(item)]] if id(item) in measured else ordinary
    return len(measured)


def conversion_path(base: Path, heading_levels: str) -> Path:
    """Where one mode's conversion is cached, given the path `flat` uses.

    `flat` keeps the name it has always had, so existing `.docling.md` caches
    stay valid and the documented trick of copying them between runs still
    works. Every other mode gets a name of its own, so changing the mode
    re-converts instead of handing back the previous mode's headings.
    """
    if heading_levels == "flat":
        return base
    return base.with_suffix(f".{heading_levels.replace('+', '-')}{base.suffix}")


def convert_pdf(pdf_path: Path, cache_path: Path, refresh: bool = False,
                heading_levels: str = "flat") -> str:
    """Convert a PDF to markdown with docling, caching the result next to the outputs.

    `heading_levels` picks where section nesting comes from: `flat` leaves
    docling's own output alone, `docling` turns on its heading-hierarchy stage
    (bookmarks, then outline numbering, then font style), `font` ranks the
    headings by the type they are set in, and `docling+font` runs the font pass
    only when docling's stage left every heading on one level.
    """
    if cache_path.exists() and not refresh:
        print(f"[1/5] using cached conversion {cache_path.name}", flush=True)
        return cache_path.read_text(encoding="utf-8")

    print(f"[1/5] converting {pdf_path.name} with docling "
          f"(heading levels: {heading_levels}; first run loads models)...", flush=True)
    result = docling_converter(heading_levels).convert(str(pdf_path))
    document = result.document
    if heading_levels == "font" or (heading_levels == "docling+font" and is_flat(document)):
        ranked = relevel_headings(document, pdf_path)
        print(f"      font post-pass ranked {ranked} headings", flush=True)
    markdown = document.export_to_markdown()
    cache_path.write_text(markdown, encoding="utf-8")
    print(f"      wrote {cache_path.name} ({len(markdown):,} chars)", flush=True)
    return markdown


HEADING_LINE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$", re.MULTILINE)


def split_headed_sections(markdown: str) -> list[tuple[str, str, int]]:
    """(heading, body, depth) per section: the one place the split happens.

    split_sections and section_depths are both views of this, so a depth cannot
    drift out of step with the section it belongs to. It could: a document whose
    content starts before its first heading gains a synthetic "Front matter"
    section with no heading line of its own, and counting hashes separately then
    shifts every depth by one.

    Headings with no body are kept: docling usually renders the article title as
    one, and dropping it would hide the title from the model.
    """
    sections: list[tuple[str, str, int]] = []
    heading = "Front matter"
    depth = 0  # the synthetic section has no heading line to count
    buffer: list[str] = []

    def flush() -> None:
        body = "\n".join(buffer).strip()
        # Keep an empty-bodied real heading, but not the synthetic placeholder.
        if body or heading != "Front matter":
            sections.append((heading, body, depth))

    for line in markdown.splitlines():
        match = HEADING_LINE.match(line)
        if match:
            flush()
            depth = len(match.group(1))
            heading = match.group(2)
            buffer = []
        else:
            buffer.append(line)

    flush()
    # Front matter sits above every heading, so it takes the shallowest depth
    # rather than a zero that would read as a level of its own.
    found = [value for _, _, value in sections if value]
    top = min(found) if found else 1
    return [(name, body, value or top) for name, body, value in sections]


def split_sections(markdown: str) -> list[tuple[str, str]]:
    """Split markdown into (heading, body) pairs on ATX headings."""
    return [(heading, body) for heading, body, _ in split_headed_sections(markdown)]


def section_depths(markdown: str) -> list[int]:
    """The heading depth of each section, one per entry split_sections returns.

    One `#` per level, so this is the rank the conversion assigned. All equal
    means it recovered no nesting, which is what `flat` always gives.
    """
    return [depth for _, _, depth in split_headed_sections(markdown)]


def title_index(sections: list[tuple[str, str]]) -> int | None:
    """Where the article title sits: the first heading with no body of its own.

    Not always index 0. docling 2.151 emits an image placeholder above the
    title, which gives the split a synthetic "Front matter" section in front of
    it; reading index 0 then finds that placeholder, decides the document has no
    title, and the citation silently becomes "Uploaded article".
    """
    for index, (heading, body) in enumerate(sections):
        if heading == "Front matter":
            continue
        return index if not body else None
    return None


def document_title(sections: list[tuple[str, str]]) -> str | None:
    """The article title, if the conversion produced one."""
    index = title_index(sections)
    return sections[index][0] if index is not None else None


def is_reference_section(heading: str) -> bool:
    norm = normalize(heading)
    return any(key in norm for key in
               ("reference", "literature cited", "bibliograph", "works cited"))


# Heading keyword -> DocumentSectionEnum key. The first hit wins, so the
# findings sections are tested before methods: "Results and Analyses" is results,
# while a bare "Analyses" falls through to methods.
SECTION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"abstract|summary", "abstract"),
    (r"introduction|background", "introduction"),
    (r"result|finding", "results"),
    (r"discussion", "discussion"),
    (r"conclusion|implication|synthesis", "conclusion"),
    # `material` on its own matched "Effects of Cover Materials and Woody Debris
    # on Soil Properties", a results subsection, and sent most of a paper's
    # results to methods. It only means methods next to a methods word.
    (r"method|materials and methods|study (site|area|system|material)|"
     r"experimental design|analys|variables measured|measurement|"
     r"data collection|sampling|protocol",
     "methods"),
    (r"supplement|appendix|supporting information", "supplementary"),
)

# Headings that end a paper rather than continue it, so they inherit nothing.
FRONT_AND_BACK_MATTER = (
    r"acknowledg|author contribution|funding|conflict of interest|"
    r"data availability|competing interest|ethic|orcid|correspond"
)


def classify_section(heading: str) -> str | None:
    """Map a real article heading onto a DocumentSectionEnum key."""
    norm = normalize(heading)
    for pattern, key in SECTION_PATTERNS:
        if re.search(pattern, norm):
            return key
    return None


def resolve_sections(sections: list[tuple[str, str]],
                     depths: list[int] | None = None) -> list[str | None]:
    """A section key per heading, letting a subsection inherit from its parent.

    With real heading depths, a subsection inherits from the nearest heading
    above it that is genuinely shallower, which is what nesting means. Without
    them - a flat conversion, where every heading is `##` - position is all
    there is: in Brown2014 the two results subsections carrying most of the
    findings sit between "Results" and "Discussion" and map to nothing of their
    own, so an unmapped heading inherits the last one that did map.

    `depths` that are all equal are no depths at all, so they fall back to the
    positional rule rather than silently stopping every subsection inheriting.
    Front and back matter inherits nothing either way, to stop "Acknowledgments"
    becoming part of the conclusion.
    """
    nested = bool(depths) and len(set(depths)) > 1
    keys: list[str | None] = []
    carried: str | None = None
    stack: list[tuple[int, str]] = []  # (depth, key) of enclosing sections
    for index, (heading, _) in enumerate(sections):
        own = classify_section(heading)
        ends_the_paper = (re.search(FRONT_AND_BACK_MATTER, normalize(heading))
                          or is_reference_section(heading))
        if nested:
            depth = depths[index]
            while stack and stack[-1][0] >= depth:
                stack.pop()
            if ends_the_paper:
                keys.append(None)
                continue
            key = own or (stack[-1][1] if stack else None)
            if own:
                stack.append((depth, own))
            keys.append(key)
        elif own:
            carried = own
            keys.append(own)
        elif ends_the_paper:
            carried = None
            keys.append(None)
        else:
            keys.append(carried)
    return keys


def section_spans(markdown: str) -> list[tuple[int, int, str | None]]:
    """(start, end, section key) for each heading's region of the raw markdown.

    Lets a finding's section be read from where its quoted span actually sits,
    which is a fact about the text, rather than taken from what the model said.
    """
    heads = [(m.start(), m.group(2), len(m.group(1)))
             for m in HEADING_LINE.finditer(markdown)]
    if not heads:
        return [(0, len(markdown), None)]
    keys = resolve_sections([(heading, "") for _, heading, _ in heads],
                            [depth for _, _, depth in heads])
    bounds = [start for start, _, _ in heads] + [len(markdown)]
    return [(bounds[i], bounds[i + 1], keys[i]) for i in range(len(heads))]


def locate_span(span_text: str, markdown: str) -> int | None:
    """Where a quoted span sits in the article, tolerating whitespace changes."""
    words = [w for w in re.findall(r"\w[\w'-]*", span_text)][:10]
    if len(words) < 3:
        return None
    pattern = r"\W+".join(re.escape(w) for w in words)
    match = re.search(pattern, markdown, re.IGNORECASE)
    return match.start() if match else None


def section_of_span(span_text: str, markdown: str,
                    spans: list[tuple[int, int, str | None]]) -> str | None:
    """The section a quoted span falls in, or None when it cannot be placed."""
    at = locate_span(span_text, markdown)
    if at is None:
        return None
    for start, end, key in spans:
        if start <= at < end:
            return key
    return None


def section_role(sections: list[tuple[str, str]], index: int) -> str:
    """Why a section is in the article, which is what decides whether to send it.

    Not what it is about - that is the DocumentSectionEnum key. A reviewer
    choosing what to synthesize cares that acknowledgments and a reference list
    hold no findings of the authors' own, whatever they are headed.
    """
    heading = sections[index][0]
    if index == title_index(sections):
        return "title"
    if is_reference_section(heading):
        return "references"
    if re.search(FRONT_AND_BACK_MATTER, normalize(heading)):
        return "back_matter"
    return "body"


def section_overview(sections: list[tuple[str, str]],
                     depths: list[int] | None = None) -> list[dict[str, Any]]:
    """One record per heading, for choosing which sections to send to a model.

    `include` is a default, not a decision: the title and the body sections,
    which is the whole article the extraction prompt used to receive, minus the
    reference list it already dropped and the back matter that only ever cost
    tokens. Every section is listed either way so the choice can be changed,
    and `inherited` marks a key that position supplied rather than the heading
    itself, since that is the one a reviewer should look at twice.
    """
    keys = resolve_sections(sections, depths)
    overview: list[dict[str, Any]] = []
    for index, (heading, body) in enumerate(sections):
        role = section_role(sections, index)
        overview.append({
            "index": index,
            "heading": heading,
            "depth": depths[index] if depths else 1,
            "section": keys[index],
            "inherited": bool(keys[index]) and not classify_section(heading),
            "role": role,
            "characters": len(body),
            "words": len(body.split()),
            "include": role in ("title", "body"),
        })
    return overview


def build_article_text(sections: list[tuple[str, str]], keep_references: bool,
                       include: Iterable[int] | None = None,
                       depths: list[int] | None = None) -> str:
    """Render sections with markers carrying the CAMO section key to cite.

    `include` keeps only those section indices; None keeps them all, which is
    what the command-line pipeline passes. Keys are still resolved over every
    heading, so a selected subsection inherits from its parent even when that
    parent was left out - dropping "Results" must not turn the subsections
    under it into unmapped text.
    """
    chosen = None if include is None else set(include)
    parts = []
    at = title_index(sections)
    if at is not None and (chosen is None or at in chosen):
        parts.append(f"[SECTION: title]\n{sections[at][0]}")

    keys = resolve_sections(sections, depths)
    for i, (heading, body) in enumerate(sections):
        if chosen is not None and i not in chosen:
            continue
        if not keep_references and is_reference_section(heading):
            continue
        if i == at:  # already emitted as the title
            continue
        key = keys[i]
        inherited = bool(key) and not classify_section(heading)
        marker = (f"[SECTION: {key} | heading: {heading}"
                  f"{' | inherited' if inherited else ''}]" if key
                  else f"[SECTION: unmapped | heading: {heading}]")
        parts.append(f"{marker}\n{body}" if body else marker)
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
# Step 2 - prompt assembly                                                    #
# --------------------------------------------------------------------------- #

# Which CAMO enum backs each vocabulary the prompt and validator need.
SCHEMA_ENUMS = {
    "predicates": "CausalPredicateEnum",
    "evidence_types": "EvidenceTypeEnum",
    "ecosystem": "EcosystemFunctionalGroupEnum",
    "sections": "DocumentSectionEnum",
    "scopes": "ScopeEnum",
    "claim_strengths": "ClaimStrengthEnum",
    "comparator_types": "ComparatorTypeEnum",
}

# The four scope values the prompt offers. CAMO 0.9.0's ScopeEnum also permits
# `unclear`: schema-valid, but not what this prompt asks an annotator to commit
# to, so it is a warning rather than an error.
PROMPT_SCOPES = frozenset({"assertional", "contingent", "prototypical", "universal"})

# DocumentSectionEnum keys that carry the authors' own findings. Everything else
# in that enum is context (methods, study aims) or someone else's work.
FINDINGS_SECTIONS = frozenset({"results", "discussion", "conclusion"})

# CausalPredicateEnum values that make no causal commitment. CAMO's CausalEdge
# rule 1 restricts these to associational / no_relationship claim strength.
NON_CAUSAL_PREDICATES = frozenset({"associated_with", "correlated_with", "precedes"})


def load_camo_vocab(schema_path: Path) -> dict[str, Any]:
    """Read the controlled vocabularies straight out of the CAMO LinkML schema.

    Everything the validator enforces comes from here, so a schema bump is picked
    up without editing this script.
    """
    import yaml

    schema = yaml.safe_load(schema_path.read_text(encoding="utf-8"))
    enums = schema.get("enums") or {}

    vocab: dict[str, Any] = {
        "schema_version": schema.get("version"),
        "schema_name": schema.get("name"),
    }
    for key, enum_name in SCHEMA_ENUMS.items():
        if enum_name not in enums:
            raise SystemExit(
                f"{schema_path.name} has no enum {enum_name!r}; "
                f"this script expects CAMO 0.9.x"
            )
        values = enums[enum_name].get("permissible_values") or {}
        vocab[key] = list(values)
        vocab[f"{key}_desc"] = {
            name: (spec or {}).get("description") or "" for name, spec in values.items()
        }

    # loom has shipped enum *labels* ("T4.5 Temperate subhumid grasslands") where
    # the key was wanted. Keep a label lookup so we can name the right key.
    # Registers the description, the prettified key, and both without the IUCN
    # code prefix, all with trailing punctuation stripped.
    by_label: dict[str, str] = {}
    for name, desc in vocab["ecosystem_desc"].items():
        for form in (desc, name.replace("_", " ")):
            label = normalize(form or "").rstrip(" .")
            if not label:
                continue
            by_label.setdefault(label, name)
            # "t4.5 temperate subhumid grasslands" -> "temperate subhumid grasslands"
            stripped = re.sub(r"^[a-z]{1,3}\d+(\.\d+)*\s+", "", label)
            by_label.setdefault(stripped, name)
    vocab["ecosystem_by_label"] = by_label
    return vocab


def lookup_ecosystem_key(value: str, vocab: dict[str, Any]) -> str | None:
    """Resolve an ecosystem label to its enum key, tolerating an IUCN code prefix."""
    label = normalize(value).rstrip(" .")
    candidates = (label, re.sub(r"^[a-z]{1,3}\d+(\.\d+)*\s+", "", label))
    for candidate in candidates:
        if candidate in vocab["ecosystem_by_label"]:
            return vocab["ecosystem_by_label"][candidate]
    return None


def build_system_prompt(template: str, vocab: dict[str, Any]) -> str:
    """Fill the prompt's vocabulary placeholders and append the enumerations.

    str.replace, not str.format - the template contains literal JSON braces.
    The three lists are too long to sit inline, so the placeholders become
    pointers and the values go in a VOCABULARIES block at the end.
    """
    filled = (
        template
        .replace("{ECOSYSTEM_VOCAB}", "the EcosystemFunctionalGroupEnum values listed "
                                     "under VOCABULARIES below")
        .replace("{CAMO_PREDICATE}", "one of the CausalPredicateEnum values listed "
                                     "under VOCABULARIES below")
        .replace("{EVIDENCE_TYPE_ENUM}", "one of the EvidenceTypeEnum values listed "
                                         "under VOCABULARIES below")
    )

    def described(key: str) -> str:
        return "\n".join(
            f"  {name}" + (f" - {desc}" if desc else "")
            for name, desc in vocab[f"{key}_desc"].items()
        )

    blocks = [
        filled,
        "",
        "VOCABULARIES",
        f"Use these exact keys, never a label or a prettified form. From CAMO "
        f"{vocab['schema_name']} {vocab['schema_version']}.",
        "",
        "CausalPredicateEnum - the value for \"predicate\":",
        described("predicates"),
        "",
        "EvidenceTypeEnum - the value for \"study_design\":",
        described("evidence_types"),
        "",
        "DocumentSectionEnum - the value for \"source_span\".\"section\":",
        "  " + " | ".join(vocab["sections"]),
        "  Extract findings only from results, discussion and conclusion.",
        "",
        "EcosystemFunctionalGroupEnum - the value for \"ecosystem_context\" "
        "(IUCN Global Ecosystem Typology functional groups). Write null unless the "
        "paper's system clearly matches one:",
        "\n".join(f"  {name}" for name in vocab["ecosystem"]),
    ]
    return "\n".join(blocks)


# --------------------------------------------------------------------------- #
# Step 3 - model call                                                         #
# --------------------------------------------------------------------------- #

def extract_json_object(text: str) -> dict[str, Any]:
    """Pull the JSON object out of a model response, tolerating fences or stray prose."""
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError:
            pass

    # A bare array is an acceptable near-miss of the envelope.
    start, end = cleaned.find("["), cleaned.rfind("]")
    if start != -1 and end > start:
        return {"claims": json.loads(cleaned[start:end + 1])}

    raise ValueError("no JSON object found in model response")


def call_model(
    client: Any,
    system_prompt: str,
    article_text: str,
    model: str,
    max_tokens: int,
    effort: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One streamed request, with a single repair round-trip on unparseable JSON."""
    kwargs: dict[str, Any] = dict(
        model=model,
        max_tokens=max_tokens,
        system=[{
            "type": "text",
            "text": system_prompt,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{
            "role": "user",
            "content": (
                "Here is the full text of one ecological research article, with "
                "[SECTION: ...] markers. Extract the findings as specified.\n\n"
                + article_text
            ),
        }],
    )

    # output_config (effort) only exists on newer SDKs; skip it rather than 400 on old ones.
    if effort and "output_config" in inspect.signature(client.messages.stream).parameters:
        kwargs["output_config"] = {"effort": effort}
    elif effort:
        print(f"      note: installed anthropic SDK has no output_config; "
              f"--effort {effort} ignored", flush=True)

    for attempt in (1, 2):
        print(f"[3/5] calling {model} (attempt {attempt})...", flush=True)
        with client.messages.stream(**kwargs) as stream:
            message = stream.get_final_message()

        if getattr(message, "stop_reason", None) == "refusal":
            raise SystemExit(
                f"model declined the request: {getattr(message, 'stop_details', None)}"
            )

        raw = "".join(b.text for b in message.content if b.type == "text")

        try:
            envelope = extract_json_object(raw)
        except (ValueError, json.JSONDecodeError) as exc:
            # A truncated response will just truncate again - don't spend a retry.
            if message.stop_reason == "max_tokens":
                raise SystemExit(
                    f"response hit max_tokens at {max_tokens} and was cut off mid-JSON "
                    f"({exc}). Re-run with a larger --max-tokens."
                )
            if attempt == 2:
                raise SystemExit(
                    f"model did not return parseable JSON after 2 attempts: {exc}"
                )
            print(f"      unparseable response ({exc}); asking for a repair", flush=True)
            kwargs["messages"] = kwargs["messages"] + [
                # Replay the assistant turn as content blocks, not as a bare string,
                # so any thinking blocks are passed back intact.
                {"role": "assistant", "content": message.content},
                {"role": "user", "content": (
                    f"That response could not be parsed as JSON ({exc}). Return the same "
                    'extraction as one JSON object {"claims": [...]} and nothing else.'
                )},
            ]
            continue

        if message.stop_reason == "max_tokens":
            print("      WARNING: response hit max_tokens and may be truncated. "
                  "Re-run with a larger --max-tokens.", flush=True)

        usage = getattr(message, "usage", None)
        info = {
            "stop_reason": message.stop_reason,
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None),
            "attempts": attempt,
            "raw_response_chars": len(raw),
        }
        return envelope, info

    raise SystemExit("unreachable")


# --------------------------------------------------------------------------- #
# Step 4 - validation                                                         #
# --------------------------------------------------------------------------- #

def normalize(text: str) -> str:
    """Lowercase, fold unicode punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text)
    text = (text
            .replace("‘", "'").replace("’", "'")
            .replace("“", '"').replace("”", '"')
            .replace("–", "-").replace("—", "-")
            .replace("−", "-").replace(" ", " "))
    text = re.sub(r"[^\w\s%<>=.,;:()\-/'\"+]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text)
    return [p.strip() for p in parts if len(p.strip()) > 20]


DIRECTION_VERBS = (
    # past tense (findings from the study)
    "increased", "decreased", "reduced", "raised", "lowered", "enhanced",
    "suppressed", "improved", "declined", "doubled", "tripled", "quadrupled",
    "halved", "accelerated", "slowed", "shortened", "lengthened", "boosted",
    "diminished", "limited", "promoted", "inhibited",
    # present tense (general claims in the authors' own voice)
    "increase", "increases", "decrease", "decreases", "reduce", "reduces",
    "raise", "raises", "lower", "lowers", "enhance", "enhances",
    "suppress", "suppresses", "improve", "improves", "decline", "declines",
    "limit", "limits", "promote", "promotes", "inhibit", "inhibits",
)
NEGATION_TOKENS = ("not", "no ", "neither", "nor", "without", "failed to", "n't")
CERTAINTY_WORDS = (
    "probably", "likely", "unlikely", "certainly", "definitely", "undoubtedly",
    "clearly", "surely", "evidently", "presumably",
)
DANGLING_REFS = (
    r"\bwe\b", r"\bour\b", r"\bus\b", r"\bthis study\b", r"\bthe present study\b",
    r"\bthis treatment\b", r"\bthese treatments\b", r"\bthe site\b", r"\bthe sites\b",
    r"\bthese plots\b", r"\bthe plots\b", r"\bthis species\b", r"\bthe former\b",
    r"\bthe latter\b", r"\bthey\b", r"\bherein\b",
)
# Irregular past forms, plus auxiliaries that put a clause in the past.
PAST_TENSE_WORDS = frozenset("""
    was were had did became grew fell rose led saw took went made gave
    began ran held kept left lost met sent set spent stood won withdrew
    arose drove shrank sank underwent
    could would
""".split())

# Comparatives also state a direction, so a sentence can be directional without
# carrying one of DIRECTION_VERBS ("more seedlings survived").
DIRECTION_COMPARATIVES = (
    "more", "fewer", "less", "greater", "higher", "lower", "larger", "smaller",
    "worse", "better", "most", "least", "faster", "slower", "longer", "shorter",
)

# Words ending in -ed that are not past-tense verbs, so the -ed test does not
# fire on "seed", "mixed-grass", "speed" and friends.
NON_VERB_ED = frozenset("""
    indeed speed breed agreed exceed proceed succeed guaranteed sacred hundred
    naked wicked rugged mixed aged aged-class learned united limited
""".split())


def looks_past_tense(sentence_norm: str) -> bool:
    """Heuristic: does this sentence read as past tense?"""
    tokens = re.findall(r"[a-z][a-z'-]*", sentence_norm)
    for token in tokens:
        if token in PAST_TENSE_WORDS:
            return True
        if token.endswith("ed") and len(token) >= 5 and token not in NON_VERB_ED:
            return True
    return False


def verify_span(span_text: str, doc_norm: str,
                doc_sentences_norm: list[str]) -> tuple[str, float]:
    """Check source_span.text against the converted article, verbatim then fuzzy.

    This is the main guard against fabricated quotations.
    """
    needle = normalize(span_text)
    if not needle:
        return "empty", 0.0
    if needle in doc_norm:
        return "exact", 1.0

    best = 0.0
    lo, hi = len(needle) * 0.4, len(needle) * 2.5
    for sentence in doc_sentences_norm:
        if not lo <= len(sentence) <= hi:
            continue
        matcher = difflib.SequenceMatcher(None, needle, sentence)
        if matcher.real_quick_ratio() < best or matcher.quick_ratio() < best:
            continue
        best = max(best, matcher.ratio())

    return ("fuzzy" if best >= SPAN_FUZZY_THRESHOLD else "not_found"), round(best, 3)


def validate_claim(
    claim: Claim,
    raw: dict[str, Any],
    vocab: dict[str, Any],
    doc_norm: str,
    doc_sentences_norm: list[str],
    doc_sections_present: frozenset[str],
) -> dict[str, Any]:
    """Return {errors, warnings, span_status, span_match_ratio} for one claim.

    Errors mean the claim contradicts the source or the vocabularies.
    Warnings are heuristics for the annotator to look at - they are not reliable
    enough to reject a claim on.
    """
    errors: list[str] = []
    warnings: list[str] = []

    sentence_norm = normalize(claim.sentence)
    span_norm = normalize(claim.source_span.text)

    # -- rule 10: the source span must really be in the article ---------------
    span_status, ratio = verify_span(claim.source_span.text, doc_norm, doc_sentences_norm)
    if span_status == "not_found":
        errors.append(f"source_span_not_in_article (best match {ratio})")
    elif span_status == "fuzzy":
        warnings.append(f"source_span_inexact (match {ratio})")
    elif span_status == "empty":
        errors.append("source_span_empty")

    # -- CAMO controlled vocabularies ----------------------------------------
    if claim.predicate not in vocab["predicates"]:
        errors.append(f"predicate_not_in_CausalPredicateEnum ({claim.predicate!r})")
    if claim.study_design and claim.study_design not in vocab["evidence_types"]:
        errors.append(f"study_design_not_in_EvidenceTypeEnum ({claim.study_design!r})")
    if not claim.study_design:
        warnings.append("study_design_missing")

    if claim.scope not in vocab["scopes"]:
        errors.append(f"scope_not_in_ScopeEnum ({claim.scope!r})")
    elif claim.scope not in PROMPT_SCOPES:
        warnings.append(f"scope_not_offered_by_prompt ({claim.scope!r})")

    if claim.ecosystem_context and claim.ecosystem_context not in vocab["ecosystem"]:
        # Name the right key when the model wrote the label instead (loom's bug).
        suggestion = lookup_ecosystem_key(claim.ecosystem_context, vocab)
        if suggestion:
            errors.append(
                f"ecosystem_context_is_label_not_key ({claim.ecosystem_context!r} "
                f"-> use {suggestion!r})"
            )
        else:
            errors.append(
                "ecosystem_context_not_in_EcosystemFunctionalGroupEnum "
                f"({claim.ecosystem_context!r})"
            )

    # -- which section the claim came from (TextSpan.section) -----------------
    section_key = claim.source_span.section.strip()
    if section_key not in vocab["sections"]:
        errors.append(f"section_not_in_DocumentSectionEnum ({section_key!r})")
    elif section_key not in FINDINGS_SECTIONS:
        warnings.append(f"section_is_not_a_findings_section ({section_key!r})")
    if doc_sections_present and section_key in vocab["sections"] \
            and section_key not in doc_sections_present:
        warnings.append(f"section_not_present_in_this_article ({section_key!r})")

    # -- rule 1: one finding per claim ----------------------------------------
    verb_hits = sum(1 for v in DIRECTION_VERBS if re.search(rf"\b{v}\b", sentence_norm))
    if verb_hits > 1:
        warnings.append(f"possible_multiple_findings ({verb_hits} direction verbs)")

    # -- rule 2: the sentence must stand alone --------------------------------
    dangling = [re.sub(r"\\b", "", p) for p in DANGLING_REFS if re.search(p, sentence_norm)]
    if dangling:
        warnings.append("sentence_not_standalone (" + ", ".join(dangling) + ")")

    # -- rule 3: tense must match scope ---------------------------------------
    if claim.scope in ("assertional", "contingent") and not looks_past_tense(sentence_norm):
        warnings.append("expected_past_tense_for_study_finding")
    if claim.scope in ("prototypical", "universal") and re.search(r"\b(was|were)\b", sentence_norm):
        warnings.append("expected_present_tense_for_general_claim")

    # -- rule 4: no certainty word the authors did not write ------------------
    added = [w for w in CERTAINTY_WORDS
             if re.search(rf"\b{w}\b", sentence_norm) and not re.search(rf"\b{w}\b", span_norm)]
    if added:
        errors.append("certainty_word_not_in_source (" + ", ".join(added) + ")")

    # -- rule 9: null results must be coherent --------------------------------
    negated_nearby = any(tok in sentence_norm for tok in NEGATION_TOKENS)
    if claim.direction == "no_effect" and verb_hits and not negated_nearby:
        warnings.append("no_effect_but_sentence_states_a_direction")
    comparative_hits = sum(
        1 for w in DIRECTION_COMPARATIVES if re.search(rf"\b{w}\b", sentence_norm)
    )
    if claim.direction in ("increase", "decrease") and not verb_hits and not comparative_hits:
        warnings.append("direction_stated_but_no_direction_wording_in_sentence")

    # CAMO invariant: negated == (causal_language == no_relationship), and a null
    # result is the only thing negated encodes. direction = no_effect is this
    # format's no_relationship, so the two must agree or the claim cannot be
    # turned into a CausalEdge.
    if claim.direction == "no_effect" and not claim.negated:
        errors.append("null_result_must_set_negated_true (CAMO negated invariant)")
    if claim.negated and claim.direction != "no_effect":
        errors.append(
            f"negated_true_requires_direction_no_effect (got {claim.direction!r})"
        )

    # CausalEdge rule 1: a non-causal predicate cannot carry a causal assertion.
    if claim.predicate in NON_CAUSAL_PREDICATES and claim.direction in ("increase", "decrease"):
        warnings.append(
            f"non_causal_predicate_with_directional_claim ({claim.predicate!r}) - "
            "CAMO restricts these to associational or no_relationship"
        )

    # -- field hygiene ---------------------------------------------------------
    for field in ("sentence", "subject", "object", "predicate"):
        if not str(getattr(claim, field) or "").strip():
            errors.append(f"{field}_empty")
    if len(claim.sentence.split()) < 4:
        warnings.append("sentence_suspiciously_short")
    unexpected = sorted(set(raw) - CLAIM_FIELDS)
    if unexpected:
        warnings.append("unexpected_fields (" + ", ".join(unexpected) + ")")

    return {
        "errors": errors,
        "warnings": warnings,
        "span_status": span_status,
        "span_match_ratio": ratio,
    }


def flag_duplicates(claims: list[Claim], reports: list[dict[str, Any]]) -> None:
    """Flag claims that are the same finding twice.

    Rule 1 splits ("numbers and sizes of rosettes" -> two claims) produce
    sentences that differ by a word or two, so sentence similarity alone marks
    correct splits as duplicates. A real duplicate repeats the outcome as well,
    so both the sentence and the object have to match.
    """
    sentences = [normalize(c.sentence) for c in claims]
    objects = [normalize(c.object) for c in claims]

    def close(a: str, b: str) -> bool:
        return difflib.SequenceMatcher(None, a, b).ratio() >= DUPLICATE_THRESHOLD

    for i in range(len(claims)):
        for j in range(i + 1, len(claims)):
            if close(sentences[i], sentences[j]) and close(objects[i], objects[j]):
                reports[i]["warnings"].append(f"near_duplicate_of_claim_{j + 1:03d}")
                reports[j]["warnings"].append(f"near_duplicate_of_claim_{i + 1:03d}")


# --------------------------------------------------------------------------- #
# Step 5 - output                                                             #
# --------------------------------------------------------------------------- #

CSV_COLUMNS = [
    "claim_id", "sentence", "subject", "predicate", "object", "direction", "negated",
    "scope", "causal_language", "comparator", "ecosystem_context", "location",
    "temporal_extent", "moderators", "intervention_components",
    "outcome_target_taxa", "outcome_excluded_taxa", "outcome_sampling_unit",
    "outcome_nativeness_basis", "study_design",
    "stat_estimate", "stat_interval", "stat_p", "stat_test", "stat_model_comparison",
    "source_section", "source_text", "extractor_note",
    "span_status", "span_match_ratio", "validation_status",
    "validation_errors", "validation_warnings", "source_pdf",
]


def as_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def claim_to_row(idx: int, claim: Claim, report: dict[str, Any],
                 source_pdf: str) -> dict[str, str]:
    stats, pool = claim.statistics, claim.outcome_pool
    status = "fail" if report["errors"] else ("review" if report["warnings"] else "pass")
    row = {
        "claim_id": f"{idx:03d}",
        "sentence": claim.sentence,
        "subject": claim.subject,
        "predicate": claim.predicate,
        "object": claim.object,
        "direction": claim.direction,
        "negated": claim.negated,
        "scope": claim.scope,
        "causal_language": claim.causal_language,
        "comparator": claim.comparator,
        "ecosystem_context": claim.ecosystem_context,
        "location": claim.location,
        "temporal_extent": claim.temporal_extent,
        "moderators": " | ".join(claim.moderators),
        "intervention_components": [c.model_dump() for c in claim.intervention_components],
        "outcome_target_taxa": pool.target_taxa,
        "outcome_excluded_taxa": pool.excluded_taxa,
        "outcome_sampling_unit": pool.sampling_unit,
        "outcome_nativeness_basis": pool.nativeness_basis,
        "study_design": claim.study_design,
        "stat_estimate": stats.estimate,
        "stat_interval": stats.interval,
        "stat_p": stats.p,
        "stat_test": stats.test,
        "stat_model_comparison": stats.model_comparison,
        "source_section": claim.source_span.section,
        "source_text": claim.source_span.text,
        "extractor_note": claim.extractor_note,
        "span_status": report["span_status"],
        "span_match_ratio": report["span_match_ratio"],
        "validation_status": status,
        "validation_errors": " | ".join(report["errors"]),
        "validation_warnings": " | ".join(report["warnings"]),
        "source_pdf": source_pdf,
    }
    return {k: as_cell(v) for k, v in row.items()}


# --------------------------------------------------------------------------- #
# Main                                                                        #
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Extract interstitial findings sentences from a PDF article.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("pdf", type=Path, help="input PDF article")
    parser.add_argument("-o", "--outdir", type=Path, default=None,
                        help="output directory (default: alongside the PDF)")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default="high",
                        choices=["low", "medium", "high", "xhigh", "max"],
                        help="reasoning effort (needs a recent anthropic SDK)")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--schema", type=Path,
                        default=here.parent / "gold_set" / "causalmosaic_0.9.0.yaml",
                        help="CAMO LinkML schema supplying the controlled vocabularies")
    parser.add_argument("--prompt", type=Path, default=here / "prompt_template.txt")
    parser.add_argument("--refresh-conversion", action="store_true",
                        help="re-run docling even if a cached .md exists")
    parser.add_argument("--heading-levels", choices=HEADING_MODES, default="flat",
                        help="where section nesting comes from. docling ranks no "
                             "heading of a PDF, so the default leaves every heading "
                             "on one level and a subsection is inferred from its "
                             "wording. Each mode caches to its own .md")
    parser.add_argument("--keep-references", action="store_true",
                        help="send the reference list to the model too (off by default)")
    parser.add_argument("--drop-failed", action="store_true",
                        help="omit claims with validation errors from the outputs")
    parser.add_argument("--dry-run", action="store_true",
                        help="convert the PDF and report sections; make no API call")
    parser.add_argument("--revalidate", action="store_true",
                        help="re-run validation over an existing <stem>.claims.json "
                             "and rewrite the outputs; makes no API call")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if not args.pdf.is_file():
        raise SystemExit(f"no such file: {args.pdf}")
    outdir = args.outdir or args.pdf.parent
    outdir.mkdir(parents=True, exist_ok=True)
    stem = args.pdf.stem
    md_path = conversion_path(outdir / f"{stem}.docling.md", args.heading_levels)

    markdown = convert_pdf(args.pdf, md_path, args.refresh_conversion, args.heading_levels)
    sections = split_sections(markdown)
    depths = section_depths(markdown)
    title = document_title(sections)
    article_text = build_article_text(sections, args.keep_references, None, depths)
    print(f"[2/5] {len(sections)} sections across {len(set(depths))} heading "
          f"level(s); {len(article_text):,} chars to send")
    if title:
        print(f"      title: {title}")
    top = min(depths) if depths else 1
    for (heading, body), depth in zip(sections, depths):
        skipped = "" if args.keep_references or not is_reference_section(heading) else " (skipped)"
        indent = "  " * (depth - top)
        print(f"      - {indent + heading[:58]:<60} {len(body):>7,} chars{skipped}")

    if args.dry_run:
        print("\n[dry run] stopping before the API call.")
        return 0

    if not args.schema.is_file():
        raise SystemExit(
            f"CAMO schema not found: {args.schema}\nPass --schema <causalmosaic_*.yaml>."
        )
    vocab = load_camo_vocab(args.schema)
    system_prompt = build_system_prompt(args.prompt.read_text(encoding="utf-8"), vocab)
    print(f"[2b/5] CAMO {vocab['schema_name']} {vocab['schema_version']}: "
          f"{len(vocab['predicates'])} predicates, "
          f"{len(vocab['evidence_types'])} evidence types, "
          f"{len(vocab['ecosystem'])} ecosystem groups, "
          f"{len(vocab['sections'])} sections, "
          f"{len(vocab['scopes'])} scopes")

    json_path = outdir / f"{stem}.claims.json"
    csv_path = outdir / f"{stem}.claims.csv"

    if args.revalidate:
        if not json_path.is_file():
            raise SystemExit(f"--revalidate needs an existing {json_path}")
        previous = json.loads(json_path.read_text(encoding="utf-8"))
        envelope = {"claims": [
            {k: v for k, v in claim.items() if k not in ("validation", "claim_id")}
            for claim in previous.get("claims", [])
        ]}
        info = {k: v for k, v in (previous.get("metadata") or {}).items()
                if k in ("stop_reason", "input_tokens", "output_tokens",
                         "cache_read_input_tokens", "attempts", "raw_response_chars")}
        info["revalidated_from"] = previous.get("metadata", {}).get("extracted_at")
        print(f"[3/5] --revalidate: reusing {len(envelope['claims'])} claims from "
              f"{json_path.name}; no API call")
    else:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            raise SystemExit(
                "No credentials found. Set ANTHROPIC_API_KEY first - in PowerShell:\n"
                '  $env:ANTHROPIC_API_KEY = "sk-ant-..."'
            )

        import anthropic

        client = anthropic.Anthropic()
        envelope, info = call_model(
            client, system_prompt, article_text, args.model, args.max_tokens, args.effort
        )

    raw_claims = envelope.get("claims")
    if not isinstance(raw_claims, list):
        raise SystemExit(f'model response had no "claims" array (keys: {list(envelope)})')

    # Validate claim by claim, so one malformed claim does not sink the run.
    claims: list[Claim] = []
    kept_raw: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for i, item in enumerate(raw_claims, 1):
        if not isinstance(item, dict):
            rejected.append({"index": i, "error": "not a JSON object", "raw": item})
            continue
        try:
            claims.append(Claim.model_validate(item))
            kept_raw.append(item)
        except ValidationError as exc:
            rejected.append({
                "index": i,
                "error": "schema validation failed",
                "details": [
                    {"field": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]}
                    for e in exc.errors()
                ],
                "raw": item,
            })

    print(f"[4/5] validating {len(claims)} claims "
          f"({len(rejected)} rejected by the schema)...", flush=True)

    doc_norm = normalize(markdown)
    doc_sentences_norm = [normalize(s) for s in split_sentences(markdown)]
    # resolve_sections, not classify_section: a subsection that inherited
    # `results` from its parent heading really is part of the results, and a
    # claim citing it should not be warned about.
    doc_sections_present = frozenset(
        key for key in resolve_sections(sections, depths) if key
    ) | ({"title"} if title else frozenset())

    reports = [
        validate_claim(claim, raw, vocab, doc_norm, doc_sentences_norm, doc_sections_present)
        for claim, raw in zip(claims, kept_raw)
    ]
    flag_duplicates(claims, reports)

    if args.drop_failed:
        keep = [i for i, r in enumerate(reports) if not r["errors"]]
        for i, report in enumerate(reports):
            if report["errors"]:
                rejected.append({
                    "index": i + 1,
                    "error": "dropped by --drop-failed",
                    "details": report["errors"],
                    "raw": kept_raw[i],
                })
        print(f"      --drop-failed removed {len(claims) - len(keep)} claim(s)")
        claims = [claims[i] for i in keep]
        reports = [reports[i] for i in keep]

    n_fail = sum(1 for r in reports if r["errors"])
    n_review = sum(1 for r in reports if not r["errors"] and r["warnings"])
    summary = {
        "claims_returned": len(raw_claims),
        "claims_kept": len(claims),
        "claims_rejected": len(rejected),
        "validation_pass": len(claims) - n_fail - n_review,
        "validation_review": n_review,
        "validation_fail": n_fail,
        "span_exact": sum(1 for r in reports if r["span_status"] == "exact"),
        "span_fuzzy": sum(1 for r in reports if r["span_status"] == "fuzzy"),
        "span_not_found": sum(1 for r in reports if r["span_status"] == "not_found"),
    }

    payload = {
        "metadata": {
            "source_pdf": str(args.pdf.resolve()),
            "article_title": title,
            "converted_markdown": str(md_path.resolve()),
            "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "model": args.model,
            "effort": args.effort,
            "prompt_template": str(args.prompt.resolve()),
            "camo_schema": str(args.schema.resolve()),
            "camo_schema_version": vocab["schema_version"],
            "sections_sent": [h for h, _ in sections
                              if args.keep_references or not is_reference_section(h)],
            **info,
        },
        "summary": summary,
        "claims": [
            {"claim_id": f"{i:03d}", **claim.model_dump(), "validation": report}
            for i, (claim, report) in enumerate(zip(claims, reports), 1)
        ],
        "rejected": rejected,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for i, (claim, report) in enumerate(zip(claims, reports), 1):
            writer.writerow(claim_to_row(i, claim, report, args.pdf.name))

    print(f"[5/5] wrote {json_path.name} and {csv_path.name}")
    print("\nSummary")
    for key, value in summary.items():
        print(f"  {key:<20} {value}")
    if n_fail:
        print(f"\n  {n_fail} claim(s) have validation errors - read validation_errors "
              "in the CSV before annotating.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
