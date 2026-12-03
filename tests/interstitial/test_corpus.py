"""The corpus model: provenance, passages, revisions and coverage.

Offline: a paper directory on disk, a canonical text and hand-built states. No
model, no network, no WARP snapshot, so these run in a second and say exactly
which rule broke.
"""
from __future__ import annotations

import copy
import json

import pytest

from apps.interstitial.engine import corpus
from apps.interstitial.engine import corpus_text as ct
from apps.interstitial.engine import review_state as rs

ARTICLE = """# Restoring a coastal dune

## Methods

We planted marram grass in twelve plots on a degraded foredune. Six of the
twelve plots were fenced to exclude deer.

Dune height was measured at the end of each growing season with a laser level.

## Results

Planting increased mean dune height by 0.4 m. Fencing did not change the cover
of sea rocket.

Browsing scars were counted on 240 culms.

## Discussion

The cost of fencing is recovered within three seasons at this site.
"""
CAUSAL = "Planting increased mean dune height by 0.4 m."
NULL = "Fencing did not change the cover\nof sea rocket."
PROFILE = {"backend": "anthropic", "model": "claude-opus-5-5", "effort": "high",
           "api_key_env": "ANTHROPIC_API_KEY", "label": "Opus", "extract_max_tokens": 48000}


def write_paper(directory, *, pdf=b"%PDF-1.4 dune", markdown=ARTICLE):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "article.pdf").write_bytes(pdf)
    corpus.markdown_path(directory, "docling+font").write_text(markdown, encoding="utf-8")
    return directory


def sections_of(markdown=ARTICLE):
    from apps.interstitial.engine.extract_findings import (
        section_depths,
        section_overview,
        split_sections,
    )
    text = ct.canonicalize(markdown)
    return section_overview(split_sections(text), section_depths(text))


def state_for(directory, *, findings=None, extraction=None, include=None):
    state = rs.new_state("a" * 32, "dune.pdf", schema={"kind": "warp", "dependency": {}},
                         models={"extract": "opus", "annotate": "opus"}, conversion="docling+font")
    overview = sections_of()
    for entry in overview:
        if include is not None:
            entry["include"] = entry["index"] in set(include)
    state.update(busy=False, converted_with="docling+font", sections=overview,
                 citation="Example (2019). Restoring a coastal dune.",
                 source_document={"record": {"doi": "10.9999/dune", "title": "Restoring a dune",
                                             "authors": ["A. Example"], "year": 2019},
                                  "provenance": {}, "warnings": []})
    state["findings"] = findings if findings is not None else [
        {"finding_id": "f1", "sentence": CAUSAL, "original_sentence": CAUSAL, "kind": "result",
         "topics": ["cause_effect"], "attribution": "authors_data", "review": "pending",
         "revision": 0, "annotation": None, "checks": {"span_status": "exact"},
         "source_span": {"section": "results", "text": CAUSAL}},
        {"finding_id": "f2", "sentence": "Fencing did not change sea rocket cover.",
         "original_sentence": "Fencing did not change sea rocket cover.", "kind": "null_result",
         "topics": ["cause_effect"], "attribution": "authors_data", "review": "pending",
         "revision": 0, "annotation": None, "checks": {"span_status": "exact"},
         "source_span": {"section": "results", "text": NULL}}]
    if extraction is not None:
        state["extraction"] = extraction
    return rs.upgrade(state)


def live_extraction(**overrides):
    record = {"prompt_version": "warp-mode/3#extract", "code_version": "warp-extract/2",
              "model": copy.deepcopy(PROFILE), "conversion": "docling+font",
              "started_at": "2026-11-20T10:00:00+00:00",
              "completed_at": "2026-11-20T10:02:00+00:00",
              "call": {"stop_reason": "end_turn", "attempts": 1, "input_tokens": 9000},
              "characters_sent": len(ARTICLE), "predicate_group": "causal",
              "sections_synthesized": [{"index": s["index"], "heading": s["heading"]}
                                       for s in sections_of()],
              "prompt": corpus.prompt_record("warp-mode/3#extract", "warp-mode/3", "extract",
                                             "System prompt.", "Article: {{full_text}}",
                                             {"full_text": ARTICLE, "citation": "Example (2019)"},
                                             rendered_user="Article: " + ARTICLE)}
    record.update(overrides)
    return record


@pytest.fixture()
def paper(tmp_path):
    directory = write_paper(tmp_path / "paper")
    state = state_for(directory, extraction=live_extraction())
    return state, directory


# --- document provenance ----------------------------------------------------------------

def test_the_document_record_carries_identity_text_and_structure(paper):
    state, directory = paper
    corpus.ensure(state, directory)
    document = state["corpus"]["document"]
    assert document["doc_id"] == ct.document_id(pdf_bytes=b"%PDF-1.4 dune")
    assert document["doi"] == "10.9999/dune" and document["document_id"] == "10.9999/dune"
    assert document["pdf_sha256"] and document["pdf_bytes"] == len(b"%PDF-1.4 dune")
    text = document["text"]
    assert text["sha256"] == ct.text_sha256(ct.canonicalize(ARTICLE))
    assert text["characters"] == len(ct.canonicalize(ARTICLE))
    assert text["conversion"] == "docling+font"
    assert text["extractor"]["version"] == corpus.EXTRACTOR_VERSION
    assert text["extractor"]["heading_levels"] == "docling+font"
    assert document["structure"]["sections"] == len(sections_of())
    assert document["gaps"] == []
    # The canonical text is written where the export and the offsets can find it.
    assert corpus.canonical_path(directory).read_text(encoding="utf-8") == ct.canonicalize(ARTICLE)


def test_section_offsets_carry_the_reviewers_own_section_keys(paper):
    state, directory = paper
    corpus.ensure(state, directory)
    offsets = state["corpus"]["document"]["section_offsets"]
    assert [entry["section"] for entry in offsets] == [s["section"] for s in sections_of()]
    assert [entry["role"] for entry in offsets] == [s["role"] for s in sections_of()]
    text = corpus.read_canonical(directory, state)
    for entry in offsets:
        assert ct.text_sha256(text[entry["body_start"]:entry["body_end"]]) == entry["text_sha256"]


def test_a_document_with_no_pdf_or_text_says_so_instead_of_failing(tmp_path):
    directory = tmp_path / "empty"
    directory.mkdir()
    state = state_for(directory)
    corpus.ensure(state, directory)
    document = state["corpus"]["document"]
    assert document["doc_id"].startswith("doc:local:")
    assert document["text"]["sha256"] is None
    assert any("no converted text" in gap for gap in document["gaps"])
    assert any("PDF is not stored" in gap for gap in document["gaps"])


def test_ensure_is_idempotent(paper):
    state, directory = paper
    once = copy.deepcopy(corpus.ensure(state, directory))
    twice = corpus.ensure(state, directory)
    for key in ("doc_id", "text_id", "pdf_sha256", "section_offsets", "created"):
        assert once["document"][key] == twice["document"][key]


# --- extraction provenance --------------------------------------------------------------

def test_a_live_run_records_the_model_the_prompt_and_the_clock(paper):
    state, directory = paper
    registered = corpus.register_extraction(state, directory)
    run = state["corpus"]["runs"][0]
    assert run["run_id"] == registered["run_id"] and run["run_id"].startswith("run:")
    assert not run["reconstructed"] and run["gaps"] == []
    assert run["started_at"] == "2026-11-20T10:00:00+00:00"
    assert run["completed_at"] == "2026-11-20T10:02:00+00:00"
    assert run["generation"]["model"] == "claude-opus-5-5"
    assert run["generation"]["max_tokens"] == 48000 and run["generation"]["temperature"] == 0
    assert "api_key_env" not in run["generation"]          # a key's name is not corpus material
    assert run["prompt"]["system"] == "System prompt."
    assert run["prompt"]["id"] == "warp-mode/3#extract"
    assert run["pipeline"]["corpus_format"] == corpus.CORPUS_FORMAT
    assert run["text_sha256"] == state["corpus"]["document"]["text"]["sha256"]
    assert run["produced"] == ["f1", "f2"]
    assert all(finding["run_id"] == run["run_id"] for finding in state["findings"])


def test_the_exact_prompt_is_kept_but_the_article_is_not_copied_into_it():
    long_article = ARTICLE * 10          # longer than VARIABLE_LIMIT, as a real one is
    record = corpus.prompt_record("stage/1#extract", "stage/1", "extract", "System.",
                                 "Article: {{full_text}}",
                                 {"full_text": long_article, "citation": "Example (2019)"},
                                 rendered_user="Article: " + long_article)
    assert record["system"] == "System." and record["user_template"] == "Article: {{full_text}}"
    assert record["variables"]["citation"] == "Example (2019)"
    elided = record["variables"]["full_text"]
    assert elided["elided"] and elided["characters"] == len(long_article)
    assert elided["sha256"] == corpus.digest(long_article)
    # The hash is of the prompt as sent, so the bytes stay verifiable.
    assert record["rendered_sha256"] == corpus.digest("System." + "\n\n" + "Article: "
                                                      + long_article)
    # A short variable is kept as it is: there is nothing to save by hashing it.
    short = corpus.prompt_record("s/1", "s/1", "extract", "System.", "{{citation}}",
                                 {"citation": "Example (2019)"}, rendered_user="Example (2019)")
    assert short["variables"]["citation"] == "Example (2019)"


def test_a_reconstructed_run_is_marked_and_lists_what_was_never_recorded(tmp_path):
    directory = write_paper(tmp_path / "old")
    state = state_for(directory, extraction={"prompt_version": "warp-mode/2#extract",
                                             "model": {"model": "gemma4:31b"},
                                             "conversion": "docling+font"})
    registered = corpus.register_extraction(state, directory, reconstructed=True)
    run = state["corpus"]["runs"][0]
    assert run["reconstructed"] and run["run_id"].startswith("run:reconstructed:")
    assert run["started_at"] is None and run["completed_at"] is None
    assert run["prompt"]["version"] == "warp-mode/2#extract" and run["prompt"]["system"] is None
    gaps = " | ".join(registered["gaps"])
    assert "reconstructed" in gaps and "exact prompt text was not recorded" in gaps
    assert "start and finish times were not recorded" in gaps
    assert "call's usage was not recorded" in gaps
    assert "which sections it was given" in gaps
    # Deterministic: the same saved paper reconstructs the same id.
    again = state_for(write_paper(tmp_path / "old2"),
                      extraction={"prompt_version": "warp-mode/2#extract",
                                  "model": {"model": "gemma4:31b"}, "conversion": "docling+font"})
    corpus.register_extraction(again, tmp_path / "old2", reconstructed=True)
    assert again["corpus"]["runs"][0]["run_id"] == run["run_id"]


# --- passages ----------------------------------------------------------------------------

def test_passages_are_located_in_the_canonical_text_and_placed_in_its_structure(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    text = corpus.read_canonical(directory, state)
    passages = state["corpus"]["passages"]
    assert len(passages) == 2
    for finding in state["findings"]:
        assert len(finding["passage_ids"]) == 1
        passage = passages[finding["passage_ids"][0]]
        assert text[passage["start"]:passage["end"]] == passage["text"]
        assert passage["resolution"]["verbatim"] is True
        assert passage["section"] == "results"
        assert passage["section_cited"] == "results"
        assert passage["paragraph_id"] and passage["sentence_ids"]
        assert passage["passage_id"].startswith(passage["text_id"] + "@")


def test_a_quotation_that_is_not_in_the_article_gets_no_offsets(paper):
    state, directory = paper
    state["findings"][0]["source_span"] = {"section": "results",
                                           "text": "Goats were released in 1978."}
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    assert finding["passage_ids"] == []
    assert finding["unresolved_spans"][0]["resolution"]["mode"] == "not_found"
    assert len(state["corpus"]["passages"]) == 1


def test_two_sentences_quoting_the_same_passage_share_one_passage(paper):
    state, directory = paper
    state["findings"][1]["source_span"] = {"section": "results", "text": CAUSAL}
    corpus.register_extraction(state, directory)
    first, second = state["findings"]
    assert first["passage_ids"] == second["passage_ids"]
    assert len(state["corpus"]["passages"]) == 1


def test_one_sentence_can_cite_several_passages(paper):
    state, directory = paper
    state["findings"][0]["source_spans"] = [
        {"section": "methods", "text": "Six of the twelve plots were fenced to exclude deer."}]
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    assert len(finding["passage_ids"]) == 2
    sections = {state["corpus"]["passages"][pid]["section"] for pid in finding["passage_ids"]}
    assert sections == {"results", "methods"}


def test_passages_in_an_annotations_fragment_are_read_too(paper):
    state, directory = paper
    state["findings"][0]["annotation"] = {
        "format": rs.ANNOTATION_FORMAT,
        "fragment": {"records": {"causal_statements": [
            {"id": "@s1", "source_spans": [{"text": "Browsing scars were counted on 240 culms.",
                                            "section": "results"}]}]}}}
    corpus.register_extraction(state, directory)
    quoted = {state["corpus"]["passages"][pid]["text"]
              for pid in state["findings"][0]["passage_ids"]}
    assert "Browsing scars were counted on 240 culms." in quoted


# --- revision history ---------------------------------------------------------------------

def test_the_history_starts_with_the_models_own_wording(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    history = corpus.revisions(state, state["findings"][0])
    assert history[0]["action"] == "generated" and history[0]["agent"] == "llm"
    assert history[0]["text"] == CAUSAL and history[0]["by"] == "claude-opus-5-5"
    assert history[0]["at"] == "2026-11-20T10:02:00+00:00"


def test_a_correction_is_appended_and_the_earlier_wording_is_kept(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    before = finding["sentence"]
    finding.update(sentence="Planting increased dune height by 0.4 m.", revision=1,
                   review="pending")
    corpus.log_revision(finding, action="corrected", agent="human", by="T. Reviewer",
                        before=before, after=finding["sentence"], status="corrected")
    corpus.log_revision(finding, action="verified", agent="human", by="T. Reviewer",
                        status="accepted")
    history = corpus.revisions(state, finding)
    assert [entry["action"] for entry in history] == ["generated", "corrected", "verified"]
    assert history[1]["before"] == before and history[1]["after"] == finding["sentence"]
    assert history[1]["agent"] == "human" and history[1]["by"] == "T. Reviewer"
    # The generated wording is still readable, and so is every step after it.
    assert finding["original_sentence"] == CAUSAL


def test_a_revision_must_name_a_known_agent_and_status(paper):
    state, _ = paper
    finding = state["findings"][0]
    with pytest.raises(ValueError, match="agent must be"):
        corpus.log_revision(finding, action="corrected", agent="robot")
    with pytest.raises(ValueError, match="status must be"):
        corpus.log_revision(finding, action="corrected", agent="human", status="maybe")


def test_the_annotations_own_history_is_read_from_its_envelope(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    finding["review"] = "verified"
    corpus.log_revision(finding, action="verified", agent="human", by="T. Reviewer",
                        status="accepted", at="2026-11-20T12:00:00+00:00")
    finding["annotation"] = {
        "format": rs.ANNOTATION_FORMAT, "created": "2026-11-21T09:00:00+00:00",
        "model": {"model": "claude-opus-5-5"}, "fragment": {}, "fragment_hash": "h1",
        "inputs_hash": "i1",
        "drafts": [{"created": "2026-11-21T09:00:00+00:00", "inputs_hash": "i1",
                    "draft": {"raw": "model output"}}],
        "manual_edits": [{"at": "2026-11-21T10:00:00+00:00", "by": "T. Reviewer",
                          "note": "wrong predicate", "before_hash": "h0"}],
        "failed_attempts": [{"at": "2026-11-21T09:30:00+00:00", "error": "endpoint timed out"}],
        "review": {"decision": "accepted", "by": "T. Reviewer", "at": "2026-11-21T11:00:00+00:00",
                   "fragment_hash": "h1", "inputs_hash": "i1"}}
    history = corpus.revisions(state, finding)
    actions = [(entry["target"], entry["action"], entry["agent"]) for entry in history]
    assert actions == [("sentence", "generated", "llm"), ("sentence", "verified", "human"),
                       ("annotation", "fitted", "llm"), ("annotation", "failed", "program"),
                       ("annotation", "corrected", "human"), ("annotation", "accepted", "human")]
    assert history[-1]["status"] == "accepted"
    # The model's own output is in the history, not replaced by the correction.
    assert history[2]["note"].startswith("the model's own output")


def test_an_undated_revision_is_reported_as_a_gap_not_invented(tmp_path):
    directory = write_paper(tmp_path / "old")
    state = state_for(directory, extraction={"prompt_version": "warp-mode/2#extract"})
    state["findings"][0].update(sentence="Edited long ago.", revision=2, review="verified")
    state["findings"][0]["revisions"] = []
    corpus.register_extraction(state, directory, reconstructed=True)
    history = corpus.revisions(state, state["findings"][0])
    corrected = next(entry for entry in history if entry["action"] == "corrected")
    assert corrected["agent"] is None and corrected["at"] is None
    assert "before the revision history existed" in corrected["note"]
    verified = next(entry for entry in history if entry["action"] == "verified")
    assert verified["agent"] is None and "were not kept" in verified["note"]
    # The generated wording still comes first, undated or not.
    assert history[0]["action"] == "generated"


def test_a_legacy_camo_annotation_keeps_what_it_has(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    finding["annotation"] = {"revision": 0, "model": {"model": "claude-opus-5-5"},
                             "created": "2026-11-22T09:00:00+00:00",
                             "result": {"camo_record": {"edges": []}}}
    history = corpus.revisions(state, finding)
    assert history[-1]["target"] == "annotation" and history[-1]["action"] == "fitted"
    assert "keeps no draft history" in history[-1]["note"]


# --- coverage ------------------------------------------------------------------------------

def test_coverage_separates_a_models_silence_from_a_confirmed_absence(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    structure = corpus.load_structure(directory, state)
    rows = {row["unit_id"]: row for row in corpus.coverage(state, structure)}
    statuses = {row["status"] for row in rows.values()}
    assert statuses == {"yielded", "no_findings_reported"}
    silent = next(row for row in rows.values() if row["status"] == "no_findings_reported")
    assert "reported nothing here" in silent["basis"] and silent["reviewer"] is None
    corpus.set_coverage(state, [silent["unit_id"]], "confirmed_absent", by="T. Reviewer",
                        note="no finding in this paragraph")
    after = {row["unit_id"]: row for row in corpus.coverage(state, structure)}
    assert after[silent["unit_id"]]["status"] == "confirmed_absent"
    assert after[silent["unit_id"]]["reviewer"]["by"] == "T. Reviewer"
    assert after[silent["unit_id"]]["reviewer"]["agent"] == "human"
    # And it can be withdrawn, back to what the run alone supports.
    corpus.set_coverage(state, [silent["unit_id"]], "unreviewed")
    assert corpus.coverage(state, structure)[0]["status"] in corpus.COVERAGE_STATUSES
    again = {row["unit_id"]: row for row in corpus.coverage(state, structure)}
    assert again[silent["unit_id"]]["status"] == "no_findings_reported"


def test_a_section_no_run_was_given_is_out_of_scope(tmp_path):
    directory = write_paper(tmp_path / "scoped")
    chosen = [0, 1, 2]              # the title, methods and results, not the discussion
    sections = [{"index": s["index"], "heading": s["heading"]}
                for s in sections_of() if s["index"] in chosen]
    state = state_for(directory, include=chosen,
                      extraction=live_extraction(sections_synthesized=sections))
    corpus.register_extraction(state, directory)
    structure = corpus.load_structure(directory, state)
    rows = corpus.coverage(state, structure)
    discussion = [row for row in rows if row["section"] == "discussion"]
    assert discussion and all(row["status"] == "out_of_scope" for row in discussion)
    assert all("no run was given this section" in row["basis"] for row in discussion)


def test_a_run_that_did_not_record_its_scope_leaves_passages_unreviewed_not_excluded(tmp_path):
    directory = write_paper(tmp_path / "unknown")
    state = state_for(directory, extraction={"prompt_version": "warp-mode/2#extract"})
    corpus.register_extraction(state, directory, reconstructed=True)
    structure = corpus.load_structure(directory, state)
    rows = corpus.coverage(state, structure)
    statuses = {row["status"] for row in rows}
    assert "out_of_scope" not in statuses
    assert "unreviewed" in statuses
    unreviewed = next(row for row in rows if row["status"] == "unreviewed")
    assert "whether this paragraph was read is unknown" in unreviewed["basis"]


def test_a_failed_run_is_not_a_confirmed_absence(paper):
    state, directory = paper
    state["extraction"]["status"] = "failed"
    state["extraction"]["error"] = "the endpoint timed out"
    state["findings"] = []
    corpus.register_extraction(state, directory)
    structure = corpus.load_structure(directory, state)
    rows = corpus.coverage(state, structure)
    assert {row["status"] for row in rows} == {"extraction_failed"}
    assert corpus.coverage_summary(rows)["by_status"]["confirmed_absent"] == 0


def test_a_paper_no_run_has_read_is_unreviewed(paper):
    state, directory = paper
    state.pop("extraction", None)
    corpus.ensure(state, directory)
    structure = corpus.load_structure(directory, state)
    rows = corpus.coverage(state, structure)
    assert {row["status"] for row in rows} == {"unreviewed"}
    assert all("no extraction run has read this paper" in row["basis"] for row in rows)


def test_only_a_person_can_record_an_absence(paper):
    state, _ = paper
    with pytest.raises(ValueError, match="status must be"):
        corpus.set_coverage(state, ["x"], "no_findings_reported")
    with pytest.raises(ValueError, match="status must be"):
        corpus.set_coverage(state, ["x"], "yielded")
    with pytest.raises(ValueError, match="agent must be"):
        corpus.set_coverage(state, ["x"], "confirmed_absent", agent="robot")


# --- the records the export writes -----------------------------------------------------------

def test_a_sentence_record_carries_the_prose_the_sentence_and_the_history(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    found = corpus.records(state, directory, include_text=False)
    sentence = next(record for record in found["sentences"] if record["finding_id"] == "f1")
    assert sentence["sentence_id"].startswith("isent:")
    assert sentence["sentence"] == CAUSAL and sentence["original_sentence"] == CAUSAL
    assert sentence["edited"] is False and sentence["review_status"] == "unreviewed"
    assert sentence["doi"] == "10.9999/dune"
    assert sentence["run_id"] == state["corpus"]["runs"][0]["run_id"]
    assert sentence["provenance_complete"] and sentence["gaps"] == []
    passage = sentence["passages"][0]
    assert passage["context"]["before"] and passage["context"]["after"] is not None
    assert passage["context"]["window"] == 600
    assert sentence["revisions"][0]["action"] == "generated"


def test_a_sentence_identifier_survives_an_edit(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    before = corpus.records(state, directory, include_text=False)["sentences"][0]["sentence_id"]
    finding = state["findings"][0]
    finding.update(sentence="Reworded by hand.", revision=1)
    corpus.log_revision(finding, action="corrected", agent="human", by="T. Reviewer",
                        before=CAUSAL, after="Reworded by hand.", status="corrected")
    after = corpus.records(state, directory, include_text=False)["sentences"][0]
    assert after["sentence_id"] == before and after["edited"] is True


def test_an_annotation_record_links_the_sentence_to_its_representation(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    finding["review"] = "verified"
    finding["annotation"] = {
        "format": rs.ANNOTATION_FORMAT, "kind": "warp", "created": "2026-11-21T09:00:00+00:00",
        "model": copy.deepcopy(PROFILE), "dependency": {"commit": "abc"},
        "fragment": {"records": {"causal_statements": [{"id": "@s1", "predicate": "causes"}]}},
        "fragment_hash": "h1", "inputs_hash": "i1", "drafts": [{"draft": {"raw": "x"}}],
        "validation": {"valid": True, "errors": 0, "warnings": 1, "open_items": [],
                       "fragment_hash": "h1"},
        "grounding": {"status": "complete", "selected_terms": [{"id": "ENVO:00000179"}],
                      "fragment_hash": "h1"},
        "review": {"decision": "accepted", "by": "T. Reviewer", "at": "2026-11-21T11:00:00+00:00",
                   "fragment_hash": "h1", "inputs_hash": "i1"}}
    state["assembly"] = {"statement_findings": {"warp:statement/f1-s1": "f1"}}
    found = corpus.records(state, directory, include_text=False)
    record = found["annotations"][0]
    assert record["kind"] == "warp" and record["sentence_id"] == found["sentences"][0]["sentence_id"]
    assert record["representation"]["kind"] == "warp-fragment"
    assert record["representation"]["fragment"]["records"]["causal_statements"][0]["id"] == "@s1"
    assert record["validation"]["valid"] is True
    assert record["terminology"]["selected_terms"] == ["ENVO:00000179"]
    # The annotation's own provenance, in the shape a run reports it.
    assert record["generation"]["model"] == "claude-opus-5-5"
    assert record["generation"]["max_tokens"] == 32000     # the annotate default
    assert "api_key_env" not in record["generation"]
    assert record["dependency"] == {"commit": "abc"}
    assert record["created"] == "2026-11-21T09:00:00+00:00"
    assert record["statement_ids"] == ["warp:statement/f1-s1"]
    assert record["review"]["decision"] == "accepted"
    assert "drafts" not in record
    assert corpus.records(state, directory, with_drafts=True,
                          include_text=False)["annotations"][0]["drafts"]


def test_a_camo_annotation_exports_its_record_and_graph(paper):
    state, directory = paper
    state["schema"] = {"kind": "camo"}
    corpus.register_extraction(state, directory)
    finding = state["findings"][0]
    finding["review"] = "verified"
    finding["annotation"] = {"revision": 0, "model": "claude-opus-5-5",
                             "created": "2026-11-22T09:00:00+00:00",
                             "result": {"camo_record": {"edges": [{"id": "e1"}]},
                                        "graph": {"id": "camo:graph/1"},
                                        "grounding": {"status": "complete", "selected_terms": []},
                                        "rosetta": {"sentence": "Planting causes height."},
                                        "checks": {"flags": []}}}
    record = corpus.records(state, directory, include_text=False)["annotations"][0]
    assert record["kind"] == "camo" and record["representation"]["kind"] == "camo-record"
    assert record["representation"]["camo_record"]["edges"][0]["id"] == "e1"
    assert record["statement_ids"] == ["camo:graph/1"]
    assert record["rendering"]["sentence"] == "Planting causes height."


def test_records_survive_a_paper_with_no_converted_text(tmp_path):
    directory = tmp_path / "unconverted"
    directory.mkdir()
    state = state_for(directory)
    found = corpus.records(state, directory)
    assert found["sentences"] == [] and found["errors"]
    assert "no converted text" in found["errors"][0]


def test_the_corpus_block_round_trips_through_json(paper):
    state, directory = paper
    corpus.register_extraction(state, directory)
    reloaded = rs.upgrade(json.loads(json.dumps(state)))
    assert reloaded["corpus"] == state["corpus"]
    assert corpus.records(reloaded, directory, include_text=False)["passages"] == \
        corpus.records(state, directory, include_text=False)["passages"]


def test_backfill_is_idempotent_and_never_overwrites_a_live_run(tmp_path):
    directory = write_paper(tmp_path / "paper")
    state = state_for(directory, extraction=live_extraction())
    corpus.register_extraction(state, directory)
    live = state["corpus"]["runs"][0]["run_id"]
    first = corpus.backfill(state, directory)
    second = corpus.backfill(state, directory)
    assert first["run_id"] == second["run_id"]
    assert len(state["corpus"]["runs"]) == 2       # the live run is still there
    assert live in {run["run_id"] for run in state["corpus"]["runs"]}
    # The findings keep the run they were really generated by.
    assert all(finding["run_id"] == live for finding in state["findings"])
