"""The contract a WARP release meets for Loom to annotate it, group by group.

For each predicate group: the statement form builds with a widget for every
slot; a minimal annotation (synth.py) binds back to itself through the form;
built as a hand annotation, it is a fragment with no refusal, unknown field
or identifier problem that LinkML accepts; and, with `scripts=True`, WARP's
own scripts derive and check it with no frame-level error and render it. A
group's own script judges content (a cost needs a scale) that placeholders
cannot supply, so its findings are reported but are not breaches.

Run by tests/warp/test_contract.py and by `manage.py warp contract` (before
approving a release, say). A group that meets it works in both workflows
with no Loom code.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from apps.warp.core import binding, formspec, policy, synth

CONTRACT_VERSION = "loom-warp-contract/1"
# Handles a minimal annotation's references point at, by reference target.
HANDLES = {
    "node": ["node:h1", "node:h2"],
    "statement": ["@s1"],
    "proposition": ["@s1"],
    "document": ["@source"],
    "agent": ["@agent-1"],
    "site": ["node:h1"],
    "strategy": ["node:h1"],
    "criteria_set": ["@c1"],
}
SOURCE_STATE = {
    "id": "c0" * 16,
    "source_document": {
        "record": {
            "title": "A paper",
            "doi": "10.9999/contract",
            "year": 2020,
            "authors": ["A. Author"],
        }
    },
}
CREATED = "2020-01-01T00:00:00+00:00"
PERSON = {"key": "contract", "name": "Contract test"}


def _strings(value: Any) -> set[str]:
    if isinstance(value, dict):
        return {s for v in value.values() for s in _strings(v)}
    if isinstance(value, list):
        return {s for v in value for s in _strings(v)}
    return {value} if isinstance(value, str) else set()


def handles_for(schema: Any) -> dict[str, list[str]]:
    """Minimal annotation handles for every reference target `schema` exposes."""
    found = {k: list(v) for k, v in HANDLES.items()}
    for collection in schema.supporting:
        if collection.node_keyed:
            continue
        target = schema.reference_target(collection.class_name)
        found.setdefault(target, [f"@{collection.name}-1"])
    return found


def minimal_annotation(schema: Any, group: Any) -> dict[str, Any]:
    """A minimal statement of `group` as its form binds it, two distinct
    nodes, and the supporting records it reaches (a criteria set and its
    issuer, say), minimal too: build_manual_fragment's arguments."""
    handles = handles_for(schema)
    nodes = [
        {
            **synth.minimal_record(schema, policy.NODE_CLASS, handles),
            "name": f"node {n}",
            "id": handle,
        }
        for n, handle in enumerate(handles["node"], 1)
    ]
    fields = formspec.statement_form(schema, group)
    made = synth.minimal_record(schema, group.statement_class, handles)
    bound = binding.bind(
        schema,
        group.statement_class,
        binding.flatten(schema, group.statement_class, made, fields),
        handles=handles,
        fields=fields,
    )
    candidates = {}
    for collection in schema.supporting:
        if collection.node_keyed:
            continue
        target = schema.reference_target(collection.class_name)
        handle = handles[target][0]
        record = synth.minimal_record(schema, collection.class_name, handles)
        candidates[handle] = (collection.name, {**record, "id": handle})
    supporting: dict[str, list[dict[str, Any]]] = {}
    reached: set[str] = set()
    frontier = _strings(bound.record)
    while frontier:
        handle = frontier.pop()
        if handle in candidates and handle not in reached:
            reached.add(handle)
            name, record = candidates[handle]
            supporting.setdefault(name, []).append(record)
            frontier |= _strings(record)
    return {
        "made": made,
        "bound": bound,
        "nodes": nodes,
        "supporting": supporting,
        "statement": {
            "handle": "@s1",
            "group": group.name,
            "record": bound.record,
            "spans": [
                {
                    "text": "A sentence from the paper.",
                    "start_char": 10,
                    "end_char": 36,
                }
            ],
        },
    }


def manual_fragment(schema: Any, annotation: dict[str, Any]) -> dict[str, Any]:
    from apps.warp.core import warp_fragment

    return warp_fragment.build_manual_fragment(
        schema,
        warp_fragment.source_records(SOURCE_STATE),
        statements=[annotation["statement"]],
        nodes=annotation["nodes"],
        supporting=annotation["supporting"],
        created=CREATED,
    )


def check_group(schema: Any, group: Any, *, scripts: bool = False) -> dict[str, Any]:
    """{group, breaches: [...], notes: [...]} for one group."""
    from apps.warp.core import warp_assemble, warp_fragment, warp_validate

    breaches: list[str] = []
    notes: list[str] = []
    fields = formspec.statement_form(schema, group)
    for spec in formspec.walk(fields):
        if spec.widget not in formspec.WIDGETS:
            breaches.append(f"{spec.path}: no widget")
        if spec.widget in ("select", "autocomplete") and not spec.choices:
            breaches.append(f"{spec.path}: an enum with no values")
    try:
        annotation = minimal_annotation(schema, group)
    except LookupError as exc:
        return {"group": group.name, "breaches": [f"no minimal record: {exc}"]}
    if annotation["bound"].errors:
        breaches += [f"binding {k}: {v}" for k, v in annotation["bound"].errors.items()]
    elif annotation["bound"].record != annotation["made"]:
        breaches.append("a minimal record does not bind back to itself")
    fragment = manual_fragment(schema, annotation)
    breaches += [f"refused: {r['reason']}" for r in fragment["refused"]]
    source = warp_fragment.source_records(SOURCE_STATE)
    person = warp_fragment.person_agent(PERSON["key"], PERSON["name"])
    check = warp_fragment.check_fragment(schema, fragment, {}, source, person)
    breaches += [f"unknown field {u['path']}" for u in check["unknown_fields"]]
    breaches += [
        f"identifier {p['path']}: {p['message']}" for p in check["identifier_problems"]
    ]
    if check["linkml_valid"] is False:
        breaches += [f"LinkML: {m}" for m in check["linkml_messages"]]
    elif check["linkml_valid"] is None:
        notes.append("LinkML validation was not available")
    if scripts and not breaches:
        assembly = warp_assemble.build(
            schema,
            SOURCE_STATE,
            {fragment["finding_id"]: fragment},
            person=PERSON,
            annotation="contract",
        )
        report = warp_validate.validate(
            schema,
            assembly["statement_set"],
            statement_findings=assembly["statement_findings"],
        )
        breaches += [f"not run: {name}" for name in report["not_run"]]
        for layer in report["layers"]:
            for message in layer["messages"]:
                if message["severity"] != "error":
                    continue
                line = f"{layer['check']}: {message['message'].split(': ', 1)[-1]}"
                (notes if layer["layer"] == "group" else breaches).append(line)
        if not warp_validate.render(schema, assembly["statement_set"]):
            breaches.append("WARP's renderer returned nothing")
    return {"group": group.name, "breaches": breaches, "notes": notes}


def check(schema: Any, *, scripts: bool = False) -> dict[str, Any]:
    groups = [check_group(schema, g, scripts=scripts) for g in schema.groups]
    return {
        "version": CONTRACT_VERSION,
        "schema_version": schema.version,
        "scripts": scripts,
        "ok": not any(g["breaches"] for g in groups),
        "groups": groups,
    }


def main(argv: list[str] | None = None) -> int:
    from apps.warp.core import warp_adapter, warp_snapshot

    parser = argparse.ArgumentParser(prog="warp contract", description=__doc__)
    parser.add_argument("--commit", help="an approved release (default: the default)")
    parser.add_argument(
        "--scripts", action="store_true", help="also run WARP's scripts (slow)"
    )
    parser.add_argument("--json", action="store_true")
    argv = list(argv if argv is not None else [])
    if argv[:1] == ["contract"]:  # as `manage.py warp contract` passes it
        argv = argv[1:]
    args = parser.parse_args(argv)
    schema = warp_adapter.open_schema(warp_snapshot.load(commit=args.commit))
    report = check(schema, scripts=args.scripts)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for group in report["groups"]:
            state = "ok" if not group["breaches"] else "BREACHED"
            print(f"{group['group']}: {state}")
            for line in group["breaches"]:
                print(f"  ! {line}")
            for line in group.get("notes") or []:
                print(f"  - {line}")
    return 0 if report["ok"] else 1
