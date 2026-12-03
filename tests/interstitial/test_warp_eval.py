"""Step 13: evaluation tooling mechanics (mocked; never a result)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.interstitial.engine import warp_pipeline
from apps.interstitial.engine.research import warp_eval
from tests.interstitial import warp_fixtures as fx
from tests.interstitial import warp_mock


def make_run(root: Path) -> Path:
    run = root / "run"
    (run / "papers").mkdir(parents=True)
    (run / "run.json").write_text("{}", encoding="utf-8")
    fits, findings = [], []
    for index, (sentence, kind) in enumerate([(fx.NULL, "null_result"), (fx.CAUSAL, "causal"),
                                              ("Broken one.", "causal")], 1):
        fid = f"f{index}"
        fits.append({"finding_id": fid, "sentence": sentence, "kind": kind,
                     "fit": "error" if index == 3 else "lossy",
                     "camo_record": None if index == 3 else {"nodes": [], "edges": []},
                     "residue": [{"text": "x", "placed_in": "dropped", "label": "y"}],
                     "checks": {"linkml_valid": True}})
        findings.append({"finding_id": fid, "source_span": {"section": "results", "text": sentence}})
    (run / "papers" / "p1.fits.json").write_text(json.dumps({"metadata": {
        "prompt_version": "schema-test/4", "camo_schema_version": "0.10.0", "model": {"model": "m"}},
        "fits": fits}), encoding="utf-8")
    (run / "papers" / "p1.findings.json").write_text(json.dumps({"findings": findings}), encoding="utf-8")
    return run


def test_track_a_freeze_fit_compare(tmp_path, warp_release):
    run = make_run(tmp_path)
    frozen = warp_eval.freeze(run, n=5, seed=1)
    assert [i["finding_id"] for i in frozen["items"]] == ["f1", "f2"]  # the failed CAMO fit is not frozen
    assert frozen["camo_side"][0]["camo_schema_version"] == "0.10.0"
    path = tmp_path / "eval" / "frozen.json"
    warp_eval.write_json(path, frozen)
    pipeline = warp_pipeline.WarpPipeline(warp_release)
    profile = {"backend": "mock", "model": "mock-model"}
    result = warp_eval.fit(path, pipeline, profile, warp_mock.caller(), warp_mock.Gateway())
    assert result["mock"] is True and result["versions"]["warp_commit"].startswith("130d694")
    report = warp_eval.compare(path)
    assert report["summary"]["findings"] == 2 and report["mock"] is True
    assert report["summary"]["camo"]["dropped_items"] == 2
    assert set(report["summary"]["warp_by_group"]) == {"causal"}
    assert report["warp_side"]["prompt"] == "warp-mode/3"


def test_track_b_report_refuses_mixed_versions(tmp_path):
    for name, version in (("a", "warp-mode/1#extract"), ("b", "warp-mode/2#extract")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "state.json").write_text(json.dumps({"extraction": {
            "prompt_version": version, "code_version": "warp-extract/1", "model": {"model": "m"}},
            "findings": [{"kind": "result", "topics": ["cost_or_effort"], "checks": {"flags": ["hedge_not_in_sentence:may"]}}]}),
            encoding="utf-8")
    with pytest.raises(ValueError, match="not pooled"):
        warp_eval.extract_report(tmp_path)
    (tmp_path / "b" / "state.json").unlink()
    (tmp_path / "b").rmdir()
    report = warp_eval.extract_report(tmp_path)
    assert report["by_topic"] == {"cost_or_effort": 1} and report["flags"] == {"hedge_not_in_sentence": 1}


def test_sample_papers_is_seeded(tmp_path):
    for index in range(6):
        (tmp_path / f"p{index}.pdf").write_bytes(b"%PDF-1.4 " + bytes([index]))
    one = warp_eval.sample_papers(tmp_path, 3, seed=7)
    two = warp_eval.sample_papers(tmp_path, 3, seed=7)
    assert one == two and len(one["papers"]) == 3 and one["corpus_size"] == 6
