"""Targeted term retrieval: OLS, ELMO, Wikidata and WARP's local register.

`TargetedGateway` searches only where a target's allowed prefixes point, so a
lookup for an ENVO-only template variable reaches ENVO rather than whatever
the federation ranks first. Every candidate is a real record; nothing here
invents an identifier. Eligibility for the target is decided by
`warp_identifiers.eligibility`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from apps.warp.core.vocab_sources import (
    ROUTES,
    HttpCache,
    LookupError,
    digest,
    rank,
)
from apps.warp.core.warp_identifiers import Target

TS4NFDI_GATEWAY = "https://terminology.services.base4nfdi.de/api-gateway"

# --- TS4NFDI, untargeted ------------------------------------------------------------------


def strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return strings(value.get("value", []))
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return []


class Gateway:
    """Open search across TS4NFDI's federated terminologies, for a concept with
    no target (vocabulary proposals); an annotation uses TargetedGateway."""

    def __init__(self, directory, prefixes):
        self.http = HttpCache(directory)
        self.prefixes = prefixes

    def get(self, url):
        payload = self.http.get(url)
        try:
            if isinstance(payload, list) and not payload:
                # The gateway answers 200 with [] when a backend holds nothing for
                # the request. It carries no backend status either, so it is still
                # not evidence of absence, but it is not a malformed payload.
                raise LookupError(
                    "TS4NFDI returned no records and no backend status: " + url
                )
            if not isinstance(payload, dict) or not isinstance(
                payload.get("collection"), list
            ):
                raise LookupError("Unexpected TS4NFDI response format")
            databases = payload.get("responseConfig", {}).get("databases")
            if not databases or any(
                str(db.get("statusCode")) != "200" for db in databases
            ):
                raise LookupError(
                    "TS4NFDI reported incomplete backend responses: "
                    + json.dumps(
                        [
                            db
                            for db in databases or []
                            if str(db.get("statusCode")) != "200"
                        ]
                        or "missing backend response metadata",
                        ensure_ascii=False,
                    )
                )
        except LookupError:
            # A partial federated response must not become a permanent cached success.
            (self.http.directory / (digest(url) + ".json")).unlink(missing_ok=True)
            raise
        return payload["collection"]

    def normalize_term(self, term):
        iri = term.get("iri") or term.get("@id")
        if not isinstance(iri, str) or not iri.startswith(("http://", "https://")):
            return None
        identifier = iri
        for prefix, namespace in sorted(
            self.prefixes.items(), key=lambda pair: -len(str(pair[1]))
        ):
            if isinstance(namespace, str) and iri.startswith(namespace):
                identifier = prefix + ":" + iri[len(namespace) :]
                break
        label = " ".join(strings(term.get("label")))
        if not label:
            return None
        return {
            "id": identifier,
            "iri": iri,
            "label": label,
            "definition": " ".join(strings(term.get("descriptions"))),
            "synonyms": strings(term.get("synonyms")),
            "obsolete": term.get("obsolete") in (True, "true", "True", 1),
            "provider": "ts4nfdi",
            "source_name": term.get("source_name"),
            "source": term.get("source"),
            "ontology": term.get("ontology"),
            "version": term.get("version"),
            "source_url": term.get("source_url"),
        }

    def search(self, concept):
        candidates, errors, searched = {}, [], []
        queries = list(dict.fromkeys([concept["label"], *concept.get("synonyms", [])]))[
            :3
        ]
        external = {}
        for query in queries:
            url = (
                TS4NFDI_GATEWAY
                + "/search?"
                + urlencode({"query": query, "showResponseConfiguration": "true"})
            )
            searched.append({"provider": "ts4nfdi", "query": query, "url": url})
            try:
                for raw in self.get(url):
                    term = self.normalize_term(raw)
                    if term and not term["obsolete"]:
                        previous = external.get(term["id"])
                        if previous is None or (
                            not previous["definition"] and term["definition"]
                        ):
                            external[term["id"]] = term
            except LookupError as exc:
                errors.append(str(exc))
        routes = ROUTES.get(concept["kind"], [])
        ranked = sorted(
            external.values(),
            key=lambda term: (
                str(term.get("ontology", "")).lower() in routes,
                max(rank(q, term["label"], term["synonyms"]) for q in queries),
            ),
            reverse=True,
        )
        # Fetch the actual records, not just ranked search snippets, before reconciliation.
        for term in ranked[:8]:
            if not term["ontology"] or not term["source_name"]:
                continue
            url = (
                TS4NFDI_GATEWAY
                + "/artefacts/"
                + quote(term["ontology"], safe="")
                + "/resources/classes/"
                + quote(term["iri"], safe="")
                + "?"
                + urlencode(
                    {
                        "database": term["source_name"],
                        "showResponseConfiguration": "true",
                    }
                )
            )
            try:
                records = [self.normalize_term(raw) for raw in self.get(url)]
                record = next(
                    (r for r in records if r and r["iri"] == term["iri"]), None
                )
                if not record or record["obsolete"]:
                    raise LookupError(
                        "No active TS4NFDI detail record for " + term["iri"]
                    )
                record["retrieval_url"] = url
                candidates[record["id"]] = record
            except LookupError as exc:
                errors.append(str(exc))
        return {
            "candidates": list(candidates.values()),
            "errors": errors,
            "searched": searched,
            "candidate_limit": 8,
            "external_hits": len(external),
        }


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
        "ecoskos",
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
