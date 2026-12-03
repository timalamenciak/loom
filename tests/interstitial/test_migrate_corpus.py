"""Backfilling a saved paper: additive, idempotent, and honest about the gaps.

Offline. The papers here are built the way the tool used to save them - no
`corpus` block, no `revisions`, no run id - which is the only state that matters
for a migration.
"""
from __future__ import annotations

import copy
import json

from apps.interstitial.engine import corpus
from apps.interstitial.engine import review_state as rs
from apps.interstitial.engine.research import migrate_corpus
from tests.interstitial.test_corpus import ARTICLE, CAUSAL, NULL, write_paper

LEGACY_CAMO = {
    "id": "b" * 32, "filename": "old.pdf", "created": "2026-11-01T00:00:00+00:00",
    "updated": "2026-11-01T00:00:00+00:00", "version": 7, "busy": False, "error": None,
    "message": "Annotation complete.", "sections": None, "conversion": "docling+font",
    "converted_with": "docling+font",
    "camo": {"version": "0.10.0", "revision": "abc", "snapshot": "C:/gone",
             "vocabulary_terms": 3},
    "models": {"extract": "x", "annotate": "x"},
    "extraction": {"model": {"model": "claude-opus-5-5", "backend": "anthropic"},
                   "prompt_version": "camo-modes/4", "conversion": "docling+font"},
    "findings": [
        {"finding_id": "f1", "sentence": "Edited by hand.", "original_sentence": CAUSAL,
         "source_span": {"section": "results", "text": CAUSAL}, "kind": "causal",
         "review": "verified", "revision": 2, "checks": {"span_status": "exact"},
         "annotation": {"revision": 2, "model": "x", "created": "2026-11-01T00:00:00+00:00",
                        "result": {"camo_record": {"edges": [{"id": "e1"}]},
                                   "grounding": {"version": "web-grounding/3",
                                                 "status": "complete", "selected_terms": []}}}},
        {"finding_id": "f2", "sentence": "Nothing changed.", "original_sentence": NULL,
         "source_span": {"section": "results", "text": NULL}, "kind": "null_result",
         "review": "pending", "revision": 0, "checks": {"span_status": "exact"},
         "annotation": None}],
}


def legacy_paper(tmp_path, name="old"):
    directory = write_paper(tmp_path / name)
    (directory / "state.json").write_text(json.dumps(copy.deepcopy(LEGACY_CAMO), indent=2),
                                          encoding="utf-8")
    return directory


def saved(directory):
    return json.loads((directory / "state.json").read_text(encoding="utf-8"))


def test_preview_reports_everything_and_writes_nothing(tmp_path):
    directory = legacy_paper(tmp_path)
    before = (directory / "state.json").read_bytes()
    report = migrate_corpus.migrate(directory, apply=False)
    assert report["findings"] == 2 and report["passages"] == 2
    assert report["reconstructed"] and report["run_id"].startswith("run:reconstructed:")
    assert report["kind"] == "camo" and report["already_had_a_corpus"] is False
    assert "written" not in report
    assert (directory / "state.json").read_bytes() == before
    assert not (directory / "state.json.pre-corpus").exists()


def test_apply_is_additive_and_keeps_a_copy_of_what_was_there(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    state = saved(directory)
    backup = json.loads((directory / "state.json.pre-corpus").read_text(encoding="utf-8"))
    assert backup == LEGACY_CAMO
    # Nothing that was there has changed, including the review and the annotation.
    for key in ("id", "filename", "camo", "models", "sections", "created"):
        assert state[key] == LEGACY_CAMO[key]
    # The saved extraction gains one thing: the run its findings came from.
    assert state["extraction"] == {**LEGACY_CAMO["extraction"],
                                   "run_id": state["corpus"]["runs"][0]["run_id"]}
    for before, after in zip(LEGACY_CAMO["findings"], state["findings"]):
        for key in before:
            assert after[key] == before[key], key
        # Each finding gains only its run, its passages and an empty history.
        assert set(after) - set(before) == {"run_id", "passage_ids", "revisions"}
        assert after["revisions"] == []
    # It is still a legacy CAMO paper, read exactly as before.
    assert rs.is_legacy(state) and rs.annotation_kind(state) == "camo"
    assert state["corpus"]["format"] == corpus.CORPUS_FORMAT


def test_apply_can_be_run_again_without_changing_the_corpus(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    once = saved(directory)
    migrate_corpus.migrate(directory, apply=True)
    twice = saved(directory)
    assert once["corpus"]["passages"] == twice["corpus"]["passages"]
    assert [run["run_id"] for run in once["corpus"]["runs"]] == \
        [run["run_id"] for run in twice["corpus"]["runs"]]
    assert once["corpus"]["document"]["doc_id"] == twice["corpus"]["document"]["doc_id"]
    # The backup is the paper as it was before the first migration, not the second.
    backup = json.loads((directory / "state.json.pre-corpus").read_text(encoding="utf-8"))
    assert backup == LEGACY_CAMO


def test_the_backfill_recovers_the_offsets_and_names_the_gaps(tmp_path):
    directory = legacy_paper(tmp_path)
    report = migrate_corpus.migrate(directory, apply=True)
    state = saved(directory)
    text = corpus.read_canonical(directory, state)
    for finding in state["findings"]:
        assert len(finding["passage_ids"]) == 1
        passage = state["corpus"]["passages"][finding["passage_ids"][0]]
        assert text[passage["start"]:passage["end"]] == passage["text"]
        assert passage["resolution"]["verbatim"] is True
    gaps = " | ".join(report["gaps"])
    assert "exact prompt text was not recorded" in gaps
    assert "start and finish times were not recorded" in gaps
    assert "which sections it was given" in gaps
    assert "section list was saved" in gaps        # this paper never recorded one
    run = state["corpus"]["runs"][0]
    assert run["generation"]["model"] == "claude-opus-5-5"
    assert run["prompt"]["version"] == "camo-modes/4" and run["prompt"]["system"] is None


def test_an_edit_made_before_the_history_existed_is_reported_as_unknown(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    state = saved(directory)
    history = corpus.revisions(state, state["findings"][0])
    assert history[0]["action"] == "generated" and history[0]["text"] == CAUSAL
    corrected = next(entry for entry in history if entry["action"] == "corrected")
    assert corrected["agent"] is None and corrected["at"] is None
    assert "before the revision history existed" in corrected["note"]
    # The second finding was never edited, so nothing is claimed about it.
    assert not any(entry["action"] == "corrected"
                   for entry in corpus.revisions(state, state["findings"][1]))


def test_verify_checks_the_offsets_against_the_text(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    report = migrate_corpus.verify(directory)
    assert report["ok"] and report["problems"] == []
    assert report["passages"] == 2 and report["by_resolution"] == {"exact": 2}


def test_verify_catches_a_canonical_text_that_no_longer_matches(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    corpus.canonical_path(directory).write_text(ARTICLE.replace("0.4 m", "0.9 m"),
                                                encoding="utf-8")
    report = migrate_corpus.verify(directory)
    assert not report["ok"]
    assert any("no longer hashes" in problem for problem in report["problems"])


def test_verify_catches_a_finding_pointing_at_a_run_that_is_not_recorded(tmp_path):
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    state = saved(directory)
    state["corpus"]["runs"] = []
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    report = migrate_corpus.verify(directory)
    assert not report["ok"]
    assert any("names a run with no record" in problem for problem in report["problems"])


def test_a_paper_with_no_conversion_is_reported_not_crashed(tmp_path):
    directory = tmp_path / "unconverted"
    directory.mkdir()
    (directory / "state.json").write_text(json.dumps({**LEGACY_CAMO, "findings": []}),
                                          encoding="utf-8")
    report = migrate_corpus.migrate(directory, apply=False)
    assert "no converted text" in report["error"]
    assert migrate_corpus.verify(directory)["ok"] is False


def test_a_data_directory_can_be_named_instead_of_each_paper(tmp_path):
    data = tmp_path / "web_data"
    first = legacy_paper(data, "aaaa")
    second = legacy_paper(data, "bbbb")
    found = migrate_corpus.paper_directories([str(data)])
    assert set(found) == {first, second}
    assert migrate_corpus.paper_directories([str(first)]) == [first]
    assert migrate_corpus.paper_directories([str(tmp_path / "nothing")]) == []


def test_the_command_line_runs_preview_apply_and_verify(tmp_path, capsys):
    data = tmp_path / "web_data"
    legacy_paper(data, "aaaa")
    assert migrate_corpus.main(["preview", str(data)]) == 0
    assert "nothing was written (preview)" in capsys.readouterr().out
    report = tmp_path / "report.yaml"
    assert migrate_corpus.main(["apply", str(data), "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert "2 passage(s)" in out and "gap:" in out
    assert report.is_file() and "reconstructed_runs" in report.read_text(encoding="utf-8")
    assert migrate_corpus.main(["verify", str(data)]) == 0
    assert "ok" in capsys.readouterr().out
    assert migrate_corpus.main(["preview", str(tmp_path / "nothing")]) == 2


def test_a_migrated_paper_still_reads_through_the_stores_upgrade(tmp_path):
    """The one compatibility rule: a migrated paper is read exactly as before."""
    directory = legacy_paper(tmp_path)
    migrate_corpus.migrate(directory, apply=True)
    state = rs.upgrade(saved(directory))
    assert rs.freshness(state, state["findings"][0], None,
                        legacy_grounding_version="web-grounding/3")["status"] == "current"
    assert rs.freshness(state, state["findings"][1], None)["status"] == "none"
