"""TS4NFDI terminology lookups for ontologies served remotely.

An ``ontologies.yaml`` entry with ``backend: ols`` is searched through a
TS4NFDI member OLS4 API (TIB Terminology Service, EBI OLS4, …), which can
restrict results to one ontology and to a branch (``allChildrenOf``). An entry
with ``backend: gateway`` is searched through the federated TS4NFDI API
gateway, which reaches non-OLS sources (Skosmos, OntoPortal, …) but cannot
filter by ontology, so its hits are filtered here by IRI namespace.

Service URLs, timeouts and cache lifetime come from the ``terminology_service``
block of ``ontologies.yaml``. Results are cached in-process to absorb repeated
keystrokes, as in :mod:`apps.ontology.wikidata_search`.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError, URLError

from .wikidata_search import _USER_AGENT

BACKEND_LOCAL = "local"
BACKEND_OLS = "ols"
BACKEND_GATEWAY = "gateway"
REMOTE_BACKENDS = {BACKEND_OLS, BACKEND_GATEWAY}

OBO_PURL = "http://purl.obolibrary.org/obo/"

_cache: dict[tuple, tuple[float, object]] = {}
_cache_lock = threading.Lock()


class TerminologyUnavailable(Exception):
    """The terminology service could not be reached (not "no results")."""


class TerminologyNotFound(TerminologyUnavailable):
    """The service answered 404: it does not serve what was asked for."""


def service_config() -> dict:
    from .loaders import _load_config

    return _load_config().get("terminology_service") or {}


def is_remote(entry: dict | None) -> bool:
    return bool(entry) and entry.get("backend") in REMOTE_BACKENDS


def service_name(entry: dict) -> str:
    """Which configured service answers for *entry* (e.g. ``tib``, ``gateway``)."""
    if entry.get("backend") == BACKEND_GATEWAY:
        return "gateway"
    return entry.get("service") or service_config().get("default_ols") or ""


def iri_for(curie: str, entry: dict) -> str:
    """Expand *curie* to an IRI with the entry's ``iri_prefix`` (OBO PURL default)."""
    if "://" in curie:
        return curie
    _, _, local = curie.partition(":")
    base = entry.get("iri_prefix") or f"{OBO_PURL}{entry['prefix']}_"
    return f"{base}{local}"


def curie_for(iri: str, entry: dict, obo_id: str = "") -> str:
    """The CURIE Loom stores for *iri* in *entry*'s prefix."""
    if obo_id and obo_id.split(":", 1)[0].upper() == entry["prefix"].upper():
        return f"{entry['prefix']}:{obo_id.split(':', 1)[1]}"
    base = entry.get("iri_prefix") or f"{OBO_PURL}{entry['prefix']}_"
    if iri.startswith(base):
        return f"{entry['prefix']}:{iri[len(base):]}"
    return iri


# ── Public API ────────────────────────────────────────────────────────────────


def search(query: str, entry: dict, limit: int = 20) -> list[dict]:
    """Return up to *limit* normalized terms from *entry*'s remote source.

    Each result is ``{curie, prefix, label, definition, synonyms, iri,
    source: "ts4nfdi", service}``. Raises :class:`TerminologyUnavailable` when
    the service cannot be reached.
    """
    if entry.get("backend") == BACKEND_GATEWAY:
        return _cached(
            ("search", entry["name"], query.lower(), limit),
            _gateway_search,
            query,
            entry,
            limit,
        )
    return _cached(
        ("search", entry["name"], query.lower(), limit),
        _ols_search,
        query,
        entry,
        limit,
    )


def lookup(curie: str, entry: dict, label: str = "") -> dict | None:
    """Authoritatively resolve one CURIE (or IRI) in *entry*'s remote source.

    The gateway cannot search by IRI, so for ``backend: gateway`` the term is
    found by *label* and matched on IRI; without a label it cannot be checked
    and :class:`TerminologyUnavailable` is raised ("unverifiable", not
    "missing").
    """
    iri = iri_for(curie, entry)
    if entry.get("backend") == BACKEND_GATEWAY:
        if not label:
            raise TerminologyUnavailable("The TS4NFDI gateway cannot look up by IRI")
        hits = _cached(
            ("lookup", entry["name"], iri, label), _gateway_search, label, entry, 50
        )
    else:
        hits = _cached(("lookup", entry["name"], iri), _ols_lookup, iri, entry)
    return next((hit for hit in hits if hit["iri"] == iri), None)


def ontology_version(entry: dict) -> str:
    """The ontology version the remote service currently serves for *entry*."""
    if entry.get("backend") != BACKEND_OLS:
        return "unversioned"
    config = describe(entry)
    return config.get("version") or config.get("versionIri") or "unversioned"


def describe(entry: dict) -> dict:
    """The OLS ``config`` record for an ``ols`` entry (title, preferredPrefix,
    version, …). Raises :class:`TerminologyNotFound` when the service does
    not serve that ontology id."""
    return _cached(("describe", entry["name"], service_name(entry)), _ols_config, entry)


# ── Internals ─────────────────────────────────────────────────────────────────


def _cached(key: tuple, fn, *args):
    ttl = int(service_config().get("cache_seconds", 60))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
    value = fn(*args)
    with _cache_lock:
        now = time.monotonic()
        for stale in [k for k, (ts, _) in _cache.items() if now - ts >= ttl]:
            del _cache[stale]
        _cache[key] = (now, value)
    return value


def _get_json(url: str):
    timeout = float(service_config().get("timeout_seconds", 5))
    req = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except HTTPError as exc:
        if exc.code == 404:
            raise TerminologyNotFound(url) from exc
        raise TerminologyUnavailable(str(exc)) from exc
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        raise TerminologyUnavailable(str(exc)) from exc


def _ols_base(entry: dict) -> str:
    apis = service_config().get("ols_apis") or {}
    name = service_name(entry)
    if name not in apis:
        raise TerminologyUnavailable(f"No OLS API configured for service {name!r}")
    return apis[name].rstrip("/")


_OLS_FIELDS = "iri,obo_id,label,description,synonym,is_obsolete"


def _ols_term(doc: dict, entry: dict) -> dict:
    descriptions = doc.get("description") or []
    return {
        "curie": curie_for(doc.get("iri", ""), entry, doc.get("obo_id") or ""),
        "prefix": entry["prefix"],
        "label": doc.get("label") or "",
        "definition": descriptions[0] if descriptions else "",
        "synonyms": list(doc.get("synonym") or []),
        "iri": doc.get("iri", ""),
        "source": "ts4nfdi",
        "service": service_name(entry),
    }


def _ols_search(query: str, entry: dict, limit: int) -> list[dict]:
    params = {
        "q": query,
        "ontology": entry.get("ols_id") or entry["name"],
        "rows": limit,
        "fieldList": _OLS_FIELDS,
        "obsoletes": "false",
    }
    roots = entry.get("root_terms") or []
    if roots:
        params["allChildrenOf"] = ",".join(iri_for(root, entry) for root in roots)
    data = _get_json(f"{_ols_base(entry)}/select?{urllib.parse.urlencode(params)}")
    docs = (data.get("response") or {}).get("docs") or []
    return [_ols_term(doc, entry) for doc in docs if not doc.get("is_obsolete")]


def _ols_lookup(iri: str, entry: dict) -> list[dict]:
    params = {
        "q": iri,
        "ontology": entry.get("ols_id") or entry["name"],
        "queryFields": "iri",
        "exact": "true",
        "rows": 1,
        "fieldList": _OLS_FIELDS,
    }
    data = _get_json(f"{_ols_base(entry)}/search?{urllib.parse.urlencode(params)}")
    docs = (data.get("response") or {}).get("docs") or []
    return [_ols_term(doc, entry) for doc in docs]


def discover(prefix: str, namespace: str = "") -> dict | None:
    """Find an OLS ontology serving schema *prefix*, trying the default service
    first. An ontology counts only when its ``preferredPrefix`` equals *prefix*
    (case-insensitively) or one of its ``baseUris`` is *namespace*, so a
    same-named but unrelated ontology id is not picked up. Returns
    ``{ols_id, service, version, title}`` or None (not found, or
    unreachable)."""
    config = service_config()
    default = config.get("default_ols") or ""
    services = sorted(config.get("ols_apis") or {}, key=lambda name: name != default)
    ols_id = prefix.lower()
    for service in services:
        entry = {"name": ols_id, "prefix": prefix, "ols_id": ols_id, "service": service}
        try:
            found = describe(entry)
        except TerminologyUnavailable:
            continue
        preferred = (found.get("preferredPrefix") or "").lower()
        if preferred == ols_id or (
            namespace and namespace in found.get("baseUris", [])
        ):
            return {
                "ols_id": ols_id,
                "service": service,
                "version": found.get("version") or found.get("versionIri") or "",
                "title": found.get("title") or "",
            }
    return None


def service_reachable(entry: dict) -> bool:
    """Whether *entry*'s OLS service answers at all. TIB answers HTTP 500
    (not 404) for an ontology id it doesn't serve, so a failed
    :func:`describe` alone can't tell "not served" from "down"."""
    try:
        _get_json(f"{_ols_base(entry)}/ontologies?size=1")
    except TerminologyUnavailable:
        return False
    return True


def _ols_config(entry: dict) -> dict:
    ols_id = urllib.parse.quote(entry.get("ols_id") or entry["name"])
    data = _get_json(f"{_ols_base(entry)}/ontologies/{ols_id}")
    return data.get("config") or {}


def _gateway_search(query: str, entry: dict, limit: int) -> list[dict]:
    base = (service_config().get("gateway_url") or "").rstrip("/")
    if not base:
        raise TerminologyUnavailable("No TS4NFDI gateway_url configured")
    params = {"query": query, "database": entry["database"]}
    data = _get_json(f"{base}/search?{urllib.parse.urlencode(params)}")
    hits = data.get("collection", data) if isinstance(data, dict) else data
    namespace = entry.get("iri_prefix") or ""
    results = []
    for hit in hits or []:
        iri = hit.get("iri") or ""
        if hit.get("obsolete") or (namespace and not iri.startswith(namespace)):
            continue
        descriptions = hit.get("descriptions") or []
        results.append(
            {
                "curie": curie_for(iri, entry),
                "prefix": entry["prefix"],
                "label": hit.get("label") or "",
                "definition": descriptions[0] if descriptions else "",
                "synonyms": list(hit.get("synonyms") or []),
                "iri": iri,
                "source": "ts4nfdi",
                "service": "gateway",
            }
        )
        if len(results) >= limit:
            break
    return results
