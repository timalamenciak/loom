"""Step 3: storage format, annotation envelope and the one freshness rule."""
from __future__ import annotations

import copy
import json

import pytest

from apps.interstitial.engine import review_state as rs
from tests.interstitial.harness import Store

DEPENDENCY = {"commit": "130d694d9247c6bc7679411303f5933f1572160c", "files_sha256": "abc"}
PROFILE = {"backend": "anthropic", "model": "claude-opus-5-5", "effort": "high", "label": "Opus"}


def context(**overrides):
    values = dict(kind="warp", dependency=dict(DEPENDENCY), prompt_version="warp-fit/1",
                  digest_version="warp-digest/1", grounding_version="warp-grounding/1",
                  fit_version="warp-fit-code/1", renderer_rule="warp-rosetta/2",
                  model=dict(PROFILE))
    values.update(overrides)
    return rs.AnnotationContext(**values)


def paper():
    state = rs.new_state("a" * 32, "paper.pdf", schema={"kind": "warp", "dependency": DEPENDENCY},
                         models={"extract": "opus", "annotate": "opus"}, conversion="flat")
    state["busy"] = False
    state["source_document"] = {"record": {"doi": "10.1/x", "title": "A paper", "year": 2005,
                                           "authors": ["A. Author"]},
                                "crossref": {"retrievals": [{"url": "https://example.invalid"}]}}
    state["findings"] = [
        {"finding_id": f"f{i}", "sentence": f"Sentence {i}.", "original_sentence": f"Sentence {i}.",
         "source_span": {"section": "results", "text": f"Source {i}."}, "kind": "causal",
         "revision": 0, "review": "verified", "annotation": None, "checks": {}}
        for i in (1, 2)]
    # Findings are assigned after new_state, so upgrade them too: a paper read
    # back from disk is always upgraded, and a fixture that is not would differ
    # from it by whatever defaults upgrade fills in.
    return rs.upgrade(state)


def annotate(state, finding, ctx, fragment=None, valid=True, grounding="complete"):
    envelope = rs.new_envelope(state, finding, ctx, fragment=fragment or {"statements": [{"id": "@s1"}]},
                               draft={"raw": "model output"})
    rs.record_result(envelope, "validation", {"valid": valid, "errors": [] if valid else ["bad"]})
    rs.record_result(envelope, "grounding", {"status": grounding})
    rs.record_result(envelope, "rendering", {"rule": ctx.renderer_rule, "text": "..."})
    finding["annotation"] = envelope
    return envelope


def status(state, finding, ctx):
    return rs.freshness(state, finding, ctx)


def test_new_state_upgrade_is_idempotent():
    state = paper()
    once = json.dumps(rs.upgrade(copy.deepcopy(state)), sort_keys=True)
    twice = json.dumps(rs.upgrade(rs.upgrade(copy.deepcopy(state))), sort_keys=True)
    assert once == twice
    assert state["format"] == rs.STATE_FORMAT and state["assembly"] is None
    ctx = context()
    annotate(state, state["findings"][0], ctx)
    again = rs.upgrade(copy.deepcopy(state))
    assert again["findings"][0]["annotation"] == state["findings"][0]["annotation"]


def test_unknown_state_format_is_refused():
    with pytest.raises(ValueError, match="Unknown review state format"):
        rs.upgrade({"format": "interstitial-review-state/9"})


def test_status_progression_none_unvalidated_current_accepted():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    assert status(state, finding, ctx)["status"] == "none"
    envelope = rs.new_envelope(state, finding, ctx, fragment={"statements": []})
    finding["annotation"] = envelope
    assert status(state, finding, ctx)["status"] == "unvalidated"
    rs.record_result(envelope, "validation", {"valid": True})
    result = status(state, finding, ctx)
    assert result["status"] == "current" and not result["exportable"]
    rs.accept(envelope, by="reviewer")
    result = status(state, finding, ctx)
    assert result["status"] == "accepted" and result["exportable"]


def test_invalid_failed_and_needs_review_are_distinct():
    state, ctx = paper(), context()
    one, two = state["findings"]
    annotate(state, one, ctx, valid=False)
    assert status(state, one, ctx)["status"] == "invalid"
    annotate(state, two, ctx, grounding="needs_review")
    assert status(state, two, ctx)["status"] == "needs_review"
    rs.record_result(two["annotation"], "validation", {"valid": None})
    assert status(state, two, ctx)["reasons"] == ["validation could not run"]
    one["annotation"] = rs.new_envelope(state, one, ctx, error="model timed out")
    assert status(state, one, ctx)["status"] == "failed"
    assert status(state, two, ctx)["status"] == "invalid"  # a failure elsewhere changes nothing


def test_sentence_edit_makes_stale():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    annotate(state, finding, ctx)
    rs.accept(finding["annotation"], by="reviewer")
    finding.update(sentence="Edited.", revision=1)
    result = status(state, finding, ctx)
    assert result["status"] == "stale" and not result["exportable"]
    assert "the sentence was edited after this annotation" in result["reasons"]


def test_unverified_sentence_is_never_exportable():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    annotate(state, finding, ctx)
    rs.accept(finding["annotation"], by="reviewer")
    finding["review"] = "ignored"
    assert status(state, finding, ctx)["status"] == "stale"


@pytest.mark.parametrize("change, reason", [
    (lambda s, c: s["source_document"]["record"].update(title="Corrected title"),
     "the source document's bibliographic record changed"),
    (lambda s, c: c.model.update(model="claude-sonnet-5-5"), "the annotation model or its settings changed"),
    (lambda s, c: c.model.update(effort="low"), "the annotation model or its settings changed"),
    (lambda s, c: c.dependency.update(commit="f" * 40), "the WARP release changed"),
    (lambda s, c: setattr(c, "prompt_version", "warp-fit/2"),
     "a prompt, digest, grounding or fit version changed"),
    (lambda s, c: setattr(c, "grounding_version", "warp-grounding/2"),
     "a prompt, digest, grounding or fit version changed"),
    (lambda s, c: c.choices.update(f1={"groups": ["cost"]}), "the group or template choice changed"),
])
def test_inputs_that_stale_a_fit(change, reason):
    state, ctx = paper(), context()
    finding = state["findings"][0]
    annotate(state, finding, ctx)
    later = copy.deepcopy(ctx)
    change(state, later)
    result = status(state, finding, later)
    assert result["status"] == "stale" and reason in result["reasons"]
    assert rs.needs_fit(state, finding, later)


@pytest.mark.parametrize("change", [
    lambda s, c: s["source_document"]["crossref"]["retrievals"].append({"url": "again"}),
    lambda s, c: c.model.update(label="Renamed in the dropdown", timeout=9000),
    lambda s, c: s["source_document"]["record"].update(study_temporal_note="not bibliographic"),
])
def test_inputs_that_do_not(change):
    state, ctx = paper(), context()
    finding = state["findings"][0]
    annotate(state, finding, ctx)
    later = copy.deepcopy(ctx)
    change(state, later)
    assert status(state, finding, later)["status"] == "current"
    assert not rs.needs_fit(state, finding, later)


def test_renderer_change_only_stales_the_rendering():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    annotate(state, finding, ctx)
    result = status(state, finding, context(renderer_rule="warp-rosetta/3"))
    assert result["status"] == "current" and result["rendering_stale"]
    assert not rs.needs_fit(state, finding, context(renderer_rule="warp-rosetta/3"))


def test_manual_edit_voids_validation_and_acceptance_without_refit():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    envelope = annotate(state, finding, ctx)
    rs.accept(envelope, by="reviewer")
    rs.apply_manual_edit(envelope, {"statements": [{"id": "@s1", "scope": "contingent"}]},
                         by="reviewer", note="scope")
    result = status(state, finding, ctx)
    assert result["status"] == "unvalidated" and result["rendering_stale"]
    assert not rs.needs_fit(state, finding, ctx)
    rs.record_result(envelope, "validation", {"valid": True})
    result = status(state, finding, ctx)
    assert result["status"] == "current"
    assert "an earlier acceptance no longer applies: the annotation changed" in result["reasons"]
    assert envelope["manual_edits"][0]["before"] == {"statements": [{"id": "@s1"}]}


def test_refit_keeps_drafts_and_superseded_edits():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    first = annotate(state, finding, ctx)
    rs.apply_manual_edit(first, {"statements": []}, by="reviewer")
    finding.update(sentence="Edited.", revision=1)
    second = rs.new_envelope(state, finding, ctx, fragment={"statements": [{"id": "@s1"}]},
                             draft={"raw": "second"}, previous=first)
    assert [d["draft"]["raw"] for d in second["drafts"]] == ["model output", "second"]
    assert second["superseded_manual_edits"] == first["manual_edits"]


def test_rejection_is_review_not_acceptance():
    state, ctx = paper(), context()
    finding = state["findings"][0]
    envelope = annotate(state, finding, ctx)
    rs.accept(envelope, by="reviewer", decision="rejected")
    result = status(state, finding, ctx)
    assert result["status"] == "needs_review" and not result["exportable"]


def test_with_freshness_is_a_copy_and_never_saved(tmp_path):
    state, ctx = paper(), context()
    annotate(state, state["findings"][0], ctx)
    shown = rs.with_freshness(state, ctx)
    assert shown["findings"][0]["freshness"]["status"] == "current"
    assert "freshness" not in state["findings"][0]
    assert shown["freshness_summary"]["counts"] == {"current": 1, "none": 1}
    store = Store(tmp_path)
    (tmp_path / state["id"]).mkdir()
    store.save(shown)
    saved = json.loads((tmp_path / state["id"] / "state.json").read_text(encoding="utf-8"))
    assert all("freshness" not in f for f in saved["findings"])


def test_save_and_reload_round_trip(tmp_path):
    state, ctx = paper(), context()
    annotate(state, state["findings"][0], ctx)
    store = Store(tmp_path)
    (tmp_path / state["id"]).mkdir()
    store.save(state)
    loaded = store.read(state["id"])
    assert loaded["findings"] == state["findings"]
    assert rs.freshness(loaded, loaded["findings"][0], ctx)["status"] == "current"


LEGACY = {
    "id": "b" * 32, "filename": "old.pdf", "created": "2026-11-01T00:00:00+00:00",
    "updated": "2026-11-01T00:00:00+00:00", "version": 7, "busy": False, "error": None,
    "message": "Annotation complete.", "sections": None,
    "camo": {"version": "0.10.0", "revision": "abc", "snapshot": "C:/gone", "vocabulary_terms": 3},
    "models": {"extract": "x", "annotate": "x"},
    "findings": [
        {"finding_id": "f1", "sentence": "Edited by hand.", "original_sentence": "Generated.",
         "source_span": {"section": "results", "text": "Quoted."}, "kind": "causal",
         "review": "verified", "revision": 2, "checks": {},
         "annotation": {"revision": 2, "model": {"model": "x"}, "created": "t",
                        "result": {"fit": "lossy", "grounding": {"version": "camo-ts4nfdi/1"}}}},
        {"finding_id": "f2", "sentence": "Changed later.", "original_sentence": "Generated 2.",
         "source_span": {"section": "results", "text": "Quoted 2."}, "kind": "causal",
         "review": "verified", "revision": 3, "checks": {},
         "annotation": {"revision": 1, "model": {"model": "x"}, "created": "t",
                        "result": {"fit": "full", "grounding": {"version": "camo-ts4nfdi/1"}}}}],
}


def test_legacy_camo_paper_loads_unchanged_and_keeps_its_rule(tmp_path):
    directory = tmp_path / LEGACY["id"]
    directory.mkdir()
    raw = json.dumps(LEGACY, indent=2).encode("utf-8")
    (directory / "state.json").write_bytes(raw)
    store = Store(tmp_path)
    loaded = store.read(LEGACY["id"])
    assert loaded == LEGACY
    assert (directory / "state.json").read_bytes() == raw  # not migrated on read
    assert rs.annotation_kind(loaded) == "camo"
    first = rs.freshness(loaded, loaded["findings"][0], legacy_grounding_version="camo-ts4nfdi/1")
    second = rs.freshness(loaded, loaded["findings"][1], legacy_grounding_version="camo-ts4nfdi/1")
    assert (first["status"], first["exportable"], first["legacy"]) == ("current", True, True)
    assert second["status"] == "stale"
    newer = rs.freshness(loaded, loaded["findings"][0], legacy_grounding_version="camo-ts4nfdi/2")
    assert newer["status"] == "stale"


def test_interrupted_job_keeps_saved_results(tmp_path):
    state, ctx = paper(), context()
    annotate(state, state["findings"][0], ctx)
    state["busy"] = True
    directory = tmp_path / state["id"]
    directory.mkdir()
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    store = Store(tmp_path)  # a restart
    loaded = store.read(state["id"])
    assert loaded["busy"] is False and "Interrupted" in loaded["message"]
    assert rs.freshness(loaded, loaded["findings"][0], ctx)["status"] == "current"
