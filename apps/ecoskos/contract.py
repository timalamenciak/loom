"""The `loom.json` contract an ecoskos release publishes (see AGENTS.md).

Framework-free: `parse` takes the file's bytes and returns the release as
plain data, or raises `ContractError` listing every problem found, each
naming the concept it is about. Nothing is coerced or dropped: a field this
module does not know is an error, so a newer ecoskos format is refused
rather than imported with data silently missing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

PREFIX = "ecoskos"
NAMESPACE = "https://w3id.org/ecoskos/ECOSKOS_"
CURIE = re.compile(r"^ecoskos:(\d{7})$")
VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
IRI = re.compile(r"^https?://\S+$")

STATUSES = ("proposed", "submitted", "accepted", "deprecated", "rejected")
TOP_FIELDS = ("scheme", "version", "generated", "concepts")
CONCEPT_FIELDS = (
    "id",
    "iri",
    "label",
    "alt_labels",
    "definition",
    "scope_note",
    "status",
    "deprecated",
    "replaced_by",
    "broader",
    "exact_match",
    "close_match",
    "broad_match",
    "target_ontology",
    "linked_issues",
    "created",
    "modified",
    "source",
)
IRI_LISTS = ("broader", "exact_match", "close_match", "broad_match")
# Problems listed in the error before it is cut short.
MAX_PROBLEMS = 50


class ContractError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        shown = problems[:MAX_PROBLEMS]
        more = len(problems) - len(shown)
        super().__init__(
            "loom.json does not meet the ecoskos contract:\n  - "
            + "\n  - ".join(shown)
            + (f"\n  ... and {more} more" if more else "")
        )


@dataclass(frozen=True)
class Release:
    scheme: str
    version: str
    generated: datetime
    concepts: list[dict[str, Any]]


def expand(curie: str) -> str:
    """`ecoskos:0000003` as `https://w3id.org/ecoskos/ECOSKOS_0000003`."""
    found = CURIE.match(curie)
    if not found:
        raise ValueError(f"not an ecoskos CURIE: {curie!r}")
    return NAMESPACE + found.group(1)


def is_ecoskos(iri: str) -> bool:
    return iri.startswith(NAMESPACE)


def version_key(version: str) -> tuple[int, int, int]:
    found = VERSION.match(version)
    if not found:
        raise ValueError(f"not a MAJOR.MINOR.PATCH version: {version!r}")
    major, minor, patch = found.groups()
    return int(major), int(minor), int(patch)


def _datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("has no time zone")
    return parsed


def parse(raw: bytes) -> Release:
    """The release in `raw`, checked against the contract."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError([f"not UTF-8 JSON: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ContractError(["the top level is not a JSON object"])
    problems: list[str] = []
    missing = [name for name in TOP_FIELDS if name not in data]
    unknown = sorted(set(data) - set(TOP_FIELDS))
    if missing:
        problems.append(f"missing top-level field(s): {', '.join(missing)}")
    if unknown:
        problems.append(f"unknown top-level field(s): {', '.join(unknown)}")
    scheme, version = data.get("scheme"), data.get("version")
    if "scheme" in data and not (isinstance(scheme, str) and IRI.match(scheme)):
        problems.append(f"scheme is not an IRI: {scheme!r}")
    if "version" in data and not (isinstance(version, str) and VERSION.match(version)):
        problems.append(f"version is not MAJOR.MINOR.PATCH: {version!r}")
    generated = None
    if "generated" in data:
        try:
            generated = _datetime(data["generated"])
        except (TypeError, ValueError) as exc:
            problems.append(
                f"generated is not an ISO datetime with a time zone "
                f"({data['generated']!r}): {exc}"
            )
    concepts = data.get("concepts")
    if "concepts" in data and not isinstance(concepts, list):
        problems.append("concepts is not a list")
        concepts = None
    checked: list[dict[str, Any]] = []
    for position, concept in enumerate(concepts or []):
        result = _concept(concept, position, problems)
        if result is not None:
            checked.append(result)
    _whole(checked, problems)
    if problems:
        raise ContractError(problems)
    assert generated is not None and isinstance(scheme, str)
    assert isinstance(version, str)
    return Release(scheme, version, generated, checked)


def _concept(concept: Any, position: int, problems: list[str]) -> dict[str, Any] | None:
    if not isinstance(concept, dict):
        problems.append(f"concepts[{position}] is not an object")
        return None
    where = f"concepts[{position}] ({concept.get('id', 'no id')})"
    found: list[str] = []
    missing = [name for name in CONCEPT_FIELDS if name not in concept]
    unknown = sorted(set(concept) - set(CONCEPT_FIELDS))
    if missing:
        found.append(f"missing field(s): {', '.join(missing)}")
    if unknown:
        found.append(f"unknown field(s): {', '.join(unknown)}")

    def text(name: str, *, nullable: bool = False, blank: bool = False) -> None:
        value = concept.get(name)
        if name not in concept or (value is None and nullable):
            return
        if not isinstance(value, str) or (not blank and not value.strip()):
            found.append(f"{name} must be a non-empty string, not {value!r}")

    def strings(name: str, pattern: re.Pattern[str] | None = None) -> None:
        value = concept.get(name)
        if name not in concept:
            return
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            found.append(f"{name} must be a list of non-empty strings")
        elif pattern is not None:
            bad = [item for item in value if not pattern.match(item)]
            if bad:
                found.append(f"{name} holds non-IRI value(s): {', '.join(bad)}")

    def day(name: str, *, nullable: bool = False) -> None:
        value = concept.get(name)
        if name not in concept or (value is None and nullable):
            return
        try:
            if not isinstance(value, str):
                raise ValueError
            date.fromisoformat(value)
        except ValueError:
            found.append(f"{name} is not an ISO date: {value!r}")

    identifier, iri = concept.get("id"), concept.get("iri")
    if "id" in concept:
        if not (isinstance(identifier, str) and CURIE.match(identifier)):
            found.append(f"id is not ecoskos:NNNNNNN: {identifier!r}")
        elif iri != expand(identifier):
            found.append(f"iri {iri!r} is not the expansion of {identifier}")
    for name in ("label", "definition"):
        text(name)
    for name in ("scope_note", "target_ontology", "source"):
        text(name, nullable=True)
    strings("alt_labels")
    strings("linked_issues", IRI)
    for name in IRI_LISTS:
        strings(name, IRI)
    day("created")
    day("modified", nullable=True)
    status = concept.get("status")
    if "status" in concept and status not in STATUSES:
        found.append(f"status {status!r} is not one of {', '.join(STATUSES)}")
    if "deprecated" in concept and not isinstance(concept["deprecated"], bool):
        found.append("deprecated must be true or false")
    replaced_by = concept.get("replaced_by")
    if replaced_by is not None and not (
        isinstance(replaced_by, str) and IRI.match(replaced_by)
    ):
        found.append(f"replaced_by is not an IRI: {replaced_by!r}")
    elif not found:
        found += _lifecycle(concept)
    problems += [f"{where}: {problem}" for problem in found]
    return None if found else concept


def _lifecycle(concept: dict[str, Any]) -> list[str]:
    """What each status says about replaced_by and deprecated."""
    status, replaced_by = concept["status"], concept["replaced_by"]
    found = []
    if status == "accepted" and not replaced_by:
        found.append("an accepted concept needs replaced_by (the upstream IRI)")
    if status == "accepted" and replaced_by and is_ecoskos(replaced_by):
        found.append("an accepted concept is replaced by an upstream IRI, not ecoskos")
    if status == "deprecated" and not (replaced_by and is_ecoskos(replaced_by)):
        found.append("a deprecated concept is replaced by another ecoskos concept")
    if status == "deprecated" and not concept["deprecated"]:
        found.append("status is deprecated but deprecated is false")
    if status in ("proposed", "submitted", "rejected") and replaced_by:
        found.append(f"a {status} concept has no replaced_by")
    if status in ("proposed", "submitted") and concept["deprecated"]:
        found.append(f"a {status} concept is not deprecated")
    return found


def _whole(concepts: list[dict[str, Any]], problems: list[str]) -> None:
    """Uniqueness, and replacement chains that end."""
    seen: set[str] = set()
    for concept in concepts:
        if concept["iri"] in seen:
            problems.append(f"{concept['id']} appears more than once")
        seen.add(concept["iri"])
    by_iri = {concept["iri"]: concept for concept in concepts}
    for concept in concepts:
        try:
            resolve(concept["iri"], by_iri)
        except ValueError as exc:
            problems.append(f"{concept['id']}: {exc}")


def resolve(iri: str, by_iri: dict[str, dict[str, Any]]) -> list[str]:
    """The replacement chain from `iri` to its end, `iri` first.

    A chain ends at an upstream IRI or at an ecoskos concept that has no
    replacement. It may not loop or name an ecoskos concept the release lacks.
    """
    chain = [iri]
    while True:
        concept = by_iri.get(chain[-1])
        if concept is None:
            if is_ecoskos(chain[-1]):
                raise ValueError(
                    "replacement chain names a concept not in the release: "
                    + " -> ".join(chain)
                )
            return chain
        following = concept.get("replaced_by")
        if not following:
            return chain
        if following in chain:
            raise ValueError(
                "replacement chain loops: " + " -> ".join([*chain, following])
            )
        chain.append(following)
