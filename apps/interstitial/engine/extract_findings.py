"""PDF conversion, sections and text checks shared by the interstitial workflow.

What is left of the former stand-alone CAMO findings extractor: docling
conversion with recovered heading levels, splitting markdown into sections and
mapping headings to section keys, the article text sent to the extraction
model, and the wording checks (direction verbs, negation, certainty) and
quotation verification its successors (warp_extract, corpus_align) reuse.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

SPAN_FUZZY_THRESHOLD = 0.85


# --------------------------------------------------------------------------- #
# PDF to sectioned text                                                       #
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
    levels = depths or []
    nested = len(set(levels)) > 1
    keys: list[str | None] = []
    carried: str | None = None
    stack: list[tuple[int, str]] = []  # (depth, key) of enclosing sections
    for index, (heading, _) in enumerate(sections):
        own = classify_section(heading)
        ends_the_paper = (re.search(FRONT_AND_BACK_MATTER, normalize(heading))
                          or is_reference_section(heading))
        if nested:
            depth = levels[index]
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
    """Render sections with markers carrying the section key to cite.

    `include` keeps only those section indices; None keeps them all. Keys are still resolved over every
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
# Text checks                                                                 #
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
