"""Every write to a manual WARP annotation, audited.

Records are bound from form data against the set's WARP release
(apps/warp/core/binding.py), so nothing the release does not allow is
stored; a statement is checked on every save (LinkML and identifiers, in
process) and may be marked complete only when its current check passes. Only
a person moves a statement's status: draft -> complete by its annotator,
complete -> reviewed -> gold by a reviewer or admin, and back to draft when
returned or edited.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit
from apps.documents import text as document_text
from apps.documents.models import TextSpan
from apps.ecoskos import gaps, picker
from apps.projects.models import Assignment
from apps.warp import pins, terms
from apps.warp.core import binding, formspec, policy, warp_fragment, warp_identifiers

from . import fragments
from .models import AnnotationSet, Node, Statement, SupportingRecord

DOCUMENT_HANDLE = warp_fragment.SOURCE


class NotReady(Exception):
    """The document's text is not converted yet."""


class Invalid(ValueError):
    """What a form posted does not bind; `errors` maps field paths to reasons."""

    def __init__(self, errors: Mapping[str, str] | str):
        self.errors = {"*": errors} if isinstance(errors, str) else dict(errors)
        super().__init__("; ".join(f"{k}: {v}" for k, v in self.errors.items()))


# ── the set and its release ───────────────────────────────────────────────────


def schema_of(aset: AnnotationSet):
    from apps.warp.core import warp_adapter, warp_snapshot

    return warp_adapter.open_schema(warp_snapshot.load(commit=aset.warp_commit))


@transaction.atomic
def open_set(assignment: Assignment, user) -> AnnotationSet:
    """The assignment's set, made on first open against the project's release
    and the document's converted text. Raises NotReady while the text is not."""
    existing = AnnotationSet.objects.filter(assignment=assignment).first()
    if existing:
        return existing
    document = assignment.document
    # Asking makes an abstract's text at once and queues a PDF's conversion,
    # without wiping an existing failure on page reload.
    document_text.request(document, actor=user, retry_failed=False)
    current = document_text.current(document)
    if current is None:
        raise NotReady(document.pk)
    aset = AnnotationSet.objects.create(
        assignment=assignment,
        document_text=current,
        warp_commit=pins.commit_for(assignment.project),
    )
    emit(
        user,
        "annotation.set.open",
        "AnnotationSet",
        aset.pk,
        {"assignment": assignment.pk, "warp_commit": aset.warp_commit},
    )
    if assignment.status == Assignment.STATUS_ASSIGNED:
        assignment.status = Assignment.STATUS_IN_PROGRESS
        assignment.save(update_fields=["status"])
    return aset


def _next_handle(aset: AnnotationSet, prefix: str) -> str:
    locked = AnnotationSet.objects.select_for_update().get(pk=aset.pk)
    locked.last_handle += 1
    locked.save(update_fields=["last_handle"])
    aset.last_handle = locked.last_handle
    return f"{prefix}{locked.last_handle}"


def handles(aset: AnnotationSet, schema) -> dict[str, list[str]]:
    """What each kind of reference may name in this set: its nodes, its
    statements, the source document, the source's authors, and its supporting
    records by what they are (a criteria set, a site, an agent ...)."""
    found: dict[str, list[str]] = {
        "node": list(aset.nodes.values_list("handle", flat=True)),
        "document": [DOCUMENT_HANDLE],
        "agent": [a["id"] for a in fragments.source(aset)["authors"]],
    }
    statements = list(aset.statements.values_list("handle", flat=True))
    found["statement"] = statements
    found["proposition"] = list(statements)
    collections = {c.name: c for c in schema.supporting}
    for record in aset.records.all():
        collection = collections.get(record.collection)
        if collection is None:
            continue
        target = schema.reference_target(collection.class_name)
        found.setdefault(target, []).append(record.handle)
    return found


def referenced(aset: AnnotationSet, *, besides: Any = None) -> set[str]:
    """Every handle a statement, node definition or record of the set names."""
    named: set[str] = set()
    for statement in aset.statements.all():
        if statement != besides:
            named |= fragments.strings(statement.record)
    for node in aset.nodes.all():
        if node != besides:
            named |= fragments.strings(node.definition or {})
    for record in aset.records.all():
        if record != besides:
            named |= fragments.strings(record.record)
    return named


def _spans(aset: AnnotationSet, user, span_ids: Iterable[int] | None):
    if span_ids is None:
        return None
    ids = [int(i) for i in span_ids]
    spans = list(
        TextSpan.objects.filter(
            pk__in=ids, document_text=aset.document_text, created_by=user
        )
    )
    if len(spans) != len(set(ids)):
        raise Invalid({"spans": "a span is not one of yours in this document's text"})
    return spans


# ── statements ───────────────────────────────────────────────────────────────


def statement_fields(schema, group_name: str):
    try:
        group = schema.group(group_name)
    except KeyError:
        raise Invalid({"group": f"no group {group_name!r} in this WARP release"})
    return group, formspec.statement_form(schema, group)


def bind_statement(aset, schema, group_name: str, data: Mapping[str, Any]):
    group, fields = statement_fields(schema, group_name)
    bound = binding.bind(
        schema,
        group.statement_class,
        data,
        handles=handles(aset, schema),
        fields=fields,
    )
    if bound.errors:
        raise Invalid(bound.errors)
    return group, bound.record


@transaction.atomic
def create_statement(
    aset: AnnotationSet, user, group_name: str, data, span_ids
) -> Statement:
    schema = schema_of(aset)
    group, record = bind_statement(aset, schema, group_name, data)
    spans = _spans(aset, user, span_ids) or []
    if not spans:
        raise Invalid({"spans": "select the text the statement is made from"})
    statement = Statement.objects.create(
        annotation_set=aset,
        handle=_next_handle(aset, "@s"),
        group=group.name,
        predicate=str(record.get("predicate", "")),
        record=record,
        created_by=user,
    )
    statement.spans.set(spans)
    gaps.link_manual(statement, user)
    check_statement(statement, schema)
    emit(
        user,
        "annotation.statement.create",
        "Statement",
        statement.pk,
        {"handle": statement.handle, "group": group.name, "record": record},
    )
    return statement


@transaction.atomic
def update_statement(statement: Statement, user, data, span_ids=None) -> Statement:
    """Rebind a statement. Editing a complete statement makes it a draft again;
    a reviewed or gold statement is the reviewer's and is returned first."""
    if statement.status in (Statement.STATUS_REVIEWED, Statement.STATUS_GOLD):
        raise Invalid("a reviewed statement must be returned before it is edited")
    aset = statement.annotation_set
    schema = schema_of(aset)
    _, record = bind_statement(aset, schema, statement.group, data)
    spans = _spans(aset, user, span_ids)
    before = {"record": statement.record, "status": statement.status}
    statement.record = record
    statement.predicate = str(record.get("predicate", ""))
    statement.status = Statement.STATUS_DRAFT
    statement.completed_at = None
    statement.save()
    if spans is not None:
        if not spans:
            raise Invalid({"spans": "a statement needs the text it is made from"})
        statement.spans.set(spans)
    gaps.link_manual(statement, user)
    check_statement(statement, schema)
    emit(
        user,
        "annotation.statement.update",
        "Statement",
        statement.pk,
        {"before": before, "after": {"record": record, "status": statement.status}},
    )
    return statement


@transaction.atomic
def delete_statement(statement: Statement, user) -> None:
    aset = statement.annotation_set
    if statement.handle in referenced(aset, besides=statement):
        raise Invalid("another statement or record refers to this statement")
    emit(
        user,
        "annotation.statement.delete",
        "Statement",
        statement.pk,
        {
            "handle": statement.handle,
            "group": statement.group,
            "record": statement.record,
        },
    )
    statement.delete()


def check_statement(statement: Statement, schema=None) -> dict[str, Any]:
    """LinkML, unknown-field and identifier checks of the statement with what
    it reaches, as a fragment; saved on the statement and returned."""
    aset = statement.annotation_set
    schema = schema or schema_of(aset)
    fragment = fragments.build(
        aset, schema, [statement], reach_only=True, created=fragments.CHECKED_AS_OF
    )
    checked = warp_fragment.check_fragment(
        schema,
        fragment,
        {"selected_terms": aset.selected_terms},
        fragments.source(aset),
        fragments.annotator(aset),
    )
    refused = [r["reason"] for r in fragment["refused"]]
    statement.validation = {
        "fragment_hash": fragments.fragment_hash(fragment),
        "warp_commit": aset.warp_commit,
        "valid": checked["valid"] is True and not refused,
        "linkml_valid": checked["linkml_valid"],
        "linkml_messages": checked["linkml_messages"],
        "unknown_fields": checked["unknown_fields"],
        "identifier_problems": checked["identifier_problems"],
        "refused": refused,
        "removed": fragment["removed"],
        "open_items": checked["open_items"],
        # The prototype terms it uses, each with the ecoskos release it was
        # chosen from.
        "prototype_terms": picker.recorded(aset.selected_terms, fragment),
        # Flagged gaps it uses (TODO:gap-<key>): a "partially grounded" label.
        "gaps": list(dict.fromkeys(gaps.keys_in(fragment))),
        "checked_at": timezone.now().isoformat(timespec="seconds"),
    }
    statement.save(update_fields=["validation", "updated_at"])
    return statement.validation


def check_is_current(statement: Statement, schema=None) -> bool:
    """Whether the saved check is of the statement as it now is."""
    if not statement.validation:
        return False
    aset = statement.annotation_set
    schema = schema or schema_of(aset)
    fragment = fragments.build(
        aset, schema, [statement], reach_only=True, created=fragments.CHECKED_AS_OF
    )
    return (
        statement.validation.get("fragment_hash") == fragments.fragment_hash(fragment)
        and statement.validation.get("warp_commit") == aset.warp_commit
    )


# Who may move a statement from one status to another.
ANNOTATOR, REVIEWER = "annotator", "reviewer"
TRANSITIONS = {
    (Statement.STATUS_DRAFT, Statement.STATUS_COMPLETE): (ANNOTATOR,),
    (Statement.STATUS_COMPLETE, Statement.STATUS_DRAFT): (ANNOTATOR, REVIEWER),
    (Statement.STATUS_COMPLETE, Statement.STATUS_REVIEWED): (REVIEWER,),
    (Statement.STATUS_REVIEWED, Statement.STATUS_GOLD): (REVIEWER,),
    (Statement.STATUS_REVIEWED, Statement.STATUS_DRAFT): (REVIEWER,),
    (Statement.STATUS_GOLD, Statement.STATUS_DRAFT): (REVIEWER,),
}


@transaction.atomic
def advance(statement: Statement, user, to: str, *, as_role: str) -> Statement:
    """Move a statement's status, as `as_role` (the view decides the role).
    Marking complete needs a current, passing check; nothing else does it."""
    needed = TRANSITIONS.get((statement.status, to))
    if needed is None:
        raise Invalid(f"a {statement.status} statement cannot become {to}")
    if as_role not in needed:
        raise Invalid(
            f"only a {' or '.join(needed)} moves a statement from {statement.status} to {to}"
        )
    if to == Statement.STATUS_COMPLETE:
        schema = schema_of(statement.annotation_set)
        if not check_is_current(statement, schema):
            check_statement(statement, schema)
        if not statement.validation.get("valid"):
            raise Invalid("the statement does not pass its check yet")
    before = statement.status
    now = timezone.now()
    statement.status = to
    if to == Statement.STATUS_COMPLETE:
        statement.completed_at = now
    elif to == Statement.STATUS_REVIEWED:
        statement.reviewed_by, statement.reviewed_at = user, now
    elif to == Statement.STATUS_GOLD:
        statement.adjudicated_by, statement.adjudicated_at = user, now
    else:
        statement.completed_at = None
    statement.save()
    emit(
        user,
        "annotation.statement.status",
        "Statement",
        statement.pk,
        {"handle": statement.handle, "from": before, "to": to, "as": as_role},
    )
    return statement


# ── nodes ────────────────────────────────────────────────────────────────────


def template_name(template: dict, labels: Mapping[str, str]) -> str:
    """A node's name from its template's pattern, `{var}` by each filler's label."""
    pattern = template.get("name") or template.get("title") or template["id"]
    return re.sub(r"\{(\w+)\}", lambda m: labels.get(m.group(1), m.group(0)), pattern)


def bind_definition(schema, aset, handle: str, data: Mapping[str, Any] | None):
    """A NodeDefinition from posted `definition__...` keys, or None when no
    template was chosen. Its template must be a node template of the release,
    and each filler one of the template's variables."""
    if not data or not data.get("definition__template"):
        return None
    templates = warp_identifiers.node_templates(schema)
    template_id = data["definition__template"]
    if template_id not in templates:
        raise Invalid(
            {"definition.template": f"{template_id!r} is not a node template"}
        )
    posted = {**data, "definition__node": handle}
    bound = binding.bind(
        schema,
        policy.NODE_DEFINITION_CLASS,
        posted,
        handles={**handles(aset, schema), "node": [handle]},
        prefix="definition",
    )
    if bound.errors:
        raise Invalid({f"definition.{k}": v for k, v in bound.errors.items()})
    names = {v["name"] for v in templates[template_id].get("vars") or []}
    for filler in bound.record.get("fillers") or []:
        if filler.get("var") not in names:
            raise Invalid(
                {"definition.fillers": f"{template_id} has no {filler.get('var')!r}"}
            )
    return bound.record


def _bind_node(aset, schema, data, handle):
    bound = binding.bind(schema, policy.NODE_CLASS, data, handles=handles(aset, schema))
    if bound.errors:
        raise Invalid(bound.errors)
    definition = bind_definition(schema, aset, handle, data)
    return bound.record, definition


@transaction.atomic
def create_node(aset: AnnotationSet, user, data, span_ids=None) -> Node:
    schema = schema_of(aset)
    handle = _next_handle(aset, "node:h")
    record, definition = _bind_node(aset, schema, data, handle)
    node = Node.objects.create(
        annotation_set=aset,
        handle=handle,
        name=record.get("name", ""),
        template=(definition or {}).get("template", ""),
        record=record,
        definition=definition,
        created_by=user,
    )
    spans = _spans(aset, user, span_ids)
    if spans:
        node.spans.set(spans)
    gaps.link_manual(node, user)
    emit(
        user,
        "annotation.node.create",
        "Node",
        node.pk,
        {"handle": handle, "record": record, "definition": definition},
    )
    return node


@transaction.atomic
def update_node(node: Node, user, data, span_ids=None) -> Node:
    aset = node.annotation_set
    schema = schema_of(aset)
    record, definition = _bind_node(aset, schema, data, node.handle)
    spans = _spans(aset, user, span_ids)
    before = {"record": node.record, "definition": node.definition}
    node.record, node.definition = record, definition
    node.name = record.get("name", "")
    node.template = (definition or {}).get("template", "")
    node.save()
    if spans is not None:
        node.spans.set(spans)
    gaps.link_manual(node, user)
    _recheck_users(aset, node.handle, schema)
    emit(
        user,
        "annotation.node.update",
        "Node",
        node.pk,
        {"before": before, "after": {"record": record, "definition": definition}},
    )
    return node


@transaction.atomic
def delete_node(node: Node, user) -> None:
    aset = node.annotation_set
    if node.handle in referenced(aset, besides=node):
        raise Invalid("a statement or record still refers to this node")
    emit(
        user,
        "annotation.node.delete",
        "Node",
        node.pk,
        {"handle": node.handle, "record": node.record, "definition": node.definition},
    )
    node.delete()


def _recheck_users(aset: AnnotationSet, handle: str, schema) -> None:
    """A changed node or record changes the statements that reach it: their
    checks are redone, and a complete one becomes a draft again."""
    for statement in aset.statements.all():
        if handle in fragments.strings(statement.record):
            if statement.status == Statement.STATUS_COMPLETE:
                statement.status, statement.completed_at = Statement.STATUS_DRAFT, None
                statement.save(update_fields=["status", "completed_at", "updated_at"])
            check_statement(statement, schema)


# ── supporting records ───────────────────────────────────────────────────────


def collection_of(schema, name: str):
    for collection in schema.supporting:
        if collection.name == name:
            return collection
    raise Invalid({"collection": f"no collection {name!r} in this WARP release"})


def _label(record: Mapping[str, Any]) -> str:
    for key in ("name", "label", "title", "version", "description"):
        if isinstance(record.get(key), str) and record[key].strip():
            return record[key].strip()[:500]
    return ""


@transaction.atomic
def create_record(
    aset: AnnotationSet, user, collection_name: str, data
) -> SupportingRecord:
    schema = schema_of(aset)
    collection = collection_of(schema, collection_name)
    bound = binding.bind(
        schema, collection.class_name, data, handles=handles(aset, schema)
    )
    if bound.errors:
        raise Invalid(bound.errors)
    if collection.node_keyed:
        handle = bound.record.get(collection.key)
        if not handle:
            raise Invalid({collection.key: "is required"})
        if aset.records.filter(collection=collection.name, handle=handle).exists():
            raise Invalid({collection.key: "that node already has one"})
    else:
        handle = _next_handle(aset, "@r")
    made = SupportingRecord.objects.create(
        annotation_set=aset,
        collection=collection.name,
        handle=handle,
        label=_label(bound.record),
        record=bound.record,
        created_by=user,
    )
    emit(
        user,
        "annotation.record.create",
        "SupportingRecord",
        made.pk,
        {"collection": collection.name, "handle": handle, "record": bound.record},
    )
    return made


@transaction.atomic
def update_record(made: SupportingRecord, user, data) -> SupportingRecord:
    aset = made.annotation_set
    schema = schema_of(aset)
    collection = collection_of(schema, made.collection)
    bound = binding.bind(
        schema, collection.class_name, data, handles=handles(aset, schema)
    )
    if bound.errors:
        raise Invalid(bound.errors)
    if collection.node_keyed and bound.record.get(collection.key) != made.handle:
        raise Invalid({collection.key: "a record keyed by its node keeps its node"})
    before = made.record
    made.record, made.label = bound.record, _label(bound.record)
    made.save()
    _recheck_users(aset, made.handle, schema)
    emit(
        user,
        "annotation.record.update",
        "SupportingRecord",
        made.pk,
        {"before": before, "after": bound.record},
    )
    return made


@transaction.atomic
def delete_record(made: SupportingRecord, user) -> None:
    aset = made.annotation_set
    # A record keyed by its node (a site's definition, say) is named through
    # the node, which stays; any other record must not be named any more.
    keyed_by_node = aset.nodes.filter(handle=made.handle).exists()
    if not keyed_by_node and made.handle in referenced(aset, besides=made):
        raise Invalid("a statement or record still refers to this record")
    emit(
        user,
        "annotation.record.delete",
        "SupportingRecord",
        made.pk,
        {"collection": made.collection, "handle": made.handle, "record": made.record},
    )
    made.delete()


# ── terms ────────────────────────────────────────────────────────────────────


@transaction.atomic
def select_term(aset: AnnotationSet, user, term: Mapping[str, Any]) -> None:
    """Record a term the annotator chose from a lookup, so a slot may hold it.
    A prototype term's IRI and release version come from the database."""
    entry = {k: term.get(k) for k in ("id", "label", "source", "target") if term.get(k)}
    if not entry.get("id"):
        raise Invalid({"term": "a term needs its identifier"})
    curie = picker.curie_of(str(entry["id"]))
    if curie:
        try:
            entry = {
                **picker.selection(curie, str(entry["id"])),
                **{"target": entry.get("target")},
            }
        except LookupError as exc:
            raise Invalid({"term": str(exc)})
        entry = {k: v for k, v in entry.items() if v}
    if entry not in aset.selected_terms:
        aset.selected_terms = [*aset.selected_terms, entry]
        aset.save(update_fields=["selected_terms", "updated_at"])
        emit(user, "annotation.term.select", "AnnotationSet", aset.pk, entry)


def flag_gap(aset: AnnotationSet, user, data: Mapping[str, Any]):
    """An annotator's one-click flag on a term slot no term fits. Returns the
    flag; the form puts its placeholder in the slot, and saving the node or
    statement ties the flag to it (gaps.link_manual)."""
    try:
        found = terms.target(schema_of(aset), str(data.get("target") or ""))
    except LookupError as exc:
        raise Invalid({"target": str(exc)})
    try:
        return gaps.flag(
            user=user,
            workflow="manual",
            assignment=aset.assignment,
            slot_path=found.path,
            slot_type=found.as_dict(),
            phrase=str(data.get("phrase") or ""),
            note=str(data.get("note") or ""),
            searches=data.get("searches") or [],
            candidates=data.get("candidates") or [],
        )
    except ValueError as exc:
        raise Invalid({"phrase": str(exc)})


@transaction.atomic
def curate(owner, user, *, record, definition=None, terms_chosen=(), why=""):
    """A curator's change to a node or statement, deciding its gap flags
    (apps.ecoskos.curation, which keeps the before and after to undo it).
    The values are already decided (terms, a node definition, or the original
    restored); the statement checks run again, and a complete statement that
    reaches the change becomes a draft, as with any edit."""
    aset = owner.annotation_set
    schema = schema_of(aset)
    for term in terms_chosen:
        select_term(aset, user, term)
    kind = owner.__class__.__name__
    before = {"record": owner.record, "definition": getattr(owner, "definition", None)}
    owner.record = record
    if kind == "Node":
        owner.definition = definition
        owner.template = (definition or {}).get("template", "")
    owner.save()
    gaps.link_manual(owner, user)
    if kind == "Node":
        _recheck_users(aset, owner.handle, schema)
    else:
        if owner.status == Statement.STATUS_COMPLETE:
            owner.status, owner.completed_at = Statement.STATUS_DRAFT, None
            owner.save(update_fields=["status", "completed_at", "updated_at"])
        check_statement(owner, schema)
    emit(
        user,
        f"annotation.{kind.lower()}.curate",
        kind,
        owner.pk,
        {
            "why": why,
            "before": before,
            "after": {"record": record, "definition": definition},
        },
    )
    return owner


@transaction.atomic
def renotate(owner, user, *, record, definition=None, why=""):
    """A change of notation only: the same terms written another way (a
    prototype term's placeholder as its `ecoskos:` CURIE, apps.ecoskos.sync).
    The statements it reaches are checked again and keep their status, since
    what they say is unchanged; a change after which a passing check fails is
    refused (Invalid) and nothing is kept."""
    aset = owner.annotation_set
    schema = schema_of(aset)
    kind = owner.__class__.__name__
    if kind == "Node":
        reached = [
            s
            for s in aset.statements.all()
            if owner.handle in fragments.strings(s.record)
        ]
    else:
        reached = [owner]
    passing = {s.pk for s in reached if (s.validation or {}).get("valid")}
    before = {"record": owner.record, "definition": getattr(owner, "definition", None)}
    owner.record = record
    if kind == "Node":
        owner.definition = definition
    owner.save()
    broken = [
        s.handle
        for s in reached
        if not check_statement(s, schema)["valid"] and s.pk in passing
    ]
    if broken:
        raise Invalid(
            {"renotate": f"{', '.join(broken)} would no longer pass its check"}
        )
    emit(
        user,
        f"annotation.{kind.lower()}.renotate",
        kind,
        owner.pk,
        {
            "why": why,
            "before": before,
            "after": {"record": record, "definition": definition},
        },
    )
    return owner


# ── the assignment ───────────────────────────────────────────────────────────


def submission_issues(aset: AnnotationSet) -> list[str]:
    """What a reviewer should know about a submitted set. Submission is not
    blocked by them: the reviewer decides."""
    statements = list(aset.statements.all())
    issues = []
    if not statements:
        issues.append("no statements")
    for statement in statements:
        if not (statement.validation or {}).get("valid"):
            issues.append(f"{statement.handle} does not pass its check")
        elif statement.status == Statement.STATUS_DRAFT:
            issues.append(f"{statement.handle} is still a draft")
    return issues


@transaction.atomic
def submit(aset: AnnotationSet, user) -> list[str]:
    """Hand the set to review; WARP's checks of the whole set are queued."""
    from apps.projects.models import WorkSession
    from apps.projects.sessions import close_session

    from . import checking

    assignment = Assignment.objects.select_for_update().get(pk=aset.assignment_id)
    issues = submission_issues(aset)
    for session in WorkSession.objects.filter(
        assignment=assignment, ended_at__isnull=True
    ):
        close_session(session)
    before = assignment.status
    assignment.status = Assignment.STATUS_SUBMITTED
    assignment.validation_issues = issues
    assignment.has_validation_issues = bool(issues)
    assignment.save(
        update_fields=["status", "validation_issues", "has_validation_issues"]
    )
    checking.request(aset)
    emit(
        user,
        "assignment.submit",
        "Assignment",
        assignment.pk,
        {"from": before, "to": assignment.status, "issues": issues},
    )
    return issues


# ── moving to another release ────────────────────────────────────────────────


def form_data(
    schema, kind: str, key: str, record: Mapping[str, Any], definition=None
) -> dict[str, str]:
    """A node (`kind` "nodes"), supporting record ("collection", `key` its
    collection) or statement ("group", `key` its group) as the form data the
    functions above take. Raises Invalid when the release lacks the key."""
    if kind == "nodes":
        data = binding.flatten(schema, policy.NODE_CLASS, record)
        definition = definition or {}
        if definition.get("template"):
            data["definition__template"] = definition["template"]
            for i, filler in enumerate(definition.get("fillers") or []):
                data[f"definition__fillers__{i}__var"] = filler["var"]
                data[f"definition__fillers__{i}__value"] = filler["value"]
            # The node, template and fillers are posted as such; the rest
            # (refinements) as NodeDefinition's own fields.
            rest = {
                k: v
                for k, v in definition.items()
                if k not in policy.NODE_DEFINITION_OWN
            }
            data.update(
                {
                    f"definition__{k}": v
                    for k, v in binding.flatten(
                        schema, policy.NODE_DEFINITION_CLASS, rest
                    ).items()
                }
            )
        return data
    if kind == "collection":
        return binding.flatten(schema, collection_of(schema, key).class_name, record)
    group, fields = statement_fields(schema, key)
    return binding.flatten(schema, group.statement_class, record, fields)


def bind_errors(
    aset, schema, kind: str, key: str, data, known, handle: str = "node:h0"
) -> dict[str, str]:
    """What binding `data` as its form would refuse; nothing is written."""
    try:
        if kind == "nodes":
            bound = binding.bind(schema, policy.NODE_CLASS, data, handles=known)
            errors = dict(bound.errors)
            try:
                bind_definition(schema, aset, handle, data)
            except Invalid as invalid:
                errors.update(invalid.errors)
            return errors
        if kind == "collection":
            collection = collection_of(schema, key)
            return dict(
                binding.bind(schema, collection.class_name, data, handles=known).errors
            )
        group, fields = statement_fields(schema, key)
        return dict(
            binding.bind(
                schema, group.statement_class, data, handles=known, fields=fields
            ).errors
        )
    except Invalid as invalid:
        return invalid.errors


def rebinding_problems(aset: AnnotationSet, schema) -> list[str]:
    """What of the set another release (`schema`) would refuse: each node,
    record and statement bound again as its form would post it."""
    known = handles(aset, schema)
    rows = (
        [("nodes", "", n.handle, n.record, n.definition) for n in aset.nodes.all()]
        + [
            ("collection", r.collection, r.handle, r.record, None)
            for r in aset.records.all()
        ]
        + [("group", s.group, s.handle, s.record, None) for s in aset.statements.all()]
    )
    problems = []
    for kind, key, handle, record, definition in rows:
        try:
            data = form_data(schema, kind, key, record, definition)
            errors = bind_errors(aset, schema, kind, key, data, known, handle)
        except Invalid as invalid:
            errors = invalid.errors
        problems += [
            f"{handle}: {reason}" if field == "*" else f"{handle} {field}: {reason}"
            for field, reason in errors.items()
        ]
    return problems


@transaction.atomic
def move_release(aset: AnnotationSet, commit: str, user) -> None:
    """Move the set to another approved release: every statement is checked
    again against it and WARP's checks of the whole set are queued. Statuses
    stay; an export still refuses any statement that no longer passes."""
    from . import checking

    before = aset.warp_commit
    aset.warp_commit = commit
    aset.save(update_fields=["warp_commit", "updated_at"])
    schema = schema_of(aset)
    for statement in aset.statements.all():
        check_statement(statement, schema)
    checking.request(aset)
    emit(
        user,
        "annotation.release.move",
        "AnnotationSet",
        aset.pk,
        {"from": before, "to": commit},
    )


DECISIONS = {
    "reviewed": Assignment.STATUS_REVIEWED,
    "returned": Assignment.STATUS_RETURNED,
}


@transaction.atomic
def decide(assignment: Assignment, user, decision: str, note: str = "") -> None:
    """A reviewer marks a submitted assignment reviewed, or returns it."""
    if decision not in DECISIONS:
        raise Invalid(f"unknown decision {decision!r}")
    assignment = Assignment.objects.select_for_update().get(pk=assignment.pk)
    if assignment.status != Assignment.STATUS_SUBMITTED:
        raise Invalid("only a submitted assignment is reviewed or returned")
    assignment.status = DECISIONS[decision]
    assignment.save(update_fields=["status"])
    emit(
        user,
        "assignment.review" if decision == "reviewed" else "assignment.return",
        "Assignment",
        assignment.pk,
        {
            "from": Assignment.STATUS_SUBMITTED,
            "to": assignment.status,
            "note": note[:2000],
        },
    )
