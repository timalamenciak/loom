"""Binding: what a WARP form posts, turned into a record (and back).

Keys are a field's path with `__` between parts; a multivalued field's items
carry their index (`place__0`, `comparator__1__comparator_type`). A record
comes back with only the slots that were given, each coerced to its range;
anything that cannot be is an error at its path, never a guess. References
must name a known handle (a node, a statement, a document, ...), and a term
must use one of its slot's allowed prefixes, so a bound record can only say
what the active WARP release allows.

`flatten` is the inverse, for prefilling a form from a stored record.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping

from apps.warp.core import formspec

SEPARATOR = "__"
TRUE = {"on", "true", "1", "yes"}
FALSE = {"off", "false", "0", "no"}
CURIE = re.compile(r"^([A-Za-z][\w.-]*):(\S+)$")
DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
DATETIME = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$"
)


@dataclass
class Bound:
    record: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return not self.errors


def key_of(path: str) -> str:
    return path.replace(".", SEPARATOR)


def _value(data: Mapping[str, Any], key: str) -> str | None:
    raw = data.get(key)
    if isinstance(raw, (list, tuple)):
        raw = raw[-1] if raw else None
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _indices(data: Mapping[str, Any], key: str) -> list[int]:
    pattern = re.compile(rf"^{re.escape(key)}{SEPARATOR}(\d+)(?:{SEPARATOR}|$)")
    found = {int(m.group(1)) for k in data for m in [pattern.match(k)] if m}
    return sorted(found)


def _has_any(data: Mapping[str, Any], key: str) -> bool:
    prefix = key + SEPARATOR
    return any(k.startswith(prefix) and _value(data, k) is not None for k in data)


def _coerce(
    spec: formspec.Field, text: str, handles: Mapping[str, Iterable[str]] | None
) -> Any:
    """One posted value, as its slot's range; raises ValueError with the reason."""
    widget = spec.widget
    if widget in ("select", "autocomplete"):
        if text not in {value for value, _ in spec.choices}:
            raise ValueError(f"{text!r} is not one of the allowed values")
        return text
    if widget == "checkbox":
        if text.lower() in TRUE:
            return True
        if text.lower() in FALSE:
            return False
        raise ValueError("must be true or false")
    if widget == "integer":
        try:
            return int(text)
        except ValueError:
            raise ValueError("must be a whole number") from None
    if widget == "number":
        try:
            number = Decimal(text)
        except InvalidOperation:
            raise ValueError("must be a number") from None
        return (
            int(number)
            if number == number.to_integral_value() and "." not in text
            else float(number)
        )
    if widget == "date":
        if not DATE.match(text):
            raise ValueError("must be a date (YYYY, YYYY-MM or YYYY-MM-DD)")
        return text
    if widget == "datetime":
        if not DATETIME.match(text):
            raise ValueError("must be a date and time (YYYY-MM-DDThh:mm)")
        return text
    if widget == "term":
        found = CURIE.match(text)
        if not found:
            if spec.free_text:
                return text
            raise ValueError("must be a term identifier (prefix:id)")
        if (
            spec.allowed_prefixes
            and found.group(1) != "TODO"
            and found.group(1) not in spec.allowed_prefixes
        ):
            if spec.free_text:
                return text
            raise ValueError(
                f"prefix {found.group(1)!r} is not allowed here "
                f"(allowed: {', '.join(spec.allowed_prefixes)})"
            )
        return text
    if widget in ("node", "statement", "record", "node_or_value"):
        if widget == "node_or_value" and text in {v for v, _ in spec.choices}:
            return text
        if handles is not None:
            known = set(handles.get(spec.target or "", ()))
            if text not in known:
                raise ValueError(f"{text!r} is not a known {spec.target or 'record'}")
        return text
    if widget == "json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"is not valid JSON ({exc.msg})") from None
    return text


def _check_pattern(spec: formspec.Field, value: Any) -> None:
    if spec.pattern and isinstance(value, str) and not re.search(spec.pattern, value):
        raise ValueError(f"does not have the expected form ({spec.pattern})")


def _check_alternatives(
    alternatives: list[tuple[str, tuple[str, ...]]],
    record: dict[str, Any],
    errors: dict[str, str],
    path: str,
) -> None:
    for kind, slots in alternatives:
        given = [s for s in slots if s in record]
        if not given:
            errors[path or "*"] = f"needs one of {', '.join(slots)}"
        elif kind == "exactly_one_of" and len(given) > 1:
            errors[path or "*"] = f"takes only one of {', '.join(slots)}"


def _bind_item(
    spec: formspec.Field,
    data: Mapping[str, Any],
    key: str,
    handles: Mapping[str, Iterable[str]] | None,
    errors: dict[str, str],
    path: str,
) -> Any:
    if spec.widget == "fieldset":
        if not _has_any(data, key):
            return None
        record = _bind_fields(spec.fields, data, key, handles, errors, path)
        _check_alternatives(spec.alternatives, record, errors, path)
        return record or None
    text = _value(data, key)
    if text is None:
        return None
    try:
        value = _coerce(spec, text, handles)
        _check_pattern(spec, value)
        return value
    except ValueError as exc:
        errors[path] = str(exc)
        return None


def _bind_fields(
    fields: list[formspec.Field],
    data: Mapping[str, Any],
    prefix: str,
    handles: Mapping[str, Iterable[str]] | None,
    errors: dict[str, str],
    path: str,
) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for spec in fields:
        key = f"{prefix}{SEPARATOR}{spec.name}" if prefix else spec.name
        where = f"{path}.{spec.name}" if path else spec.name
        if spec.multivalued:
            items = []
            for index in _indices(data, key):
                value = _bind_item(
                    spec,
                    data,
                    f"{key}{SEPARATOR}{index}",
                    handles,
                    errors,
                    f"{where}[{index}]",
                )
                if value is not None:
                    items.append(value)
            if items:
                record[spec.name] = items
        else:
            value = _bind_item(spec, data, key, handles, errors, where)
            if value is not None:
                record[spec.name] = value
        if spec.required and spec.name not in record and where not in errors:
            if not any(e.startswith(where) for e in errors):
                errors[where] = "is required"
    return record


def bind(
    schema: Any,
    class_name: str,
    data: Mapping[str, Any],
    *,
    handles: Mapping[str, Iterable[str]] | None = None,
    prefix: str = "",
    fields: list[formspec.Field] | None = None,
) -> Bound:
    """The record a form for `class_name` posted. `handles` maps a reference
    target (node, statement, document, agent, ...) to the handles it may name;
    without it references are not checked. `fields` narrows the form (a
    statement form, say); by default it is every authorable slot."""
    if fields is None:
        fields = formspec.form_spec(schema, class_name)
    errors: dict[str, str] = {}
    record = _bind_fields(fields, data, key_of(prefix), handles, errors, "")
    _check_alternatives(schema.required_alternatives(class_name), record, errors, "")
    return Bound(record, errors)


def _flat_value(spec: formspec.Field, value: Any) -> str:
    if spec.widget == "json":
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _flatten_fields(
    fields: list[formspec.Field], record: Mapping[str, Any], prefix: str, out: dict
) -> None:
    for spec in fields:
        if spec.name not in record or record[spec.name] is None:
            continue
        key = f"{prefix}{SEPARATOR}{spec.name}" if prefix else spec.name
        values = record[spec.name]
        items = (
            list(enumerate(values))
            if spec.multivalued and isinstance(values, list)
            else [(None, values)]
        )
        for index, value in items:
            item_key = key if index is None else f"{key}{SEPARATOR}{index}"
            if spec.widget == "fieldset" and isinstance(value, Mapping):
                _flatten_fields(spec.fields, value, item_key, out)
            else:
                out[item_key] = _flat_value(spec, value)


def flatten(
    schema: Any,
    class_name: str,
    record: Mapping[str, Any],
    fields: list[formspec.Field] | None = None,
) -> dict[str, str]:
    """The form data that binds back to `record` (the form's slots only)."""
    out: dict[str, str] = {}
    if fields is None:
        fields = formspec.form_spec(schema, class_name)
    _flatten_fields(fields, record, "", out)
    return out
