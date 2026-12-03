"""Check the ontology terms missed by the WARP smoke test, without model calls.

python manage.py interstitial warp_retrieval_smoke          # retrieve missing responses, cache them
python manage.py interstitial warp_retrieval_smoke --offline  # replay those responses
"""
from __future__ import annotations

import argparse
from pathlib import Path

from apps.interstitial.engine.warp_grounding import GROUNDING_VERSION
from apps.warp.core import warp_adapter
from apps.warp.core.vocab_sources import write_json
from apps.warp.core.warp_identifiers import PrefixMap, Target
from apps.warp.core.warp_terms import TargetedGateway

# IDs checked against provider records on 2026-11-25; retrieval must still
# discover them by name, never inject these expected IDs into the candidates.
CASES = [
    ("soil", "ENVO", "environment", "ENVO:00001998"),
    ("peat", "ENVO", "environment", "ENVO:00005774"),
    ("height", "PATO", "quality", "PATO:0000119"),
    ("Cakile edentula", "NCBITaxon", "taxon", "NCBITaxon:349956"),
    ("fencing", "ELMO", "intervention", "ELMO:3620031"),
    ("planting", "ELMO", "intervention", "ELMO:3620601"),
    ("seeding", "ELMO", "intervention", "ELMO:3620609"),
    ("fertilizer application", "ELMO", "intervention", "ELMO:3620502"),
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("eval/retrieval-smoke"))
    args = parser.parse_args(argv)
    schema = warp_adapter.open_schema()
    gateway = TargetedGateway(args.out / "http_cache", PrefixMap(schema).map)
    gateway.http.offline = args.offline
    results = []
    for label, prefix, kind, expected in CASES:
        result = gateway.search({"label": label, "kind": kind}, Target("smoke", (prefix,), "class"))
        passed = not result["errors"] and any(
            c["id"] == expected and not c.get("obsolete") and
            (c.get("definition") or kind == "taxon") for c in result["candidates"])
        results.append({"query": label, "expected": expected, "passed": bool(passed), **result})
        print(f"{'PASS' if passed else 'FAIL'}: {label} -> {expected}", flush=True)
    write_json(args.out / "retrieval.json", {
        "grounding_version": GROUNDING_VERSION, "offline": args.offline,
        "results": results, "retrievals": gateway.http.log})
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
