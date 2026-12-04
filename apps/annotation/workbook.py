"""A manual annotation to and from a workbook (apps/warp/core/excel.py).

Export writes the set's nodes, records and statements, with their passages.
Import is two steps: `plan` reads a workbook and binds every row as a form
would, against the set's release, without writing anything; `apply` does it
again and writes, through services.py, in one transaction, so a workbook is
taken whole or not at all. A row whose handle the set already has updates
that node, record or statement; any other row is added, with a handle of the
set's own. References between rows are rewritten to the new handles.
Imported statements start as drafts: only a person marks one complete.
"""

from __future__ import annotations

import hashlib
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit
from apps.documents.models import TextSpan
from apps.documents.services import create_span, find_passage
from apps.warp.core import binding, excel, policy

from . import fragments, services
from .models import AnnotationSet, Statement

IMPORT_FORMAT = "loom-workbook-import/1"


def _passages(spans) -> list[str]:
    return [s.text for s in spans.order_by("start_char")]


def export(aset: AnnotationSet) -> tuple[bytes, str]:
    schema = services.schema_of(aset)
    data: dict[str, Any] = {
        "nodes": [
            {
                "handle": n.handle,
                "passages": _passages(n.spans),
                "record": n.record,
                "definition": n.definition,
            }
            for n in aset.nodes.all()
        ],
        "collections": {},
        "groups": {},
    }
    for record in aset.records.all():
        data["collections"].setdefault(record.collection, []).append(
            {"handle": record.handle, "record": record.record}
        )
    for statement in aset.statements.all():
        data["groups"].setdefault(statement.group, []).append(
            {
                "handle": statement.handle,
                "status": statement.status,
                "passages": _passages(statement.spans),
                "record": statement.record,
            }
        )
    document = aset.assignment.document
    payload = excel.write(
        schema,
        data,
        {
            "document": document.title,
            "doi": document.doi or "",
            "annotator": aset.assignment.annotator.username,
            "assignment": aset.assignment_id,
            "exported_at": timezone.now().isoformat(timespec="seconds"),
        },
    )
    name = f"assignment-{aset.assignment_id}.warp-workbook.xlsx"
    return payload, name


# ── import ───────────────────────────────────────────────────────────────────


ORDER = {"nodes": 0, "collection": 1, "group": 2}


def _ordered(schema, items: list[excel.Item]) -> list[excel.Item]:
    """Nodes, then agents (others name them), then other records, then
    statements, each in sheet order."""
    agents = {c.name for c in schema.supporting if c.class_name == policy.AGENT_CLASS}
    return sorted(
        items,
        key=lambda i: (ORDER[i.kind], 0 if i.key in agents else 1),
    )


def _rewrite(value: Any, handles: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {k: _rewrite(v, handles) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite(v, handles) for v in value]
    if isinstance(value, str):
        return handles.get(value, value)
    return value


def _data(schema, item: excel.Item) -> dict[str, str]:
    """The item as the form data its services take."""
    if item.kind == "nodes":
        data = binding.flatten(schema, policy.NODE_CLASS, item.record)
        definition = item.definition or {}
        if definition.get("template"):
            data["definition__template"] = definition["template"]
            for i, filler in enumerate(definition.get("fillers") or []):
                data[f"definition__fillers__{i}__var"] = filler["var"]
                data[f"definition__fillers__{i}__value"] = filler["value"]
            rest = {
                k: v for k, v in definition.items() if k not in excel.DEFINITION_OWN
            }
            data.update(
                {
                    f"definition__{k}": v
                    for k, v in binding.flatten(
                        schema, policy.NODE_DEFINITION_CLASS, rest
                    ).items()
                }
            )
        return data
    if item.kind == "collection":
        collection = services.collection_of(schema, item.key)
        return binding.flatten(schema, collection.class_name, item.record)
    group, fields = services.statement_fields(schema, item.key)
    return binding.flatten(schema, group.statement_class, item.record, fields)


def _existing(aset: AnnotationSet, item: excel.Item):
    if item.kind == "nodes":
        return aset.nodes.filter(handle=item.handle).first()
    if item.kind == "collection":
        return aset.records.filter(collection=item.key, handle=item.handle).first()
    return aset.statements.filter(handle=item.handle, group=item.key).first()


def _describe(item: excel.Item) -> str:
    record = item.record
    if item.kind == "group":
        return " ".join(
            str(record.get(k, "")) for k in ("subject", "predicate", "object")
        ).strip()
    return str(record.get("name") or record.get("label") or record.get("title") or "")


def _bound_errors(aset, schema, item, handles) -> dict[str, str]:
    """What binding the item, as a form, would refuse (nothing written)."""
    data = _data(schema, item)
    if item.kind == "nodes":
        bound = binding.bind(schema, policy.NODE_CLASS, data, handles=handles)
        errors = dict(bound.errors)
        try:
            services.bind_definition(schema, aset, "node:h0", data)
        except services.Invalid as invalid:
            errors.update(invalid.errors)
        return errors
    if item.kind == "collection":
        collection = services.collection_of(schema, item.key)
        return binding.bind(schema, collection.class_name, data, handles=handles).errors
    group, fields = services.statement_fields(schema, item.key)
    return binding.bind(
        schema, group.statement_class, data, handles=handles, fields=fields
    ).errors


def plan(aset: AnnotationSet, content: bytes) -> dict[str, Any]:
    """What importing the workbook would do, row by row, and what stops it."""
    schema = services.schema_of(aset)
    try:
        found = excel.read(schema, content)
    except excel.WorkbookError as exc:
        return {
            "format": IMPORT_FORMAT,
            "ok": False,
            "problems": [str(exc)],
            "rows": [],
        }
    # References may name the set's handles and the workbook's own.
    handles = services.handles(aset, schema)
    for item in found.items:
        if item.kind == "nodes":
            handles["node"] = [*handles.get("node", []), item.handle]
        elif item.kind == "group":
            for target in ("statement", "proposition"):
                handles[target] = [*handles.get(target, []), item.handle]
        else:
            collection = services.collection_of(schema, item.key)
            target = schema.reference_target(collection.class_name)
            handles[target] = [*handles.get(target, []), item.handle]
    text = aset.document_text.canonical_text
    rows = []
    for item in _ordered(schema, found.items):
        problems = list(item.problems)
        for key, reason in _bound_errors(aset, schema, item, handles).items():
            problems.append(reason if key == "*" else f"{key}: {reason}")
        missing = [p for p in item.passages if find_passage(p, text)[0] is None]
        problems += [f"passage not found in the paper: “{p[:80]}”" for p in missing]
        if item.kind == "group" and not item.passages:
            problems.append("a statement needs the passage it is made from")
        existing = _existing(aset, item)
        if isinstance(existing, Statement) and existing.status in (
            Statement.STATUS_REVIEWED,
            Statement.STATUS_GOLD,
        ):
            problems.append(
                f"{item.handle} is {existing.status}; a reviewer must return it first"
            )
        rows.append(
            {
                "sheet": item.sheet,
                "row": item.row,
                "kind": item.kind,
                "key": item.key,
                "handle": item.handle,
                "label": _describe(item),
                "action": "update" if existing else "add",
                "problems": problems,
            }
        )
    return {
        "format": IMPORT_FORMAT,
        "sha256": hashlib.sha256(content).hexdigest(),
        "ok": not found.problems
        and not any(r["problems"] for r in rows)
        and bool(rows),
        "problems": found.problems + ([] if rows else ["the workbook has no rows"]),
        "rows": rows,
        "counts": {
            "add": sum(r["action"] == "add" for r in rows),
            "update": sum(r["action"] == "update" for r in rows),
        },
    }


class ImportRefused(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems[:5]))


def _spans(aset, user, passages) -> list[int]:
    text = aset.document_text.canonical_text
    ids = []
    for passage in passages:
        start, end = find_passage(passage, text)
        existing = TextSpan.objects.filter(
            document_text=aset.document_text,
            created_by=user,
            start_char=start,
            end_char=end,
        ).first()
        span = existing or create_span(
            aset.assignment.document,
            start,
            end,
            created_by=user,
            document_text=aset.document_text,
        )
        ids.append(span.pk)
    return ids


@transaction.atomic
def apply(aset: AnnotationSet, user, content: bytes) -> dict[str, Any]:
    """Import the workbook whole, or raise ImportRefused and write nothing."""
    planned = plan(aset, content)
    if not planned["ok"]:
        raise ImportRefused(
            planned["problems"]
            + [
                f"{r['sheet']} row {r['row']}: {p}"
                for r in planned["rows"]
                for p in r["problems"]
            ]
        )
    schema = services.schema_of(aset)
    items = _ordered(schema, excel.read(schema, content).items)
    new: dict[str, str] = {}  # the workbook's handles -> the set's
    done = []
    pending = list(items)
    while pending:
        progressed, waiting = False, []
        for item in pending:
            # A statement naming a statement not yet made waits for it.
            named = fragments.strings(item.record)
            if item.kind == "group" and any(
                h in named and h not in new and h != item.handle
                for h in {i.handle for i in pending if i.kind == "group"}
            ):
                waiting.append(item)
                continue
            item.record = _rewrite(item.record, new)
            if item.definition:
                item.definition = _rewrite(item.definition, new)
            made = _write(aset, user, schema, item)
            new[item.handle] = made.handle
            done.append((item, made))
            progressed = True
        if not progressed:
            raise ImportRefused(
                [
                    f"{i.sheet} row {i.row}: statements refer to each other in a circle"
                    for i in waiting
                ]
            )
        pending = waiting
    emit(
        user,
        "annotation.import",
        "AnnotationSet",
        aset.pk,
        {
            "sha256": planned["sha256"],
            "format": excel.FORMAT,
            "warp_commit": aset.warp_commit,
            "rows": [
                {"sheet": i.sheet, "row": i.row, "handle": made.handle}
                for i, made in done
            ],
        },
    )
    return {**planned, "handles": new}


def _write(aset, user, schema, item: excel.Item):
    data = _data(schema, item)
    existing = _existing(aset, item)
    spans = _spans(aset, user, item.passages) if item.passages else None
    if item.kind == "nodes":
        if existing:
            return services.update_node(existing, user, data, spans)
        return services.create_node(aset, user, data, spans)
    if item.kind == "collection":
        if existing:
            return services.update_record(existing, user, data)
        return services.create_record(aset, user, item.key, data)
    if existing:
        return services.update_statement(existing, user, data, spans)
    return services.create_statement(aset, user, item.key, data, spans or [])
