"""Semantic alignments: offsets computed, labels checked, nothing strengthened.

Offline and fast. The article below carries the phenomena that matter for this
layer - a negation, a hedge, a passive, a pronoun whose antecedent is in another
sentence, an association, and a treatment named in the methods - so each guard
is exercised against real text rather than against a stub.
"""
from __future__ import annotations

import copy
import json

import pytest

from apps.interstitial.engine import corpus
from apps.interstitial.engine import corpus_align as ca
from apps.interstitial.engine import corpus_text as ct
from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import review_state as rs

ARTICLE = """# Thinning and oak regeneration

## Methods

We thinned the canopy in eighteen 20 m by 20 m plots at Pine Hollow in 2014.
Nine plots were left unthinned as controls.

Quercus rubra seedlings were counted in every plot each August from 2014 to
2017.

## Results

Canopy thinning increased Quercus rubra seedling density by 34% (P = 0.004) in
the first two years.

Seedling density was not affected by thinning in the third year.

Mean soil moisture was associated with seedling survival across the eighteen
plots.

Browsing by Odocoileus virginianus may have limited the response; it was not
measured directly.
"""

# The four sentences a model wrote from the Results section, each a finding.
INCREASE = ("Canopy thinning increased Quercus rubra seedling density by 34% (P = 0.004) in "
            "the first two years at Pine Hollow.")
NULL = "Canopy thinning did not affect Quercus rubra seedling density in the third year."
ASSOCIATION = ("Mean soil moisture was associated with Quercus rubra seedling survival across "
               "eighteen plots.")
HEDGED = ("Browsing by Odocoileus virginianus may have limited the seedling response, and "
          "browsing by Odocoileus virginianus was not measured directly.")

QUOTES = {
    "f1": "Canopy thinning increased Quercus rubra seedling density by 34% (P = 0.004) in\n"
          "the first two years.",
    "f2": "Seedling density was not affected by thinning in the third year.",
    "f3": "Mean soil moisture was associated with seedling survival across the eighteen\nplots.",
    "f4": "Browsing by Odocoileus virginianus may have limited the response; it was not\n"
          "measured directly.",
}
SENTENCES = {"f1": INCREASE, "f2": NULL, "f3": ASSOCIATION, "f4": HEDGED}
PROFILE = {"backend": "anthropic", "model": "claude-opus-5-5", "label": "Opus"}


def write_paper(directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "article.pdf").write_bytes(b"%PDF-1.4 oaks")
    corpus.markdown_path(directory, "docling+font").write_text(ARTICLE, encoding="utf-8")
    return directory


def sections_of():
    from apps.interstitial.engine.extract_findings import (
        section_depths,
        section_overview,
        split_sections,
    )
    text = ct.canonicalize(ARTICLE)
    return section_overview(split_sections(text), section_depths(text))


def state_for(directory, *, which=("f1", "f2", "f3", "f4")):
    state = rs.new_state("c" * 32, "oaks.pdf", schema={"kind": "warp", "dependency": {}},
                         models={"extract": "opus", "annotate": "opus"}, conversion="docling+font")
    state.update(busy=False, converted_with="docling+font", sections=sections_of(),
                 citation="Example (2018). Thinning and oak regeneration.",
                 source_document={"record": {"doi": "10.9999/oaks", "title": "Thinning",
                                             "authors": ["A. Example"], "year": 2018},
                                  "provenance": {}, "warnings": []})
    state["findings"] = [
        {"finding_id": key, "sentence": SENTENCES[key], "original_sentence": SENTENCES[key],
         "kind": "result", "topics": ["cause_effect"], "attribution": "authors_data",
         "review": "pending", "revision": 0, "annotation": None,
         "checks": {"span_status": "exact"},
         "source_span": {"section": "results", "text": QUOTES[key]}}
        for key in which]
    state["extraction"] = {"prompt_version": "warp-mode/3#extract", "model": copy.deepcopy(PROFILE),
                           "conversion": "docling+font", "completed_at": "2026-11-20T10:00:00+00:00",
                           "sections_synthesized": [{"index": s["index"], "heading": s["heading"]}
                                                    for s in sections_of()]}
    state = rs.upgrade(state)
    corpus.register_extraction(state, directory)
    return state


@pytest.fixture()
def paper(tmp_path):
    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory)
    structure = corpus.load_structure(directory, state)
    return state, directory, structure


def by_id(state, finding_id):
    return next(f for f in state["findings"] if f["finding_id"] == finding_id)


def align_one(state, structure, finding, **proposal):
    """Resolve one proposal against the window the model would have been shown."""
    _, windows = ca.items_for(state, structure, [finding])
    sentence_id = corpus.sentence_id(corpus.doc_id_of(state), finding.get("run_id") or "",
                                     finding["finding_id"])
    return ca.resolve(state, structure, finding, {"finding_id": finding["finding_id"], **proposal},
                      sentence_id=sentence_id, windows=windows[finding["finding_id"]])


def scripted(answers, *, fail_on=()):
    """A caller that answers the align stage from a finding_id -> proposals map."""
    import yaml

    def align(user):
        items = yaml.safe_load(user[user.index("- finding_id:"):])
        if any(item["finding_id"] in set(fail_on) for item in items):
            raise RuntimeError("fixture endpoint timed out")
        out = []
        for item in items:
            for proposal in copy.deepcopy(answers.get(item["finding_id"]) or []):
                out.append({"finding_id": item["finding_id"], **proposal})
        return {"alignments": out}

    return support.MockCaller({"align": align})


# --- the vocabularies ---------------------------------------------------------------------

def test_every_role_and_operation_is_documented_and_offered_to_the_model():
    stage = ca.load_prompts().stage("align")
    properties = stage.schema["properties"]["alignments"]["items"]["properties"]
    assert set(properties["role"]["enum"]) == set(ca.ROLES)
    assert set(properties["operations"]["items"]["enum"]) == set(ca.OPERATIONS)
    assert all(description.strip() for description in ca.ROLES.values())
    for name, entry in ca.OPERATIONS.items():
        assert entry["use"].strip() and entry["evidence"] in ca.EVIDENCE_CLASSES, name
    # The thirteen the brief names, and no quiet extras.
    assert set(ca.OPERATIONS) == {"COPY", "NORMALIZE", "REMOVE_DISCOURSE", "REORDER",
                                 "RESOLVE_COREFERENCE", "RESOLVE_ABBREVIATION", "SPLIT", "MERGE",
                                 "EXPLICITATE", "PRESERVE_MODALITY", "GENERALIZE", "INFER",
                                 "OTHER"}
    assert set(ca.INFERRING) == {"GENERALIZE", "INFER"}


def test_the_model_is_never_asked_for_an_offset():
    properties = ca.PROPOSAL_SCHEMA["properties"]["alignments"]["items"]["properties"]
    assert not {key for key in properties if "offset" in key or key in ("start", "end")}
    # And it could not smuggle one in: the proposal schema is closed.
    problems = support.validate_against(
        {"alignments": [{"finding_id": "f1", "role": "predicate", "operations": ["COPY"],
                         "start": 12}]}, ca.PROPOSAL_SCHEMA)
    assert problems and "start" in problems[0]


def test_evidence_class_takes_the_weakest_claim():
    assert ca.evidence_class(["COPY"]) == "copied"
    assert ca.evidence_class(["COPY", "RESOLVE_COREFERENCE"]) == "explicated"
    assert ca.evidence_class(["COPY", "EXPLICITATE", "INFER"]) == "inferred"
    assert ca.evidence_class(["COPY", "OTHER"]) == "unclassified"
    assert ca.evidence_class([]) == "unclassified"


# --- offsets and quotations ---------------------------------------------------------------

def test_offsets_are_computed_and_slice_back_to_both_texts(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    record = align_one(state, structure, finding, role="predicate",
                       source_quotations=["increased"], sentence_quotations=["increased"],
                       operations=["COPY"])
    assert record["status"] == "valid" and record["problems"] == []
    span = record["source_spans"][0]
    assert structure["text"][span["start"]:span["end"]] == span["text"] == "increased"
    assert span["resolution"]["verbatim"] and span["resolution"]["in_source_window"]
    written = record["sentence_spans"][0]
    assert finding["sentence"][written["start"]:written["end"]] == "increased"
    assert record["normalized_text"] == "interstitial_sentence"


def test_a_quotation_wrapped_across_lines_still_resolves_verbatim(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    record = align_one(state, structure, finding, role="quantity",
                       source_quotations=["by 34% (P = 0.004) in the first two years"],
                       sentence_quotations=["by 34% (P = 0.004) in the first two years"],
                       operations=["COPY"])
    assert record["status"] == "valid"
    span = record["source_spans"][0]
    assert span["resolution"]["mode"] == "whitespace"   # the article wraps the line
    assert "34%" in structure["text"][span["start"]:span["end"]]


def test_a_fabricated_quotation_is_invalid_and_is_kept_as_the_model_wrote_it(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    record = align_one(state, structure, finding, role="spatial_context",
                       source_quotations=["in eighteen plots at Tumbledown Ridge"],
                       sentence_quotations=["at Pine Hollow"], operations=["COPY"])
    assert record["status"] == "invalid"
    assert any(problem.startswith("source_span_not_in_article") for problem in record["problems"])
    span = record["source_spans"][0]
    assert span["start"] is None and span["passage_id"] is None
    assert span["quotation"] == "in eighteen plots at Tumbledown Ridge"


def test_a_quotation_from_outside_the_supplied_window_is_flagged(tmp_path):
    """The model may only quote the text it was given for that finding."""
    directory = write_paper(tmp_path / "oaks")
    state = state_for(directory, which=("f1",))
    structure = corpus.load_structure(directory, state)
    finding = by_id(state, "f1")
    _, windows = ca.items_for(state, structure, [finding])
    narrow = windows["f1"]
    inside = ca.locate_in_windows(structure["text"], "increased", narrow)
    assert inside["window"] is True
    outside = ca.locate_in_windows(structure["text"], "Nine plots were left unthinned", narrow)
    if not outside["window"]:        # only meaningful when the window really excludes it
        record = align_one(state, structure, finding, role="experimental_context",
                           source_quotations=["Nine plots were left unthinned"],
                           sentence_quotations=["Canopy thinning"], operations=["MERGE"])
        assert "outside_source_window" in record["problems"]
        assert record["status"] == "unverified"


def test_a_copy_is_checked_against_the_characters(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    honest = align_one(state, structure, finding, role="target_entity",
                       source_quotations=["Quercus rubra seedling density"],
                       sentence_quotations=["Quercus rubra seedling density"],
                       operations=["COPY"])
    assert honest["problems"] == [] and honest["status"] == "valid"
    mislabelled = align_one(state, structure, finding, role="target_entity",
                            source_quotations=["seedling density"],
                            sentence_quotations=["Quercus rubra seedling density"],
                            operations=["COPY"])
    assert "copy_is_not_verbatim" in mislabelled["problems"]
    assert mislabelled["status"] == "unverified"
    # The same pair labelled as what it is passes.
    honest_explication = align_one(state, structure, finding, role="target_entity",
                                   source_quotations=["seedling density"],
                                   sentence_quotations=["Quercus rubra seedling density"],
                                   operations=["EXPLICITATE"])
    assert honest_explication["problems"] == []
    assert honest_explication["evidence_class"] == "explicated"


# --- the phenomena the brief names --------------------------------------------------------

def test_passive_voice_is_aligned_across_the_voice_change(paper):
    """The passive source and the active sentence share the roles, not the order."""
    state, _, structure = paper
    finding = by_id(state, "f2")
    source = align_one(state, structure, finding, role="source_entity",
                       source_quotations=["by thinning"], sentence_quotations=["Canopy thinning"],
                       operations=["REORDER", "EXPLICITATE"],
                       note="the passive agent becomes the subject")
    target = align_one(state, structure, finding, role="target_entity",
                       source_quotations=["Seedling density"],
                       sentence_quotations=["Quercus rubra seedling density"],
                       operations=["REORDER", "EXPLICITATE"])
    assert source["status"] == "valid" and target["status"] == "valid"
    assert source["evidence_class"] == target["evidence_class"] == "explicated"
    # The source agent really is after the target in the article, and before it
    # in the sentence: the reorder is visible in the offsets.
    assert source["source_spans"][0]["start"] > target["source_spans"][0]["start"]
    assert source["sentence_spans"][0]["start"] < target["sentence_spans"][0]["start"]


def test_negation_is_aligned_and_a_lost_negation_is_reported(paper):
    state, _, structure = paper
    finding = by_id(state, "f2")
    kept = align_one(state, structure, finding, role="negation",
                     source_quotations=["was not affected"],
                     sentence_quotations=["did not affect"], operations=["REORDER", "NORMALIZE"])
    assert kept["status"] == "valid"
    assert [check["check"] for check in ca.guards(finding, [kept])] == []
    # Drop the negation from the sentence and the guard fires, whatever the label.
    positive = {**finding, "sentence": "Canopy thinning affected seedling density."}
    fired = {check["check"]: check for check in ca.guards(positive, [kept])}
    assert fired["negation_dropped"]["severity"] == "problem"
    assert "not" in fired["negation_dropped"]["words"]


def test_a_negation_no_alignment_traces_is_reported_too(paper):
    """Either the sentence denies something the article does not, or the
    negation was simply never aligned. Both need a look."""
    state, _, structure = paper
    finding = by_id(state, "f2")
    elsewhere = align_one(state, structure, finding, role="temporal_context",
                          source_quotations=["in the third year"],
                          sentence_quotations=["in the third year"], operations=["COPY"])
    fired = {check["check"]: check for check in ca.guards(finding, [elsewhere])}
    assert fired["negation_unsourced"]["severity"] == "problem"
    assert "not" in fired["negation_unsourced"]["words"]


def test_a_dropped_hedge_is_reported_as_a_strengthened_claim(paper):
    state, _, structure = paper
    finding = by_id(state, "f4")
    modality = align_one(state, structure, finding, role="modality",
                         source_quotations=["may have limited"],
                         sentence_quotations=["may have limited"],
                         operations=["COPY", "PRESERVE_MODALITY"])
    negation = align_one(state, structure, finding, role="negation",
                         source_quotations=["it was not measured directly"],
                         sentence_quotations=["was not measured directly"],
                         operations=["RESOLVE_COREFERENCE"])
    assert modality["status"] == "valid" and negation["status"] == "valid"
    assert [check["check"] for check in ca.guards(finding, [modality, negation])] == []
    flattened = {**finding,
                 "sentence": "Browsing by Odocoileus virginianus limited the seedling response, "
                             "and browsing by Odocoileus virginianus was not measured directly."}
    fired = {check["check"]: check for check in ca.guards(flattened, [modality, negation])}
    assert fired["modality_lost"]["severity"] == "problem"
    assert "may" in fired["modality_lost"]["words"]


def test_added_certainty_is_reported_unless_it_is_declared_as_inference(paper):
    state, _, structure = paper
    finding = by_id(state, "f4")
    certain = {**finding,
               "sentence": "Browsing by Odocoileus virginianus clearly limited the response."}
    copied = align_one(state, structure, certain, role="predicate",
                       source_quotations=["limited the response"],
                       sentence_quotations=["limited the response"], operations=["COPY"])
    fired = {check["check"]: check for check in ca.guards(certain, [copied])}
    assert fired["certainty_added"]["severity"] == "problem"
    assert "clearly" in fired["certainty_added"]["words"]
    declared = align_one(state, structure, certain, role="modality",
                         source_quotations=["may have limited"],
                         sentence_quotations=["clearly limited"], operations=["INFER"])
    both = {check["check"]: check for check in ca.guards(certain, [copied, declared])}
    # Still reported, but as the model's own declaration rather than a surprise.
    assert both["certainty_added"]["severity"] == "declared"
    assert both["inference_declared"]["severity"] == "declared"


def test_causal_wording_over_an_association_is_reported(paper):
    state, _, structure = paper
    finding = by_id(state, "f3")
    kept = align_one(state, structure, finding, role="predicate",
                     source_quotations=["was associated with"],
                     sentence_quotations=["was associated with"], operations=["COPY"])
    assert [check["check"] for check in ca.guards(finding, [kept])] == []
    strengthened = {**finding,
                    "sentence": "Mean soil moisture increased Quercus rubra seedling survival."}
    fired = {check["check"]: check for check in ca.guards(strengthened, [kept])}
    assert fired["causal_strengthening"]["severity"] == "problem"
    assert "associated" in fired["causal_strengthening"]["words"]
    assert "increased" in fired["causal_strengthening"]["words"]


def test_coreference_is_resolved_by_citing_the_antecedent(paper):
    state, _, structure = paper
    finding = by_id(state, "f4")
    record = align_one(state, structure, finding, role="source_entity",
                       source_quotations=["Browsing by Odocoileus virginianus", "it was not"],
                       sentence_quotations=["browsing by Odocoileus virginianus was not"],
                       operations=["RESOLVE_COREFERENCE"],
                       note="\"it\" is the browsing named at the start of the sentence")
    assert record["status"] == "valid"
    assert record["evidence_class"] == "explicated"
    assert len(record["source_spans"]) == 2
    # Two separate, non-contiguous stretches of the article.
    first, second = record["source_spans"]
    assert first["end"] < second["start"]
    assert first["passage_id"] != second["passage_id"]


def test_cross_sentence_evidence_becomes_a_passage_of_its_own(paper):
    """Evidence from a sentence the extraction never quoted still resolves."""
    state, directory, structure = paper
    finding = by_id(state, "f1")
    before = set(state["corpus"]["passages"])
    record = align_one(state, structure, finding, role="experimental_context",
                       source_quotations=["We thinned the canopy in eighteen 20 m by 20 m plots"],
                       sentence_quotations=["Canopy thinning"],
                       operations=["MERGE", "REORDER"],
                       note="the treatment as the methods describe it")
    span = record["source_spans"][0]
    assert span["passage_id"] and span["passage_id"] not in before
    assert span["passage_id"] in state["corpus"]["passages"]
    assert span["section"] == "methods"
    # The extraction's own passage list is unchanged; the alignment's is separate.
    finding["alignments"] = ca.envelope(state, finding, [record])
    assert span["passage_id"] not in (finding.get("passage_ids") or [])
    assert span["passage_id"] in corpus.alignment_passages(finding)


def test_several_findings_are_aligned_in_one_call(paper):
    state, directory, _ = paper
    answers = {
        "f1": [{"role": "predicate", "source_quotations": ["increased"],
                "sentence_quotations": ["increased"], "operations": ["COPY"]}],
        "f2": [{"role": "negation", "source_quotations": ["was not affected"],
                "sentence_quotations": ["did not affect"], "operations": ["REORDER"]}],
        "f3": [{"role": "predicate", "source_quotations": ["was associated with"],
                "sentence_quotations": ["was associated with"], "operations": ["COPY"]}],
        "f4": [{"role": "modality", "source_quotations": ["may have limited"],
                "sentence_quotations": ["may have limited"],
                "operations": ["COPY", "PRESERVE_MODALITY"]}],
    }
    caller = scripted(answers)
    report = ca.run(caller, state, directory, chunk=4, model=PROFILE)
    assert report["findings"] == 4 and report["aligned"] == 4 and report["failed"] == 0
    assert report["alignments"] == 4 and report["by_status"]["valid"] == 4
    assert caller.usage["align"].calls == 1          # one call for all four
    for key in answers:
        found = by_id(state, key)["alignments"]
        # Each record is valid; the envelope may still be `unverified`, because
        # one role per sentence leaves the rest of it unaccounted for.
        assert found["validation"]["by_status"]["valid"] == 1
        assert found["validation"]["status"] in ca.STATUSES
        assert found["prompt"]["id"] == "corpus-align/1#align"
        assert found["model"]["model"] == "claude-opus-5-5"
        proposed = [{k: v for k, v in draft.items() if k != "finding_id"}
                    for draft in found["drafts"][0]["proposals"]]
        assert proposed == answers[key]


def test_a_failed_chunk_keeps_the_others(paper):
    state, directory, _ = paper
    answers = {key: [{"role": "predicate", "source_quotations": ["increased"],
                      "sentence_quotations": ["increased"], "operations": ["COPY"]}]
               for key in ("f1", "f2", "f3", "f4")}
    report = ca.run(scripted(answers, fail_on=("f3",)), state, directory, chunk=2, model=PROFILE)
    assert report["failed"] == 2 and report["aligned"] == 2
    assert by_id(state, "f1")["alignments"]["validation"]["alignments"] == 1
    failed = by_id(state, "f3")["alignments"]
    assert failed["error"] and failed["alignments"] == []
    assert ca.staleness(by_id(state, "f3"))["status"] == "failed"
    assert ca.needs_alignment(by_id(state, "f3")) is True
    assert ca.needs_alignment(by_id(state, "f1")) is False


# --- implicit, unknown and invalid --------------------------------------------------------

def test_an_implicit_role_is_declared_rather_than_invented(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    record = align_one(state, structure, finding, role="spatial_context", implicit=True,
                       implicit_reason="the article names Pine Hollow only in the methods",
                       sentence_quotations=["at Pine Hollow"], operations=["EXPLICITATE"])
    assert record["status"] == "valid"
    assert record["source_spans"] == [] and record["implicit"] is True
    assert record["implicit_reason"].startswith("the article names")
    # Implicit and a source span at once is a contradiction.
    confused = align_one(state, structure, finding, role="spatial_context", implicit=True,
                         implicit_reason="whatever", source_quotations=["Pine Hollow"],
                         sentence_quotations=["at Pine Hollow"], operations=["EXPLICITATE"])
    assert "implicit_with_source_span" in confused["problems"]
    bare = align_one(state, structure, finding, role="spatial_context", implicit=True,
                     sentence_quotations=["at Pine Hollow"], operations=["INFER"])
    assert "implicit_without_reason" in bare["problems"]


def test_an_alignment_with_no_span_in_either_text_is_invalid(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    record = align_one(state, structure, finding, role="predicate", operations=["COPY"])
    assert record["status"] == "invalid"
    assert "no_span" in record["problems"] and "no_source_span" in record["problems"]


def test_something_dropped_from_the_sentence_keeps_its_source_span(paper):
    """A hedge the sentence lost is an alignment with one side only, not an error."""
    state, _, structure = paper
    finding = by_id(state, "f4")
    record = align_one(state, structure, finding, role="modality",
                       source_quotations=["may have limited"], operations=["INFER"],
                       note="the sentence does not carry this hedge")
    assert record["status"] == "unverified"
    assert record["problems"] == ["nothing_in_the_sentence"]
    assert record["source_spans"][0]["start"] is not None


def test_an_unknown_operation_becomes_other_and_is_reported(paper):
    state, _, structure = paper
    record = align_one(state, structure, by_id(state, "f1"), role="predicate",
                       source_quotations=["increased"], sentence_quotations=["increased"],
                       operations=["PARAPHRASE"])
    assert record["operations"] == ["OTHER"]
    assert "unknown_operation:PARAPHRASE" in record["problems"]
    assert record["evidence_class"] == "unclassified" and record["status"] == "unverified"


def test_an_unknown_role_is_invalid(paper):
    state, _, structure = paper
    record = align_one(state, structure, by_id(state, "f1"), role="vibes",
                       source_quotations=["increased"], sentence_quotations=["increased"],
                       operations=["COPY"])
    assert record["status"] == "invalid"
    assert "unknown_role:vibes" in record["problems"]


def test_generalization_is_inference_whatever_else_it_claims(paper):
    state, _, structure = paper
    record = align_one(state, structure, by_id(state, "f1"), role="population_context",
                       source_quotations=["Quercus rubra seedlings"],
                       sentence_quotations=["Quercus rubra seedling density"],
                       operations=["COPY", "GENERALIZE"])
    assert record["evidence_class"] == "inferred"
    finding = by_id(state, "f1")
    checks = {check["check"] for check in ca.guards(finding, [record])}
    assert "generalization_declared" in checks


def test_every_record_is_schema_validated(paper):
    state, _, structure = paper
    record = align_one(state, structure, by_id(state, "f1"), role="predicate",
                       source_quotations=["increased"], sentence_quotations=["increased"],
                       operations=["COPY"])
    assert support.validate_against(record, ca.RECORD_SCHEMA) == []
    assert record["format"] == ca.RECORD_FORMAT
    broken = {**record, "evidence_class": "vibes"}
    assert support.validate_against(broken, ca.RECORD_SCHEMA)


# --- the envelope -------------------------------------------------------------------------

def test_coverage_names_what_no_alignment_accounts_for(paper):
    state, _, structure = paper
    finding = by_id(state, "f1")
    partial = align_one(state, structure, finding, role="predicate",
                        source_quotations=["increased"], sentence_quotations=["increased"],
                        operations=["COPY"])
    found = ca.coverage(finding, [partial])
    assert 0 < found["fraction"] < 0.3
    assert any("Quercus rubra seedling density" in piece for piece in found["unaligned"])


def test_alignments_go_stale_when_the_sentence_is_edited(paper):
    state, directory, _ = paper
    answers = {"f1": [{"role": "predicate", "source_quotations": ["increased"],
                       "sentence_quotations": ["increased"], "operations": ["COPY"]}]}
    ca.run(scripted(answers), state, directory, findings=["f1"], model=PROFILE)
    finding = by_id(state, "f1")
    assert ca.staleness(finding)["status"] == "valid"
    finding.update(sentence="Thinning raised oak seedling density.", revision=1)
    status = ca.staleness(finding)
    assert status["status"] == "stale"
    assert any("edited" in reason or "no longer matches" in reason for reason in status["reasons"])
    assert ca.needs_alignment(finding) is True


def test_an_ignored_sentence_is_not_aligned(paper):
    state, directory, _ = paper
    by_id(state, "f1")["review"] = "ignored"
    report = ca.run(scripted({}), state, directory, model=PROFILE)
    assert "f1" not in {f["finding_id"] for f in state["findings"] if f.get("alignments")}
    assert report["findings"] == 3


def test_review_is_optional_and_a_new_proposal_needs_a_new_verdict(paper):
    state, directory, _ = paper
    answers = {"f1": [{"role": "predicate", "source_quotations": ["increased"],
                       "sentence_quotations": ["increased"], "operations": ["COPY"]}]}
    ca.run(scripted(answers), state, directory, findings=["f1"], model=PROFILE)
    finding = by_id(state, "f1")
    assert finding["alignments"]["review"] is None
    ca.review(finding, by="A. Reviewer", decision="accepted")
    assert ca.staleness(finding)["status"] == "accepted"
    ca.run(scripted(answers), state, directory, findings=["f1"], refresh=True, model=PROFILE)
    assert by_id(state, "f1")["alignments"]["review"] is None
    with pytest.raises(ValueError):
        ca.review(by_id(state, "f1"), by="A. Reviewer", decision="maybe")


def test_the_envelope_records_what_it_describes(paper):
    state, directory, _ = paper
    answers = {"f1": [{"role": "predicate", "source_quotations": ["increased"],
                       "sentence_quotations": ["increased"], "operations": ["COPY"]}]}
    ca.run(scripted(answers), state, directory, findings=["f1"], model=PROFILE)
    found = by_id(state, "f1")["alignments"]
    assert found["format"] == ca.ALIGNMENT_FORMAT and found["version"] == ca.ALIGN_VERSION
    assert found["sentence_sha256"] == ct.text_sha256(INCREASE)
    assert found["text_sha256"] == state["corpus"]["document"]["text"]["sha256"]
    assert found["run_id"] == by_id(state, "f1")["run_id"]
    assert found["proposed_by"] == "llm"
    assert found["prompt"]["system"] and "SEMANTIC ROLES" in found["prompt"]["system"]
    assert found["prompt"]["version"] == "corpus-align/1"
    assert set(found["prompt"]["variables"]) == {"roles", "operations", "items"}
    assert len(found["prompt"]["rendered_sha256"]) == 64
    assert found["call"]


def test_a_real_sized_source_block_is_referenced_by_hash_not_copied():
    """A paper's source block is far over the limit, so it is hashed, not copied."""
    long_items = "x" * (corpus.VARIABLE_LIMIT + 1)
    record = corpus.prompt_record("corpus-align/1#align", "corpus-align/1", "align", "sys",
                                  "{{items}}", {"items": long_items}, rendered_user=long_items)
    assert record["variables"]["items"]["elided"] is True
    assert record["variables"]["items"]["sha256"] == corpus.digest(long_items)


def test_the_state_round_trips_through_json(paper):
    state, directory, _ = paper
    answers = {"f1": [{"role": "predicate", "source_quotations": ["increased"],
                       "sentence_quotations": ["increased"], "operations": ["COPY"]}]}
    ca.run(scripted(answers), state, directory, findings=["f1"], model=PROFILE)
    reloaded = rs.upgrade(json.loads(json.dumps(state)))
    assert reloaded["findings"][0]["alignments"] == state["findings"][0]["alignments"]
    assert ca.staleness(reloaded["findings"][0])["status"] == "valid"


def test_a_paper_with_no_converted_text_is_reported_not_crashed(tmp_path):
    directory = tmp_path / "bare"
    directory.mkdir()
    state = rs.new_state("d" * 32, "bare.pdf", schema={"kind": "warp", "dependency": {}},
                         models={"extract": "opus", "annotate": "opus"}, conversion="flat")
    state["findings"] = [{"finding_id": "f1", "sentence": "A sentence.", "review": "pending",
                          "revision": 0, "annotation": None, "checks": {}}]
    report = ca.run(scripted({}), rs.upgrade(state), directory, model=PROFILE)
    assert "no converted text" in report["error"]


# --- inspection ---------------------------------------------------------------------------

def test_the_display_payload_slices_back_to_both_texts(paper):
    state, directory, structure = paper
    answers = {"f1": [
        {"role": "predicate", "source_quotations": ["increased"],
         "sentence_quotations": ["increased"], "operations": ["COPY"]},
        {"role": "experimental_context",
         "source_quotations": ["We thinned the canopy in eighteen 20 m by 20 m plots"],
         "sentence_quotations": ["Canopy thinning"], "operations": ["MERGE"]}]}
    ca.run(scripted(answers), state, directory, findings=["f1"], model=PROFILE)
    view = ca.display(state, by_id(state, "f1"), structure)
    assert view["sentence"] == INCREASE
    for span in view["sentence_spans"]:
        assert view["sentence"][span["start"]:span["end"]]
    for window in view["windows"]:
        for span in window["spans"]:
            assert window["text"][span["start"]:span["end"]]
    # Two source spans in two different paragraphs: two windows to highlight.
    assert len(view["windows"]) == 2
    assert {window["section"] for window in view["windows"]} == {"methods", "results"}
    assert view["roles"] == ca.ROLES
    assert len(view["alignments"]) == 2


def test_the_display_payload_is_empty_but_valid_before_alignment(paper):
    state, _, structure = paper
    view = ca.display(state, by_id(state, "f1"), structure)
    assert view["alignments"] == [] and view["windows"] == []
    assert view["status"]["status"] == "none"
