"""Form specs: how a WARP class's authorable slots are entered.

A spec is derived from the schema alone (`WarpSchema.authoring_slots`), with
optional per-slot overrides from loom_hints.yaml (`widgets`), so a predicate
group added in WARP gets a form with no Loom code. Each field says which
widget to draw, its choices or allowed prefixes, and, for an inlined class,
its own fields. The manual workflow renders specs as HTML; binding.py turns
what a form posts back into a record.

Widgets:

| slot | widget |
|---|---|
| enum (up to 20 values) | `select` |
| enum (more) | `autocomplete` |
| boolean | `checkbox` |
| integer / float, double, decimal | `integer` / `number` |
| date / datetime | `date` / `datetime` |
| string | `text` (`textarea` by hint) |
| CURIE with allowed prefixes, or uriorcurie | `term` (free text too when the range allows a string) |
| reference to a node | `node` |
| reference to a statement or proposition | `statement` |
| any other reference | `record` (documents, agents, supporting records) |
| a reference that may also be an enum value | `node_or_value` |
| inlined class | `fieldset` with its own fields; past the depth limit, `json` |

A multivalued slot's field is repeated; the field itself is one item. A
slot's `pattern` and a class's required alternatives ("one of amount, effort
or ratio") travel with the spec, for the form to say and binding to check.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from apps.warp.core import hints, policy

FORMAT = "loom-form-spec/1"
MAX_DEPTH = 4
LARGE_ENUM = 20
NUMBER_RANGES = {"float", "double", "decimal"}
TERM_RANGES = {"uriorcurie", "uri", "curie"}
WIDGETS = {
    "select",
    "autocomplete",
    "checkbox",
    "integer",
    "number",
    "date",
    "datetime",
    "text",
    "textarea",
    "term",
    "node",
    "statement",
    "record",
    "node_or_value",
    "fieldset",
    "json",
}


@dataclass
class Field:
    """One authorable slot, as a form draws it."""

    name: str
    path: str  # dotted from the form's class, e.g. "context.scope_conditions"
    label: str
    widget: str
    required: bool
    multivalued: bool
    description: str = ""
    range: str | None = None
    choices: list[tuple[str, str]] = field(default_factory=list)
    allowed_prefixes: tuple[str, ...] = ()
    free_text: bool = False  # a term slot that also accepts plain text
    target: str | None = None  # what a reference points at (node, statement, ...)
    target_class: str | None = None
    pattern: str | None = None
    owner: str | None = None  # the class the slot is read on
    prominent: bool = False  # shown with the required fields (hints: prominent)
    fields: list["Field"] = field(default_factory=list)
    # For a fieldset: its class's any_of / exactly_one_of over required slots.
    alternatives: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "label": self.label,
            "widget": self.widget,
            "required": self.required,
            "multivalued": self.multivalued,
            "description": self.description,
            "range": self.range,
            "choices": [list(c) for c in self.choices],
            "allowed_prefixes": list(self.allowed_prefixes),
            "free_text": self.free_text,
            "target": self.target,
            "target_class": self.target_class,
            "pattern": self.pattern,
            "owner": self.owner,
            "prominent": self.prominent,
            "fields": [f.as_dict() for f in self.fields],
            "alternatives": [[kind, list(slots)] for kind, slots in self.alternatives],
        }


def label(name: str) -> str:
    """`statementText` -> "Statement text", `causal_language` -> "Causal language"."""
    words = []
    for part in name.replace("-", "_").split("_"):
        start = 0
        for i in range(1, len(part)):
            if part[i].isupper() and not part[i - 1].isupper():
                words.append(part[start:i])
                start = i
        words.append(part[start:])
    text = " ".join(w for w in words if w).lower()
    return text[:1].upper() + text[1:]


def _choices(schema: Any, enum_name: str) -> list[tuple[str, str]]:
    return [
        (value, (meta or {}).get("description") or value)
        for value, meta in schema.enum_values(enum_name).items()
    ]


def _hinted(owner: str, name: str) -> str | None:
    widgets = hints.load().get("widgets") or {}
    chosen = widgets.get(f"{owner}.{name}") or widgets.get(name)
    return chosen if chosen in WIDGETS else None


def _prominent(owner: str, name: str) -> bool:
    listed = set(hints.load().get("prominent") or ())
    return name in listed or f"{owner}.{name}" in listed


def field_for(schema: Any, view: Any, path: str, depth: int) -> Field:
    """The field for one slot view (warp_adapter.SlotView)."""
    spec = Field(
        name=view.name,
        path=path,
        label=label(view.name),
        widget="text",
        required=view.required,
        multivalued=view.multivalued,
        description=view.description or "",
        range=view.range,
        allowed_prefixes=tuple(view.allowed_prefixes),
        pattern=view.pattern,
        owner=view.owner,
        prominent=_prominent(view.owner, view.name),
    )
    ranges = tuple(view.ranges) or ((view.range,) if view.range else ())
    if view.kind == "enum":
        spec.choices = _choices(schema, view.range)
        spec.widget = "autocomplete" if len(spec.choices) > LARGE_ENUM else "select"
    elif view.kind == "reference":
        enums = [r for r in ranges if schema.is_enum(r)]
        classes = [r for r in ranges if schema.is_class(r)]
        spec.target = view.reference_target
        spec.target_class = classes[0] if classes else view.range
        if enums:
            spec.widget = "node_or_value"
            spec.choices = [c for e in enums for c in _choices(schema, e)]
        elif view.reference_target == "node":
            spec.widget = "node"
        elif view.reference_target in ("statement", "proposition"):
            spec.widget = "statement"
        else:
            spec.widget = "record"
    elif view.kind == "class":
        if depth >= MAX_DEPTH:
            spec.widget = "json"
        else:
            spec.widget = "fieldset"
            spec.fields = form_spec(schema, view.range, prefix=path, depth=depth + 1)
            spec.alternatives = schema.required_alternatives(view.range)
    elif view.kind == "curie" or set(ranges) & TERM_RANGES:
        spec.widget = "term"
        spec.free_text = "string" in ranges
    elif view.range == "boolean":
        spec.widget = "checkbox"
    elif view.range == "integer":
        spec.widget = "integer"
    elif view.range in NUMBER_RANGES:
        spec.widget = "number"
    elif view.range in ("date", "datetime"):
        spec.widget = view.range
    spec.widget = _hinted(view.owner, view.name) or spec.widget
    return spec


def form_spec(
    schema: Any, class_name: str, *, prefix: str = "", depth: int = 0
) -> list[Field]:
    """Every authorable slot of `class_name`, in schema order."""
    return [
        field_for(schema, view, f"{prefix}.{view.name}" if prefix else view.name, depth)
        for view in schema.authoring_slots(class_name)
    ]


def statement_form(schema: Any, group: Any) -> list[Field]:
    """A group's statement form. The judgement slots (direction, strength,
    score) are an assessment's, not the source's, so they are asked only
    where the class requires them: a group whose statements are verdicts."""
    fields = form_spec(schema, group.statement_class)
    if group.verdict_required:
        return fields
    return [f for f in fields if f.name not in policy.JUDGEMENT_SLOTS]


def walk(fields: list[Field]):
    """Every field, nested ones included."""
    for spec in fields:
        yield spec
        yield from walk(spec.fields)
