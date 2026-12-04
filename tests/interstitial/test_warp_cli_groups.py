"""Reject invalid reviewer routing choices before invoking a model."""
from types import SimpleNamespace

import pytest

from apps.interstitial.engine.research import warp_cli


@pytest.mark.parametrize("choice", ["f1", "missing=causal", "f1=unknown"])
def test_invalid_groups_fail_before_model_calls(monkeypatch, choice):
    monkeypatch.setattr(warp_cli, "read_state", lambda _: {"findings": [{"finding_id": "f1"}]})
    monkeypatch.setattr(warp_cli, "load_profile", lambda _: {})
    pipeline = SimpleNamespace(schema=SimpleNamespace(groups=[SimpleNamespace(name="causal")]))
    args = SimpleNamespace(paper="unused", groups=[choice])
    with pytest.raises(ValueError):
        warp_cli.cmd_fit(args, pipeline)


def test_cli_selects_group_during_extraction_only():
    with pytest.raises(SystemExit):
        warp_cli.parse_args(["extract", "paper.pdf", "--out", "papers"])
    args = warp_cli.parse_args(["extract", "paper.pdf", "--out", "papers", "--predicate-group", "cost"])
    assert args.predicate_group == "cost"
    with pytest.raises(SystemExit):
        warp_cli.parse_args(["fit", "papers/id", "--groups", "f1=causal"])


def test_structured_edit_cannot_switch_the_papers_group(warp_release):
    from apps.interstitial.engine import warp_pipeline
    pipeline = warp_pipeline.WarpPipeline(warp_release)
    finding = {"annotation": {"fragment": {"records": {"causal_statements": []}}}}
    with pytest.raises(ValueError, match="fixed to causal"):
        pipeline.correct({"predicate_group": "causal"}, finding, by="reviewer",
                         records={"recommendation_statements": [{"id": "@s1"}]})
