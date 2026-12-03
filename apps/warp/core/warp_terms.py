"""Targeted term retrieval: OLS, ELMO, Wikidata and WARP's local register.

`TargetedGateway` searches only where a target's allowed prefixes point, so a
lookup for an ENVO-only template variable reaches ENVO rather than whatever
the federation ranks first. Every candidate is a real record; nothing here
invents an identifier. Eligibility for the target is decided by
`warp_identifiers.eligibility`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apps.warp.core.vocab_sources import LookupError
from apps.warp.core.warp_identifiers import Target

# --- targeted retrieval -------------------------------------------------------------------

# Prefixes searched in OLS, by OLS ontology id. A target is searched only in the
# ontologies its allowed prefixes name, so "soil" for an ENVO-only variable
# reaches ENVO's soil instead of whatever the federation ranks first.
OLS_ONTOLOGIES = {
    prefix: prefix.lower()
    for prefix in (
        "ENVO",
        "PATO",
        "NCBITaxon",
        "PCO",
        "GO",
        "CHEBI",
        "PO",
        "UBERON",
        "OBA",
        "TO",
        "FLOPO",
        "ECOCORE",
        "UO",
        "OBI",
        "BFO",
        "RO",
    )
}
# Searched elsewhere or not searchable as terms: ELMO (its own OBO graph),
# Wikidata for places, and WARP's own or placeholder prefixes, which the
# register or a person supplies.
NOT_SEARCHED = frozenset(
    {
        "TODO",
        "scale",
        "place",
        "concept",
        "term",
        "node",
        "unit",
        "ISO3166-2",
        "geonames",
        "tgn",
    }
)
ELMO_FLOOR = 0.5
ELMO_LIMIT = 8


class TargetedGateway:
    """Terminology search restricted to what a target can take.

    Reuses vocab_sources.Sources: OLS per ontology, with every candidate opened
    as its full term record (definition, synonyms, obsolete flag); the
    Wikidata-to-NCBITaxon bridge for vernacular taxon names; Wikidata entities
    for places; ELMO from its OBO graph (timalamenciak/elmo, fetched once and
    cached, each record carrying the graph's SHA-256). Every HTTP response is
    cached on disk. Only a failed request is an error, so an empty OLS answer is
    a complete search that found nothing.
    """

    def __init__(
        self,
        directory: Path | str,
        prefixes: dict[str, str],
        *,
        elmo_path: Path | str | None = None,
        sources: Any = None,
    ) -> None:
        from apps.warp.core.vocab_sources import HttpCache, Sources

        if sources is None:
            sources = Sources(HttpCache(directory), prefixes, [], elmo=elmo_path)
        self.sources = sources
        self.http = getattr(sources, "http", None)

    def search(
        self, concept: dict[str, Any], target: "Target | None" = None
    ) -> dict[str, Any]:
        from apps.warp.core.vocab_sources import (
            TAXON_IDENTITY_FLOOR,
            rank,
            taxon_queries,
        )

        names = [
            n
            for n in dict.fromkeys([concept["label"], *(concept.get("synonyms") or [])])
            if n
        ][:3]
        identity_names = names[:]
        if concept.get("kind") in ("taxon", "guild"):
            names = taxon_queries(names)[:4]
        found: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        searched: list[dict[str, Any]] = []
        allowed = (
            list(target.allowed_prefixes)
            if target is not None
            else list(OLS_ONTOLOGIES)
        )
        for prefix in allowed:
            if prefix in OLS_ONTOLOGIES:
                for query in names:
                    searched.append(
                        {
                            "provider": "ols",
                            "ontology": OLS_ONTOLOGIES[prefix],
                            "query": query,
                        }
                    )
                    try:
                        self.sources.ols_candidates(
                            query, OLS_ONTOLOGIES[prefix], found, errors
                        )
                    except LookupError as exc:
                        errors.append(str(exc))
                if (
                    prefix == "NCBITaxon"
                    and concept.get("kind") in ("taxon", "guild")
                    and not any(
                        c.startswith("NCBITaxon:")
                        and max(
                            rank(q, t["label"], t.get("synonyms") or ())
                            for q in identity_names
                        )
                        >= TAXON_IDENTITY_FLOOR
                        for c, t in found.items()
                    )
                ):
                    searched.append(
                        {"provider": "wikidata-ncbi-bridge", "queries": identity_names}
                    )
                    try:
                        bridge = self.sources.ncbi_from_wikidata(identity_names)
                        found.update(bridge["candidates"])
                        errors += bridge["errors"]
                        for query in bridge.get("names", [])[:3]:
                            searched.append(
                                {
                                    "provider": "ols",
                                    "ontology": "ncbitaxon",
                                    "query": query,
                                    "via": "wikidata scientific name",
                                }
                            )
                            self.sources.ols_candidates(
                                query,
                                "ncbitaxon",
                                found,
                                errors,
                                via="wikidata scientific name",
                                alias=query,
                            )
                    except LookupError as exc:
                        errors.append(str(exc))
            elif prefix == "ELMO":
                searched.append({"provider": "elmo", "queries": names})
                try:
                    terms = [
                        t
                        for t in self.sources.elmo().values()
                        if t["id"].startswith("ELMO:")
                    ]
                except (LookupError, OSError, ValueError) as exc:
                    errors.append(str(exc))
                    continue

                def score(term):
                    labels = [term["label"], term["label"].replace(" process", "")]
                    return max(
                        rank(q, label, term.get("synonyms") or ())
                        for q in names
                        for label in labels
                    )

                for term in sorted(terms, key=score, reverse=True)[:ELMO_LIMIT]:
                    if score(term) >= ELMO_FLOOR:
                        found.setdefault(term["id"], dict(term))
            elif prefix == "wd":
                for query in names[:2]:
                    searched.append({"provider": "wikidata", "query": query})
                    try:
                        for hit in self.sources.wikidata_search(query)[:4]:
                            curie = "wd:" + hit
                            if curie not in found:
                                found[curie] = self.sources.verify(curie)
                    except (LookupError, AttributeError) as exc:
                        errors.append(str(exc))
            elif prefix in NOT_SEARCHED:
                searched.append(
                    {
                        "provider": None,
                        "prefix": prefix,
                        "note": "not searchable as a term",
                    }
                )
            else:
                errors.append(f"No terminology provider configured for prefix {prefix}")
                searched.append(
                    {"provider": None, "prefix": prefix, "note": "unsupported prefix"}
                )
        candidates = []
        for identifier, record in found.items():
            candidates.append(
                {
                    **record,
                    "id": record.get("id") or identifier,
                    "provider": record.get("provider") or "ols",
                }
            )
        return {"candidates": candidates, "errors": errors, "searched": searched}
