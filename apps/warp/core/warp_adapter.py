"""The one place the tool learns WARP's shape: a read-only view of a snapshot.

`WarpSchema` wraps LinkML's SchemaView over a verified snapshot
(warp_snapshot.py), so imports, is_a, mixins, slot_usage and any_of are
resolved by LinkML rather than by hand. Nothing here names a predicate group:
groups come from the registry annotations WARP puts on its statement classes
(`warp_group`, `warp_statements_slot`, ...), so a group added to a later
release is discovered without editing this file.

What the adapter decides, and records as `AUTHORING_POLICY`:

- **unused** slots: those WARP's own renderer config (`config/rosetta.yaml`)
  marks `unused`, read along is_a nearest class first. A value there is an
  error in WARP, so a model is never offered the slot.
- **derived** slots: the groups' propositions lists, synthesis assessments,
  and every slot whose description says DERIVED. Derivation fills them.
- **tool-filled** slots: identifiers, provenance, quotations and CAMO's own
  loom-filled node slots. Application code fills them from facts it holds.
- **handles**: references to records the model cannot know the final ID of
  (a derived proposition, the source document, another statement) are written
  as local handles and resolved at assembly (Step 7).

Everything that imports WARP's scripts runs in `warp_worker.py`, never here;
this module only reads files, so two snapshots can be open in one process.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Iterable

import yaml
from linkml_runtime.utils.schemaview import SchemaView

from apps.warp.core import hints, policy, warp_snapshot
from apps.warp.core.linkml_check import LinkmlChecker

ADAPTER_VERSION = "warp-adapter/1"
AUTHORING_POLICY = "warp-authoring/1"
DIGEST_VERSION = "warp-digest/1"

# The node slots CAMO (as WARP imports it) marks as filled by the tool.
LOOM_FILLED_ROLES = frozenset({"auto_generated", "calculated", "hidden"})
# The model writes these references as local handles; assembly resolves them.
HANDLE_HELP = {
    "proposition": "a statement handle such as @s2; assembly links it to the derived proposition",
    "document": "@source for the article being annotated; other documents by a handle the tool supplies",
    "statement": "a statement handle such as @s1 from this fragment",
    "node": "a node handle such as node:h1 defined in this fragment's nodes",
    "agent": "an agent handle the tool supplies; never invent a person or organization",
    "site": "a site handle defined in this fragment's site_definitions",
    "strategy": "a strategy handle defined in this fragment's strategy_definitions",
    "study": "a study handle defined in this fragment's studies",
}
DERIVED_MARK = re.compile(r"\bDERIVED\b|(?:^|\.\s+)Derived\b")
PLACEHOLDER = re.compile(r"\{([A-Za-z_]\w*)")
_LITERALS = {
    "string",
    "integer",
    "float",
    "double",
    "decimal",
    "boolean",
    "date",
    "datetime",
    "uri",
    "uriorcurie",
    "curie",
    "ncname",
    "time",
}


def _annotation(element: Any, key: str) -> Any:
    annotations = getattr(element, "annotations", None)
    if not annotations:
        return None
    try:
        value = annotations[key]
    except (KeyError, TypeError, AttributeError):
        value = getattr(annotations, key, None)
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get("value")
    return getattr(value, "value", value)


@dataclass(frozen=True)
class Group:
    name: str
    statement_class: str
    statements_slot: str
    propositions_slot: str
    proposition_class: str
    identity_extras: tuple[str, ...]
    identity_rule: str | None
    derived_by: str | None
    predicate_enum: str | None
    predicates: tuple[str, ...]
    # The statements are verdicts: the class requires the verdict slot, so the
    # judgement slots are the source's own claim, not an assessment to strip.
    verdict_required: bool = False

    @property
    def derivation_script(self) -> str:
        return self.derived_by or f"{policy.PROPOSITION_DERIVATION}.py"


@dataclass(frozen=True)
class Collection:
    """A StatementSet list of records that are not one group's statements."""

    name: str  # the StatementSet slot, e.g. "nodes"
    class_name: str  # its range
    key: str  # the record's identifier slot: "id", or "node" for a definition

    @property
    def node_keyed(self) -> bool:
        return self.key == "node"


@dataclass(frozen=True)
class Plan:
    """WARP's scripts, in order, and where the order came from."""

    scripts: tuple[str, ...]
    source: str  # "schema" (a StatementSet annotation) or "hints"


@dataclass
class SlotView:
    owner: str
    name: str
    range: str | None
    ranges: tuple[str, ...]
    required: bool
    multivalued: bool
    inlined: bool
    identifier: bool
    pattern: str | None
    kind: str  # class | reference | enum | curie | literal
    description: str
    allowed_prefixes: tuple[str, ...] = ()
    role: str = "authored"  # authored | unused | derived | tool_filled
    reference_target: str | None = (
        None  # proposition | document | statement | node | agent | ...
    )

    @property
    def authorable(self) -> bool:
        return self.role == "authored"

    @property
    def target(self) -> str:
        """The class a class or reference slot holds: its range, always set
        for those kinds (`_view` gives them a class range)."""
        if self.range is None:
            raise ValueError(f"{self.owner}.{self.name} has no class range")
        return self.range


@dataclass
class Problem:
    path: str
    message: str
    severity: str = "error"

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "message": self.message, "severity": self.severity}


@dataclass
class Inspection:
    """What a StatementSet holds, read through the schema (no derivation)."""

    groups: dict[str, dict[str, int]] = field(default_factory=dict)
    collections: dict[str, int] = field(default_factory=dict)
    unknown: list[Problem] = field(default_factory=list)
    unused: list[Problem] = field(default_factory=list)
    derived_present: list[str] = field(default_factory=list)
    valid: bool | None = None
    validation_messages: list[str] = field(default_factory=list)


class WarpSchema:
    """A snapshot's schema, templates and renderer config, read-only."""

    def __init__(self, snapshot: warp_snapshot.Snapshot) -> None:
        self.snapshot = snapshot
        self.sv = SchemaView(str(snapshot.schema_path))
        self._induced: dict[str, dict[str, Any]] = {}
        self._views: dict[tuple[str, str], SlotView] = {}
        self._checkers: dict[str, LinkmlChecker] = {}
        self._lock = threading.RLock()

    # --- identity -------------------------------------------------------------

    @property
    def version(self) -> str:
        return str(self.sv.schema.version)

    def provenance(self) -> dict[str, Any]:
        return {
            **self.snapshot.provenance(),
            "adapter": ADAPTER_VERSION,
            "authoring_policy": AUTHORING_POLICY,
        }

    # --- registry -------------------------------------------------------------

    @cached_property
    def groups(self) -> tuple[Group, ...]:
        found = []
        for name in sorted(self.sv.all_classes()):
            cls = self.sv.get_class(name)
            group = _annotation(cls, "warp_group")
            if not group:
                continue
            predicate = self.induced(name).get("predicate")
            enum = (
                predicate.range
                if predicate is not None and predicate.range in self.sv.all_enums()
                else None
            )
            extras = str(_annotation(cls, "warp_identity_extras") or "").split()
            found.append(
                Group(
                    name=str(group),
                    statement_class=name,
                    statements_slot=str(_annotation(cls, "warp_statements_slot")),
                    propositions_slot=str(_annotation(cls, "warp_propositions_slot")),
                    proposition_class=str(_annotation(cls, "warp_proposition_class")),
                    identity_extras=tuple(extras),
                    identity_rule=_annotation(cls, "warp_identity_rule"),
                    derived_by=_annotation(cls, "warp_derived_by"),
                    predicate_enum=enum,
                    predicates=(
                        tuple(self.sv.get_enum(enum).permissible_values) if enum else ()
                    ),
                    verdict_required=bool(
                        (verdict := self.induced(name).get(policy.VERDICT_SLOT))
                        is not None
                        and verdict.required
                    ),
                )
            )
        # The order the schema lists the StatementSet collections in.
        order = list(self.induced("StatementSet"))
        return tuple(
            sorted(
                found,
                key=lambda g: (
                    order.index(g.statements_slot)
                    if g.statements_slot in order
                    else len(order)
                ),
            )
        )

    def group(self, name: str) -> Group:
        for group in self.groups:
            if group.name == name:
                return group
        raise KeyError(
            f"No predicate group {name!r} in WARP {self.version}; "
            f"registered: {', '.join(g.name for g in self.groups)}"
        )

    def group_of_class(self, class_name: str) -> Group | None:
        for group in self.groups:
            if (
                group.statement_class == class_name
                or group.statement_class in self.sv.class_ancestors(class_name)
            ):
                return group
        return None

    # --- what the StatementSet holds besides statements ----------------------

    @cached_property
    def collections(self) -> tuple[Collection, ...]:
        """Every authored StatementSet list that is not a group's statements, in
        the schema's order: nodes, definitions, agents, documents and the
        supporting records a group brings (sites, criteria sets...)."""
        statement_slots = {g.statements_slot for g in self.groups}
        found = []
        for name in self.induced("StatementSet"):
            view = self.induced_slot("StatementSet", name)
            if (
                name in statement_slots
                or not view.authorable
                or view.kind != "class"
                or not view.multivalued
            ):
                continue
            key = next((s.name for s in self.slots(view.target) if s.identifier), "id")
            found.append(Collection(name, view.target, key))
        return tuple(found)

    def collection(self, name: str) -> Collection:
        for collection in self.collections:
            if collection.name == name:
                return collection
        raise KeyError(f"No StatementSet collection {name!r} in WARP {self.version}")

    @cached_property
    def supporting(self) -> tuple[Collection, ...]:
        """The collections an annotation writes beside its statements (not the
        nodes, definitions and documents grounding and the source supply)."""
        return tuple(
            c for c in self.collections if c.class_name not in policy.FRAME_SUPPLIED
        )

    @cached_property
    def link_slots(self) -> dict[str, str]:
        """{slot: "statement" | "proposition"}: a statement's links to another
        statement, written as that statement's handle; assembly resolves a
        proposition link to the statement's derived proposition."""
        links: dict[str, str] = {}
        for group in self.groups:
            for view in self.authoring_slots(group.statement_class):
                if view.kind == "reference" and view.reference_target in (
                    "statement",
                    "proposition",
                ):
                    links.setdefault(view.name, view.reference_target)
        return links

    # --- WARP's scripts, in order ----------------------------------------------

    def _plan(self, annotation: str, hint: str) -> Plan:
        declared = _annotation(self.sv.get_class("StatementSet"), annotation)
        if declared:
            scripts = hints.script_list(declared, f"StatementSet.{annotation}")
            source = "schema"
        else:
            loaded_hints = hints.load()
            scripts = hints.script_list(
                (loaded_hints.get("pipeline") or {}).get(hint),
                f"loom_hints.yaml pipeline.{hint}",
            )
            requires = loaded_hints.get("script_requires") or {}
            scripts = tuple(
                s for s in scripts if not requires.get(s) or self.is_class(requires[s])
            )
            source = "hints"
        if not scripts:
            raise hints.HintsError(
                f"WARP {self.version} declares no StatementSet.{annotation} and "
                f"loom_hints.yaml has no pipeline.{hint}"
            )
        missing = [
            s
            for s in scripts
            if not (self.snapshot.root / "scripts" / f"{s}.py").is_file()
        ]
        if missing:
            raise hints.HintsError(
                f"{annotation} ({source}) names scripts the snapshot lacks: "
                + ", ".join(missing)
            )
        return Plan(scripts, source)

    @cached_property
    def derivation_plan(self) -> Plan:
        """The derivation scripts, in order. Every group's script is in it and
        proposition derivation runs last, after the scripts that add records."""
        plan = self._plan("warp_derivation", "derivation")
        needed = {g.derivation_script.removesuffix(".py") for g in self.groups}
        absent = sorted(needed - set(plan.scripts))
        if absent:
            raise hints.HintsError(
                f"derivation ({plan.source}) leaves out {', '.join(absent)}, "
                "which a predicate group is derived by"
            )
        if plan.scripts[-1] != policy.PROPOSITION_DERIVATION:
            raise hints.HintsError(
                f"derivation ({plan.source}) must end with "
                f"{policy.PROPOSITION_DERIVATION}, not {plan.scripts[-1]}"
            )
        return plan

    def takes_names(self, script: str) -> bool:
        """Whether a derivation script accepts `--names` (a naming context)."""
        path = self.snapshot.root / "scripts" / f"{script}.py"
        return '"--names"' in path.read_text(encoding="utf-8")

    @cached_property
    def check_plan(self) -> tuple[tuple[str, str], ...]:
        """((layer, script), ...): WARP's own checks, in order, with the layer
        Loom reports each under (loom_hints.yaml check_layers; else group)."""
        layers = hints.load().get("check_layers") or {}
        return tuple(
            (str(layers.get(script, "group")), script)
            for script in self._plan("warp_checks", "checks").scripts
        )

    # --- classes and slots ----------------------------------------------------

    def induced(self, class_name: str) -> dict[str, Any]:
        with self._lock:
            if class_name not in self._induced:
                self._induced[class_name] = {
                    s.name: s for s in self.sv.class_induced_slots(class_name)
                }
            return self._induced[class_name]

    def is_class(self, name: str | None) -> bool:
        return bool(name) and name in self.sv.all_classes()

    def is_enum(self, name: str | None) -> bool:
        return bool(name) and name in self.sv.all_enums()

    def ancestors(self, class_name: str) -> list[str]:
        return list(self.sv.class_ancestors(class_name))  # self first, nearest first

    def slot(self, class_name: str, slot_name: str) -> SlotView | None:
        key = (class_name, slot_name)
        with self._lock:
            if key in self._views:
                return self._views[key]
            induced = self.induced(class_name).get(slot_name)
            if induced is None:
                return None
            view = self._view(class_name, induced)
            self._views[key] = view
            return view

    def induced_slot(self, class_name: str, slot_name: str) -> SlotView:
        """The view of a slot `induced` lists for the class, so it exists."""
        view = self.slot(class_name, slot_name)
        if view is None:
            raise KeyError(f"{class_name} has no slot {slot_name!r}")
        return view

    def slots(self, class_name: str) -> list[SlotView]:
        return [
            self.induced_slot(class_name, name) for name in self.induced(class_name)
        ]

    def _view(self, owner: str, slot: Any) -> SlotView:
        ranges = tuple(
            r
            for r in ([slot.range] if slot.range else [])
            + [alt.range for alt in (slot.any_of or []) if alt.range]
            if r
        )
        # SchemaView reports range string next to an any_of; the any_of is the truth.
        if slot.any_of:
            ranges = tuple(dict.fromkeys(alt.range for alt in slot.any_of if alt.range))
        class_ranges = [r for r in ranges if self.is_class(r)]
        primary = class_ranges[0] if class_ranges else (ranges[0] if ranges else None)
        inlined = bool(self.sv.is_inlined(slot)) if class_ranges else False
        if class_ranges:
            kind = "class" if inlined else "reference"
        elif any(self.is_enum(r) for r in ranges):
            kind = "enum"
        elif set(ranges) & {"uriorcurie", "uri", "curie"} and "string" not in ranges:
            kind = "curie"
        else:
            kind = "literal"
        prefixes = tuple(str(_annotation(slot, "warp_allowed_prefixes") or "").split())
        view = SlotView(
            owner=owner,
            name=slot.name,
            range=primary,
            ranges=ranges,
            required=bool(slot.required),
            multivalued=bool(slot.multivalued),
            inlined=inlined,
            identifier=bool(slot.identifier),
            pattern=slot.pattern,
            kind=kind,
            description=" ".join(str(slot.description or "").split()),
            allowed_prefixes=prefixes,
        )
        view.role = self._role(owner, slot, view)
        if kind == "reference" and primary is not None:  # a reference has a class range
            view.reference_target = self._reference_target(primary)
        return view

    def _role(self, owner: str, slot: Any, view: SlotView) -> str:
        if self.renderer_usage(owner).get(view.name) == "unused":
            return "unused"
        if owner == "StatementSet" and (
            view.name in {g.propositions_slot for g in self.groups}
            or view.name == "assessments"
        ):
            return "derived"
        if DERIVED_MARK.search(str(slot.description or "")):
            return "derived"
        if view.name in policy.TOOL_FILLED and owner != "TemplateFiller":
            return "tool_filled"
        role = _annotation(slot, "loom_role")
        if role in LOOM_FILLED_ROLES or bool(slot.deprecated):
            return "tool_filled"
        if view.name == "source_spans":
            return "tool_filled"
        return "authored"

    def reference_target(self, range_name: str) -> str:
        """What a reference to `range_name` points at, by the frame class it
        descends from (node, statement, document, agent, ...)."""
        return self._reference_target(range_name)

    def _reference_target(self, range_name: str) -> str:
        lineage = set(self.ancestors(range_name))
        for target, marker in (
            ("proposition", "EcoProposition"),
            ("statement", "EcoStatement"),
            ("document", "EcoDocument"),
            ("agent", "EcoAgent"),
            ("site", "SiteDefinition"),
            ("strategy", "StrategyDefinition"),
            ("node", "CausalNode"),
            ("criteria_set", "CriteriaSet"),
            ("study", "EcoStudy"),
            ("study_appraisal", "StudyAppraisal"),
            ("appraisal_scheme", "AppraisalScheme"),
        ):
            if marker in lineage or range_name == marker:
                return target
        return range_name

    # --- renderer config (unused slots) --------------------------------------

    @cached_property
    def rosetta(self) -> dict[str, Any]:
        return (
            yaml.safe_load(self.snapshot.rosetta_path.read_text(encoding="utf-8")) or {}
        )

    def _chain(self, class_name: str) -> list[dict[str, Any]]:
        classes = self.rosetta.get("classes") or {}
        lineage = (
            self.ancestors(class_name) if self.is_class(class_name) else [class_name]
        )
        return [classes[name] for name in lineage if name in classes]

    def _unused_union(self, class_name: str) -> set[str]:
        return {
            slot
            for entry in self._chain(class_name)
            for slot in entry.get("unused") or []
        }

    def _mentioned_union(self, class_name: str) -> set[str]:
        """Slots some entry in the chain renders, quotes, sets aside or claims.

        A nearer class can take up a slot an ancestor calls unused (EcoStatement
        renders the contributions SEPIO's InformationEntity entry leaves out), and
        the renderer then shows the value, so it is not unused for that class.
        """
        mentioned: set[str] = set()
        for entry in self._chain(class_name):
            mentioned |= set(entry.get("quoted") or []) | set(entry.get("claim") or [])
            mentioned |= set((entry.get("elsewhere") or {}).keys())
            for key in (
                "template",
                "sentence",
                "record",
                "clauses",
                "label",
                "variants",
                "frame",
            ):
                if entry.get(key):
                    mentioned |= set(PLACEHOLDER.findall(yaml.safe_dump(entry[key])))
        return mentioned

    @cached_property
    def renderer_reachable(self) -> frozenset[str]:
        """The classes WARP's renderer meets, by its own rule (render_statements
        `reachable`): the group statement classes and the config's roots, then
        the ranges of their inlined slots, except through unused slots. Its
        `--check` makes `unused` binding for exactly these classes."""
        roots = [g.statement_class for g in self.groups] + [
            c for c in self.rosetta.get("roots") or [] if self.is_class(c)
        ]
        seen: list[str] = []
        todo = list(roots)
        while todo:
            name = todo.pop()
            if name in seen or not self.is_class(name):
                continue
            seen.append(name)
            unused = self._unused_union(name)
            for slot in self.induced(name).values():
                if (
                    slot.name not in unused
                    and self.is_class(slot.range)
                    and self.sv.is_inlined(slot)
                ):
                    todo.append(slot.range)
        return frozenset(seen)

    def renderer_usage(self, class_name: str) -> dict[str, str]:
        """{slot: 'unused'} where config/rosetta.yaml makes a value an error.

        As WARP reads it: `unused` entries are unioned along is_a, and apply to
        the classes the renderer reaches. Elsewhere (a document, a
        proposition) the config is silent and the schema alone decides.
        """
        if class_name not in self.renderer_reachable:
            return {}
        unused = self._unused_union(class_name) - self._mentioned_union(class_name)
        return {slot: "unused" for slot in unused}

    # --- enums and rules ------------------------------------------------------

    def enum_values(self, enum_name: str) -> dict[str, dict[str, Any]]:
        enum = self.sv.get_enum(enum_name)
        out = {}
        for key, value in (enum.permissible_values or {}).items():
            out[key] = {
                "description": " ".join(str(value.description or "").split()),
                "meaning": value.meaning,
                "title": getattr(value, "title", None),
                "rosetta_template": _annotation(value, "rosetta_template"),
            }
        return out

    def rules(self, class_name: str) -> list[str]:
        texts = []
        for name in self.ancestors(class_name):
            for rule in self.sv.get_class(name).rules or []:
                text = " ".join(str(rule.description or "").split())
                if text and text not in texts:
                    texts.append(text)
        return texts

    def required_alternatives(
        self, class_name: str
    ) -> list[tuple[str, tuple[str, ...]]]:
        """A class's `any_of` / `exactly_one_of` over required slots, as
        (kind, slot names): "one of amount, effort or ratio is required"."""
        found = []
        for name in self.ancestors(class_name):
            cls = self.sv.get_class(name)
            for kind in ("any_of", "exactly_one_of"):
                slots = tuple(
                    slot
                    for expression in getattr(cls, kind) or []
                    for slot, condition in (expression.slot_conditions or {}).items()
                    if condition.required
                )
                if slots and (kind, slots) not in found:
                    found.append((kind, slots))
        return found

    def class_description(self, class_name: str) -> str:
        return " ".join(str(self.sv.get_class(class_name).description or "").split())

    # --- templates ------------------------------------------------------------

    @cached_property
    def templates(self) -> dict[str, dict[str, Any]]:
        raw = (
            yaml.safe_load(self.snapshot.templates_path.read_text(encoding="utf-8"))
            or {}
        )
        return {t["id"]: t for t in raw.get("templates") or []}

    @cached_property
    def template_terms(self) -> dict[str, dict[str, Any]]:
        raw = (
            yaml.safe_load(self.snapshot.templates_path.read_text(encoding="utf-8"))
            or {}
        )
        return {t["id"]: t for t in raw.get("terms") or []}

    # --- authoring view -------------------------------------------------------

    def authoring_slots(self, class_name: str) -> list[SlotView]:
        return [view for view in self.slots(class_name) if view.authorable]

    def reachable(self, roots: Iterable[str]) -> tuple[list[str], list[str]]:
        """Classes (inlined, authorable) and enums reachable from the roots."""
        todo, classes, enums = list(roots), [], []
        while todo:
            name = todo.pop(0)
            if name in classes or not self.is_class(name):
                continue
            classes.append(name)
            for view in self.authoring_slots(name):
                for rng in view.ranges:
                    if (
                        self.is_class(rng)
                        and view.kind == "class"
                        and rng not in classes
                    ):
                        todo.append(rng)
                    elif self.is_enum(rng) and rng not in enums:
                        enums.append(rng)
        return classes, enums

    # --- validation and inspection -------------------------------------------

    def checker(self, target_class: str = "StatementSet") -> LinkmlChecker:
        with self._lock:
            if target_class not in self._checkers:
                self._checkers[target_class] = LinkmlChecker(
                    self.snapshot.schema_path, target_class
                )
            return self._checkers[target_class]

    def validate(
        self, instance: dict[str, Any], target_class: str = "StatementSet"
    ) -> tuple[bool | None, list[str]]:
        """LinkML validation, closed world. None means the validator could not run."""
        return self.checker(target_class).check(instance)

    def concrete_class(self, obj: Any, declared: str) -> str:
        declared_type = obj.get("type") if isinstance(obj, dict) else None
        if (
            isinstance(declared_type, str)
            and self.is_class(declared_type)
            and declared in self.ancestors(declared_type)
        ):
            return declared_type
        return declared

    def walk(
        self, obj: Any, class_name: str, path: str = ""
    ) -> Iterable[tuple[str, str, SlotView | None, Any]]:
        """(path, class, slot view or None for an unknown field, value) for every field."""
        if not isinstance(obj, dict):
            return
        class_name = self.concrete_class(obj, class_name)
        for key, value in obj.items():
            here = f"{path}.{key}" if path else key
            view = self.slot(class_name, key)
            yield here, class_name, view, value
            if view is None or view.kind != "class":
                continue
            items = value if isinstance(value, list) else [value]
            for index, item in enumerate(items):
                if isinstance(item, dict):
                    yield from self.walk(
                        item,
                        view.target,
                        f"{here}[{index}]" if isinstance(value, list) else here,
                    )

    def unknown_fields(
        self, obj: dict[str, Any], class_name: str = "StatementSet"
    ) -> list[Problem]:
        return [
            Problem(path, f"{owner} has no slot {path.rsplit('.', 1)[-1]!r}")
            for path, owner, view, _ in self.walk(obj, class_name)
            if view is None
        ]

    def inspect(
        self, statement_set: dict[str, Any], validate: bool = True
    ) -> Inspection:
        result = Inspection()
        for group in self.groups:
            statements = statement_set.get(group.statements_slot) or []
            propositions = statement_set.get(group.propositions_slot) or []
            if statements or propositions:
                result.groups[group.name] = {
                    "statements": len(statements),
                    "propositions": len(propositions),
                }
        for name, view in ((n, self.slot("StatementSet", n)) for n in statement_set):
            if view is not None and view.multivalued:
                result.collections[name] = len(statement_set.get(name) or [])
        for path, owner, view, value in self.walk(statement_set, "StatementSet"):
            if view is None:
                result.unknown.append(
                    Problem(path, f"{owner} has no slot {path.rsplit('.', 1)[-1]!r}")
                )
            elif view.role == "unused" and value not in (None, [], {}, ""):
                result.unused.append(
                    Problem(path, f"WARP does not use {owner}.{view.name}")
                )
            elif (
                view.role == "derived"
                and value not in (None, [], {}, "")
                and "." not in path
            ):
                result.derived_present.append(path.split("[")[0])
        result.derived_present = sorted(set(result.derived_present))
        if validate:
            result.valid, result.validation_messages = self.validate(statement_set)
        return result


# --- digests -------------------------------------------------------------------


def _first_sentence(text: str, limit: int = 200) -> str:
    text = " ".join(str(text or "").split())
    text = text.replace("e.g.", "e․g․").replace("i.e.", "i․e․")
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = (match.group(1) if match else text).replace("․", ".")
    return sentence if len(sentence) <= limit else sentence[: limit - 3] + "..."


def _slot_line(schema: WarpSchema, view: SlotView) -> str:
    flags = []
    if view.required:
        flags.append("required")
    if view.multivalued:
        flags.append("list")
    if view.kind == "reference":
        flags.append(f"handle: {view.reference_target}")
    if view.kind == "literal" and view.ranges == ("string",):
        flags.append("free text")
    if view.allowed_prefixes:
        flags.append("prefixes " + " ".join(view.allowed_prefixes))
    if view.pattern:
        flags.append(f"pattern {view.pattern}")
    rng = " | ".join(view.ranges) or "string"
    flag_text = f" [{', '.join(flags)}]" if flags else ""
    return f"  - {view.name}: {rng}{flag_text} -- {_first_sentence(view.description)}"


def build_digest(
    schema: WarpSchema,
    groups: Iterable[str] | None = None,
    templates: Iterable[str] | None = None,
    shared: bool = True,
    enum_limit: int = 60,
) -> str:
    """Compact text for a fitting prompt: the selected groups' statement
    classes and everything an annotation of them can contain.

    Tool-filled, derived and unused slots are left out; references are marked
    with the handle the model writes instead of a final ID. Rules are given in
    full, because the condition is the point.
    """
    chosen = (
        [schema.group(name) for name in groups]
        if groups is not None
        else list(schema.groups)
    )
    roots = [g.statement_class for g in chosen]
    if shared:
        roots += ["EcoEvidenceLine", "NodeDefinition", "CausalNode"]
        roots += [
            name
            for name in (
                "EcoStudyResult",
                "StrategyDefinition",
                "SiteDefinition",
                "CriteriaSet",
            )
            if schema.is_class(name)
        ]
    classes, enums = schema.reachable(roots)
    out = [
        f"WARP digest ({DIGEST_VERSION}), schema {schema.version}, "
        f"release {schema.snapshot.commit[:12]}, policy {AUTHORING_POLICY}",
        "Groups: " + ", ".join(g.name for g in chosen),
        "",
        "REFERENCES. Write local handles, never final identifiers:",
    ]
    out += [f"  - {target}: {text}" for target, text in HANDLE_HELP.items()]
    out += [
        "Each record you create (node, statement, site, strategy, study result) takes a",
        "local handle as its id (node:h1, @s1, site:h1); the tool assigns final identifiers.",
        "Identifiers, provenance, quotations (original_text, source_spans), contributions,",
        "reportedIn and record metadata are filled by the tool. Propositions, projects,",
        "canonical strategies and synthesis assessments are derived, never written.",
        "",
        "CLASSES",
    ]
    never_draft = set(hints.load().get("never_model_draft") or ())
    for name in classes:
        group = schema.group_of_class(name)
        heading = f"{name}" + (
            f" (group {group.name}, list {group.statements_slot})"
            if group and group.statement_class == name
            else ""
        )
        out += ["", f"{heading}: {_first_sentence(schema.class_description(name))}"]
        for view in schema.authoring_slots(name):
            if view.name in never_draft or f"{name}.{view.name}" in never_draft:
                continue
            out.append(_slot_line(schema, view))
        for rule in schema.rules(name):
            out.append(f"  ! rule: {rule[:400]}")
    out += ["", "ENUMS"]
    for name in enums:
        values = list(schema.enum_values(name))
        shown = (
            values
            if len(values) <= enum_limit
            else values[:enum_limit] + [f"... ({len(values)} values)"]
        )
        out += [
            "",
            f"{name}: {_first_sentence(schema.sv.get_enum(name).description or '')}",
            "  " + ", ".join(shown),
        ]
    if templates:
        out += ["", template_digest(schema, templates)]
    return "\n".join(out)


def template_digest(schema: WarpSchema, ids: Iterable[str]) -> str:
    out = ["NODE TEMPLATES (NodeDefinition.template; fillers by var)"]
    for identifier in ids:
        template = schema.templates.get(identifier)
        if not template:
            raise KeyError(f"No node template {identifier!r} in WARP {schema.version}")
        out += [
            "",
            f"{identifier} [{template.get('kind', 'class_expression')}, "
            f"camo_entity_type {template.get('camo_entity_type', '-')}]: "
            f"{_first_sentence(template.get('description', ''))}",
            f"  name: {template.get('name', '')}",
        ]
        for var in template.get("vars") or []:
            prefixes = " ".join(var.get("allowed_prefixes") or [])
            out.append(
                f"  - var {var['name']}: range {var.get('range', '-')}"
                + (f" [prefixes {prefixes}]" if prefixes else "")
                + f" -- {_first_sentence(var.get('description', ''))}"
            )
        for refinement in template.get("refinements") or []:
            out.append(
                f"  - refinement: {refinement if isinstance(refinement, str) else yaml.safe_dump(refinement).strip()}"
            )
    return "\n".join(out)


def hint_problems(schema: WarpSchema) -> list[str]:
    """Hints that name what this release lacks: a check layer for a script it
    does not run. (The pipeline hints are checked when the plans are built.)"""
    layers = hints.load().get("check_layers") or {}
    run = {script for _, script in schema.check_plan}
    return [
        f"loom_hints.yaml check_layers names {name}, which WARP "
        f"{schema.version} does not run"
        for name in sorted(set(layers) - run)
    ]


# --- per-snapshot cache --------------------------------------------------------

_SCHEMAS: dict[tuple[str, str], WarpSchema] = {}
_SCHEMAS_LOCK = threading.Lock()


def open_schema(snapshot: warp_snapshot.Snapshot | None = None) -> WarpSchema:
    """One compiled schema per verified snapshot, shared safely in a process."""
    snapshot = snapshot or warp_snapshot.load()
    key = (str(snapshot.root), snapshot.manifest["files_sha256"])
    with _SCHEMAS_LOCK:
        if key not in _SCHEMAS:
            _SCHEMAS[key] = WarpSchema(snapshot)
        return _SCHEMAS[key]


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="Inspect or digest the pinned WARP snapshot."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    digest = sub.add_parser("digest")
    digest.add_argument("--group", action="append")
    digest.add_argument("--template", action="append")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("files", nargs="+", type=Path)
    sub.add_parser("groups")
    args = parser.parse_args(argv)
    schema = open_schema()
    if args.command == "digest":
        print(build_digest(schema, args.group, args.template))
    elif args.command == "groups":
        for group in schema.groups:
            print(
                f"{group.name}: {group.statement_class} -> {group.statements_slot}, "
                f"{len(group.predicates)} predicates, derived by {group.derivation_script}"
            )
    else:
        status = 0
        for path in args.files:
            result = schema.inspect(yaml.safe_load(path.read_text(encoding="utf-8")))
            print(
                json.dumps(
                    {
                        "file": str(path),
                        "groups": result.groups,
                        "valid": result.valid,
                        "messages": result.validation_messages[:5],
                        "unknown": [p.as_dict() for p in result.unknown],
                        "unused": [p.as_dict() for p in result.unused],
                        "derived_present": result.derived_present,
                    },
                    indent=2,
                )
            )
            status |= result.valid is False or bool(result.unknown)
        return int(status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
