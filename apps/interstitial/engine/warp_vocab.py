"""WARP vocabulary proposals: collect, review, apply (Step 11).

    python manage.py interstitial warp_vocab collect web_data/<id> papers/<id> x.warp.review.yaml --workspace vocab_review
    python manage.py interstitial warp_vocab lookup --workspace vocab_review [--offline]
    python manage.py interstitial warp_vocab apply --workspace vocab_review --destination C:/path/to/warp-curation [--write]

Three things are kept apart, each named explicitly:

- the **schema source**: the pinned, verified WARP snapshot (warp_snapshot.py),
  read-only; its local term register (`vocab/local/`) is what proposals are
  checked against;
- the **terminology sources**: what grounding already retrieved (in each
  annotation's audit) and, on request, TS4NFDI again through the cached
  gateway (`lookup`);
- the **proposal destination**: a WARP working copy given with
  `--destination` at apply time. Never the snapshot, and never written during
  annotation.

`collect` reads annotations (web or CLI paper directories, review bundles,
StatementSets) without any network or model call and writes a review
workspace: `proposals.yaml` (`warp-vocab-proposals/1`) and a `review.tsv`
worksheet. Each entry is one of:

- `local_class` / `local_concept`: a draft WARP register entry (`term:` for an
  OWL class that a template variable can take, `concept:`/`place:` for a SKOS
  concept used as a value), with definition, broader record, kind, target,
  the upstream status WARP's register requires, and every occurrence;
- `reuse`: the concept already has a register entry or a retrieved term, so
  nothing new is needed;
- `lookup_incomplete`: the search failed or was partial, which is not evidence
  that no term exists, so it gets a lookup, not a proposal;
- `no_match`: a complete lookup found nothing and the target accepts no local
  term (a template variable without `term`), so it stays unresolved;
- `deprecated_in_use` / `placeholder`: a register entry WARP has retired
  (shown with its replacement) or a `TODO:` placeholder in an annotation.

Re-running `collect` keeps the reviewer's edits on every proposal whose
content has not changed. `apply` writes only approved entries, refuses what
WARP's register would refuse (missing fields for the status, a prefix that is
not WARP's, a duplicate IRI, a SKOS concept promoted to a class by changing its
prefix), and by default only shows the change (dry run). After a real apply,
the WARP change is committed upstream by a person and a new snapshot is
acquired: the running tool keeps reading its pinned snapshot until then.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

import yaml

from apps.interstitial.engine import warp_export
from apps.warp.core import warp_adapter, warp_identifiers, warp_snapshot
from apps.warp.core.vocab_sources import normalize

FORMAT = "warp-vocab-proposals/1"
REVIEW_FIELDS = ["proposal_id", "decision", "action", "id", "label", "definition", "broader", "kind",
                 "upstream_status", "upstream_target", "upstream_reason", "occurrences", "note"]
SCHEMES = {"term": ("local-classes", "class"), "concept": ("local-concepts", "concept"),
           "place": ("local-places", "concept"), "wplace": ("local-places", "concept")}
STATUS_NEEDS = {"not_checked": (), "to_request": ("target",), "requested": ("target", "issue"),
                "accepted": ("target", "replaced_by"), "not_appropriate": ("reason",)}


def _id(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:10]


# --- reading annotations ---------------------------------------------------------------

def envelopes(source: Path) -> Iterable[tuple[str, dict[str, Any]]]:
    """(where, annotation envelope) from a paper directory or a review bundle."""
    if source.is_dir():
        state = json.loads((source / "state.json").read_text(encoding="utf-8"))
        for finding in state.get("findings") or []:
            if isinstance(finding.get("annotation"), dict):
                yield f"{state.get('filename', source.name)}#{finding['finding_id']}", finding["annotation"]
        return
    data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    if data.get("format") in warp_export.BUNDLE_FORMATS:
        for finding in data.get("findings") or []:
            if isinstance(finding.get("annotation"), dict):
                yield f"{data['paper'].get('filename')}#{finding['finding_id']}", finding["annotation"]


def statement_sets(source: Path) -> Iterable[dict[str, Any]]:
    if source.is_dir():
        state = json.loads((source / "state.json").read_text(encoding="utf-8"))
        assembly = state.get("assembly") or {}
        if assembly.get("statement_set"):
            yield assembly["statement_set"]
        return
    data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    if data.get("format") in warp_export.BUNDLE_FORMATS:
        export = data.get("statement_set_export") or {}
        if export.get("statement_set"):
            yield export["statement_set"]
    elif "id" in data and any(k.endswith("_statements") for k in data):
        yield data


# --- collecting ----------------------------------------------------------------------------

class Collector:
    def __init__(self, schema: warp_adapter.WarpSchema) -> None:
        self.schema = schema
        self.register = warp_identifiers.Register.load(schema.snapshot)
        self.prefixes = warp_identifiers.PrefixMap(schema)
        self.entries: dict[str, dict[str, Any]] = {}

    def _entry(self, key: tuple, base: dict[str, Any], occurrence: dict[str, Any]) -> None:
        proposal_id = _id(*key)
        entry = self.entries.setdefault(proposal_id, {"proposal_id": proposal_id, **base, "occurrences": []})
        if occurrence not in entry["occurrences"]:
            entry["occurrences"].append(occurrence)

    def register_match(self, label: str, kind: str | None = None) -> dict[str, Any] | None:
        wanted = normalize(label)
        for term in self.register.terms.values():
            if normalize(term["label"]) == wanted and (kind is None or term["kind"] == kind):
                return term
        return None

    def from_envelope(self, where: str, envelope: dict[str, Any]) -> None:
        grounding = envelope.get("grounding") or {}
        for proposal in grounding.get("proposals") or []:
            prefix = proposal["id"].split(":", 1)[0]
            kind = "class" if prefix == "term" else "concept"
            existing = self.register_match(proposal["label"], kind)
            occurrence = {"where": where, **{k: v for k, v in (proposal.get("occurrences") or [{}])[0].items()
                                             if k != "finding_id"}, "target": proposal.get("target")}
            if existing:
                self._entry(("reuse", existing["id"]), {"action": "reuse", "id": existing["id"],
                            "label": existing["label"], "definition": existing["definition"], "kind": kind,
                            "note": "already in WARP's register; no new term needed"}, occurrence)
                continue
            upstream = dict(proposal.get("upstream") or {"status": "not_checked"})
            self._entry(("local", proposal["id"], kind), {
                "action": "local_class" if kind == "class" else "local_concept", "id": proposal["id"],
                "label": proposal["label"], "definition": proposal.get("definition", ""),
                "broader": proposal.get("broader"), "kind": kind, "upstream": upstream,
                "target": proposal.get("target")}, occurrence)
        for item in grounding.get("unresolved") or []:
            if item.get("proposal"):
                continue
            occurrence = {"where": where, "target": item.get("target"), "why": item.get("why")}
            if not item.get("lookup_complete"):
                self._entry(("lookup", normalize(item["label"]), item.get("target")), {
                    "action": "lookup_incomplete", "label": item["label"], "target": item.get("target"),
                    "note": "the search failed or was partial: look again before deciding anything"}, occurrence)
            else:
                self._entry(("nomatch", normalize(item["label"]), item.get("target")), {
                    "action": "no_match", "label": item["label"], "target": item.get("target"),
                    "note": "a complete search found nothing this target can take; it stays unresolved"},
                    occurrence)
        for concept in grounding.get("concepts") or []:
            for dropped in (concept.get("search") or {}).get("obsolete_dropped") or []:
                self._entry(("obsolete", dropped), {"action": "deprecated_in_use", "id": dropped,
                            "label": (concept.get("concept") or {}).get("label"),
                            "note": "retrieved but obsolete, so it was never offered; check its replacement"},
                            {"where": where})

    def from_statement_set(self, where: str, data: dict[str, Any]) -> None:
        for path, owner, view, value in self.schema.walk(data, "StatementSet"):
            if view is None:
                continue
            for item in value if isinstance(value, list) else [value]:
                if not isinstance(item, str) or ":" not in item or " " in item:
                    continue
                prefix = item.split(":", 1)[0]
                if prefix == "TODO":
                    self._entry(("todo", item), {"action": "placeholder", "id": item,
                                "note": "a TODO: placeholder: the lookup has not been done (not a missing term)"},
                                {"where": f"{where}:{path}"})
                elif prefix in SCHEMES:
                    term = self.register.terms.get(item)
                    if term is None:
                        self._entry(("unregistered", item), {"action": "local_concept" if SCHEMES[prefix][1] ==
                                    "concept" else "local_class", "id": item, "label": item.split(":", 1)[1],
                                    "definition": "", "kind": SCHEMES[prefix][1],
                                    "upstream": {"status": "not_checked"},
                                    "note": "used but not in WARP's register"}, {"where": f"{where}:{path}"})
                    elif term.get("replaced_by") or term.get("status") == "accepted":
                        self._entry(("deprecated", item), {"action": "deprecated_in_use", "id": item,
                                    "label": term["label"], "replaced_by": term.get("replaced_by"),
                                    "note": f"WARP retired this term; use {term.get('replaced_by')}"},
                                    {"where": f"{where}:{path}"})


def collect(schema: warp_adapter.WarpSchema, sources: list[Path]) -> list[dict[str, Any]]:
    collector = Collector(schema)
    for source in sources:
        for where, envelope in envelopes(source):
            collector.from_envelope(where, envelope)
        for data in statement_sets(source):
            collector.from_statement_set(source.name, data)
    order = ["local_class", "local_concept", "reuse", "lookup_incomplete", "no_match", "deprecated_in_use",
             "placeholder"]
    return sorted(collector.entries.values(), key=lambda e: (order.index(e["action"]), e.get("label") or ""))


# --- the workspace ---------------------------------------------------------------------------

def _row(entry: dict[str, Any], decision: dict[str, Any] | None = None) -> dict[str, str]:
    decision = decision or {}
    upstream = entry.get("upstream") or {}
    row = {"proposal_id": entry["proposal_id"], "decision": decision.get("decision", "pending"),
           "action": entry["action"], "id": entry.get("id") or "", "label": entry.get("label") or "",
           "definition": entry.get("definition") or "", "broader": entry.get("broader") or "",
           "kind": entry.get("kind") or "", "upstream_status": upstream.get("status", ""),
           "upstream_target": upstream.get("target", ""), "upstream_reason": upstream.get("reason", ""),
           "occurrences": str(len(entry.get("occurrences") or [])), "note": entry.get("note") or ""}
    for key in ("id", "label", "definition", "broader", "upstream_status", "upstream_target", "upstream_reason"):
        if decision.get(key):
            row[key] = decision[key]
    return row


def read_worksheet(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8", newline="") as handle:
        return {row["proposal_id"]: row for row in csv.DictReader(handle, delimiter="\t")}


def write_workspace(workspace: Path, entries: list[dict[str, Any]], schema: warp_adapter.WarpSchema,
                    sources: list[Path]) -> dict[str, Any]:
    """Write proposals and the worksheet, keeping edits on unchanged proposals."""
    workspace.mkdir(parents=True, exist_ok=True)
    previous = {e["proposal_id"]: e for e in (yaml.safe_load((workspace / "proposals.yaml").read_text(
        encoding="utf-8")) or {}).get("proposals", [])} if (workspace / "proposals.yaml").is_file() else {}
    edits = read_worksheet(workspace / "review.tsv")
    rows, kept = [], 0
    for entry in entries:
        decision = None
        before = previous.get(entry["proposal_id"])
        if entry["proposal_id"] in edits and before and _content(before) == _content(entry):
            decision = edits[entry["proposal_id"]]
            kept += 1
        rows.append(_row(entry, decision))
    payload = {"format": FORMAT, "schema_source": schema.snapshot.provenance(),
               "sources": [str(s) for s in sources], "proposals": entries}
    (workspace / "proposals.yaml").write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
                                              encoding="utf-8")
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=REVIEW_FIELDS, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    (workspace / "review.tsv").write_text(out.getvalue(), encoding="utf-8")
    return {"proposals": len(entries), "kept_edits": kept}


def _content(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k != "occurrences"}


# --- applying -----------------------------------------------------------------------------------

def register_entry(row: dict[str, str]) -> dict[str, Any]:
    upstream = {"status": row["upstream_status"] or "not_checked"}
    if row.get("upstream_target"):
        upstream["target"] = row["upstream_target"]
    if row.get("upstream_reason"):
        upstream["reason"] = row["upstream_reason"]
    entry: dict[str, Any] = {"id": row["id"].split(":", 1)[1], "label": row["label"], "definition": row["definition"]}
    if row.get("broader"):
        entry["broader"] = row["broader"]
    entry["upstream"] = upstream
    return entry


def check_row(row: dict[str, str], proposal: dict[str, Any], register: warp_identifiers.Register,
              seen: set[str]) -> list[str]:
    problems = []
    prefix = row["id"].split(":", 1)[0] if ":" in row["id"] else ""
    if prefix not in SCHEMES:
        problems.append(f"{row['id']}: the prefix must be one of WARP's register prefixes ({', '.join(SCHEMES)})")
    elif SCHEMES[prefix][1] != proposal.get("kind"):
        problems.append(f"{row['id']}: a {proposal.get('kind')} cannot be written under {prefix}: "
                        "a SKOS concept is never promoted to a class (or back) by its prefix")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", row["id"].split(":", 1)[-1]):
        problems.append(f"{row['id']}: the local id must be lower-case letters, digits, - or _")
    if row["id"] in register.terms or row["id"] in seen:
        problems.append(f"{row['id']}: already in the register (duplicate IRI)")
    if not row["label"].strip() or not row["definition"].strip():
        problems.append(f"{row['id']}: label and definition are required")
    status = row.get("upstream_status") or "not_checked"
    if status not in STATUS_NEEDS:
        problems.append(f"{row['id']}: unknown upstream status {status!r}")
    else:
        for needed in STATUS_NEEDS[status]:
            if not row.get(f"upstream_{needed}"):
                problems.append(f"{row['id']}: upstream status {status} needs {needed}")
    return problems


def apply(schema: warp_adapter.WarpSchema, workspace: Path, destination: Path | None,
          write: bool = False) -> dict[str, Any]:
    if destination is not None:
        destination = destination.resolve()
        if destination == schema.snapshot.root.resolve() or schema.snapshot.root.resolve() in destination.parents:
            raise ValueError("The snapshot is immutable: give a WARP working copy as --destination.")
    payload = yaml.safe_load((workspace / "proposals.yaml").read_text(encoding="utf-8")) or {}
    proposals = {p["proposal_id"]: p for p in payload.get("proposals") or []}
    rows = read_worksheet(workspace / "review.tsv")
    register = warp_identifiers.Register.load(schema.snapshot)
    approved, problems = [], []
    seen: set[str] = set()
    for proposal_id, row in rows.items():
        if row.get("decision") != "approve":
            continue
        proposal = proposals.get(proposal_id)
        if proposal is None:
            problems.append(f"{proposal_id}: not in proposals.yaml (collect again)")
            continue
        if proposal["action"] not in ("local_class", "local_concept"):
            problems.append(f"{proposal_id}: a {proposal['action']} item adds nothing to the register")
            continue
        found = check_row(row, proposal, register, seen)
        problems += found
        if not found:
            seen.add(row["id"])
            approved.append((row["id"].split(":", 1)[0], register_entry(row)))
    plan: dict[str, Any] = {"approved": [f"{prefix}:{entry['id']}" for prefix, entry in approved], "problems": problems,
            "destination": str(destination) if destination else None, "written": []}
    if problems or not write:
        return plan
    if destination is None:
        raise ValueError("--write needs --destination (a WARP working copy)")
    for prefix, entry in approved:
        scheme_id, kind = SCHEMES[prefix]
        path = destination / "vocab" / "local" / f"{scheme_id}.yaml"
        data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {
            "scheme": {"id": scheme_id, "label": f"WARP {scheme_id.replace('-', ' ')}", "prefix": prefix,
                       "kind": kind}, "terms": []}
        if data["scheme"].get("prefix") != prefix:
            raise ValueError(f"{path} is the {data['scheme'].get('prefix')}: scheme, not {prefix}:")
        if any(t["id"] == entry["id"] for t in data.get("terms") or []):
            raise ValueError(f"{prefix}:{entry['id']} is already in {path}")
        data.setdefault("terms", []).append(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
        plan["written"].append(str(path))
    plan["next"] = ("Review and commit the register change in the WARP working copy, run its `make vocab` and "
                    "checks, then `python manage.py warp acquire --revision <new commit> --pin` here. "
                    "Annotations keep using the pinned snapshot until then.")
    return plan


# --- lookups -------------------------------------------------------------------------------------

def lookup(schema: warp_adapter.WarpSchema, workspace: Path, gateway: Any = None, offline: bool = False) -> int:
    """Search again for incomplete lookups (cached responses are reused)."""
    payload = yaml.safe_load((workspace / "proposals.yaml").read_text(encoding="utf-8")) or {}
    if gateway is None:
        from apps.warp.core.warp_terms import Gateway
        gateway = Gateway(workspace / "http_cache", warp_identifiers.PrefixMap(schema).map)
        gateway.http.offline = offline
    changed = 0
    for entry in payload.get("proposals") or []:
        if entry["action"] != "lookup_incomplete":
            continue
        result = gateway.search({"label": entry["label"], "synonyms": [], "kind": "other"})
        entry["lookup"] = {"errors": result.get("errors") or [],
                           "candidates": [{k: c.get(k) for k in ("id", "label", "definition")}
                                          for c in result.get("candidates") or []][:8]}
        if not result.get("errors"):
            entry["action"] = "no_match" if not result.get("candidates") else "lookup_complete"
            entry["note"] = ("a complete search found candidates: reconcile them in an annotation"
                             if result.get("candidates") else "a complete search found nothing")
            changed += 1
    (workspace / "proposals.yaml").write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
                                              encoding="utf-8")
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warp_vocab", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--warp-config", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("collect")
    p.add_argument("sources", nargs="+", type=Path)
    p.add_argument("--workspace", type=Path, required=True)
    p = sub.add_parser("lookup")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--offline", action="store_true")
    p = sub.add_parser("apply")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--destination", type=Path)
    p.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    try:
        schema = warp_adapter.open_schema(warp_snapshot.load(args.warp_config))
    except warp_snapshot.SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.command == "collect":
        entries = collect(schema, args.sources)
        result = write_workspace(args.workspace, entries, schema, args.sources)
        print(f"{result['proposals']} item(s) in {args.workspace / 'review.tsv'}; "
              f"{result['kept_edits']} earlier edit(s) kept. Nothing was published.")
    elif args.command == "lookup":
        print(f"{lookup(schema, args.workspace, offline=args.offline)} lookup(s) completed")
    else:
        try:
            plan = apply(schema, args.workspace, args.destination, args.write)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(yaml.safe_dump(plan, sort_keys=False, allow_unicode=True))
        return 1 if plan["problems"] else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
