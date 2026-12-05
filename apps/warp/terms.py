"""Term lookup for a term slot, shared by both workflows' pickers.

A term slot takes a term chosen from a retrieved record, a registered local
term, or a `TODO:` placeholder (warp_identifiers.check_identifiers). Lookup
searches offline first, the release's local register and its template terms,
then online through the gateway the interstitial grounding uses (OLS,
Wikidata, ELMO, cached on disk), when the deployment can reach it. Every
candidate says why its target cannot take it, if it cannot, so the person
sees it but cannot choose it.

Prototype terms from the active ecoskos release join the results where they
fit the slot (apps.ecoskos.picker). Ranking: an exact label match first,
whatever its source; then by how close the match is, in bands, with
ontology terms above prototype terms in the same band, and prototype terms
that name no ontology last.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings

from apps.ecoskos import picker
from apps.warp.core import warp_identifiers
from apps.warp.core.vocab_sources import SIMILARITY_BANDS, normalize, rank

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


def band(score: float) -> int:
    """0 for the closest matches, len(SIMILARITY_BANDS) for the weakest."""
    return next(
        (i for i, floor in enumerate(SIMILARITY_BANDS) if score >= floor),
        len(SIMILARITY_BANDS),
    )


def order(candidate: dict[str, Any]) -> tuple:
    prototype = bool(candidate.get("prototype"))
    return (
        bool(candidate["ineligible"]),
        not candidate.get("exact"),
        bool(candidate.get("unscoped")),
        band(candidate.get("score") or 0.0),
        prototype,
        candidate["label"].lower(),
    )


def lookup(schema, target_name: str, query: str, *, online: bool = True) -> dict:
    """{target, candidates: [{id, label, definition, provider, ineligible,
    prototype, ...}], errors}, ranked as the module says."""
    found_target = target(schema, target_name)
    prefixes = warp_identifiers.PrefixMap(schema)
    candidates = {c["id"]: c for c in _offline(schema, query)}
    errors: list[str] = []
    online_gateway = None
    if online and query.strip():
        try:
            online_gateway = gateway(schema)
            searched = online_gateway.search({"label": query.strip()}, found_target)
            for candidate in searched.get("candidates") or []:
                key = prefixes.compact(
                    candidate.get("id") or candidate.get("iri") or ""
                )
                if key:
                    candidates.setdefault(key, {**candidate, "id": key})
            errors += searched.get("errors") or []
        except Exception as exc:  # a lookup outage must not break the form
            errors.append(f"online lookup failed: {exc}")
    wanted = normalize(query)
    shaped = []
    for candidate in candidates.values():
        label = candidate.get("label", "")
        shaped.append(
            {
                "id": candidate["id"],
                "label": label,
                "definition": (candidate.get("definition") or "")[:300],
                "provider": candidate.get("provider") or candidate.get("source", ""),
                "ineligible": warp_identifiers.eligibility(
                    found_target, candidate, prefixes
                ),
                "score": rank(query, label, candidate.get("synonyms") or ()),
                "exact": bool(wanted) and wanted == normalize(label),
            }
        )
    verify = None
    if online_gateway is not None:
        verify = getattr(getattr(online_gateway, "sources", None), "verify", None)
    known = {c["id"]: c for c in shaped}
    for candidate in picker.search(query, found_target, prefixes, verify=verify):
        already = known.get(candidate["id"])
        if already is None:
            known[candidate["id"]] = candidate
            shaped.append(candidate)
        elif candidate.get("instead_of"):
            # The replacement is already listed: say what it replaces.
            already["instead_of"] = candidate["instead_of"]
            already["exact"] = already.get("exact") or candidate.get("exact")
    shaped.sort(key=order)
    return {
        "target": found_target.as_dict(),
        "candidates": shaped[:LIMIT],
        "errors": errors,
    }
