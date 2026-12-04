"""Term lookup for a manual annotation's term fields.

A term slot takes a term chosen from a retrieved record, a registered local
term, or a `TODO:` placeholder (warp_identifiers.check_identifiers). Lookup
searches offline first, the release's local register and its template terms,
then online through the gateway the interstitial grounding uses (OLS,
Wikidata, ELMO, cached on disk), when the deployment can reach it. Every
candidate says why its target cannot take it, if it cannot, so the person
sees it but cannot choose it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings

from apps.warp.core import warp_identifiers
from apps.warp.core.vocab_sources import normalize

LIMIT = 15


def target(schema, name: str) -> warp_identifiers.Target:
    """`template:<id>.<var>` (a node template's variable) or `<Class>.<slot>`."""
    if name.startswith("template:"):
        template_id, _, var = name.removeprefix("template:").rpartition(".")
        if template_id not in schema.templates:
            raise LookupError(f"no node template {template_id!r}")
        names = [v["name"] for v in schema.templates[template_id].get("vars") or []]
        if var not in names:
            raise LookupError(f"{template_id} has no variable {var!r}")
        return warp_identifiers.template_target(schema, template_id, var)
    owner, _, slot = name.partition(".")
    if not slot or not schema.is_class(owner) or schema.slot(owner, slot) is None:
        raise LookupError(f"no slot {name!r}")
    return warp_identifiers.slot_target(schema, owner, slot)


def _offline(schema, query: str) -> list[dict[str, Any]]:
    wanted = normalize(query)
    register = warp_identifiers.Register.load(schema.snapshot)
    pool = list(register.terms.values()) + [
        {"id": identifier, **term, "provider": "warp-template"}
        for identifier, term in schema.template_terms.items()
    ]
    return [
        term
        for term in pool
        if wanted
        and (
            wanted in normalize(term.get("label", ""))
            or wanted in normalize(term.get("id", ""))
        )
    ]


def gateway(schema):
    from apps.warp.core.warp_terms import TargetedGateway

    return TargetedGateway(
        Path(settings.MEDIA_ROOT) / "warp" / "http_cache",
        warp_identifiers.PrefixMap(schema).map,
    )


def lookup(schema, target_name: str, query: str, *, online: bool = True) -> dict:
    """{target, candidates: [{id, label, definition, provider, ineligible}],
    errors}: the target's allowed prefixes first, the rest marked."""
    found_target = target(schema, target_name)
    prefixes = warp_identifiers.PrefixMap(schema)
    candidates = {c["id"]: c for c in _offline(schema, query)}
    errors: list[str] = []
    if online and query.strip():
        try:
            searched = gateway(schema).search({"label": query.strip()}, found_target)
            for candidate in searched.get("candidates") or []:
                key = prefixes.compact(
                    candidate.get("id") or candidate.get("iri") or ""
                )
                if key:
                    candidates.setdefault(key, {**candidate, "id": key})
            errors += searched.get("errors") or []
        except Exception as exc:  # a lookup outage must not break the form
            errors.append(f"online lookup failed: {exc}")
    shaped = []
    for candidate in candidates.values():
        shaped.append(
            {
                "id": candidate["id"],
                "label": candidate.get("label", ""),
                "definition": (candidate.get("definition") or "")[:300],
                "provider": candidate.get("provider") or candidate.get("source", ""),
                "ineligible": warp_identifiers.eligibility(
                    found_target, candidate, prefixes
                ),
            }
        )
    shaped.sort(key=lambda c: (bool(c["ineligible"]), c["label"].lower()))
    return {
        "target": found_target.as_dict(),
        "candidates": shaped[:LIMIT],
        "errors": errors,
    }
