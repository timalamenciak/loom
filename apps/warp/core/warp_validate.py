"""Layered validation, WARP's own readback, and fit metrics (Step 8).

`validate` runs on an assembled, derived StatementSet (a whole paper, or one
fragment assembled alone so it has its required context) and returns one
result per check:

    {layer, check, validator, version, ran, ok, messages: [{severity, message,
     finding_id, statement_id, path}]}

| layer | checks |
|---|---|
| response | every model response validated against its stage schema |
| linkml | the StatementSet, closed world (warp_adapter / LinkML) |
| semantic | WARP's check_statements, check_refs |
| terminology | WARP's check_values; the tool's identifier check; node definitions against their templates (WARP's expand_nodes) |
| group | WARP's check_tolerance, check_cost, check_sites |
| fidelity | quotation verified in the article; original_text is the quotation; statementText is the reviewed wording; negation agrees with the wording |

WARP's checks run from the pinned snapshot in its worker, unmodified; their
messages are attributed to statements and findings by the IDs they name. A
check that could not run reports `ran: false, ok: None`, and the overall
`valid` is then None, never True: a missing validator is not a pass.

`render` returns WARP's render_statements readback (rule warp-rosetta/2, the
snapshot's config/rosetta.yaml) per statement, with the proposition text kept
apart, and the labels behind every identifier from the grounding, the
template terms and the local register (no model involved).

`fit_metrics` (rubric `warp-fit-metrics/1`) classifies every value an
annotation holds: structured, wording/provenance (intended text: the
reviewed sentence, the quotation), substantive prose (information a free-text
slot holds), omitted (residue dropped), unresolved terminology, invalid. The
`computed_fit` is full only when nothing substantive is prose, omitted,
unresolved or invalid: a quotation does not make a lossy annotation full.
Metrics carry the rubric, schema, prompt and grounding versions and are
comparable only within the same versions.
"""

from __future__ import annotations

import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

import yaml

from apps.warp.core import warp_adapter, warp_fragment, warp_identifiers
from apps.warp.core.worker import warp_worker

VALIDATOR_VERSION = "warp-validate/1"
METRICS_RUBRIC = "warp-fit-metrics/1"
SCRIPT_CHECKS = (
    ("semantic", "check_statements"),
    ("semantic", "check_refs"),
    ("terminology", "check_values"),
    ("group", "check_tolerance"),
    ("group", "check_cost"),
    ("group", "check_sites"),
)
WORDING = {"statementText", "original_text"}
PROVENANCE = {
    "id",
    "type",
    "contributions",
    "recordMetadata",
    "reportedIn",
    "dateAuthored",
    "source_spans",
    "proposition",
    "camo_edge_id",
    "targetProposition",
}
NEGATION = re.compile(
    r"\b(no|not|never|neither|nor|without|did not|does not|failed to|n't)\b", re.I
)


def _message(
    severity: str,
    text: str,
    statements: dict[str, str],
    path: str | None = None,
    statement_id: str | None = None,
) -> dict[str, Any]:
    if statement_id is None:
        statement_id = next(
            (sid for sid in sorted(statements, key=len, reverse=True) if sid in text),
            None,
        )
    return {
        "severity": severity,
        "message": text,
        "statement_id": statement_id,
        "finding_id": statements.get(statement_id) if statement_id else None,
        "path": path,
    }


def _result(
    layer: str,
    check: str,
    validator: str,
    version: str,
    ran: bool,
    messages: list[dict[str, Any]],
    note: str | None = None,
) -> dict[str, Any]:
    ok = None if not ran else not any(m["severity"] == "error" for m in messages)
    return {
        "layer": layer,
        "check": check,
        "validator": validator,
        "version": version,
        "ran": ran,
        "ok": ok,
        "messages": messages,
        **({"note": note} if note else {}),
    }


def _script_messages(result: Any, statements: dict[str, str]) -> list[dict[str, Any]]:
    messages = []
    for line in (result.stderr + "\n" + result.stdout).splitlines():
        found = re.match(r"^\s*(error|warning|ERROR|WARNING):?\s+(.*)$", line)
        if found:
            messages.append(
                _message(found.group(1).lower(), found.group(2), statements)
            )
    if not result.ok and not any(m["severity"] == "error" for m in messages):
        tail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [
            "exited non-zero"
        ]
        messages.append(
            _message(
                "error", f"{result.script} exited {result.exit}: {tail[0]}", statements
            )
        )
    return messages


def validate(
    schema: warp_adapter.WarpSchema,
    statement_set: dict[str, Any],
    *,
    statement_findings: dict[str, str] | None = None,
    findings: dict[str, dict[str, Any]] | None = None,
    groundings: dict[str, dict[str, Any]] | None = None,
    calls: Iterable[dict[str, Any]] = (),
    worker: Any = None,
) -> dict[str, Any]:
    statements = dict(statement_findings or {})
    results: list[dict[str, Any]] = []
    rule = schema.snapshot.manifest.get("rule_versions") or {}
    # 1. responses
    problems = [
        _message(
            "error",
            f"{c.get('stage', 'a model call')}: {c['schema_errors']}",
            statements,
        )
        for c in calls
        if c.get("schema_errors")
    ]
    results.append(
        _result(
            "response", "output_schema", "model_support", "jsonschema", True, problems
        )
    )
    # 2. LinkML
    valid, messages = schema.validate(statement_set)
    results.append(
        _result(
            "linkml",
            "StatementSet",
            "linkml",
            schema.version,
            valid is not None,
            (
                [_message("error", m, statements) for m in messages]
                if valid is False
                else (
                    []
                    if valid
                    else [_message("warning", m, statements) for m in messages]
                )
            ),
        )
    )
    # 3-5. WARP's own checks, unmodified, from the snapshot.
    worker = worker or warp_worker.worker_for(schema.snapshot)
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "statements.yaml"
        path.write_text(
            yaml.safe_dump(statement_set, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        for layer, script in SCRIPT_CHECKS:
            try:
                run = worker.run(script, [path])
                results.append(
                    _result(
                        layer,
                        script,
                        f"warp:{script}",
                        schema.snapshot.commit[:12],
                        True,
                        _script_messages(run, statements),
                    )
                )
            except Exception as exc:  # the validator did not run: not a pass
                results.append(
                    _result(
                        layer,
                        script,
                        f"warp:{script}",
                        schema.snapshot.commit[:12],
                        False,
                        [_message("warning", f"could not run: {exc}", statements)],
                    )
                )
        try:
            run = worker.run(
                "expand_nodes",
                [
                    schema.snapshot.templates_path,
                    path,
                    "--owl",
                    Path(temporary) / "nodes.ttl",
                ],
            )
            results.append(
                _result(
                    "terminology",
                    "node_definitions",
                    "warp:expand_nodes",
                    schema.snapshot.commit[:12],
                    True,
                    _script_messages(run, statements),
                )
            )
        except Exception as exc:
            results.append(
                _result(
                    "terminology",
                    "node_definitions",
                    "warp:expand_nodes",
                    schema.snapshot.commit[:12],
                    False,
                    [_message("warning", f"could not run: {exc}", statements)],
                )
            )
    grounding = {
        "selected_terms": [
            t
            for g in (groundings or {}).values()
            for t in g.get("selected_terms") or []
        ]
    }
    identifiers = warp_identifiers.check_identifiers(statement_set, schema, grounding)
    results.append(
        _result(
            "terminology",
            "identifiers",
            "warp_grounding",
            warp_identifiers.CHECKER_VERSION,
            True,
            [
                _message(
                    "error",
                    f"{p.path}: {p.value}: {p.message} ({p.category})",
                    statements,
                    path=p.path,
                    statement_id=_statement_at(statement_set, schema, p.path),
                )
                for p in identifiers
            ],
        )
    )
    # 6. fidelity
    results.append(fidelity(schema, statement_set, statements, findings or {}))
    errors = sum(1 for r in results for m in r["messages"] if m["severity"] == "error")
    warnings = sum(
        1 for r in results for m in r["messages"] if m["severity"] == "warning"
    )
    everything_ran = all(r["ran"] for r in results)
    return {
        "validator": VALIDATOR_VERSION,
        "schema_version": schema.version,
        "rule_versions": rule,
        "valid": False if errors else (True if everything_ran else None),
        "errors": errors,
        "warnings": warnings,
        "not_run": [r["check"] for r in results if not r["ran"]],
        "layers": results,
    }


def _statement_at(
    statement_set: dict[str, Any], schema: warp_adapter.WarpSchema, path: str
) -> str | None:
    found = re.match(r"^([a-z_]+)\[(\d+)\]", path or "")
    if not found:
        return None
    if found.group(1) not in {g.statements_slot for g in schema.groups}:
        return None
    items = statement_set.get(found.group(1)) or []
    index = int(found.group(2))
    return (
        items[index].get("id")
        if index < len(items) and isinstance(items[index], dict)
        else None
    )


def fidelity(
    schema: warp_adapter.WarpSchema,
    statement_set: dict[str, Any],
    statements: dict[str, str],
    findings: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    messages = []
    by_finding: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for group in schema.groups:
        for statement in statement_set.get(group.statements_slot) or []:
            finding_id = statements.get(statement["id"])
            if finding_id:
                by_finding[finding_id].append(statement)
    for finding_id, items in sorted(by_finding.items()):
        finding = findings.get(finding_id)
        if not finding:
            continue
        span = finding.get("source_span") or {}
        status = (finding.get("checks") or {}).get("span_status")
        for statement in items:
            sid = statement["id"]
            if status not in (None, "exact", "fuzzy"):
                messages.append(
                    _message(
                        "error",
                        "the source quotation was not found in the article",
                        statements,
                        statement_id=sid,
                    )
                )
            elif status == "fuzzy":
                messages.append(
                    _message(
                        "warning",
                        "the source quotation only approximately matches the article",
                        statements,
                        statement_id=sid,
                    )
                )
            if statement.get("original_text") != span.get("text"):
                messages.append(
                    _message(
                        "error",
                        "original_text is not the verbatim source quotation",
                        statements,
                        statement_id=sid,
                        path="original_text",
                    )
                )
            if len(items) == 1 and statement.get("statementText") != finding.get(
                "sentence"
            ):
                messages.append(
                    _message(
                        "error",
                        "statementText is not the reviewed sentence",
                        statements,
                        statement_id=sid,
                        path="statementText",
                    )
                )
            negated = statement.get("negated") is True
            if negated and not NEGATION.search(statement.get("statementText") or ""):
                messages.append(
                    _message(
                        "warning",
                        "negated, but the wording states no negation",
                        statements,
                        statement_id=sid,
                        path="negated",
                    )
                )
    return _result(
        "fidelity",
        "source_fidelity",
        "warp_validate",
        VALIDATOR_VERSION,
        True,
        messages,
    )


# --- rendering -------------------------------------------------------------------------


def render(
    schema: warp_adapter.WarpSchema,
    statement_set: dict[str, Any],
    groundings: dict[str, dict[str, Any]] | None = None,
    worker: Any = None,
) -> dict[str, Any]:
    worker = worker or warp_worker.worker_for(schema.snapshot)
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "statements.yaml"
        path.write_text(
            yaml.safe_dump(statement_set, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        rendered = worker.task("render", files=[str(path)])
    return {**rendered, "terms": term_labels(schema, statement_set, groundings or {})}


def term_labels(
    schema: warp_adapter.WarpSchema,
    statement_set: dict[str, Any],
    groundings: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Label and definition for every identifier a reviewer will see."""
    prefixes = warp_identifiers.PrefixMap(schema)
    register = warp_identifiers.Register.load(schema.snapshot)
    known: dict[str, dict[str, Any]] = {}
    for term in schema.template_terms.values():
        known[term["id"]] = {
            "label": term.get("label"),
            "definition": None,
            "source": "node template terms",
        }
    for term_id, term in register.terms.items():
        known[term_id] = {
            "label": term["label"],
            "definition": term["definition"],
            "source": "WARP register",
        }
    for grounding in groundings.values():
        for term in grounding.get("selected_terms") or []:
            known[prefixes.compact(term["id"])] = {
                "label": term.get("label"),
                "definition": term.get("definition"),
                "source": term.get("provider") or "retrieved",
            }
    used = {}
    for path, owner, view, value in schema.walk(statement_set, "StatementSet"):
        if view is None:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and item in known:
                used[item] = known[item]
    return used


# --- fit metrics ------------------------------------------------------------------------


def classify(
    schema: warp_adapter.WarpSchema, record: dict[str, Any], class_name: str
) -> Counter:
    counts: Counter = Counter()
    for path, owner, view, value in schema.walk(record, class_name):
        if view is None:
            counts["invalid"] += 1
            continue
        if view.kind == "class":
            continue
        name = path.rsplit(".", 1)[-1].split("[")[0]
        top = path.split(".", 1)[0].split("[", 1)[0]
        if top in PROVENANCE:
            # Provenance is the tool's record, not the annotation; the quotation
            # itself counts once, as wording.
            if top == "source_spans" and name == "text":
                counts["wording_provenance"] += 1
            continue
        for item in value if isinstance(value, list) else [value]:
            if name in WORDING:
                counts["wording_provenance"] += 1
            elif view.kind in ("enum", "curie", "reference") or isinstance(
                item, (int, float, bool)
            ):
                counts["structured"] += 1
            elif (
                isinstance(item, str)
                and warp_identifiers.CURIE.match(item)
                and " " not in item
            ):
                counts["structured"] += 1
            else:
                counts["prose"] += 1
    return counts


def fit_metrics(
    schema: warp_adapter.WarpSchema,
    fragment: dict[str, Any],
    *,
    valid: bool | None,
    grounding: dict[str, Any] | None = None,
    versions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The rubric for one finding, overall and per predicate group."""
    records = fragment.get("records") or {}
    per_group: dict[str, Counter] = {}
    for group in schema.groups:
        for statement in records.get(group.statements_slot) or []:
            per_group.setdefault(group.name, Counter()).update(
                classify(schema, statement, group.statement_class)
            )
    support = Counter()
    for node in records.get("nodes") or []:
        defined = node["id"] in {
            d["node"] for d in records.get("node_definitions") or []
        }
        term = node.get("entity_term", "")
        support[
            (
                "structured"
                if defined or warp_identifiers.CURIE.match(str(term))
                else "prose"
            )
        ] += 1
    total = sum(per_group.values(), Counter()) + support
    omitted = sum(
        1
        for item in fragment.get("residue") or []
        if str(item.get("placed_in", "")).lower() in ("dropped", "drop", "", "none")
    )
    unresolved = len((grounding or {}).get("unresolved") or [])
    has_statements = bool(per_group)
    substantive_loss = total["prose"] or omitted or unresolved or valid is not True
    computed = (
        "none" if not has_statements else ("lossy" if substantive_loss else "full")
    )
    return {
        "rubric": METRICS_RUBRIC,
        "versions": {"schema": schema.version, **(versions or {})},
        "model_grade": fragment.get("fit"),
        "computed_fit": computed,
        "counts": {
            "structured": total["structured"],
            "wording_provenance": total["wording_provenance"],
            "prose": total["prose"],
            "omitted": omitted,
            "unresolved_terminology": unresolved,
            "invalid_values": total["invalid"],
        },
        "valid": valid,
        "by_group": {name: dict(counts) for name, counts in sorted(per_group.items())},
        "structured_share": (
            round(total["structured"] / (total["structured"] + total["prose"]), 3)
            if total["structured"] + total["prose"]
            else None
        ),
    }


def aggregate(metrics: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Per-group totals, only across metrics made under the same versions."""
    metrics = list(metrics)
    keys = {
        (m["rubric"], tuple(sorted((m.get("versions") or {}).items()))) for m in metrics
    }
    if len(keys) > 1:
        raise ValueError(
            "fit metrics from different rubric or version sets are not comparable: "
            + "; ".join(str(k) for k in sorted(keys, key=str))
        )
    by_group: dict[str, Counter] = defaultdict(Counter)
    grades = Counter(m["computed_fit"] for m in metrics)
    for m in metrics:
        for group, counts in m["by_group"].items():
            by_group[group].update(counts)
    return {
        "rubric": metrics[0]["rubric"] if metrics else METRICS_RUBRIC,
        "versions": metrics[0]["versions"] if metrics else {},
        "findings": len(metrics),
        "computed_fit": dict(grades),
        "by_group": {g: dict(c) for g, c in sorted(by_group.items())},
    }


# --- one fragment, with its context ---------------------------------------------------------


def validate_fragment(
    schema: warp_adapter.WarpSchema,
    state: dict[str, Any],
    finding: dict[str, Any],
    fragment: dict[str, Any],
    grounding: dict[str, Any],
    *,
    model: str | None = None,
    structure: dict[str, Any] | None = None,
    built: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every layer for one fragment: assembled alone (so its handles resolve to
    real records) and derived, then validated as a whole set would be."""
    from apps.warp.core import warp_assemble

    structure = structure or warp_fragment.check_fragment(
        schema, fragment, grounding, warp_fragment.source_records(state)
    )
    finding_id = finding["finding_id"]
    try:
        built = built or warp_assemble.build(
            schema, state, {finding_id: fragment}, model=model
        )
    except Exception as exc:
        return {
            **structure,
            "valid": False,
            "layers": [],
            "assembly_error": str(exc),
            "open_items": structure["open_items"] + [f"assembly failed: {exc}"],
        }
    result = validate(
        schema,
        built["statement_set"],
        statement_findings=built["statement_findings"],
        findings={finding_id: finding},
        groundings={finding_id: grounding},
    )
    open_items = list(structure["open_items"])
    open_items += [f"excluded: {e['reason']}" for e in built["excluded"]]
    open_items += [
        f"ungrouped: {u['statement']} ({u['reason']})" for u in built["ungrouped"]
    ]
    valid = structure["valid"] if structure["valid"] is not True else result["valid"]
    return {
        **structure,
        "valid": valid,
        "validator": VALIDATOR_VERSION,
        "layers": result["layers"],
        "errors": result["errors"],
        "warnings": result["warnings"],
        "not_run": result["not_run"],
        "open_items": open_items,
        "statement_ids": sorted(built["statement_findings"]),
    }
