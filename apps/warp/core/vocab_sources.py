"""Auditable ontology retrieval for vocab_helper. No model-generated identifiers."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    temporary.replace(path)


class LookupError(RuntimeError):
    pass


class HttpCache:
    def __init__(self, directory, offline=False, refresh=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.offline, self.refresh = offline, refresh
        self.log = []

    def get(self, url):
        path = self.directory / (digest(url) + ".json")
        if path.exists() and not self.refresh:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            self.log.append(
                {
                    "url": url,
                    "cached": True,
                    "retrieved_at": envelope["retrieved_at"],
                    "sha256": envelope["sha256"],
                }
            )
            return envelope["data"]
        if self.offline:
            self.log.append({"url": url, "error": "not cached (offline)"})
            raise LookupError("Not cached: " + url)
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": "EcoSKOS-helper/0.1 (https://github.com/timalamenciak/causalmosaic)",
                        "Accept": "application/json",
                    },
                )
                with urllib.request.urlopen(request, timeout=30) as response:
                    data = json.load(response)
                if isinstance(data, dict) and data.get("error"):
                    raise LookupError(str(data["error"]))
                stamp = datetime.now(timezone.utc).isoformat()
                envelope = {
                    "url": url,
                    "retrieved_at": stamp,
                    "sha256": digest(data),
                    "data": data,
                }
                write_json(path, envelope)
                self.log.append({k: v for k, v in envelope.items() if k != "data"})
                return data
            except (OSError, ValueError, LookupError) as exc:
                if attempt < 2 and (
                    not isinstance(exc, urllib.error.HTTPError)
                    or exc.code in (429, 500, 502, 503, 504)
                ):
                    time.sleep(attempt + 1)
                    continue
                self.log.append({"url": url, "error": str(exc)})
                raise LookupError(f"Lookup failed: {url}: {exc}") from exc


# One ontology per kind left whole families of ecological terms unreachable, so
# Wikidata became the only hit. Each kind now routes to every ontology that
# plausibly defines it; Wikidata is a fallback below, not a peer.
ROUTES = {
    "taxon": ["ncbitaxon"],
    "environment": ["envo", "ecocore", "pato"],
    "quality": ["pato", "ecocore", "envo", "oba"],
    "process": ["go", "envo", "ecocore"],
    "intervention": ["envo", "ecocore", "go"],
    "chemical": ["chebi", "envo"],
    "life_stage": ["po", "uberon", "ecocore"],
    "guild": ["ecocore", "envo", "ncbitaxon"],
    "other": ["envo", "pato", "go", "ecocore"],
}

# A match or a broader parent should come from an ontology. Wikidata is retained
# for concepts no ontology covers and as the taxon bridge, never as a preference.
# The tier travels with each candidate so the decision prompt and the decision
# guard rank sources the same way.
TIERS = {"ecoskos": 0, "ols": 1, "elmo": 1, "wikidata": 3}
TIER_NAMES = {0: "ecoskos", 1: "ontology", 3: "wikidata-fallback"}
# Similarity bands, best first. Tier precedence applies within a band, so a
# weak local look-alike cannot outrank a much closer ontology record.
SIMILARITY_BANDS = (0.90, 0.70, 0.50)
CANDIDATE_CAP = 12
TIER_CAPS = {0: 8, 1: 24, 3: 6}
OLS_ROWS = 30
OLS_PROMOTE = 6
WIKIDATA_LIMIT = 3
LOCAL_FLOOR = 0.30
# Only a near-identical local name is informative for a taxon, which can never
# become an EcoSKOS term.
TAXON_LOCAL_FLOOR = 0.95
# A taxon counts as resolved only when an NCBITaxon record matches the
# organism's own name, not a fuzzy hit on its parent_query.
TAXON_IDENTITY_FLOOR = 0.90

# Authority citations and open nomenclature are not part of a searchable name.
AUTHORITY = re.compile(
    r"\s+(?:[A-Z][a-z]*\.|[A-Z][a-z]+(?:\s+(?:ex|et|&)\s+[A-Z][a-z]+)?)"
    r"(?:\s+\(?\d{4}\)?)?$"
)
OPEN_NOMENCLATURE = re.compile(
    r"\s+(?:spp?\.|ssp\.|subsp\.|var\.|cf\.|aff\.|agg\.|sensu\s+lato|s\.\s*l\.|"
    r"s\.\s*str\.|complex|group)\b.*$",
    re.IGNORECASE,
)


def taxon_queries(queries):
    """Searchable name variants for a taxon.

    NCBITaxon indexes bare scientific names, so "Festuca campestris Rydb.",
    "Rosa spp." and "Daphnia longispina complex" all miss on the name as the
    paper writes it. Strip the authority citation and the open-nomenclature
    tail, and keep the genus as a coarser fallback for a binomial.
    """
    variants = list(queries)
    for query in queries:
        trimmed = OPEN_NOMENCLATURE.sub("", query).strip()
        trimmed = AUTHORITY.sub("", trimmed).strip() or trimmed
        tokens = trimmed.split()
        # "black spruce" is a vernacular name, so its first word is not a genus.
        genus = tokens[0] if len(tokens) > 1 and tokens[0][:1].isupper() else ""
        for candidate in (trimmed, genus):
            if candidate and len(candidate) > 2:
                variants.append(candidate)
    return list(dict.fromkeys(variants))


def rank(query, label, synonyms=()):
    q = normalize(query)
    scores = []
    for value in [label, *synonyms]:
        value = normalize(value)
        a, b = set(q.split()), set(value.split())
        scores.append(
            max(
                difflib.SequenceMatcher(None, q, value).ratio(),
                len(a & b) / max(1, len(a | b)),
            )
        )
    return max(scores, default=0)


class Sources:
    def __init__(self, cache, prefixes, local_terms, elmo=None):
        self.http, self.prefixes = cache, prefixes
        self.local = {
            t.id: {
                "id": t.id,
                "label": t.label,
                "definition": t.definition,
                "synonyms": t.synonyms,
                "status": t.status,
                "mapped_to": t.mapped_to,
                "mapping_type": t.mapping_type,
                "replaced_by": t.replaced_by,
                "broader": t.broader,
                "provider": "ecoskos",
            }
            for t in local_terms
        }
        self.elmo_path, self._elmo = elmo, None

    def compact(self, iri):
        for prefix, namespace in sorted(
            self.prefixes.items(), key=lambda p: -len(p[1])
        ):
            if iri.startswith(namespace):
                return prefix + ":" + iri[len(namespace) :]
        return None

    def elmo(self):
        if self._elmo is not None:
            return self._elmo
        if self.elmo_path:
            data = json.loads(Path(self.elmo_path).read_text(encoding="utf-8"))
        else:
            data = self.http.get(
                "https://raw.githubusercontent.com/timalamenciak/elmo/main/elmo.json"
            )
        terms = {}
        snapshot_hash = digest(data)
        for graph in data.get("graphs", []):
            for node in graph.get("nodes", []):
                curie = self.compact(node["id"])
                if node.get("type") != "CLASS" or not node.get("lbl") or not curie:
                    continue
                meta = node.get("meta", {})
                terms[curie] = {
                    "id": curie,
                    "iri": node["id"],
                    "label": node["lbl"],
                    "definition": meta.get("definition", {}).get("val", ""),
                    "synonyms": [s["val"] for s in meta.get("synonyms", [])],
                    "obsolete": bool(meta.get("deprecated")),
                    "provider": "elmo",
                    "version": graph.get("version"),
                    "snapshot_sha256": snapshot_hash,
                }
        if not terms:
            raise LookupError(
                "ELMO snapshot has no usable classes; provide elmo.json, not elmo-base.json"
            )
        self._elmo = terms
        return terms

    def verify(self, curie):
        if curie in self.local:
            return self.local[curie]
        prefix, sep, local = curie.partition(":")
        if not sep or prefix not in self.prefixes:
            raise LookupError("Undeclared or malformed CURIE: " + curie)
        if prefix.lower() == "elmo":
            result = self.elmo().get(curie)
            if not result:
                raise LookupError("Not in ELMO snapshot: " + curie)
            return result
        if prefix == "wd":
            url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
                {
                    "action": "wbgetentities",
                    "ids": local,
                    "props": "labels|descriptions|aliases",
                    "languages": "en",
                    "format": "json",
                }
            )
            entity = self.http.get(url).get("entities", {}).get(local, {})
            if "missing" in entity or not entity.get("labels", {}).get("en"):
                raise LookupError("Missing Wikidata entity: " + curie)
            return {
                "id": curie,
                "label": entity["labels"]["en"]["value"],
                "definition": entity.get("descriptions", {})
                .get("en", {})
                .get("value", ""),
                "synonyms": [
                    s["value"] for s in entity.get("aliases", {}).get("en", [])
                ],
                "provider": "wikidata",
                "iri": self.prefixes[prefix] + local,
                "revision": entity.get("lastrevid"),
            }
        iri = self.prefixes[prefix] + local
        return self.verify_iri(iri, curie)

    def verify_iri(self, iri, curie):
        url = "https://www.ebi.ac.uk/ols4/api/terms?" + urllib.parse.urlencode(
            {"iri": iri, "size": 100}
        )
        candidates = self.http.get(url).get("_embedded", {}).get("terms", [])
        candidates = [c for c in candidates if c.get("iri") == iri]
        if not candidates:
            raise LookupError("No OLS record: " + curie)
        candidates.sort(key=lambda c: not c.get("is_defining_ontology"))
        term = candidates[0]
        return {
            "id": curie,
            "iri": iri,
            "label": term["label"],
            "definition": " ".join(term.get("description") or []),
            "synonyms": term.get("synonyms") or [],
            "obsolete": term.get("is_obsolete", False),
            "provider": "ols",
            "ontology": term.get("ontology_name"),
        }

    def ncbi_from_wikidata(self, queries):
        """Resolve a vernacular or abbreviated taxon name to NCBITaxon.

        NCBITaxon indexes scientific names, so "Ruby-crowned Kinglet" and
        "Alder Flycatcher" return nothing and the concept was held or matched to
        Wikidata instead. Wikidata's taxon item carries the NCBI Taxonomy ID
        (P685) and the scientific name (P225). Both come from Wikidata's own
        claims, never from the model, and the resulting NCBITaxon CURIE is
        verified against NCBITaxon before it becomes a candidate. Wikidata is a
        bridge into the taxonomy here, not a match target.
        """
        found, names, errors, searched = {}, [], [], []
        for query in queries:
            searched.append({"provider": "wikidata-ncbi-bridge", "query": query})
            try:
                url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
                    {
                        "action": "wbsearchentities",
                        "search": query,
                        "language": "en",
                        "format": "json",
                        "limit": 3,
                    }
                )
                ids = [hit["id"] for hit in self.http.get(url).get("search", [])]
                if not ids:
                    continue
                url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
                    {
                        "action": "wbgetentities",
                        "ids": "|".join(ids),
                        "props": "claims",
                        "format": "json",
                    }
                )
                entities = self.http.get(url).get("entities", {})
            except LookupError as exc:
                errors.append(str(exc))
                continue
            for qid in ids:
                claims = entities.get(qid, {}).get("claims", {})
                for claim in claims.get("P225", []):
                    value = (claim.get("mainsnak", {}).get("datavalue") or {}).get(
                        "value"
                    )
                    if isinstance(value, str) and value not in names:
                        names.append(value)
                for claim in claims.get("P685", []):
                    value = (claim.get("mainsnak", {}).get("datavalue") or {}).get(
                        "value"
                    )
                    if not isinstance(value, str):
                        continue
                    curie = "NCBITaxon:" + value
                    if curie in found:
                        continue
                    try:
                        found[curie] = {
                            **self.verify(curie),
                            "via": "wikidata:" + qid + " P685",
                            "identifier_match": True,
                        }
                    except LookupError as exc:
                        errors.append(str(exc))
        return {
            "candidates": found,
            "names": names,
            "errors": errors,
            "searched": searched,
        }

    def wikidata_search(self, query):
        """Item ids Wikidata's own search returns for a name (places, mostly)."""
        url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "wbsearchentities",
                "search": query,
                "language": "en",
                "format": "json",
                "limit": 5,
            }
        )
        return [hit["id"] for hit in self.http.get(url).get("search", [])]

    def ols_search(self, query, ontology):
        """Routed ontology search.

        `rows` is deliberately wide: OLS relevance put "phosphorus atom" well
        outside the old eight-hit window, which is how Wikidata became the only
        plausible record for several elements. The breadth is paid back by the
        re-ranking and per-tier cap in `order`.
        """
        url = "https://www.ebi.ac.uk/ols4/api/search?" + urllib.parse.urlencode(
            {
                "q": query,
                "ontology": ontology,
                "rows": OLS_ROWS,
                "type": "class",
                "obsoletes": "false",
            }
        )
        return self.http.get(url).get("response", {}).get("docs", [])

    def ols_candidates(self, query, ontology, found, errors, via=None, alias=None):
        # The wide `rows` buys recall, not candidates: OLS relevance alone put
        # the right record outside the old window. Re-rank the hits on their
        # own returned names and open only the best few, so every candidate the
        # model sees is still a checked record and the call volume stays near
        # what the narrow search cost.
        hits = sorted(
            self.ols_search(query, ontology),
            key=lambda hit: -rank(
                alias or query,
                hit.get("label") or "",
                hit.get("related_synonyms") or (),
            ),
        )
        for hit in hits[:OLS_PROMOTE]:
            curie = self.compact(hit.get("iri", ""))
            if curie and curie not in found:
                try:
                    record = self.verify(curie)
                except LookupError as exc:
                    errors.append(str(exc))
                    continue
                # `alias` is the name the bridge supplied. Keep it so the record
                # is ranked against the name it was actually retrieved for, not
                # only against the vernacular name the paper used.
                found[curie] = {**record, "via": via, "alias": alias} if via else record
            elif not curie and hit.get("iri"):
                # A real term using an undeclared CAMO prefix is not a
                # vocabulary gap. Show it, but require prefix registration
                # before it can be applied.
                foreign = hit.get("obo_id") or hit["iri"]
                if foreign not in found:
                    try:
                        found[foreign] = {
                            **self.verify_iri(hit["iri"], foreign),
                            "requires_prefix_declaration": True,
                        }
                    except LookupError as exc:
                        errors.append(str(exc))

    def search(self, concept):
        names = list(dict.fromkeys([concept["label"], *concept.get("synonyms", [])]))[
            :5
        ]
        queries = names + (
            [concept["parent_query"]] if concept.get("parent_query") else []
        )
        if concept["kind"] in ("taxon", "guild"):
            names, queries = taxon_queries(names), taxon_queries(queries)
        found, errors, warnings, searched = {}, [], [], []
        # Retrieve similar labels as candidates, including retired concepts. The
        # semantic decision below must compare definitions, not string scores.
        # A taxon never becomes an EcoSKOS term, so for a taxon only a local
        # name collision is worth showing: loose look-alikes used to bury the
        # NCBITaxon record under twenty-odd unrelated drafts.
        floor = TAXON_LOCAL_FLOOR if concept["kind"] == "taxon" else LOCAL_FLOOR
        for query in queries:
            local = sorted(
                self.local.values(),
                key=lambda t: rank(query, t["label"], t["synonyms"]),
                reverse=True,
            )
            for term in local[:12]:
                if rank(query, term["label"], term["synonyms"]) >= floor:
                    found[term["id"]] = term
        for term in list(found.values()):
            for successor in (term.get("mapped_to"), term.get("replaced_by")):
                if successor and successor not in found:
                    try:
                        found[successor] = self.verify(successor)
                    except LookupError as exc:
                        errors.append(str(exc))
        for query in queries:
            for ontology in ROUTES[concept["kind"]]:
                searched.append(
                    {"provider": "ols", "ontology": ontology, "query": query}
                )
                try:
                    self.ols_candidates(query, ontology, found, errors)
                except LookupError as exc:
                    errors.append(str(exc))
        # A fuzzy genus-level hit on the parent_query is not the taxon. Bridge
        # whenever nothing matches the organism's OWN names closely, which is
        # the "Ruby-crowned Kinglet" case: NCBITaxon has no vernacular label, so
        # the only NCBITaxon hits were unrelated species containing "bird". A
        # failed NCBITaxon search is not evidence that the name is vernacular:
        # bridging through it sends Wikidata the untranslated name and can pull
        # in the wrong organism entirely ("Alder Flycatcher" -> Alnus glutinosa),
        # so a lookup failure stops the detour the way it stops a new term.
        if (
            concept["kind"] == "taxon"
            and not errors
            and not any(
                curie.startswith("NCBITaxon:")
                and max(
                    rank(n, term.get("label", ""), term.get("synonyms", ()))
                    for n in names
                )
                >= TAXON_IDENTITY_FLOOR
                for curie, term in found.items()
            )
        ):
            bridge = self.ncbi_from_wikidata(names)
            found.update(bridge["candidates"])
            warnings.extend(bridge["errors"])
            searched.extend(bridge["searched"])
            # The P685 identifier is authoritative. Searching NCBITaxon for the
            # scientific names as well only adds congeners, so it is the backup
            # for a Wikidata item that carries no NCBI Taxonomy ID.
            for name in ([] if bridge["candidates"] else bridge["names"]):
                for query in taxon_queries([name]):
                    searched.append(
                        {
                            "provider": "ols",
                            "ontology": "ncbitaxon",
                            "query": query,
                            "via": "wikidata P225",
                        }
                    )
                    try:
                        self.ols_candidates(
                            query,
                            "ncbitaxon",
                            found,
                            errors,
                            via="wikidata P225 " + name,
                            alias=name,
                        )
                    except LookupError as exc:
                        errors.append(str(exc))
        if concept["kind"] in ("intervention", "process", "other"):
            searched.append({"provider": "elmo", "queries": queries})
            try:
                for query in queries:
                    ranked = sorted(
                        self.elmo().values(),
                        key=lambda t: rank(query, t["label"], t["synonyms"]),
                        reverse=True,
                    )
                    for term in ranked[:12]:
                        if rank(query, term["label"], term["synonyms"]) >= LOCAL_FLOOR:
                            found[term["id"]] = term
            except LookupError as exc:
                errors.append(str(exc))
        for query in queries:
            searched.append({"provider": "wikidata", "query": query})
            try:
                url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
                    {
                        "action": "wbsearchentities",
                        "search": query,
                        "language": "en",
                        "format": "json",
                        "limit": WIKIDATA_LIMIT,
                    }
                )
                for hit in self.http.get(url).get("search", []):
                    curie = "wd:" + hit["id"]
                    if curie not in found:
                        found[curie] = self.verify(curie)
            except LookupError as exc:
                # A Wikidata hiccup is not an incomplete ontology search, and
                # must not block an otherwise ontology-grounded vocabulary gap.
                warnings.append(str(exc))
        return {
            "candidates": self.order(found.values(), queries),
            "errors": errors,
            "warnings": warnings,
            "searched": searched,
        }

    def order(self, candidates, queries):
        """Rank candidates by source tier, then by name similarity.

        The model reads this list in order. It used to be insertion-ordered,
        which led with up to thirty-six unrelated local drafts and left the
        NCBITaxon record around position twenty-two, with Wikidata mixed in
        among the ontologies. Ontology records now lead, Wikidata trails, and
        each tier is capped so the real record stays visible. A record reached
        through the Wikidata taxon bridge is an ontology record and is tiered
        as one.

        Wikidata trails unconditionally: it is the fallback for concepts no
        ontology covers, and an exactly-named Wikidata item leading the list is
        how it came to be over-chosen. Among EcoSKOS and ontology records,
        which are both legitimate first choices, tier wins only within a band
        of comparable name similarity. Tier alone buried a 0.76 ontology match
        for "species richness" under five EcoSKOS drafts scoring 0.34 to 0.47,
        the same flooding that hid the NCBITaxon records; banding keeps an
        exact EcoSKOS match ahead of an exact ontology match while stopping a
        weak one from leading anything.
        """
        scored = []
        for term in candidates:
            tier = (
                TIERS["ols"]
                if term.get("via")
                else TIERS.get(term.get("provider"), TIERS["ols"])
            )
            against = list(queries) + ([term["alias"]] if term.get("alias") else [])
            score = max(
                rank(query, term.get("label", ""), term.get("synonyms", ()))
                for query in against
            )
            # An asserted cross-reference (Wikidata P685 -> NCBI Taxonomy ID)
            # identifies the organism outright, so it is banded with the exact
            # matches however the paper happened to name the species.
            band = (
                0
                if term.get("identifier_match")
                else sum(1 for edge in SIMILARITY_BANDS if score < edge)
            )
            fallback = 1 if tier == TIERS["wikidata"] else 0
            scored.append(
                (
                    fallback,
                    band,
                    tier,
                    -score,
                    term.get("id", ""),
                    {**term, "source_tier": tier, "name_similarity": round(score, 3)},
                )
            )
        scored.sort(key=lambda row: row[:5])
        kept, counts = [], {}
        for row in scored:
            term = row[-1]
            tier = term["source_tier"]
            counts[tier] = counts.get(tier, 0) + 1
            if counts[tier] <= TIER_CAPS.get(tier, CANDIDATE_CAP):
                kept.append(term)
        return kept
