"""Canonical document text, its structure, and offsets into it.

Everything in the parallel corpus points at character offsets, so one text has
to be *the* text. That is the canonical text: the converted markdown of the
conversion the paper was actually read with (`converted_with`), with its line
breaks normalized and nothing else touched. It is written to disk beside the
article and hashed, so an offset recorded today still means the same characters
tomorrow, and a consumer of the exported corpus can check that the text it holds
is the text the offsets were taken from.

Three things live here and nowhere else:

- **canonicalization** (`canonicalize`, `text_sha256`): the one definition of
  the document text, and its content hash.
- **structure** (`structure`): sections, paragraphs and sentences, each with a
  stable identifier, its index and its exact ``[start, end)`` offsets. The
  section split reproduces `extract_findings.split_headed_sections` exactly -
  same order, same headings, same bodies - so a section index recorded by the
  extraction pipeline (`sections_synthesized`) names the same section here.
- **location** (`locate`): where a quoted passage sits in the canonical text,
  verbatim first, then whitespace-tolerant, then fuzzy, saying which it was. A
  quotation that cannot be placed gets no offsets; it does not get invented
  ones.

Identifiers are derived, not minted: the same document converted the same way
on another machine produces the same ids. They are readable on purpose, because
a corpus record is read by people as well as by code.

    doc:9f2a...                     one document (sha256 of the PDF bytes)
    txt:4c71...                     one canonical text of it (sha256 of that text)
    txt:4c71.../s3                  the text's fourth section
    txt:4c71.../s3/p2               the third paragraph of that section
    txt:4c71.../s3/p2/t1            the second sentence of that paragraph
    txt:4c71...@10422-10610         a passage: a half-open character range

A document is the paper; a text is one extraction of it. Every offset belongs to
a text, not to the document, because converting the same PDF with a different
heading mode moves every character. That is why sections, paragraphs, sentences
and passages are identified under `txt:`: the same PDF read two ways has two
texts, and an offset can never be read against the wrong one.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any, Iterable

TEXT_VERSION = "corpus-text/1"

# Line breaks splitlines() recognizes that "\n".join() would not round-trip.
# Folding them first is what makes every body, paragraph and sentence a
# contiguous slice of the canonical text rather than an approximation of one.
LINE_BREAKS = "\v\f\x1c\x1d\x1e\x85  "
PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
# The sentence boundary extract_findings.split_sentences splits on, kept
# identical so a corpus sentence and an extraction sentence are the same thing.
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")
SENTENCE_MINIMUM = 20          # split_sentences drops anything this short
FUZZY_THRESHOLD = 0.85         # extract_findings.SPAN_FUZZY_THRESHOLD
WORD = re.compile(r"\w[\w'-]*")

HEADING_LINE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$", re.MULTILINE)


def canonicalize(markdown: str) -> str:
    r"""The document text every offset in the corpus is measured against.

    Line breaks are folded to ``\n`` and a final newline is ensured. Nothing
    else changes: no case folding, no whitespace collapsing, no punctuation
    rewriting. A canonical text is meant to be read, quoted and diffed, which
    is why `normalize` (which does all of those things, for matching) is not
    used here.
    """
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    for character in LINE_BREAKS:
        text = text.replace(character, "\n")
    return text if text.endswith("\n") else text + "\n"


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def text_id(text: str) -> str:
    """The identifier of one canonical text: the hash of the text itself.

    Offsets are only meaningful against the text they were taken from, so the
    thing they are scoped to is the thing that changes when the text does.
    """
    return "txt:" + text_sha256(text)[:16]


def document_id(*, pdf_bytes: bytes | None = None, text: str | None = None,
                fallback: str | None = None) -> str:
    """A document identifier that is the same wherever the document is read.

    The PDF's bytes first, because that is the artefact a researcher can be
    handed; then the canonical text, for a paper whose PDF this installation no
    longer has; then the local paper id, which is persistent but only here, and
    is marked as such by its prefix.
    """
    if pdf_bytes is not None:
        return "doc:" + hashlib.sha256(pdf_bytes).hexdigest()[:16]
    if text is not None:
        return "doc:text:" + text_sha256(text)[:16]
    if fallback:
        return "doc:local:" + str(fallback)
    raise ValueError("a document id needs the PDF bytes, the canonical text or a local id")


def passage_id(text_id: str, start: int, end: int) -> str:
    """A passage is a character range of one text, so its id is that range.

    Two findings that quote the same sentence resolve to the same range and so
    to the same passage id, which is what makes the source side of the corpus
    shared rather than duplicated per sentence. It is scoped to the text and not
    to the document, so the same PDF converted two ways cannot produce two
    different passages wearing one id.
    """
    return f"{text_id}@{int(start)}-{int(end)}"


def parse_passage_id(identifier: str) -> tuple[str, int, int] | None:
    match = re.fullmatch(r"(.+)@(\d+)-(\d+)", str(identifier or ""))
    if not match:
        return None
    return match.group(1), int(match.group(2)), int(match.group(3))


# --- structure -------------------------------------------------------------------------

def _regions(text: str) -> list[dict[str, Any]]:
    """The raw section regions, reproducing split_headed_sections with offsets.

    A document whose content starts before its first heading gains the same
    synthetic "Front matter" section, dropped when it is empty, and the same
    depth carry-over, so indices here and there cannot drift apart.
    """
    heads = [(m.start(), m.end(), m.group(2), len(m.group(1))) for m in HEADING_LINE.finditer(text)]
    regions: list[dict[str, Any]] = []
    first = heads[0][0] if heads else len(text)
    if text[:first].strip():
        regions.append({"heading": "Front matter", "depth": 0, "synthetic": True,
                        "start": 0, "end": first, "body_start": 0, "body_end": first})
    for index, (start, head_end, heading, depth) in enumerate(heads):
        end = heads[index + 1][0] if index + 1 < len(heads) else len(text)
        regions.append({"heading": heading, "depth": depth, "synthetic": False,
                        "start": start, "end": end,
                        "body_start": min(head_end + 1, end), "body_end": end})
    for region in regions:
        raw = text[region["body_start"]:region["body_end"]]
        stripped = raw.strip()
        offset = raw.find(stripped) if stripped else 0
        region["body_start"] = region["body_start"] + offset
        region["body_end"] = region["body_start"] + len(stripped)
        region["body"] = stripped
    # Front matter takes the shallowest real depth, as split_headed_sections does.
    found = [region["depth"] for region in regions if region["depth"]]
    top = min(found) if found else 1
    for region in regions:
        region["depth"] = region["depth"] or top
    return regions


def _units(text: str, start: int, end: int, pattern: re.Pattern[str]) -> list[tuple[int, int]]:
    """Offsets of the pieces `pattern` splits ``[start, end)`` into, each stripped."""
    body = text[start:end]
    pieces, at = [], 0
    for match in pattern.finditer(body):
        pieces.append((at, match.start()))
        at = match.end()
    pieces.append((at, len(body)))
    out = []
    for low, high in pieces:
        piece = body[low:high]
        stripped = piece.strip()
        if not stripped:
            continue
        offset = piece.find(stripped)
        out.append((start + low + offset, start + low + offset + len(stripped)))
    return out


def structure(text: str, text_id: str | None = None, *,
              section_keys: Iterable[str | None] | None = None,
              roles: Iterable[str | None] | None = None) -> dict[str, Any]:
    """Sections, paragraphs and sentences of the canonical text, with offsets.

    `section_keys` and `roles`, when given, are the per-section values the
    conversion already worked out (`extract_findings.section_overview`): the
    WARP DocumentSectionEnum key and why the section is in the article. They are
    carried rather than recomputed, so the corpus says exactly what the
    interface said, and a length mismatch is refused rather than quietly zipped.
    """
    if text_id is None:
        text_id = "txt:" + text_sha256(text)[:16]
    regions = _regions(text)
    keys = list(section_keys) if section_keys is not None else [None] * len(regions)
    kinds = list(roles) if roles is not None else [None] * len(regions)
    for name, values in (("section_keys", keys), ("roles", kinds)):
        if len(values) != len(regions):
            raise ValueError(f"{name} has {len(values)} entries for {len(regions)} sections; "
                             "the canonical text and the section list disagree")
    sections: list[dict[str, Any]] = []
    paragraphs: list[dict[str, Any]] = []
    sentences: list[dict[str, Any]] = []
    for index, region in enumerate(regions):
        section_id = f"{text_id}/s{index}"
        sections.append({
            "id": section_id, "index": index, "heading": region["heading"], "depth": region["depth"],
            "section": keys[index], "role": kinds[index], "synthetic": region["synthetic"],
            "start": region["start"], "end": region["end"],
            "body_start": region["body_start"], "body_end": region["body_end"],
            "characters": len(region["body"]), "words": len(region["body"].split()),
            "text_sha256": text_sha256(region["body"])})
        for pindex, (pstart, pend) in enumerate(
                _units(text, region["body_start"], region["body_end"], PARAGRAPH_BREAK)):
            paragraph_id = f"{section_id}/p{pindex}"
            paragraphs.append({"id": paragraph_id, "index": pindex, "section_id": section_id,
                               "section_index": index, "start": pstart, "end": pend,
                               "characters": pend - pstart,
                               "text_sha256": text_sha256(text[pstart:pend])})
            for sindex, (sstart, send) in enumerate(_units(text, pstart, pend, SENTENCE_BREAK)):
                sentences.append({"id": f"{paragraph_id}/t{sindex}", "index": sindex,
                                  "paragraph_id": paragraph_id, "section_id": section_id,
                                  "section_index": index, "start": sstart, "end": send,
                                  "characters": send - sstart,
                                  "short": (send - sstart) <= SENTENCE_MINIMUM,
                                  "text_sha256": text_sha256(text[sstart:send])})
    return {"version": TEXT_VERSION, "text_id": text_id, "sections": sections,
            "paragraphs": paragraphs, "sentences": sentences}


def unit_at(units: Iterable[dict[str, Any]], start: int | None,
            end: int | None) -> dict[str, Any] | None:
    """The unit a range sits in: the one it overlaps most, or None."""
    if start is None or end is None:
        return None
    best, overlap = None, 0
    for unit in units:
        shared = min(end, unit["end"]) - max(start, unit["start"])
        if shared > overlap:
            best, overlap = unit, shared
    return best


def units_between(units: Iterable[dict[str, Any]], start: int | None,
                  end: int | None) -> list[dict[str, Any]]:
    """Every unit a range touches, in document order."""
    if start is None or end is None:
        return []
    return [unit for unit in units if min(end, unit["end"]) > max(start, unit["start"])]


# --- locating a quotation ----------------------------------------------------------------

def locate(text: str, quotation: str) -> dict[str, Any]:
    """Where `quotation` sits in `text`: offsets and how they were found.

    `mode` is one of `exact` (the characters are there), `whitespace` (the same
    words, differing only in the whitespace and case between them), `fuzzy` (the
    closest sentence, above the same threshold the extraction span check uses)
    or `not_found`. Only `exact` and `whitespace` give offsets whose text is the
    quotation; `fuzzy` gives the offsets of what was matched, with its ratio, and
    `not_found` gives none at all.
    """
    needle = (quotation or "").strip()
    if not needle:
        return {"mode": "empty", "start": None, "end": None, "ratio": 0.0}
    at = text.find(needle)
    if at >= 0:
        return {"mode": "exact", "start": at, "end": at + len(needle), "ratio": 1.0}
    words = WORD.findall(needle)
    if len(words) >= 3:
        pattern = r"\W+".join(re.escape(word) for word in words)
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return {"mode": "whitespace", "start": match.start(), "end": match.end(), "ratio": 1.0}
    best: dict[str, Any] = {"mode": "not_found", "start": None, "end": None, "ratio": 0.0}
    low, high = len(needle) * 0.4, len(needle) * 2.5
    folded = needle.lower()
    for start, end in _units(text, 0, len(text), SENTENCE_BREAK):
        if not low <= (end - start) <= high:
            continue
        ratio = difflib.SequenceMatcher(None, folded, text[start:end].lower()).ratio()
        if ratio > best["ratio"]:
            best = {"mode": "fuzzy", "start": start, "end": end, "ratio": round(ratio, 3)}
    if best["ratio"] < FUZZY_THRESHOLD:
        return {"mode": "not_found", "start": None, "end": None, "ratio": best["ratio"]}
    return best


def context(text: str, start: int | None, end: int | None, window: int = 600) -> dict[str, Any]:
    """The text around a passage, cut back to a word boundary where there is one."""
    if start is None or end is None:
        return {"before": None, "after": None, "before_start": None, "after_end": None,
                "window": window}
    low = max(0, start - window)
    high = min(len(text), end + window)
    before, after = text[low:start], text[end:high]
    if low > 0:
        space = before.find(" ")
        if 0 <= space < 80:
            low += space + 1
            before = text[low:start]
    if high < len(text):
        space = after.rfind(" ")
        if space > len(after) - 80:
            high = end + space
            after = text[end:high]
    return {"before": before, "after": after, "before_start": low, "after_end": high,
            "window": window}
