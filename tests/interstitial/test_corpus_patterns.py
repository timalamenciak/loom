"""Pattern abstraction: one finding, six representations, and what they share.

The headline is the brief's own example. Two findings that say different things
about different systems in the same grammatical shape must come out as
instances of one abstract pattern while keeping their lexical and semantic
distinctions. That is tested against the offline fixture parser, so it runs
anywhere, and again against the real spaCy pipeline where it is installed.
"""
from __future__ import annotations

import json

import pytest

from apps.interstitial.engine import corpus
from apps.interstitial.engine import corpus_align as ca
from apps.interstitial.engine import corpus_parse as cp
from apps.interstitial.engine import corpus_patterns as pt
from apps.interstitial.engine import review_state as rs
from tests.interstitial import warp_fixtures as fx

# A pair in the brief's shape, long enough that a word stays outside the roles:
# the shared structure is then visible at the abstract levels and the
# distinction is still visible in the pattern string itself.
GRAZING = "The grazing treatment increased plant diversity in the uplands."
FIRE = "The fire treatment reduced shrub cover in the lowlands."
ARTICLE = f"""# Grassland management

## Methods

Plots were grazed, burned or left untreated for five years.

## Results

{GRAZING}

{FIRE}
"""
ROLES = {
    "f1": {"source_entity": "The grazing treatment", "predicate": "increased",
           "target_entity": "plant diversity"},
    "f2": {"source_entity": "The fire treatment", "predicate": "reduced",
           "target_entity": "shrub cover"},
}
SENTENCES = {"f1": GRAZING, "f2": FIRE}


def write_paper(directory, markdown=ARTICLE):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "article.pdf").write_bytes(b"%PDF-1.4 grass")
    corpus.markdown_path(directory, "docling+font").write_text(markdown, encoding="utf-8")
    return directory


def state_for(directory, markdown=ARTICLE):
    from apps.interstitial.engine import corpus_text as ct
    from apps.interstitial.engine.extract_findings import (
        section_depths,
        section_overview,
        split_sections,
    )
    text = ct.canonicalize(markdown)
    state = rs.new_state("e" * 32, "grass.pdf", schema={"kind": "warp", "dependency": {}},
                         models={"extract": "opus", "annotate": "opus"}, conversion="docling+font")
    state.update(busy=False, converted_with="docling+font",
                 sections=section_overview(split_sections(text), section_depths(text)),
                 citation="Example (2020). Grassland management.",
                 source_document={"record": {"doi": "10.9999/grass"}, "provenance": {},
                                  "warnings": []})
    state["findings"] = [
        {"finding_id": key, "sentence": sentence, "original_sentence": sentence,
         "kind": "result", "topics": ["cause_effect"], "attribution": "authors_data",
         "review": "pending", "revision": 0, "annotation": None,
         "checks": {"span_status": "exact"},
         "source_span": {"section": "results", "text": sentence}}
        for key, sentence in SENTENCES.items()]
    state["extraction"] = {"prompt_version": "warp-mode/3#extract", "conversion": "docling+font",
                           "completed_at": "2026-11-20T10:00:00+00:00",
                           "sections_synthesized": [{"index": entry["index"],
                                                     "heading": entry["heading"]}
                                                    for entry in state["sections"]]}
    state = rs.upgrade(state)
    corpus.register_extraction(state, directory)
    return state


def align(state, directory, finding, roles):
    """Hand-built alignments, as a model would propose them for this sentence."""
    structure = corpus.load_structure(directory, state)
    sentence_id = corpus.sentence_id(corpus.doc_id_of(state), finding.get("run_id") or "",
                                     finding["finding_id"])
    _, windows = ca.items_for(state, structure, [finding])
    records = [ca.resolve(state, structure, finding,
                          {"finding_id": finding["finding_id"], "role": role,
                           "source_quotations": [text], "sentence_quotations": [text],
                           "operations": ["COPY"]},
                          sentence_id=sentence_id,
                          windows=windows[finding["finding_id"]])
               for role, text in roles.items()]
    finding["alignments"] = ca.envelope(state, finding, records)
    return records


def by_id(state, finding_id):
    return next(f for f in state["findings"] if f["finding_id"] == finding_id)


def built(tmp_path, parser, *, aligned=True):
    directory = write_paper(tmp_path / "grass")
    state = state_for(directory)
    cp.analyse_paper(parser, state, directory)
    if aligned:
        for key, roles in ROLES.items():
            align(state, directory, by_id(state, key), roles)
    return state, directory


def levels_of(records):
    return {record["level"]: record for record in records}


@pytest.fixture()
def parser():
    return fx.FixtureParser()


@pytest.fixture()
def paper(tmp_path, parser):
    return built(tmp_path, parser)


# --- the six levels ------------------------------------------------------------------------

def test_a_finding_is_represented_at_every_level(paper):
    state, directory = paper
    records = pt.patterns_for(state, directory, by_id(state, "f1"))
    assert [record["level"] for record in records] == list(pt.LEVELS)
    for record in records:
        assert record["format"] == pt.PATTERN_FORMAT
        assert record["inputs"] == list(pt.LEVEL_INPUTS[record["level"]])
        assert record["finding_id"] == "f1" and record["sentence"] == GRAZING
        assert record["sentence_id"].startswith("isent:")
        assert record["provenance"]["patterns"] == pt.PATTERN_VERSION
        assert record["provenance"]["parse"]
        assert record["available"] is (record["level"] != "ontology_constrained")


def test_every_level_declares_which_layers_it_rests_on():
    assert set(pt.LEVEL_INPUTS) == set(pt.LEVELS)
    assert pt.LEVEL_INPUTS["pos"] == ("parser",)
    assert pt.LEVEL_INPUTS["dependency"] == ("parser",)
    assert "alignment" in pt.LEVEL_INPUTS["semantic_role"]
    assert "ontology" in pt.LEVEL_INPUTS["ontology_constrained"]


def test_the_grammatical_levels_need_no_semantic_layer(tmp_path, parser):
    """A parse is a fact on its own; a role pattern is not."""
    state, directory = built(tmp_path, parser, aligned=False)
    records = levels_of(pt.patterns_for(state, directory, by_id(state, "f1")))
    assert records["pos"]["available"] and records["dependency"]["available"]
    for level in ("surface", "lemma", "semantic_role", "ontology_constrained"):
        assert records[level]["available"] is False
        assert records[level]["pattern_id"] is None
        assert records[level]["reason"]
    assert "no semantic alignment" in records["semantic_role"]["reason"]


def test_the_dependency_level_records_the_shape_and_its_flags(paper):
    state, directory = paper
    record = levels_of(pt.patterns_for(state, directory, by_id(state, "f1")))["dependency"]
    assert record["pattern"] == "VERB/active(dobj:NOUN, nsubj:NOUN, prep:ADP)"
    assert record["root_pos"] == "VERB" and record["voice"] == "active"
    assert record["arcs"] == sorted(record["arcs"])          # sorted, so order-independent
    for flag in ("negated", "modal", "conditional", "comparative"):
        assert record[flag] is False
    assert record["derived_by"] == "parser" and record["validated"] is False


def test_the_semantic_level_names_the_roles_and_keeps_their_wording(paper):
    state, directory = paper
    record = levels_of(pt.patterns_for(state, directory, by_id(state, "f1")))["semantic_role"]
    assert record["pattern"] == "{source_entity} -[{predicate}]-> {target_entity}"
    assert sorted(record["roles"]) == ["predicate", "source_entity", "target_entity"]
    # The distinction the abstraction removes is still in the record.
    assert record["roles"]["source_entity"]["text"] == "The grazing treatment"
    assert record["roles"]["target_entity"]["head"]["lemma"]
    assert record["roles"]["predicate"]["evidence_class"] == "copied"
    assert record["roles"]["predicate"]["operations"] == ["COPY"]


def test_a_sentence_with_more_roles_gets_flags_and_contexts(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    align(state, directory, finding, {**ROLES["f1"], "spatial_context": "in the uplands"})
    record = levels_of(pt.patterns_for(state, directory, finding))["semantic_role"]
    assert record["contexts"] == ["spatial_context"]
    assert "@spatial_context" in record["pattern"]


# --- the brief's example --------------------------------------------------------------------

def shared_and_distinct(state, directory):
    first = levels_of(pt.patterns_for(state, directory, by_id(state, "f1")))
    second = levels_of(pt.patterns_for(state, directory, by_id(state, "f2")))
    shared = [level for level in pt.LEVELS
              if first[level]["available"] and second[level]["available"]
              and first[level]["pattern_id"] == second[level]["pattern_id"]]
    distinct = [level for level in pt.LEVELS
                if first[level]["available"] and second[level]["available"]
                and first[level]["pattern_id"] != second[level]["pattern_id"]]
    return first, second, shared, distinct


def test_two_findings_share_the_abstract_pattern_and_keep_their_distinctions(paper):
    """The brief's example: one shape, two claims, both representable as both."""
    state, directory = paper
    first, second, shared, distinct = shared_and_distinct(state, directory)
    assert set(shared) == {"pos", "dependency", "semantic_role"}
    assert set(distinct) == {"surface", "lemma"}
    # Shared: the same structure, by identifier.
    assert first["dependency"]["pattern"] == second["dependency"]["pattern"]
    assert first["semantic_role"]["pattern"] == second["semantic_role"]["pattern"]
    # Kept: the words outside the roles stay in the pattern, and the words
    # inside them stay in the slots. Nothing lexical is lost at either place.
    assert "uplands" in first["surface"]["pattern"]
    assert "lowlands" in second["surface"]["pattern"]
    assert first["lemma"]["pattern"] != second["lemma"]["pattern"]
    assert first["semantic_role"]["roles"]["source_entity"]["text"] == "The grazing treatment"
    assert second["semantic_role"]["roles"]["source_entity"]["text"] == "The fire treatment"
    assert first["semantic_role"]["roles"]["predicate"]["text"] == "increased"
    assert second["semantic_role"]["roles"]["predicate"]["text"] == "reduced"
    assert first["pos"]["pattern"] == second["pos"]["pattern"]


def test_the_same_holds_for_the_real_parser(tmp_path, spacy_parser):
    state, directory = built(tmp_path, spacy_parser)
    first, second, shared, distinct = shared_and_distinct(state, directory)
    assert {"pos", "dependency", "semantic_role"} <= set(shared)
    assert {"surface", "lemma"} <= set(distinct)
    assert first["dependency"]["pattern"].startswith("VERB/active(")
    assert first["dependency"]["voice"] == "active"


def test_recurrence_is_what_a_shared_identifier_counts(paper):
    state, directory = paper
    records = pt.records_for(state, directory)
    assert len(records) == len(pt.LEVELS) * 2
    found = {entry["level"]: entry for entry in pt.recurring(records, minimum=2)}
    assert set(found) == {"pos", "dependency", "semantic_role"}
    assert found["dependency"]["count"] == 2
    assert sorted(found["dependency"]["findings"]) == [
        f"{state['id'][:8]}/f1", f"{state['id'][:8]}/f2"]
    assert len(found["dependency"]["sentences"]) == 2
    assert found["dependency"]["validated"] == 0
    # A higher bar, or one level, narrows it the obvious way.
    assert pt.recurring(records, minimum=3) == []
    only = pt.recurring(records, level="dependency")
    assert len(only) == 1 and only[0]["pattern_id"] == found["dependency"]["pattern_id"]
    assert pt.recurring(records, level="surface") == []


# --- slots ------------------------------------------------------------------------------------

def test_a_token_claimed_twice_goes_to_the_more_specific_role(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    structure = corpus.load_structure(directory, state)
    sentence_id = corpus.sentence_id(corpus.doc_id_of(state), finding.get("run_id") or "",
                                     finding["finding_id"])
    _, windows = ca.items_for(state, structure, [finding])
    wide = ca.resolve(state, structure, finding,
                      {"finding_id": "f1", "role": "experimental_context",
                       "source_quotations": ["The grazing treatment increased plant diversity"],
                       "sentence_quotations": ["The grazing treatment increased plant diversity"],
                       "operations": ["MERGE"]},
                      sentence_id=sentence_id, windows=windows["f1"])
    narrow = ca.resolve(state, structure, finding,
                        {"finding_id": "f1", "role": "predicate",
                         "source_quotations": ["increased"],
                         "sentence_quotations": ["increased"], "operations": ["COPY"]},
                        sentence_id=sentence_id, windows=windows["f1"])
    analysis = cp.load_sentence_analysis(state, directory, "f1")
    mapped = pt.slot_map(analysis, [wide, narrow])
    by_index = {token["i"]: token["text"] for token in analysis["tokens"]}
    claimed = {by_index[index]: role for index, role in mapped["claims"].items()}
    assert claimed["increased"] == "predicate"
    assert claimed["grazing"] == "experimental_context"
    assert mapped["roles"]["predicate"]["tokens"] == [
        index for index, token in by_index.items() if token == "increased"]


def test_a_run_of_one_role_collapses_to_one_slot(paper):
    state, directory = paper
    record = levels_of(pt.patterns_for(state, directory, by_id(state, "f1")))["surface"]
    assert record["pattern"].count("{source_entity}") == 1
    assert record["pattern"].startswith("{source_entity} {predicate} {target_entity} in the")
    assert sorted(record["slots"]) == ["predicate", "source_entity", "target_entity"]


# --- ontology ------------------------------------------------------------------------------------

def annotate(finding, terms, *, accepted=False, status="complete"):
    envelope = {
        "format": rs.ANNOTATION_FORMAT, "kind": "warp", "created": "2026-11-21T09:00:00+00:00",
        "model": {"model": "claude-opus-5-5"}, "fragment": {}, "fragment_hash": "h1",
        "inputs_hash": "i1",
        "grounding": {"status": status, "selected_terms": terms, "fragment_hash": "h1"},
        "validation": {"valid": True, "fragment_hash": "h1"},
    }
    if accepted:
        envelope["review"] = {"decision": "accepted", "by": "A. Reviewer",
                              "at": "2026-11-21T11:00:00+00:00",
                              "fragment_hash": "h1", "inputs_hash": "i1"}
    finding["annotation"] = envelope
    return envelope


def test_the_ontology_level_needs_a_term_the_annotation_actually_selected(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    without = levels_of(pt.patterns_for(state, directory, finding))["ontology_constrained"]
    assert without["available"] is False and "no annotation" in without["reason"]
    annotate(finding, [{"id": "ENVO:01000621", "label": "plant diversity"},
                       {"id": "ELMO:0000123", "label": "the grazing treatment"}])
    record = levels_of(pt.patterns_for(state, directory, finding))["ontology_constrained"]
    assert record["available"] is True
    assert record["pattern"] == "ELMO:0000123 -> {predicate} -> ENVO:01000621"
    assert record["bound_roles"] == 2
    assert record["terms"]["target_entity"]["id"] == "ENVO:01000621"
    assert record["grounding_status"] == "complete"
    # Selected, but nobody accepted the fit that selected it.
    assert record["validated"] is False


def test_a_term_that_matches_nothing_leaves_the_level_unavailable(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    annotate(finding, [{"id": "NCBITaxon:9999", "label": "Odocoileus virginianus"}])
    record = levels_of(pt.patterns_for(state, directory, finding))["ontology_constrained"]
    assert record["available"] is False
    assert "no selected term matched" in record["reason"]
    assert record["pattern_id"] is None


def test_an_annotation_with_no_term_says_so_rather_than_guessing(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    annotate(finding, [], status="needs_review")
    record = levels_of(pt.patterns_for(state, directory, finding))["ontology_constrained"]
    assert record["available"] is False and "no ontology term" in record["reason"]


# --- derived against validated ---------------------------------------------------------------------

def test_validated_is_true_only_where_a_person_accepted_the_semantic_input(paper):
    state, directory = paper
    finding = by_id(state, "f1")
    annotate(finding, [{"id": "ENVO:01000621", "label": "plant diversity"}], accepted=True)
    before = levels_of(pt.patterns_for(state, directory, finding))
    # The fit is accepted, but the alignments that supply the roles are not.
    assert before["semantic_role"]["validated"] is False
    assert before["ontology_constrained"]["validated"] is False
    ca.review(finding, by="A. Reviewer", decision="accepted")
    after = levels_of(pt.patterns_for(state, directory, finding))
    assert after["surface"]["validated"] is True
    assert after["lemma"]["validated"] is True
    assert after["semantic_role"]["validated"] is True
    assert after["ontology_constrained"]["validated"] is True
    # A parse is never validated by anybody accepting anything.
    assert after["pos"]["validated"] is False
    assert after["dependency"]["validated"] is False
    assert after["pos"]["derived_by"] == "parser"
    assert after["semantic_role"]["derived_by"] == "parser+alignment"


# --- identifiers and edges -------------------------------------------------------------------------

def test_pattern_ids_are_derived_and_scoped_to_their_level():
    assert pt.pattern_id("pos", "NOUN VERB") == pt.pattern_id("pos", "NOUN VERB")
    assert pt.pattern_id("pos", "NOUN VERB") != pt.pattern_id("lemma", "NOUN VERB")
    assert pt.pattern_id("pos", "NOUN VERB") != pt.pattern_id("pos", "NOUN ADJ")
    assert pt.pattern_id("dependency", "x").startswith("pat:depe:")


def test_a_finding_with_no_parse_has_no_patterns(tmp_path):
    directory = write_paper(tmp_path / "grass")
    state = state_for(directory)
    assert pt.patterns_for(state, directory, by_id(state, "f1")) == []
    assert pt.records_for(state, directory) == []


def test_the_records_round_trip_through_json(paper):
    state, directory = paper
    records = pt.records_for(state, directory)
    assert json.loads(json.dumps(records)) == records
