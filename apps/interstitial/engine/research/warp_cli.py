"""WARP annotation from the command line: the web app's pipeline, without the browser.

A paper is a directory holding `state.json` and `article.pdf`, the same
layout as a web paper (`web_data/<id>/`), so a paper can move between the two.
Each command does one thing, and the states stay separate: a model response
is not a fit, a fit is not a verified sentence, and neither is an accepted,
valid annotation.

    python manage.py interstitial warp_cli extract paper.pdf --out papers/ --predicate-group causal --model spark-gemma
    python manage.py interstitial warp_cli verify papers/<id> --finding f1 f2          (or --all-exact)
    python manage.py interstitial warp_cli fit papers/<id> --model spark-gemma
    python manage.py interstitial warp_cli accept papers/<id> --finding f1 --reviewer "A. Reviewer"
    python manage.py interstitial warp_cli validate papers/<id>
    python manage.py interstitial warp_cli report papers/<id>
    python manage.py interstitial warp_cli export papers/<id> --out exports/
    python manage.py interstitial warp_cli align papers/<id> --model spark-gemma     (semantic alignments)
    python manage.py interstitial warp_cli judge papers/<id> --judge-model claude-sonnet  (a second model's verdict)
    python manage.py interstitial warp_cli cnl "[a] OBSERVED CAUSES [b] ."           (controlled language)
    python manage.py interstitial warp_cli parse papers/                             (dependency parse, no model)
    python manage.py interstitial warp_cli patterns papers/ --level dependency       (recurring structures)
    python manage.py interstitial warp_cli discover papers/ --out discovery/         (families, saturation)
    python manage.py interstitial warp_cli induce papers/ --add rules.yaml            (propose rules, no model)
    python manage.py interstitial warp_cli rules rules.yaml --promote rule:dependency:0001 --to experimental
    python manage.py interstitial warp_cli apply-rules papers/ --library rules.yaml   (run them, no model)
    python manage.py interstitial warp_cli evaluate papers/ --library rules.yaml --out evaluation/
    python manage.py interstitial warp_cli corpus papers/* --out corpus/            (the parallel corpus, JSONL)
    python manage.py interstitial warp_cli cover papers/<id> --list no_findings_reported
    python manage.py interstitial warp_cli cover papers/<id> --status confirmed_absent --unit txt:...../s2/p1
    python manage.py interstitial warp_cli fit-run schema-test-run/ --model spark-gemma [--limit 5]

`--model` names a profile in web_models.yaml. `--mock` replaces the model and
the terminology service with offline fixtures (mechanics only, never a
result). The legacy CAMO commands (extract_findings.py, schema_test.py) are
unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from apps.interstitial.engine import (
    corpus,
    corpus_align,
    corpus_export,
    corpus_parse,
    corpus_patterns,
    paths,
    review_state,
    warp_export,
    warp_extract,
    warp_judge,
    warp_pipeline,
)
from apps.warp.core import paths as warp_paths
from apps.warp.core import warp_snapshot, warp_validate


def write_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def read_state(directory: Path) -> dict[str, Any]:
    path = directory / "state.json"
    if not path.is_file():
        raise SystemExit(f"{directory} is not a paper directory (no state.json)")
    state = review_state.upgrade(json.loads(path.read_text(encoding="utf-8")))
    if review_state.annotation_kind(state) != "warp":
        raise SystemExit(f"{directory} is a legacy CAMO paper; use the CAMO commands or migrate_camo.py")
    return state


def read_any_state(directory: Path) -> dict[str, Any]:
    """A paper's state whatever kind of annotation it holds.

    The corpus-level layers - the canonical text, the parse, the patterns, the
    discovery analysis - do not care whether a paper was annotated into WARP or
    into CAMO, so the commands that only read those do not apply the WARP-only
    guard that `read_state` does.
    """
    path = directory / "state.json"
    if not path.is_file():
        raise SystemExit(f"{directory} is not a paper directory (no state.json)")
    return review_state.upgrade(json.loads(path.read_text(encoding="utf-8")))


def save_state(directory: Path, state: dict[str, Any]) -> None:
    state["updated"] = review_state.now()
    state["version"] = state.get("version", 0) + 1
    for finding in state.get("findings") or []:
        review_state.strip_freshness(finding)
    write_json(directory / "state.json", state)


def load_profile(args: argparse.Namespace) -> dict[str, Any]:
    if args.mock:
        return {"backend": "mock", "model": "mock-model", "label": "offline fixture"}
    config = yaml.safe_load(Path(args.models).read_text(encoding="utf-8"))
    key = args.model or (config.get("defaults") or {}).get("annotate")
    if key not in (config.get("models") or {}):
        raise SystemExit(f"--model must name a profile in {args.models}: {', '.join(config.get('models') or [])}")
    return dict(config["models"][key])


NO_JUDGE = "none"


def load_judge_profile(args: argparse.Namespace) -> dict[str, Any] | None:
    """The model that judges the work, or None when nothing should judge it.

    `--judge-model none` turns judging off; without the flag the models file's
    `defaults.judge` decides, which is also `none` unless it was configured.
    A judge is never required: every command runs without one.
    """
    key = getattr(args, "judge_model", None)
    if args.mock:
        return None if key == NO_JUDGE else {"backend": "mock", "model": "mock-judge",
                                             "label": "offline fixture judge"}
    config = yaml.safe_load(Path(args.models).read_text(encoding="utf-8"))
    if key is None:
        key = (config.get("defaults") or {}).get("judge", NO_JUDGE)
    if key in (None, NO_JUDGE):
        return None
    if key not in (config.get("models") or {}):
        raise SystemExit(f"--judge-model must name a profile in {args.models} or {NO_JUDGE!r}: "
                         f"{', '.join(config.get('models') or [])}")
    return dict(config["models"][key])


def judge_caller_for(args: argparse.Namespace, profile: dict[str, Any]) -> Any:
    """The judge's own caller. A judgement reads one sentence or one fit, not
    the article, so it is given the annotation token budget."""
    if args.mock:
        from tests.interstitial import warp_mock
        return warp_mock.caller()
    from apps.interstitial.engine.web_pipeline import make_caller
    return make_caller(profile, "annotate")


def caller_for(args: argparse.Namespace, profile: dict[str, Any], step: str) -> Any:
    if args.mock:
        from tests.interstitial import warp_mock
        return warp_mock.caller()
    from apps.interstitial.engine.web_pipeline import make_caller
    return make_caller(profile, step)


def gateway_for(args: argparse.Namespace) -> Any:
    if args.mock:
        from tests.interstitial import warp_mock
        return warp_mock.Gateway()
    return None


# --- commands --------------------------------------------------------------------------

def cmd_extract(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    from apps.interstitial.engine import web_pipeline
    from apps.interstitial.engine.extract_findings import (
        conversion_path,
        convert_pdf,
        document_title,
        section_depths,
        section_overview,
        split_sections,
    )
    pipeline.schema.group(args.predicate_group)
    profile = load_profile(args)
    status = 0
    for pdf in args.pdfs:
        pdf = Path(pdf)
        identifier = hashlib.sha256(pdf.read_bytes()).hexdigest()[:32]
        directory = Path(args.out) / identifier
        if (directory / "state.json").is_file() and not args.force:
            print(f"{pdf.name}: already extracted in {directory} (--force to redo; reviews would be lost)")
            continue
        directory.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdf, directory / "article.pdf")
        markdown = convert_pdf(directory / "article.pdf",
                               conversion_path(directory / "article.docling.md", args.heading_levels),
                               heading_levels=args.heading_levels)
        sections, depths = split_sections(markdown), section_depths(markdown)
        overview = section_overview(sections, depths)
        scope = None if args.sections == "all" else tuple(args.sections.split(","))
        source = (web_pipeline.lookup_source(directory, markdown, sections) if not args.offline else
                  {"record": {}, "provenance": {}, "warnings": ["no bibliographic lookup (--offline)"]})
        citation = web_pipeline.web_source.citation(source.get("record") or {}) or document_title(sections) \
            or pdf.stem
        state = review_state.new_state(identifier, pdf.name, schema={"kind": "warp",
                                                                     "dependency": pipeline.provenance()},
                                       models={"extract": args.model or "default", "annotate": args.model or "default"},
                                       conversion=args.heading_levels)
        state.update(busy=False, message="Extracted on the command line.", sections=overview,
                     converted_with=args.heading_levels, source_document=source, citation=citation,
                     predicate_group=args.predicate_group, predicate_group_locked=True)
        if args.dry_run:
            print(f"{pdf.name}: {len(sections)} sections; nothing sent (--dry-run)")
            continue
        try:
            result = warp_extract.run(caller_for(args, profile, "extract"), markdown, sections, depths, None,
                                      citation, label=identifier, scope=scope, conversion=args.heading_levels,
                                      predicate_group=args.predicate_group, schema=pipeline.schema,
                                      prompts=pipeline.prompts)
        except Exception as exc:  # recorded, then the next paper
            print(f"{pdf.name}: extraction failed: {exc}", file=sys.stderr)
            status = 1
            continue
        result["extraction"]["model"] = profile
        state.update(findings=result["findings"], extraction=result["extraction"])
        registered = corpus.register_extraction(state, directory)
        save_state(directory, state)
        judge = load_judge_profile(args)
        if judge is not None:
            # After the sentences are saved: a judge that fails costs its own
            # calls and never the extraction. Nothing acts on a verdict.
            report = warp_judge.run(judge_caller_for(args, judge), state, judge_model=judge,
                                    schema=pipeline.schema, prompts=pipeline.judge_prompts,
                                    progress=lambda message: print("  " + message, flush=True))
            state["extraction_judgement"] = report
            save_state(directory, state)
            print("  " + warp_judge.summary_line(report))
        coverage = result["extraction"]["coverage"]
        print(f"{pdf.name}: {coverage['findings']} findings ({coverage['by_topic']}); "
              f"{coverage['excluded']} out of scope -> {directory}")
        print(f"  corpus {registered['run_id']}: {registered['passages']} source passages"
              + (f", {registered['unplaced_quotations']} quotation(s) not found in the article"
                 if registered["unplaced_quotations"] else ""))
    return status


def cmd_verify(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    directory = Path(args.paper)
    state = read_state(directory)
    chosen = set(args.finding or [])
    changed = 0
    for finding in state["findings"]:
        if args.all_exact:
            take = (finding.get("checks") or {}).get("span_status") == "exact" and \
                not (finding.get("checks") or {}).get("excluded")
        else:
            take = finding["finding_id"] in chosen
        decision = "ignored" if args.ignore else "verified"
        if take and finding.get("review") != decision:
            finding["review"] = decision
            corpus.log_revision(finding, action=decision, agent="human",
                                by=getattr(args, "reviewer", None) or "command line",
                                status=corpus.sentence_review_status(decision))
            changed += 1
    save_state(directory, state)
    print(f"{changed} sentence(s) marked {'ignored' if args.ignore else 'verified'}. "
          "Verification is about wording; annotations still need acceptance.")
    return 0


def cmd_fit(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    directory = Path(args.paper)
    state = read_state(directory)
    profile = load_profile(args)
    if getattr(args, "groups", None):
        raise ValueError("Choose --predicate-group during extraction; groups cannot change during fitting.")
    state["models"]["annotate"] = args.model or state["models"].get("annotate")
    context = pipeline.context(state, profile)
    chosen = set(args.finding or [])
    todo = [f for f in state["findings"] if (not chosen or f["finding_id"] in chosen)
            and (review_state.needs_fit(state, f, context) or (args.refit and f.get("review") == "verified"))]
    if not todo:
        print("Nothing to fit: verified sentences are current (use --refit to fit them again).")
    caller = caller_for(args, profile, "annotate") if todo else None
    failures = 0
    for finding in todo:
        print(f"fitting {finding['finding_id']} ...", flush=True)
        envelope = pipeline.annotate_finding(directory, state, finding, profile, caller,
                                             gateway=gateway_for(args))
        if envelope.get("error") and isinstance(finding.get("annotation"), dict) and \
                not finding["annotation"].get("error"):
            finding["annotation"].setdefault("failed_attempts", []).append(
                {"at": review_state.now(), "error": envelope["error"]})
        else:
            finding["annotation"] = envelope
        failures += bool(envelope.get("error"))
        save_state(directory, state)  # after every finding: nothing is lost to a later failure
    judge = load_judge_profile(args)
    if judge is not None and todo:
        report = warp_judge.run_annotations(
            judge_caller_for(args, judge), state, judge_model=judge,
            findings=[f["finding_id"] for f in todo], prompts=pipeline.judge_prompts,
            progress=lambda message: print("  " + message, flush=True))
        state["annotation_judgement"] = report
        save_state(directory, state)
        print(warp_judge.summary_line(report))
    state["assembly"] = pipeline.assemble(state, profile=profile, workdir=directory)
    save_state(directory, state)
    return cmd_report(args, pipeline) or (1 if failures else 0)


def cmd_judge(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """A second model's verdict on the sentences and on the annotations.

    Reads work that already exists and writes only judgements: no sentence, no
    review decision and no fragment is changed here, and a verdict accepts
    nothing. Exits 1 when a judging call failed, never because of a verdict.
    """
    directory = Path(args.paper)
    state = read_state(directory)
    judge = load_judge_profile(args)
    if judge is None:
        raise SystemExit("Name a judge with --judge-model (or set defaults.judge in the models "
                         "file); 'none' turns judging off, which leaves nothing to do.")
    caller = judge_caller_for(args, judge)
    findings = args.finding or None
    failures = 0
    if args.stage in ("extraction", "both"):
        report = warp_judge.run(caller, state, findings=findings, refresh=args.refresh,
                                judge_model=judge, schema=pipeline.schema,
                                prompts=pipeline.judge_prompts,
                                progress=lambda message: print("  " + message, flush=True))
        state["extraction_judgement"] = report
        save_state(directory, state)  # after each stage: a later failure loses nothing
        print(warp_judge.summary_line(report))
        failures += report["failed"]
    if args.stage in ("annotation", "both"):
        report = warp_judge.run_annotations(caller, state, findings=findings, refresh=args.refresh,
                                            judge_model=judge, prompts=pipeline.judge_prompts,
                                            progress=lambda message: print("  " + message, flush=True))
        state["annotation_judgement"] = report
        save_state(directory, state)
        print(warp_judge.summary_line(report))
        failures += report["failed"]
    for finding in state["findings"]:
        judgement = finding.get("judgement")
        if not isinstance(judgement, dict):
            continue
        marks = [f"sentence {judgement.get('verdict') or 'failed'}"]
        annotation = finding.get("annotation")
        fit = (annotation or {}).get("judgement") if isinstance(annotation, dict) else None
        if isinstance(fit, dict):
            marks.append(f"annotation {fit.get('verdict') or 'failed'}")
        blocking = [c for c in judgement.get("concerns") or [] if c["severity"] == "blocking"]
        blocking += [c for c in (fit or {}).get("concerns") or [] if c["severity"] == "blocking"]
        print(f"  {finding['finding_id']}: {'; '.join(marks)}"
              + (f" - {blocking[0]['criterion']}: {blocking[0]['note']}" if blocking else ""))
    return 1 if failures else 0


def cmd_accept(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    directory = Path(args.paper)
    state = read_state(directory)
    profile = load_profile(args) if (args.model or args.mock) else None
    context = pipeline.context(state, profile or _profile_from_state(state))
    decision = "rejected" if args.reject else "accepted"
    status = 0
    for finding in state["findings"]:
        if finding["finding_id"] not in set(args.finding):
            continue
        current = review_state.freshness(state, finding, context)
        if decision == "accepted" and current["status"] not in ("current", "needs_review", "accepted"):
            print(f"{finding['finding_id']}: cannot accept a {current['status']} annotation "
                  f"({'; '.join(current['reasons'])})", file=sys.stderr)
            status = 1
            continue
        pipeline.review(finding, by=args.reviewer or "local reviewer", decision=decision)
        print(f"{finding['finding_id']}: {decision}")
    save_state(directory, state)
    return status


def _profile_from_state(state: dict[str, Any]) -> dict[str, Any] | None:
    for finding in state.get("findings") or []:
        annotation = finding.get("annotation")
        if isinstance(annotation, dict) and annotation.get("model"):
            return annotation["model"]
    return None


def cmd_validate(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    directory = Path(args.paper)
    state = read_state(directory)
    profile = _profile_from_state(state)
    assembly = pipeline.assemble(state, profile=profile, accepted_only=args.accepted_only, workdir=directory)
    state["assembly"] = assembly
    save_state(directory, state)
    if assembly.get("error"):
        print(f"not assembled: {assembly['error']}")
        return 1
    validation = assembly["validation"]
    for layer in validation["layers"]:
        mark = "ok" if layer["ok"] else ("NOT RUN" if not layer["ran"] else "FAIL")
        print(f"  {layer['layer']:<12} {layer['check']:<18} {mark}")
        for message in layer["messages"]:
            print(f"      {message['severity']}: {message['message']}")
    print(f"valid: {validation['valid']} ({validation['errors']} errors, {validation['warnings']} warnings); "
          f"{len(assembly['excluded'])} excluded, {len(assembly['ungrouped'])} ungrouped")
    return 0 if validation["valid"] is True else 1


def cmd_report(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """One line per finding, each state in its own column."""
    directory = Path(args.paper)
    state = read_state(directory)
    context = pipeline.context(state, _profile_from_state(state))
    print(f"{'finding':<8} {'sentence':<9} {'response':<9} {'fit':<6} {'valid':<6} {'annotation':<15} groups")
    for finding in state["findings"]:
        envelope = finding.get("annotation") if isinstance(finding.get("annotation"), dict) else {}
        freshness = review_state.freshness(state, finding, context)
        response = "error" if envelope.get("error") else ("ok" if envelope.get("drafts") else "-")
        metrics = envelope.get("metrics") or {}
        valid = (envelope.get("validation") or {}).get("valid")
        groups = ",".join(((envelope.get("fragment") or {}).get("routing") or {}).get("groups") or [])
        print(f"{finding['finding_id']:<8} {finding.get('review', '-'):<9} {response:<9} "
              f"{metrics.get('computed_fit', '-'):<6} {str(valid):<6} {freshness['status']:<15} {groups}")
    return 0


def cmd_export(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    directory = Path(args.paper)
    state = read_state(directory)
    out = Path(args.out or directory)
    out.mkdir(parents=True, exist_ok=True)
    statements_name, bundle_name = warp_export.filenames(state)
    profile = _profile_from_state(state)
    try:
        data, export = warp_export.statement_export(pipeline, state, profile=profile, reviewer=args.reviewer,
                                                    workdir=directory)
        (out / statements_name).write_bytes(data)
        print(f"wrote {out / statements_name}")
        error = None
    except warp_export.ExportError as exc:
        export, error = None, str(exc)
        print(f"StatementSet not written: {exc}", file=sys.stderr)
    bundle = warp_export.review_bundle(pipeline, state, profile=profile, reviewer=args.reviewer,
                                       export=export, export_error=error)
    (out / bundle_name).write_bytes(warp_export.dump(bundle))
    print(f"wrote {out / bundle_name}")
    return 0 if error is None else 1


def cmd_align(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Propose and check the semantic alignments of a paper's sentences.

    Runs on a paper extracted at any time, so saved work can be aligned without
    re-extracting it. `--refresh` re-aligns sentences whose alignments are
    already current, which is what to use after editing the alignment prompt.
    """
    directory = Path(args.paper)
    state = read_state(directory)
    if (state.get("corpus") or {}).get("document") is None:
        print(f"{directory} has no corpus yet; run `python manage.py interstitial migrate_corpus apply "
              f"{directory}` first", file=sys.stderr)
        return 2
    profile = load_profile(args)
    report = corpus_align.run(caller_for(args, profile, "extract"), state, directory,
                              findings=args.finding or None, refresh=args.refresh,
                              chunk=args.chunk, model=profile,
                              progress=lambda message: print(message, flush=True))
    save_state(directory, state)
    if report.get("error"):
        print(report["error"], file=sys.stderr)
        return 1
    if not report["findings"]:
        print("Nothing to align: every sentence's alignments are current (--refresh to redo).")
        return 0
    print(f"{report['aligned']} sentence(s) aligned, {report['failed']} failed; "
          f"{report['alignments']} alignments {report['by_status']}")
    for problem, count in sorted(report["problems"].items(), key=lambda item: -item[1]):
        print(f"  {problem}: {count} sentence(s)")
    return 1 if report["failed"] else 0


def cmd_cnl(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Test controlled sentences and inspect what they deterministically become.

    No model anywhere: a sentence in, a typed record, its canonical spelling and
    one conversion per downstream schema out. `--registry`, `--grammar` and
    `--mapping` print the language itself, which is the other half of testing a
    sentence against it.
    """
    from apps.interstitial.engine import corpus_cnl as cnl
    from apps.interstitial.engine.research import corpus_cnl_adapters as adapters
    if args.registry:
        print(json.dumps(cnl.registry(), indent=2))
        return 0
    if args.grammar:
        print(cnl.grammar_text())
        return 0
    if args.mapping:
        print(f"{'controlled':<28} {'->':<3} {'predicate':<17} {'claim strength':<17} carries sign")
        for row in adapters.mapping_table():
            print(f"{row['cnl']:<28} {'->':<3} {row['predicate']:<17} "
                  f"{row['causal_language']:<17} {row['carries_direction']}")
            print(f"    {row['note']}")
        return 0
    sentences = list(args.sentences or [])
    if args.file:
        sentences += [line.strip() for line in Path(args.file).read_text(encoding="utf-8")
                      .splitlines() if line.strip() and not line.strip().startswith("#")]
    if not sentences:
        print("give a controlled sentence, --file, --registry, --grammar or --mapping",
              file=sys.stderr)
        return 2
    camo_schema = Path(args.camo_schema) if args.camo_schema else None
    if camo_schema is None:
        found = paths.default_cache_dir() / "camo" / "causalmosaic.yaml"
        camo_schema = found if found.is_file() else None
    status = 0
    for sentence in sentences:
        parsed = cnl.parse(sentence)
        print(f"\n{sentence}")
        print(f"  status: {parsed['status']}")
        if parsed["status"] != "parsed":
            status = 1
            for error in parsed["errors"]:
                print(f"  {error['kind']}: {error['message']}")
                if error.get("expected"):
                    print(f"    expected one of: {', '.join(error['expected'][:12])}")
                if error.get("allowed"):
                    print(f"    allowed values: {', '.join(error['allowed'])}")
                for reading in error.get("readings") or []:
                    print(f"    reading: {reading[:120]}")
            continue
        statement = parsed["statement"]
        canonical = cnl.serialize(statement)
        print(f"  record id: {statement.record_id}")
        print(f"  canonical: {canonical}")
        if canonical != sentence.strip():
            print("             (the sentence given was not in canonical form)")
        entry = statement.entry
        print(f"  predicate: {statement.predicate} ({entry.family}, direction "
              f"{entry.direction}, causal {entry.causal})")
        print(f"  modality:  {statement.modality or '-'}"
              f"{' (hedged)' if statement.hedged else ''}  negated: {statement.negated}")
        for role, filler in (("source", statement.source), ("target", statement.target)):
            print(f"  {role:<9} {filler.text!r} grounding={filler.grounding.status}"
                  f"{' ' + filler.grounding.identifier if filler.grounding.identifier else ''}")
        for item in statement.contexts:
            print(f"  {item.key:<9} {item.filler.text!r} ({item.kind})")
        if args.json:
            print(json.dumps(statement.as_dict(), indent=2))
        for name, conversion in adapters.convert_all(
                statement, camo_schema=camo_schema,
                warp_schema=pipeline.schema if pipeline else None,
                philosophical_accounts=args.philosophical_accounts,
                original_sentence=args.sentence_text).items():
            print(f"  -> {name}: {conversion['status']}"
                  f"{' (lossy)' if conversion['lossy'] else ''}")
            if conversion["records"] and args.json:
                print(json.dumps(conversion["records"], indent=4))
            for item in conversion["missing"]:
                print(f"     missing {item.get('slot')}: {item['reason']}")
            for item in conversion["unmapped"]:
                print(f"     unmapped {item['part']}: {item['reason']}")
            if args.notes:
                for note in conversion["notes"]:
                    print(f"     note: {note}")
    return status


def cmd_discover(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Discover pattern families and run the saturation analysis. No model.

    Reads papers, or an exported corpus directory with `--export`, which is the
    reproducible path: an analysis run from an export depends on nothing but the
    files and the configuration it records. Everything it prints is also written
    as JSONL and CSV when `--out` is given.
    """
    from apps.interstitial.engine.research import corpus_discover as discover
    domains = {}
    if args.domains:
        domains = json.loads(Path(args.domains).read_text(encoding="utf-8"))
    if args.export:
        findings = discover.load_export(args.export, domains=domains)
    else:
        papers = []
        for source in args.papers:
            for directory in _paper_directories(source):
                papers.append((read_any_state(directory), directory))
        if not papers:
            print("no paper directories found (or pass --export)", file=sys.stderr)
            return 2
        findings = discover.load_papers(papers, domains=domains)
    if not findings:
        print("no findings to analyse: this corpus has no interstitial sentences",
              file=sys.stderr)
        return 1
    analysis = discover.analyse(findings, views=args.views or None, minimum=args.minimum,
                               iterations=args.iterations, seed=args.seed,
                               consistency=args.consistency,
                               error_ceiling=args.error_ceiling, note=args.note)
    labels = discover.load_labels(args.labels) if args.labels else None
    summary = analysis["summary"]
    print(f"{summary['findings']} finding(s) over {summary['documents']} document(s)"
          + (f", journals: {', '.join(summary['journals'])}" if summary["journals"]
             else ", no journal metadata"))
    print(f"configuration: seed {args.seed}, {args.iterations} iteration(s), "
          f"minimum support {args.minimum}, "
          f"corpus digest {analysis['configuration']['corpus']['digest'][:12]}")
    for view, found in summary["by_view"].items():
        print(f"\n{view} ({found['abstraction']}, "
              f"{'structural' if found['structural'] else 'non-structural'})")
        print(f"  {found['distinct_patterns']} distinct pattern(s), "
              f"{found['families_at_minimum']} family(ies) at minimum support, "
              f"largest {found['largest_family']}")
        print(f"  novelty: {found['novelty']}")
        print(f"  new patterns per document: {found['new_patterns_first_document']} first, "
              f"{found['new_patterns_last_document']} last (mean over orderings)")
        print(f"  deterministic candidates: {found['deterministic_candidates']}, "
              f"estimated coverage {found['estimated_coverage_of_candidates']} "
              "(an estimate, not a measurement)")
        for record in analysis["families"][view][:args.limit]:
            entry = (labels or {}).get("families", {}).get(record["family_id"]) or {}
            print(f"    {record['occurrences']:>4}x {record['family_id']}"
                  + (f" [{entry['label']}]" if entry.get("label") else ""))
            print(f"         {(record['pattern'] or '')[:120]}")
            if args.examples:
                for example in record["examples"][:args.examples]:
                    print(f"         - {(example['sentence'] or '')[:110]}")
    if args.out:
        manifest = discover.write(analysis, args.out, labels=labels)
        print(f"\nwrote {args.out}: " + ", ".join(entry["file"] for entry in manifest["files"]))
    print("\nSaturation is the hypothesis under test here, not a result: see the caveats in "
          "configuration.json.")
    return 0


def cmd_parse(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Analyse papers with a dependency parser. No model, no network, no prompt.

    The one command in this tool that needs nothing but the text: it reads the
    canonical text and the sentences, parses them, and caches the analyses by
    content hash and parser version. Run it over a whole data directory to
    backfill saved work.
    """
    parser = corpus_parse.make_parser(args.parser, args.model)
    status = 0
    for source in args.papers:
        for directory in _paper_directories(source):
            state = read_any_state(directory)
            if (state.get("corpus") or {}).get("document") is None:
                print(f"{directory.name}: no corpus yet; run `python manage.py interstitial migrate_corpus apply "
                      f"{directory}` first", file=sys.stderr)
                status = 1
                continue
            summary = corpus_parse.analyse_paper(
                parser, state, directory, refresh=args.refresh,
                progress=(lambda message: print(f"  {message}", flush=True))
                if args.verbose else (lambda message: None))
            if summary.get("error"):
                print(f"{directory.name}: {summary['error']}", file=sys.stderr)
                status = 1
                continue
            save_state(directory, state)
            provenance = summary["provenance"]
            print(f"{directory.name}: {provenance['model_name']} "
                  f"{provenance['model_version']} ({provenance['label_scheme']} labels); "
                  f"{summary['document']['tokens']} article tokens in "
                  f"{summary['document']['sentences']} sentences, "
                  f"{summary['sentences']['count']} interstitial sentence(s), "
                  f"{summary['sentences']['cache_hits']} from cache")
    return status


def cmd_patterns(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Report the grammatical structures that recur across papers.

    The point of the abstraction layer, as a table: the pattern ids more than
    one sentence shares, most frequent first, with an example or two. A
    structure near the top of this list is what an executable extraction rule
    would be written against.
    """
    records = []
    for source in args.papers:
        for directory in _paper_directories(source):
            state = read_any_state(directory)
            records += corpus_patterns.records_for(state, directory)
    if not records:
        print("No patterns: these papers have no parse yet (run `warp_cli.py parse`).",
              file=sys.stderr)
        return 1
    found = corpus_patterns.recurring(records, level=args.level, minimum=args.minimum)
    print(f"{len(records)} pattern record(s); "
          f"{len(found)} recurring at or above {args.minimum} occurrence(s)"
          + (f" at level {args.level}" if args.level else ""))
    for entry in found[:args.limit]:
        print(f"\n{entry['count']:>4}x  {entry['level']:<20} {entry['pattern_id']}")
        print(f"      {entry['pattern']}")
        for sentence in entry["sentences"]:
            print(f"      - {(sentence or '')[:110]}")
    return 0


def cmd_induce(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Propose extraction rules from validated alignments. No model.

    Reads the same corpus `discover` reads, groups the findings by pattern
    family, and writes one rule document per family that it can generalise
    without guessing. Every proposal is `proposed`: this command never promotes
    a rule and never changes what the pipeline runs. With `--add` the proposals
    are written into a library, still `proposed`, so they can be read and
    argued with before anybody evaluates them.
    """
    from apps.interstitial.engine.research import corpus_discover as discover
    from apps.interstitial.engine.research import corpus_rules as rules
    from apps.interstitial.engine.research import corpus_rules_induce as induce
    if args.export:
        findings = discover.load_export(args.export)
    else:
        papers = [(read_any_state(directory), directory)
                  for source in args.papers for directory in _paper_directories(source)]
        if not papers:
            print("no paper directories found (or pass --export)", file=sys.stderr)
            return 2
        findings = discover.load_papers(papers)
    usable = induce.candidates(findings, require_validated=not args.all_alignments)
    print(f"{len(findings)} finding(s), {len(usable)} with a parse and "
          + ("an alignment" if args.all_alignments else "an accepted alignment"))
    if not usable:
        print("nothing to induce from: align and parse the papers first, and accept the "
              "alignments you trust (or pass --all-alignments to explore)", file=sys.stderr)
        return 1
    run = induce.induce_run(findings, view=args.view, minimum=args.minimum,
                            require_validated=not args.all_alignments)
    proposals, summary = run["proposals"], run["summary"]
    print(f"{run['families']} {args.view} family(ies), "
          f"{run['families_at_minimum']} at minimum support {args.minimum}")
    print(f"{summary['proposals']} proposal(s) from "
          f"{len(summary['findings_used'])} finding(s)")
    for rule in proposals:
        induction = rule["induction"]
        print(f"\n{rule['rule_id']}  [{rule['status']}]  {rule['name']}")
        print(f"  family {induction['family_id']}, {induction['members']} member(s) over "
              f"{len(induction['documents'])} document(s)")
        for line in induction["generalisations"]:
            print(f"  + {line}")
        for line in induction["refusals"]:
            print(f"  - {line}")
        if induction.get("declares_inference"):
            print("  ! the group's alignments declare "
                  f"{', '.join(induction['declares_inference'])}, which no rule reproduces")
        if induction.get("schema_problems"):
            print(f"  ! does not validate: {'; '.join(induction['schema_problems'])}")
        if args.verbose:
            print(json.dumps({key: rule[key] for key in ("match", "assign", "predicate")},
                             indent=2))
    for entry in run["families_skipped"][:args.limit]:
        print(f"\nno rule for {entry['family_key']} ({entry['members']} member(s)):")
        for reason in entry["reasons"]:
            print(f"  - {reason}")
    if args.out:
        Path(args.out).write_text(json.dumps(run, indent=2), encoding="utf-8")
        print(f"\nwrote {args.out}")
    if args.add and proposals:
        library = rules.load_library(args.add)
        for rule in proposals:
            if not rule["induction"].get("schema_problems"):
                rules.add(library, rule)
        rules.save_library(args.add, library)
        provenance = rules.library_provenance(library)
        print(f"\nadded to {args.add}: {provenance['rules']} rule(s), "
              f"{provenance['by_status']}")
    print("\nEvery proposal is `proposed`. Promotion is a separate decision, made on an "
          "evaluation against documents the rule was not induced from "
          "(`warp_cli.py rules --promote`).")
    return 0


def cmd_rules(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Read a rule library, and move a rule's status when you mean to.

    The only command that changes a rule's status, and it asks who and why,
    because a promotion is the claim that a rule was evaluated.
    """
    from apps.interstitial.engine.research import corpus_rules as rules
    library = rules.load_library(args.library)
    provenance = rules.library_provenance(library)
    if args.promote:
        rule = rules.current(library, args.promote)
        if rule is None:
            print(f"{args.library} has no rule {args.promote}", file=sys.stderr)
            return 1
        if not args.by or not args.reason:
            print("--promote needs --by and --reason: a status change is a claim about "
                  "evidence, and the library records who made it", file=sys.stderr)
            return 2
        try:
            moved = rules.set_status(rule, args.to, by=args.by, reason=args.reason)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        rules.add(library, moved)
        rules.save_library(args.library, library)
        print(f"{moved['rule_id']} v{moved['version']}: "
              f"{rule['status']} -> {moved['status']}")
        return 0
    if args.show:
        rule = rules.current(library, args.show)
        if rule is None:
            print(f"{args.library} has no rule {args.show}", file=sys.stderr)
            return 1
        print(rules.readable(rule))
        return 0
    print(f"{args.library}: {provenance['rules']} rule(s), library version "
          f"{provenance['library_version']}, digest {provenance['digest'][:12]}")
    print(f"  by status: {provenance['by_status'] or 'none'}")
    for rule in rules.rules_of(library, statuses=rules.STATUSES):
        measured = rule["provenance"]["validation"]
        print(f"\n{rule['rule_id']} v{rule['version']}  [{rule['status']}]  {rule['name']}")
        print(f"  {rule['provenance']['author']}"
              + (f" ({rule['provenance']['author_name']})"
                 if rule["provenance"].get("author_name") else "")
              + f", {len(rule['provenance']['source_examples'])} source example(s)")
        if measured:
            last = measured[-1]
            print(f"  last evaluation on {last.get('partition')}: fired "
                  f"{last.get('fired')} of {last.get('items')} finding(s), precision "
                  f"{last.get('precision')}, corpus recall {last.get('corpus_recall')}"
                  + ("" if last.get("reference_validated", True)
                     else " (against an unvalidated reference)"))
        else:
            print("  never evaluated")
        for failure in rule["provenance"]["known_failures"][:3]:
            print(f"  ! {failure['case']}: expected {failure['expected']}, "
                  f"produced {failure['produced']}")
    return 0


def cmd_apply_rules(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Run a rule library over papers. No model, in either mode this offers.

    `rule-only` is what the library can do alone. `rule-first` is the hybrid
    arm with the fallback left unwired, which is how you see what a model would
    still be asked - the uncovered sentences - without asking it.
    """
    from apps.interstitial.engine.research import corpus_rules as rules
    library = rules.load_library(args.library)
    chosen = rules.rules_of(library, statuses=tuple(args.statuses))
    if not chosen:
        print(f"{args.library} has no {'/'.join(args.statuses)} rule to run "
              "(a proposal is not run until it is promoted)", file=sys.stderr)
        return 1
    print(f"{len(chosen)} rule(s) from {args.library}: "
          + ", ".join(f"{rule['rule_id']} v{rule['version']}" for rule in chosen))
    totals = Counter()
    units = 0
    for source in args.papers:
        for directory in _paper_directories(source):
            state = read_any_state(directory)
            records = [record for record in corpus_parse.parse_records(state, directory)
                       if record.get("unit") == args.on]
            if not records:
                print(f"{directory.name}: no {args.on} parse "
                      "(run `warp_cli.py parse`)")
                continue
            for record in records:
                report = rules.extract(record, rules=chosen, mode=args.mode,
                                       passage_id=record.get("sentence_id"))
                coverage = report["coverage"] or {}
                units += coverage.get("sentences") or 0
                totals.update(coverage.get("by_status") or {})
                for finding in report["findings"]:
                    print(f"\n{record.get('sentence_id')}  [{finding['pathway']}] "
                          + ", ".join(finding.get("rules") or []))
                    print(f"  {finding['controlled_sentence']}")
                for conflict in report["conflicts"]:
                    print(f"\n{record.get('sentence_id')}  [conflict] "
                          f"{', '.join(conflict['rules'])}: {conflict['reason']}")
                if args.verbose:
                    for abstention in report["abstentions"]:
                        print(f"  - {abstention['rule_id']}: {abstention['abstention']} "
                              f"{abstention.get('reasons') or abstention.get('reason')}")
    if not units:
        print("nothing to run against", file=sys.stderr)
        return 1
    covered = totals["extracted"] / units
    print(f"\n{units} sentence(s) of {args.on} analyses: {dict(totals)}")
    print(f"programmatic coverage {covered:.3f}, abstention {1 - covered:.3f}")
    print("not_covered means no rule matched. It does not mean the sentence holds no "
          "finding: that is a separate, recorded fact (`warp_cli.py cover`).")
    return 0


def cmd_evaluate(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Measure a rule library against the corpus. No model, ever.

    Partitions by document so no paper appears in two splits, evaluates the
    held-out split by default, and reports precision, recall, the component
    accuracies, the breakdowns and everything it could not measure. With
    `--baseline` it compares against a saved report and fails on a regression;
    with `--record` it writes the result into the provenance of every rule that
    fired, which is how a rule comes to have an evaluation at all.
    """
    from apps.interstitial.engine.research import corpus_discover as discover
    from apps.interstitial.engine.research import corpus_rules as rules
    from apps.interstitial.engine.research import corpus_rules_eval as ev
    papers = []
    if args.export:
        findings = discover.load_export(args.export)
    else:
        papers = [(read_any_state(directory), directory)
                  for source in args.papers for directory in _paper_directories(source)]
        if not papers:
            print("no paper directories found (or pass --export)", file=sys.stderr)
            return 2
        findings = discover.load_papers(papers)
    library = rules.load_library(args.library)
    chosen = rules.rules_of(library, statuses=tuple(args.statuses))
    if not chosen:
        print(f"{args.library} has no {'/'.join(args.statuses)} rule to evaluate",
              file=sys.stderr)
        return 1
    found = ev.partition(findings, seed=args.seed, ratios=tuple(args.ratios),
                         level=args.reference_level)
    print(f"{found['items']} measurable finding(s) over {found['documents']} document(s); "
          f"reference level {args.reference_level} "
          f"(validated: {found['reference_validated']})")
    print("  excluded: " + ", ".join(f"{count} {reason}" for reason, count
                                      in found["gaps"].items() if reason != "usable"))
    for split in ev.SPLITS:
        entry = found["by_split"][split]
        print(f"  {split}: {entry['items']} finding(s) over "
              f"{len(entry['documents'])} document(s)")
    if not found["leakage"]["clean"]:
        print("  leakage: " + json.dumps(found["leakage"]), file=sys.stderr)
        return 1
    for warning in found["warnings"]:
        print(f"  ! {warning}")
    items = (found["splits"][args.split] if args.split in ev.SPLITS
             else [item for split in ev.SPLITS for item in found["splits"][split]])
    if not items:
        print(f"the {args.split} split is empty, so nothing was measured", file=sys.stderr)
        return 1
    tokens = ev.load_token_costs(papers) if papers else None
    negatives = ev.load_negatives(papers) if papers else []
    report = ev.evaluate(chosen, items, name=args.split,
                         reference_level=args.reference_level, tokens=tokens,
                         negatives=negatives, note=args.note)
    print()
    for line in ev.summarize(report):
        print(line)
    if args.families:
        print("\nby pattern family (most findings first):")
        ordered = sorted(report["by_family"].items(), key=lambda pair: -pair[1]["items"])
        for value, entry in ordered[:args.families]:
            print(f"  {entry['items']:>4} finding(s)  coverage "
                  f"{entry['programmatic_coverage']}  precision "
                  f"{entry['precision_strict']}  {value}")
    if args.examples:
        for kind in ("wrong", "missed"):
            shown = report["examples"][kind][:args.examples]
            if shown:
                print(f"\n{kind}:")
                for entry in shown:
                    print(f"  {entry['sentence_id']}: {(entry['sentence'] or '')[:90]}")
                    print(f"    reference: {entry['reference']}")
                    print(f"    produced:  {entry['produced'] or '(nothing)'}"
                          + (f"  [{', '.join(entry['rules'])}]" if entry["rules"] else ""))
    if args.folds_by:
        print(f"\nleave-one-{args.folds_by}-out:")
        for fold in ev.folds_by(findings, key=args.folds_by, level=args.reference_level):
            if not fold.get("held_out_items"):
                print(f"  {fold.get('reason')}")
                continue
            held = ev.evaluate(chosen, fold["held_out_items"],
                               name=f"held out {fold['held_out']}",
                               reference_level=args.reference_level, examples=0)
            print(f"  {fold['held_out']}: {held['items']} finding(s), coverage "
                  f"{held['programmatic_coverage']}, precision "
                  f"{held['precision_strict']}, recall {held['recall_strict']}")
    longitudinal = None
    if args.sweep:
        longitudinal = ev.sweep(chosen, findings, sizes=args.sizes or None,
                                iterations=args.iterations, seed=args.seed,
                                reference_level=args.reference_level, tokens=tokens)
        print(f"\nby corpus size ({longitudinal['iterations']} sampled ordering(s) each, "
              f"seed {longitudinal['seed']}):")
        for entry in longitudinal["by_size"]:
            spread = entry["metrics"]["programmatic_coverage"]
            precision = entry["metrics"]["precision_strict"]
            print(f"  {entry['documents']:>3} document(s), {entry['items_mean']} finding(s): "
                  f"coverage {spread['mean']} (sd {spread['stdev']}), "
                  f"precision {precision['mean']} (sd {precision['stdev']})")
    status = 0
    if args.baseline:
        baseline = ev.load_baseline(args.baseline)
        if baseline is None:
            print(f"\nno baseline at {args.baseline}, so nothing was compared")
        else:
            comparison = ev.regression(baseline, report, tolerance=args.tolerance)
            print(f"\nregression check against {args.baseline}: "
                  + ("passed" if comparison["passed"] else "FAILED"))
            if comparison["comparability_note"]:
                print(f"  ! {comparison['comparability_note']}")
            for line in comparison["degradations"]:
                print(f"  - {line}")
            for line in comparison["improvements"]:
                print(f"  + {line}")
            for line in comparison["unmeasured"]:
                print(f"  ? {line}")
            if not comparison["passed"]:
                status = 1
    if args.save_baseline:
        ev.save_baseline(args.save_baseline, report)
        print(f"\nsaved {args.save_baseline} as the baseline")
    if args.out:
        manifest = ev.write(report, args.out, longitudinal_report=longitudinal)
        print(f"\nwrote {args.out}: "
              + ", ".join(entry["file"] for entry in manifest["files"]))
    if args.record:
        recorded = 0
        for rule in chosen:
            # Recorded for every rule that was evaluated, including one that
            # never fired: "ran over 117 findings and matched none" is a
            # measurement, and skipping it would leave the rule looking
            # unevaluated instead of looking useless.
            entry = report["by_rule"].get(rule["rule_id"]) or {}
            measured = rules.record_validation(rule, {
                "partition": args.split, "seed": args.seed,
                "corpus_digest": report["corpus_digest"],
                "reference_level": args.reference_level,
                "reference_validated": report["reference_validated"],
                "items": report["items"], "fired": entry["fired"],
                "correct_strict": entry["correct_strict"],
                "precision": entry["precision_strict"],
                "corpus_precision": report["precision_strict"],
                "corpus_recall": report["recall_strict"],
                "evaluation": ev.EVAL_VERSION})
            rules.add(library, measured)
            recorded += 1
        rules.save_library(args.library, library)
        print(f"\nrecorded the evaluation against {recorded} rule(s) in {args.library}. "
              "A recorded evaluation is not a promotion: use `rules --promote`.")
    print("\nEvery number here is about this corpus at this reference level. See the "
          "caveats in the report.")
    return status


def corpus_rules_statuses() -> tuple[str, ...]:
    """The statuses `rules --promote` will accept, read from the rule module."""
    from apps.interstitial.engine.research import corpus_rules
    return corpus_rules.STATUSES


def _paper_directories(source: str) -> list[Path]:
    """A paper directory, or every paper directory inside one."""
    path = Path(source)
    if (path / "state.json").is_file():
        return [path]
    if path.is_dir():
        return sorted(child for child in path.iterdir() if (child / "state.json").is_file())
    return []


def cmd_corpus(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Export the parallel corpus of one or more papers as JSONL plus a manifest.

    Papers are read, never written, so exporting cannot disturb a review in
    progress. A paper that has no corpus yet (one saved before it existed) is
    backfilled in memory for this export only, which is why `--backfill` exists
    separately in `migrate_corpus.py`: this command never changes a paper on
    disk.
    """
    papers = []
    for source in args.papers:
        directory = Path(source)
        state = json.loads((directory / "state.json").read_text(encoding="utf-8")) \
            if (directory / "state.json").is_file() else None
        if state is None:
            print(f"{directory} is not a paper directory (no state.json)", file=sys.stderr)
            return 2
        state = review_state.upgrade(state)
        if (state.get("corpus") or {}).get("document") is None:
            corpus.backfill(state, directory)
        papers.append((state, directory))
    out = Path(args.out)
    report = corpus_export.write(papers, out, with_drafts=args.drafts,
                                 include_text=not args.no_text, window=args.context,
                                 note=args.note)
    statistics = report["statistics"]
    print(f"wrote {out} ({len(report['files'])} JSONL files + manifest.json + README.md)")
    print(f"  {statistics['documents']} document(s), {statistics['canonical_texts']} canonical "
          f"text(s), {statistics['passages']} passage(s), "
          f"{statistics['interstitial_sentences']} interstitial sentence(s), "
          f"{statistics['annotations']} annotation(s)")
    print(f"  coverage: {statistics['coverage']['by_status']}")
    incomplete = statistics["interstitial_sentences"] - statistics["sentences_with_complete_provenance"]
    if incomplete:
        print(f"  {incomplete} sentence(s) have recorded provenance gaps "
              "(provenance_complete is false); nothing was filled in for them")
    for error in report["errors"]:
        print(f"  {error}", file=sys.stderr)
    return 1 if report["errors"] else 0


def cmd_cover(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Passage-level coverage: what became of every paragraph, and confirming absences.

    Without `--status` it lists the coverage; with it, the named paragraphs are
    recorded as a reviewer's decision. A confirmed absence is the one piece of
    human input the corpus asks for anywhere, and it is optional.
    """
    directory = Path(args.paper)
    state = read_state(directory)
    structure = corpus.load_structure(directory, state)
    if structure is None:
        raise SystemExit(f"{directory} has no converted text; convert it before measuring coverage")
    if args.status:
        if not args.unit:
            raise SystemExit("--unit names the paragraph(s) to record (see this command without "
                             "--status for their ids)")
        known = {paragraph["id"] for paragraph in structure["paragraphs"]}
        unknown = sorted(set(args.unit) - known)
        if unknown:
            raise SystemExit("unknown paragraph(s): " + ", ".join(unknown))
        corpus.set_coverage(state, args.unit, args.status, by=args.reviewer or "command line",
                            agent="human", note=args.note or "")
        save_state(directory, state)
        print(f"{len(args.unit)} paragraph(s) recorded as {args.status}")
    rows = corpus.coverage(state, structure)
    summary = corpus.coverage_summary(rows)
    if args.list:
        wanted = args.list if args.list != "all" else None
        for row in rows:
            if wanted and row["status"] != wanted:
                continue
            text = structure["text"][row["start"]:row["end"]].replace("\n", " ")
            print(f"{row['unit_id']}  {row['status']:<21} {row['section'] or row['section_heading']}")
            print(f"    {text[:140]}{'...' if len(text) > 140 else ''}")
    print(f"{summary['paragraphs']} paragraph(s), {summary['characters']:,} characters: "
          f"{summary['by_status']}")
    return 0


def cmd_fit_run(args: argparse.Namespace, pipeline: warp_pipeline.WarpPipeline) -> int:
    """Fit a schema-test run's findings with WARP, beside its CAMO fits.

    For the representation comparison (evaluation track A): the same findings
    the CAMO fit stage saw, fitted with WARP, with WARP's fit metrics per
    predicate group. Findings the run held back (out of scope, unverified
    quotation) are skipped the same way. Nothing here is a human review: the
    sentences are the run's, marked `unreviewed`.
    """
    run = Path(args.run)
    profile = load_profile(args)
    caller = caller_for(args, profile, "annotate")
    metrics_all = []
    for path in sorted((run / "papers").glob("*.findings.json")):
        paper_id = path.name[:-len(".findings.json")]
        data = json.loads(path.read_text(encoding="utf-8"))
        out_path = run / "papers" / f"{paper_id}.warp_fits.json"
        done = json.loads(out_path.read_text(encoding="utf-8")) if out_path.is_file() else {"fits": {}}
        state = {"format": review_state.STATE_FORMAT, "id": hashlib.sha256(paper_id.encode()).hexdigest()[:32],
                 "filename": f"{paper_id}.pdf", "citation": data.get("citation"), "findings": [],
                 "source_document": {"record": {"title": data.get("citation") or paper_id}}}
        eligible = [f for f in data.get("findings") or [] if not (f.get("checks") or {}).get("excluded")]
        for finding in eligible[:args.limit] if args.limit else eligible:
            if finding["finding_id"] in done["fits"] and not args.force:
                metrics_all.append(done["fits"][finding["finding_id"]]["metrics"])
                continue
            item = {**finding, "review": "verified", "revision": 0, "annotation": None,
                    "attribution": finding.get("attribution", "authors_data")}
            envelope = pipeline.annotate_finding(run / "warp" / paper_id, state, item, profile, caller,
                                                 gateway=gateway_for(args))
            done["fits"][finding["finding_id"]] = {
                "sentence_status": "unreviewed", "error": envelope.get("error"),
                "fragment": envelope.get("fragment"), "validation": envelope.get("validation"),
                "metrics": envelope.get("metrics"), "calls": envelope.get("calls")}
            if envelope.get("metrics"):
                metrics_all.append(envelope["metrics"])
            (run / "warp" / paper_id).mkdir(parents=True, exist_ok=True)
            write_json(out_path, {**done, "dependency": pipeline.provenance()})
            print(f"{paper_id} {finding['finding_id']}: "
                  f"{envelope.get('error') or (envelope.get('metrics') or {}).get('computed_fit')}", flush=True)
    summary = warp_validate.aggregate([m for m in metrics_all if m]) if metrics_all else {}
    write_json(run / "warp_report.json", {"dependency": pipeline.provenance(), "summary": summary})
    print(json.dumps(summary, indent=2))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--warp-config", default=str(warp_paths.warp_dependency()))
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, model=True):
        if model:
            p.add_argument("--model", help="a profile name in --models")
            p.add_argument("--models", default=str(paths.models_config()))
            p.add_argument("--judge-model",
                           help="a second profile that judges the work, or 'none' to turn "
                                "judging off (default: defaults.judge in --models)")
            p.add_argument("--mock", action="store_true", help="offline fixtures: mechanics only")
        return p

    p = common(sub.add_parser("extract", help="convert PDFs and extract findings"))
    p.add_argument("pdfs", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--predicate-group", required=True, help="sentence type to extract and use for all annotations")
    p.add_argument("--heading-levels", default="flat", choices=("flat", "docling", "font", "docling+font"))
    p.add_argument("--sections", default=",".join(warp_extract.DEFAULT_SECTIONS),
                   help="sections whose findings are in scope (comma list, or all)")
    p.add_argument("--offline", action="store_true", help="skip the Crossref lookup")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("verify", help="mark sentences verified (or ignored)")
    p.add_argument("paper")
    p.add_argument("--finding", nargs="*")
    p.add_argument("--reviewer", help="name recorded in the sentence's revision history")
    p.add_argument("--all-exact", action="store_true",
                   help="every in-scope finding whose quotation matched exactly")
    p.add_argument("--ignore", action="store_true")
    p = common(sub.add_parser("fit", help="annotate verified sentences (missing, failed or stale)"))
    p.add_argument("paper")
    p.add_argument("--finding", nargs="*")
    p.add_argument("--refit", action="store_true")
    p = common(sub.add_parser("accept", help="accept (or --reject) annotations"))
    p.add_argument("paper")
    p.add_argument("--finding", nargs="+", required=True)
    p.add_argument("--reviewer")
    p.add_argument("--reject", action="store_true")
    p = sub.add_parser("validate", help="assemble, derive and run every check")
    p.add_argument("paper")
    p.add_argument("--accepted-only", action="store_true")
    p = sub.add_parser("report", help="each finding's separate states")
    p.add_argument("paper")
    p = sub.add_parser("export", help="the StatementSet (accepted, valid) and the review bundle")
    p.add_argument("paper")
    p.add_argument("--out")
    p.add_argument("--reviewer")
    p = common(sub.add_parser("align", help="propose and check semantic alignments"))
    p.add_argument("paper")
    p.add_argument("--finding", nargs="*", help="only these findings")
    p.add_argument("--refresh", action="store_true",
                   help="re-align sentences whose alignments are already current")
    p.add_argument("--chunk", type=int, default=corpus_align.CHUNK,
                   help=f"findings per model call (default {corpus_align.CHUNK})")
    p = sub.add_parser("cnl", help="test a controlled sentence and inspect its record")
    p.add_argument("sentences", nargs="*", help="controlled sentences to parse")
    p.add_argument("--file", help="a file of controlled sentences, one per line")
    p.add_argument("--json", action="store_true", help="print the record and the conversions")
    p.add_argument("--notes", action="store_true", help="print each adapter's decisions")
    p.add_argument("--registry", action="store_true", help="print the predicate registry")
    p.add_argument("--grammar", action="store_true", help="print the grammar as parsed")
    p.add_argument("--mapping", action="store_true", help="print the adapter mapping table")
    p.add_argument("--camo-schema", help="causalmosaic.yaml (default: the cached one)")
    p.add_argument("--philosophical-accounts", nargs="*",
                   help="CAMO requires at least one; the controlled language carries none")
    p.add_argument("--sentence-text", help="the interstitial sentence, for CAMO's original_sentence")
    p = sub.add_parser("discover", help="pattern families and the saturation analysis")
    p.add_argument("papers", nargs="*", help="paper directories, or a data directory")
    p.add_argument("--export", help="an exported corpus directory to analyse instead")
    p.add_argument("--out", help="write the analysis as JSONL and CSV here")
    p.add_argument("--views", nargs="*", help="which abstraction levels (default: the "
                                              "structural ones)")
    p.add_argument("--minimum", type=int, default=2,
                   help="occurrences before a group counts as a family (default 2)")
    p.add_argument("--iterations", type=int, default=20,
                   help="randomised orderings and subsamples (default 20)")
    p.add_argument("--seed", type=int, default=20261129, help="recorded with the analysis")
    p.add_argument("--consistency", type=float, default=0.8,
                   help="semantic agreement a family needs to look formalisable")
    p.add_argument("--error-ceiling", type=float, default=0.2,
                   help="problem rate above which a family is not a candidate")
    p.add_argument("--labels", help="a labels store to read (corpus_discover labelling)")
    p.add_argument("--domains", help="JSON mapping doc_id to an ecological domain")
    p.add_argument("--limit", type=int, default=5, help="families printed per view")
    p.add_argument("--examples", type=int, default=0, help="examples printed per family")
    p.add_argument("--note", help="recorded in the analysis configuration")
    p = sub.add_parser("parse", help="dependency-parse papers (no model, no network)")
    p.add_argument("papers", nargs="+", help="paper directories, or a data directory")
    p.add_argument("--parser", default=corpus_parse.DEFAULT_PARSER)
    p.add_argument("--model", default=corpus_parse.DEFAULT_MODEL,
                   help=f"parser model (default {corpus_parse.DEFAULT_MODEL}; a larger one parses terse scientific prose better)")
    p.add_argument("--refresh", action="store_true", help="reparse, ignoring the cache")
    p.add_argument("--verbose", action="store_true")
    p = sub.add_parser("patterns", help="the grammatical structures that recur")
    p.add_argument("papers", nargs="+", help="paper directories, or a data directory")
    p.add_argument("--level", choices=corpus_patterns.LEVELS,
                   help="only this level of abstraction")
    p.add_argument("--minimum", type=int, default=2,
                   help="how many sentences must share a pattern (default 2)")
    p.add_argument("--limit", type=int, default=25)
    p = sub.add_parser("corpus", help="export the parallel corpus as JSONL plus a manifest")
    p.add_argument("papers", nargs="+", help="paper directories (web_data/<id>/ or a CLI --out one)")
    p.add_argument("--out", required=True, help="directory to write the JSONL corpus into")
    p.add_argument("--no-text", action="store_true",
                   help="leave the canonical text out (offsets then need the papers to resolve)")
    p.add_argument("--drafts", action="store_true", help="include the models' raw annotation output")
    p.add_argument("--context", type=int, default=600,
                   help="characters of surrounding context per passage (default 600)")
    p.add_argument("--note", help="a line recorded in the manifest, e.g. what this export is for")
    p = sub.add_parser("cover", help="passage-level coverage, and confirming an absence of findings")
    p.add_argument("paper")
    p.add_argument("--list", nargs="?", const="all", default=None,
                   metavar="STATUS", help="list the paragraphs, optionally only one status")
    p.add_argument("--status", choices=corpus.SETTABLE_COVERAGE,
                   help="record the --unit paragraphs as this")
    p.add_argument("--unit", nargs="*", help="paragraph ids, as --list prints them")
    p.add_argument("--reviewer")
    p.add_argument("--note")
    p = sub.add_parser("induce", help="propose extraction rules from validated alignments")
    p.add_argument("papers", nargs="*", help="paper directories, or a data directory")
    p.add_argument("--export", help="an exported corpus directory to induce from instead")
    p.add_argument("--view", default="dependency",
                   help="the abstraction level findings are grouped by (default dependency)")
    p.add_argument("--minimum", type=int, default=2,
                   help="findings a family needs before a rule is proposed (default 2)")
    p.add_argument("--all-alignments", action="store_true",
                   help="induce from unreviewed alignments too (recorded on every proposal)")
    p.add_argument("--add", help="a rule library to write the proposals into, still proposed")
    p.add_argument("--out", help="write the proposals and the summary here as JSON")
    p.add_argument("--limit", type=int, default=10,
                   help="refused families printed (default 10)")
    p.add_argument("--verbose", action="store_true", help="print each rule's constraints")
    p = sub.add_parser("rules", help="read a rule library, or promote a rule")
    p.add_argument("library")
    p.add_argument("--show", metavar="RULE_ID", help="print one rule as readable text")
    p.add_argument("--promote", metavar="RULE_ID", help="move this rule's status")
    p.add_argument("--to", default="experimental", choices=corpus_rules_statuses(),
                   help="the status --promote moves to (default experimental)")
    p.add_argument("--by", help="who decided; required with --promote")
    p.add_argument("--reason", help="the evidence; required with --promote")
    p = sub.add_parser("apply-rules", help="run a rule library over papers (no model)")
    p.add_argument("papers", nargs="+", help="paper directories, or a data directory")
    p.add_argument("--library", required=True)
    p.add_argument("--mode", default="rule-only", choices=("rule-only", "rule-first"),
                   help="rule-first reports what a model would still be asked")
    p.add_argument("--on", default="interstitial_sentence",
                   choices=("interstitial_sentence", "passage"),
                   help="which analyses to run against (default the sentences)")
    p.add_argument("--statuses", nargs="*", default=["validated"],
                   help="rule statuses to run (default validated only)")
    p.add_argument("--verbose", action="store_true", help="print every abstention")
    p = sub.add_parser("evaluate", help="measure a rule library (no model)")
    p.add_argument("papers", nargs="*", help="paper directories, or a data directory")
    p.add_argument("--library", required=True)
    p.add_argument("--export", help="an exported corpus directory to evaluate against")
    p.add_argument("--reference-level", default="accepted",
                   choices=("accepted", "parsed"),
                   help="accepted: only validated controlled sentences (default). "
                        "parsed: any parsed one, for exploring an unreviewed corpus")
    p.add_argument("--split", default="test",
                   help="which partition to measure: train, validation, test or all")
    p.add_argument("--statuses", nargs="*", default=["validated"],
                   help="rule statuses to evaluate (default validated only)")
    p.add_argument("--seed", type=int, default=20261129, help="recorded with the partition")
    p.add_argument("--ratios", nargs=3, type=float, default=[0.6, 0.2, 0.2],
                   metavar=("TRAIN", "VALIDATION", "TEST"))
    p.add_argument("--folds-by", help="also evaluate leave-one-out by journal or domain")
    p.add_argument("--sweep", action="store_true",
                   help="also measure at every corpus size, sampled from the seed")
    p.add_argument("--sizes", nargs="*", type=int, help="the corpus sizes to sweep")
    p.add_argument("--iterations", type=int, default=5,
                   help="samples per corpus size (default 5)")
    p.add_argument("--baseline", help="a saved report to check for regressions against")
    p.add_argument("--tolerance", type=float, default=0.0,
                   help="how far a guarded metric may fall before it is a regression")
    p.add_argument("--save-baseline", help="write this report as the new baseline")
    p.add_argument("--out", help="write the full evaluation here as JSONL, CSV and JSON")
    p.add_argument("--record", action="store_true",
                   help="write the result into each fired rule's provenance")
    p.add_argument("--families", type=int, default=5, help="families printed")
    p.add_argument("--examples", type=int, default=3,
                   help="wrong and missed examples printed")
    p.add_argument("--note", help="recorded in the report")
    p = common(sub.add_parser("judge", help="a second model's verdict on the sentences "
                                             "and the annotations"))
    p.add_argument("paper")
    p.add_argument("--stage", default="both", choices=("extraction", "annotation", "both"))
    p.add_argument("--finding", nargs="*", help="only these findings (default: all)")
    p.add_argument("--refresh", action="store_true",
                   help="judge again what already carries a current judgement")
    p = common(sub.add_parser("fit-run", help="fit a schema-test run's findings with WARP"))
    p.add_argument("run")
    p.add_argument("--limit", type=int)
    p.add_argument("--force", action="store_true")
    return parser.parse_args(argv)


COMMANDS = {"extract": cmd_extract, "verify": cmd_verify, "fit": cmd_fit, "accept": cmd_accept,
            "validate": cmd_validate, "report": cmd_report, "export": cmd_export,
            "align": cmd_align, "parse": cmd_parse, "patterns": cmd_patterns,
            "cnl": cmd_cnl, "discover": cmd_discover,
            "corpus": cmd_corpus, "cover": cmd_cover, "fit-run": cmd_fit_run,
            "judge": cmd_judge,
            "induce": cmd_induce, "rules": cmd_rules,
            "apply-rules": cmd_apply_rules, "evaluate": cmd_evaluate}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        pipeline = warp_pipeline.WarpPipeline(warp_snapshot.load(args.warp_config))
    except warp_snapshot.SnapshotError as exc:
        print(f"WARP is not ready, so nothing was sent:\n{exc}", file=sys.stderr)
        return 2
    return COMMANDS[args.command](args, pipeline)


if __name__ == "__main__":
    sys.exit(main())
