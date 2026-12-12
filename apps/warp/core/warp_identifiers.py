"""WARP identifiers: prefixes, the local term register, targets, and the checker.

Every identifier in a WARP record sits in a slot, and the slot decides what it
may be: a node template variable (`template:<id>.<var>`) needs an OWL class
under the variable's allowed prefixes; a schema slot (`EcoStatement.place`,
`Quantity.unit`) takes the prefixes its `warp_allowed_prefixes` lists, as
individuals or concepts. `eligibility` applies those rules to one candidate,
and `check_identifiers` classifies every identifier in a fragment or a
StatementSet by the slot it sits in.

Shared by every workflow; the interstitial grounding stage
(apps/interstitial/engine/warp_grounding.py) and the term lookup
(`warp_terms`) build on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

from apps.warp.core.vocab_sources import normalize

CHECKER_VERSION = "warp-identifiers/1"
CURIE = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]*):(\S+)$")
HANDLE = re.compile(
    r"^((?:f[0-9]+/)?@[A-Za-z0-9_.-]+|node:h[0-9A-Za-z_-]+|site:h[0-9A-Za-z_-]+|"
    r"strategy:h[0-9A-Za-z_-]+|agent:h[0-9A-Za-z_-]+|doc:h[0-9A-Za-z_-]+)$"
)
# Prefixes that name WARP's own records, never ontology terms.
RECORD_PREFIXES = frozenset(
    {
        "warp",
        "stmt",
        "prop",
        "doc",
        "org",
        "person",
        "site",
        "proj",
        "comp",
        "crit",
        "wdoc",
        "worg",
        "wperson",
        "wsite",
        "wcomp",
        "node",
        "causal_mosaic",
        "orcid",
        "doi",
    }
)
LOCAL_PREFIXES = {
    "term": "class",
    "concept": "concept",
    "place": "concept",
    "wplace": "concept",
}


# --- prefixes and identifiers ----------------------------------------------------


class PrefixMap:
    """Every prefix the schema (with imports) and the templates declare."""

    def __init__(self, schema: Any) -> None:
        self.map: dict[str, str] = {}
        schema.sv.imports_closure()
        for view in schema.sv.schema_map.values():
            for prefix, declaration in (view.prefixes or {}).items():
                self.map.setdefault(prefix, declaration.prefix_reference)
        for prefix, declaration in (schema.sv.schema.prefixes or {}).items():
            self.map[prefix] = declaration.prefix_reference
        raw = (
            yaml.safe_load(schema.snapshot.templates_path.read_text(encoding="utf-8"))
            or {}
        )
        for entry in raw.get("prefixes") or []:
            self.map.setdefault(entry["prefix"], entry["expansion"])

    def compact(self, value: str) -> str:
        """An IRI as its CURIE under a declared prefix; a CURIE as itself."""
        if not isinstance(value, str) or "://" not in value:
            return value
        best = None
        for prefix, base in self.map.items():
            if value.startswith(base) and (
                best is None or len(base) > len(self.map[best])
            ):
                best = prefix
        return f"{best}:{value[len(self.map[best]):]}" if best else value

    def prefix(self, value: str) -> str | None:
        found = CURIE.match(self.compact(value) or "")
        return found.group(1) if found else None


@dataclass
class Register:
    """WARP's local term register (vocab/local/*.yaml) in the snapshot."""

    terms: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, snapshot: Any) -> "Register":
        terms = {}
        for path in sorted((snapshot.root / "vocab" / "local").glob("*.yaml")):
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            scheme = raw.get("scheme") or {}
            for term in raw.get("terms") or []:
                identifier = f"{scheme.get('prefix')}:{term['id']}"
                terms[identifier] = {
                    "id": identifier,
                    "label": term.get("label", ""),
                    "definition": " ".join(str(term.get("definition", "")).split()),
                    "kind": scheme.get("kind", "concept"),
                    "scheme": scheme.get("id"),
                    "provider": "warp-register",
                    "status": (term.get("upstream") or {}).get("status"),
                    "replaced_by": (term.get("upstream") or {}).get("replaced_by"),
                    "synonyms": [],
                    "obsolete": (term.get("upstream") or {}).get("status")
                    == "accepted",
                }
        return cls(terms)

    def search(self, labels: list[str]) -> list[dict[str, Any]]:
        wanted = {normalize(label) for label in labels if label}
        return [
            dict(term)
            for term in self.terms.values()
            if normalize(term["label"]) in wanted
            or any(w and w in normalize(term["label"]) for w in wanted)
        ]


@dataclass(frozen=True)
class Target:
    """Where a grounded value will go, and what it must therefore be."""

    path: str  # template:<id>.<var> or <Class>.<slot>
    allowed_prefixes: tuple[str, ...]
    needs: str  # class | individual
    range: str | None = None
    allows_text: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "allowed_prefixes": list(self.allowed_prefixes),
            "needs": self.needs,
            "range": self.range,
            "allows_text": self.allows_text,
        }


def template_target(schema: Any, template_id: str, var: str) -> Target:
    template = schema.templates[template_id]
    spec = next(v for v in template.get("vars") or [] if v["name"] == var)
    return Target(
        f"template:{template_id}.{var}",
        tuple(spec.get("allowed_prefixes") or ()),
        "class",
        spec.get("range"),
    )


def slot_target(schema: Any, class_name: str, slot_name: str) -> Target:
    view = schema.slot(class_name, slot_name)
    prefixes = view.allowed_prefixes
    return Target(
        f"{class_name}.{slot_name}",
        prefixes,
        "individual",
        view.range,
        allows_text="string" in view.ranges,
    )


def node_templates(schema: Any) -> dict[str, dict[str, Any]]:
    """Templates a node definition may use: class expressions, not composite
    strategies or particular sites, which have their own structures."""
    return {
        key: t
        for key, t in schema.templates.items()
        if t.get("kind", "class_expression") == "class_expression"
    }


# --- eligibility and the decision guard -----------------------------------------------


def eligibility(
    target: Target, candidate: dict[str, Any], prefixes: PrefixMap
) -> list[str]:
    """Why a retrieved record cannot fill this target (empty when it can)."""
    problems = []
    identifier = prefixes.compact(candidate.get("id") or candidate.get("iri") or "")
    prefix = prefixes.prefix(identifier)
    if candidate.get("obsolete") or candidate.get("status") in (
        "deprecated",
        "accepted",
    ):
        problems.append(
            "obsolete or deprecated"
            + (
                f"; replaced by {candidate['replaced_by']}"
                if candidate.get("replaced_by")
                else ""
            )
        )
    if not prefix or prefix not in target.allowed_prefixes:
        problems.append(
            f"prefix {prefix or '?'} not allowed for {target.path} "
            f"({' '.join(target.allowed_prefixes) or 'none'})"
        )
    if prefix in RECORD_PREFIXES:
        problems.append("a WARP record identifier, not a term")
    if candidate.get("provider") == "warp-register":
        kind = candidate.get("kind")
        if target.needs == "class" and kind != "class":
            problems.append(
                "a SKOS concept cannot fill a template variable (one IRI, one kind)"
            )
        if target.needs == "individual" and kind == "class":
            problems.append("a local class cannot be a slot value")
    return problems


# --- identifier checking ------------------------------------------------------------------


@dataclass
class IdentifierProblem:
    path: str
    value: str
    category: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "path": self.path,
            "value": self.value,
            "category": self.category,
            "message": self.message,
        }


def check_identifiers(
    fragment: dict[str, Any],
    schema: Any,
    grounding: dict[str, Any] | None,
    register: Register | None = None,
    prefixes: PrefixMap | None = None,
    root_class: str = "StatementSet",
) -> list[IdentifierProblem]:
    """Every identifier in a fragment, checked as what its slot says it is.

    - reference slots (subject, object, reportedIn, justified_by, ...) hold
      record handles or WARP record IDs, never ontology terms;
    - CURIE slots and CURIE values in uriorcurie|string slots hold a term
      selected from a retrieved record, a registered local term, or a TODO:
      placeholder, under the slot's allowed prefixes;
    - template fillers hold the same, or a node handle where the variable
      accepts `node`;
    - enum and literal slots are LinkML's to check; their strings are not
      identifiers here, so a sentence that happens to contain a colon passes.
    """
    prefixes = prefixes or PrefixMap(schema)
    register = register or Register.load(schema.snapshot)
    selected = {
        prefixes.compact(term.get(key))
        for term in (grounding or {}).get("selected_terms") or []
        for key in ("id", "iri")
        if term.get(key)
    }
    problems: list[IdentifierProblem] = []

    def term_problem(path: str, value: str, allowed: tuple[str, ...]) -> None:
        compact = prefixes.compact(value)
        prefix = prefixes.prefix(compact)
        if prefix is None:
            problems.append(
                IdentifierProblem(
                    path, value, "not_an_identifier", "not a CURIE or IRI"
                )
            )
        elif prefix == "TODO":
            return  # "lookup not done yet": allowed in every term slot and filler (D20)
        elif prefix not in prefixes.map:
            problems.append(
                IdentifierProblem(
                    path,
                    value,
                    "undeclared_prefix",
                    f"prefix {prefix} is not declared by WARP",
                )
            )
        elif allowed and prefix not in allowed:
            problems.append(
                IdentifierProblem(
                    path,
                    value,
                    "prefix_not_allowed",
                    f"{prefix} is not one of {' '.join(allowed)}",
                )
            )
        elif prefix in RECORD_PREFIXES and not allowed:
            return  # a record reference in a CURIE slot (CAMO's mediator_node_ids, comparator_node_id)
        elif prefix in LOCAL_PREFIXES:
            if compact not in register.terms:
                problems.append(
                    IdentifierProblem(
                        path,
                        value,
                        "unregistered_local_term",
                        "not in WARP's local term register",
                    )
                )
        elif "TODO" in compact.split(":", 1)[1].upper():
            problems.append(
                IdentifierProblem(
                    path,
                    value,
                    "placeholder_under_real_prefix",
                    "placeholders go under TODO:, never a real prefix",
                )
            )
        elif compact not in selected:
            problems.append(
                IdentifierProblem(
                    path,
                    value,
                    "unverified_term",
                    "not selected from a retrieved record",
                )
            )

    derived_lists = (
        {v.name for v in schema.slots(root_class) if v.role == "derived"}
        if schema.is_class(root_class)
        else set()
    )
    for path, owner, view, value in schema.walk(fragment, root_class):
        if (
            view is None
            or view.role == "derived"
            or path.split("[", 1)[0] in derived_lists
        ):
            continue  # derived records are WARP's output, checked by WARP's own scripts
        values = value if isinstance(value, list) else [value]
        base = path
        for index, item in enumerate(values):
            if not isinstance(item, str):
                continue
            path = f"{base}[{index}]" if isinstance(value, list) else base
            if owner == "TemplateFiller" and view.name == "value":
                definition_path = path.rsplit(".fillers", 1)[0]
                allowed = _filler_prefixes(schema, fragment, definition_path, path)
                if HANDLE.match(item) or (
                    item.startswith("node:") and "node" in allowed
                ):
                    continue
                term_problem(path, item, allowed)
            elif view.kind == "reference":
                # any_of a class and an enum (a cost's object is a node or a
                # CostCategoryEnum value): an enum value is not a reference.
                if any(
                    schema.is_enum(r) and item in schema.enum_values(r)
                    for r in view.ranges
                ):
                    continue
                if not (HANDLE.match(item) or prefixes.prefix(item) in RECORD_PREFIXES):
                    problems.append(
                        IdentifierProblem(
                            path,
                            item,
                            "reference_not_a_record",
                            f"{view.name} refers to a {view.reference_target}; "
                            "use a handle, not an ontology term",
                        )
                    )
            elif view.identifier:
                continue  # a record's own id: assembly's to mint and check
            elif view.kind == "curie":
                term_problem(path, item, view.allowed_prefixes)
            elif (
                view.kind == "literal"
                and set(view.ranges) & {"uriorcurie", "uri"}
                and (CURIE.match(item) and " " not in item)
            ):
                term_problem(path, item, view.allowed_prefixes)
    return problems


def _filler_prefixes(
    schema: Any, fragment: dict[str, Any], definition_path: str, path: str
) -> tuple[str, ...]:
    """The allowed prefixes of the variable a filler fills."""
    definition = _resolve(fragment, definition_path)
    filler = _resolve(fragment, path.rsplit(".", 1)[0])
    template = schema.templates.get((definition or {}).get("template"))
    if not template or not isinstance(filler, dict):
        return ()
    for var in template.get("vars") or []:
        if var["name"] == filler.get("var"):
            return tuple(var.get("allowed_prefixes") or ())
    return ()


def _resolve(data: Any, path: str) -> Any:
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if part.startswith("["):
            index = int(part[1:-1])
            data = data[index] if isinstance(data, list) and index < len(data) else None
        else:
            data = data.get(part) if isinstance(data, dict) else None
    return data
