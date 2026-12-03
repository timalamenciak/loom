"""Migrate saved CAMO work to WARP, without losing review history (Step 12).

    python manage.py interstitial migrate_camo preview web_data/<id> [more sources]
    python manage.py interstitial migrate_camo apply web_data/<id> --out migrated_warp
    python manage.py interstitial migrate_camo refit migrated_warp/<new id> --finding f3 --model spark-gemma

Sources: a saved web paper (a `web_data/<id>/` directory), a downloaded CAMO
record (`interstitial-camo-review/1` or `interstitial-camo-graphs/1` YAML) or
a schema-test run directory (`run.json` + `papers/*.fits.json`). Originals are
only read: output goes to a separate destination (default `migrated_warp/`),
as one format-2 WARP paper directory per source paper, with a
`migration_report.yaml` beside it.

The mapping is WARP's own table (WARP README section 5,
`warp-from-camo/1`): edge fields to CausalStatement and its predicate
qualifiers, `direction`/`strength` renamed to `causal_direction`/
`effect_strength`, `context_dependence` to `context`, the edge id kept as
`camo_edge_id`, node ids to handles (with an old-to-new table). For earlier
CAMO versions only documented, unambiguous renames are applied
(`claim_strength` → `causal_language`); `token_or_type` is mapped by WARP's
default (token → assertional, type → prototypical) and marked for review.
Nothing is guessed: seasons outside SeasonEnum, `evidential_basis` (an
evidence line needs a direction nobody assessed), `certainty_grade` (not an
evidence assessment), CAMO's workflow fields and anything unknown are kept in
the report, field by field. Every source field is counted as mapped,
preserved outside the schema, or unresolved.

Review history: the reviewed sentence, generated sentence, quotation,
sentence verification, revision, timestamps, model settings and lookup
history are carried over, each in its own place. A sentence verified in CAMO
stays verified; its new WARP annotation is **not** accepted: a person
reviews the converted structure. No model is called by preview or apply.
`refit` sends chosen findings through the WARP pipeline, keeping the migrated
annotation as history.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Iterable

import yaml

from apps.interstitial.engine import paths, review_state, warp_pipeline
from apps.warp.core import warp_adapter, warp_fragment, warp_snapshot

MAPPING_VERSION = "warp-from-camo/1"
QUALIFIERS = ("philosophical_accounts", "necessity", "sufficiency", "temporal_ordering", "mediation",
              "moderation", "specificity", "stability", "determinism", "proximate_distal",
              "contributing_sole", "reversibility", "proportionality")
SAME = ("subject", "predicate", "object", "negated", "causal_language", "scope", "comparator",
        "ecosystem_context", "temporal_extent", "dose", "dose_level")
RENAMED = {"direction": "predicate_qualifiers.causal_direction",
           "strength": "predicate_qualifiers.effect_strength", "context_dependence": "context",
           "id": "camo_edge_id"}
FROM_FINDING = ("original_sentence", "source_spans", "source_document")  # rewritten from the finding
PRESERVED = {"evidential_basis": "an evidence line needs a direction of evidence nobody assessed",
             "certainty_grade": "not an evidence assessment; kept until its target and assessor are known",
             "annotation_confidence": "CAMO workflow metadata, not yet mapped by WARP",
             "annotation_notes": "CAMO workflow metadata, not yet mapped by WARP",
             "fcm_weight": "rendering metadata, derived downstream in WARP",
             "fcm_weight_source": "rendering metadata, derived downstream in WARP",
             "annotator": "recorded as the annotation's model in record metadata",
             "annotation_timestamp": "recorded as dateRecordCreated"}
LEGACY_RENAMES = {"claim_strength": "causal_language"}
TOKEN_OR_TYPE = {"token": "assertional", "type": "prototypical"}
NODE_KEEP = ("name", "entity_type", "entity_term", "measured_attribute", "state_or_change_qualifier", "applied_to",
             "components", "spatial_grain", "composition", "nativeness_basis", "life_stage", "life_stage_term",
             "variable_key", "parameter_options")
NODE_REFERENCE_PATHS = ("mediation.mediator_node_ids", "moderation.moderator_node_ids")


# --- reading sources ----------------------------------------------------------------------

def detect(path: Path) -> str:
    if path.is_dir() and (path / "state.json").is_file():
        state = json.loads((path / "state.json").read_text(encoding="utf-8"))
        return "web_paper" if review_state.is_legacy(state) else "warp_paper"
    if path.is_dir() and (path / "run.json").is_file():
        return "schema_test_run"
    if path.is_file() and path.suffix in (".yaml", ".yml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {"interstitial-camo-review/1": "camo_review", "interstitial-camo-graphs/1": "camo_graphs"}.get(
            data.get("format"), "unknown")
    return "unknown"


def papers(path: Path) -> Iterable[dict[str, Any]]:
    """Each source paper as {source, kind, camo_version, paper, findings}."""
    kind = detect(path)
    if kind == "web_paper":
        state = json.loads((path / "state.json").read_text(encoding="utf-8"))
        findings = []
        for finding in state.get("findings") or []:
            annotation = finding.get("annotation") or {}
            result = annotation.get("result") or {}
            findings.append({**{k: finding.get(k) for k in ("finding_id", "sentence", "original_sentence",
                                                            "source_span", "kind", "review", "revision", "checks")},
                             "camo_record": result.get("camo_record") or result.get("graph"),
                             "legacy": {k: v for k, v in annotation.items() if k != "result"} | (
                                 {"result": {k: v for k, v in result.items() if k not in ("camo_record", "graph")}}
                                 if result else {})})
        yield {"source": str(path), "kind": kind, "camo_version": (state.get("camo") or {}).get("version"),
               "paper": {k: state.get(k) for k in ("id", "filename", "citation", "created", "models",
                                                   "extraction", "source_document", "sections", "conversion",
                                                   "converted_with")},
               "findings": findings, "pdf": path / "article.pdf"}
    elif kind in ("camo_review", "camo_graphs"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        entries = data.get("annotations") or data.get("graphs") or []
        findings = []
        for entry in entries:
            findings.append({"finding_id": entry["finding_id"], "sentence": entry.get("sentence"),
                             "original_sentence": entry.get("original_sentence", entry.get("sentence")),
                             "source_span": entry.get("source_span") or {}, "kind": entry.get("kind"),
                             "review": "verified", "revision": 0, "checks": {},
                             "camo_record": entry.get("camo_record") or entry.get("graph"),
                             "legacy": {k: v for k, v in entry.items() if k not in ("graph", "camo_record")}})
        yield {"source": str(path), "kind": kind, "camo_version": (data.get("camo") or {}).get("version"),
               "paper": {"id": hashlib.sha256(str(path).encode()).hexdigest()[:32],
                         "filename": data.get("article"), "citation": data.get("citation"),
                         "source_document": {"record": data.get("source_document") or {}}},
               "findings": findings, "pdf": None}
    elif kind == "schema_test_run":
        run = json.loads((path / "run.json").read_text(encoding="utf-8"))
        for fits_path in sorted((path / "papers").glob("*.fits.json")):
            paper_id = fits_path.name[:-len(".fits.json")]
            fits = json.loads(fits_path.read_text(encoding="utf-8"))
            found = path / "papers" / f"{paper_id}.findings.json"
            extracted = {f["finding_id"]: f for f in (json.loads(found.read_text(encoding="utf-8")).get("findings")
                                                      if found.is_file() else [])}
            findings = []
            for fit in fits.get("fits") or []:
                original = extracted.get(fit["finding_id"], {})
                findings.append({"finding_id": fit["finding_id"], "sentence": fit.get("sentence"),
                                 "original_sentence": fit.get("sentence"),
                                 "source_span": original.get("source_span") or {}, "kind": fit.get("kind"),
                                 # Schema-test findings were never reviewed by a person.
                                 "review": "pending", "revision": 0, "checks": original.get("checks") or {},
                                 "camo_record": fit.get("camo_record"),
                                 "legacy": {k: v for k, v in fit.items() if k != "camo_record"}})
            yield {"source": str(fits_path), "kind": kind,
                   "camo_version": (fits.get("metadata") or {}).get("camo_schema_version")
                   or (run.get("config") or {}).get("schema_version"),
                   "paper": {"id": hashlib.sha256(f"{path}:{paper_id}".encode()).hexdigest()[:32],
                             "filename": f"{paper_id}.pdf", "citation": fits.get("citation"),
                             "source_document": {"record": {"title": fits.get("citation") or paper_id}}},
                   "findings": findings, "pdf": None}
    else:
        raise ValueError(f"{path}: not a saved CAMO paper, CAMO download or schema-test run ({kind})")


# --- mapping ----------------------------------------------------------------------------------

def _set(record: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for part in parts[:-1]:
        record = record.setdefault(part, {})
    record[parts[-1]] = value


def map_record(schema: warp_adapter.WarpSchema, camo: dict[str, Any], finding_id: str) -> dict[str, Any]:
    """A CAMO record {nodes, edges} as WARP fragment records, with the accounting."""
    accounting: list[dict[str, Any]] = []
    review: list[str] = []
    node_map: dict[str, str] = {}
    nodes = []
    for index, node in enumerate(camo.get("nodes") or [], 1):
        handle = f"node:h{index}"
        node_map[str(node.get("id"))] = handle
        kept = {"id": handle}
        for key, value in node.items():
            path = f"nodes[{node.get('id')}].{key}"
            if key == "id":
                accounting.append({"field": path, "fate": "mapped", "to": "node handle", "value": value})
            elif key in NODE_KEEP:
                kept[key] = value
                accounting.append({"field": path, "fate": "mapped", "to": f"CausalNode.{key}"})
            else:
                accounting.append({"field": path, "fate": "preserved", "value": value,
                                   "why": "CAMO node workflow field; WARP fills it or does not use it"})
        nodes.append(kept)
    statements = []
    for index, edge in enumerate(camo.get("edges") or [], 1):
        handle = f"@s{index}"
        statement: dict[str, Any] = {"id": handle, "type": "CausalStatement"}
        for key, value in edge.items():
            path = f"edges[{edge.get('id')}].{key}"
            source_key = key
            if key in LEGACY_RENAMES:
                key = LEGACY_RENAMES[key]
                accounting.append({"field": path, "fate": "mapped", "to": key, "note": "documented CAMO rename"})
            if key == "token_or_type":
                if value in TOKEN_OR_TYPE:
                    statement["scope"] = TOKEN_OR_TYPE[value]
                    accounting.append({"field": path, "fate": "mapped", "to": "scope", "value": value,
                                       "note": "WARP's default mapping; check by hand"})
                    review.append(f"{handle}: scope from token_or_type={value} is WARP's default; check it")
                else:
                    accounting.append({"field": path, "fate": "unresolved", "value": value,
                                       "why": "token_or_type value WARP gives no mapping for"})
                continue
            if key in ("subject", "object"):
                statement[key] = node_map.get(str(value), value)
                if str(value) not in node_map:
                    accounting.append({"field": path, "fate": "unresolved", "value": value,
                                       "why": "refers to a node the record does not define"})
                    continue
            elif key in SAME:
                statement[key] = copy.deepcopy(value)
            elif key in QUALIFIERS:
                _set(statement, f"predicate_qualifiers.{key}", copy.deepcopy(value))
            elif key in RENAMED:
                _set(statement, RENAMED[key], copy.deepcopy(value))
            elif key in FROM_FINDING:
                accounting.append({"field": path, "fate": "mapped",
                                   "to": "original_text / source_spans / reportedIn (from the finding)"})
                continue
            elif key in PRESERVED:
                accounting.append({"field": path, "fate": "preserved", "value": value, "why": PRESERVED[key]})
                continue
            else:
                accounting.append({"field": path, "fate": "unresolved", "value": value,
                                   "why": "no WARP slot for this CAMO field"})
                continue
            if source_key == key:
                accounting.append({"field": path, "fate": "mapped",
                                   "to": RENAMED.get(key) or (f"predicate_qualifiers.{key}" if key in QUALIFIERS
                                                              else key)})
        for dotted in NODE_REFERENCE_PATHS:
            holder = statement.get("predicate_qualifiers", {}).get(dotted.split(".")[0])
            if isinstance(holder, dict) and isinstance(holder.get(dotted.split(".")[1]), list):
                holder[dotted.split(".")[1]] = [node_map.get(str(v), v) for v in holder[dotted.split(".")[1]]]
        for comparator in statement.get("comparator") or []:
            if comparator.get("comparator_node_id") in node_map:
                comparator["comparator_node_id"] = node_map[comparator["comparator_node_id"]]
        seasons = (statement.get("temporal_extent") or {}).get("observation_seasons")
        if seasons:
            allowed = set(schema.enum_values("SeasonEnum"))
            bad = [s for s in seasons if s not in allowed]
            if bad:
                statement["temporal_extent"]["observation_seasons"] = [s for s in seasons if s in allowed] or None
                if statement["temporal_extent"]["observation_seasons"] is None:
                    statement["temporal_extent"].pop("observation_seasons")
                accounting.append({"field": f"edges[{edge.get('id')}].temporal_extent.observation_seasons",
                                   "fate": "preserved", "value": bad,
                                   "why": "not SeasonEnum values; seasons are never guessed from calendar windows"})
        if statement.get("scope") in (None, "", "unclear"):
            review.append(f"{handle}: scope missing or unclear, so WARP will leave it ungrouped")
        statements.append(statement)
    return {"records": {"nodes": nodes, "causal_statements": statements}, "accounting": accounting,
            "review": review, "node_map": node_map,
            "edge_map": {str(e.get("id")): f"@s{i}" for i, e in enumerate(camo.get("edges") or [], 1)}}


def fragment_for(schema: warp_adapter.WarpSchema, state: dict[str, Any], finding: dict[str, Any],
                 mapped: dict[str, Any], created: str) -> dict[str, Any]:
    """The mapped records with the provenance WARP's fit stage would write."""
    payload = {"fit": "lossy" if mapped["accounting"] else "full", "residue": [],
               "statements": [{"handle": s["id"], "group": "causal",
                               "record": {k: v for k, v in s.items() if k not in ("id", "type", "camo_edge_id")}}
                              for s in mapped["records"]["causal_statements"]],
               "nodes": []}
    grounding = {"node_drafts": mapped["records"]["nodes"], "node_definitions": [], "selected_terms": [],
                 "slot_values": []}
    groups = ["causal"] if payload["statements"] else []
    fragment = warp_fragment.build_fragment(schema, state, finding, payload,
                                       {"status": "routed" if groups else "no_fit", "groups": groups,
                                        "reason": "migrated from CAMO", "by": "migration"}, grounding, created)
    edge_ids = {s["id"]: s.get("camo_edge_id") for s in mapped["records"]["causal_statements"]}
    for statement in fragment["records"].get("causal_statements") or []:
        if edge_ids.get(statement["id"]):
            statement["camo_edge_id"] = str(edge_ids[statement["id"]])
    return fragment


# --- migrating a paper --------------------------------------------------------------------------

def migrate_paper(pipeline: warp_pipeline.WarpPipeline, source: dict[str, Any], *, validate: bool = True
                  ) -> tuple[dict[str, Any], dict[str, Any]]:
    """(new WARP state, migration report) for one source paper. No model calls."""
    schema = pipeline.schema
    paper = source["paper"]
    new_id = hashlib.sha256(f"migrated:{paper.get('id')}".encode()).hexdigest()[:32]
    created = paper.get("created") or review_state.now()
    state = review_state.new_state(new_id, paper.get("filename") or "article.pdf",
                                   schema={"kind": "warp", "dependency": pipeline.provenance()},
                                   models=paper.get("models") or {}, conversion=paper.get("conversion") or "flat")
    state.update(busy=False, message="Migrated from CAMO; review the converted annotations.",
                 citation=paper.get("citation"), source_document=paper.get("source_document"),
                 sections=paper.get("sections"), converted_with=paper.get("converted_with"),
                 extraction=paper.get("extraction"), created=created,
                 migration={"from": source["source"], "kind": source["kind"], "camo_version": source["camo_version"],
                            "mapping": MAPPING_VERSION, "original_paper_id": paper.get("id")})
    context = review_state.AnnotationContext(kind="warp", dependency={
        "commit": pipeline.snapshot.commit, "files_sha256": pipeline.snapshot.manifest.get("files_sha256")})
    report = {"source": source["source"], "kind": source["kind"], "camo_version": source["camo_version"],
              "mapping": MAPPING_VERSION, "new_paper_id": new_id, "findings": [], "counts": {}}
    if source["camo_version"] not in ("0.10.0", None):
        report["version_note"] = (f"CAMO {source['camo_version']}: only documented renames were applied "
                                  "(claim_strength, token_or_type); everything else is reported field by field")
    for original in source["findings"]:
        finding = {k: copy.deepcopy(v) for k, v in original.items() if k not in ("camo_record", "legacy")}
        finding.setdefault("revision", 0)
        finding.setdefault("review", "pending")
        finding["annotation"] = None
        entry: dict[str, Any] = {"finding_id": finding["finding_id"], "sentence_review": finding["review"]}
        record = original.get("camo_record")
        if not record:
            entry["status"] = "no CAMO annotation to migrate"
            state["findings"].append(finding)
            report["findings"].append(entry)
            continue
        try:
            mapped = map_record(schema, record, finding["finding_id"])
            fragment = fragment_for(schema, state, finding, mapped, created)
            envelope = review_state.new_envelope(state, finding, context, fragment=fragment,
                                                 draft={"migrated_from_camo": {"record": record,
                                                                               "legacy": original.get("legacy")}})
            # The model that made the CAMO annotation is the annotator of record.
            envelope["model"] = copy.deepcopy((original.get("legacy") or {}).get("model")) or None
            envelope.update(origin="migration", migration={
                "mapping": MAPPING_VERSION, "node_map": mapped["node_map"], "edge_map": mapped["edge_map"],
                "accounting": mapped["accounting"], "review": mapped["review"],
                "legacy_model": (original.get("legacy") or {}).get("model"),
                "legacy_created": (original.get("legacy") or {}).get("created")})
            if validate:
                pipeline.revalidate(state, finding, envelope)
            else:
                review_state.record_result(envelope, "validation", warp_fragment.check_fragment(
                    schema, fragment, {}, warp_fragment.source_records(state)))
            validation = envelope["validation"]
            validation.setdefault("open_items", []).extend(
                ["migrated from CAMO: review the converted structure"] + mapped["review"])
            review_state.record_result(envelope, "validation", {k: v for k, v in validation.items()
                                                                if k != "fragment_hash"})
            finding["annotation"] = envelope
            fates: dict[str, int] = {}
            for item in mapped["accounting"]:
                fates[item["fate"]] = fates.get(item["fate"], 0) + 1
            entry.update(status="migrated", fields=fates, edge_map=mapped["edge_map"], node_map=mapped["node_map"],
                         preserved=[a for a in mapped["accounting"] if a["fate"] == "preserved"],
                         unresolved=[a for a in mapped["accounting"] if a["fate"] == "unresolved"],
                         review=mapped["review"], valid=validation.get("valid"))
        except Exception as exc:  # one finding's failure never takes the paper down
            entry.update(status="failed", error=str(exc))
            finding["annotation"] = None
        state["findings"].append(finding)
        report["findings"].append(entry)
    for entry in report["findings"]:
        report["counts"][entry["status"]] = report["counts"].get(entry["status"], 0) + 1
        for fate, count in (entry.get("fields") or {}).items():
            report["counts"][f"fields_{fate}"] = report["counts"].get(f"fields_{fate}", 0) + count
    if validate:
        assembly = pipeline.assemble(state)
        report["paper_closure"] = {"error": assembly["error"], "skipped": assembly.get("skipped")}             if assembly.get("error") else {
            "valid": assembly["validation"]["valid"], "errors": assembly["validation"]["errors"],
            "excluded": assembly["excluded"], "ungrouped": assembly["ungrouped"]}
        state["assembly"] = assembly
    return state, report


def apply(pipeline: warp_pipeline.WarpPipeline, sources: list[Path], out: Path, *, write: bool,
          validate: bool = True) -> list[dict[str, Any]]:
    reports = []
    for path in sources:
        for source in papers(path):
            state, report = migrate_paper(pipeline, source, validate=validate)
            directory = out / state["id"]
            report["destination"] = str(directory)
            fingerprint = hashlib.sha256(json.dumps(source["findings"], sort_keys=True, default=str)
                                         .encode()).hexdigest()
            report["source_sha256"] = fingerprint
            if write:
                existing = directory / "migration_report.yaml"
                if existing.is_file() and (yaml.safe_load(existing.read_text(encoding="utf-8")) or {}).get(
                        "source_sha256") == fingerprint:
                    report["rerun"] = "unchanged source: the earlier migration was kept"
                else:
                    directory.mkdir(parents=True, exist_ok=True)
                    if source.get("pdf") and Path(source["pdf"]).is_file():
                        (directory / "article.pdf").write_bytes(Path(source["pdf"]).read_bytes())
                    (directory / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2),
                                                          encoding="utf-8")
                    existing.write_text(yaml.safe_dump(report, sort_keys=False, allow_unicode=True),
                                        encoding="utf-8")
            reports.append(report)
    return reports


def refit(pipeline: warp_pipeline.WarpPipeline, directory: Path, finding_ids: list[str], profile: dict[str, Any],
          caller: Any, gateway: Any = None) -> dict[str, Any]:
    """Send chosen migrated findings through the WARP pipeline. The migrated
    annotation stays as history (its drafts carry into the new envelope)."""
    state = review_state.upgrade(json.loads((directory / "state.json").read_text(encoding="utf-8")))
    done = {}
    for finding in state["findings"]:
        if finding["finding_id"] not in finding_ids:
            continue
        if finding.get("review") != "verified":
            done[finding["finding_id"]] = "skipped: the sentence is not verified"
            continue
        envelope = pipeline.annotate_finding(directory, state, finding, profile, caller, gateway=gateway)
        if envelope.get("error"):
            done[finding["finding_id"]] = f"failed, migrated annotation kept: {envelope['error']}"
            continue
        finding["annotation"] = envelope
        done[finding["finding_id"]] = "refitted"
    (directory / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--warp-config", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "apply"):
        p = sub.add_parser(name)
        p.add_argument("sources", nargs="+", type=Path)
        p.add_argument("--out", type=Path, default=paths.work_dir() / "migrated_warp")
        p.add_argument("--quick", action="store_true", help="structure checks only (no WARP scripts)")
    p = sub.add_parser("refit")
    p.add_argument("paper", type=Path)
    p.add_argument("--finding", nargs="+", required=True)
    p.add_argument("--model")
    p.add_argument("--models", default=str(paths.models_config()))
    p.add_argument("--mock", action="store_true")
    args = parser.parse_args(argv)
    try:
        pipeline = warp_pipeline.WarpPipeline(warp_snapshot.load(args.warp_config))
    except warp_snapshot.SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.command == "refit":
        from apps.interstitial.engine.research import warp_cli
        profile = warp_cli.load_profile(args)
        print(json.dumps(refit(pipeline, args.paper, args.finding, profile,
                               warp_cli.caller_for(args, profile, "annotate"), warp_cli.gateway_for(args)),
                         indent=2))
        return 0
    reports = apply(pipeline, args.sources, args.out, write=args.command == "apply", validate=not args.quick)
    for report in reports:
        print(f"{report['source']} ({report['kind']}, CAMO {report['camo_version']}) -> {report['destination']}"
              f"{' [preview]' if args.command == 'preview' else ''}")
        print(f"   {report['counts']}")
        for entry in report["findings"]:
            if entry.get("unresolved") or entry.get("review") or entry.get("status") == "failed":
                print(f"   {entry['finding_id']}: {entry['status']}; unresolved {len(entry.get('unresolved') or [])}, "
                      f"to review {len(entry.get('review') or [])}{'; ' + entry['error'] if entry.get('error') else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
