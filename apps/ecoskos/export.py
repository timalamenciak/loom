"""What a StatementSet export says about ecoskos, and which statements it
leaves out.

Slots hold prototype terms as stored: `ecoskos:NNNNNNN` where the release
declares the prefix and the slot takes it, `TODO:ecoskos-NNNNNNN` (which
WARP accepts) elsewhere. A StatementSet has no slot for a prefix map or a
JSON-LD context, so an export carries the ecoskos release version, the
prefix (and whether the WARP release declares it) and each term's IRI in
comment lines at its head (and in the export's audit event), without
changing what the file reads as.

Options:
- `unresolved`: statements with open term gaps (a gap placeholder a curator
  has not kept as text) are left out by default and counted; with this, they
  are included with their placeholders, for review.
- `replacements`: a prototype term the active release accepted or deprecated
  is written as the end of its replacement chain; the original IRI and the
  version it was chosen from are kept in the header and the audit event.
"""

from __future__ import annotations

from typing import Any

from apps.warp.core import gap_text, warp_identifiers

from . import contract, picker
from .services import active_release


def context(values: Any, schema, *, replacements: bool = False) -> dict[str, Any]:
    """{version, prefix, namespace, declared, terms, substitute} for the
    prototype terms used in `values`; `declared`: whether the WARP release
    declares the prefix."""
    from . import sync

    release = active_release()
    used = picker.used_in(values)
    by_iri = {c.iri: c for c in picker.concepts(release)}
    by_curie = {c.curie: c for c in by_iri.values()}
    prefixes = warp_identifiers.PrefixMap(schema)
    terms, mapping = [], {}
    for value in sorted(used):
        curie = picker.curie_of(value) or ""
        concept = by_curie.get(curie)
        entry: dict[str, Any] = {
            "value": value,
            "curie": curie,
            "iri": concept.iri if concept else contract.expand(curie),
            "label": concept.label if concept else "",
            "status": concept.status if concept else "unknown",
        }
        if replacements and concept and concept.status in ("accepted", "deprecated"):
            found = sync.replacement(concept, by_iri, prefixes, value)
            if found is not None:
                mapping[value] = found["id"]
                entry["written_as"] = found["id"]
        terms.append(entry)
    return {
        "version": release.version if release else "",
        "prefix": contract.PREFIX,
        "namespace": contract.NAMESPACE,
        "declared": prefixes.map.get(contract.PREFIX) == contract.NAMESPACE,
        "terms": terms,
        "substitute": mapping,
    }


def header(found: dict[str, Any], *, excluded: int, unresolved: bool) -> bytes:
    declared = (
        "declared by this WARP release"
        if found["declared"]
        else "not declared by this WARP release: TODO:ecoskos-NNNNNNN stands for "
        "ecoskos:NNNNNNN"
    )
    lines = [
        f"ecoskos {found['version'] or '(no release)'}: "
        f"prefix {found['prefix']}: <{found['namespace']}> ({declared})"
    ]
    for term in found["terms"]:
        line = f"  {term['value']} = {term['iri']} ({term['label'] or '?'}, {term['status']})"
        if term.get("written_as"):
            line += f", written as {term['written_as']}"
        lines.append(line)
    if unresolved:
        lines.append(
            "Includes statements with unresolved term gaps (TODO:gap-...), for review."
        )
    elif excluded:
        lines.append(f"{excluded} statement(s) with unresolved term gaps left out.")
    return gap_text.header(lines)


def log(found: dict[str, Any], *, excluded: int, unresolved: bool) -> dict[str, Any]:
    """What the export's audit event records about ecoskos."""
    return {
        "ecoskos_version": found["version"],
        "ecoskos_prefix": f"{found['prefix']}: {found['namespace']}",
        "ecoskos_prefix_declared": found["declared"],
        "ecoskos_terms": {t["value"]: t["iri"] for t in found["terms"]},
        "replacements": {
            t["iri"]: t["written_as"] for t in found["terms"] if t.get("written_as")
        },
        "unresolved_excluded": excluded,
        "unresolved_included": unresolved,
    }


def for_interstitial(state: dict[str, Any], *, unresolved=False, replacements=False):
    """The export hook of the interstitial workflow: {kept, exclude,
    substitute, header, log} for a paper's state."""
    from apps.interstitial.models import InterstitialPaper
    from apps.warp import pins

    from .gaps import kept_as_text_for

    kept = kept_as_text_for(state)
    exclude = {}
    if not unresolved:
        for finding in state.get("findings") or []:
            records = ((finding.get("annotation") or {}).get("fragment") or {}).get(
                "records"
            )
            if records and gap_text.open_gaps(records, kept):
                exclude[finding["finding_id"]] = "unresolved term gaps"
    values = [
        ((f.get("annotation") or {}).get("fragment") or {}).get("records")
        for f in state.get("findings") or []
        if f["finding_id"] not in exclude
    ]
    paper = InterstitialPaper.objects.filter(identifier=state.get("id") or "").first()
    if paper is not None and paper.assignment is not None:
        schema = pins.schema_for(paper.assignment.project)
    else:
        from apps.warp.core import warp_adapter, warp_snapshot

        schema = warp_adapter.open_schema(warp_snapshot.load())
    found = context(values, schema, replacements=replacements)
    return {
        "kept": kept,
        "exclude": exclude,
        "substitute": found["substitute"],
        "header": header(found, excluded=len(exclude), unresolved=unresolved),
        "log": log(found, excluded=len(exclude), unresolved=unresolved),
    }
