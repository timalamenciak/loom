"""Ontology term search service.

Search strategy (in order):
1. Exact CURIE match (e.g. "ENVO:00001001").
2. Trigram similarity on label (if pg_trgm extension is available).
3. Case-insensitive substring match on label + synonym_labels.
"""

from __future__ import annotations

from django.db.models import Q

from .models import OntologySnapshot, OntologyTerm


def get_active_snapshot() -> OntologySnapshot | None:
    return OntologySnapshot.get_active()


def search_terms(
    query: str,
    prefixes: list[str] | None = None,
    snapshot: OntologySnapshot | None = None,
    limit: int = 20,
) -> list[OntologyTerm]:
    """Return up to *limit* OntologyTerm objects matching *query*.

    Args:
        query: Free text or CURIE string.
        prefixes: Optional list of ontology prefixes to restrict results
                  (e.g. ["ELMO", "ENVO"]).
        snapshot: Which snapshot to search; defaults to the active one.
        limit: Maximum results.
    """
    if not query:
        return []

    if snapshot is None:
        snapshot = get_active_snapshot()
    if snapshot is None:
        return []

    qs = OntologyTerm.objects.filter(
        Q(snapshot=snapshot) | Q(release__snapshots=snapshot),
        obsolete=False,
    ).distinct()
    if prefixes:
        qs = qs.filter(prefix__in=prefixes)

    # 1. Exact CURIE lookup
    if ":" in query:
        exact = qs.filter(curie__iexact=query).first()
        if exact:
            return [exact]

    # 2. Trigram similarity (optional; requires pg_trgm extension + GIN index)
    # Searches both label and synonym_labels so e.g. PATO synonyms surface.
    try:
        from django.contrib.postgres.search import TrigramSimilarity
        from django.db import transaction
        from django.db.models.functions import Greatest

        sid = transaction.savepoint()
        try:
            results = list(
                qs.annotate(
                    sim=TrigramSimilarity("label", query),
                    syn_sim=TrigramSimilarity("synonym_labels", query),
                )
                .annotate(best_sim=Greatest("sim", "syn_sim"))
                .filter(
                    Q(label__trigram_similar=query)
                    | Q(synonym_labels__trigram_similar=query)
                )
                .order_by("-best_sim")[:limit]
            )
            transaction.savepoint_commit(sid)
            if results:
                return results
        except Exception:
            transaction.savepoint_rollback(sid)
    except Exception:
        pass

    # 3. icontains fallback (label + synonym_labels)
    return list(
        qs.filter(
            Q(label__icontains=query) | Q(synonym_labels__icontains=query)
        ).order_by("label")[:limit]
    )


def term_by_curie(
    curie: str, snapshot: OntologySnapshot | None = None
) -> OntologyTerm | None:
    if snapshot is None:
        snapshot = get_active_snapshot()
    if snapshot is None:
        return None
    return (
        OntologyTerm.objects.filter(
            Q(snapshot=snapshot) | Q(release__snapshots=snapshot),
            curie__iexact=curie,
        )
        .distinct()
        .first()
    )


def terms_by_curies(
    curies: list[str], snapshot: OntologySnapshot | None = None
) -> list[OntologyTerm]:
    """Resolve saved CURIEs to labels within one pinned snapshot."""

    values = [value.strip() for value in curies if value and value.strip()]
    if not values:
        return []
    if snapshot is None:
        snapshot = get_active_snapshot()
    if snapshot is None:
        return []
    terms = list(
        OntologyTerm.objects.filter(
            Q(snapshot=snapshot) | Q(release__snapshots=snapshot),
            curie__in=values,
            obsolete=False,
        ).distinct()
    )
    positions = {curie: index for index, curie in enumerate(values)}
    return sorted(terms, key=lambda term: positions.get(term.curie, len(values)))


def term_json(term: OntologyTerm) -> dict:
    """The autocomplete result shape for a locally indexed term."""
    return {
        "curie": term.curie,
        "prefix": term.prefix,
        "label": term.label,
        "definition": (term.definition or "")[:200],
        "synonyms": (term.synonyms or [])[:4],
    }


def search_sources(
    query: str,
    prefixes: list[str] | None = None,
    snapshot: OntologySnapshot | None = None,
    limit: int = 20,
) -> tuple[list[dict], bool]:
    """Search local and remote (TS4NFDI) sources for *prefixes*.

    Prefixes whose ``ontologies.yaml`` entry has a remote backend are searched
    through :mod:`apps.ontology.terminology`; the rest through the local index
    (:func:`search_terms`). Local results come first; duplicates by CURIE are
    dropped. Returns ``(results, remote_unavailable)`` — a remote failure
    never raises, so annotation never blocks on the network.
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import terminology
    from .loaders import entries_by_prefix

    by_prefix = entries_by_prefix()
    remote_entries = []
    local_prefixes = []
    for prefix in prefixes or []:
        entry = by_prefix.get(prefix.upper())
        if terminology.is_remote(entry):
            remote_entries.append(entry)
        else:
            local_prefixes.append(prefix)

    results: list[dict] = []
    if local_prefixes or not prefixes:
        terms = search_terms(
            query, prefixes=local_prefixes or None, snapshot=snapshot, limit=limit
        )
        results = [term_json(term) for term in terms]

    unavailable = False
    if remote_entries:

        def _one(entry):
            try:
                return terminology.search(query, entry, limit=limit), False
            except terminology.TerminologyUnavailable:
                return [], True

        with ThreadPoolExecutor(max_workers=min(len(remote_entries), 4)) as pool:
            outcomes = list(pool.map(_one, remote_entries))
        seen = {r["curie"] for r in results}
        for hits, failed in outcomes:
            unavailable = unavailable or failed
            for hit in hits:
                if hit["curie"] not in seen:
                    seen.add(hit["curie"])
                    results.append(
                        {
                            **hit,
                            "definition": hit["definition"][:200],
                            "synonyms": hit["synonyms"][:4],
                        }
                    )
    return results, unavailable
