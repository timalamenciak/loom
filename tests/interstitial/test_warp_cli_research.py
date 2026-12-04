"""The research command line on a saved paper, offline: controlled sentences,
alignment and judging with the fixture models, the linguistic layer (spaCy),
rule libraries and passage coverage.

Each command's own module has its tests; these check that the command line
reads its arguments, runs the module on a paper directory and reports
honestly, which is the part a researcher meets first.
"""

from __future__ import annotations

import json
import shutil

import pytest

from apps.interstitial.engine.research import warp_cli
from tests.interstitial import warp_fixtures as fx
from tests.interstitial.test_warp_web import (
    Client,
    annotate,
    upload_and_extract,
    verify_all,
)

LIBRARY = warp_cli.Path(warp_cli.__file__).parent / "rule_library.yaml"
CONTROLLED = "[grazing] OBSERVED INCREASES [plant diversity] ."


@pytest.fixture()
def paper(tmp_path, warp_release):
    """A paper extracted, verified and annotated through the stand-alone app."""
    client = Client(fx.make_app(tmp_path / "web"))
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    return tmp_path / "web" / state["id"]


@pytest.fixture()
def spacy_model():
    pytest.importorskip("en_core_web_sm", reason='the nlp extra: pip install -e ".[nlp]"')


# ── controlled sentences: no model, no paper ─────────────────────────────────


def test_cnl_prints_the_language_itself(capsys):
    assert warp_cli.main(["cnl", "--registry"]) == 0
    assert "INCREASES" in capsys.readouterr().out
    assert warp_cli.main(["cnl", "--grammar"]) == 0
    assert capsys.readouterr().out.strip()
    assert warp_cli.main(["cnl", "--mapping"]) == 0
    assert "claim strength" in capsys.readouterr().out


def test_cnl_parses_converts_and_reports_errors(tmp_path, capsys):
    assert warp_cli.main(["cnl", CONTROLLED, "--json", "--notes"]) == 0
    out = capsys.readouterr().out
    assert "status: parsed" in out and "canonical:" in out and "-> " in out

    sentences = tmp_path / "sentences.txt"
    sentences.write_text(f"# a comment\n{CONTROLLED}\n[grazing] FLURBLES [cover] .\n",
                         encoding="utf-8")
    assert warp_cli.main(["cnl", "--file", str(sentences)]) == 1  # one did not parse
    assert "unexpected_input" in capsys.readouterr().out
    assert warp_cli.main(["cnl"]) == 2


# ── a saved paper with the fixture models ────────────────────────────────────


def test_align_and_judge_with_the_fixture_models(paper, capsys):
    assert warp_cli.main(["align", str(paper), "--mock", "--refresh"]) in (0, 1)
    out = capsys.readouterr().out
    assert "aligned" in out
    assert warp_cli.main(["align", str(paper), "--mock"]) == 0
    assert "Nothing to align" in capsys.readouterr().out

    assert warp_cli.main(["judge", str(paper), "--mock", "--stage", "extraction"]) == 0


def test_align_needs_a_corpus(paper, capsys):
    saved = json.loads((paper / "state.json").read_text(encoding="utf-8"))
    saved.pop("corpus", None)
    (paper / "state.json").write_text(json.dumps(saved), encoding="utf-8")
    assert warp_cli.main(["align", str(paper), "--mock"]) == 2
    assert "migrate_corpus" in capsys.readouterr().err


def test_verify_can_ignore_and_fit_can_refit(paper, tmp_path, capsys):
    copy = tmp_path / "copy"
    shutil.copytree(paper, copy)
    assert warp_cli.main(["verify", str(copy), "--finding", "f1", "--ignore",
                          "--reviewer", "Fixture Reviewer"]) == 0
    saved = json.loads((copy / "state.json").read_text(encoding="utf-8"))
    assert next(f for f in saved["findings"] if f["finding_id"] == "f1")["review"] == "ignored"
    assert warp_cli.main(["fit", str(copy), "--mock", "--refit", "--finding", "f2"]) == 0
    assert "f2" in capsys.readouterr().out
    assert warp_cli.main(["accept", str(copy), "--finding", "f2", "--reject", "--mock"]) == 0


def test_coverage_lists_and_records_a_confirmed_absence(paper, capsys):
    assert warp_cli.main(["cover", str(paper), "--list"]) == 0
    listed = capsys.readouterr().out
    assert listed.strip()
    with pytest.raises(SystemExit, match="--unit"):
        warp_cli.main(["cover", str(paper), "--status", "confirmed_absent"])
    with pytest.raises(SystemExit, match="unknown paragraph"):
        warp_cli.main(["cover", str(paper), "--status", "confirmed_absent", "--unit", "nope"])


def test_a_missing_paper_directory_is_named(tmp_path):
    with pytest.raises(SystemExit, match="not a paper directory"):
        warp_cli.main(["report", str(tmp_path)])
    assert warp_cli.main(["corpus", str(tmp_path), "--out", str(tmp_path / "out")]) == 2


# ── the linguistic layer and rule libraries ──────────────────────────────────


def test_parse_patterns_and_discover(paper, spacy_model, tmp_path, capsys):
    data = paper.parent
    assert warp_cli.main(["parse", str(data), "--verbose"]) == 0
    assert warp_cli.main(["parse", str(paper)]) == 0  # all from the cache now
    assert warp_cli.main(["patterns", str(data), "--minimum", "1", "--limit", "3"]) == 0
    assert warp_cli.main(["discover", str(data), "--minimum", "1", "--iterations", "2",
                          "--examples", "1", "--out", str(tmp_path / "discovery")]) == 0
    assert any((tmp_path / "discovery").iterdir())
    capsys.readouterr()


def test_rule_libraries_from_the_command_line(paper, spacy_model, tmp_path, capsys):
    data = paper.parent
    warp_cli.main(["parse", str(data)])
    library = tmp_path / "rules.yaml"
    shutil.copyfile(LIBRARY, library)

    assert warp_cli.main(["rules", str(library)]) == 0
    first = capsys.readouterr().out.split()
    assert first
    assert warp_cli.main(["apply-rules", str(data), "--library", str(library),
                          "--mode", "rule-first", "--statuses", "validated", "experimental",
                          "proposed", "--verbose"]) in (0, 1)
    assert warp_cli.main(["evaluate", str(data), "--library", str(library),
                          "--reference-level", "parsed", "--split", "all",
                          "--out", str(tmp_path / "evaluation")]) in (0, 1)
    assert warp_cli.main(["induce", str(data), "--all-alignments", "--minimum", "1",
                          "--add", str(library), "--out", str(tmp_path / "induced.json"),
                          "--verbose"]) in (0, 1)
    assert (tmp_path / "induced.json").is_file()
