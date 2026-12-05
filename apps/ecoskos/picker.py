"""Prototype terms (ecoskos) in a term lookup.

A prototype term is offered for a slot the way an ontology term is: only where
it fits. Its `target_ontology` and the prefixes of its `broad_match` IRIs say
which ontology it would join; it fits a slot whose allowed prefixes include
one of them. A term with neither fits every slot and ranks last.

Proposed and submitted terms can be chosen. Accepted and deprecated ones are
not offered; a search that hits one by label offers the end of its
replacement chain instead ("use ... instead"). Rejected ones offer nothing.

A slot holds a chosen prototype term as its CURIE (`ecoskos:NNNNNNN`) where
the release declares the `ecoskos:` prefix and the slot takes it (WARP's
node template variables, taxa aside), and as the placeholder
`TODO:ecoskos-NNNNNNN`, which every WARP check accepts, everywhere else.
Either way the term's IRI and release version are recorded with the choice.
`sync.rewrite_curies` turns placeholders into CURIEs where they now fit.
"""

from __future__ import annotations

import re
from typing import Any

from apps.warp.core import warp_identifiers
from apps.warp.core.vocab_sources import normalize, rank

from . import contract
from .models import PrototypeConcept, VocabRelease
from .services import active_release

PLACEHOLDER = re.compile(r"^TODO:ecoskos-(\d{7})$")
# A prototype term in a slot: its placeholder or its CURIE.
VALUE = re.compile(r"^(?:TODO:ecoskos-|ecoskos:)(\d{7})$")
SELECTABLE = ("proposed", "submitted")
REDIRECTED = ("accepted", "deprecated")


def placeholder(curie: str) -> str:
    """`ecoskos:0000003` as the slot value `TODO:ecoskos-0000003`."""
    return "TODO:ecoskos-" + curie.split(":", 1)[1]


def curie_of(value: str) -> str | None:
    """The ecoskos CURIE a slot value stands for, if it is a prototype term
    (as its placeholder or its CURIE)."""
    found = VALUE.match(value or "")
    return f"ecoskos:{found.group(1)}" if found else None


def takes_curie(target, prefixes) -> bool:
    """Whether a slot can hold an ecoskos CURIE: the release declares the
    prefix and the slot allows it."""
    return prefixes.map.get(
        contract.PREFIX
    ) == contract.NAMESPACE and contract.PREFIX in (target.allowed_prefixes or ())


def slot_value(curie: str, target, prefixes) -> str:
    """How a slot holds the prototype term `curie`: as the CURIE where it
    can, otherwise as its placeholder."""
    return curie if takes_curie(target, prefixes) else placeholder(curie)


def in_form_of(value: str, curie: str) -> str:
    """`curie` written the way `value` (a prototype term in the same slot) is."""
    return curie if contract.CURIE.match(value or "") else placeholder(curie)


def fit(concept: PrototypeConcept, target, prefixes) -> str | None:
    """'scoped' if the concept says it belongs under one of the target's
    prefixes, 'unscoped' if it says nothing, None if it belongs elsewhere."""
    declared = {
        p.lower()
        for p in [
            concept.target_ontology or "",
            *(prefixes.prefix(iri) or "" for iri in concept.broad_match or []),
        ]
        if p
    }
    if not declared:
        return "unscoped"
    allowed = {p.lower() for p in target.allowed_prefixes or ()}
    return "scoped" if declared & allowed else None


def concepts(release: VocabRelease | None) -> list[PrototypeConcept]:
    """The concepts of the release Loom grounds against (none if no release)."""
    if release is None:
        return []
    return list(
        PrototypeConcept.objects.filter(
            first_seen_in__imported_at__lte=release.imported_at
        )
    )


def _candidate(concept, release, place, score, exact, value, **extra) -> dict[str, Any]:
    return {
        "id": value,
        "label": concept.label,
        "definition": (concept.definition or "")[:300],
        "scope_note": concept.scope_note or "",
        "provider": "ecoskos",
        "prototype": True,
        "unscoped": place == "unscoped",
        "ecoskos": {
            "id": concept.curie,
            "iri": concept.iri,
            "status": concept.status,
            "version": release.version,
        },
        "ineligible": [],
        "score": score,
        "exact": exact,
        **extra,
    }


def _hits_label(wanted: str, concept) -> bool:
    return any(
        wanted in normalize(label) for label in [concept.label, *concept.alt_labels]
    )


def search(query: str, target, prefixes, *, verify=None) -> list[dict[str, Any]]:
    """Prototype candidates for `query` in a slot of `target`.

    `verify(curie)` returns an upstream record (label, definition) for a
    replacement IRI; without it (offline) the CURIE stands for its label.
    """
    wanted = normalize(query)
    release = active_release()
    pool = concepts(release)
    if not wanted or not pool:
        return []
    by_iri = {c.iri: c for c in pool}
    found: list[dict[str, Any]] = []
    for concept in pool:
        labels = [concept.label, *concept.alt_labels]
        exact = wanted == normalize(concept.label)
        if concept.status in SELECTABLE:
            in_label = _hits_label(wanted, concept)
            if not (in_label or wanted in normalize(concept.definition)):
                continue
            place = fit(concept, target, prefixes)
            if place is None:
                continue
            # A hit in the definition alone is the weakest kind of match.
            score = rank(query, labels[0], labels[1:]) if in_label else 0.0
            value = slot_value(concept.curie, target, prefixes)
            found.append(_candidate(concept, release, place, score, exact, value))
        elif concept.status in REDIRECTED and _hits_label(wanted, concept):
            replacement = _redirect(concept, by_iri, target, prefixes, release, verify)
            if replacement is not None:
                replacement.update(
                    exact=exact,
                    score=rank(query, labels[0], labels[1:]),
                    instead_of={"id": concept.curie, "label": concept.label},
                )
                found.append(replacement)
    return found


def _redirect(concept, by_iri, target, prefixes, release, verify):
    """What to use instead of an accepted or deprecated concept: the end of its
    replacement chain, if that can be chosen for this slot."""
    records = {
        iri: {"iri": iri, "replaced_by": c.replaced_by} for iri, c in by_iri.items()
    }
    try:
        end = contract.resolve(concept.iri, records)[-1]
    except ValueError:
        return None
    if contract.is_ecoskos(end):
        last = by_iri.get(end)
        if last is None or last.status not in SELECTABLE:
            return None  # the chain ends at a rejected or retired term
        place = fit(last, target, prefixes)
        if place is None:
            return None
        value = slot_value(last.curie, target, prefixes)
        return _candidate(last, release, place, 0.0, False, value)
    curie = prefixes.compact(end)
    record: dict[str, Any] = {"id": curie, "iri": end, "label": curie}
    if verify is not None:
        try:
            record = {**record, **verify(curie), "id": curie}
        except Exception:  # an outage leaves the CURIE standing for the label
            pass
    return {
        "id": curie,
        "label": record.get("label") or curie,
        "definition": (record.get("definition") or "")[:300],
        "provider": record.get("provider") or "upstream",
        "prototype": False,
        "ineligible": warp_identifiers.eligibility(target, record, prefixes),
    }


def selection(curie: str, value: str | None = None) -> dict[str, Any]:
    """What is recorded when an annotator chooses a prototype term: its IRI
    and the release it was chosen from, read from the database, never from
    the request; `value` is how the slot holds it (its placeholder unless
    given). Raises LookupError if it cannot be chosen."""
    release = active_release()
    concept = PrototypeConcept.objects.filter(curie=curie).first()
    if release is None or concept is None:
        raise LookupError(f"{curie} is not a term of the active ecoskos release")
    if concept.status not in SELECTABLE:
        raise LookupError(f"{curie} is {concept.status}; it cannot be chosen")
    if value is not None and curie_of(value) != curie:
        raise LookupError(f"{value} does not hold {curie}")
    return {
        "id": value or placeholder(curie),
        "label": concept.label,
        "source": "ecoskos",
        "ecoskos_id": curie,
        "iri": concept.iri,
        "ecoskos_version": release.version,
    }


def used_in(value: Any) -> set[str]:
    """Every prototype-term value (placeholder or CURIE) in a record (any
    depth)."""
    if isinstance(value, str):
        return {value} if VALUE.match(value) else set()
    if isinstance(value, dict):
        return set().union(*(used_in(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(used_in(v) for v in value)) if value else set()
    return set()


def recorded(selected_terms, value: Any) -> list[dict[str, Any]]:
    """The prototype-term choices a record uses, with their release versions.
    A choice is matched by its term, so a placeholder rewritten as the CURIE
    keeps the release it was chosen from."""
    wanted = {curie_of(v) for v in used_in(value)}
    latest = {  # a term chosen again under a later release: the later choice
        t["ecoskos_id"]: {
            k: t[k] for k in ("id", "ecoskos_id", "iri", "ecoskos_version")
        }
        for t in selected_terms or []
        if t.get("ecoskos_id") in wanted
    }
    return [latest[key] for key in sorted(latest)]
