"""A WARP annotation as a workbook, and back.

The sheets and columns come from the release, as the forms do, so a new
predicate group gets its sheet with no code:

| sheet | rows | columns |
|---|---|---|
| `README` | what the workbook is: format, WARP commit, how to fill it | |
| `nodes` | nodes | `handle`, `passage`, CausalNode's form, `template`, a `var:<name>` per template variable, NodeDefinition's other slots as `definition.<slot>` |
| a StatementSet collection (`agents`, `criteria_sets` ...) | its records | `handle` (unless keyed by a node), the class's form |
| a predicate group (`causal` ...) | statements | `handle`, `status` (read only), `passage`, the group's statement form |
| `<group>.<slot>` | items of a repeatable inlined slot | `statement`, the item's form |
| `enums` (hidden) | | each enum's values, for the drop-downs |

A single-valued inlined slot spreads into dotted columns (`context.place`);
a repeatable value is one cell, `; `-separated; anything deeper is JSON.
Several passages go in one cell, ` || `-separated. Handles are the
workbook's own: a reference names a handle of the right sheet. Reading gives
nested records per sheet row, which binding.py then checks like a form.

Framework-free: openpyxl and the schema only.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from apps.warp.core import formspec, policy, warp_identifiers

FORMAT = "loom-warp-workbook/1"
LIST_SEPARATOR = "; "
PASSAGE_SEPARATOR = " || "
MAX_SHEET_NAME = 31
NODES = "nodes"
README = "README"
ENUMS = "enums"
VAR = "var:"
DEFINITION = "definition."
# NodeDefinition's slots that the nodes sheet spells another way.
DEFINITION_OWN = ("node", "template", "fillers")


class WorkbookError(ValueError):
    pass


@dataclass
class Column:
    name: str  # the header
    path: tuple[str, ...]  # slot names from the sheet's class
    spec: formspec.Field | None
    kind: str  # value | list | json | handle | passage | status | template | var


@dataclass
class Sheet:
    name: str
    kind: str  # nodes | collection | group | child
    key: str  # the group's or collection's name; for a child, the slot
    class_name: str
    fields: list[formspec.Field]
    columns: list[Column]
    parent: str | None = None  # a child sheet's parent sheet
    children: list["Sheet"] = field(default_factory=list)


def _columns(
    fields: Iterable[formspec.Field], path: tuple[str, ...] = ()
) -> list[Column]:
    out = []
    for spec in fields:
        here = (*path, spec.name)
        name = ".".join(here)
        if spec.widget == "fieldset" and not spec.multivalued:
            out += _columns(spec.fields, here)
        elif spec.widget in ("fieldset", "json"):
            out.append(Column(name, here, spec, "json"))
        elif spec.multivalued:
            out.append(Column(name, here, spec, "list"))
        else:
            out.append(Column(name, here, spec, "value"))
    return out


def _sheet_name(wanted: str, taken: set[str]) -> str:
    name = re.sub(r"[\[\]:*?/\\]", "_", wanted)[:MAX_SHEET_NAME]
    n = 2
    while name.lower() in taken:
        suffix = f"~{n}"
        name = name[: MAX_SHEET_NAME - len(suffix)] + suffix
        n += 1
    taken.add(name.lower())
    return name


def _with_children(sheet: Sheet, taken: set[str]) -> Sheet:
    """Top-level repeatable inlined slots get sheets of their own."""
    kept = []
    for spec in sheet.fields:
        if spec.multivalued and spec.widget == "fieldset":
            sheet.children.append(
                Sheet(
                    _sheet_name(f"{sheet.name}.{spec.name}", taken),
                    "child",
                    spec.name,
                    spec.range or "",
                    spec.fields,
                    [
                        Column(
                            "statement" if sheet.kind == "group" else "handle",
                            (),
                            None,
                            "handle",
                        )
                    ]
                    + _columns(spec.fields),
                    parent=sheet.name,
                )
            )
        else:
            kept.append(spec)
    sheet.columns += _columns(kept)
    return sheet


def layout(schema: Any) -> list[Sheet]:
    """Every sheet but README and enums, in workbook order."""
    taken = {README.lower(), ENUMS.lower(), NODES}
    templates = warp_identifiers.node_templates(schema)
    variables = sorted(
        {v["name"] for t in templates.values() for v in t.get("vars") or []}
    )
    definition = [
        f
        for f in formspec.form_spec(schema, policy.NODE_DEFINITION_CLASS)
        if f.name not in DEFINITION_OWN
    ]
    nodes = Sheet(
        NODES,
        "nodes",
        NODES,
        policy.NODE_CLASS,
        formspec.form_spec(schema, policy.NODE_CLASS),
        [Column("handle", (), None, "handle"), Column("passage", (), None, "passage")],
    )
    nodes.columns += _columns(nodes.fields)
    nodes.columns.append(Column("template", (), None, "template"))
    nodes.columns += [Column(VAR + v, (v,), None, "var") for v in variables]
    nodes.columns += [
        Column(DEFINITION + c.name, c.path, c.spec, c.kind)
        for c in _columns(definition)
    ]
    sheets = [nodes]
    for collection in schema.supporting:
        fields = formspec.form_spec(schema, collection.class_name)
        head = [] if collection.node_keyed else [Column("handle", (), None, "handle")]
        sheet = Sheet(
            _sheet_name(collection.name, taken),
            "collection",
            collection.name,
            collection.class_name,
            fields,
            head,
        )
        sheets.append(_with_children(sheet, taken))
    for group in schema.groups:
        sheet = Sheet(
            _sheet_name(group.name, taken),
            "group",
            group.name,
            group.statement_class,
            formspec.statement_form(schema, group),
            [
                Column("handle", (), None, "handle"),
                Column("status", (), None, "status"),
                Column("passage", (), None, "passage"),
            ],
        )
        sheets.append(_with_children(sheet, taken))
    return sheets


def all_sheets(sheets: list[Sheet]) -> list[Sheet]:
    return [s for sheet in sheets for s in (sheet, *sheet.children)]


# ── values ───────────────────────────────────────────────────────────────────


def _get(record: dict[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = record
    for part in path:
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _put(record: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for part in path[:-1]:
        record = record.setdefault(part, {})
    record[path[-1]] = value


def _scalar(value: Any) -> Any:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return value
    return str(value)


def _cell(column: Column, value: Any) -> Any:
    if value is None or value == [] or value == {}:
        return None
    if column.kind == "json":
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if column.kind == "list":
        return LIST_SEPARATOR.join(str(_scalar(v)) for v in value)
    return _scalar(value)


def _text(value: Any) -> str | None:
    """A cell as the text a form would post."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _value(column: Column, cell: Any) -> Any:
    text = _text(cell)
    if text is None:
        return None
    if column.kind == "json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise WorkbookError(f"{column.name}: not valid JSON ({exc.msg})") from None
    if column.kind == "list":
        return [
            part.strip() for part in text.split(LIST_SEPARATOR.strip()) if part.strip()
        ]
    return text


# ── writing ──────────────────────────────────────────────────────────────────


def write(schema: Any, data: dict[str, Any], meta: dict[str, Any]) -> bytes:
    """`data`: {"nodes": [{handle, passages, record, definition}],
    "collections": {name: [{handle, record}]},
    "groups": {name: [{handle, status, passages, record}]}}."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    book = Workbook()
    readme = book.active
    readme.title = README
    for row in _readme(schema, meta):
        readme.append(row)
    readme.column_dimensions["A"].width = 22
    readme.column_dimensions["B"].width = 100
    enums = book.create_sheet(ENUMS)
    enums.sheet_state = "hidden"
    enum_ranges: dict[str, str] = {}
    required_fill = PatternFill("solid", fgColor="FDE68A")

    def add(sheet: Sheet, rows: list[list[Any]]) -> None:
        out = book.create_sheet(sheet.name)
        out.append([c.name for c in sheet.columns])
        out.freeze_panes = "B2"
        for index, column in enumerate(sheet.columns, start=1):
            header = out.cell(row=1, column=index)
            header.font = Font(bold=True)
            letter = get_column_letter(index)
            out.column_dimensions[letter].width = max(12, min(40, len(column.name) + 4))
            spec = column.spec
            if spec is None:
                continue
            if spec.required:
                header.fill = required_fill
            note = spec.description or ""
            if spec.allowed_prefixes:
                note += f"\nAllowed prefixes: {', '.join(spec.allowed_prefixes)}"
            if column.kind == "list":
                note += f"\nSeveral values: separate with '{LIST_SEPARATOR.strip()}'"
            if note.strip():
                header.comment = Comment(note.strip()[:1500], "Loom")
            if (
                spec.choices
                and column.kind == "value"
                and spec.widget
                in (
                    "select",
                    "autocomplete",
                )
            ):
                key = spec.range or column.name
                if key not in enum_ranges:
                    col = len(enum_ranges) + 1
                    enums.cell(row=1, column=col, value=key)
                    for r, (value, _) in enumerate(spec.choices, start=2):
                        enums.cell(row=r, column=col, value=value)
                    el = get_column_letter(col)
                    enum_ranges[key] = f"{ENUMS}!${el}$2:${el}${len(spec.choices) + 1}"
                check = DataValidation(
                    type="list", formula1=enum_ranges[key], allow_blank=True
                )
                check.error = "Choose one of the listed values."
                out.add_data_validation(check)
                check.add(f"{letter}2:{letter}2000")
        for row in rows:
            out.append(row)

    for sheet in layout(schema):
        items = _items(sheet, data)
        add(sheet, [_row(sheet, item) for item in items])
        for child in sheet.children:
            add(child, child_rows(child, items))
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _readme(schema: Any, meta: dict[str, Any]) -> list[list[Any]]:
    rows = [
        ["format", FORMAT],
        ["warp_commit", schema.snapshot.commit],
        ["schema_version", schema.version],
    ]
    rows += [[k, v] for k, v in meta.items()]
    rows += [
        [],
        [
            "How to fill it",
            "One row per node, record or statement. Highlighted headers are required; hover a header for what it takes.",
        ],
        [
            "handle",
            "Your own name for the row (n1, s1 ...). Other rows refer to it by that name; Loom gives it its own handle on import.",
        ],
        [
            "passage",
            f"The paper's words the row is made from, copied exactly. Several: separate with '{PASSAGE_SEPARATOR.strip()}'. A statement needs one.",
        ],
        [
            "template, var:...",
            "A node made from a WARP node template: the template's id, and a term for each of its variables.",
        ],
        [
            "status",
            "Shown on export; not imported. Imported statements start as drafts.",
        ],
        [
            "lists",
            f"Several values in one cell: separate with '{LIST_SEPARATOR.strip()}'.",
        ],
        [
            "terms",
            "A term identifier (NCBITaxon:9606), or TODO:label to look it up later.",
        ],
    ]
    return rows


def _items(sheet: Sheet, data: dict[str, Any]) -> list[dict[str, Any]]:
    if sheet.kind == "nodes":
        return data.get("nodes") or []
    if sheet.kind == "collection":
        return (data.get("collections") or {}).get(sheet.key) or []
    return (data.get("groups") or {}).get(sheet.key) or []


def child_rows(sheet: Sheet, items: list[dict[str, Any]]) -> list[list[Any]]:
    rows = []
    for item in items:
        for value in item["record"].get(sheet.key) or []:
            rows.append(
                [
                    (
                        item["handle"]
                        if c.kind == "handle"
                        else _cell(c, _get(value, c.path))
                    )
                    for c in sheet.columns
                ]
            )
    return rows


def _row(sheet: Sheet, item: dict[str, Any]) -> list[Any]:
    definition = item.get("definition") or {}
    fillers = {f.get("var"): f.get("value") for f in definition.get("fillers") or []}
    row = []
    for column in sheet.columns:
        if column.kind == "handle":
            row.append(item["handle"])
        elif column.kind == "status":
            row.append(item.get("status"))
        elif column.kind == "passage":
            row.append(PASSAGE_SEPARATOR.join(item.get("passages") or []) or None)
        elif column.kind == "template":
            row.append(definition.get("template"))
        elif column.kind == "var":
            row.append(fillers.get(column.path[0]))
        elif column.name.startswith(DEFINITION) and sheet.kind == "nodes":
            row.append(_cell(column, _get(definition, column.path)))
        else:
            row.append(_cell(column, _get(item["record"], column.path)))
    return row


# ── reading ──────────────────────────────────────────────────────────────────


@dataclass
class Item:
    sheet: str
    row: int
    kind: str  # nodes | collection | group
    key: str  # the collection's or group's name
    handle: str
    record: dict[str, Any]
    passages: list[str] = field(default_factory=list)
    definition: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)


@dataclass
class Read:
    items: list[Item]
    meta: dict[str, Any]
    problems: list[str]


def read(schema: Any, content: bytes) -> Read:
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(content), data_only=True)
    except Exception as exc:
        raise WorkbookError(f"not a workbook Loom can read ({exc})") from None
    if README not in book.sheetnames:
        raise WorkbookError("no README sheet: start from a workbook Loom exported")
    meta = {
        str(r[0]): r[1]
        for r in book[README].iter_rows(values_only=True)
        if r and r[0] and len(r) > 1
    }
    if meta.get("format") != FORMAT:
        raise WorkbookError(f"the workbook is {meta.get('format')!r}, not {FORMAT}")
    problems = []
    if meta.get("warp_commit") != schema.snapshot.commit:
        problems.append(
            f"the workbook was made for WARP {str(meta.get('warp_commit'))[:12]}; "
            f"this annotation uses {schema.snapshot.commit[:12]}: columns may differ"
        )
    items: list[Item] = []
    by_sheet: dict[str, dict[str, Item]] = {}
    for sheet in all_sheets(layout(schema)):
        if sheet.name not in book.sheetnames:
            continue
        rows = list(book[sheet.name].iter_rows(values_only=True))
        if not rows:
            continue
        header = [str(h).strip() if h is not None else "" for h in rows[0]]
        known = {c.name: c for c in sheet.columns}
        unknown = [h for h in header if h and h not in known]
        if unknown:
            problems.append(
                f"{sheet.name}: columns this release does not have: {', '.join(unknown)}"
            )
        for number, values in enumerate(rows[1:], start=2):
            cells = {h: v for h, v in zip(header, values) if h in known}
            if all(_text(v) is None for v in cells.values()):
                continue
            if sheet.kind == "child":
                _read_child(sheet, number, cells, known, by_sheet, problems)
                continue
            item = _read_row(sheet, number, cells, known)
            if item.handle in by_sheet.setdefault(sheet.name, {}):
                item.problems.append(
                    f"handle {item.handle!r} is used twice on this sheet"
                )
            by_sheet[sheet.name][item.handle] = item
            items.append(item)
    return Read(items, meta, problems)


def _read_row(
    sheet: Sheet, number: int, cells: dict[str, Any], known: dict[str, Column]
) -> Item:
    item = Item(sheet.name, number, sheet.kind, sheet.key, "", {})
    definition: dict[str, Any] = {}
    fillers = []
    for name, cell in cells.items():
        column = known[name]
        try:
            if column.kind == "handle":
                item.handle = _text(cell) or ""
            elif column.kind == "passage":
                text = _text(cell)
                item.passages = (
                    [
                        p.strip()
                        for p in text.split(PASSAGE_SEPARATOR.strip())
                        if p.strip()
                    ]
                    if text
                    else []
                )
            elif column.kind == "status":
                continue
            elif column.kind == "template":
                if _text(cell):
                    definition["template"] = _text(cell)
            elif column.kind == "var":
                if _text(cell):
                    fillers.append({"var": column.path[0], "value": _text(cell)})
            else:
                value = _value(column, cell)
                if value is not None:
                    target = (
                        definition
                        if name.startswith(DEFINITION) and sheet.kind == "nodes"
                        else item.record
                    )
                    _put(target, column.path, value)
        except WorkbookError as exc:
            item.problems.append(str(exc))
    if fillers:
        definition["fillers"] = fillers
    if definition:
        item.definition = definition
    if not item.handle:
        item.handle = f"row{number}"
    return item


def _read_child(sheet, number, cells, known, by_sheet, problems) -> None:
    parent_handle = None
    value: dict[str, Any] = {}
    for name, cell in cells.items():
        column = known[name]
        if column.kind == "handle":
            parent_handle = _text(cell)
            continue
        try:
            found = _value(column, cell)
        except WorkbookError as exc:
            problems.append(f"{sheet.name} row {number}: {exc}")
            continue
        if found is not None:
            _put(value, column.path, found)
    parent = by_sheet.get(sheet.parent, {}).get(parent_handle or "")
    if parent is None:
        problems.append(
            f"{sheet.name} row {number}: no row {parent_handle!r} on {sheet.parent}"
        )
        return
    parent.record.setdefault(sheet.key, []).append(value)
