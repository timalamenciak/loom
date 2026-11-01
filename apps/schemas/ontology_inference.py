from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import yaml

from apps.ontology.loaders import ontology_entries

_MAPPING_KEYS = {
    "meaning",
    "exact_mappings",
    "close_mappings",
    "related_mappings",
    "broad_mappings",
    "narrow_mappings",
    "id_prefixes",
}
_ONTOLOGY_PREFIX_KEYS = {"loom_ontologies"}
_UI_CONFIG = Path(__file__).resolve().parents[2] / "config" / "loom_ui.yaml"


def _curie_prefix(value) -> str | None:
    if not isinstance(value, str) or ":" not in value:
        return None
    prefix = value.split(":", 1)[0]
    return prefix if prefix and "/" not in prefix else None


def _ontology_prefixes(value) -> list[str]:
    if isinstance(value, list):
        return [prefix for item in value for prefix in _ontology_prefixes(item)]
    if not isinstance(value, str):
        return []
    return [
        item.strip()
        for part in value.split(",")
        for item in part.split()
        if item.strip()
    ]


def _walk(value, evidence: dict[str, set[str]], spelling: dict[str, str] | None = None):
    spelling = {} if spelling is None else spelling
    if isinstance(value, dict):
        for key, child in value.items():
            found = []
            if key in _MAPPING_KEYS:
                values = child if isinstance(child, list) else [child]
                found = [p for p in map(_curie_prefix, values) if p]
            if key in _ONTOLOGY_PREFIX_KEYS:
                found = _ontology_prefixes(child)
            for prefix in found:
                evidence[prefix.lower()].add(key)
                spelling.setdefault(prefix.lower(), prefix)
            _walk(child, evidence, spelling)
    elif isinstance(value, list):
        for child in value:
            _walk(child, evidence, spelling)


def infer_ontologies(schema_version) -> dict:
    """Return matched registry entries and unresolved prefixes with evidence.

    Each unresolved item carries ``prefix`` (lowercased), ``schema_prefix``
    (as the schema spells it) and ``namespace`` (its declared IRI, or "")."""
    document = yaml.safe_load(schema_version.linkml_yaml) or {}
    registry = ontology_entries()
    aliases = {}
    for entry in registry:
        aliases[entry["name"].lower()] = entry
        aliases[entry["prefix"].lower()] = entry

    evidence: dict[str, set[str]] = defaultdict(set)
    declared_external = set()
    spelling: dict[str, str] = {}
    namespaces: dict[str, str] = {}
    for prefix, namespace in (document.get("prefixes") or {}).items():
        evidence[prefix.lower()].add("declared namespace")
        spelling[prefix.lower()] = prefix
        namespace_text = str(
            namespace.get("prefix_reference", "")
            if isinstance(namespace, dict)
            else namespace
        )
        namespaces[prefix.lower()] = namespace_text
        if "purl.obolibrary.org/obo" in namespace_text:
            declared_external.add(prefix.lower())
    _walk(document, evidence, spelling)

    try:
        ui = yaml.safe_load(_UI_CONFIG.read_text(encoding="utf-8")) or {}
        for routing in (ui.get("ontology_routing") or {}).values():
            if isinstance(routing, dict):
                prefixes = routing.get("prefixes") or []
            else:
                prefixes = routing or []
            for prefix in prefixes:
                evidence[str(prefix).lower()].add("UI ontology routing")
                spelling.setdefault(str(prefix).lower(), str(prefix))
    except FileNotFoundError:
        pass

    matched: dict[str, dict] = {}
    unresolved = []
    for alias, reasons in evidence.items():
        matched_entry = aliases.get(alias)
        if matched_entry:
            matched[matched_entry["name"]] = {
                **matched_entry,
                "reasons": sorted(
                    set(matched.get(matched_entry["name"], {}).get("reasons", []))
                    | reasons
                ),
            }
        elif reasons - {"declared namespace"} or alias in declared_external:
            unresolved.append(
                {
                    "prefix": alias,
                    "schema_prefix": spelling.get(alias, alias),
                    "namespace": namespaces.get(alias, ""),
                    "reasons": sorted(reasons),
                }
            )

    return {
        "matched": sorted(matched.values(), key=lambda item: item["name"]),
        "unresolved": sorted(unresolved, key=lambda item: item["prefix"]),
    }
