"""The canonical text: one definition, exact offsets, honest location.

Offline and instant: nothing here needs a model, the network or the WARP
snapshot. The point of these tests is that an offset recorded in the corpus
means the characters it says it means, and keeps meaning them.
"""
from __future__ import annotations

import hashlib

import pytest

from apps.interstitial.engine import corpus_text as ct
from apps.interstitial.engine.extract_findings import (
    section_depths,
    split_sections,
    split_sentences,
    verify_span,
)
from apps.interstitial.engine.model_support import normalize

ARTICLE = """# A paper about dunes

Stephen Example, University of Nowhere

## Methods

We planted marram grass in twelve plots on a degraded foredune. Six of the
twelve plots were fenced to exclude deer. Dune height was measured at the end
of each growing season with a laser level.

Cover was estimated in the same plots by two observers working independently.

## Results

Planting increased dune height by 0.4 m. Fencing did not change the cover of
sea rocket in any year of the study.

## References

Someone (1999). Another paper. 10.1234/other.
"""

# A sentence in the middle of a paragraph, so the pipeline's document-wide
# sentence split sees it whole: that is what makes it usable as a fuzzy target.
QUOTED = "Six of the twelve plots were fenced to exclude deer."
# The same sentence with one word added: close enough to place, not verbatim.
NEARLY = "Six of the twelve plots were fenced to exclude roe deer."


def test_canonicalization_folds_line_breaks_and_nothing_else():
    text = ct.canonicalize("a\r\nb\rc d")
    assert text == "a\nb\nc\nd\n"
    # Case, punctuation and inner whitespace are left exactly as they were: the
    # canonical text is for quoting and offsets, not for matching.
    original = "The  “best” plots — six — were fenced.\n"
    assert ct.canonicalize(original) == original
    assert ct.canonicalize(original) != normalize(original)


def test_a_canonical_text_is_already_canonical():
    once = ct.canonicalize(ARTICLE)
    assert ct.canonicalize(once) == once
    assert ct.text_sha256(once) == hashlib.sha256(once.encode("utf-8")).hexdigest()


def test_identifiers_are_derived_from_content_not_minted():
    text = ct.canonicalize(ARTICLE)
    assert ct.document_id(pdf_bytes=b"%PDF-1.4 x") == ct.document_id(pdf_bytes=b"%PDF-1.4 x")
    assert ct.document_id(pdf_bytes=b"%PDF-1.4 x") != ct.document_id(pdf_bytes=b"%PDF-1.4 y")
    assert ct.text_id(text) == ct.text_id(text) and ct.text_id(text).startswith("txt:")
    # A document with no PDF and no text is local only, and says so.
    assert ct.document_id(fallback="a" * 32).startswith("doc:local:")
    with pytest.raises(ValueError):
        ct.document_id()


def test_passage_ids_round_trip_and_are_scoped_to_the_text():
    identifier = ct.passage_id("txt:abcdef", 10, 42)
    assert identifier == "txt:abcdef@10-42"
    assert ct.parse_passage_id(identifier) == ("txt:abcdef", 10, 42)
    assert ct.parse_passage_id("not a passage") is None


def test_sections_reproduce_the_extraction_pipelines_split_exactly():
    """The one invariant that lets a section index mean the same in both."""
    text = ct.canonicalize(ARTICLE)
    mine = ct._regions(text)
    theirs = split_sections(text)
    depths = section_depths(text)
    assert len(mine) == len(theirs)
    for region, (heading, body), depth in zip(mine, theirs, depths):
        assert (region["heading"], region["body"], region["depth"]) == (heading, body, depth)


def test_front_matter_is_synthetic_only_when_there_is_text_above_the_first_heading():
    text = ct.canonicalize("Loose words\n\n# A heading\n\nbody\n")
    regions = ct._regions(text)
    assert regions[0]["heading"] == "Front matter" and regions[0]["synthetic"]
    assert regions[0]["depth"] == 1  # the shallowest real depth, not zero
    assert [r["heading"] for r in ct._regions(ct.canonicalize("# Only\n\nbody\n"))] == ["Only"]


def test_every_unit_is_a_contiguous_slice_of_the_canonical_text():
    text = ct.canonicalize(ARTICLE)
    found = ct.structure(text, "txt:x")
    for section in found["sections"]:
        body = text[section["body_start"]:section["body_end"]]
        assert body == body.strip()
        assert ct.text_sha256(body) == section["text_sha256"]
    for unit in found["paragraphs"] + found["sentences"]:
        piece = text[unit["start"]:unit["end"]]
        assert piece == piece.strip() and piece
        assert ct.text_sha256(piece) == unit["text_sha256"]
    # Paragraphs sit inside their section, sentences inside their paragraph.
    sections = {s["id"]: s for s in found["sections"]}
    paragraphs = {p["id"]: p for p in found["paragraphs"]}
    for paragraph in found["paragraphs"]:
        owner = sections[paragraph["section_id"]]
        assert owner["body_start"] <= paragraph["start"] < paragraph["end"] <= owner["body_end"]
    for sentence in found["sentences"]:
        owner = paragraphs[sentence["paragraph_id"]]
        assert owner["start"] <= sentence["start"] < sentence["end"] <= owner["end"]


def test_sentence_units_split_a_paragraph_the_way_the_pipeline_does():
    """Within a paragraph, both split on the same boundary.

    Over a whole document they cannot agree, and should not: the pipeline's
    splitter runs across headings, so one of its "sentences" can span a section
    break. A corpus sentence is a sentence of a paragraph, which is the unit an
    offset is useful in.
    """
    text = ct.canonicalize(ARTICLE)
    found = ct.structure(text, "txt:x")
    for paragraph in found["paragraphs"]:
        body = text[paragraph["start"]:paragraph["end"]]
        mine = {text[s["start"]:s["end"]] for s in found["sentences"]
                if s["paragraph_id"] == paragraph["id"]}
        assert set(split_sentences(body)) <= mine


def test_structure_ids_are_scoped_to_the_text_not_the_document():
    text = ct.canonicalize(ARTICLE)
    found = ct.structure(text)
    assert found["text_id"] == ct.text_id(text)
    assert all(unit["id"].startswith(found["text_id"]) for unit in
               found["sections"] + found["paragraphs"] + found["sentences"])


def test_section_metadata_must_line_up_with_the_text():
    text = ct.canonicalize(ARTICLE)
    with pytest.raises(ValueError, match="disagree"):
        ct.structure(text, "txt:x", section_keys=["results"])


@pytest.mark.parametrize("quotation, mode", [
    ("Planting increased dune height by 0.4 m.", "exact"),
    ("Six of the\ntwelve plots were fenced to exclude deer.", "exact"),
    ("Six of the twelve plots were fenced to exclude deer.", "whitespace"),
    ("six of the TWELVE plots were fenced to exclude deer.", "whitespace"),
    ("Goats were released onto the shingle bank in 1978.", "not_found"),
    ("", "empty"),
])
def test_location_says_how_a_quotation_was_found(quotation, mode):
    text = ct.canonicalize(ARTICLE)
    found = ct.locate(text, quotation)
    assert found["mode"] == mode
    if mode in ("exact", "whitespace"):
        # A verbatim match holds the quotation's own words, in order; only the
        # whitespace and case between them may differ, which is how the article
        # was wrapped rather than something the model changed.
        assert ct.WORD.findall(text[found["start"]:found["end"]].lower()) == \
            ct.WORD.findall(quotation.lower())
    if mode in ("not_found", "empty"):
        assert found["start"] is None and found["end"] is None


def test_a_near_miss_is_placed_fuzzily_with_its_ratio():
    text = ct.canonicalize(ARTICLE)
    found = ct.locate(text, NEARLY)
    assert found["mode"] == "fuzzy" and found["ratio"] >= ct.FUZZY_THRESHOLD
    assert "fenced to exclude deer" in text[found["start"]:found["end"]]


def test_location_agrees_with_the_extraction_span_check():
    """A quotation the span check calls exact must not be merely fuzzy here.

    The two answer different questions - the span check guards against a
    fabricated quotation, this one places it in the text - and a corpus whose
    offsets disagreed with the check a reviewer saw would be worse than no
    offsets at all. That is why the fuzzy fallback here considers the same
    candidates the span check does, rather than better ones.
    """
    text = ct.canonicalize(ARTICLE)
    folded = normalize(text)
    sentences = [normalize(s) for s in split_sentences(text)]
    for quotation, expected in [("Planting increased dune height by 0.4 m.", "exact"),
                                (QUOTED, "exact"),
                                (NEARLY, "fuzzy"),
                                ("Goats were released onto the shingle bank.", "not_found")]:
        status, _ = verify_span(quotation, folded, sentences)
        assert status == expected, quotation
        found = ct.locate(text, quotation)
        assert (found["mode"] in ("exact", "whitespace")) == (status == "exact")
        assert (found["mode"] == "not_found") == (status == "not_found")


def test_context_is_taken_from_the_text_around_the_passage():
    text = ct.canonicalize(ARTICLE)
    found = ct.locate(text, "Planting increased dune height by 0.4 m.")
    around = ct.context(text, found["start"], found["end"], window=80)
    assert text[around["before_start"]:found["start"]] == around["before"]
    assert text[found["end"]:around["after_end"]] == around["after"]
    assert "Results" in around["before"] and "sea rocket" in around["after"]
    assert ct.context(text, None, None)["before"] is None


def test_a_unit_is_found_by_overlap_not_by_containment():
    text = ct.canonicalize(ARTICLE)
    found = ct.structure(text, "txt:x")
    first = found["paragraphs"][0]
    assert ct.unit_at(found["paragraphs"], first["start"], first["start"] + 3) is first
    # A quotation running across two sentences touches both.
    sentences = [s for s in found["sentences"] if s["paragraph_id"] == first["id"]]
    touched = ct.units_between(found["sentences"], sentences[0]["start"], sentences[-1]["end"])
    assert {s["id"] for s in sentences} <= {s["id"] for s in touched}
    assert ct.unit_at(found["paragraphs"], None, None) is None
    assert ct.units_between(found["paragraphs"], None, None) == []
