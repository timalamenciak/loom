"""Move a graph from its pinned SchemaVersion to a target SchemaVersion.

``plan_migration()`` works out what moving a graph to a target schema means
for its stored data; ``apply_migration()`` writes the mechanical part and
re-pins the graph only once it validates against the target.

Applied automatically — mechanical and lossless, derived from the *target
schema* wherever it can express the rule:

- alias renames (``claim_strength`` → ``causal_language``: the slot's
  ``aliases``)
- wrapping a scalar/object in a list where the target slot is multivalued
  (0.8.0 ``comparator``)
- an enum value written as its display label → its permissible-value key
  (``"T4.5 Temperate subhumid grasslands"`` → ``temperate_subhumid_grasslands``)
- boolean ``equals_expression`` invariants of the form ``{slot} == 'value'``:
  a false/absent flag is set when the condition holds (0.8.0 ``negated``
  ⇔ ``causal_language: no_relationship``)
- legacy annotator spellings → ``orcid:`` / ``camo_agent:``
- and, from loom_ui.yaml ``migration:`` (what a schema can't express):
  ``null_enum_values`` removed by the target are dropped, ``slot_merges``
  fold a removed slot into another (``taxonomic_scope`` → ``applied_to``).

Reported for a human, never applied: data in a slot the target removed with
no rule, values the target doesn't permit, a set ``equals_expression`` flag
whose condition doesn't hold (``negated: true`` with other causal language),
edges whose object node carries a ``review_object_node_values`` value
(``unchanged``), duplicate node identifiers (new ids are *proposed*; edges
follow automatically because Loom links them by foreign key, and the rewrite
is applied only with explicit approval), and every error the target schema's
validator reports for the migrated graph (e.g. 0.8.0's predicate /
causal-language rules).

CURIE prefix spelling is deliberately not rewritten in storage: Loom's local
ontology index and autocomplete use their own spelling (``WD:``, ``ELMO:``),
and every schema boundary already emits the declared form
(``normalize_curie``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import transaction

_EQUALS_EXPRESSION = re.compile(r"^\{(\w+)\}\s*==\s*'([^']*)'$")


@dataclass
class RecordChange:
    kind: str  # "node" | "edge" | "document"
    pk: int
    label: str
    before: dict
    after: dict
    notes: list[str] = field(default_factory=list)


@dataclass
class ReviewItem:
    kind: str
    target: str
    message: str
    proposal: dict | None = None

    def text(self) -> str:
        return f"[{self.kind}] {self.target}: {self.message}"


@dataclass
class MigrationPlan:
    graph: object
    source: object
    target: object
    changes: list[RecordChange] = field(default_factory=list)
    review: list[ReviewItem] = field(default_factory=list)
    id_rewrites: dict[int, str] = field(default_factory=dict)  # node pk → new id

    @property
    def is_noop(self) -> bool:
        return not self.changes and self.source.pk == self.target.pk


@dataclass
class MigrationOutcome:
    changed_records: int
    repinned: bool
    is_valid: bool
    validation_messages: list[str]
    review: list[ReviewItem]
    ids_rewritten: int = 0


# ── planning ──────────────────────────────────────────────────────────────


class _Transformer:
    def __init__(self, target_bindings, config: dict):
        self.b = target_bindings
        self.lsv = target_bindings.lsv
        self.sv = self.lsv.schema_view
        self.null_values = set(config.get("null_enum_values") or [])
        self.merges = list(config.get("slot_merges") or [])

    def record(self, section: str, data: dict, where: str, notes, review) -> dict:
        class_name = self.b.class_for(section)
        if not class_name:
            return dict(data)
        out = self._merge(section, dict(data), where, notes)
        out = self.conform(class_name, out, where, notes, review)
        self._invariants(class_name, out, where, notes, review)
        return out

    def _merge(self, section: str, data: dict, where: str, notes) -> dict:
        class_name = self.b.class_for(section)
        for rule in self.merges:
            source = rule.get("from")
            if rule.get("section") != section or source not in data:
                continue
            if self.lsv.resolve_slot(class_name, source):
                continue  # the target still has it — nothing to fold
            into = self.lsv.resolve_slot(class_name, rule.get("into", ""))
            if not into:
                continue
            values = data.pop(source)
            values = values if isinstance(values, list) else [values]
            merged = list(data.get(into) or [])
            item_slot = rule.get("item_slot")
            for value in values:
                if value in (None, ""):
                    continue
                item = {item_slot: value}
                prefix = (
                    str(value).split(":", 1)[0].lower() if ":" in str(value) else ""
                )
                for when, extra in (rule.get("when_prefix") or {}).items():
                    if prefix and prefix == str(when).lower():
                        item.update(extra)
                if item not in merged:
                    merged.append(item)
            data[into] = merged
            notes.append(f"{where}: folded {source!r} into {into!r} ({len(values)})")
        return data

    def conform(self, class_name, data: dict, where: str, notes, review) -> dict:
        slots = self.lsv.induced_slots(class_name)
        out: dict = {}
        for key, value in data.items():
            name = self.lsv.resolve_slot(class_name, key)
            if name is None:
                if value in (None, "", [], {}):
                    notes.append(f"{where}: dropped empty {key!r}")
                    continue
                review.append(
                    ReviewItem(
                        "removed-slot",
                        where,
                        f"{key!r} = {value!r} has no slot in CAMO {self.b.version}; "
                        "move it by hand (export drops it otherwise).",
                    )
                )
                out[key] = value
                continue
            if name != key:
                if name in data and data[name] == value:
                    notes.append(f"{where}: dropped {key!r} (same value as {name!r})")
                    continue
                if name in data:
                    review.append(
                        ReviewItem(
                            "alias-conflict",
                            where,
                            f"both {key!r} ({value!r}) and {name!r} "
                            f"({data[name]!r}) are set.",
                        )
                    )
                    out[key] = value
                    continue
                notes.append(f"{where}: renamed {key!r} → {name!r}")
            out[name] = self.value(slots[name], value, f"{where}.{name}", notes, review)
            if out[name] is _DROP:
                del out[name]
        return out

    def value(self, slot, value, where: str, notes, review):
        if slot.multivalued and not isinstance(value, list) and value not in (None, ""):
            notes.append(f"{where}: wrapped in a list (now multivalued)")
            value = [value]
        items = value if isinstance(value, list) else [value]
        enum = self.sv.get_enum(slot.range or "")
        range_class = self.sv.get_class(slot.range or "")
        inlined = bool(slot.inlined or slot.inlined_as_list)
        converted = []
        for item in items:
            if enum is not None and isinstance(item, str):
                item = self._enum_value(enum, item, where, notes, review)
                if item is _DROP:
                    continue
            elif range_class is not None and isinstance(item, dict):
                if inlined or not self.lsv.identifier_slot(range_class.name):
                    item = self.conform(range_class.name, item, where, notes, review)
                    self._invariants(range_class.name, item, where, notes, review)
            converted.append(item)
        if isinstance(value, list):
            return converted
        return converted[0] if converted else _DROP

    def _enum_value(self, enum, value: str, where: str, notes, review):
        permissible = enum.permissible_values or {}
        if value in permissible:
            return value
        if value in self.null_values:
            notes.append(f"{where}: dropped {value!r} (no longer a value; means unset)")
            return _DROP
        matches = [
            key
            for key, pv in permissible.items()
            if value.strip().lower() in _labels(key, pv)
        ]
        if len(matches) == 1:
            notes.append(f"{where}: label {value!r} → key {matches[0]!r}")
            return matches[0]
        review.append(
            ReviewItem(
                "enum-value",
                where,
                f"{value!r} is not a permissible {enum.name} value in CAMO "
                f"{self.b.version}.",
            )
        )
        return value

    def _invariants(self, class_name, data: dict, where: str, notes, review) -> None:
        for name, slot in self.lsv.induced_slots(class_name).items():
            match = _EQUALS_EXPRESSION.match(str(slot.equals_expression or "").strip())
            if not match or (slot.range or "").lower() not in {"boolean", "bool"}:
                continue
            other, expected_value = match.groups()
            other = self.lsv.resolve_slot(class_name, other) or other
            should_be = data.get(other) == expected_value
            current = data.get(name)
            is_set = current is True or str(current).lower() == "true"
            if should_be and not is_set:
                data[name] = True
                notes.append(
                    f"{where}: set {name!r} (since {other} is {expected_value!r})"
                )
            elif is_set and not should_be:
                review.append(
                    ReviewItem(
                        "invariant",
                        where,
                        f"{name!r} is true but {other!r} is {data.get(other)!r}, not "
                        f"{expected_value!r} — decide which is right.",
                    )
                )


_DROP = object()


def _labels(key: str, pv) -> set[str]:
    from apps.schemas.schema_engine import _ann_value

    labels = {key.lower(), key.replace("_", " ").lower()}
    for ann in ("display_label", "preferred_label"):
        value = _ann_value(pv.annotations or {}, ann)
        if value:
            labels.add(value.strip().lower())
    if getattr(pv, "title", None):
        labels.add(str(pv.title).strip().lower())
    return labels


def _migration_config() -> dict:
    from apps.schemas.bindings import load_ui_yaml

    return dict(load_ui_yaml().get("migration") or {})


def plan_migration(graph, target) -> MigrationPlan:
    from apps.annotation.services import (
        ANNOTATOR_KEY,
        generate_node_id,
        normalize_annotator,
    )
    from apps.schemas.bindings import get_bindings

    source_b = get_bindings(graph.schema_version)
    target_b = get_bindings(target)
    config = _migration_config()
    tf = _Transformer(target_b, config)
    plan = MigrationPlan(graph=graph, source=graph.schema_version, target=target)

    target_edge_class = target_b.class_for("edge")

    def effective(record, section: str, where: str, notes: list) -> dict:
        """The record's data plus anything only held in a promoted column,
        with a legacy annotator spelling normalised."""
        data = dict(record.data)
        if section == "edge":
            for column in source_b.roles.get("promoted", {}):
                slot = source_b.promoted_slot(column)
                value = getattr(record, column, "")
                present = {slot}
                if target_edge_class and slot:
                    present.add(target_b.lsv.resolve_slot(target_edge_class, slot))
                if slot and value and not (present & set(data)):
                    data[slot] = value
        if ANNOTATOR_KEY in data:
            normalised = normalize_annotator(data[ANNOTATOR_KEY])
            if normalised != data[ANNOTATOR_KEY]:
                notes.append(f"{where}: annotator → {normalised!r}")
                data[ANNOTATOR_KEY] = normalised
        return data

    def track(kind, pk, label, before, after, notes):
        if before != after:
            plan.changes.append(RecordChange(kind, pk, label, before, after, notes))

    nodes = list(graph.nodes.all())
    node_by_pk = {n.pk: n for n in nodes}
    for node in nodes:
        notes: list[str] = []
        where = f"node {node.name!r}"
        raw = effective(node, "node", where, notes)
        after = tf.record("node", raw, where, notes, plan.review)
        track("node", node.pk, where, node.data, after, notes)

    # Duplicate node identifiers: propose new ids; never applied silently.
    id_slot = target_b.identifier("node")
    if id_slot:
        groups: dict[str, list] = {}
        for node in nodes:
            current = node.data.get(id_slot) or node.node_id
            groups.setdefault(current, []).append(node)
        taken = {n.node_id for n in nodes} | set(groups)
        for current, members in groups.items():
            if len(members) < 2:
                continue
            for node in members[1:]:
                proposal = generate_node_id(graph, node.name, target_b)
                while proposal in taken:
                    proposal = f"{proposal}_x"
                taken.add(proposal)
                plan.id_rewrites[node.pk] = proposal
                plan.review.append(
                    ReviewItem(
                        "duplicate-id",
                        f"node {node.name!r}",
                        f"shares id {current!r} with {len(members) - 1} other "
                        f"node(s); proposed new id {proposal!r} "
                        "(apply with --approve-id-rewrites).",
                        proposal={"node_pk": node.pk, "id": proposal},
                    )
                )

    review_values = config.get("review_object_node_values") or {}
    for edge in graph.edges.all():
        notes = []
        where = f"edge {edge.edge_id}"
        raw = effective(edge, "edge", where, notes)
        after = tf.record("edge", raw, where, notes, plan.review)
        track("edge", edge.pk, where, edge.data, after, notes)
        obj = node_by_pk.get(edge.object_id)
        for slot_name, values in review_values.items():
            if obj is not None and obj.data.get(slot_name) in set(values):
                plan.review.append(
                    ReviewItem(
                        "null-result",
                        where,
                        f"object node {obj.name!r} has {slot_name}: "
                        f"{obj.data.get(slot_name)!r}; a null result is "
                        "negated + no_relationship instead — re-annotate if so.",
                    )
                )

    if graph.source_document:
        notes = []
        after = tf.record(
            "document",
            dict(graph.source_document),
            "source document",
            notes,
            plan.review,
        )
        track(
            "document", graph.pk, "source document", graph.source_document, after, notes
        )

    return plan


# ── applying ──────────────────────────────────────────────────────────────


def _write(plan: MigrationPlan, actor, *, approve_id_rewrites: bool) -> int:
    from apps.annotation.models import Edge, Node
    from apps.annotation.services import migrate_graph_record
    from apps.schemas.bindings import get_bindings

    target_b = get_bindings(plan.target)
    written = 0
    for change in plan.changes:
        if change.kind == "node":
            record = Node.objects.get(pk=change.pk)
        elif change.kind == "edge":
            record = Edge.objects.get(pk=change.pk)
        else:
            record = plan.graph
        migrate_graph_record(
            record,
            change.after,
            actor,
            target_bindings=target_b,
            notes=change.notes,
            to_version=plan.target.version,
        )
        written += 1
    if approve_id_rewrites:
        id_slot = target_b.identifier("node")
        for node_pk, new_id in plan.id_rewrites.items():
            node = Node.objects.get(pk=node_pk)
            data = dict(node.data)
            old = data.get(id_slot) or node.node_id
            data[id_slot] = new_id
            migrate_graph_record(
                node,
                data,
                actor,
                target_bindings=target_b,
                notes=[f"identifier {old!r} → {new_id!r} (approved)"],
                to_version=plan.target.version,
                node_id=new_id,
            )
            written += 1
    return written


def _validate_against(graph, target):
    from apps.export.serializer import build_export

    pinned = graph.schema_version
    graph.schema_version = target
    try:
        return build_export(graph)
    finally:
        graph.schema_version = pinned


class _Rollback(Exception):
    def __init__(self, export):
        self.export = export


def preview_validation(plan: MigrationPlan, actor=None, *, approve_id_rewrites=False):
    """Validate the migrated graph against the target without keeping any
    write: the plan is applied inside a transaction that is rolled back."""
    try:
        with transaction.atomic():
            _write(plan, actor, approve_id_rewrites=approve_id_rewrites)
            plan.graph.refresh_from_db()
            raise _Rollback(_validate_against(plan.graph, plan.target))
    except _Rollback as rollback:
        plan.graph.refresh_from_db()
        return rollback.export


def apply_migration(
    plan: MigrationPlan, actor, *, approve_id_rewrites: bool = False
) -> MigrationOutcome:
    """Write the plan's mechanical changes (AuditEvent per record), then
    re-pin the graph to the target only if the migrated graph validates
    against it and nothing is waiting for review (approved id rewrites
    clear their own review items). Review items go to the graph's
    assignment(s) — the reviewers' flagged queue."""
    from apps.annotation.services import emit_audit, repin_graph_schema

    graph = plan.graph
    with transaction.atomic():
        written = _write(plan, actor, approve_id_rewrites=approve_id_rewrites)
        graph.refresh_from_db()
        export = _validate_against(graph, plan.target)
        outstanding = [
            item
            for item in plan.review
            if not (approve_id_rewrites and item.kind == "duplicate-id")
        ]
        validation_errors = [] if export.is_valid else export.messages
        review = outstanding + [
            ReviewItem("validation", f"CAMO {plan.target.version}", message)
            for message in validation_errors
        ]
        repinned = False
        if (
            export.is_valid
            and not outstanding
            and graph.schema_version_id != plan.target.pk
        ):
            repin_graph_schema(graph, plan.target, actor)
            repinned = True
        _flag_for_review(graph, plan.target, review, actor)
        emit_audit(
            actor,
            "graph.migrate",
            "CausalGraph",
            graph.pk,
            {
                "from": plan.source.version,
                "to": plan.target.version,
                "records_changed": written,
                "review_items": len(review),
                "repinned": repinned,
            },
        )
    return MigrationOutcome(
        changed_records=written,
        repinned=repinned,
        is_valid=export.is_valid,
        validation_messages=export.messages,
        review=review,
        ids_rewritten=len(plan.id_rewrites) if approve_id_rewrites else 0,
    )


def _flag_for_review(graph, target, review: list[ReviewItem], actor) -> None:
    from apps.annotation.services import emit_audit
    from apps.projects.models import Assignment

    if not review:
        return
    prefix = f"migration to CAMO {target.version}: "
    messages = [prefix + item.text() for item in review]
    from django.db.models import Q

    # An assignment is linked to its graph directly, or (older rows) only
    # through the same document + annotator.
    assignments = Assignment.objects.filter(
        Q(graph=graph) | Q(document=graph.document, annotator=graph.annotator)
    )
    for assignment in assignments:
        kept = [
            m for m in (assignment.validation_issues or []) if not m.startswith(prefix)
        ]
        assignment.validation_issues = kept + messages
        assignment.has_validation_issues = True
        assignment.save(update_fields=["validation_issues", "has_validation_issues"])
        emit_audit(
            actor,
            "assignment.flag",
            "Assignment",
            assignment.pk,
            {"reason": "schema migration review", "items": len(messages)},
        )
