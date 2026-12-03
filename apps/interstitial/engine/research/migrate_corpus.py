"""Give saved papers their corpus, without fabricating what was never recorded.

    python manage.py interstitial migrate_corpus preview web_data/*               (reads only)
    python manage.py interstitial migrate_corpus apply web_data/* [--report corpus_migration.yaml]
    python manage.py interstitial migrate_corpus verify web_data/*

The corpus (`corpus.py`) is additive: it adds a `corpus` block to a paper's
`state.json`, a `run_id` and `passage_ids` to each finding, and an empty
`revisions` list, and writes the canonical text to `corpus/canonical.txt` beside
the article. Nothing existing is changed or removed, so a migrated paper is read
by this tool, by `warp_cli.py` and by `migrate_camo.py` exactly as before, and a
paper that has not been migrated still works - the corpus is simply absent, and
`warp_cli.py corpus` backfills it in memory to export it.

What is recoverable, and is recovered:

- the document's identity (the SHA-256 of its PDF), its DOI when the
  bibliographic lookup established one, and its canonical text with a content
  hash and the text extraction version;
- the sections, paragraphs and sentences of that text, with exact character
  offsets, and each finding's quotation located in it - verbatim, whitespace-
  tolerant, fuzzy or not found, with the match ratio;
- the extraction's model, prompt version, conversion, section choice and call
  statistics, from the `extraction` record that was already saved;
- the sentence review and the annotation's drafts, manual edits, failures and
  acceptances, which the annotation envelope has always kept.

What is **not** recoverable, and is therefore absent and listed in `gaps`:

- the run's identifier, start and finish times. The run id is reconstructed
  from the saved extraction record (so it is the same every time) and marked
  `reconstructed: true`; the times stay empty.
- the exact prompt text. Only its version was recorded.
- who edited a sentence before this history existed, when, and the wording in
  between. A revision shows with `agent: null` and a note saying so.
- whether a passage a run read holds no finding. A completed run's silence is
  `no_findings_reported`, never `confirmed_absent`: only a person can confirm
  an absence, with `warp_cli.py cover`.

`apply` writes `state.json.pre-corpus` beside each paper the first time it
touches it, and is idempotent: running it again re-resolves the same passages,
replaces the same reconstructed run and leaves the review untouched.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from apps.interstitial.engine import corpus, corpus_text, review_state

MIGRATION_VERSION = "corpus-backfill/1"
BACKUP_SUFFIX = ".pre-corpus"


def paper_directories(sources: list[str]) -> list[Path]:
    """Every paper directory named, or held, by the given paths.

    A data directory (`web_data`) can be named instead of each paper in it,
    which is how this is usually run.
    """
    found: list[Path] = []
    for source in sources:
        path = Path(source)
        if (path / "state.json").is_file():
            found.append(path)
            continue
        if path.is_dir():
            found += sorted(child for child in path.iterdir()
                            if (child / "state.json").is_file())
    return found


def read(directory: Path) -> dict[str, Any]:
    return review_state.upgrade(json.loads((directory / "state.json").read_text(encoding="utf-8")))


def write(directory: Path, state: dict[str, Any]) -> None:
    """Save the paper, keeping one copy of what it was before the corpus existed."""
    path = directory / "state.json"
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.is_file():
        backup.write_bytes(path.read_bytes())
    state["updated"] = review_state.now()
    state["version"] = state.get("version", 0) + 1
    for finding in state.get("findings") or []:
        review_state.strip_freshness(finding)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def migrate(directory: Path, *, apply: bool) -> dict[str, Any]:
    """Backfill one paper. With `apply` false, nothing is written."""
    state = read(directory)
    already = (state.get("corpus") or {}).get("document") is not None
    report = corpus.backfill(state, directory)
    report.update(directory=str(directory), kind=review_state.annotation_kind(state),
                  already_had_a_corpus=already,
                  sentences_without_a_source_passage=sum(
                      1 for finding in state.get("findings") or []
                      if not finding.get("passage_ids")),
                  revisions_recorded=sum(len(finding.get("revisions") or [])
                                         for finding in state.get("findings") or []))
    if apply:
        write(directory, state)
        report["written"] = True
    return report


def resolution_counts(state: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for passage in ((state.get("corpus") or {}).get("passages") or {}).values():
        mode = (passage.get("resolution") or {}).get("mode", "?")
        counts[mode] = counts.get(mode, 0) + 1
    return counts


def verify(directory: Path) -> dict[str, Any]:
    """Check a migrated paper against its own canonical text.

    Every verbatim passage must still be exactly the characters its offsets
    point at, and the canonical text must still hash to what the document record
    says. This is what makes the offsets in an export trustworthy, so it is
    worth being able to run on demand rather than only at migration time.
    """
    state = read(directory)
    document = (state.get("corpus") or {}).get("document") or {}
    problems: list[str] = []
    text = corpus.read_canonical(directory, state)
    if text is None:
        return {"directory": str(directory), "ok": False,
                "problems": ["no canonical text"], "passages": 0}
    recorded = (document.get("text") or {}).get("sha256")
    if recorded and recorded != corpus_text.text_sha256(text):
        problems.append("the canonical text no longer hashes to what the document record says")
    passages = ((state.get("corpus") or {}).get("passages") or {})
    for identifier, passage in passages.items():
        parsed = corpus_text.parse_passage_id(identifier)
        if parsed is None:
            problems.append(f"{identifier}: not a passage id")
            continue
        _, start, end = parsed
        if (passage.get("resolution") or {}).get("verbatim") and text[start:end] != passage["text"]:
            problems.append(f"{identifier}: the offsets no longer hold the passage's text")
    known = {finding.get("run_id") for finding in state.get("findings") or []} - {None}
    recorded_runs = {run["run_id"] for run in (state.get("corpus") or {}).get("runs") or []}
    for missing in sorted(known - recorded_runs):
        problems.append(f"{missing}: a finding names a run with no record")
    return {"directory": str(directory), "ok": not problems, "problems": problems,
            "passages": len(passages), "by_resolution": resolution_counts(state)}


def summarize(reports: list[dict[str, Any]]) -> dict[str, Any]:
    return {"format": MIGRATION_VERSION, "at": review_state.now(), "papers": len(reports),
            "findings": sum(report.get("findings") or 0 for report in reports),
            "passages": sum(report.get("passages") or 0 for report in reports),
            "unplaced_quotations": sum(report.get("unplaced_quotations") or 0 for report in reports),
            "reconstructed_runs": sum(1 for report in reports if report.get("reconstructed")),
            "papers_with_gaps": sum(1 for report in reports if report.get("gaps")),
            "reports": reports}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (("preview", "report what would be backfilled; writes nothing"),
                            ("apply", "backfill the papers, keeping a .pre-corpus copy"),
                            ("verify", "check a migrated paper's offsets against its text")):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("papers", nargs="+",
                             help="paper directories, or a data directory holding them")
        command.add_argument("--report", type=Path, help="write the full report here as YAML")
    args = parser.parse_args(argv)
    directories = paper_directories(args.papers)
    if not directories:
        print("no paper directories found (a paper directory holds state.json)", file=sys.stderr)
        return 2
    if args.command == "verify":
        reports = [verify(directory) for directory in directories]
        for report in reports:
            mark = "ok" if report["ok"] else "PROBLEM"
            print(f"{Path(report['directory']).name[:12]}  {mark:<8} {report['passages']} passage(s) "
                  f"{report.get('by_resolution') or ''}")
            for problem in report["problems"]:
                print(f"    {problem}")
        if args.report:
            args.report.write_text(yaml.safe_dump({"format": MIGRATION_VERSION, "verify": reports},
                                                  sort_keys=False, allow_unicode=True),
                                   encoding="utf-8")
        return 0 if all(report["ok"] for report in reports) else 1
    reports = [migrate(directory, apply=args.command == "apply") for directory in directories]
    for report in reports:
        print(f"{Path(report['directory']).name[:12]}  {report.get('kind', '?'):<5} "
              f"{report.get('findings', 0)} finding(s), {report.get('passages', 0)} passage(s), "
              f"{report.get('unplaced_quotations', 0)} not placed"
              + ("  [already had a corpus]" if report.get("already_had_a_corpus") else ""))
        for gap in report.get("gaps") or []:
            print(f"    gap: {gap}")
        if report.get("error"):
            print(f"    error: {report['error']}")
    summary = summarize(reports)
    print(f"{summary['papers']} paper(s): {summary['findings']} sentence(s), "
          f"{summary['passages']} passage(s), {summary['unplaced_quotations']} quotation(s) not "
          f"placed, {summary['reconstructed_runs']} reconstructed run(s)")
    if args.command == "preview":
        print("nothing was written (preview)")
    if args.report:
        args.report.write_text(yaml.safe_dump(summary, sort_keys=False, allow_unicode=True),
                               encoding="utf-8")
        print(f"wrote {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
