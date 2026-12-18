"""Pass 1 pilot evaluation: compare LLM-drafted EcoStudy fields against human-verified values.

Reads saved review-state JSON files (or state dicts) and computes per-field:
- total verified studies evaluated
- exact match rate between initial LLM proposal (`original_value`) and verified `value`
- false-positive rate (LLM proposed a non-empty value, human cleared it to None/empty/unclear)
- false-negative rate (LLM left blank/unclear, human filled a value)
- coordinate parse success rate (printed string -> valid StudyCoordinates without warnings)

Framework-free so it can run on exported review bundles or local paper directories.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Iterable

from apps.interstitial.engine import warp_design


def _empty(val: Any) -> bool:
    return val in (None, "", [], "unclear")


def evaluate_states(states: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate Pass 1 field accuracy across verified study records."""
    per_field: dict[str, dict[str, int]] = {
        name: {
            "evaluated": 0,
            "exact_match": 0,
            "edited": 0,
            "false_positive": 0,
            "false_negative": 0,
        }
        for name in warp_design.STUDY_FIELDS
    }
    studies_evaluated = 0
    coords_printed = 0
    coords_parsed = 0

    for state in states:
        design = state.get("design") or {}
        for study in design.get("studies") or []:
            if study.get("review") != "verified":
                continue
            studies_evaluated += 1
            fields = study.get("fields") or {}
            for name in warp_design.STUDY_FIELDS:
                slot = fields.get(name) or {}
                orig = slot.get("original_value")
                final = slot.get("value")
                bucket = per_field[name]
                bucket["evaluated"] += 1
                if orig == final:
                    bucket["exact_match"] += 1
                else:
                    bucket["edited"] += 1
                    if not _empty(orig) and _empty(final):
                        bucket["false_positive"] += 1
                    elif _empty(orig) and not _empty(final):
                        bucket["false_negative"] += 1
            printed = (fields.get("printed_coordinates") or {}).get("value")
            if printed:
                coords_printed += 1
                derived = study.get("derived") or {}
                if derived.get("study_coordinates") and not derived.get("coordinate_warnings"):
                    coords_parsed += 1

    rates = {}
    for name, b in per_field.items():
        n = b["evaluated"]
        rates[name] = {
            **b,
            "exact_match_rate": round(b["exact_match"] / n, 3) if n else None,
            "false_positive_rate": round(b["false_positive"] / n, 3) if n else None,
        }
    return {
        "studies_evaluated": studies_evaluated,
        "coordinates": {
            "printed": coords_printed,
            "parsed_cleanly": coords_parsed,
            "parse_rate": round(coords_parsed / coords_printed, 3) if coords_printed else None,
        },
        "fields": rates,
    }


def main(argv: list[str] | None = None) -> int:
    paths = [Path(arg) for arg in (argv or sys.argv[1:])]
    if not paths:
        print("Usage: study_pilot_eval.py STATE.json [STATE.json ...]", file=sys.stderr)
        return 2
    states = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    print(json.dumps(evaluate_states(states), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
