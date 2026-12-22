"""Predicate-directed extraction and source checks. Synthetic articles, mocked model."""
from __future__ import annotations

import copy
import json

import pytest

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import warp_extract as wx
from apps.interstitial.engine import warp_prompts
from apps.interstitial.engine.extract_findings import section_depths, split_sections

ARTICLE = """# Restoring a coastal dune with native grasses

## Abstract

Planting Ammophila breviligulata increased dune height.

## Introduction

Earlier work found that grazing by Odocoileus virginianus reduced Ammophila cover (Smith et al., 2001).
The aim of this study was to restore native dune vegetation at Site 12.

## Methods

We planted Ammophila breviligulata culms at 0.5 m spacing across 4.2 ha of Site 12 in spring 2019, using a crew of six volunteers.
Planting and fencing cost USD 18,400 in total, including 220 person-hours of labour.
Under the provincial dune-condition standard (version 2), Site 12 was assessed as degraded in 2018.

## Results

Planting increased mean dune height by 0.4 m (95% CI 0.2 to 0.6) after two growing seasons.
Fencing did not change the cover of Cakile edentula.
Odocoileus virginianus browsed Ammophila breviligulata culms at unfenced plots.

## Discussion

Ammophila breviligulata tolerates burial of up to 1 m of sand per year.
Burial may stimulate tiller production, which probably explains the height gain.
Managers should fence new plantings where deer are present.
Dune height will likely continue to increase as plantings mature.

## References

Smith, J., et al. 2001. Deer and dunes. Journal of Coasts 3:1-10.
"""


# A reading the extraction schema accepts for the causal group these fixtures run under.
TRIPLE = {"subject": "planting", "predicate": "causes", "object": "dune height"}


def finding(sentence, kind, topics, span, section, attribution="authors_data", **extra):
    return {"finding_id": "x", "sentence": sentence, "kind": kind, "topics": topics,
            "attribution": attribution, "source_span": {"section": section, "text": span},
            "triple": dict(TRIPLE), **extra}


FINDINGS = [
    finding("Planting Ammophila breviligulata culms at 0.5 m spacing across 4.2 ha of Site 12 in "
            "spring 2019 used a crew of six volunteers.", "method_report", ["implementation"],
            "We planted Ammophila breviligulata culms at 0.5 m spacing across 4.2 ha of Site 12 in "
            "spring 2019, using a crew of six volunteers.", "methods"),
    finding("Planting and fencing at Site 12 cost USD 18,400 in total, including 220 person-hours "
            "of labour.", "method_report", ["cost"],
            "Planting and fencing cost USD 18,400 in total, including 220 person-hours of labour.",
            "methods"),
    finding("Under the provincial dune-condition standard (version 2), Site 12 was assessed as "
            "degraded in 2018.", "result", ["criteria"],
            "Under the provincial dune-condition standard (version 2), Site 12 was assessed as "
            "degraded in 2018.", "methods"),
    finding("Planting Ammophila breviligulata increased mean dune height at Site 12 by 0.4 m (95% "
            "CI 0.2 to 0.6) after two growing seasons.", "result", ["causal"],
            "Planting increased mean dune height by 0.4 m (95% CI 0.2 to 0.6) after two growing "
            "seasons.", "results"),
    finding("Fencing at Site 12 did not change the cover of Cakile edentula.", "null_result",
            ["causal"], "Fencing did not change the cover of Cakile edentula.", "results"),
    finding("Odocoileus virginianus browsed Ammophila breviligulata culms at unfenced plots of "
            "Site 12.", "result", ["interaction"],
            "Odocoileus virginianus browsed Ammophila breviligulata culms at unfenced plots.",
            "results"),
    finding("Ammophila breviligulata tolerates burial of up to 1 m of sand per year.",
            "general_claim", ["tolerance"],
            "Ammophila breviligulata tolerates burial of up to 1 m of sand per year.", "discussion"),
    finding("Burial stimulates tiller production in Ammophila breviligulata, which explains the "
            "height gain at Site 12.", "mechanism", ["causal"],
            "Burial may stimulate tiller production, which probably explains the height gain.",
            "discussion", hedging=[]),
    finding("Managers should fence new Ammophila breviligulata plantings where Odocoileus "
            "virginianus is present, because deer browse the culms.", "guidance",
            ["recommendation", "interaction"],
            "Managers should fence new plantings where deer are present.", "discussion"),
    finding("Dune height at Site 12 will likely continue to increase as Ammophila breviligulata "
            "plantings mature.", "prediction", ["causal"],
            "Dune height will likely continue to increase as plantings mature.", "discussion",
            hedging=["likely"]),
    finding("Grazing by Odocoileus virginianus reduced Ammophila breviligulata cover.", "result",
            ["interaction", "causal"],
            "Earlier work found that grazing by Odocoileus virginianus reduced Ammophila cover "
            "(Smith et al., 2001).", "introduction", attribution="cited",
            cited_source="Smith et al. 2001"),
    finding("The aim of the study was to restore native dune vegetation at Site 12.", "aim",
            ["other"], "The aim of this study was to restore native dune vegetation at Site 12.",
            "introduction"),
    finding("Planting Ammophila breviligulata certainly increased dune height.", "result",
            ["causal"], "Planting Ammophila breviligulata increased dune height.", "abstract"),
    finding("Burial invented a new quotation.", "result", ["causal"],
            "Burial was observed to double tiller density in every plot.", "results"),
]


def parsed():
    return split_sections(ARTICLE), section_depths(ARTICLE)


def mock(findings, seen=None):
    def handler(user):
        if seen is not None:
            seen.append(user)
        return {"findings": copy.deepcopy(findings)}
    return support.MockCaller({"extract": handler})


def run(*args, **kwargs):
    # Postprocessing fixtures deliberately include every type, independent of model filtering.
    return wx.run(*args, predicate_group="causal", **kwargs)


def test_prompt_file_parses_and_describes_atomic_extraction():
    prompts = warp_prompts.load()
    stage = prompts.stage("extract")
    assert prompts.version == "warp-mode/10" and stage.stage_version == "warp-mode/10#extract"
    for word in ("CausalStatement", "StatementSet", "predicate_qualifiers", "WARP", "CAMO"):
        assert word not in stage.system
    assert "Never compress or group parallel claims" in stage.system
    assert "Split lists of subjects, treatments, or drivers" in stage.system
    assert "Split compound predicates and contrasting clauses" in stage.system
    assert "Never bundle multiple treatments" in stage.user
    assert set(stage.schema["properties"]["findings"]["items"]["properties"]["kind"]["enum"]) == set(wx.KINDS)
    with pytest.raises(KeyError, match="no '## Stage: nope'"):
        prompts.stage("nope")


@pytest.mark.parametrize("group", ["causal", "interaction", "recommendation", "tolerance",
                                  "cost", "implementation", "criteria"])
def test_selected_sentence_type_reaches_model_and_provenance(warp_070_schema, group):
    sections, depths = parsed()
    seen = []
    result = wx.run(mock([], seen), ARTICLE, sections, depths, None, "D",
                    predicate_group=group, schema=warp_070_schema)
    assert f"Selected sentence type: {group}" in seen[0]
    assert warp_070_schema.class_description(warp_070_schema.group(group).statement_class) in seen[0]
    for predicate in warp_070_schema.group(group).predicates:
        assert predicate in seen[0]
    assert "{{" not in seen[0]
    assert result["findings"] == []
    assert result["extraction"]["predicate_group"] == group
    assert result["extraction"]["sentence_type"] in seen[0]


@pytest.mark.parametrize("group", ["causal", "interaction"])
def test_selected_sentence_type_reaches_model_on_default_release(warp_schema, group):
    sections, depths = parsed()
    seen = []
    result = wx.run(mock([], seen), ARTICLE, sections, depths, None, "D",
                    predicate_group=group, schema=warp_schema)
    assert f"Selected sentence type: {group}" in seen[0]
    assert result["extraction"]["predicate_group"] == group


def test_unknown_group_fails_before_calling_model(warp_schema):
    sections, depths = parsed()
    seen = []
    with pytest.raises(KeyError, match="No predicate group"):
        wx.run(mock([], seen), ARTICLE, sections, depths, None, "D",
               predicate_group="unknown", schema=warp_schema)
    assert not seen


def test_web_extraction_passes_selected_group_to_prompt(tmp_path, monkeypatch, warp_schema):
    from apps.interstitial.engine import pipeline
    seen = []
    monkeypatch.setattr(pipeline, "convert_pdf", lambda *args, **kwargs: ARTICLE)
    monkeypatch.setattr(pipeline, "make_caller", lambda *args: mock([], seen))
    monkeypatch.setattr(pipeline, "lookup_source", lambda *args: {"record": {}})
    result = pipeline.Pipeline().extract_warp(
        tmp_path, {"model": "fixture"}, lambda _: None,
        predicate_group="interaction", schema=warp_schema)
    assert "Selected sentence type: interaction" in seen[0]
    assert result["extraction"]["predicate_group"] == "interaction"


def test_every_category_reaches_review_with_its_quotation(warp_070_schema):
    sections, depths = parsed()
    result = run(mock(FINDINGS), ARTICLE, sections, depths, None, "Dune paper", schema=warp_070_schema)
    findings = result["findings"]
    topics = {t for f in findings for t in f["topics"]}
    assert {"causal", "interaction", "recommendation", "tolerance", "cost",
            "implementation", "criteria"} <= topics
    for f in findings[:12]:
        assert f["checks"]["span_status"] == "exact", f["sentence"]
        assert f["review"] == "pending" and f["revision"] == 0 and f["annotation"] is None
        assert f["original_sentence"] == f["sentence"]
    assert [f["finding_id"] for f in findings] == [f"f{i}" for i in range(1, len(FINDINGS) + 1)]
    coverage = result["extraction"]["coverage"]
    assert coverage["by_topic"]["implementation"] == 1
    assert result["extraction"]["prompt_version"] == "warp-mode/10#extract"


def test_methods_passages_are_kept_and_placed_in_methods(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "Dune paper",
                   scope=wx.DEFAULT_SECTIONS, schema=warp_070_schema)["findings"]
    work, cost, criteria = findings[0], findings[1], findings[2]
    for f in (work, cost, criteria):
        assert f["checks"]["section"] == "methods" and f["checks"]["excluded"] is None


def test_kind_is_separate_from_topics(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"]
    by_kind = {f["kind"]: f for f in findings}
    assert by_kind["null_result"]["topics"] == ["causal"]
    assert by_kind["prediction"]["topics"] == ["causal"]
    assert by_kind["mechanism"]["topics"] == ["causal"]
    mixed = next(f for f in findings if f["kind"] == "guidance")
    assert mixed["topics"] == ["recommendation", "interaction"]


def test_attribution_is_kept_and_flagged_not_dropped(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"]
    cited = next(f for f in findings if f["attribution"] == "cited")
    assert "attributed_to_cited_source" in cited["checks"]["flags"]
    disguised = copy.deepcopy(FINDINGS[10])
    disguised["attribution"] = "authors_data"
    flagged = run(mock([disguised]), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"][0]
    assert "quotation_cites_other_work" in flagged["checks"]["flags"]


def test_hedging_lost_or_added_is_flagged(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"]
    mechanism = next(f for f in findings if f["kind"] == "mechanism")
    assert "hedge_not_in_sentence:may" in mechanism["checks"]["flags"]
    assert "hedge_not_in_sentence:probably" in mechanism["checks"]["flags"]
    prediction = next(f for f in findings if f["kind"] == "prediction")
    assert not [flag for flag in prediction["checks"]["flags"] if flag.startswith("hedge")]
    certain = findings[12]
    assert "certainty_word_not_in_source:certainly" in certain["checks"]["flags"]


def test_fabricated_quotation_is_flagged_not_dropped(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"]
    invented = findings[13]
    assert invented["checks"]["span_status"] == "not_found"
    assert "source_span_not_in_article" in invented["checks"]["flags"]


def test_cli_scope_excludes_the_abstract_but_keeps_methods(warp_070_schema):
    sections, depths = parsed()
    result = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D",
                 scope=wx.DEFAULT_SECTIONS, schema=warp_070_schema)
    abstract = result["findings"][12]
    assert abstract["checks"]["excluded"] == "section_not_in_scope (abstract)"
    aim = result["findings"][11]
    assert aim["checks"]["section"] == "introduction" and aim["checks"]["excluded"] is None
    cited = result["findings"][10]
    assert cited["checks"]["excluded"] == "section_not_in_scope (introduction)"
    assert result["extraction"]["coverage"]["scope"] == list(wx.DEFAULT_SECTIONS)


def test_reviewer_selection_is_authoritative(warp_070_schema):
    sections, depths = parsed()
    discussion = next(i for i, (heading, _) in enumerate(sections) if heading == "Discussion")
    references = next(i for i, (heading, _) in enumerate(sections) if heading == "References")
    seen = []
    result = run(mock(FINDINGS[6:10], seen), ARTICLE, sections, depths, [discussion, references], "D",
                 schema=warp_070_schema)
    assert "Managers should fence" in seen[0] and "Planting increased mean" not in seen[0]
    assert "Deer and dunes" in seen[0]  # a checked reference list is sent
    sent = result["extraction"]["sections_synthesized"]
    assert [entry["heading"] for entry in sent] == ["Discussion", "References"]
    assert all(f["checks"]["excluded"] is None for f in result["findings"])


def test_near_duplicates_are_flagged_for_a_person():
    sections, depths = parsed()
    twin = copy.deepcopy(FINDINGS[4])
    twin["sentence"] = twin["sentence"].replace("did not change", "did not alter")
    findings = run(mock([FINDINGS[4], twin]), ARTICLE, sections, depths, None, "D")["findings"]
    assert findings[1]["checks"]["near_duplicate_of"] == "f1"
    assert findings[1]["checks"]["excluded"] is None


def test_postprocess_is_idempotent_and_free(warp_070_schema):
    sections, depths = parsed()
    findings = run(mock(FINDINGS), ARTICLE, sections, depths, None, "D", schema=warp_070_schema)["findings"]
    before = json.dumps(findings, sort_keys=True)
    wx.postprocess(findings, ARTICLE)
    assert json.dumps(findings, sort_keys=True) == before


def test_saved_findings_are_not_regenerated(tmp_path, warp_release):
    """The web app refuses a second extraction for a paper with sentences."""
    import io
    import re

    from apps.interstitial.engine import warp_pipeline
    from tests.interstitial.harness import create_app

    class Pipeline:
        def convert(self, directory, progress, conversion="flat"):
            return {"citation": "D", "converted_with": conversion, "source_document": None,
                    "sections": [{"index": 0, "heading": "Results", "section": "results",
                                  "inherited": False, "role": "body", "characters": 10,
                                  "words": 2, "depth": 1, "include": True}]}

    app = create_app(data_dir=tmp_path, pipeline=Pipeline(),
                     warp=warp_pipeline.WarpPipeline(warp_release))
    client = app.test_client()
    token = re.search('name="csrf-token" content="([^"]+)"', client.get("/").get_data(as_text=True))[1]
    state = client.post("/api/documents", headers={"X-CSRF-Token": token},
                        data={"pdf": (io.BytesIO(b"%PDF-1.4\n"), "a.pdf")}).get_json()
    app.extensions["review_executor"].shutdown(wait=True)
    store = app.extensions["review_store"]
    saved = store.read(state["id"])
    saved.update(extraction={"prompt_version": "warp-mode/1#extract"},
                 findings=[dict(FINDINGS[3], finding_id="f1", review="verified", revision=0,
                                annotation=None, checks={})])
    store.save(saved)
    response = client.post(f"/api/documents/{state['id']}/extract", headers={"X-CSRF-Token": token},
                           json={"version": saved["version"]})
    assert response.status_code == 409
    assert store.read(state["id"])["findings"][0]["review"] == "verified"


@pytest.mark.parametrize("group", ["causal", "cost", "criteria"])
def test_statement_shape_and_relationships_come_from_the_release(warp_070_schema, group):
    """The prompt lists what one statement holds, and the reading's relationship
    is held to the selected group's own list."""
    sections, depths = parsed()
    seen = []
    calls = []
    caller = mock([], seen)
    original = caller.call

    def recording(stage, system, user, schema, label=""):
        calls.append(schema)
        return original(stage, system, user, schema, label)

    caller.call = recording
    result = wx.run(caller, ARTICLE, sections, depths, None, "D", predicate_group=group,
                    schema=warp_070_schema)
    definition = warp_070_schema.group(group)
    assert "One statement of this group has:" in seen[0]
    for view in warp_070_schema.authoring_slots(definition.statement_class):
        if view.required:
            assert f"- {view.name}:" in seen[0]
    triple = calls[0]["properties"]["findings"]["items"]["properties"]["triple"]
    assert triple["properties"]["predicate"]["enum"] == list(definition.predicates)
    assert result["extraction"]["coverage"]["shape_flagged"] == 0


def test_sentences_holding_several_statements_are_flagged_not_split():
    sections, depths = parsed()
    listed = finding("Planting Ammophila breviligulata increased dune height and cover.", "result",
                     ["causal"], "Planting increased mean dune height by 0.4 m (95% CI 0.2 to 0.6) "
                     "after two growing seasons.", "results",
                     triple={"subject": "planting", "predicate": "causes",
                             "object": "dune height, cover and tillers"})
    reasoned = finding("The height gain indicated that burial stimulates tiller production.",
                       "mechanism", ["causal"], "Burial may stimulate tiller production, which "
                       "probably explains the height gain.", "discussion")
    missing = {key: value for key, value in reasoned.items() if key != "triple"}
    stray = dict(listed, triple=dict(TRIPLE, predicate="eats"))
    result = wx.run(support.MockCaller({"extract": lambda _: {"findings": [listed, reasoned]}}),
                    ARTICLE, sections, depths, None, "D", predicate_group="causal")
    first, second = result["findings"]
    assert "object_lists_several" in first["checks"]["flags"]
    assert "subject_lists_several" not in first["checks"]["flags"]
    assert "reasoning_phrase:indicated that" in second["checks"]["flags"]
    assert first["sentence"] == listed["sentence"]  # flagged, never rewritten
    assert result["extraction"]["coverage"]["shape_flagged"] == 2
    others = [missing, stray]
    wx.postprocess(others, ARTICLE, allowed_predicates=["causes"])
    assert "triple_missing" in others[0]["checks"]["flags"]
    assert "predicate_not_in_group:eats" in others[1]["checks"]["flags"]


def test_a_copied_section_marker_is_read_as_its_section():
    sections, depths = parsed()
    marked = copy.deepcopy(FINDINGS[3])
    marked["source_span"]["section"] = "[SECTION: results | heading: Results]"
    result = run(mock([marked]), ARTICLE, sections, depths, None, "D")
    checks = result["findings"][0]["checks"]
    assert checks["section_cited"] == "results"
    assert not [flag for flag in checks["flags"] if flag.startswith("section_from_span")]
