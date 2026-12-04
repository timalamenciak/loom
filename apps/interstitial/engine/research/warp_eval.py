"""Evaluation of WARP extraction over a sample of papers (Step 13, track B).

(Track A, the CAMO-versus-WARP representation comparison, was removed with
CAMO; it is in the history before the WARP-only release.)

    python manage.py interstitial warp_eval sample-papers ../gold_set/pdf --n 10 --seed 20261124 --out eval/papers-b.json
    python manage.py interstitial warp_eval extract eval/papers-b.json --model spark-gemma --out eval/track-b
    python manage.py interstitial warp_eval extract-report eval/track-b

Every result records the prompt, code and model versions; the report refuses
to pool extractions made under different versions.
`--mock` runs the mechanics offline; a mock result is labelled as such and
says nothing about WARP or a model. Running a real model over a corpus costs
money and needs the user's model, endpoint and spending instructions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

from apps.interstitial.engine import paths

EVAL_VERSION = "warp-eval/1"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# --- track B -----------------------------------------------------------------------------

def sample_papers(directory: Path, n: int, seed: int) -> dict[str, Any]:
    pdfs = sorted(str(p) for p in Path(directory).glob("*.pdf"))
    chosen = sorted(random.Random(seed).sample(pdfs, min(n, len(pdfs))))
    return {"format": EVAL_VERSION, "track": "B", "seed": seed, "corpus": str(directory),
            "corpus_size": len(pdfs), "papers": [{"pdf": p, "sha256": hashlib.sha256(Path(p).read_bytes()).hexdigest()}
                                                  for p in chosen]}


def extract_report(directory: Path) -> dict[str, Any]:
    """Coverage of a track-B extraction (warp_cli extract output directories)."""
    topics: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    flags: Counter[str] = Counter()
    versions_seen: set[tuple[Any, ...]] = set()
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
    p = sub.add_parser("extract")
    p.add_argument("input", type=Path)
    p.add_argument("--model")
    p.add_argument("--models", default=str(paths.models_config()))
    p.add_argument("--mock", action="store_true")
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("sample-papers")
    p.add_argument("directory", type=Path)
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--seed", type=int, default=20261124)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("extract-report")
    p.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.command == "sample-papers":
        sample = sample_papers(args.directory, args.n, args.seed)
        write_json(args.out, sample)
        print(f"sampled {len(sample['papers'])} of {sample['corpus_size']} papers -> {args.out}")
    elif args.command == "extract-report":
        print(json.dumps(extract_report(args.directory), indent=2))
    else:
        from apps.interstitial.engine.research import warp_cli
        sample = read_json(args.input)
        argv = ["extract", *[p["pdf"] for p in sample["papers"]], "--out", str(args.out)]
        argv += ["--mock"] if args.mock else (["--model", args.model] if args.model else [])
        return warp_cli.main(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
