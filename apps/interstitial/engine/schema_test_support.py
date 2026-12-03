"""Shared pieces for the schema-test mode: prompts, model calls, CAMO introspection.

`schema_test.py` is the entry point; this module holds what the four stages and
the report share:

- `parse_prompts` reads the four stage prompts and the seed gap types out of
  `schema_test_mode_prompts.md`, so that file stays the single source of truth.
- `ModelCaller` makes one streamed, JSON-validated request per stage unit, with
  a single repair round-trip, the same way `extract_findings.call_model` does.
- `CamoSchema` reads whatever schema file is passed and answers the questions
  the code checks ask of it: does this slot exist, is its range free text, what
  are an enum's values, what Rosetta annotations does a value carry. Nothing
  about CAMO is hardcoded, so a schema bump needs no edit here.
- `render_rosetta` is the Rosetta Statement rendering of camo-rendering-targets
  section 1, implemented in code, which stage 4 compares against the original.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml

from apps.interstitial.engine.camo_digest import class_attributes

# Everything without CAMO assumptions lives in model_support; re-exported so
# `import schema_test_support as support` keeps every name it always had.
from apps.interstitial.engine.model_support import *  # noqa: F401,F403
from apps.interstitial.engine.model_support import (  # noqa: F401  (names `import *` skips)
    _block_after_heading,
    _fenced_block,
    _Response,
    _ResponseUsage,
    _seed_gap_types,
    _TextBlock,
    normalize,
)
from apps.warp.core.linkml_check import LinkmlChecker as _LinkmlChecker


class LinkmlChecker(_LinkmlChecker):
    """The CAMO path checks whole graphs, so its default target is CausalGraph."""

    def __init__(self, schema_path: Path, target_class: str = "CausalGraph") -> None:
        super().__init__(schema_path, target_class)


# --------------------------------------------------------------------------- #
# CAMO schema introspection                                                   #
# --------------------------------------------------------------------------- #

# Slots that hold a node identifier rather than an inline node. Rewriting only
# subject and object silently breaks the rest, and mediator_node_ids and
# comparator_node_id are populated in real annotations.
NODE_REFERENCE_SLOTS = frozenset({
    "subject", "object", "comparator_node_id", "mediator_node_ids", "moderator_node_ids",
})
ID_PREFIX = "causal_mosaic:"


def _fingerprint(value: Any, length: int) -> str:
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:length]


def slugify_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
    return slug[:60] or "node"


def _retarget(value: Any, mapping: dict[str, str]) -> Any:
    """Rewrite node references in place, by slot name rather than by path.

    Only the reference slots are touched, so free text that happens to read
    like an identifier is left alone.
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key not in NODE_REFERENCE_SLOTS:
                out[key] = _retarget(item, mapping)
            elif isinstance(item, list):
                out[key] = [mapping.get(v, v) if isinstance(v, str) else v for v in item]
            else:
                out[key] = mapping.get(item, item) if isinstance(item, str) else item
        return out
    if isinstance(value, list):
        return [_retarget(item, mapping) for item in value]
    return value


def mint_identifiers(graph: dict[str, Any]) -> dict[str, Any]:
    """Replace graph-local node and edge IDs with mosaic-wide ones.

    The model is asked for local IDs (node_0, edge_0) so it never has to invent
    an identifier scheme, but those collide the moment two graphs are combined:
    every graph has a node_0. CausalNode.id is `identifier: true`, so combining
    them would fuse unrelated nodes and rewire the edges that point at them.

    A node becomes `causal_mosaic:{slugified_name}_{4-char-hash}`, the
    convention CausalNode.id documents. The hash covers the node's own content,
    so the identifier is a pure function of what the node says: the same node
    annotated from two sentences, or two papers, mints the same ID and merges,
    while any difference in a structured field keeps the nodes apart. The slug
    partitions the hash space, so four characters only have to separate the
    variants that share a name.

    Edges carry their evidence, so two papers asserting the same relationship
    are two claims, not one. Their hash covers graph_id as well, keeping them
    distinct. Within one graph a repeated node or edge is a duplicate, and
    collapses.

    Minting is idempotent: an ID is never part of its own hash, so re-minting
    an already-minted graph is a no-op.
    """
    nodes, edges = graph.get("nodes") or [], graph.get("edges") or []
    mapping, minted = {}, []
    for node in nodes:
        content = {k: v for k, v in node.items() if k != "id"}
        new_id = f"{ID_PREFIX}{slugify_name(node.get('name', ''))}_{_fingerprint(content, 4)}"
        if node.get("id") is not None:
            mapping[node["id"]] = new_id
        if new_id not in {n["id"] for n in minted}:
            minted.append({**node, "id": new_id})
    graph = {**graph, "nodes": minted,
             "edges": _retarget(edges, mapping)}
    seen, kept = set(), []
    for edge in graph["edges"]:
        content = {k: v for k, v in edge.items() if k != "id"}
        new_id = f"{ID_PREFIX}edge_{_fingerprint([graph.get('graph_id'), content], 8)}"
        if new_id not in seen:
            seen.add(new_id)
            kept.append({**edge, "id": new_id})
    graph["edges"] = kept
    stale = sorted(k for k in mapping if k not in mapping.values() and _mentions(graph, k))
    if stale:
        raise ValueError("Node references survived minting, so a reference slot is "
                         "missing from NODE_REFERENCE_SLOTS: " + ", ".join(stale))
    return graph


def _mentions(value: Any, identifier: str) -> bool:
    """Whether an old identifier still appears anywhere as a whole value."""
    if isinstance(value, dict):
        return any(key != "id" and _mentions(item, identifier) for key, item in value.items())
    if isinstance(value, list):
        return any(_mentions(item, identifier) for item in value)
    return value == identifier


@dataclass
class SlotObservation:
    """One slot that a fitted record actually filled."""

    path: str              # edges[0].context_dependence.scope_conditions
    class_name: str        # ContextAnnotation
    slot_name: str         # scope_conditions
    value: Any
    free_text: bool
    problems: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.class_name}.{self.slot_name}"


class CamoSchema:
    """Read-only view of a CAMO LinkML schema, for the code checks and Rosetta."""

    def __init__(self, path: Path) -> None:
        self.path = path
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.raw = raw
        self.classes: dict[str, Any] = raw.get("classes") or {}
        self.enums: dict[str, Any] = raw.get("enums") or {}
        self.version: str = str(raw.get("version", "?"))
        self.name: str = str(raw.get("name", path.stem))
        self.default_range: str = raw.get("default_range", "string")
        for required in ("CausalNode", "CausalEdge", "CausalGraph"):
            if required not in self.classes:
                raise SystemExit(f"{path} has no {required} class; is this a CAMO schema?")

    # -- slots -------------------------------------------------------------- #

    def attributes(self, class_name: str) -> dict[str, Any]:
        return class_attributes(self.classes, class_name)

    def slot(self, class_name: str, slot_name: str) -> dict[str, Any] | None:
        return self.attributes(class_name).get(slot_name)

    @staticmethod
    def ranges(slot: dict[str, Any]) -> list[str]:
        if "range" in slot:
            return [slot["range"]]
        return [alt["range"] for alt in slot.get("any_of", []) if "range" in alt]

    def is_free_text(self, class_name: str, slot_name: str) -> bool:
        """True when the only thing the slot can hold is a string.

        The same rule the fitting prompt is given, and the same rule
        camo_digest.py marks `[free text]` with: a value here is residue, not
        structure.

        Identifier slots are excluded even though their range is string: the fit
        grading in the prompts file counts an identifier as structured, so
        `CausalEdge.id` is not residue. The digest still marks it `[free text]`,
        which is why this is decided here rather than read off the digest.
        """
        slot = self.slot(class_name, slot_name)
        if not slot or slot.get("identifier"):
            return False
        return (self.ranges(slot) or [self.default_range]) == ["string"]

    def can_be_free_text(self, class_name: str, slot_name: str) -> bool:
        """True when a string is one of the things the slot accepts.

        `any_of: [uriorcurie, string]` slots (entity_term, scope_conditions)
        belong here: the prompt names them as free text, and they are, except
        when they hold a resolved CURIE. Which it is depends on the value, so
        `free_text_value` decides that.
        """
        slot = self.slot(class_name, slot_name)
        if not slot or slot.get("identifier"):
            return False
        return "string" in (self.ranges(slot) or [self.default_range])

    def free_text_value(self, class_name: str, slot_name: str, value: Any) -> bool:
        """Is this particular value residue rather than structure?"""
        if not self.can_be_free_text(class_name, slot_name):
            return False
        if self.is_free_text(class_name, slot_name):
            return True
        values = value if isinstance(value, list) else [value]
        return any(isinstance(v, str) and not _is_curie(v) for v in values)

    def free_text_slots(self) -> list[tuple[str, str]]:
        """Every (class, slot) reachable from CausalNode/CausalEdge that accepts a string."""
        out = []
        for class_name in self.reachable_classes():
            for slot_name in self.attributes(class_name):
                if self.can_be_free_text(class_name, slot_name):
                    out.append((class_name, slot_name))
        return out

    def reachable_classes(self, roots: tuple[str, ...] = ("CausalNode", "CausalEdge")) -> list[str]:
        todo, seen = list(roots), []
        while todo:
            name = todo.pop(0)
            if name in seen or name not in self.classes:
                continue
            seen.append(name)
            for slot in self.attributes(name).values():
                todo.extend(r for r in self.ranges(slot) if r in self.classes)
        return seen

    # -- enums -------------------------------------------------------------- #

    def enum_values(self, enum_name: str) -> list[str]:
        enum = self.enums.get(enum_name) or {}
        return list((enum.get("permissible_values") or {}).keys())

    def enum_annotation(self, enum_name: str, value: str, key: str) -> str | None:
        enum = self.enums.get(enum_name) or {}
        pv = (enum.get("permissible_values") or {}).get(value) or {}
        annotations = pv.get("annotations") or {}
        found = annotations.get(key)
        if isinstance(found, dict):  # LinkML's expanded annotation form
            found = found.get("value")
        return None if found is None else str(found)

    def enum_label(self, enum_name: str, value: str) -> str:
        """A readable label for an enum value: display_label, then title, then the key."""
        for key in ("display_label", "preferred_label"):
            label = self.enum_annotation(enum_name, value, key)
            if label:
                return label
        pv = ((self.enums.get(enum_name) or {}).get("permissible_values") or {}).get(value) or {}
        return str(pv.get("title") or value).replace("_", " ")

    def enum_with_annotation(self, key: str) -> str | None:
        """The first enum whose values carry `key`, e.g. rosetta_verb_modifier."""
        for enum_name, enum in self.enums.items():
            for value in (enum.get("permissible_values") or {}):
                if self.enum_annotation(enum_name, value, key) is not None:
                    return enum_name
        return None

    def slots_with_range(self, class_name: str, range_name: str) -> list[str]:
        return [name for name, slot in self.attributes(class_name).items()
                if range_name in self.ranges(slot)]

    # -- walking a fitted record ------------------------------------------- #

    def walk(self, record: dict[str, Any]) -> list[SlotObservation]:
        """Every filled slot in a fitted record, with its class and whether it is residue.

        Unknown slots and values outside an enum are recorded as problems on the
        observation: the fitting prompt forbids inventing either, so a hit here
        is a finding about the run, not something to repair.
        """
        observations: list[SlotObservation] = []
        for collection, class_name in (("nodes", "CausalNode"), ("edges", "CausalEdge")):
            items = record.get(collection)
            if not isinstance(items, list):
                continue
            for i, item in enumerate(items):
                if isinstance(item, dict):
                    self._walk_object(item, class_name, f"{collection}[{i}]", observations)
        return observations

    def _walk_object(self, obj: dict[str, Any], class_name: str, path: str,
                     out: list[SlotObservation]) -> None:
        for slot_name, value in obj.items():
            here = f"{path}.{slot_name}"
            slot = self.slot(class_name, slot_name)
            if slot is None:
                out.append(SlotObservation(here, class_name, slot_name, value, False,
                                           [f"{class_name} has no slot {slot_name}"]))
                continue
            if value is None or value == [] or value == {} or value == "":
                continue

            ranges = self.ranges(slot) or [self.default_range]
            free_text = self.free_text_value(class_name, slot_name, value)
            problems: list[str] = []
            is_list = isinstance(value, list)
            enum_ranges = [r for r in ranges if r in self.enums]
            class_ranges = [r for r in ranges if r in self.classes]

            for i, item in enumerate(value if is_list else [value]):
                if enum_ranges and isinstance(item, str):
                    if not any(item in self.enum_values(r) for r in enum_ranges):
                        problems.append(
                            f"{item!r} is not a value of {'/'.join(enum_ranges)}")
                if class_ranges and isinstance(item, dict):
                    self._walk_object(item, class_ranges[0],
                                      f"{here}[{i}]" if is_list else here, out)

            out.append(SlotObservation(here, class_name, slot_name, value, free_text, problems))

    # -- wrapping for linkml-validate -------------------------------------- #

    def wrap_graph(self, record: dict[str, Any], graph_id: str,
                   provenance: dict[str, Any] | None = None) -> dict[str, Any]:
        """A fitted record as a CausalGraph instance, ready to validate.

        graph_id, schema_version, provenance and the node/edge identifiers are
        the tool's to fill, not the model's, so they are added here rather than
        asked for in the prompt.
        """
        graph = {
            "graph_id": graph_id,
            "schema_version": self.version,
            "provenance": provenance or {"causal_mosaic_version": self.version},
            "nodes": record.get("nodes") or [],
            "edges": record.get("edges") or [],
        }
        for key, value in record.items():
            if key not in graph:
                graph[key] = value
        return mint_identifiers(graph)


# --------------------------------------------------------------------------- #
# Rosetta Statement rendering (camo-rendering-targets section 1)              #
# --------------------------------------------------------------------------- #

CURIE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*:[^\s]+$")


def _is_curie(value: Any) -> bool:
    return isinstance(value, str) and bool(CURIE.match(value.strip()))


def _negate(template_verb: str) -> str:
    """'causes' -> 'does not cause'; 'is associated with' -> 'is not associated with'."""
    words = template_verb.split()
    if not words:
        return template_verb
    if words[0] in ("is", "are", "was", "were"):
        return " ".join([words[0], "not", *words[1:]])
    lemma = words[0][:-1] if words[0].endswith("s") else words[0]
    return " ".join(["does not", lemma, *words[1:]])


MODALS = frozenset({"may", "might", "could", "would", "can", "must", "should"})
COPULAS = frozenset({"is", "are", "was", "were"})


def _hedge_verb(verb: str, modifier: str, negated: bool) -> str:
    """Apply at most one hedge, keeping the verb in agreement.

    A modal takes the bare verb ('may contribute to'); an adverb leaves the
    verb inflected ('probably contributes to', 'is probably associated with'),
    which is what the worked example in camo-rendering-targets expects.
    """
    words = verb.split()
    if not words:
        return verb
    if not modifier:
        return _negate(verb) if negated else verb

    copula = words[0] in COPULAS
    lemma = words[0][:-1] if words[0].endswith("s") else words[0]
    not_ = ["not"] if negated else []

    if modifier in MODALS:
        head = [modifier, *not_, "be"] if copula else [modifier, *not_, lemma]
        return " ".join([*head, *words[1:]])
    if copula:
        return " ".join([words[0], modifier, *not_, *words[1:]])
    if negated:
        return " ".join([modifier, "does", "not", lemma, *words[1:]])
    return " ".join([modifier, *words])


@dataclass
class Segment:
    """One run of a rendered statement, and the term it was rendered from.

    `curie` is set only where an ontology identifier supplied the words, so a
    reader can be shown the identifier behind a label without the renderer
    having to mark it up for one particular display.
    """
    text: str
    curie: str = ""


@dataclass
class Rendering:
    sentence: str
    flags: list[str] = field(default_factory=list)
    per_edge: list[str] = field(default_factory=list)
    segments: list[list[Segment]] = field(default_factory=list)


def _assemble(parts: list["Segment"]) -> list["Segment"]:
    """Bake the spacing and the full stop into the segments themselves.

    Whoever displays these only has to concatenate them, so there is no second
    place where the sentence could come out differently from `sentence`.
    """
    out: list[Segment] = []
    for segment in parts:
        text = re.sub(r"\s+", " ", segment.text).strip()
        if not text:
            continue
        # Separators and punctuation get segments of their own, so a segment
        # carrying a CURIE holds exactly that term's words and a display can
        # mark it up without a stray space or full stop inside the mark.
        if out and not text.startswith(","):
            out.append(Segment(" "))
        out.append(Segment(text, segment.curie))
    if out:
        # Leave a term label alone: its capitalisation is the ontology's, and
        # "pH of soil" must not be rendered as "PH of soil".
        if not out[0].curie:
            out[0] = Segment(out[0].text[:1].upper() + out[0].text[1:], "")
        if out[-1].curie:
            out.append(Segment("."))
        else:
            out[-1] = Segment(out[-1].text + ".", "")
    return out


def render_rosetta(record: dict[str, Any], camo: CamoSchema,
                   labels: dict[str, str] | None = None) -> Rendering:
    """Render a fitted record as Rosetta Statements, per camo-rendering-targets §1.

    Deliberately renders only what that target consumes — node labels, the
    predicate template, one hedge, negation, and the mediation, context and
    strength clauses. Everything else the record holds (comparator, dose,
    temporal extent, scope conditions, the philosophical features) has no place
    in a Rosetta statement, so the round trip will show it as loss. That is the
    measurement, not a bug in the renderer.

    `labels` maps an ontology identifier (CURIE or IRI) to the term's own label.
    Given one, a slot holding an identifier renders as that label and the
    segment carries the identifier, so a reader can check the grounding behind
    the words. Without one there is no way to read an identifier aloud, so it is
    dropped and flagged, which is what the command line still does.
    """
    labels = labels or {}
    flags: list[str] = []
    nodes = {n.get("id"): n for n in (record.get("nodes") or []) if isinstance(n, dict)}

    qualifier_enum = _range_enum(camo, "CausalNode", "state_or_change_qualifier")
    predicate_enum = _range_enum(camo, "CausalEdge", "predicate") or "CausalPredicateEnum"
    certainty_enum = camo.enum_with_annotation("rosetta_verb_modifier")
    certainty_slots = (camo.slots_with_range("CausalEdge", certainty_enum)
                       if certainty_enum else [])
    strength_slots = camo.slots_with_range("CausalEdge", "ClaimStrengthEnum")

    def node_segments(reference: Any) -> list[Segment]:
        """Prefix from the qualifier, then the entity, then the measured attribute."""
        node = reference if isinstance(reference, dict) else nodes.get(reference)
        if not isinstance(node, dict):
            flags.append(f"unresolved_node_reference:{reference}")
            return [Segment(str(reference))]

        prefix = ""
        qualifier = node.get("state_or_change_qualifier")
        if qualifier and qualifier_enum:
            found = camo.enum_annotation(qualifier_enum, qualifier, "rosetta_prefix")
            if found is None:
                flags.append(f"missing_rosetta_prefix:{qualifier}")
            prefix = found or ""
        elif not qualifier:
            # An absent qualifier is not a state: render without a prefix and flag it.
            flags.append("missing_state_or_change_qualifier")

        parts: list[Segment] = []
        for slot in ("entity_term", "measured_attribute"):
            value = node.get(slot)
            if not value:
                continue
            if _is_curie(value):
                label = labels.get(str(value).strip())
                if not label:
                    flags.append(f"unresolved_curie:{slot}={value}")
                    continue
                parts.append(Segment(label, str(value).strip()))
                continue
            parts.append(Segment(str(value)))
        if not parts:
            parts = [Segment(str(node.get("name") or node.get("id") or "?"))]
        return ([Segment(prefix)] if prefix else []) + parts

    sentences: list[str] = []
    segments: list[list[Segment]] = []
    for edge in (record.get("edges") or []):
        if not isinstance(edge, dict):
            continue
        predicate = edge.get("predicate")
        template = (camo.enum_annotation(predicate_enum, predicate, "rosetta_template")
                    if predicate else None)
        if not template:
            flags.append(f"missing_rosetta_template:{predicate}")
            template = "{subject} affects {object}"

        verb = template.replace("{subject}", "").replace("{object}", "").strip()

        # Step 3: exactly one hedging source. An aggregate certainty grade wins;
        # otherwise the source's own claim strength does.
        modifier = ""
        for slot in certainty_slots:
            value = edge.get(slot)
            if value and certainty_enum:
                found = camo.enum_annotation(certainty_enum, value, "rosetta_verb_modifier")
                if found:
                    modifier = found
                break
        else:
            for slot in strength_slots:
                value = edge.get(slot)
                if value == "uncertain_causal":
                    modifier = "may"
                break

        negated = bool(edge.get("negated"))
        if any(edge.get(slot) == "no_relationship" for slot in strength_slots):
            negated = True

        parts = [*node_segments(edge.get("subject")),
                 Segment(_hedge_verb(verb, modifier, negated)),
                 *node_segments(edge.get("object"))]
        tails = list(_feature_clauses(edge, camo))
        if tails:
            parts.append(Segment(", " + ", ".join(tails)))

        assembled = _assemble(parts)
        segments.append(assembled)
        sentences.append("".join(segment.text for segment in assembled))

    if not sentences:
        flags.append("no_edges_to_render")
    return Rendering(sentence=" ".join(sentences), flags=flags, per_edge=sentences,
                     segments=segments)


def _range_enum(camo: CamoSchema, class_name: str, slot_name: str) -> str | None:
    slot = camo.slot(class_name, slot_name)
    if not slot:
        return None
    for rng in camo.ranges(slot):
        if rng in camo.enums:
            return rng
    return None


def _addressed(annotation: dict[str, Any]) -> bool:
    return annotation.get("status") != "not_addressed"


def _feature_clauses(edge: dict[str, Any], camo: CamoSchema) -> Iterator[str]:
    """The mediation, context and strength clauses, skipping not_addressed ones."""
    mediation = edge.get("mediation")
    if isinstance(mediation, dict) and _addressed(mediation):
        pathway = mediation.get("pathway_description")
        if pathway:
            yield f"via {pathway}"

    context = edge.get("context_dependence")
    context = context if isinstance(context, dict) and _addressed(context) else {}
    ecosystem = context.get("ecosystem_scope") or edge.get("ecosystem_context")
    if ecosystem:
        enum_name = (_range_enum(camo, "ContextAnnotation", "ecosystem_scope")
                     or _range_enum(camo, "CausalEdge", "ecosystem_context"))
        label = camo.enum_label(enum_name, ecosystem) if enum_name else str(ecosystem)
        yield f"in {label}"
    if context.get("geographic_scope"):
        yield f"in {context['geographic_scope']}"

    strength = edge.get("strength")
    if isinstance(strength, dict) and _addressed(strength):
        descriptor = strength.get("qualitative_descriptor")
        quantitative = strength.get("quantitative_value")
        if descriptor and descriptor != "not_specified":
            yield f"an effect described as {str(descriptor).replace('_', ' ')}"
        elif quantitative:
            yield str(quantitative)
