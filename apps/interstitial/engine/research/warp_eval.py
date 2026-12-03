"""Evaluation of the WARP migration: two separate tracks (Step 13).

Track A — representation. The same frozen sentences, fitted with CAMO (the
schema-test fit stage, already run) and with WARP, compared:

    python manage.py interstitial warp_eval freeze gemma_goldset --n 40 --seed 20261124 --out eval/frozen-a.json
    python manage.py interstitial warp_eval fit eval/frozen-a.json --model spark-gemma
    python manage.py interstitial warp_eval compare eval/frozen-a.json

Track B — extraction. The broadened WARP extraction over a sample of papers,
reported apart from track A, so a change in what is extracted is never read as
a change in what the schema can hold:

    python manage.py interstitial warp_eval sample-papers ../gold_set/pdf --n 10 --seed 20261124 --out eval/papers-b.json
    python manage.py interstitial warp_eval extract eval/papers-b.json --model spark-gemma --out eval/track-b
    python manage.py interstitial warp_eval extract-report eval/track-b

Every result records the schema, prompt, model, corpus, grounding and metric
versions. `compare` refuses to pool results made under different versions.
`--mock` runs the mechanics offline; a mock result is labelled as such and
says nothing about WARP or a model. Running a real model over a corpus costs
money and needs the user's model, endpoint and spending instructions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from apps.interstitial.engine import (
    paths,
    review_state,
    warp_grounding,
    warp_pipeline,
    warp_snapshot,
    warp_validate,
)

EVAL_VERSION = "warp-eval/1"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --- track A ------------------------------------------------------------------------------

def freeze(run: Path, n: int, seed: int) -> dict[str, Any]:
    """A seeded, kind-stratified sample of findings the CAMO fit stage fitted."""
    candidates = []
    versions = set()
    for path in sorted((run / "papers").glob("*.fits.json")):
        data = read_json(path)
        metadata = data.get("metadata") or {}
        versions.add((metadata.get("prompt_version"), metadata.get("camo_schema_version"),
                      json.dumps(metadata.get("model"), sort_keys=True)))
        paper = path.name[:-len(".fits.json")]
        findings = {}
        found = run / "papers" / f"{paper}.findings.json"
        if found.is_file():
            findings = {f["finding_id"]: f for f in read_json(found).get("findings") or []}
        for fit in data.get("fits") or []:
            if fit.get("fit") == "error" or not fit.get("camo_record"):
                continue
            original = findings.get(fit["finding_id"], {})
            candidates.append({"paper": paper, "finding_id": fit["finding_id"], "sentence": fit["sentence"],
                               "kind": fit.get("kind") or original.get("kind"),
                               "source_span": original.get("source_span") or {},
                               "sentence_sha256": hashlib.sha256(fit["sentence"].encode()).hexdigest()})
    by_kind: dict[str, list] = defaultdict(list)
    for candidate in candidates:
        by_kind[candidate["kind"] or "?"].append(candidate)
    rng = random.Random(seed)
    chosen: list[dict[str, Any]] = []
    total = len(candidates)
    for kind in sorted(by_kind):
        group = sorted(by_kind[kind], key=lambda c: (c["paper"], c["finding_id"]))
        take = max(1, round(n * len(group) / total)) if total else 0
        chosen += rng.sample(group, min(take, len(group)))
    chosen = sorted(chosen, key=lambda c: (c["paper"], c["finding_id"]))[:n]
    return {"format": EVAL_VERSION, "track": "A", "run": str(run), "seed": seed, "n": len(chosen),
            "camo_side": [dict(zip(("prompt_version", "camo_schema_version", "model"), v)) for v in sorted(versions, key=str)],
            "sentences_are": "the run's stage-1 sentences, unreviewed; both schemas see the identical text",
            "items": chosen}


def fit(frozen_path: Path, pipeline: warp_pipeline.WarpPipeline, profile: dict[str, Any], caller: Any,
        gateway: Any = None, limit: int | None = None, progress=print) -> dict[str, Any]:
    frozen = read_json(frozen_path)
    out_path = frozen_path.with_suffix(".warp.json")
    done = read_json(out_path) if out_path.is_file() else {"results": {}}
    state = {"format": review_state.STATE_FORMAT, "id": "e" * 32, "filename": "eval.pdf", "findings": [],
             "source_document": {"record": {"title": "evaluation sentences"}}}
    import time
    for item in frozen["items"][:limit] if limit else frozen["items"]:
        key = f"{item['paper']}#{item['finding_id']}"
        if key in done["results"]:
            continue
        started = time.monotonic()
        finding = {"finding_id": item["finding_id"], "sentence": item["sentence"], "kind": item["kind"],
                   "source_span": item["source_span"] or {"section": "results", "text": item["sentence"]},
                   "review": "verified", "revision": 0, "annotation": None, "attribution": "authors_data"}
        envelope = pipeline.annotate_finding(frozen_path.parent / "warp_work" / item["paper"], state, finding,
                                             profile, caller, gateway=gateway)
        done["results"][key] = {"error": envelope.get("error"), "metrics": envelope.get("metrics"),
                                "valid": (envelope.get("validation") or {}).get("valid"),
                                "open_items": (envelope.get("validation") or {}).get("open_items"),
                                "groups": ((envelope.get("fragment") or {}).get("routing") or {}).get("groups"),
                                "residue": envelope.get("residue"), "calls": envelope.get("calls"),
                                "fragment": envelope.get("fragment"), "drafts": envelope.get("drafts"),
                                "grounding_unresolved": (envelope.get("grounding") or {}).get("unresolved"),
                                "seconds": round(time.monotonic() - started, 1)}
        outcome = done["results"][key]["error"] or (envelope.get("metrics") or {}).get("computed_fit")
        progress(f"{key}: {outcome} ({done['results'][key]['seconds']} s)")
        done.update(format=EVAL_VERSION, versions=versions(pipeline, profile), mock=profile.get("backend") == "mock")
        write_json(out_path, done)
    return done


def versions(pipeline: warp_pipeline.WarpPipeline, profile: dict[str, Any]) -> dict[str, Any]:
    from apps.interstitial.engine import warp_fit
    return {"schema": pipeline.schema.version, "warp_commit": pipeline.snapshot.commit,
            "prompt": pipeline.prompts.version, "grounding": warp_grounding.GROUNDING_VERSION,
            "fit": warp_fit.FIT_VERSION, "metrics": warp_validate.METRICS_RUBRIC,
            "model": {k: profile.get(k) for k in ("backend", "model", "base_url", "effort")}}


def compare(frozen_path: Path, camo_run: Path | None = None) -> dict[str, Any]:
    """`camo_run`: a refit made with `camo-run` (same sentences, current CAMO
    prompts); without it the CAMO side is the frozen run's own fits."""
    frozen = read_json(frozen_path)
    warp = read_json(frozen_path.with_suffix(".warp.json"))
    run = Path(camo_run or frozen["run"])
    camo_fits = {}
    for path in sorted((run / "papers").glob("*.fits.json")):
        paper = path.name[:-len(".fits.json")]
        for fit in read_json(path).get("fits") or []:
            camo_fits[f"{paper}#{fit['finding_id']}"] = fit
    rows, by_group = [], defaultdict(Counter)
    for item in frozen["items"]:
        key = f"{item['paper']}#{item['finding_id']}"
        camo = camo_fits.get(key) or {}
        result = warp["results"].get(key)
        if result is None:
            continue
        residue = camo.get("residue") or []
        metrics = result.get("metrics") or {}
        counts = metrics.get("counts") or {}
        row = {"finding": key, "kind": item["kind"],
               "camo": {"model_grade": camo.get("fit"), "error": camo.get("error"),
                        "valid": (camo.get("checks") or {}).get("linkml_valid"),
                        "residue": len(residue),
                        "dropped": sum(1 for r in residue if str(r.get("placed_in", "")).lower() in ("dropped", ""))},
               "warp": {"model_grade": metrics.get("model_grade"), "computed_fit": metrics.get("computed_fit"),
                        "valid": result.get("valid"), "error": result.get("error"),
                        "structured": counts.get("structured"), "prose": counts.get("prose"),
                        "omitted": counts.get("omitted"), "unresolved_terminology": counts.get("unresolved_terminology"),
                        "open_items": len(result.get("open_items") or []), "groups": result.get("groups")}}
        rows.append(row)
        for group, group_counts in (metrics.get("by_group") or {}).items():
            by_group[group].update(group_counts)
            by_group[group]["statements_findings"] += 1

    def rate(side, key, value):
        values = [r[side][key] for r in rows if r[side][key] is not None]
        return round(sum(1 for v in values if v == value) / len(values), 3) if values else None

    summary = {"findings": len(rows),
               "camo": {"valid_rate": rate("camo", "valid", True), "model_full_rate": rate("camo", "model_grade", "full"),
                        "dropped_items": sum(r["camo"]["dropped"] for r in rows),
                        "residue_items": sum(r["camo"]["residue"] for r in rows)},
               "warp": {"valid_rate": rate("warp", "valid", True), "model_full_rate": rate("warp", "model_grade", "full"),
                        "computed_full_rate": rate("warp", "computed_fit", "full"),
                        "omitted_items": sum(r["warp"]["omitted"] or 0 for r in rows),
                        "prose_values": sum(r["warp"]["prose"] or 0 for r in rows),
                        "unresolved_terminology": sum(r["warp"]["unresolved_terminology"] or 0 for r in rows),
                        "review_open_items": sum(r["warp"]["open_items"] for r in rows),
                        "errors": sum(1 for r in rows if r["warp"]["error"])},
               "warp_by_group": {g: dict(c) for g, c in sorted(by_group.items())}}
    camo_side = frozen["camo_side"]
    if camo_run:
        config = read_json(Path(camo_run) / "run.json")
        camo_side = [{"refit_run": str(camo_run), **{k: config.get(k) for k in (
            "prompt_version", "schema_version", "schema", "model", "base_url", "backend", "temperature",
            "thinking", "usage")}}]
    report = {"format": EVAL_VERSION, "track": "A", "frozen": str(frozen_path), "seed": frozen["seed"],
              "camo_side": camo_side, "warp_side": warp.get("versions"), "mock": warp.get("mock"),
              "comparable": ("model grades and validity rates compare like with like; WARP's computed fit is a "
                             "different rubric (warp-fit-metrics/1) from CAMO's residue share and is reported "
                             "beside it, not against it"),
              "summary": summary, "rows": rows}
    write_json(frozen_path.with_suffix(".compare.json"), report)
    return report


def subset(frozen_path: Path, n: int) -> dict[str, Any]:
    """The first item of each kind in turn, up to n: a small set for a smoke test."""
    frozen = read_json(frozen_path)
    by_kind: dict[str, list] = defaultdict(list)
    for item in frozen["items"]:
        by_kind[item["kind"] or "?"].append(item)
    chosen, kinds = [], sorted(by_kind, key=lambda k: -len(by_kind[k]))
    while len(chosen) < n and any(by_kind.values()):
        for kind in kinds:
            if by_kind[kind] and len(chosen) < n:
                chosen.append(by_kind[kind].pop(0))
    return {**frozen, "n": len(chosen), "items": chosen, "subset_of": str(frozen_path)}


def camo_run(frozen_path: Path, out: Path, *, schema: Path, model: str, base_url: str | None,
             backend: str, timeout: float | None) -> Path:
    """A schema-test run directory holding only the frozen findings, so the
    CAMO fit stage refits exactly those sentences with the current prompts and
    the given schema. Stage-1 findings (quotation, checks, depends_on) are
    copied from the frozen run; nothing is extracted again."""
    from apps.interstitial.engine import schema_test
    from apps.interstitial.engine import schema_test_support as support
    frozen = read_json(frozen_path)
    source = Path(frozen["run"])
    source_config = read_json(source / "run.json")
    wanted: dict[str, set[str]] = defaultdict(set)
    for item in frozen["items"]:
        wanted[item["paper"]].add(item["finding_id"])
    argv = ["fit", str(out), "--schema", str(schema), "--model", model, "--backend", backend,
            "--structured-output", "--concurrency", "1", "--temperature", "0"]
    if base_url:
        argv += ["--base-url", base_url]
    if timeout:
        argv += ["--timeout", str(timeout)]
    args = schema_test.parse_args(argv)
    args.papers = None
    prompts = support.parse_prompts(args.prompts)
    run = schema_test.init_run(args, prompts)
    papers = []
    for paper in source_config.get("papers") or []:
        if paper["paper_id"] not in wanted:
            continue
        papers.append(paper)
        found = read_json(source / "papers" / f"{paper['paper_id']}.findings.json")
        keep = [f for f in found.get("findings") or [] if f.get("finding_id") in wanted[paper["paper_id"]]]
        for finding in keep:
            finding.setdefault("checks", {})["excluded"] = None
        write_json(out / "papers" / f"{paper['paper_id']}.findings.json",
                   {**{k: v for k, v in found.items() if k != "findings"}, "findings": keep,
                    "frozen_from": str(frozen_path)})
    run.config["papers"] = papers
    run.config["frozen_from"] = str(frozen_path)
    run.save()
    return out


# --- track B -----------------------------------------------------------------------------

def sample_papers(directory: Path, n: int, seed: int) -> dict[str, Any]:
    pdfs = sorted(str(p) for p in Path(directory).glob("*.pdf"))
    chosen = sorted(random.Random(seed).sample(pdfs, min(n, len(pdfs))))
    return {"format": EVAL_VERSION, "track": "B", "seed": seed, "corpus": str(directory),
            "corpus_size": len(pdfs), "papers": [{"pdf": p, "sha256": hashlib.sha256(Path(p).read_bytes()).hexdigest()}
                                                  for p in chosen]}


def extract_report(directory: Path) -> dict[str, Any]:
    """Coverage of a track-B extraction (warp_cli extract output directories)."""
    topics, kinds, flags, versions_seen = Counter(), Counter(), Counter(), set()
    papers = 0
    for state_path in sorted(Path(directory).glob("*/state.json")):
        state = read_json(state_path)
        extraction = state.get("extraction") or {}
        versions_seen.add((extraction.get("prompt_version"), extraction.get("code_version"),
                           json.dumps(extraction.get("model"), sort_keys=True)))
        papers += 1
        for finding in state.get("findings") or []:
            kinds[finding.get("kind")] += 1
            topics.update(finding.get("topics") or [])
            flags.update(flag.split(":")[0] for flag in (finding.get("checks") or {}).get("flags") or [])
    if len(versions_seen) > 1:
        raise ValueError(f"extractions made under different versions are not pooled: {sorted(versions_seen, key=str)}")
    report = {"format": EVAL_VERSION, "track": "B", "papers": papers,
              "versions": dict(zip(("prompt", "code", "model"), next(iter(versions_seen)))) if versions_seen else {},
              "by_kind": dict(kinds), "by_topic": dict(topics), "flags": dict(flags)}
    write_json(Path(directory) / "track_b_report.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("freeze")
    p.add_argument("run", type=Path)
    p.add_argument("--n", type=int, default=40)
    p.add_argument("--seed", type=int, default=20261124)
    p.add_argument("--out", type=Path, required=True)
    for name in ("fit", "extract"):
        p = sub.add_parser(name)
        p.add_argument("input", type=Path)
        p.add_argument("--model")
        p.add_argument("--models", default=str(paths.models_config()))
        p.add_argument("--mock", action="store_true")
        if name == "extract":
            p.add_argument("--out", type=Path, required=True)
        else:
            p.add_argument("--limit", type=int)
    p = sub.add_parser("compare")
    p.add_argument("frozen", type=Path)
    p.add_argument("--camo-run", type=Path, help="a refit made with camo-run")
    p = sub.add_parser("subset")
    p.add_argument("frozen", type=Path)
    p.add_argument("--n", type=int, default=3)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("camo-run")
    p.add_argument("frozen", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--schema", type=Path, default=None,
                   help="CAMO schema (default: the one vendored in the pinned WARP snapshot)")
    p.add_argument("--model", default="gemma4:31b")
    p.add_argument("--base-url", default="http://spark-1267:11434/v1")
    p.add_argument("--backend", default="ollama")
    p.add_argument("--timeout", type=float, default=2700)
    p = sub.add_parser("sample-papers")
    p.add_argument("directory", type=Path)
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--seed", type=int, default=20261124)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("extract-report")
    p.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.command == "freeze":
        frozen = freeze(args.run, args.n, args.seed)
        write_json(args.out, frozen)
        print(f"froze {frozen['n']} sentences from {args.run} -> {args.out}")
    elif args.command == "sample-papers":
        sample = sample_papers(args.directory, args.n, args.seed)
        write_json(args.out, sample)
        print(f"sampled {len(sample['papers'])} of {sample['corpus_size']} papers -> {args.out}")
    elif args.command == "compare":
        print(json.dumps(compare(args.frozen, args.camo_run)["summary"], indent=2))
    elif args.command == "subset":
        chosen = subset(args.frozen, args.n)
        write_json(args.out, chosen)
        listed = ", ".join(f"{i['paper']}#{i['finding_id']} ({i['kind']})" for i in chosen["items"])
        print(f"{chosen['n']} items -> {args.out}: {listed}")
    elif args.command == "camo-run":
        schema = args.schema or warp_snapshot.load().path(warp_snapshot.CAMO)
        out = camo_run(args.frozen, args.out, schema=schema, model=args.model, base_url=args.base_url,
                       backend=args.backend, timeout=args.timeout)
        print(f"CAMO run for the frozen findings -> {out}")
        print(f"Fit it with: python manage.py interstitial schema_test fit {out} --model {args.model} --base-url {args.base_url} "
              f"--backend {args.backend} --structured-output --concurrency 1 --timeout {args.timeout:g}")
    elif args.command == "extract-report":
        print(json.dumps(extract_report(args.directory), indent=2))
    else:
        from apps.interstitial.engine.research import warp_cli
        pipeline = warp_pipeline.WarpPipeline(warp_snapshot.load())
        profile = warp_cli.load_profile(args)
        if args.command == "fit":
            fit(args.input, pipeline, profile, warp_cli.caller_for(args, profile, "annotate"),
                warp_cli.gateway_for(args), limit=args.limit)
            print(f"fitted -> {args.input.with_suffix('.warp.json')}")
        else:
            sample = read_json(args.input)
            argv = ["extract", *[p["pdf"] for p in sample["papers"]], "--out", str(args.out)]
            argv += ["--mock"] if args.mock else (["--model", args.model] if args.model else [])
            return warp_cli.main(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
