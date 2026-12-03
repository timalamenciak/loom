#!/usr/bin/env python3
"""Schema-test mode: does CAMO hold what papers actually say?

The other mode of this tool (`extract_findings.py`) turns one paper into claims
for an annotator. This mode turns a corpus into evidence about the schema: it
extracts findings without mentioning CAMO, tries to fit each one, records what
would not fit, names the gaps, and round-trips the fitted records back to
sentences to see what survived.

    stage 1  paper      -> findings           (schema-agnostic extraction)
    stage 2  finding    -> CAMO record + fit grade + residue
    stage 3  residue    -> gap types          (consolidated per batch, person approves)
    stage 4  record     -> Rosetta sentence   -> graded against the original
    stage 5  findings   -> EcoSKOS vocabulary review (optional --with-vocab)

The prompts live in `schema_test_mode_prompts.md` and are read at run time, so
editing that file changes the run. Everything about CAMO comes from the schema
file passed with `--schema`.

Usage:
    python manage.py interstitial schema_test run test-run --papers ../gold_set/pdf/*.pdf
    python manage.py interstitial schema_test run test-run --papers papers.csv --batch-size 10
    python manage.py interstitial schema_test extract test-run          # one stage at a time
    python manage.py interstitial schema_test fit test-run --limit 5
    python manage.py interstitial schema_test gaps list test-run        # pending proposals
    python manage.py interstitial schema_test gaps apply test-run --batch 1
    python manage.py interstitial schema_test report test-run

Requires ANTHROPIC_API_KEY, except with --dry-run or --mock.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import difflib
import json
import os
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from apps.interstitial.engine import camo_digest
from apps.interstitial.engine import schema_test_report as reporting
from apps.interstitial.engine import schema_test_support as support
from apps.interstitial.engine.extract_findings import (
    HEADING_MODES,
    build_article_text,
    conversion_path,
    convert_pdf,
    document_title,
    section_depths,
    section_of_span,
    section_spans,
    split_sections,
    split_sentences,
    verify_span,
)

DEFAULT_MODEL = "claude-opus-5-5"
# Stage 3 classifies residue into gap types and stage 4 compares two sentences:
# mechanical work where a cheaper model is enough. Stages 1 and 2 are the
# measurement - what the paper says, and whether CAMO can hold it - so they keep
# the default model unless asked otherwise. Output is about 70% of the bill, so
# this is the biggest lever there is after not running a stage at all.
CHEAPER_MODEL = "claude-sonnet-5-5"
STAGE_MODELS = {"label": CHEAPER_MODEL, "roundtrip": CHEAPER_MODEL}
DEFAULT_BATCH_SIZE = 10
# One paper's full text needs the room extract_findings uses; one finding needs
# far less, so the stages get their own ceilings.
STAGE_MAX_TOKENS = {"extract": 64000, "fit": 32000, "label": 32000, "roundtrip": 8000}

# Sections whose findings are worth fitting. The abstract restates the results,
# so leaving it in double-counts the paper's headline claims; the introduction is
# other people's work. Both are still sent to the model as context.
DEFAULT_SECTIONS = ("results", "discussion", "conclusion")
# Kinds that could become a CausalEdge. mechanism, prediction and other are
# asked for on purpose, but they are not claims a CAMO annotator would emit, so
# the report counts them apart rather than mixing them into the fit rate.
EDGE_KINDS = frozenset({"causal", "associational", "null_result"})
DUPLICATE_THRESHOLD = 0.90
# Stage 3 answers with one object per residue item, so its output grows with the
# input. 498 items in one call overflowed 32,000 tokens; 50 leaves room for the
# model's reasoning as well as the answer.
LABEL_CHUNK_SIZE = 50


# --------------------------------------------------------------------------- #
# The run directory                                                          #
# --------------------------------------------------------------------------- #

@dataclass
class Paper:
    paper_id: str
    pdf: str
    citation: str = ""
    study_design: str = ""
    batch: int = 1

    @property
    def pdf_path(self) -> Path:
        return Path(self.pdf)


class Run:
    """A schema-test run on disk. Every stage writes per-paper files, so a run resumes."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.papers_dir = directory / "papers"
        self.batches_dir = directory / "batches"
        self.config_path = directory / "run.json"
        self.gaps_path = directory / "gap_types.json"
        self.residue_path = directory / "residue.json"
        self.digest_path = directory / "camo_digest.txt"
        self.config: dict[str, Any] = {}
        # What run.json held when this invocation started, so token counts can
        # be folded in without counting this invocation twice.
        self.usage_baseline: dict[str, dict[str, int]] = {}

    # -- lifecycle ---------------------------------------------------------- #

    def exists(self) -> bool:
        return self.config_path.is_file()

    def load(self) -> None:
        if not self.exists():
            raise SystemExit(
                f"{self.dir} is not a schema-test run (no run.json).\n"
                f"Start one with:  python manage.py interstitial schema_test run {self.dir} --papers <pdf...>"
            )
        self.config = read_json(self.config_path)
        self.usage_baseline = {stage: dict(totals) for stage, totals
                               in (self.config.get("usage") or {}).items()}

    def save(self) -> None:
        self.config["updated"] = now()
        write_json(self.config_path, self.config)

    @property
    def papers(self) -> list[Paper]:
        return [Paper(**p) for p in self.config.get("papers", [])]

    def paper(self, paper_id: str) -> Paper:
        for paper in self.papers:
            if paper.paper_id == paper_id:
                return paper
        raise SystemExit(f"no paper {paper_id!r} in {self.config_path}")

    # -- paths -------------------------------------------------------------- #

    def md(self, paper: Paper) -> Path:
        return self.papers_dir / f"{paper.paper_id}.docling.md"

    def findings(self, paper: Paper) -> Path:
        return self.papers_dir / f"{paper.paper_id}.findings.json"

    def fits(self, paper: Paper) -> Path:
        return self.papers_dir / f"{paper.paper_id}.fits.json"

    def roundtrip(self, paper: Paper) -> Path:
        return self.papers_dir / f"{paper.paper_id}.roundtrip.json"

    def batch_file(self, number: int) -> Path:
        return self.batches_dir / f"batch-{number:03d}.json"

    def decisions_file(self, number: int) -> Path:
        return self.batches_dir / f"batch-{number:03d}.decisions.json"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Papers                                                                      #
# --------------------------------------------------------------------------- #

MANIFEST_COLUMNS = ("pdf", "paper_id", "citation", "study_design", "batch")


def load_manifest(path: Path) -> list[dict[str, str]]:
    """A manifest is a CSV or JSON list with a `pdf` column and optional metadata.

    `study_design` is what the fit rates are broken down by, so it is worth
    filling; everything else has a sensible default.
    """
    if path.suffix.lower() == ".json":
        rows = read_json(path)
        if not isinstance(rows, list):
            raise SystemExit(f"{path}: expected a JSON list of papers")
        return [{k: str(v) for k, v in row.items()} for row in rows]

    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    if not rows or "pdf" not in (rows[0] or {}):
        raise SystemExit(f"{path}: needs a header row with at least a 'pdf' column "
                         f"(optional: {', '.join(MANIFEST_COLUMNS[1:])})")
    unknown = set(rows[0]) - set(MANIFEST_COLUMNS)
    if unknown:
        print(f"      note: ignoring manifest column(s) {sorted(unknown)}")
    return [{k: (v or "").strip() for k, v in row.items() if k in MANIFEST_COLUMNS}
            for row in rows]


def collect_papers(specs: list[str], base: Path, batch_size: int,
                   existing: list[Paper]) -> list[Paper]:
    """Turn --papers arguments (PDFs, globs, or a manifest) into Paper records."""
    rows: list[dict[str, str]] = []
    for spec in specs:
        path = Path(spec)
        if path.suffix.lower() in (".csv", ".json") and path.is_file():
            rows.extend(load_manifest(path))
            continue
        matches = sorted(Path(p) for p in __import__("glob").glob(spec)) or [path]
        rows.extend({"pdf": str(m)} for m in matches)

    seen = {p.paper_id: p for p in existing}
    papers = list(existing)
    for row in rows:
        pdf = Path(row.get("pdf") or "")
        if not pdf.is_absolute():
            candidate = (base / pdf) if (base / pdf).is_file() else pdf
            pdf = candidate
        if not pdf.is_file():
            raise SystemExit(f"no such PDF: {pdf}")
        paper_id = row.get("paper_id") or pdf.stem
        if paper_id in seen:
            continue
        batch = int(row["batch"]) if row.get("batch") else (len(papers) // batch_size) + 1
        paper = Paper(
            paper_id=paper_id,
            pdf=str(pdf.resolve()),
            citation=row.get("citation", ""),
            study_design=row.get("study_design", ""),
            batch=batch,
        )
        papers.append(paper)
        seen[paper_id] = paper
    return papers


def selected_papers(run: Run, only: list[str] | None) -> list[Paper]:
    if not only:
        return run.papers
    return [run.paper(paper_id) for paper_id in only]


# --------------------------------------------------------------------------- #
# Gap types and residue                                                       #
# --------------------------------------------------------------------------- #

def gap_key(label: str) -> str:
    return re.sub(r"\s+", " ", (label or "").strip().lower())


def seed_gaps(prompts: support.Prompts) -> dict[str, Any]:
    return {
        "updated": now(),
        "prompt_version": prompts.version,
        "types": [
            {"label": seed["label"], "definition": seed["definition"],
             "status": "seed", "first_seen_batch": 0, "examples": []}
            for seed in prompts.seed_gap_types
        ],
        "history": [{"at": now(), "action": "seeded",
                     "detail": f"{len(prompts.seed_gap_types)} seed gap types from "
                               f"{prompts.source.name}"}],
    }


def active_gaps(gaps: dict[str, Any]) -> list[dict[str, Any]]:
    """Gap types a run may assign to: seeds, approved ones, and pending proposals."""
    return [t for t in gaps["types"] if t["status"] in ("seed", "approved", "proposed")]


def gap_labels_block(gaps: dict[str, Any]) -> str:
    return "\n".join(f"- {t['label']}: {t['definition']}" for t in active_gaps(gaps))


def load_residue(run: Run) -> list[dict[str, Any]]:
    return read_json(run.residue_path) if run.residue_path.is_file() else []


def save_residue(run: Run, items: list[dict[str, Any]]) -> None:
    write_json(run.residue_path, items)


def record_history(gaps: dict[str, Any], action: str, detail: str) -> None:
    gaps.setdefault("history", []).append({"at": now(), "action": action, "detail": detail})
    gaps["updated"] = now()


# --------------------------------------------------------------------------- #
# Stage 1 - extract findings                                                  #
# --------------------------------------------------------------------------- #

def apply_guardrails(findings: list[dict[str, Any]], sections: tuple[str, ...],
                     keep_unverified: bool, drop_duplicates: bool,
                     threshold: float) -> dict[str, int]:
    """Mark findings that should not be fitted, and why. Nothing is deleted.

    Breadth is the point of stage 1, so this does not narrow what the model
    looks for: it decides what is worth paying to fit. A finding that restates
    one from another section, or quotes text that is not in the article, is not
    a second measurement.

    Similarity alone cannot tell a split-out sibling ("leaf area was
    suppressed", "flower number was suppressed") from a genuinely distinct
    finding ("no effect in early spring", "no effect in autumn") - those sit at
    0.94 in real data. So duplicates are flagged for a person and only excluded
    when asked for.
    """
    counts: Counter[str] = Counter()
    norms = [support.normalize(f.get("sentence", "")) for f in findings]

    for i, finding in enumerate(findings):
        checks = finding["checks"]
        reasons: list[str] = []

        section = checks.get("section") or ""
        if sections and section not in sections:
            reasons.append(f"section_not_in_scope ({section or 'unstated'})")
            counts["section_not_in_scope"] += 1

        if checks["span_status"] == "not_found" and not keep_unverified:
            reasons.append("source_span_not_in_article")
            counts["source_span_not_in_article"] += 1

        best, best_at = 0.0, None
        for j in range(i):
            ratio = difflib.SequenceMatcher(None, norms[i], norms[j]).ratio()
            if ratio > best:
                best, best_at = ratio, j
        if best_at is not None and best >= threshold:
            twin = findings[best_at].get("finding_id")
            checks["near_duplicate_of"] = twin
            checks["near_duplicate_ratio"] = round(best, 3)
            checks["flags"].append(f"near_duplicate_of_{twin}")
            counts["near_duplicate"] += 1
            if drop_duplicates:
                reasons.append(f"near_duplicate_of {twin} ({best:.2f})")
                counts["near_duplicate_excluded"] += 1

        checks["excluded"] = "; ".join(reasons) or None
        if reasons:
            counts["excluded"] += 1
    return dict(counts)


def stage1_extract(run: Run, caller: support.ModelCaller, prompts: support.Prompts,
                   papers: list[Paper], args: argparse.Namespace) -> None:
    stage = prompts.stage(1)
    system = support.with_output_schema(stage.system, stage.schema)
    for paper in papers:
        out = run.findings(paper)
        if out.is_file() and not (args.force or args.revalidate):
            found = len(read_json(out).get("findings", []))
            print(f"[1] {paper.paper_id}: {found} findings already extracted "
                  f"(--revalidate to re-apply the guardrails, --force to re-extract)")
            continue

        markdown = convert_pdf(paper.pdf_path,
                               conversion_path(run.md(paper), args.heading_levels),
                               args.refresh_conversion, args.heading_levels)
        sections = split_sections(markdown)
        title = document_title(sections)
        article_text = build_article_text(sections, args.keep_references, None,
                                          section_depths(markdown))
        citation = paper.citation or title or paper.paper_id

        # --revalidate re-runs the span check and the guardrails over findings
        # that are already extracted, so the section scope and the duplicate
        # threshold can be changed without paying for the paper again.
        if args.revalidate:
            if not out.is_file():
                print(f"[1] {paper.paper_id}: nothing extracted yet to revalidate")
                continue
            previous = read_json(out)
            findings = previous.get("findings") or []
            if not findings:
                print(f"[1] {paper.paper_id}: no findings in {out.name}")
                continue
            print(f"[1] {paper.paper_id}: re-checking {len(findings)} finding(s); "
                  f"no API call", flush=True)
            info = {k: v for k, v in (previous.get("metadata") or {}).items()
                    if k in ("stop_reason", "attempts", "input_tokens", "output_tokens")}
            info["revalidated_from"] = (previous.get("metadata") or {}).get("ran_at")
            finish_stage1(run, prompts, caller, paper, findings, markdown, out,
                          citation, title, info, args)
            continue

        user = support.fill(stage.user,
                            {"citation": citation, "full_text": article_text},
                            where="stage 1 user template")
        print(f"[1] {paper.paper_id}: {len(article_text):,} chars to send", flush=True)
        if args.dry_run:
            show_prompt("stage 1", system, user, caller.structured_output(stage.schema))
            continue

        try:
            payload, info = caller.call("extract", system, user, stage.schema,
                                        paper.paper_id)
        except Exception as exc:  # noqa: BLE001 - reported, then the next paper
            print(f"      ERROR {exc}", flush=True)
            write_json(out, {
                "paper": asdict(paper),
                "citation": citation,
                "article_title": title,
                "converted_markdown": str(run.md(paper).resolve()),
                "metadata": stage_metadata(run, prompts, 1, caller, {}),
                "summary": {"findings": 0, "by_kind": {}, "error": str(exc)},
                "error": str(exc),
                "findings": [],
            })
            continue
        findings = payload.get("findings") or []
        finish_stage1(run, prompts, caller, paper, findings, markdown, out,
                      citation, title, info, args)


def finish_stage1(run: Run, prompts: support.Prompts, caller: Any, paper: Paper,
                  findings: list[dict[str, Any]], markdown: str, out: Path,
                  citation: str, title: str | None, info: dict[str, Any],
                  args: argparse.Namespace) -> None:
    """The code checks after stage 1, and the output file.

    Separate from the call so `--revalidate` can re-run them over findings that
    are already on disk.
    """
    # Code check: every source span must occur in the article. Flag, never drop.
    doc_norm = support.normalize(markdown)
    doc_sentences = [support.normalize(s) for s in split_sentences(markdown)]
    spans = section_spans(markdown)
    for i, finding in enumerate(findings, 1):
        finding.setdefault("finding_id", f"f{i}")
        span = (finding.get("source_span") or {}).get("text", "")
        status, ratio = verify_span(span, doc_norm, doc_sentences)
        flags = [] if status in ("exact", "fuzzy") else ["source_span_not_in_article"]
        if status == "fuzzy":
            flags.append("source_span_inexact")

        # Where the quote sits is a fact; which section the model named is a
        # claim. Prefer the fact, and say when they disagree - that is usually
        # a heading this tool mapped wrongly, not a careless citation.
        cited = (finding.get("source_span") or {}).get("section", "").strip()
        resolved = section_of_span(span, markdown, spans)
        if resolved and resolved != cited:
            flags.append(f"section_from_span_is_{resolved}_not_{cited or 'unstated'}")
        finding["checks"] = {"span_status": status, "span_match_ratio": ratio,
                             "section_cited": cited,
                             "section_resolved": resolved,
                             "section": resolved or cited,
                             "flags": flags}

    guardrails = apply_guardrails(
        findings, args.sections, args.keep_unverified_spans,
        args.drop_duplicates, args.duplicate_threshold)

    kinds: dict[str, int] = {}
    for finding in findings:
        kinds[finding.get("kind", "?")] = kinds.get(finding.get("kind", "?"), 0) + 1
    write_json(out, {
        "paper": asdict(paper),
        "citation": citation,
        "article_title": title,
        "converted_markdown": str(run.md(paper).resolve()),
        "metadata": stage_metadata(run, prompts, 1, caller, info),
        "summary": {
            "findings": len(findings),
            "by_kind": kinds,
            "to_fit": sum(1 for f in findings if not f["checks"]["excluded"]),
            "edge_like_to_fit": sum(
                1 for f in findings
                if not f["checks"]["excluded"] and f.get("kind") in EDGE_KINDS),
            "excluded": guardrails,
            "sections_in_scope": list(args.sections),
            "span_not_found": sum(1 for f in findings
                                  if f["checks"]["span_status"] == "not_found"),
            "span_fuzzy": sum(1 for f in findings
                              if f["checks"]["span_status"] == "fuzzy"),
        },
        "findings": findings,
    })
    to_fit = sum(1 for f in findings if not f["checks"]["excluded"])
    edge_like = sum(1 for f in findings
                    if not f["checks"]["excluded"] and f.get("kind") in EDGE_KINDS)
    print(f"    {len(findings)} findings "
          f"({', '.join(f'{k}: {v}' for k, v in sorted(kinds.items()))})")
    if guardrails.get("excluded"):
        print("    not fitting "
              + ", ".join(f"{v} {k}" for k, v in sorted(guardrails.items())
                          if k not in ("excluded", "near_duplicate")))
    if guardrails.get("near_duplicate"):
        print(f"    {guardrails['near_duplicate']} flagged as near-duplicates "
              f"(>= {args.duplicate_threshold:.2f}); --drop-duplicates excludes them")
    print(f"    {to_fit} to fit, of which {edge_like} could be a CausalEdge "
          f"(causal / associational / null_result) -> {out.name}")


# --------------------------------------------------------------------------- #
# Stage 2 - fit to CAMO                                                       #
# --------------------------------------------------------------------------- #

def stage2_fit(run: Run, caller: support.ModelCaller, prompts: support.Prompts,
               papers: list[Paper], args: argparse.Namespace, camo: support.CamoSchema,
               digest: str) -> None:
    stage = prompts.stage(2)
    gaps = read_json(run.gaps_path)
    system = support.with_output_schema(
        support.fill(stage.system, {"gap_labels": gap_labels_block(gaps)},
                     where="stage 2 system prompt"),
        stage.schema)
    # The prompts file puts the digest in the user turn, once per finding. It is
    # the same text every time, so sending it there pays full price on every
    # call - 62% of this stage's input tokens on the first real run. The system
    # prompt is cached, so from there the digest is read from cache instead.
    digest_in_user = digest
    if not args.digest_in_user:
        system += ('\n\nCAMO DIGEST (schema version ' + camo.version
                   + ')\n\n' + digest)
        digest_in_user = ("given in the CAMO DIGEST section of the system prompt "
                          "above")
    linkml = support.LinkmlChecker(Path(run.config["schema"])) if not args.no_linkml else None
    residue = load_residue(run)

    for paper in papers:
        findings_path = run.findings(paper)
        if not findings_path.is_file():
            print(f"[2] {paper.paper_id}: no findings yet; run extract first")
            continue
        out = run.fits(paper)
        previous = read_json(out)["fits"] if out.is_file() else []

        extracted = read_json(findings_path)
        findings = extracted["findings"]
        held_back = [f for f in findings if (f.get("checks") or {}).get("excluded")]
        findings = [f for f in findings if not (f.get("checks") or {}).get("excluded")]

        # Fit a subset and keep the rest: failures to pay for again, and
        # findings that came into scope after the guardrails were retuned. The
        # alternative was --force, which re-pays for every finding in the paper.
        fitted_ids = {f.get("finding_id") for f in previous}
        wanted: set[str] = set()
        if previous and not args.force:
            if args.retry_errors:
                wanted |= {f.get("finding_id") for f in previous if f.get("error")}
            if args.fit_missing:
                wanted |= {f.get("finding_id") for f in findings
                           if f.get("finding_id") not in fitted_ids}
        retrying = bool(wanted)
        if previous and not args.force and not retrying:
            offers = []
            if any(f.get("error") for f in previous):
                offers.append("--retry-errors")
            if any(f.get("finding_id") not in fitted_ids for f in findings):
                offers.append("--fit-missing")
            offers.append("--force")
            print(f"[2] {paper.paper_id}: {len(previous)} findings already fitted "
                  f"({' or '.join(offers)} to add to them)")
            continue

        if held_back:
            print(f"[2] {paper.paper_id}: {len(held_back)} finding(s) held back by the "
                  f"guardrails; re-run extract with different flags to change that")
        if args.limit:
            findings = findings[:args.limit]
        if retrying:
            findings = [f for f in findings if f.get("finding_id") in wanted]
            print(f"[2] {paper.paper_id}: fitting {len(findings)} finding(s) that "
                  f"failed or were not fitted before", flush=True)
        else:
            print(f"[2] {paper.paper_id}: fitting {len(findings)} finding(s)"
                  f"{f' (--limit {args.limit})' if args.limit else ''}", flush=True)

        def one(finding: dict[str, Any]) -> dict[str, Any]:
            span = finding.get("source_span") or {}
            user = support.fill(stage.user, {
                "finding_id": finding.get("finding_id", "?"),
                "citation": extracted["citation"],
                "sentence": finding.get("sentence", ""),
                "kind": finding.get("kind", ""),
                "depends_on": "; ".join(finding.get("depends_on") or []) or "nothing stated",
                "section": span.get("section", ""),
                "span_text": span.get("text", ""),
                "schema_version": camo.version,
                "camo_digest": digest_in_user,
            }, where="stage 2 user template")
            payload, info = caller.call("fit", system, user, stage.schema,
                                        f"{paper.paper_id}/{finding.get('finding_id')}")
            return check_fit(payload, finding, camo, linkml, paper, info)

        if args.dry_run:
            if not findings:
                print("    nothing to fit")
                continue
            show_prompt("stage 2", system, support.fill(stage.user, {
                "finding_id": findings[0].get("finding_id", "?"),
                "citation": extracted["citation"],
                "sentence": findings[0].get("sentence", ""),
                "kind": findings[0].get("kind", ""),
                "depends_on": "; ".join(findings[0].get("depends_on") or []),
                "section": (findings[0].get("source_span") or {}).get("section", ""),
                "span_text": (findings[0].get("source_span") or {}).get("text", ""),
                "schema_version": camo.version,
                # Show where the digest really goes, but not its 17k characters.
                "camo_digest": (digest_in_user if not args.digest_in_user
                                else f"<{len(digest):,} chars of CAMO digest, "
                                     "sent in this user message>"),
            }, where="stage 2 user template"))
            print(f"    would make {len(findings)} fit call(s) for this paper")
            continue

        def failed(finding: dict[str, Any], error: str) -> dict[str, Any]:
            return {
                "finding_id": finding.get("finding_id"),
                "paper_id": paper.paper_id,
                "sentence": finding.get("sentence", ""),
                "kind": finding.get("kind", ""),
                "fit": "error",
                "camo_record": {},
                "residue": [],
                "error": error,
                "checks": {"linkml_valid": None, "linkml_messages": [],
                           "schema_problems": [], "free_text_slots_filled": [],
                           "slots_filled": 0, "flags": ["stage2_call_failed"]},
            }

        fits = run_parallel(guarded(one, failed), findings, args.concurrency)

        if retrying:  # keep the fits already paid for
            merged = {f.get("finding_id"): f for f in previous}
            merged.update({f.get("finding_id"): f for f in fits})
            fits = [merged[f["finding_id"]] for f in extracted["findings"]
                    if f.get("finding_id") in merged]

        # Residue items are the unit stage 3 works on; keep them in one place.
        # Re-fitting replaces this paper's items, but an item that came back
        # identical keeps the gap type it was given: a re-fit should not quietly
        # discard labelling a person has approved.
        earlier = {item["item_id"]: item for item in residue
                   if item["paper_id"] == paper.paper_id}
        residue = [item for item in residue if item["paper_id"] != paper.paper_id]
        for fit in fits:
            for item in residue_items(fit, paper):
                before = earlier.get(item["item_id"])
                if (before and before.get("gap_type")
                        and before["text"] == item["text"]
                        and before["placed_in"] == item["placed_in"]):
                    item.update({k: before[k] for k in
                                 ("gap_type", "assigned_by", "assigned_batch", "history")})
                residue.append(item)
        save_residue(run, residue)

        grades: dict[str, int] = {}
        for fit in fits:
            grades[fit.get("fit", "?")] = grades.get(fit.get("fit", "?"), 0) + 1
        write_json(out, {
            "paper": asdict(paper),
            "citation": extracted["citation"],
            "metadata": stage_metadata(run, prompts, 2, caller, {}),
            "held_back": [{"finding_id": f.get("finding_id"),
                           "kind": f.get("kind"),
                           "reason": f["checks"]["excluded"],
                           "sentence": f.get("sentence", "")} for f in held_back],
            "summary": {
                "findings_fitted": len(fits),
                "by_fit": grades,
                "residue_items": sum(len(f.get("residue") or []) for f in fits),
                "errors": sum(1 for f in fits if f.get("error")),
                "held_back": len(held_back),
                "linkml_pass": sum(1 for f in fits
                                   if (f.get("checks") or {}).get("linkml_valid") is True),
                "linkml_fail": sum(1 for f in fits
                                   if (f.get("checks") or {}).get("linkml_valid") is False),
                "flagged": sum(1 for f in fits if (f.get("checks") or {}).get("flags")),
            },
            "fits": fits,
        })
        print(f"    {', '.join(f'{k}: {v}' for k, v in sorted(grades.items()))}; "
              f"{sum(len(f.get('residue') or []) for f in fits)} residue items -> {out.name}")


def check_fit(payload: dict[str, Any], finding: dict[str, Any], camo: support.CamoSchema,
              linkml: support.LinkmlChecker | None, paper: Paper,
              info: dict[str, Any]) -> dict[str, Any]:
    """The code checks the prompts file asks for after stage 2.

    A failure here is a result, not something to retry away: it means the schema
    confused the model, or the model confused itself, and both are worth
    counting.
    """
    record = payload.get("camo_record") or {}
    fit = payload.get("fit")
    residue = payload.get("residue") or []
    flags: list[str] = []

    # 1. Does the record validate as a CausalGraph?
    graph = camo.wrap_graph(record, f"{paper.paper_id}-{payload.get('finding_id')}")
    valid, messages = (linkml.check(graph) if linkml and (record.get("edges") or
                                                          record.get("nodes"))
                       else (None, ["not run"]))
    if valid is False:
        flags.append("linkml_invalid")

    # 2. Is the fit grade consistent with the residue?
    if fit == "full" and residue:
        flags.append("full_fit_with_residue")
    if fit == "lossy" and not residue:
        flags.append("lossy_fit_with_no_residue")
    if fit == "none" and not payload.get("no_fit_reason"):
        flags.append("no_fit_without_reason")
    if fit != "none" and not record.get("edges"):
        flags.append("fit_claimed_without_edges")

    # 3. Is each residue text actually in the sentence?
    sentence_norm = support.normalize(finding.get("sentence", ""))
    for item in residue:
        if support.normalize(item.get("text", "")) not in sentence_norm:
            item["text_in_sentence"] = False
            flags.append("residue_text_not_in_sentence")
        else:
            item["text_in_sentence"] = True

    # 4. Did the model stay inside the digest? (It is told not to invent either.)
    observations = camo.walk(record)
    problems = [p for o in observations for p in o.problems]
    if problems:
        flags.append("record_uses_unknown_slot_or_value")

    free_text_filled = sorted({o.key for o in observations if o.free_text})
    payload["checks"] = {
        "linkml_valid": valid,
        "linkml_messages": messages if valid is not True else [],
        "schema_problems": problems[:20],
        "free_text_slots_filled": free_text_filled,
        "slots_filled": len([o for o in observations if not o.problems]),
        "flags": sorted(set(flags)),
    }
    payload["paper_id"] = paper.paper_id
    payload["sentence"] = finding.get("sentence", "")
    payload["kind"] = finding.get("kind", "")
    payload["call"] = {k: v for k, v in info.items() if k != "temperature"}
    return payload


def residue_items(fit: dict[str, Any], paper: Paper) -> list[dict[str, Any]]:
    out = []
    for i, item in enumerate(fit.get("residue") or [], 1):
        out.append({
            "item_id": f"{paper.paper_id}:{fit.get('finding_id')}:r{i}",
            "paper_id": paper.paper_id,
            "batch": paper.batch,
            "finding_id": fit.get("finding_id"),
            "sentence": fit.get("sentence", ""),
            "text": item.get("text", ""),
            "placed_in": item.get("placed_in", ""),
            "proposed_label": item.get("label", ""),
            "label_is_new": bool(item.get("label_is_new")),
            "text_in_sentence": item.get("text_in_sentence"),
            "gap_type": None,
            "assigned_by": None,
            "assigned_batch": None,
            "history": [],
        })
    return out


# --------------------------------------------------------------------------- #
# Stage 3 - consolidate residue into gap types                                #
# --------------------------------------------------------------------------- #

def eligible_items(residue: list[dict[str, Any]],
                   gaps: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Items the model should look at, and how many were auto-assigned instead.

    The prompts file says stage 3 runs over items whose label is new or used
    fewer than three times. An item whose proposed label is already a settled
    gap type needs no call.
    """
    known = {gap_key(t["label"]): t["label"] for t in active_gaps(gaps)}
    usage: dict[str, int] = {}
    for item in residue:
        if item.get("gap_type"):
            usage[gap_key(item["gap_type"])] = usage.get(gap_key(item["gap_type"]), 0) + 1

    eligible, auto = [], 0
    for item in residue:
        if item.get("gap_type"):
            continue
        key = gap_key(item.get("proposed_label", ""))
        if not item.get("label_is_new") and key in known and usage.get(key, 0) >= 3:
            item["gap_type"] = known[key]
            item["assigned_by"] = "auto"
            item["history"].append({"at": now(), "gap_type": known[key], "by": "auto"})
            auto += 1
        else:
            eligible.append(item)
    return eligible, auto


def pending_batches(run: Run, residue: list[dict[str, Any]]) -> list[int]:
    """Paper batches that are fully fitted and have no stage 3 run yet."""
    fitted = {paper.batch: True for paper in run.papers}
    for paper in run.papers:
        if not run.fits(paper).is_file():
            fitted[paper.batch] = False
    have_residue = {item["batch"] for item in residue}
    return sorted(b for b, complete in fitted.items()
                  if complete and b in have_residue and not run.batch_file(b).is_file())


def stage3_label(run: Run, caller: support.ModelCaller, prompts: support.Prompts,
                 args: argparse.Namespace) -> None:
    stage = prompts.stage(3)
    system = support.with_output_schema(stage.system, stage.schema)
    gaps = read_json(run.gaps_path)
    residue = load_residue(run)
    if not residue:
        print("[3] no residue items yet; run fit first")
        return

    batches = [args.batch] if getattr(args, "batch", None) else pending_batches(run, residue)
    if not batches:
        print("[3] every fitted batch has already been labelled "
              "(pass --batch N to relabel one)")
        return

    for number in batches:
        in_batch = [i for i in residue if i["batch"] == number]
        eligible, auto = eligible_items(residue, gaps)
        eligible = [i for i in eligible if i["batch"] <= number]
        if auto:
            print(f"[3] batch {number}: {auto} item(s) auto-assigned to a settled gap type")
        if not eligible:
            print(f"[3] batch {number}: nothing needs the model")
            save_residue(run, residue)
            continue

        # One assignment object per item, so the response grows with the batch:
        # 498 items overflowed a 32,000-token answer and lost the whole call.
        # Chunks run in sequence, not in parallel, and each one is shown the gap
        # types the previous chunks proposed - otherwise chunking would undo the
        # consolidation this stage exists for.
        chunks = [eligible[i:i + args.label_chunk_size]
                  for i in range(0, len(eligible), args.label_chunk_size)]
        print(f"[3] batch {number}: {len(in_batch)} item(s) in this batch, "
              f"{len(eligible)} to label"
              + (f", in {len(chunks)} chunks of up to {args.label_chunk_size}"
                 if len(chunks) > 1 else ""), flush=True)

        merged: dict[str, list[Any]] = {"assignments": [], "new_gap_types": [],
                                        "merge_proposals": [], "split_proposals": []}
        info: dict[str, Any] = {}
        for n, chunk in enumerate(chunks, 1):
            items_json = json.dumps([
                {"item_id": i["item_id"], "text": i["text"], "sentence": i["sentence"],
                 "placed_in": i["placed_in"], "proposed_label": i["proposed_label"]}
                for i in chunk], indent=2, ensure_ascii=False)
            types_json = json.dumps([
                {"label": t["label"], "definition": t["definition"],
                 "examples": t.get("examples", [])[:3]}
                for t in active_gaps(gaps)], indent=2, ensure_ascii=False)
            user = support.fill(
                stage.user,
                {"gap_types_json": types_json, "residue_items_json": items_json},
                where="stage 3 user template")

            if args.dry_run:
                show_prompt("stage 3", system, user,
                            caller.structured_output(stage.schema))
                break

            label = f"batch {number}" + (f" chunk {n}/{len(chunks)}"
                                         if len(chunks) > 1 else "")
            payload, info = caller.call("label", system, user, stage.schema, label)
            # Applied per chunk, so the next chunk can reuse these labels.
            apply_assignments(run, gaps, residue, payload, number)
            for key in merged:
                merged[key].extend(payload.get(key) or [])
            # A later chunk sees earlier proposals, so a repeat is unexpected;
            # dedupe anyway, so the person's worksheet has one row per decision.
            seen: set[str] = set()
            merged["new_gap_types"] = [
                t for t in merged["new_gap_types"]
                if not (gap_key(t.get("label", "")) in seen
                        or seen.add(gap_key(t.get("label", ""))))]
            if len(chunks) > 1:
                print(f"    chunk {n}/{len(chunks)}: "
                      f"{len(payload.get('assignments') or [])} assigned, "
                      f"{len(payload.get('new_gap_types') or [])} new type(s)",
                      flush=True)
            save_residue(run, residue)
            write_json(run.gaps_path, gaps)
        if args.dry_run:
            continue
        payload = merged

        write_json(run.batch_file(number), {
            "batch": number,
            "ran_at": now(),
            "metadata": stage_metadata(run, prompts, 3, caller, info),
            "chunks": len(chunks),
            "chunk_size": args.label_chunk_size,
            "items_labelled": [i["item_id"] for i in eligible],
            "papers": [p.paper_id for p in run.papers if p.batch == number],
            **payload,
        })
        write_decisions_template(run, number, payload)
        save_residue(run, residue)
        write_json(run.gaps_path, gaps)

        print(f"    {len(payload.get('assignments') or [])} assignment(s), "
              f"{len(payload.get('new_gap_types') or [])} new gap type(s) proposed, "
              f"{len(payload.get('merge_proposals') or [])} merge / "
              f"{len(payload.get('split_proposals') or [])} split proposal(s)")
        print(f"    a person decides next:  python manage.py interstitial schema_test gaps list {run.dir}")


RETIRED = ("rejected", "merged", "split")


def apply_assignments(run: Run, gaps: dict[str, Any], residue: list[dict[str, Any]],
                      payload: dict[str, Any], number: int) -> None:
    """Record the model's assignments, and new labels as proposals awaiting approval.

    A person's earlier decision wins over the model: a label that was merged
    away is followed to its target, and one that was rejected or split is not
    revived. Items the model tried to put there stay unassigned and are
    reported, so the disagreement is visible rather than quietly resolved.
    """
    known = {gap_key(t["label"]): t for t in gaps["types"]}

    def resolve(label: str) -> dict[str, Any] | None:
        entry = known.get(gap_key(label))
        for _ in range(5):  # follow a chain of merges, but never a cycle
            if not entry or entry["status"] != "merged" or not entry.get("merged_into"):
                break
            entry = known.get(gap_key(entry["merged_into"]))
        return entry

    blocked: list[str] = []
    for new in payload.get("new_gap_types") or []:
        key = gap_key(new.get("label", ""))
        if not key or key in known:
            continue
        entry = {"label": new["label"], "definition": new.get("definition", ""),
                 "status": "proposed", "first_seen_batch": number,
                 "examples": [new["example_item_id"]] if new.get("example_item_id") else []}
        gaps["types"].append(entry)
        known[key] = entry
    record_history(gaps, "stage3", f"batch {number}: "
                                   f"{len(payload.get('new_gap_types') or [])} proposed")

    by_id = {item["item_id"]: item for item in residue}
    unknown = []
    for assignment in payload.get("assignments") or []:
        item = by_id.get(assignment.get("item_id"))
        if not item:
            unknown.append(assignment.get("item_id"))
            continue
        label = assignment.get("gap_type", "")
        entry = resolve(label)
        if entry is not None and entry["status"] in RETIRED:
            item["blocked_label"] = entry["label"]
            item["history"].append({"at": now(), "gap_type": None,
                                    "by": f"stage3 batch {number} named "
                                          f"{entry['label']!r}, which is {entry['status']}"})
            blocked.append(entry["label"])
            continue
        if entry is None:
            # A gap type the model used without declaring it: keep it, flagged.
            entry = {"label": label, "definition": "",
                     "status": "proposed", "first_seen_batch": number,
                     "examples": [item["item_id"]], "undeclared": True}
            gaps["types"].append(entry)
            known[gap_key(label)] = entry
        item["gap_type"] = entry["label"]
        item["assigned_by"] = "model"
        item["assigned_batch"] = number
        item.pop("blocked_label", None)
        item["history"].append({"at": now(), "gap_type": entry["label"],
                                "by": f"stage3 batch {number}"})
    if unknown:
        print(f"    note: {len(unknown)} assignment(s) named an item_id that is not in "
              f"this run ({unknown[:3]})")
    if blocked:
        counted = {label: blocked.count(label) for label in sorted(set(blocked))}
        print(f"    note: {len(blocked)} item(s) were left unassigned because the model "
              f"asked for a gap type a person had retired: {counted}")


def write_decisions_template(run: Run, number: int, payload: dict[str, Any]) -> None:
    """The person's worksheet: edit the decisions, then `gaps apply`."""
    path = run.decisions_file(number)
    if path.is_file():
        return
    write_json(path, {
        "batch": number,
        "instructions": (
            "Set each decision to 'approve' or 'reject'. You may edit label and "
            "definition before approving. Then run: "
            f"python manage.py interstitial schema_test gaps apply {run.dir} --batch {number}. "
            "Rejecting a new gap type, or approving a split, returns its items to "
            "unassigned so the next label run can place them again."
        ),
        "new_gap_types": [
            {**new, "decision": "pending"} for new in payload.get("new_gap_types") or []],
        "merge_proposals": [
            {**m, "decision": "pending"} for m in payload.get("merge_proposals") or []],
        "split_proposals": [
            {**s, "decision": "pending"} for s in payload.get("split_proposals") or []],
    })


# --------------------------------------------------------------------------- #
# After stage 3 - the person's decisions                                      #
# --------------------------------------------------------------------------- #

def gaps_list(run: Run) -> None:
    gaps = read_json(run.gaps_path)
    counts: dict[str, int] = {}
    for item in load_residue(run):
        if item.get("gap_type"):
            counts[gap_key(item["gap_type"])] = counts.get(gap_key(item["gap_type"]), 0) + 1

    print(f"Gap types in {run.gaps_path.name} ({len(gaps['types'])} total)\n")
    for status in ("seed", "approved", "proposed", "rejected", "merged", "split"):
        rows = [t for t in gaps["types"] if t["status"] == status]
        if not rows:
            continue
        print(f"{status.upper()} ({len(rows)})")
        for t in sorted(rows, key=lambda t: -counts.get(gap_key(t["label"]), 0)):
            note = f" -> {t['merged_into']}" if t.get("merged_into") else ""
            print(f"  {counts.get(gap_key(t['label']), 0):>4}  {t['label']}{note}")
        print()

    pending = [p for p in sorted(run.batches_dir.glob("batch-*.decisions.json"))
               if has_pending(read_json(p))]
    if not pending:
        print("No decisions waiting.")
        return
    print("Decisions waiting:")
    for path in pending:
        decisions = read_json(path)
        for kind in ("new_gap_types", "merge_proposals", "split_proposals"):
            waiting = [d for d in decisions.get(kind) or [] if d.get("decision") == "pending"]
            for d in waiting:
                name = d.get("label") or " + ".join(d.get("labels") or [])
                print(f"  batch {decisions['batch']:>3}  {kind[:-1]:<16} {name}")
        print(f"  edit {path} then: python manage.py interstitial schema_test gaps apply {run.dir} "
              f"--batch {decisions['batch']}")


def has_pending(decisions: dict[str, Any]) -> bool:
    return any(d.get("decision") == "pending"
               for kind in ("new_gap_types", "merge_proposals", "split_proposals")
               for d in decisions.get(kind) or [])


def gaps_apply(run: Run, batch: int | None) -> None:
    """Apply a person's decisions: update the gap list and relabel earlier items."""
    paths = ([run.decisions_file(batch)] if batch
             else sorted(run.batches_dir.glob("batch-*.decisions.json")))
    gaps = read_json(run.gaps_path)
    residue = load_residue(run)
    by_key = {gap_key(t["label"]): t for t in gaps["types"]}
    changed = 0

    for path in paths:
        if not path.is_file():
            raise SystemExit(f"no decisions file at {path}")
        decisions = read_json(path)
        number = decisions["batch"]

        for new in decisions.get("new_gap_types") or []:
            decision = (new.get("decision") or "").lower()
            if decision not in ("approve", "reject"):
                continue
            label = new.get("label_edit") or new["label"]
            entry = by_key.get(gap_key(new["label"])) or by_key.get(gap_key(label))
            if entry is None:
                continue
            if decision == "approve":
                entry["status"] = "approved"
                old_label = entry["label"]
                entry["label"] = label
                entry["definition"] = new.get("definition_edit") or new.get(
                    "definition") or entry["definition"]
                if old_label != label:
                    relabel(residue, old_label, label, f"batch {number} approval")
                record_history(gaps, "approve_gap_type", f"batch {number}: {label}")
            else:
                entry["status"] = "rejected"
                unassign(residue, entry["label"], f"batch {number} rejection")
                record_history(gaps, "reject_gap_type",
                               f"batch {number}: {entry['label']}; its items are unassigned")
            changed += 1

        for merge in decisions.get("merge_proposals") or []:
            if (merge.get("decision") or "").lower() != "approve":
                continue
            target_label = merge.get("merged_label_edit") or merge["merged_label"]
            target = by_key.get(gap_key(target_label))
            if target is None:
                target = {"label": target_label, "definition": merge.get("reason", ""),
                          "status": "approved", "first_seen_batch": number, "examples": []}
                gaps["types"].append(target)
                by_key[gap_key(target_label)] = target
            target["status"] = "approved"
            for label in merge.get("labels") or []:
                entry = by_key.get(gap_key(label))
                if entry is None or entry is target:
                    continue
                entry["status"] = "merged"
                entry["merged_into"] = target["label"]
                relabel(residue, entry["label"], target["label"], f"batch {number} merge")
            record_history(gaps, "merge_gap_types",
                           f"batch {number}: {merge.get('labels')} -> {target['label']}")
            changed += 1

        for split in decisions.get("split_proposals") or []:
            if (split.get("decision") or "").lower() != "approve":
                continue
            entry = by_key.get(gap_key(split.get("label", "")))
            if entry is None:
                continue
            entry["status"] = "split"
            entry["split_into"] = split.get("new_labels") or []
            for label in entry["split_into"]:
                if gap_key(label) not in by_key:
                    new_entry = {"label": label, "definition": split.get("reason", ""),
                                 "status": "approved", "first_seen_batch": number,
                                 "examples": []}
                    gaps["types"].append(new_entry)
                    by_key[gap_key(label)] = new_entry
            unassign(residue, entry["label"], f"batch {number} split")
            record_history(gaps, "split_gap_type",
                           f"batch {number}: {entry['label']} -> {entry['split_into']}; "
                           "its items are unassigned")
            changed += 1

        for kind in ("new_gap_types", "merge_proposals", "split_proposals"):
            for d in decisions.get(kind) or []:
                if (d.get("decision") or "").lower() in ("approve", "reject"):
                    d["decision"] = f"applied:{d['decision'].lower()}"
                    d["applied_at"] = now()
        write_json(path, decisions)

    write_json(run.gaps_path, gaps)
    save_residue(run, residue)
    unassigned = sum(1 for i in residue if not i.get("gap_type"))
    print(f"applied {changed} decision(s); {unassigned} residue item(s) now unassigned")
    if unassigned:
        print(f"  relabel them with:  python manage.py interstitial schema_test label {run.dir} "
              f"--batch {max(i['batch'] for i in residue)}")


def relabel(residue: list[dict[str, Any]], old: str, new: str, why: str) -> None:
    for item in residue:
        if gap_key(item.get("gap_type") or "") == gap_key(old):
            item["gap_type"] = new
            item["history"].append({"at": now(), "gap_type": new, "by": why})


def unassign(residue: list[dict[str, Any]], label: str, why: str) -> None:
    for item in residue:
        if gap_key(item.get("gap_type") or "") == gap_key(label):
            item["gap_type"] = None
            item["history"].append({"at": now(), "gap_type": None, "by": why})


# --------------------------------------------------------------------------- #
# Stage 4 - round trip through Rosetta                                        #
# --------------------------------------------------------------------------- #

def stage4_roundtrip(run: Run, caller: support.ModelCaller, prompts: support.Prompts,
                     papers: list[Paper], args: argparse.Namespace,
                     camo: support.CamoSchema) -> None:
    stage = prompts.stage(4)
    system = support.with_output_schema(stage.system, stage.schema)
    for paper in papers:
        fits_path = run.fits(paper)
        if not fits_path.is_file():
            print(f"[4] {paper.paper_id}: no fits yet; run fit first")
            continue
        out = run.roundtrip(paper)
        if out.is_file() and not args.force:
            print(f"[4] {paper.paper_id}: already round-tripped (--force to redo)")
            continue

        fits = read_json(fits_path)["fits"]
        jobs, skipped = [], []
        for fit in fits:
            reason = skip_reason(fit)
            if reason:
                skipped.append({"finding_id": fit.get("finding_id"), "reason": reason})
                continue
            rendering = support.render_rosetta(fit.get("camo_record") or {}, camo)
            if not rendering.sentence.strip():
                skipped.append({"finding_id": fit.get("finding_id"),
                                "reason": "rosetta rendering was empty",
                                "render_flags": rendering.flags})
                continue
            jobs.append((fit, rendering))

        print(f"[4] {paper.paper_id}: comparing {len(jobs)} record(s), "
              f"{len(skipped)} skipped", flush=True)
        if args.dry_run:
            if jobs:
                fit, rendering = jobs[0]
                show_prompt("stage 4", system, support.fill(
                    stage.user, {"sentence": fit.get("sentence", ""),
                                 "rosetta_sentence": rendering.sentence},
                    where="stage 4 user template"),
                    caller.structured_output(stage.schema))
            continue

        def one(job: tuple[dict[str, Any], support.Rendering]) -> dict[str, Any]:
            fit, rendering = job
            user = support.fill(stage.user,
                                {"sentence": fit.get("sentence", ""),
                                 "rosetta_sentence": rendering.sentence},
                                where="stage 4 user template")
            payload, info = caller.call("roundtrip", system, user, stage.schema,
                                        f"{paper.paper_id}/{fit.get('finding_id')}")
            return {
                "finding_id": fit.get("finding_id"),
                "paper_id": paper.paper_id,
                "fit": fit.get("fit"),
                "sentence": fit.get("sentence", ""),
                "rosetta_sentence": rendering.sentence,
                "render_flags": rendering.flags,
                **payload,
                "call": {k: v for k, v in info.items() if k != "temperature"},
            }

        def failed(job: tuple[dict[str, Any], support.Rendering],
                   error: str) -> dict[str, Any]:
            fit, rendering = job
            return {
                "finding_id": fit.get("finding_id"),
                "paper_id": paper.paper_id,
                "fit": fit.get("fit"),
                "sentence": fit.get("sentence", ""),
                "rosetta_sentence": rendering.sentence,
                "render_flags": rendering.flags,
                "match": None,
                "differences": [],
                "error": error,
            }

        comparisons = run_parallel(guarded(one, failed), jobs, args.concurrency)
        grades: dict[str, int] = {}
        for comparison in comparisons:
            grades[comparison.get("match", "?")] = grades.get(comparison.get("match", "?"), 0) + 1
        write_json(out, {
            "paper": asdict(paper),
            "metadata": stage_metadata(run, prompts, 4, caller, {}),
            "summary": {"compared": len(comparisons), "skipped": len(skipped),
                        "errors": sum(1 for c in comparisons if c.get("error")),
                        "by_match": grades},
            "skipped": skipped,
            "comparisons": comparisons,
        })
        print(f"    {', '.join(f'{k}: {v}' for k, v in sorted(grades.items())) or 'nothing'}"
              f" -> {out.name}")


def skip_reason(fit: dict[str, Any]) -> str | None:
    """Stage 4 compares validated records, so say why one is left out."""
    if fit.get("fit") == "none":
        return "fit is none; there is no record to render"
    checks = fit.get("checks") or {}
    if checks.get("linkml_valid") is False:
        return "record did not validate as a CausalGraph"
    if not (fit.get("camo_record") or {}).get("edges"):
        return "record has no edges"
    return None


# --------------------------------------------------------------------------- #
# Plumbing shared by the stages                                               #
# --------------------------------------------------------------------------- #

def run_parallel(work: Callable[[Any], dict[str, Any]], items: list[Any],
                 concurrency: int) -> list[dict[str, Any]]:
    """Keep results in input order; one failure stops the stage with its message."""
    if concurrency <= 1 or len(items) <= 1:
        return [work(item) for item in items]
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        return list(pool.map(work, items))


def guarded(work: Callable[[Any], dict[str, Any]],
            on_error: Callable[[Any, str], dict[str, Any]]) -> Callable[[Any], dict[str, Any]]:
    """Let one unit fail without discarding a paper's other, paid-for results.

    A failed call is recorded in the output and counted in the report, rather
    than losing the thirty-nine findings that worked.
    """
    def attempt(item: Any) -> dict[str, Any]:
        try:
            return work(item)
        except Exception as exc:  # noqa: BLE001 - recorded, then reported
            print(f"      ERROR {exc}", flush=True)
            return on_error(item, str(exc))
    return attempt


def stage_metadata(run: Run, prompts: support.Prompts, stage: int,
                   caller: support.ModelCaller, info: dict[str, Any]) -> dict[str, Any]:
    """What every stage output stores: model, prompt version, schema, run date."""
    return {
        "stage": stage,
        "stage_title": prompts.stage(stage).title,
        "ran_at": now(),
        "model": caller.model,
        "effort": run.config.get("effort"),
        "temperature": info.get("temperature", run.config.get("temperature")),
        "prompt_version": prompts.version,
        "prompts_file": str(prompts.source.resolve()),
        "camo_schema": run.config.get("schema"),
        "camo_schema_version": run.config.get("schema_version"),
        "structured_output": getattr(caller, "structured", None),
        **{k: v for k, v in info.items() if k not in ("temperature",)},
    }


def show_prompt(label: str, system: str, user: str,
                structured: bool | None = False) -> None:
    enforced = ("schema enforced by the API" if structured
                else "schema in the prompt only" if structured is False
                else "schema in the prompt; enforcement not checked in a dry run")
    print(f"\n----- {label}: system prompt ({len(system):,} chars, {enforced}) -----")
    print(elide(system))
    print(f"\n----- {label}: user message ({len(user):,} chars) -----")
    print(elide(user))
    print("-" * 60 + "\n")


def elide(text: str, head: int = 1200, tail: int = 700) -> str:
    """Keep the start and the end: the output schema sits at the end."""
    if len(text) <= head + tail:
        return text
    return (text[:head] + f"\n\n[... {len(text) - head - tail:,} chars elided ...]\n\n"
            + text[-tail:])


def build_caller(args: argparse.Namespace, run: Run) -> support.ModelCaller:
    if args.mock:
        from apps.interstitial.engine import schema_test_mock
        return schema_test_mock.caller()
    # `extract --revalidate` only re-runs code checks, so it needs no credentials.
    # With `run` the later stages still call the API, so it does.
    if args.dry_run or (args.revalidate and args.command == "extract"):
        return support.DryRunCaller(args.model)

    # An OpenAI-compatible endpoint (vLLM, LiteLLM, Ollama, a hosted gateway).
    if args.base_url:
        key = "ollama" if args.backend == "ollama" else os.environ.get(args.api_key_env)
        if not key:
            raise SystemExit(
                f"No credentials found. --base-url needs the key in ${args.api_key_env} "
                f"- in PowerShell:\n"
                f'  $env:{args.api_key_env} = "..."\n'
                "Pass --api-key-env to read a different variable, or --dry-run to "
                "assemble the prompts without calling the API."
            )
        try:
            import openai
        except ImportError as exc:  # noqa: F841 - message is the point
            raise SystemExit(
                "--base-url needs the openai package: pip install 'openai>=1.0'"
            ) from exc
        # timeout=None leaves the SDK's own default in place.
        extra = {"timeout": args.timeout} if args.timeout else {}
        return support.OpenAICompatCaller(
            client=openai.OpenAI(base_url=args.base_url, api_key=key, **extra),
            model=args.model,
            max_tokens=args.max_tokens or 0,
            effort=None,          # no equivalent; --effort is reported as ignored
            temperature=args.temperature,
            structured=args.structured_output,
            thinking=args.thinking,
            backend=args.backend,
        )

    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        raise SystemExit(
            "No credentials found. Set ANTHROPIC_API_KEY first - in PowerShell:\n"
            '  $env:ANTHROPIC_API_KEY = "sk-ant-..."\n'
            "Or pass --base-url for an OpenAI-compatible endpoint, or --dry-run to "
            "assemble the prompts without calling the API."
        )
    import anthropic

    return support.ModelCaller(
        client=anthropic.Anthropic(**({"timeout": args.timeout} if args.timeout else {})),
        model=args.model,
        max_tokens=args.max_tokens or 0,
        effort=args.effort,
        temperature=args.temperature,
        structured=args.structured_output,
    )


class StageCaller:
    """Gives each stage its own model and max_tokens, over one client and tally."""

    def __init__(self, caller: support.ModelCaller, override: int | None,
                 models: dict[str, str], vocab_max_tokens: int = 16000) -> None:
        self.caller = caller
        self.base_model = caller.model
        self.override = override
        self.models = models
        self.vocab_max_tokens = vocab_max_tokens

    def __getattr__(self, name: str) -> Any:
        return getattr(self.caller, name)

    def model_for(self, stage: str) -> str:
        key = "vocab" if stage.startswith("vocab_") else stage
        return self.models.get(key) or self.base_model

    def call(self, stage: str, system: str, user: str, schema: dict[str, Any],
             label: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
        ceiling = self.vocab_max_tokens if stage.startswith("vocab_") else STAGE_MAX_TOKENS.get(stage, 32000)
        self.caller.max_tokens = self.override or ceiling
        self.caller.model = self.model_for(stage)
        return self.caller.call(stage, system, user, schema, label)


# --------------------------------------------------------------------------- #
# init                                                                        #
# --------------------------------------------------------------------------- #

def init_run(args: argparse.Namespace, prompts: support.Prompts) -> Run:
    run = Run(args.run_dir)
    if run.exists():
        run.load()
    else:
        run.dir.mkdir(parents=True, exist_ok=True)
        run.config = {"created": now(), "papers": []}

    if not args.schema.is_file():
        raise SystemExit(
            f"CAMO schema not found: {args.schema}\nPass --schema <causalmosaic_*.yaml>."
        )
    camo = support.CamoSchema(args.schema)

    papers = run.papers
    if args.papers:
        papers = collect_papers(args.papers, Path.cwd(), args.batch_size, papers)

    run.config.update({
        "run_dir": str(run.dir.resolve()),
        "schema": str(args.schema.resolve()),
        "schema_version": camo.version,
        "schema_name": camo.name,
        "prompts": str(args.prompts.resolve()),
        "prompt_version": prompts.version,
        "model": args.model,
        # Which API served the run. Kept with it because a run directory pins
        # its config, and fits from two different models must never be pooled.
        "api": "openai-compatible" if args.base_url else "anthropic",
        "base_url": args.base_url,
        "backend": args.backend,
        "thinking": bool(args.base_url and args.thinking),
        "effort": args.effort,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "stage_max_tokens": STAGE_MAX_TOKENS,
        "timeout": args.timeout,
        "batch_size": args.batch_size,
        "keep_references": args.keep_references,
        "papers": [asdict(p) for p in papers],
        "with_vocab": args.with_vocab,
    })

    # The digest is what the fit stage sees of CAMO; keep the exact text with the run.
    digest = camo_digest.build_digest(str(args.schema))
    run.digest_path.write_text(digest, encoding="utf-8")
    run.config["digest_chars"] = len(digest)

    if not run.gaps_path.is_file():
        write_json(run.gaps_path, seed_gaps(prompts))
    run.papers_dir.mkdir(parents=True, exist_ok=True)
    run.batches_dir.mkdir(parents=True, exist_ok=True)
    run.save()
    return run


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #

def add_common(parser: argparse.ArgumentParser, here: Path) -> None:
    parser.add_argument("run_dir", type=Path, help="run directory (created if new)")
    parser.add_argument("--schema", type=Path,
                        default=here.parent / "gold_set" / "causalmosaic_0.9.0.yaml",
                        help="the schema under test")
    parser.add_argument("--prompts", type=Path,
                        default=here / "schema_test_mode_prompts.md",
                        help="stage prompts and seed gap types")
    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help="model for the stages that have no override")
    for stage, why in (("extract", "stage 1, reading the paper"),
                       ("fit", "stage 2, the measurement"),
                       ("label", "stage 3, classifying residue"),
                       ("roundtrip", "stage 4, comparing two sentences"),
                       ("vocab", "vocabulary decomposition and reconciliation")):
        parser.add_argument(f"--model-{stage}", default=None,
                            help=f"model for {why}"
                                 + (f" (default {STAGE_MODELS[stage]})"
                                    if stage in STAGE_MODELS else ""))
    parser.add_argument("--effort", default="high",
                        choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument("--temperature", type=float, default=0.0,
                        help="dropped automatically if the model will not take it")
    parser.add_argument("--max-tokens", type=int, default=None,
                        help="one ceiling for every stage (default: per-stage, see "
                             "STAGE_MAX_TOKENS)")
    parser.add_argument("--timeout", type=float, default=None,
                        help="seconds to wait for one model call (default: the SDK's "
                             "own, 600s). A token ceiling the backend cannot reach "
                             "inside this window is a timeout, not a truncation: at "
                             "the ~10 tok/s of a 31B model on one local GPU, 600s "
                             "buys under 6,000 output tokens, so a long extraction "
                             "needs this raised rather than --max-tokens lowered")
    parser.add_argument("--papers", nargs="+", default=None,
                        help="PDFs, a glob, or a .csv/.json manifest with a pdf column")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help="papers per batch, for stage 3 and saturation")
    parser.add_argument("--label-chunk-size", type=int, default=LABEL_CHUNK_SIZE,
                        help="residue items per stage 3 call. The answer carries one "
                             "object per item, so a whole batch in one call overflows "
                             "max_tokens; chunks run in sequence and share gap types")
    parser.add_argument("--paper", dest="only", nargs="+", default=None,
                        help="limit this command to these paper ids")
    parser.add_argument("--limit", type=int, default=None,
                        help="fit only the first N findings per paper (for a pilot)")
    parser.add_argument("--concurrency", type=int, default=4,
                        help="parallel requests within a stage")
    parser.add_argument("--force", action="store_true",
                        help="redo work that already has an output file")
    parser.add_argument("--revalidate", action="store_true",
                        help="re-run the stage 1 span check and guardrails over "
                             "findings already extracted, and rewrite them; no API "
                             "call. Use after changing --sections or a threshold")
    parser.add_argument("--retry-errors", action="store_true",
                        help="re-run only the stage 2 fits whose call failed, keeping "
                             "the ones that worked")
    parser.add_argument("--fit-missing", action="store_true",
                        help="fit findings that are in scope but have no fit yet - "
                             "after retuning the guardrails brought more into scope - "
                             "keeping the fits already paid for")
    parser.add_argument("--refresh-conversion", action="store_true")
    parser.add_argument("--heading-levels", choices=HEADING_MODES, default="flat",
                        help="where section nesting comes from; each mode caches "
                             "to its own <paper>.docling.*.md")
    parser.add_argument("--keep-references", action="store_true")
    parser.add_argument("--sections", default=",".join(DEFAULT_SECTIONS),
                        help="comma-separated DocumentSectionEnum keys whose findings "
                             "are worth fitting, or 'all'. The whole article is sent to "
                             "the model either way; this decides what gets fitted")
    parser.add_argument("--keep-unverified-spans", action="store_true",
                        help="fit findings whose quoted span is not in the article "
                             "(off by default: the quote could not be checked)")
    parser.add_argument("--drop-duplicates", action="store_true",
                        help="also hold back findings that nearly repeat an earlier one "
                             "(flagged either way)")
    parser.add_argument("--duplicate-threshold", type=float, default=DUPLICATE_THRESHOLD,
                        help="similarity at which two findings are called near-duplicates")
    parser.add_argument("--digest-in-user", action="store_true",
                        help="keep the CAMO digest in the user turn, where the "
                             "prompts file puts it, instead of the cached system "
                             "prompt. The same text to the model, several times "
                             "the cost")
    parser.add_argument("--no-linkml", action="store_true",
                        help="skip the CausalGraph validation check")
    parser.add_argument("--base-url", default=None,
                        help="an OpenAI-compatible endpoint to use instead of the "
                             "Anthropic API, e.g. https://host/v1 for vLLM, LiteLLM "
                             "or Ollama. The model name is whatever that server "
                             "serves (GET /v1/models lists them)")
    parser.add_argument("--backend", choices=("openai", "ollama"), default="openai",
                        help="Ollama needs no API key and uses reasoning_effort to control thinking")
    parser.add_argument("--with-vocab", action="store_true",
                        help="after round trip, reconcile findings with EcoSKOS and ontologies; write vocab/review.tsv")
    parser.add_argument("--vocab-repo", type=Path, default=None,
                        help="CAMO checkout containing vocab/build_vocab.py (default: schema directory)")
    parser.add_argument("--vocab-max-tokens", type=int, default=16000,
                        help="vocabulary-stage output ceiling; --max-tokens overrides it")
    parser.add_argument("--api-key-env", default="BRINE_API_KEY",
                        help="environment variable holding the key for --base-url "
                             "(default BRINE_API_KEY); ignored without --base-url")
    parser.add_argument("--thinking", action="store_true",
                        help="with --base-url, leave the model's thinking mode on. "
                             "Off by default: a hybrid-reasoning model charges its "
                             "reasoning against max_tokens, and one measured here "
                             "spent the whole budget thinking and returned no answer. "
                             "If you turn it on, raise --max-tokens to match")
    parser.add_argument("--structured-output", action="store_true",
                        help="also send each stage's output schema as a "
                             "structured-output format, so the API enforces the shape. "
                             "Off by default: a stage whose schema accepts any object "
                             "(stage 2's camo_record) is never enforced, because that "
                             "would allow only an empty one")
    parser.add_argument("--dry-run", action="store_true",
                        help="assemble and show the prompts; make no API call")
    parser.add_argument("--mock", action="store_true",
                        help="run the pipeline against canned responses, to test the "
                             "plumbing offline; never a result")
    parser.add_argument("--seed", type=int, default=20261101,
                        help="seed for the 10%% agreement sample")


PAPER_SUFFIXES = (".pdf", ".csv", ".json")


def looks_like_paper(value: str) -> bool:
    return (value.lower().endswith(PAPER_SUFFIXES)
            or any(c in value for c in "*?[")
            or Path(value).is_file())


def repair_hint(argv: list[str]) -> str | None:
    """Rebuild the command with the run directory first, when --papers ate it.

    `--papers` and `--paper` take lists, so anything after them is swallowed,
    including the run directory. argparse reports only "the following arguments
    are required: run_dir", which does not say why.

    Only `--papers` is repaired, because its values are file-shaped and a run
    directory is not. `--paper` takes paper ids, which look exactly like a
    directory name, so there is nothing to tell them apart by and the caller
    gets the general advice instead of a wrong guess.
    """
    if "--papers" not in argv:
        return None
    start = argv.index("--papers") + 1
    end = start
    while end < len(argv) and not argv[end].startswith("-"):
        end += 1
    swallowed = argv[start:end]
    strays = [v for v in swallowed if not looks_like_paper(v)]
    kept = [v for v in swallowed if v not in strays]
    if not strays or not kept:
        return None
    # The last thing that is not a paper is almost always the run directory.
    fixed = [argv[0], strays[-1], *argv[1:start], *kept, *argv[end:]]
    return "python manage.py interstitial schema_test " + " ".join(fixed)


class StageParser(argparse.ArgumentParser):
    """Explains the one mistake this CLI invites, instead of only naming it."""

    def error(self, message: str) -> None:  # type: ignore[override]
        # Only the stage commands take --papers; `gaps list` and the rest get
        # argparse's own message.
        if "run_dir" not in message or "--papers" not in self._option_string_actions:
            super().error(message)
        argv = sys.argv[1:]
        self.print_usage(sys.stderr)
        lines = [
            f"{self.prog}: error: no run directory given.",
            "",
            "The run directory comes first. --papers and --paper take lists, so "
            "anything",
            "after them is read as another value. `run_dir` in the usage line is a "
            "placeholder",
            "for the directory name you want, not a word to type.",
        ]
        hint = repair_hint(argv)
        if hint:
            lines += ["", "You probably meant:", "", "  " + hint]
        elif self.prog.endswith(" run"):
            lines += ["", f"  python {self.prog} <run-dir> --papers <pdf> [<pdf> ...]"]
        else:
            lines += ["", f"  python {self.prog} <run-dir>",
                      "", "Only `run` takes --papers; the other commands read the "
                      "paper list from the run."]
        print("\n".join(lines), file=sys.stderr)
        raise SystemExit(2)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Test whether CAMO can represent the findings in a corpus.",
    )
    subs = parser.add_subparsers(dest="command", required=True, parser_class=StageParser)
    for name, help_text in (
        ("run", "every stage, in order, resuming what is done"),
        ("extract", "stage 1: findings from each paper"),
        ("fit", "stage 2: fit each finding to CAMO and record the residue"),
        ("label", "stage 3: consolidate residue into gap types"),
        ("roundtrip", "stage 4: render fitted records and grade what was lost"),
        ("vocab", "stage 5: reconcile saved findings with EcoSKOS and external ontologies"),
        ("report", "the code-only steps: fit rates, gaps, saturation, round trip"),
    ):
        add_common(subs.add_parser(name, help=help_text), here)
    subs.choices["label"].add_argument("--batch", type=int, default=None,
                                       help="label one batch, even if already labelled")

    gaps = subs.add_parser("gaps", help="review and apply a person's gap-type decisions")
    gaps_subs = gaps.add_subparsers(dest="gaps_command", required=True)
    for name, help_text in (("list", "show gap types and waiting decisions"),
                            ("apply", "apply the decisions in a batch's decisions file")):
        sub = gaps_subs.add_parser(name, help=help_text)
        sub.add_argument("run_dir", type=Path)
        sub.add_argument("--batch", type=int, default=None)

    args = parser.parse_args(argv)
    if args.command != "gaps" and args.backend == "ollama" and not args.base_url:
        parser.error("--backend ollama requires --base-url")
    return args


def vocab_repository(run: Run, args: argparse.Namespace) -> Path:
    """Fail before model calls if the optional vocabulary stage cannot run."""
    schema = Path(run.config["schema"])
    repo = (args.vocab_repo or schema.parent).resolve()
    for relative in ("vocab/build_vocab.py", "vocab/ecoskos_terms.tsv", "causalmosaic.yaml"):
        if not (repo / relative).is_file():
            raise RuntimeError(f"Vocabulary stage needs {repo / relative}; pass --vocab-repo <CAMO checkout>")
    if schema.read_bytes() != (repo / "causalmosaic.yaml").read_bytes():
        raise RuntimeError("Vocabulary repository schema differs from the schema under test; "
                           "use a matching checkout so decomposition and fitting use the same schema")
    return repo


def stage5_vocab(run: Run, caller: StageCaller, papers: list[Paper],
                 args: argparse.Namespace) -> None:
    """Curate a sidecar vocabulary; never rewrite fits or the canonical TSV."""
    from apps.interstitial.engine import vocab_helper

    output = run.dir / "vocab"
    repo = vocab_repository(run, args)
    if args.dry_run or args.mock:
        mode = "dry-run" if args.dry_run else "mock"
        print(f"[5] vocabulary {mode}: would read saved findings and write {output / 'review.tsv'}; no lookups")
        run.config["vocabulary"] = {"status": "skipped_" + mode, "output": str(output.resolve())}
        run.save()
        return
    paths = [run.findings(p) for p in papers]
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise RuntimeError("Extract findings before vocabulary reconciliation: " + ", ".join(missing))
    if not paths:
        raise RuntimeError("No papers selected for vocabulary reconciliation")
    options = ["run", *[str(p.resolve()) for p in paths], "-o", str(output.resolve()),
               "--repo", str(repo), "--model", caller.model_for("vocab"),
               "--effort", args.effort, "--max-tokens", str(args.max_tokens or args.vocab_max_tokens),
               "--temperature", str(args.temperature), "--backend", args.backend,
               "--api-key-env", args.api_key_env]
    if args.base_url:
        options.extend(["--base-url", args.base_url])
    if args.timeout:
        options.extend(["--timeout", str(args.timeout)])
    if args.thinking:
        options.append("--thinking")
    helper_args = vocab_helper.parse_args(options)
    status = {"status": "running", "output": str(output.resolve()), "repo": str(repo),
              "model": caller.model_for("vocab"), "started": now(),
              "papers": [p.paper_id for p in papers]}
    run.config["vocabulary"] = status
    run.save()
    print(f"[5] vocabulary: {len(paths)} papers -> {output / 'review.tsv'}", flush=True)
    try:
        result = vocab_helper.run(helper_args, caller=caller)
        if result:
            raise RuntimeError(f"Vocabulary helper exited with status {result}")
    except Exception as exc:
        status.update(status="failed", error=str(exc), finished=now())
        run.save()
        raise RuntimeError(f"Vocabulary stage failed: {exc}") from exc
    status.update(status="complete", review=str((output / "review.tsv").resolve()), finished=now())
    run.save()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.command == "gaps":
        run = Run(args.run_dir)
        run.load()
        if args.gaps_command == "list":
            gaps_list(run)
        else:
            gaps_apply(run, args.batch)
        return 0

    args.sections = () if args.sections.strip().lower() == "all" else tuple(
        part.strip() for part in args.sections.split(",") if part.strip())

    prompts = support.parse_prompts(args.prompts)
    run = init_run(args, prompts) if args.command == "run" else existing_run(args)
    camo = support.CamoSchema(Path(run.config["schema"]))
    digest = run.digest_path.read_text(encoding="utf-8")
    papers = selected_papers(run, args.only)
    if args.command == "vocab" or (args.command == "run" and args.with_vocab):
        vocab_repository(run, args)

    print(f"schema-test {args.command}: {run.dir}")
    print(f"  CAMO {run.config['schema_name']} {run.config['schema_version']} "
          f"({run.config['digest_chars']:,} chars of digest), prompts "
          f"{prompts.version}, {len(papers)} paper(s)"
          f"{' [MOCK]' if args.mock else ''}")

    if args.command == "report":
        report = reporting.build(run, camo, args.seed)
        return 1 if any(report["errors"].values()) else 0

    # STAGE_MODELS swaps a cheaper Claude in for the two bulk stages. That is a
    # statement about Anthropic's price list, not about stages, so it does not
    # carry to another backend: sending "claude-sonnet-5-5" to an OpenAI-
    # compatible endpoint just fails on an unserved model name. An explicit
    # --model-label or --model-roundtrip still wins either way.
    stage_defaults = {} if args.base_url else STAGE_MODELS
    models = {stage: getattr(args, f"model_{stage}") or stage_defaults.get(stage)
              for stage in ("extract", "fit", "label", "roundtrip", "vocab")}
    caller = StageCaller(build_caller(args, run), args.max_tokens, models, args.vocab_max_tokens)
    run.config["stage_models"] = {s: caller.model_for(s) for s in models}
    print("  models: " + ", ".join(f"{s} {caller.model_for(s)}" for s in models))
    stages = {
        "extract": lambda: stage1_extract(run, caller, prompts, papers, args),
        "fit": lambda: stage2_fit(run, caller, prompts, papers, args, camo, digest),
        "label": lambda: stage3_label(run, caller, prompts, args),
        "roundtrip": lambda: stage4_roundtrip(run, caller, prompts, papers, args, camo),
        "vocab": lambda: stage5_vocab(run, caller, papers, args),
    }
    order = ([name for name in stages if name != "vocab" or args.with_vocab]
             if args.command == "run" else [args.command])
    for name in order:
        try:
            stages[name]()
        finally:
            # A stage that raises has still spent money; record it before the
            # exception leaves, or the run forgets what it paid for.
            save_usage(run, caller)

    usage = caller.usage_report()
    if usage:
        print("\nTokens this invocation")
        for stage, totals in usage.items():
            print(f"  {stage:<10} {totals['calls']:>4} calls  "
                  f"in {totals['input_tokens']:>9,}  out {totals['output_tokens']:>8,}  "
                  f"cache-read {totals['cache_read_input_tokens']:>9,}"
                  f"{'  (' + str(totals['repairs']) + ' repairs)' if totals['repairs'] else ''}")

    if args.command == "run" and not args.dry_run:
        report = reporting.build(run, camo, args.seed)
        return 1 if any(report["errors"].values()) else 0
    return 0


def save_usage(run: Run, caller: Any) -> None:
    """Write token counts to run.json as they accumulate.

    Called after every stage, including one that raised: a stage that failed has
    still been paid for, and the first real run lost the record of two stages
    because this only happened on a clean finish. `usage_report` is cumulative
    over the invocation, so it is added to the totals this invocation started
    with rather than to the running total, which would count it twice.
    """
    report = getattr(caller, "usage_report", lambda: {})()
    if not report:
        return
    baseline = run.usage_baseline
    merged = {stage: dict(totals) for stage, totals in baseline.items()}
    for stage, totals in report.items():
        before = baseline.get(stage, {})
        merged[stage] = {k: before.get(k, 0) + v for k, v in totals.items()}
    run.config["usage"] = merged
    run.config["usage_note"] = ("cumulative over every invocation in this run "
                                "directory, including stages that failed")
    run.save()


def existing_run(args: argparse.Namespace) -> Run:
    run = Run(args.run_dir)
    run.load()
    if args.papers:
        print("      note: --papers only adds papers on the `run` command; ignoring it")
    if not run.digest_path.is_file():
        raise SystemExit(f"{run.digest_path} is missing; re-run `run` to rebuild it")
    return run


def cli() -> int:
    """Report a stage failure as a message, not a traceback.

    A failed stage is usually a prompt or a model problem, not a bug in the
    tool, and the stack tells the reader nothing. Everything already done stays
    on disk, so the fix is to re-run the stage.
    """
    try:
        return main()
    except RuntimeError as exc:
        print(f"\nstopped: {exc}", file=sys.stderr)
        print("Nothing already written is lost; re-run the stage to continue.",
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; re-run the stage to continue.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(cli())
