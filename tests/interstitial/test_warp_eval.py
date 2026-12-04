"""Step 13: evaluation tooling mechanics (track B; never a result)."""
from __future__ import annotations

import json

import pytest

from apps.interstitial.engine.research import warp_eval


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
