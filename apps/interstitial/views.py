"""The interstitial workflow's screens and the JSON API its page calls.

The page is the former stand-alone tool's own review screen (plain JS, no build
step), served behind Loom's login. Its API keeps the tool's routes, scoped to
one assignment: `.../assignments/<pk>/api/documents/<identifier>/...`. Every
call goes through `services.perform`, which checks that the assignment may
still be edited and audits every change.
"""

from __future__ import annotations

import hashlib
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.audit.services import emit
from apps.ecoskos import export as ecoskos_export
from apps.interstitial.engine.paper_store import PaperNotFound
from apps.interstitial.engine.review_service import ServiceError
from apps.projects.models import AnnotationPass, Assignment, Workflow, WorkSession
from apps.projects.policies import assignment_is_editable
from apps.projects.services import return_notes
from apps.projects.sessions import close_session, open_session
from apps.warp import pins

from . import services
from .models import InterstitialPaper

EXPORTER_VERSION = "loom-interstitial-export/1"


def error_response(status, message=None):
    from http import HTTPStatus

    return JsonResponse({"error": message or HTTPStatus(status).phrase}, status=status)


def body_of(request) -> dict:
    try:
        value = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        raise ServiceError(400, "The request body is not JSON.")
    return value if isinstance(value, dict) else {}


def annotator_assignment(request, assignment_pk) -> Assignment:
    assignment = get_object_or_404(
        Assignment.objects.select_related("project", "document"), pk=assignment_pk
    )
    return services.require_interstitial_assignment(assignment, request.user)


def readable_assignment(request, assignment_pk) -> Assignment:
    """The annotator's own assignment, or any assignment for a reviewer or
    admin of its project (read-only for them)."""
    assignment = get_object_or_404(
        Assignment.objects.select_related("project", "document", "annotator"),
        pk=assignment_pk,
    )
    if assignment.workflow != Workflow.INTERSTITIAL:
        raise Http404("Not an interstitial assignment.")
    if assignment.annotator_id == request.user.pk:
        return services.require_interstitial_assignment(assignment, request.user)
    if services.can_review(assignment.project, request.user):
        return assignment
    raise PermissionDenied


class ApiView(LoginRequiredMixin, View):
    """JSON in, JSON out; errors as {"error": ...} with the engine's status."""

    raise_exception = True  # a JSON client gets 403, not a login redirect

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except ServiceError as error:
            return error_response(error.status, error.message)
        except PermissionDenied as error:
            return error_response(403, str(error) or None)
        except (Http404, PaperNotFound):
            return error_response(404)

    def paper(self, request, assignment_pk, identifier=None, *, readable=False):
        assignment = (
            readable_assignment(request, assignment_pk)
            if readable
            else annotator_assignment(request, assignment_pk)
        )
        paper = InterstitialPaper.objects.filter(assignment=assignment).first()
        if paper is None or (identifier is not None and identifier != paper.identifier):
            raise Http404
        return paper


# ── The page ─────────────────────────────────────────────────────────────────


class ReviewPageView(LoginRequiredMixin, View):
    """The annotator's interstitial screen for one assignment."""

    def get(self, request, assignment_pk):
        assignment = annotator_assignment(request, assignment_pk)
        try:
            paper = services.open_paper(assignment, request.user)
        except ServiceError as error:
            messages.error(request, error.message or "The paper could not be opened.")
            return redirect("my-queue")
        editable = assignment_is_editable(assignment)
        session = open_session(assignment, request.user) if editable else None
        return render(
            request,
            "interstitial/review.html",
            {
                "assignment": assignment,
                "project": assignment.project,
                "document": assignment.document,
                "paper": paper,
                "editable": editable,
                "session": session,
                "return_note": return_notes([assignment]).get(assignment.pk),
            },
        )


# ── The API the page calls ───────────────────────────────────────────────────


class ConfigApi(ApiView):
    def get(self, request, assignment_pk):
        from apps.warp.core import hints, policy, study_design

        assignment = annotator_assignment(request, assignment_pk)
        paper = InterstitialPaper.objects.filter(assignment=assignment).first()
        project_commit = pins.commit_for(assignment.project)
        commit = (paper.warp_commit if paper else "") or project_commit
        service = services.get_service()
        warp = service.release(commit or None)
        field_help = {k: dict(v) for k, v in study_design.STUDY_FIELD_HELP.items()}
        group_slots_meta: dict[str, list[dict]] = {}
        if warp is not None:
            schema = warp.schema
            if schema.is_class(policy.STUDY_CLASS):
                for slot in schema.authoring_slots(policy.STUDY_CLASS):
                    if slot.name in field_help and slot.description:
                        field_help[slot.name]["schema_description"] = slot.description
            hint_data = hints.load()
            prominent = set(hint_data.get("prominent") or ())
            for group in schema.groups:
                slots_info = []
                for view in schema.authoring_slots(group.statement_class):
                    is_prominent = (
                        view.required
                        or view.name in prominent
                        or f"{group.statement_class}.{view.name}" in prominent
                    )
                    if not is_prominent:
                        continue
                    entry = {
                        "name": view.name,
                        "label": view.name.replace("_", " ").capitalize(),
                        "kind": view.kind,
                        "required": view.required,
                        "multivalued": view.multivalued,
                        "description": view.description or "",
                    }
                    if view.kind == "enum" and view.target:
                        entry["choices"] = list(schema.enum_values(view.target).keys())
                    slots_info.append(entry)
                group_slots_meta[group.name] = slots_info
        return JsonResponse(
            {
                **service.settings(commit or None),
                "switches": services.pipeline_switches(assignment.project),
                "project_warp_commit": project_commit,
                "annotation_pass": assignment.project.annotation_pass,
                "study_field_help": field_help,
                "group_slot_specs": group_slots_meta,
            }
        )


class DocumentsApi(ApiView):
    """The tool listed every saved paper; here an assignment has one."""

    def get(self, request, assignment_pk):
        paper = self.paper(request, assignment_pk)
        state = paper.state
        return JsonResponse(
            [
                {
                    key: state.get(key)
                    for key in ("id", "filename", "updated", "busy", "message")
                }
            ],
            safe=False,
        )


class DocumentApi(ApiView):
    def get(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(services.perform(paper, request.user, "document"))

    def patch(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, "update", body_of(request))
        )


class FindingApi(ApiView):
    """POST .../findings/<finding_id>/<action> for one sentence's annotation,
    alignments or judgement; GET for its alignments."""

    POSTS = {
        "review": "review_annotation",
        "correct": "correct_annotation",
        "alignments/review": "review_alignments",
        "judgement/review": "review_judgement",
        "split": "split_finding",
        "reanchor": "reanchor_finding",
    }

    def get(self, request, assignment_pk, identifier, finding_id, action):
        if action != "alignments":
            raise Http404
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, "alignments", finding_id)
        )

    def post(self, request, assignment_pk, identifier, finding_id, action):
        method = self.POSTS.get(action)
        if method is None:
            raise Http404
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, method, finding_id, body_of(request))
        )


class SourceApi(ApiView):
    """PATCH .../source (edit fields), POST .../source/crossref (pull by DOI),
    POST .../source/verify (verify or reset source document)."""

    def patch(self, request, assignment_pk, identifier, action=None):
        if action is not None:
            raise Http404
        paper = self.paper(request, assignment_pk, identifier)
        result = services.perform(
            paper, request.user, "update_source", body_of(request)
        )
        skipped = services.sync_source_to_document(paper, request.user, source="human")
        if skipped:
            result["document_sync_skipped"] = skipped
        return JsonResponse(result)

    def post(self, request, assignment_pk, identifier, action=None):
        paper = self.paper(request, assignment_pk, identifier)
        if action == "crossref":
            result = services.perform(
                paper, request.user, "lookup_source_doi", body_of(request)
            )
            if result.get("crossref_found"):
                skipped = services.sync_source_to_document(
                    paper, request.user, source="crossref", matched_on="doi"
                )
                if skipped:
                    result["document_sync_skipped"] = skipped
            return JsonResponse(result)
        if action == "verify":
            return JsonResponse(
                services.perform(paper, request.user, "verify_source", body_of(request))
            )
        raise Http404


class DesignApi(ApiView):
    """POST .../design/review: edit, leave out, verify or reset the paper's
    study design record. Extracting it again is the `design` step."""

    def post(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, "review_design", body_of(request))
        )


class TermsApi(ApiView):
    """GET .../terms?target=&q=&online=0|1: the shared term lookup."""

    def get(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.lookup_terms(
                paper,
                request.GET.get("target", ""),
                request.GET.get("q", ""),
                request.GET.get("online") == "1",
            )
        )


class FindingTermApi(ApiView):
    """POST .../findings/<finding_id>/term (a chosen term for a node's
    template variable) or .../gap (flag a phrase no term fits)."""

    def post(self, request, assignment_pk, identifier, finding_id, action):
        paper = self.paper(request, assignment_pk, identifier)
        body = body_of(request)
        if action == "term":
            return JsonResponse(
                services.choose_term(paper, request.user, finding_id, body)
            )
        return JsonResponse(services.flag_gap(paper, request.user, finding_id, body))


class GraphApi(ApiView):
    """GET .../graph: the NetworkX-backed Stage 5 article graph payload."""

    def get(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier, readable=True)
        _, payload = services.paper_graph(paper)
        return JsonResponse(payload)


class GraphNodeActionApi(ApiView):
    """POST .../graph/node/<term|gap|synonym>: bulk term grounding, gap flagging,
    or synonym capture from the Stage 5 Node Inspector."""

    def post(self, request, assignment_pk, identifier, action):
        paper = self.paper(request, assignment_pk, identifier)
        body = body_of(request)
        if action == "term":
            return JsonResponse(services.choose_node_term(paper, request.user, body))
        if action == "gap":
            return JsonResponse(services.flag_node_gap(paper, request.user, body))
        if action == "synonym":
            return JsonResponse(services.add_synonym(paper, request.user, body))
        raise Http404


class CoverageApi(ApiView):
    def get(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, "coverage", request.GET.get("status"))
        )

    def post(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier)
        return JsonResponse(
            services.perform(paper, request.user, "confirm_coverage", body_of(request))
        )


class StartApi(ApiView):
    def post(self, request, assignment_pk, identifier, step):
        paper = self.paper(request, assignment_pk, identifier)
        body = body_of(request)
        if (
            step == "convert"
            and paper.assignment is not None
            and paper.assignment.project.annotation_pass == AnnotationPass.PASS1_STUDY
        ):
            body = {**body, "pass1_only": True}
        result = services.perform(paper, request.user, "start", step, body)
        return JsonResponse(result, status=202)


class DownloadApi(ApiView):
    """A paper's records, for its annotator or the project's reviewers.

    Every download is recorded with the SHA-256 of what was sent, the WARP
    release it was checked against and this exporter's version, so an export
    can be matched to its provenance later (CLAUDE.md, reproducibility).
    """

    def get(self, request, assignment_pk, identifier):
        paper = self.paper(request, assignment_pk, identifier, readable=True)
        variant = request.GET.get("variant", "full")
        extra_audit: dict = {}
        if variant in ("graph_json", "graphml"):
            data, mimetype, filename = services.export_graph(paper, variant)
        elif variant == "skos":
            data, skos_summary, filename = services.export_skos(paper, request.user)
            mimetype = "text/turtle; charset=utf-8"
            extra_audit = skos_summary
        else:
            download = services.perform(
                paper,
                request.user,
                "download",
                variant,
                text=request.GET.get("text", "1") != "0",
                drafts=request.GET.get("drafts") == "1",
                unresolved=request.GET.get("unresolved") == "1",
                replacements=request.GET.get("replacements") == "1",
            )
            data, mimetype, filename = (
                download.data,
                download.mimetype,
                download.filename,
            )
            if variant == "schema":
                extra_audit = ecoskos_export.for_interstitial(
                    paper.state,
                    unresolved=request.GET.get("unresolved") == "1",
                    replacements=request.GET.get("replacements") == "1",
                )["log"]
        sha256 = hashlib.sha256(data).hexdigest()
        services.audit(
            request.user,
            "interstitial.export",
            paper,
            {
                "variant": variant,
                "filename": filename,
                "sha256": sha256,
                "warp_commit": paper.warp_commit,
                "exporter": EXPORTER_VERSION,
                "paper_version": paper.state.get("version"),
                **extra_audit,
            },
        )
        response = HttpResponse(data, content_type=mimetype)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["X-Content-SHA256"] = sha256
        response["X-Exporter-Version"] = EXPORTER_VERSION
        return response


# ── Submission and review ────────────────────────────────────────────────────


def submission_problems(paper: InterstitialPaper) -> list[str]:
    """Why this paper cannot be submitted yet; empty when it can.

    In Pass 1 (`pass1_study`), every study record must be verified (at least
    one study, zero sentences needed). In Pass 2 (`pass2_statements`), every
    sentence not ignored must be verified and carry an accepted, current, valid
    annotation.
    """
    state = services.get_service().document(paper.identifier)
    if state.get("busy"):
        return ["A job is still running."]
    pass_mode = (
        paper.assignment.project.annotation_pass
        if paper.assignment_id
        else AnnotationPass.PASS2_STATEMENTS
    )
    if pass_mode == AnnotationPass.PASS1_STUDY:
        studies = (state.get("design") or {}).get("studies") or []
        if not studies:
            return ["Extract or add a study record and verify it first."]
        return [
            f"Study {s.get('label') or s.get('study_id')} is not verified."
            for s in studies
            if s.get("review") != "verified"
        ]
    findings = state.get("findings") or []
    if not findings:
        return ["Generate and review sentences first."]
    problems = []
    for finding in findings:
        if finding.get("review") == "ignored":
            continue
        label = finding.get("finding_id")
        if finding.get("review") != "verified":
            problems.append(f"Sentence {label} is not verified or ignored.")
        elif not (finding.get("freshness") or {}).get("exportable"):
            problems.append(f"Sentence {label} has no accepted, current annotation.")
    return problems


class SubmitView(LoginRequiredMixin, View):
    def post(self, request, assignment_pk):
        assignment = annotator_assignment(request, assignment_pk)
        paper = get_object_or_404(InterstitialPaper, assignment=assignment)
        if not assignment_is_editable(assignment):
            messages.info(
                request, f"Assignment is already {assignment.get_status_display()}."
            )
            return redirect("my-queue")
        problems = submission_problems(paper)
        if problems:
            messages.warning(request, "Submission blocked: " + problems[0])
            for problem in problems[1:5]:
                messages.warning(request, problem)
            return redirect("interstitial-review", assignment_pk=assignment.pk)
        for session in WorkSession.objects.filter(
            assignment=assignment, ended_at__isnull=True
        ):
            close_session(session)
        old_status = assignment.status
        assignment.status = Assignment.STATUS_SUBMITTED
        pass_status = dict(assignment.pass_status or {})
        if assignment.project.annotation_pass == AnnotationPass.PASS1_STUDY:
            pass_status["pass1_study"] = "submitted"
            pass_status.setdefault("pass2_statements", "not_started")
        else:
            pass_status["pass2_statements"] = "submitted"
            if (paper.state.get("design") or {}).get("studies"):
                pass_status["pass1_study"] = "submitted"
        assignment.pass_status = pass_status
        assignment.save(update_fields=["status", "pass_status"])
        emit(
            request.user,
            "assignment.submit",
            "Assignment",
            assignment.pk,
            {"from": old_status, "to": assignment.status, "paper": paper.identifier},
        )
        messages.success(request, "Work submitted for review.")
        return redirect("my-queue")


class RestartView(LoginRequiredMixin, View):
    """POST: start the annotator's paper again, keeping the old one."""

    def post(self, request, assignment_pk):
        assignment = annotator_assignment(request, assignment_pk)
        if not assignment_is_editable(assignment):
            messages.info(
                request, f"Assignment is {assignment.get_status_display().lower()}."
            )
            return redirect("interstitial-review", assignment_pk=assignment.pk)
        try:
            services.restart_paper(assignment, request.user)
        except ServiceError as error:
            messages.error(request, error.message or "The paper could not restart.")
        else:
            messages.success(
                request,
                "Started again from the PDF. The earlier sentences are kept in "
                "the project's records but no longer count for this assignment.",
            )
        return redirect("interstitial-review", assignment_pk=assignment.pk)


class ReviewerView(LoginRequiredMixin, View):
    """Read-only view of one interstitial assignment for a reviewer or admin."""

    def get(self, request, assignment_pk):
        assignment = readable_assignment(request, assignment_pk)
        if not services.can_review(assignment.project, request.user):
            raise PermissionDenied
        paper = InterstitialPaper.objects.filter(assignment=assignment).first()
        state = services.get_service().document(paper.identifier) if paper else None
        active = (
            WorkSession.objects.filter(assignment=assignment).aggregate(
                Sum("active_seconds")
            )["active_seconds__sum"]
            or 0
        )
        design = (state or {}).get("design") or {}
        can_reopen_pass2 = (
            assignment.status == Assignment.STATUS_REVIEWED
            and assignment.project.annotation_pass == AnnotationPass.PASS2_STATEMENTS
            and (assignment.pass_status or {}).get("pass2_statements")
            in (None, "not_started")
        )
        return render(
            request,
            "interstitial/reviewer.html",
            {
                "assignment": assignment,
                "project": assignment.project,
                "document": assignment.document,
                "paper": paper,
                "state": state,
                "studies": design.get("studies") or [],
                "findings": (state or {}).get("findings") or [],
                "problems": submission_problems(paper) if paper else [],
                "active_minutes": round(active / 60, 1),
                "can_reopen_pass2": can_reopen_pass2,
            },
        )


class ReviewDecisionView(LoginRequiredMixin, View):
    """POST decision=reviewed|returned|reopen_pass2 on an assignment."""

    def post(self, request, assignment_pk):
        assignment = readable_assignment(request, assignment_pk)
        if not services.can_review(assignment.project, request.user):
            raise PermissionDenied
        decision = request.POST.get("decision")
        if decision == "reopen_pass2":
            if (
                assignment.status != Assignment.STATUS_REVIEWED
                or assignment.project.annotation_pass != AnnotationPass.PASS2_STATEMENTS
            ):
                messages.info(
                    request,
                    "Only reviewed Pass 1 assignments in a Pass 2 project can be opened for statements.",
                )
                return redirect("interstitial-reviewer", assignment_pk=assignment.pk)
            pass_status = dict(assignment.pass_status or {})
            pass_status["pass1_study"] = "reviewed"
            pass_status["pass2_statements"] = "in_progress"
            assignment.status = Assignment.STATUS_IN_PROGRESS
            assignment.pass_status = pass_status
            assignment.save(update_fields=["status", "pass_status"])
            emit(
                request.user,
                "assignment.reopen_pass2",
                "Assignment",
                assignment.pk,
                {"from": Assignment.STATUS_REVIEWED, "to": assignment.status},
            )
            messages.success(
                request,
                "Opened for Pass 2 (statements). Verified study records were preserved.",
            )
            return redirect("interstitial-reviewer", assignment_pk=assignment.pk)
        targets = {
            "reviewed": Assignment.STATUS_REVIEWED,
            "returned": Assignment.STATUS_RETURNED,
        }
        if decision not in targets:
            messages.error(request, "Unknown review decision.")
        elif assignment.status != Assignment.STATUS_SUBMITTED:
            messages.info(
                request, "Only submitted assignments can be reviewed or returned."
            )
        else:
            assignment.status = targets[decision]
            pass_status = dict(assignment.pass_status or {})
            if decision == "reviewed":
                if assignment.project.annotation_pass == AnnotationPass.PASS1_STUDY:
                    pass_status["pass1_study"] = "reviewed"
                    pass_status.setdefault("pass2_statements", "not_started")
                else:
                    pass_status["pass2_statements"] = "reviewed"
                    if pass_status.get("pass1_study") == "submitted":
                        pass_status["pass1_study"] = "reviewed"
            assignment.pass_status = pass_status
            assignment.save(update_fields=["status", "pass_status"])
            emit(
                request.user,
                "assignment.review" if decision == "reviewed" else "assignment.return",
                "Assignment",
                assignment.pk,
                {
                    "from": Assignment.STATUS_SUBMITTED,
                    "to": assignment.status,
                    "note": request.POST.get("note", "")[:2000],
                },
            )
            messages.success(
                request,
                (
                    "Marked reviewed."
                    if decision == "reviewed"
                    else f"Returned to {assignment.annotator.username}."
                ),
            )
        return redirect("interstitial-reviewer", assignment_pk=assignment.pk)
