"""The manual WARP annotation pages.

One page per assignment (AnnotateView): the document's converted text, where
the annotator selects passages, beside a panel of the set's statements, nodes
and supporting records. Forms are drawn from the set's WARP release
(apps/warp/core/formspec.py via forms.tree) and swapped in by HTMX; every
write goes through services.py. Nothing here names a predicate group.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.views import View

from apps.documents.models import TextSpan
from apps.projects.models import (
    Assignment,
    Document,
    Project,
    ProjectMembership,
    Workflow,
)
from apps.projects.policies import assignment_is_editable, require_annotation_assignment
from apps.projects.services import return_notes
from apps.projects.sessions import open_session
from apps.warp import terms
from apps.warp.core import binding, formspec, policy, warp_identifiers

from . import checking, forms, fragments, graph, services, workbook
from .models import AnnotationSet, Node, Statement, SupportingRecord

CHANGED = "loom-set-changed"  # the HX-Trigger event the panel reloads on


# ── access ───────────────────────────────────────────────────────────────────


def _is_reviewer(project, user) -> bool:
    return user.is_superuser or project.member_role(user) in (
        ProjectMembership.ROLE_ADMIN,
        ProjectMembership.ROLE_REVIEWER,
    )


def _set(request, set_pk, *, write=False) -> AnnotationSet:
    """The set, if the user annotates it (and may still change it, for a
    write) or reviews its project (reading only)."""
    aset = get_object_or_404(
        AnnotationSet.objects.select_related(
            "assignment__project", "assignment__document", "document_text"
        ),
        pk=set_pk,
    )
    assignment = aset.assignment
    mine = assignment.annotator_id == request.user.pk
    if write:
        if not mine:
            raise PermissionDenied("Only the annotator changes this annotation.")
        if not assignment_is_editable(assignment):
            raise PermissionDenied(
                "Submitted or reviewed annotations are read-only unless returned."
            )
    elif not (mine or _is_reviewer(assignment.project, request.user)):
        raise PermissionDenied
    return aset


def _changed(response: HttpResponse) -> HttpResponse:
    response["HX-Trigger"] = CHANGED
    return response


def _posted(request) -> dict[str, str]:
    return {k: v for k, v in request.POST.items() if k not in ("csrfmiddlewaretoken",)}


# ── what references can name ─────────────────────────────────────────────────


def references(aset: AnnotationSet, schema) -> dict[str, list[tuple[str, str]]]:
    """services.handles, each with a label to show."""
    names: dict[str, str] = {n.handle: n.name for n in aset.nodes.all()}
    names[services.DOCUMENT_HANDLE] = aset.assignment.document.title
    for author in fragments.source(aset)["authors"]:
        names[author["id"]] = author.get("name") or author["id"]
    nodes = dict(names)
    for statement in aset.statements.all():
        names[statement.handle] = statement_label(statement, nodes)
    for record in aset.records.all():
        names.setdefault(record.handle, record.label or record.handle)
    return {
        target: [(h, names.get(h, h)) for h in found]
        for target, found in services.handles(aset, schema).items()
    }


def statement_label(statement: Statement, nodes: dict[str, str]) -> str:
    """`@s1 Causal: nitrogen addition causes grass biomass`."""
    record = statement.record
    parts = [
        nodes.get(record.get("subject"), record.get("subject")),
        statement.predicate,
        nodes.get(record.get("object"), record.get("object")),
    ]
    text = " ".join(str(p) for p in parts if p)
    return f"{statement.handle} {formspec.label(statement.group)}: {text}"


# ── the text pane ────────────────────────────────────────────────────────────


def marked_text(text: str, spans) -> str:
    """The text as HTML, each span's characters in a <mark>. No whitespace is
    added: span-select.js counts characters over the element's text nodes."""
    spans = [s for s in spans if 0 <= s.start_char < s.end_char <= len(text)]
    cuts = sorted(
        {0, len(text), *(s.start_char for s in spans), *(s.end_char for s in spans)}
    )
    out = []
    for start, end in zip(cuts, cuts[1:]):
        covering = [s.pk for s in spans if s.start_char <= start and end <= s.end_char]
        piece = escape(text[start:end])
        if covering:
            pks = " ".join(map(str, covering))
            out.append(
                f'<mark class="span-highlight" data-span-pks="{pks}">{piece}</mark>'
            )
        else:
            out.append(piece)
    return mark_safe("".join(out))


def my_spans(aset: AnnotationSet, user):
    return TextSpan.objects.filter(
        document_text=aset.document_text, created_by=user
    ).order_by("start_char")


# ── the page ─────────────────────────────────────────────────────────────────


class AnnotateView(LoginRequiredMixin, View):
    def get(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        document = get_object_or_404(Document, pk=doc_pk, project=project)
        assignment = require_annotation_assignment(document, request.user)
        try:
            aset = services.open_set(assignment, request.user)
        except services.NotReady:
            from apps.documents import text as document_text

            return render(
                request,
                "annotation/preparing.html",
                {
                    "project": project,
                    "document": document,
                    "doc_text": document_text.state(document),
                },
            )
        schema = services.schema_of(aset)
        editable = assignment_is_editable(assignment)
        return render(
            request,
            "annotation/annotate.html",
            {
                "project": project,
                "document": document,
                "assignment": assignment,
                "aset": aset,
                "editable": editable,
                "session": open_session(assignment, request.user) if editable else None,
                "return_note": return_notes([assignment]).get(assignment.pk),
                "text": marked_text(
                    aset.document_text.canonical_text, my_spans(aset, request.user)
                ),
                "groups": [
                    {
                        "name": g.name,
                        "label": formspec.label(g.name),
                        "description": schema.class_description(g.statement_class),
                    }
                    for g in schema.groups
                ],
                **panel_context(aset, schema),
                **check_context(request, aset),
            },
        )

    def post(self, request, pk, doc_pk):
        """Explicit retry when PDF conversion failed on preparing.html."""
        from apps.documents import text as document_text

        project = get_object_or_404(Project, pk=pk)
        document = get_object_or_404(Document, pk=doc_pk, project=project)
        require_annotation_assignment(document, request.user)
        document_text.request(document, actor=request.user, retry_failed=True)
        return redirect("annotate", pk=pk, doc_pk=doc_pk)


def panel_context(aset: AnnotationSet, schema) -> dict:
    from apps.warp.core import hints as warp_hints

    by_group: dict[str, list] = {}
    nodes = {n.handle: n.name for n in aset.nodes.all()}
    for statement in aset.statements.all():
        statement.label = statement_label(statement, nodes).split(": ", 1)[-1]
        by_group.setdefault(statement.group, []).append(statement)
    collections = []
    records = list(aset.records.all())
    hidden = set(warp_hints.load().get("annotation_hidden_collections") or ())
    for collection in schema.supporting:
        items = [r for r in records if r.collection == collection.name]
        if collection.name in hidden and not items:
            continue
        collections.append(
            {
                "name": collection.name,
                "label": formspec.label(collection.name),
                "records": items,
            }
        )
    return {
        "statement_groups": [
            {"label": formspec.label(name), "statements": items}
            for name, items in by_group.items()
        ],
        "nodes": list(aset.nodes.all()),
        "collections": collections,
    }


class PanelView(LoginRequiredMixin, View):
    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        return render(
            request,
            "annotation/_panel.html",
            {
                "aset": aset,
                "editable": aset.assignment.annotator_id == request.user.pk
                and assignment_is_editable(aset.assignment),
                **panel_context(aset, services.schema_of(aset)),
            },
        )


# ── forms ────────────────────────────────────────────────────────────────────


def _form(
    request,
    aset,
    *,
    title,
    action,
    fields,
    values,
    errors,
    spans=None,
    chosen_spans=(),
    delete_url=None,
    extra=None,
    notes=None,
    status=200,
):
    schema = services.schema_of(aset)
    widgets = forms.tree(fields, values, errors)
    required, more = forms.split(widgets)
    assignment = aset.assignment
    return render(
        request,
        "annotation/_form.html",
        {
            "aset": aset,
            "title": title,
            "action": action,
            "required": required,
            "more": more,
            "more_open": any(w.filled or w.error for w in more),
            "general_errors": forms.unplaced(errors, widgets),
            "refs": references(aset, schema),
            "spans": spans,
            "chosen_spans": {int(s) for s in chosen_spans},
            "delete_url": delete_url,
            "extra": extra,
            "notes": notes or [],
            "terms_url": reverse("annotation-terms", args=[aset.pk]),
            "editable": assignment.annotator_id == request.user.pk
            and assignment_is_editable(assignment),
        },
        status=status,
    )


def _closed(message: str) -> HttpResponse:
    return _changed(
        HttpResponse(f'<p class="form-done" role="status">{escape(message)}</p>')
    )


class StatementFormView(LoginRequiredMixin, View):
    """A new statement of a group (`group`), or an existing one (`pk`)."""

    def _context(self, request, set_pk, group=None, pk=None, write=False):
        aset = _set(request, set_pk, write=write)
        statement = None
        if pk is not None:
            statement = get_object_or_404(Statement, pk=pk, annotation_set=aset)
            group = statement.group
        schema = services.schema_of(aset)
        try:
            found, fields = services.statement_fields(schema, group)
        except services.Invalid:
            raise Http404
        return aset, statement, found, fields

    def _render(self, request, aset, statement, group, fields, values, errors, chosen):
        schema = services.schema_of(aset)
        if statement is None:
            action = reverse("annotation-statement-new", args=[aset.pk, group.name])
            title = f"New {formspec.label(group.name).lower()} statement"
        else:
            action = reverse("annotation-statement", args=[aset.pk, statement.pk])
            title = f"{statement.handle} · {formspec.label(group.name)}"
        rules = schema.class_description(group.statement_class)
        return _form(
            request,
            aset,
            title=title,
            action=action,
            fields=fields,
            values=values,
            errors=errors,
            spans=my_spans(aset, request.user),
            chosen_spans=chosen,
            delete_url=(
                reverse("annotation-statement-delete", args=[aset.pk, statement.pk])
                if statement
                else None
            ),
            extra={"statement": statement},
            notes=[rules] if rules else [],
        )

    def get(self, request, set_pk, group=None, pk=None):
        aset, statement, found, fields = self._context(request, set_pk, group, pk)
        schema = services.schema_of(aset)
        if statement is not None:
            values = binding.flatten(
                schema, found.statement_class, statement.record, fields
            )
            chosen = statement.spans.values_list("pk", flat=True)
        else:
            values, chosen = {}, [s for s in request.GET.getlist("span") if s.isdigit()]
        return self._render(request, aset, statement, found, fields, values, {}, chosen)

    def post(self, request, set_pk, group=None, pk=None):
        aset, statement, found, fields = self._context(
            request, set_pk, group, pk, write=True
        )
        data, chosen = _posted(request), request.POST.getlist("spans")
        try:
            if statement is None:
                made = services.create_statement(
                    aset, request.user, found.name, data, chosen
                )
            else:
                made = services.update_statement(statement, request.user, data, chosen)
        except services.Invalid as invalid:
            return self._render(
                request, aset, statement, found, fields, data, invalid.errors, chosen
            )
        return _changed(
            render(
                request,
                "annotation/_check.html",
                {"aset": aset, "statement": made, "saved": True, "editable": True},
            )
        )


class StatementDeleteView(LoginRequiredMixin, View):
    def post(self, request, set_pk, pk):
        aset = _set(request, set_pk, write=True)
        statement = get_object_or_404(Statement, pk=pk, annotation_set=aset)
        try:
            services.delete_statement(statement, request.user)
        except services.Invalid as invalid:
            return HttpResponse(f'<p class="form-error">{escape(invalid)}</p>')
        return _closed(f"{statement.handle} deleted.")


class StatementStatusView(LoginRequiredMixin, View):
    """The annotator marks a statement complete or reopens it."""

    def post(self, request, set_pk, pk):
        aset = _set(request, set_pk, write=True)
        statement = get_object_or_404(Statement, pk=pk, annotation_set=aset)
        try:
            services.advance(
                statement,
                request.user,
                request.POST.get("to", ""),
                as_role=services.ANNOTATOR,
            )
            message = ""
        except services.Invalid as invalid:
            message = "; ".join(invalid.errors.values())
        statement.refresh_from_db()
        return _changed(
            render(
                request,
                "annotation/_check.html",
                {
                    "aset": aset,
                    "statement": statement,
                    "message": message,
                    "editable": True,
                },
            )
        )


class StatementCheckView(LoginRequiredMixin, View):
    def get(self, request, set_pk, pk):
        aset = _set(request, set_pk)
        statement = get_object_or_404(Statement, pk=pk, annotation_set=aset)
        return render(
            request,
            "annotation/_check.html",
            {
                "aset": aset,
                "statement": statement,
                "editable": aset.assignment.annotator_id == request.user.pk
                and assignment_is_editable(aset.assignment),
            },
        )


# ── nodes ────────────────────────────────────────────────────────────────────


def _template_labels(aset, data) -> dict[str, str]:
    """Each filler's label: the one the form carried, or the chosen term's."""
    chosen = {t["id"]: t.get("label", "") for t in aset.selected_terms}
    labels = {}
    for key, var in data.items():
        if key.startswith("definition__fillers__") and key.endswith("__var"):
            stem = key[: -len("__var")]
            value = data.get(f"{stem}__value", "")
            labels[var] = (
                data.get(f"{stem}__label")
                or chosen.get(value)
                or value.removeprefix("TODO:")  # a placeholder names its thing
            )
    return labels


class NodeFormView(LoginRequiredMixin, View):
    """A new node (no `pk`) or an existing one; `?template=` redraws the form
    with that template's variables."""

    def _render(self, request, aset, node, values, errors, chosen=()):
        schema = services.schema_of(aset)
        templates = warp_identifiers.node_templates(schema)
        template_id = values.get("definition__template", "")
        template = templates.get(template_id)
        definition_fields = [
            f
            for f in formspec.form_spec(
                schema, policy.NODE_DEFINITION_CLASS, prefix="definition"
            )
            if f.name not in ("node", "template", "fillers")
        ]
        fillers = []
        if template:
            given = {
                values.get(f"definition__fillers__{i}__var"): i
                for i in range(len(values))
                if f"definition__fillers__{i}__var" in values
            }
            for i, var in enumerate(template.get("vars") or []):
                old = given.get(var["name"])
                fillers.append(
                    {
                        "index": i,
                        "var": var,
                        "value": (
                            values.get(f"definition__fillers__{old}__value", "")
                            if old is not None
                            else ""
                        ),
                        "label": (
                            values.get(f"definition__fillers__{old}__label", "")
                            if old is not None
                            else ""
                        ),
                        "target": f"template:{template_id}.{var['name']}",
                        "error": (
                            errors.get(f"definition.fillers[{old}].value", "")
                            if old is not None
                            else ""
                        ),
                    }
                )
        if node is None:
            action, title = reverse("annotation-node-new", args=[aset.pk]), "New node"
        else:
            action = reverse("annotation-node", args=[aset.pk, node.pk])
            title = f"{node.handle} · {node.name}"
        return _form(
            request,
            aset,
            title=title,
            action=action,
            fields=formspec.form_spec(schema, policy.NODE_CLASS),
            values=values,
            errors={k: v for k, v in errors.items() if not k.startswith("definition")},
            spans=my_spans(aset, request.user),
            chosen_spans=chosen,
            delete_url=(
                reverse("annotation-node-delete", args=[aset.pk, node.pk])
                if node
                else None
            ),
            extra={
                "node_form": True,
                "templates": sorted(
                    ((k, t.get("title") or k) for k, t in templates.items()),
                    key=lambda kv: kv[1].lower(),
                ),
                "template": template,
                "template_id": template_id,
                "fillers": fillers,
                "definition": forms.tree(
                    definition_fields,
                    values,
                    {k.removeprefix("definition."): v for k, v in errors.items()},
                    prefix="definition",
                ),
                "definition_errors": [
                    v
                    for k, v in errors.items()
                    if k.startswith("definition") and "fillers[" not in k
                ],
                "redraw_url": action,
            },
        )

    def get(self, request, set_pk, pk=None):
        aset = _set(request, set_pk)
        node = get_object_or_404(Node, pk=pk, annotation_set=aset) if pk else None
        schema = services.schema_of(aset)
        if "definition__template" in request.GET:  # a redraw keeps what was typed
            values = {
                k: v
                for k, v in request.GET.items()
                if k not in ("csrfmiddlewaretoken", "spans")
            }
            chosen = [s for s in request.GET.getlist("spans") if s.isdigit()]
        elif node is not None:
            values = binding.flatten(schema, policy.NODE_CLASS, node.record)
            if node.definition:
                flat = binding.flatten(
                    schema, policy.NODE_DEFINITION_CLASS, node.definition
                )
                values.update({f"definition__{k}": v for k, v in flat.items()})
            chosen = node.spans.values_list("pk", flat=True)
        else:
            values, chosen = {}, [s for s in request.GET.getlist("span") if s.isdigit()]
            if request.GET.get("name"):
                values["name"] = request.GET["name"]
        return self._render(request, aset, node, values, {}, chosen)

    def post(self, request, set_pk, pk=None):
        aset = _set(request, set_pk, write=True)
        node = get_object_or_404(Node, pk=pk, annotation_set=aset) if pk else None
        data = _posted(request)
        if not data.get("name") and data.get("definition__template"):
            template = warp_identifiers.node_templates(services.schema_of(aset)).get(
                data["definition__template"]
            )
            if template:
                data["name"] = services.template_name(
                    template, _template_labels(aset, data)
                )
        template = warp_identifiers.node_templates(services.schema_of(aset)).get(
            data.get("definition__template", "")
        )
        if template and not data.get("entity_type"):
            # The template says what kind of entity its nodes are, when the
            # release's node class has that slot and the value is allowed.
            kinds = {
                value
                for f in formspec.form_spec(services.schema_of(aset), policy.NODE_CLASS)
                if f.name == "entity_type"
                for value, _ in f.choices
            }
            if template.get("camo_entity_type") in kinds:
                data["entity_type"] = template["camo_entity_type"]
        chosen = request.POST.getlist("spans")
        try:
            if node is None:
                made = services.create_node(aset, request.user, data, chosen)
            else:
                made = services.update_node(node, request.user, data, chosen)
        except services.Invalid as invalid:
            return self._render(request, aset, node, data, invalid.errors, chosen)
        return _closed(f"Saved {made.handle} {made.name}.")


class NodeDeleteView(LoginRequiredMixin, View):
    def post(self, request, set_pk, pk):
        aset = _set(request, set_pk, write=True)
        node = get_object_or_404(Node, pk=pk, annotation_set=aset)
        try:
            services.delete_node(node, request.user)
        except services.Invalid as invalid:
            return HttpResponse(f'<p class="form-error">{escape(invalid)}</p>')
        return _closed(f"{node.handle} deleted.")


# ── supporting records ───────────────────────────────────────────────────────


class RecordFormView(LoginRequiredMixin, View):
    """A new record in a collection (`collection`), or an existing one (`pk`)."""

    def _collection(self, aset, name):
        try:
            return services.collection_of(services.schema_of(aset), name)
        except services.Invalid:
            raise Http404

    def _render(self, request, aset, collection, made, values, errors):
        schema = services.schema_of(aset)
        if made is None:
            action = reverse("annotation-record-new", args=[aset.pk, collection.name])
            title = f"New record: {formspec.label(collection.name).lower()}"
        else:
            action = reverse("annotation-record", args=[aset.pk, made.pk])
            title = f"{formspec.label(collection.name)} · {made.label or made.handle}"
        return _form(
            request,
            aset,
            title=title,
            action=action,
            fields=formspec.form_spec(schema, collection.class_name),
            values=values,
            errors=errors,
            delete_url=(
                reverse("annotation-record-delete", args=[aset.pk, made.pk])
                if made
                else None
            ),
            notes=[schema.class_description(collection.class_name)],
        )

    def get(self, request, set_pk, collection=None, pk=None):
        aset = _set(request, set_pk)
        made = None
        if pk is not None:
            made = get_object_or_404(SupportingRecord, pk=pk, annotation_set=aset)
            collection = made.collection
        found = self._collection(aset, collection)
        values = (
            binding.flatten(services.schema_of(aset), found.class_name, made.record)
            if made
            else {}
        )
        return self._render(request, aset, found, made, values, {})

    def post(self, request, set_pk, collection=None, pk=None):
        aset = _set(request, set_pk, write=True)
        made = None
        if pk is not None:
            made = get_object_or_404(SupportingRecord, pk=pk, annotation_set=aset)
            collection = made.collection
        found = self._collection(aset, collection)
        data = _posted(request)
        try:
            if made is None:
                saved = services.create_record(aset, request.user, found.name, data)
            else:
                saved = services.update_record(made, request.user, data)
        except services.Invalid as invalid:
            return self._render(request, aset, found, made, data, invalid.errors)
        return _closed(f"Saved {saved.label or saved.handle}.")


class RecordDeleteView(LoginRequiredMixin, View):
    def post(self, request, set_pk, pk):
        aset = _set(request, set_pk, write=True)
        made = get_object_or_404(SupportingRecord, pk=pk, annotation_set=aset)
        try:
            services.delete_record(made, request.user)
        except services.Invalid as invalid:
            return HttpResponse(f'<p class="form-error">{escape(invalid)}</p>')
        return _closed("Record deleted.")


# ── terms ────────────────────────────────────────────────────────────────────


class TermLookupView(LoginRequiredMixin, View):
    """GET ?target=&q=&online=0|1 → terms.lookup as JSON."""

    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        try:
            found = terms.lookup(
                services.schema_of(aset),
                request.GET.get("target", ""),
                request.GET.get("q", ""),
                online=request.GET.get("online") == "1",
            )
        except LookupError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse(found)


class TermSelectView(LoginRequiredMixin, View):
    """POST {id, label, source, target}: a term chosen from a lookup."""

    def post(self, request, set_pk):
        aset = _set(request, set_pk, write=True)
        try:
            services.select_term(aset, request.user, request.POST)
        except services.Invalid as invalid:
            return JsonResponse({"errors": invalid.errors}, status=400)
        return JsonResponse({"ok": True})


class GapFlagView(LoginRequiredMixin, View):
    """POST {target, phrase, note, searches, candidates}: flag a phrase no term
    fits. Returns the placeholder the slot holds until it is resolved."""

    def post(self, request, set_pk):
        aset = _set(request, set_pk, write=True)
        data = {key: request.POST.get(key, "") for key in ("target", "phrase", "note")}
        for key in ("searches", "candidates"):
            try:
                data[key] = json.loads(request.POST.get(key) or "[]")
            except ValueError:
                return JsonResponse({"errors": {key: "not JSON"}}, status=400)
        try:
            made = services.flag_gap(aset, request.user, data)
        except services.Invalid as invalid:
            return JsonResponse({"errors": invalid.errors}, status=400)
        return JsonResponse({"key": made.key, "placeholder": made.placeholder})


# ── WARP's checks of the whole set, submission, export ──────────────────────


def check_context(request, aset) -> dict:
    schema = services.schema_of(aset)
    return {
        "aset": aset,
        "check": aset.check_result or {},
        "running": aset.check_status
        in (AnnotationSet.CHECK_PENDING, AnnotationSet.CHECK_RUNNING),
        "current": checking.is_current(aset, schema) if aset.check_result else False,
        "can_request": aset.assignment.annotator_id == request.user.pk
        or _is_reviewer(aset.assignment.project, request.user),
    }


class SetCheckView(LoginRequiredMixin, View):
    """GET the state of WARP's checks of the set; POST asks for them again."""

    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        return render(
            request, "annotation/_set_check.html", check_context(request, aset)
        )

    def post(self, request, set_pk):
        aset = _set(request, set_pk)
        checking.request(aset, request.user)
        return render(
            request, "annotation/_set_check.html", check_context(request, aset)
        )


class SubmitView(LoginRequiredMixin, View):
    def post(self, request, set_pk):
        aset = _set(request, set_pk, write=True)
        issues = services.submit(aset, request.user)
        if issues:
            messages.warning(
                request,
                "Submitted for review. Your reviewer will see: "
                + "; ".join(issues[:5]),
            )
        else:
            messages.success(request, "Submitted for review.")
        return redirect("my-queue")


class ExportView(LoginRequiredMixin, View):
    """GET ?gold=1: the set's StatementSet, or why it cannot be written."""

    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        gold_only = request.GET.get("gold") == "1"
        try:
            payload, name = checking.export(
                aset,
                request.user,
                gold_only=gold_only,
                unresolved=request.GET.get("unresolved") == "1",
                replacements=request.GET.get("replacements") == "1",
            )
        except checking.ExportError as exc:
            return render(
                request,
                "annotation/export_refused.html",
                {
                    "aset": aset,
                    "error": exc,
                    "document": aset.assignment.document,
                    "project": aset.assignment.project,
                },
                status=409,
            )
        response = HttpResponse(payload, content_type="application/yaml")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response


class GraphView(LoginRequiredMixin, View):
    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        found = graph.payload(aset)
        return render(
            request,
            "annotation/_graph.html",
            {"aset": aset, "payload": found, "empty": not found["nodes"]},
        )


# ── workbook ─────────────────────────────────────────────────────────────────


def _upload_path(aset, sha256: str) -> Path:
    return (
        Path(settings.MEDIA_ROOT)
        / "annotation_imports"
        / str(aset.pk)
        / f"{sha256}.xlsx"
    )


class WorkbookExportView(LoginRequiredMixin, View):
    def get(self, request, set_pk):
        aset = _set(request, set_pk)
        payload, name = workbook.export(aset)
        response = HttpResponse(
            payload,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response


class WorkbookImportView(LoginRequiredMixin, View):
    """GET the upload form; POST a workbook to see what importing it does."""

    def _page(self, request, aset, **extra):
        return render(
            request,
            "annotation/workbook_import.html",
            {
                "aset": aset,
                "project": aset.assignment.project,
                "document": aset.assignment.document,
                **extra,
            },
        )

    def get(self, request, set_pk):
        return self._page(request, _set(request, set_pk, write=True))

    def post(self, request, set_pk):
        aset = _set(request, set_pk, write=True)
        upload = request.FILES.get("workbook")
        if upload is None:
            return self._page(request, aset, error="Choose a workbook to upload.")
        if upload.size > settings.MAX_WORKBOOK_UPLOAD_BYTES:
            return self._page(request, aset, error="That file is too large.")
        content = upload.read()
        planned = workbook.plan(aset, content)
        if planned.get("sha256"):
            path = _upload_path(aset, planned["sha256"])
            path.parent.mkdir(parents=True, exist_ok=True)
            for older in path.parent.glob("*.xlsx"):  # one waiting upload per set
                older.unlink(missing_ok=True)
            path.write_bytes(content)
        return self._page(request, aset, plan=planned)


class WorkbookApplyView(LoginRequiredMixin, View):
    def post(self, request, set_pk):
        aset = _set(request, set_pk, write=True)
        sha256 = request.POST.get("sha256", "")
        path = (
            _upload_path(aset, sha256)
            if re.fullmatch(r"[0-9a-f]{64}", sha256)
            else None
        )
        if path is None or not path.exists():
            messages.error(request, "Upload the workbook again: it is no longer here.")
            return redirect("annotation-workbook-import", aset.pk)
        try:
            done = workbook.apply(aset, request.user, path.read_bytes())
        except workbook.ImportRefused as refused:
            messages.error(request, f"Nothing was imported: {refused}")
            return redirect("annotation-workbook-import", aset.pk)
        path.unlink(missing_ok=True)
        counts = done["counts"]
        messages.success(
            request, f"Imported: {counts['add']} added, {counts['update']} updated."
        )
        assignment = aset.assignment
        return redirect("annotate", assignment.project_id, assignment.document_id)


# ── review ───────────────────────────────────────────────────────────────────

REVIEWABLE = (Assignment.STATUS_SUBMITTED, Assignment.STATUS_REVIEWED)


class ReviewDocumentView(LoginRequiredMixin, View):
    """Every manual annotation of a document, for a reviewer or admin: each
    statement as WARP renders it, its checks, and the review actions."""

    def get(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        document = get_object_or_404(Document, pk=doc_pk, project=project)
        if not _is_reviewer(project, request.user):
            raise PermissionDenied
        annotations = []
        for assignment in (
            Assignment.objects.filter(document=document, workflow=Workflow.MANUAL)
            .select_related("annotator")
            .order_by("annotator__username")
        ):
            aset = AnnotationSet.objects.filter(assignment=assignment).first()
            entry = {"assignment": assignment, "aset": aset, "statements": []}
            if aset is not None:
                nodes = {n.handle: n.name for n in aset.nodes.all()}
                by_statement = (aset.check_result or {}).get("by_statement") or {}
                for statement in aset.statements.prefetch_related("spans"):
                    statement.label = statement_label(statement, nodes)
                    statement.warp_messages = by_statement.get(statement.handle, [])
                    statement.rendering_current = checking.rendering_is_current(
                        statement
                    )
                    entry["statements"].append(statement)
                entry.update(check_context(request, aset))
            entry["reviewable"] = assignment.status in REVIEWABLE
            annotations.append(entry)
        return render(
            request,
            "annotation/review.html",
            {"project": project, "document": document, "annotations": annotations},
        )


def _reviewed_set(request, set_pk) -> AnnotationSet:
    aset = _set(request, set_pk)
    if not _is_reviewer(aset.assignment.project, request.user):
        raise PermissionDenied
    return aset


class ReviewStatementView(LoginRequiredMixin, View):
    """POST to=reviewed|gold|draft on one statement of a submitted set."""

    def post(self, request, set_pk, pk):
        aset = _reviewed_set(request, set_pk)
        statement = get_object_or_404(Statement, pk=pk, annotation_set=aset)
        message = ""
        if aset.assignment.status not in REVIEWABLE:
            message = "Statements are reviewed once the annotation is submitted."
        else:
            try:
                services.advance(
                    statement,
                    request.user,
                    request.POST.get("to", ""),
                    as_role=services.REVIEWER,
                )
            except services.Invalid as invalid:
                message = "; ".join(invalid.errors.values())
        statement.refresh_from_db()
        nodes = {n.handle: n.name for n in aset.nodes.all()}
        statement.label = statement_label(statement, nodes)
        statement.warp_messages = (
            (aset.check_result or {}).get("by_statement") or {}
        ).get(statement.handle, [])
        statement.rendering_current = checking.rendering_is_current(statement)
        return render(
            request,
            "annotation/_review_statement.html",
            {
                "aset": aset,
                "statement": statement,
                "message": message,
                "reviewable": True,
            },
        )


class ReviewDecisionView(LoginRequiredMixin, View):
    """POST decision=reviewed|returned on a submitted assignment."""

    def post(self, request, set_pk):
        aset = _reviewed_set(request, set_pk)
        assignment = aset.assignment
        try:
            services.decide(
                assignment,
                request.user,
                request.POST.get("decision", ""),
                request.POST.get("note", ""),
            )
            messages.success(request, "Decision recorded.")
        except services.Invalid as invalid:
            messages.error(request, "; ".join(invalid.errors.values()))
        return redirect(
            "review-document", assignment.project_id, assignment.document_id
        )
