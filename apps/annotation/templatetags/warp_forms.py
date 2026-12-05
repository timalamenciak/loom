"""Filters the WARP form templates need."""

from django import template

register = template.Library()


@register.filter
def get_item(mapping, key):
    """`refs|get_item:field.target`: a dict entry, or nothing."""
    if not mapping:
        return []
    return mapping.get(key) or []


@register.filter
def problem(item):
    """One check problem, as a line: an identifier problem names its path."""
    if isinstance(item, dict):
        path = item.get("path")
        text = item.get("message") or item.get("reason") or item.get("category") or ""
        return f"{path}: {text}" if path else str(text)
    return str(item)


@register.filter
def term_target(field):
    """The term-lookup target of a term field: `<Class>.<slot>`."""
    return f"{field.owner}.{field.name}"


@register.filter
def partially_grounded(node):
    """Whether a node's values hold a flagged gap (TODO:gap-<key>)."""
    from apps.ecoskos.gaps import partially_grounded as holds_gap

    return holds_gap(node.record, node.definition)
