"""Step 12: migrating saved CAMO work to WARP. Offline; originals untouched."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from apps.interstitial.engine import review_state, warp_pipeline
from apps.interstitial.engine.research import migrate_camo as mc
from tests.interstitial import warp_fixtures as fx

NODES = [
    {"id": "node_0", "name": "fencing", "entity_type": "management_intervention", "entity_term": "fencing",
     "source_spans": [{"text": "x"}], "annotator": "orcid:0000-0000-0000-0000"},
    {"id": "node_1", "name": "cover of Cakile edentula", "entity_type": "taxon", "entity_term": "Cakile edentula",
     "measured_attribute": "cover", "state_or_change_qualifier": "unchanged"},
    {"id": "node_2", "name": "browsing", "entity_type": "environmental_process", "entity_term": "browsing"}]
EDGE = {"id": "edge_0", "subject": "node_0", "predicate": "causes", "object": "node_1", "negated": True,
        "causal_language": "no_relationship", "scope": "assertional", "ecosystem_context": "coastal_saltmarshes_and_reedbeds",
        "direction": {"status": "asserted", "evidence_for_direction": "experimental"},
        "strength": {"status": "explicitly_asserted", "significance": "not_significant", "p_value": 0.4},
        "context_dependence": {"status": "explicitly_asserted", "geographic_scope": "Site 12"},
        "mediation": {"status": "implicitly_assumed", "mediator_node_ids": ["node_2"]},
        "comparator": [{"status": "explicitly_asserted", "comparator_type": "untreated_control",
                        "comparator_node_id": "node_2"}],
        "temporal_extent": {"time_since_intervention_months": 24, "observation_seasons": ["May-October", "summer"]},
        "evidential_basis": {"evidence_types": ["randomized_experiment"]}, "certainty_grade": "moderate",
        "fcm_weight": 0.2, "annotation_notes": "check", "original_sentence": "x", "mystery_field": 7}


def legacy_state(camo_version="0.10.0", edge=None):
    return {"id": "d" * 32, "filename": "dune.pdf", "created": "2026-11-02T10:00:00+00:00",
            "updated": "2026-11-03T10:00:00+00:00", "version": 9, "busy": False, "error": None,
            "message": "done", "citation": "Dune paper",
            "camo": {"version": camo_version, "revision": "abc", "snapshot": "C:/gone"},
            "models": {"extract": "x", "annotate": "x"},
            "source_document": {"record": {"title": "Dune paper", "authors": ["A. Author"], "year": 2019}},
            "findings": [
                {"finding_id": "f1", "sentence": fx.NULL, "original_sentence": "Fencing had no effect.",
                 "source_span": {"section": "results", "text": fx.NULL}, "kind": "null_result",
                 "review": "verified", "revision": 2, "checks": {"span_status": "exact"},
                 "annotation": {"revision": 2, "model": {"model": "gemma"}, "created": "2026-11-03T09:00:00+00:00",
                                "result": {"fit": "lossy", "camo_record": {"nodes": copy.deepcopy(NODES),
                                                                           "edges": [copy.deepcopy(edge or EDGE)]},
                                           "grounding": {"version": "camo-ts4nfdi/1", "selected_terms": []},
                                           "residue": [{"text": "x", "placed_in": "dropped", "label": "y"}]}}},
                {"finding_id": "f2", "sentence": "Pending sentence.", "original_sentence": "Pending sentence.",
                 "source_span": {"section": "results", "text": "Pending sentence."}, "kind": "result",
                 "review": "pending", "revision": 0, "checks": {}, "annotation": None},
                {"finding_id": "f3", "sentence": "Broken record.", "original_sentence": "Broken record.",
                 "source_span": {"section": "results", "text": "Broken record."}, "kind": "result",
                 "review": "verified", "revision": 0, "checks": {},
                 "annotation": {"revision": 0, "model": {"model": "gemma"}, "created": "t",
                                "result": {"camo_record": {"nodes": "not a list", "edges": [{"subject": 1}]}}}}]}


def write_paper(directory: Path, state) -> Path:
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    (directory / "article.pdf").write_bytes(b"%PDF-1.4 fixture")
    return directory


@pytest.fixture(scope="module")
def pipeline(warp_release):
    return warp_pipeline.WarpPipeline(warp_release)


def digest_tree(path: Path) -> dict[str, str]:
    return {str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()}


def test_mapping_follows_warps_table_and_accounts_for_every_field(warp_schema):
    mapped = mc.map_record(warp_schema, {"nodes": NODES, "edges": [EDGE]}, "f1")
    statement = mapped["records"]["causal_statements"][0]
    assert statement["subject"] == "node:h1" and statement["object"] == "node:h2"
    assert statement["predicate_qualifiers"]["causal_direction"] == EDGE["direction"]
    assert statement["predicate_qualifiers"]["effect_strength"] == EDGE["strength"]
    assert statement["context"] == EDGE["context_dependence"]
    assert statement["camo_edge_id"] == "edge_0"
    assert statement["predicate_qualifiers"]["mediation"]["mediator_node_ids"] == ["node:h3"]
    assert statement["comparator"][0]["comparator_node_id"] == "node:h3"
    assert statement["temporal_extent"]["observation_seasons"] == ["summer"]
    fates = {a["field"].split(".", 1)[1]: a["fate"] for a in mapped["accounting"] if a["field"].startswith("edges")}
    assert fates["evidential_basis"] == fates["certainty_grade"] == fates["fcm_weight"] == "preserved"
    assert fates["mystery_field"] == "unresolved"
    assert fates["original_sentence"] == "mapped" and fates["direction"] == "mapped"
    counted = {a["field"] for a in mapped["accounting"]}
    expected = {f"edges[edge_0].{k}" for k in EDGE} | {f"nodes[{n['id']}].{k}" for n in NODES for k in n}
    assert expected <= counted  # every source field is accounted for
    seasons = [a for a in mapped["accounting"] if a["field"].endswith("observation_seasons")]
    assert seasons[0]["value"] == ["May-October"] and "never guessed" in seasons[0]["why"]
    assert mapped["node_map"] == {"node_0": "node:h1", "node_1": "node:h2", "node_2": "node:h3"}


def test_older_camo_renames_only_what_is_documented(warp_schema):
    edge = {k: v for k, v in EDGE.items() if k not in ("scope", "causal_language")}
    edge.update(claim_strength="no_relationship", token_or_type="type")
    mapped = mc.map_record(warp_schema, {"nodes": NODES, "edges": [edge]}, "f1")
    statement = mapped["records"]["causal_statements"][0]
    assert statement["causal_language"] == "no_relationship" and statement["scope"] == "prototypical"
    assert any("WARP's default; check it" in r for r in mapped["review"])


def test_preview_writes_nothing_and_apply_preserves_originals(pipeline, tmp_path):
    source = write_paper(tmp_path / "web_data" / ("d" * 32), legacy_state())
    before = digest_tree(source)
    reports = mc.apply(pipeline, [source], tmp_path / "out", write=False, validate=False)
    assert not (tmp_path / "out").exists() and reports[0]["counts"]["migrated"] == 1
    reports = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=False)
    assert digest_tree(source) == before  # byte-preserved
    destination = Path(reports[0]["destination"])
    assert destination.parent == tmp_path / "out" and destination.name != source.name
    state = json.loads((destination / "state.json").read_text(encoding="utf-8"))
    assert state["format"] == review_state.STATE_FORMAT and state["migration"]["camo_version"] == "0.10.0"
    assert (destination / "article.pdf").read_bytes() == b"%PDF-1.4 fixture"
    report = yaml.safe_load((destination / "migration_report.yaml").read_text(encoding="utf-8"))
    assert report["counts"] == {"migrated": 1, "no CAMO annotation to migrate": 1, "failed": 1,
                                **{k: v for k, v in report["counts"].items() if k.startswith("fields_")}}
    assert next(f for f in report["findings"] if f["finding_id"] == "f3")["error"]


def test_review_history_is_kept_apart_and_nothing_is_auto_accepted(pipeline, tmp_path):
    source = write_paper(tmp_path / "web" / ("d" * 32), legacy_state())
    report = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=False)[0]
    state = json.loads((Path(report["destination"]) / "state.json").read_text(encoding="utf-8"))
    f1 = state["findings"][0]
    assert (f1["sentence"], f1["original_sentence"], f1["review"], f1["revision"]) == \
        (fx.NULL, "Fencing had no effect.", "verified", 2)
    envelope = f1["annotation"]
    assert envelope["origin"] == "migration" and envelope["review"] is None
    legacy = envelope["drafts"][0]["draft"]["migrated_from_camo"]
    assert legacy["legacy"]["model"] == {"model": "gemma"} and legacy["legacy"]["created"].startswith("2026-11-03")
    assert legacy["legacy"]["result"]["grounding"]["version"] == "camo-ts4nfdi/1"  # lookup history
    statement = envelope["fragment"]["records"]["causal_statements"][0]
    assert statement["original_text"] == fx.NULL and statement["camo_edge_id"] == "edge_0"
    assert "migrated from CAMO: review the converted structure" in envelope["validation"]["open_items"]
    profile = yaml.safe_load(fx.MODELS_YAML)["models"]["fixture"]
    context = pipeline.context(state, profile)
    status = review_state.freshness(state, f1, context)
    assert status["status"] in ("needs_review", "invalid") and not review_state.needs_fit(state, f1, context)
    assert state["findings"][1]["annotation"] is None and state["findings"][1]["review"] == "pending"


def test_reruns_are_repeatable(pipeline, tmp_path):
    source = write_paper(tmp_path / "web" / ("d" * 32), legacy_state())
    first = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=False)[0]
    written = digest_tree(Path(first["destination"]))
    second = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=False)[0]
    assert second["rerun"].startswith("unchanged source")
    assert digest_tree(Path(first["destination"])) == written


def test_downloads_and_schema_test_runs(pipeline, tmp_path):
    graph = {"graph_id": "g", "nodes": [{**n, "id": f"causal_mosaic:{n['id']}"} for n in NODES[:2]],
             "edges": [{**{k: v for k, v in EDGE.items() if k not in ("mediation", "comparator")},
                        "subject": "causal_mosaic:node_0", "object": "causal_mosaic:node_1"}]}
    review = {"format": "interstitial-camo-review/1", "article": "dune.pdf", "citation": "Dune",
              "camo": {"version": "0.10.0"}, "annotations": [
                  {"finding_id": "f1", "sentence": fx.NULL, "original_sentence": fx.NULL,
                   "source_span": {"section": "results", "text": fx.NULL}, "graph": graph,
                   "model": {"model": "gemma"}}]}
    graphs = {"format": "interstitial-camo-graphs/1", "article": "dune.pdf", "camo": {"version": "0.10.0"},
              "graphs": [{"finding_id": "f1", "sentence": fx.NULL, "graph": graph}]}
    (tmp_path / "r.camo.yaml").write_text(yaml.safe_dump(review), encoding="utf-8")
    (tmp_path / "g.camo.schema.yaml").write_text(yaml.safe_dump(graphs), encoding="utf-8")
    run = tmp_path / "run"
    (run / "papers").mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"config": {}}), encoding="utf-8")
    (run / "papers" / "p1.fits.json").write_text(json.dumps({"citation": "P1", "metadata": {
        "camo_schema_version": "0.9.0"}, "fits": [{"finding_id": "f1", "sentence": fx.NULL, "kind": "null_result",
                                                  "camo_record": {"nodes": NODES[:2], "edges": [
                                                      {**EDGE, "mediation": None, "comparator": []}]}}]}),
        encoding="utf-8")
    (run / "papers" / "p1.findings.json").write_text(json.dumps({"findings": [
        {"finding_id": "f1", "source_span": {"section": "results", "text": fx.NULL}, "checks": {}}]}),
        encoding="utf-8")
    for path, kind in ((tmp_path / "r.camo.yaml", "camo_review"), (tmp_path / "g.camo.schema.yaml", "camo_graphs"),
                       (run, "schema_test_run")):
        assert mc.detect(path) == kind
    reports = mc.apply(pipeline, [tmp_path / "r.camo.yaml", tmp_path / "g.camo.schema.yaml", run],
                       tmp_path / "out", write=True, validate=False)
    assert [r["counts"].get("migrated") for r in reports] == [1, 1, 1]
    run_report = reports[2]
    assert run_report["camo_version"] == "0.9.0" and "only documented renames" in run_report["version_note"]
    run_state = json.loads((Path(run_report["destination"]) / "state.json").read_text(encoding="utf-8"))
    assert run_state["findings"][0]["review"] == "pending"  # schema-test findings were never reviewed
    edge_map = reports[0]["findings"][0]["edge_map"]
    assert edge_map == {"edge_0": "@s1"}


def test_full_validation_and_paper_closure(pipeline, tmp_path):
    state = legacy_state()
    state["findings"] = state["findings"][:1]
    source = write_paper(tmp_path / "web" / ("d" * 32), state)
    report = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=True)[0]
    closure = report["paper_closure"]
    assert "error" not in closure and closure["excluded"] == [], closure
    migrated = json.loads((Path(report["destination"]) / "state.json").read_text(encoding="utf-8"))
    layers = {layer["check"]: layer for layer in migrated["findings"][0]["annotation"]["validation"]["layers"]}
    assert layers["check_refs"]["ok"] is True  # every reference resolves


def test_targeted_refit_keeps_the_migrated_annotation_as_history(pipeline, tmp_path):
    state = legacy_state()
    state["findings"] = state["findings"][:1]
    source = write_paper(tmp_path / "web" / ("d" * 32), state)
    report = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=False)[0]
    destination = Path(report["destination"])
    profile = {"backend": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "fixture-model"}
    done = mc.refit(pipeline, destination, ["f1"], profile, fx.mock_caller(), fx.FakeGateway())
    assert done == {"f1": "refitted"}
    envelope = json.loads((destination / "state.json").read_text(encoding="utf-8"))["findings"][0]["annotation"]
    assert envelope.get("origin") != "migration"
    assert "migrated_from_camo" in envelope["drafts"][0]["draft"]  # the migrated version is history


def test_invalid_legacy_values_are_reported_not_hidden(pipeline, tmp_path):
    edge = dict(EDGE, ecosystem_context="not_an_ecosystem")
    state = legacy_state(edge=edge)
    state["findings"] = state["findings"][:1]
    source = write_paper(tmp_path / "web" / ("d" * 32), state)
    report = mc.apply(pipeline, [source], tmp_path / "out", write=True, validate=True)[0]
    assert report["findings"][0]["valid"] is False
    assert report["paper_closure"]["error"] == "no annotation is ready to assemble"
    assert report["paper_closure"]["skipped"][0]["status"] == "invalid"
