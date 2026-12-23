import csv
import json

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Prefetch, Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import ListView

from apps.audit.models import AuditEvent
from apps.warp import pins
from apps.warp.core import warp_snapshot

from .forms import (
    AddMemberForm,
    AssignmentForm,
    AttachPDFForm,
    DocumentBibliographyForm,
    InterstitialSettingsForm,
    PDFUploadForm,
    ProjectDeleteForm,
    ProjectForm,
    ProjectSettingsForm,
    RISBundleImportForm,
    RISImportForm,
)
from .models import (
    Assignment,
    Document,
    Project,
    ProjectMembership,
    Workflow,
    WorkSession,
)
from .policies import assignment_is_editable
from .services import (
    assign_documents,
    attach_pdf_to_document,
    can_unassign,
    delete_project,
    import_ris_file,
    import_zipped_ris_bundle,
    return_notes,
    set_project_workflow,
    workflow_locked,
)
from .sessions import close_session, heartbeat

# ---------------------------------------------------------------------------
# Permission helpers
# ---------------------------------------------------------------------------


def _get_membership(request, project):
    """Return (project, membership_or_None). Raises PermissionDenied if not a member."""
    if request.user.is_superuser:
        membership = ProjectMembership.objects.filter(
            project=project, user=request.user
        ).first()
        return project, membership
    try:
        membership = ProjectMembership.objects.get(project=project, user=request.user)
        return project, membership
    except ProjectMembership.DoesNotExist:
        raise PermissionDenied


def _require_admin(request, project):
    """Return project if the user is a project admin or superuser."""
    project, membership = _get_membership(request, project)
    if request.user.is_superuser:
        return project
    if membership and membership.role == ProjectMembership.ROLE_ADMIN:
        return project
    raise PermissionDenied


def _is_admin(request, membership):
    return request.user.is_superuser or (
        membership and membership.role == ProjectMembership.ROLE_ADMIN
    )


def _pdf_upload_error_message(exc: Exception) -> str:
    if isinstance(exc, OSError):
        return "The PDF could not be saved. Check media storage permissions."
    return str(exc)


def _require_owner(request, project):
    """Project configuration and deletion belong to the creator, not all admins."""
    if request.user.is_superuser or project.created_by_id == request.user.pk:
        return project
    raise PermissionDenied


# ---------------------------------------------------------------------------
# Queue (annotator-facing, no project scope)
# ---------------------------------------------------------------------------


class MyQueueView(LoginRequiredMixin, ListView):
    template_name = "projects/my_queue.html"
    context_object_name = "assignments"

    def get_queryset(self):
        assignments = list(
            Assignment.objects.filter(annotator=self.request.user)
            .select_related("document", "project")
            .order_by("status", "-assigned_at")
        )
        notes = return_notes(assignments)
        for assignment in assignments:
            assignment.return_note = notes.get(assignment.pk)
        return assignments


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


class ProjectListView(LoginRequiredMixin, View):
    def get(self, request):
        if request.user.is_superuser:
            projects = Project.objects.annotate(
                doc_count=Count("documents", distinct=True),
                member_count=Count("memberships", distinct=True),
            )
        else:
            projects = Project.objects.filter(memberships__user=request.user).annotate(
                doc_count=Count("documents", distinct=True),
                member_count=Count("memberships", distinct=True),
            )
        return render(request, "projects/project_list.html", {"projects": projects})


class ProjectCreateView(LoginRequiredMixin, View):
    def get(self, request):
        return render(request, "projects/project_form.html", {"form": ProjectForm()})

    def post(self, request):
        form = ProjectForm(request.POST)
        if form.is_valid():
            project = form.save(commit=False)
            project.created_by = request.user
            project.save()
            ProjectMembership.objects.create(
                project=project,
                user=request.user,
                role=ProjectMembership.ROLE_ADMIN,
            )
            messages.success(request, f'Project "{project.name}" created.')
            return redirect("project-detail", pk=project.pk)
        return render(request, "projects/project_form.html", {"form": form})


# Document "stage" on the admin dashboard: the most urgent thing an admin
# would do next, derived from all of the document's assignments.
STAGE_UNASSIGNED = "unassigned"
STAGE_NEEDS_REVIEW = "needs_review"
STAGE_IN_PROGRESS = "in_progress"
STAGE_DONE = "done"
DASHBOARD_STAGES = [
    (STAGE_NEEDS_REVIEW, "Needs review"),
    (STAGE_IN_PROGRESS, "In progress"),
    (STAGE_UNASSIGNED, "Unassigned"),
    (STAGE_DONE, "Reviewed"),
]


def _document_stage(assignments) -> str:
    statuses = {a.status for a in assignments}
    if not statuses:
        return STAGE_UNASSIGNED
    if Assignment.STATUS_SUBMITTED in statuses:
        return STAGE_NEEDS_REVIEW
    if statuses == {Assignment.STATUS_REVIEWED}:
        return STAGE_DONE
    return STAGE_IN_PROGRESS


def _review_url(project, document, assignment) -> str:
    """Where a reviewer looks at this assignment's work ("" before it starts).

    Manual work is compared across annotators on one page; interstitial work
    has its own per-assignment reviewer page.
    """
    if assignment.status == Assignment.STATUS_ASSIGNED:
        return ""
    if assignment.workflow == Workflow.INTERSTITIAL:
        return reverse("interstitial-reviewer", args=[assignment.pk])
    return reverse("review-document", args=[project.pk, document.pk])


class ProjectDetailView(LoginRequiredMixin, View):
    def get(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        project, membership = _get_membership(request, project)
        admin = _is_admin(request, membership)
        owner = request.user.is_superuser or project.created_by_id == request.user.pk

        ctx = {
            "project": project,
            "membership": membership,
            "is_admin": admin,
            "is_owner": owner,
        }

        if not admin:
            ctx["my_assignments"] = Assignment.objects.filter(
                project=project, annotator=request.user
            ).select_related("document")
            return render(request, "projects/project_detail.html", ctx)

        documents = list(
            Document.objects.filter(project=project)
            .prefetch_related(
                Prefetch(
                    "assignments",
                    queryset=Assignment.objects.select_related("annotator").order_by(
                        "assigned_at"
                    ),
                    to_attr="assignment_list",
                )
            )
            .order_by("title")
        )

        active_by_doc = dict(
            WorkSession.objects.filter(assignment__project=project)
            .values_list("assignment__document_id")
            .annotate(total=Sum("active_seconds"))
        )

        stage_counts = {key: 0 for key, _ in DASHBOARD_STAGES}
        for doc in documents:
            doc.stage = _document_stage(doc.assignment_list)
            stage_counts[doc.stage] += 1
            doc.active_seconds = active_by_doc.get(doc.pk) or 0
            doc.last_activity = max(
                (a.updated_at for a in doc.assignment_list), default=None
            )
            for a in doc.assignment_list:
                a.review_url = _review_url(project, doc, a)
            doc.has_manual_work = any(
                a.review_url and a.workflow == Workflow.MANUAL
                for a in doc.assignment_list
            )
            doc.annotator_names = " ".join(
                a.annotator.username for a in doc.assignment_list
            )

        members = (
            ProjectMembership.objects.filter(project=project)
            .select_related("user")
            .order_by("user__username")
        )

        ctx.update(
            {
                "documents": documents,
                "members": members,
                "stages": [
                    {"key": key, "label": label, "count": stage_counts[key]}
                    for key, label in DASHBOARD_STAGES
                ],
                "assignment_count": sum(len(d.assignment_list) for d in documents),
            }
        )
        return render(request, "projects/project_detail.html", ctx)


class ProjectSettingsView(LoginRequiredMixin, View):
    template_name = "projects/project_settings.html"

    def _project(self, request, pk):
        return _require_owner(request, get_object_or_404(Project, pk=pk))

    def _context(self, project, form):
        return {"project": project, "form": form}

    def get(self, request, pk):
        project = self._project(request, pk)
        form = ProjectSettingsForm(
            instance=project, workflow_locked=workflow_locked(project)
        )
        return render(request, self.template_name, self._context(project, form))

    def post(self, request, pk):
        project = self._project(request, pk)
        old = {
            "name": project.name,
            "description": project.description,
            "annotation_pass": project.annotation_pass,
        }
        form = ProjectSettingsForm(
            request.POST, instance=project, workflow_locked=workflow_locked(project)
        )
        if not form.is_valid():
            return render(request, self.template_name, self._context(project, form))
        try:
            set_project_workflow(project, form.cleaned_data["workflow"], request.user)
        except ValueError as exc:
            form.add_error("workflow", str(exc))
            return render(request, self.template_name, self._context(project, form))
        # The service saved the workflow; keep the form's instance in step so
        # saving the rest does not write the old value back.
        project.workflow = form.cleaned_data["workflow"]
        configured = form.save()
        AuditEvent.objects.create(
            actor=request.user,
            action="project.settings.update",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "before": old,
                "after": {
                    "name": configured.name,
                    "description": configured.description,
                    "annotation_pass": configured.annotation_pass,
                },
            },
        )
        messages.success(request, "Project settings saved.")
        return redirect("project-settings", pk=project.pk)


class ProjectInterstitialSettingsView(LoginRequiredMixin, View):
    """GET/POST: the interstitial workflow's switch, which parts of its
    pipeline run, and the defaults for new papers."""

    template_name = "projects/project_interstitial_settings.html"

    def _project(self, request, pk):
        return _require_owner(request, get_object_or_404(Project, pk=pk))

    def get(self, request, pk):
        project = self._project(request, pk)
        form = InterstitialSettingsForm(instance=project)
        return render(
            request,
            self.template_name,
            {
                "project": project,
                "form": form,
                "warp_behind": pins.behind_default(project),
            },
        )

    def post(self, request, pk):
        project = self._project(request, pk)
        before = {"interstitial_settings": dict(project.interstitial_settings or {})}
        form = InterstitialSettingsForm(request.POST, instance=project)
        if not form.is_valid():
            return render(
                request,
                self.template_name,
                {
                    "project": project,
                    "form": form,
                    "warp_behind": pins.behind_default(project),
                },
            )
        configured = form.save()
        AuditEvent.objects.create(
            actor=request.user,
            action="project.interstitial_settings.update",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "before": before,
                "after": {"interstitial_settings": configured.interstitial_settings},
            },
        )
        messages.success(request, "Interstitial sentences settings saved.")
        return redirect("project-interstitial-settings", pk=project.pk)


class ProjectWarpView(LoginRequiredMixin, View):
    """GET: the project's WARP release, the approved ones, and with ?to=<commit>
    the upgrade report. POST commit=<commit>: move the project to it."""

    template_name = "projects/project_warp_settings.html"

    def _project(self, request, pk):
        return _require_owner(request, get_object_or_404(Project, pk=pk))

    def _render(self, request, project, target=None, error=None):
        report = None
        if target and not error:
            try:
                report = pins.upgrade_report(project, target)
            except warp_snapshot.SnapshotError as exc:
                error = str(exc)
        return render(
            request,
            self.template_name,
            {
                "project": project,
                "current": pins.commit_for(project),
                "releases": pins.releases(),
                "groups": pins.groups_for(project),
                "report": report,
                "error": error,
            },
        )

    def get(self, request, pk):
        project = self._project(request, pk)
        return self._render(request, project, request.GET.get("to"))

    def post(self, request, pk):
        project = self._project(request, pk)
        target = request.POST.get("commit", "")
        try:
            report = pins.upgrade_pin(project, target, request.user)
        except warp_snapshot.SnapshotError as exc:
            return self._render(request, project, error=str(exc))
        if not report["same"]:
            messages.success(
                request, f"The project now annotates against WARP {target[:12]}."
            )
        return redirect("project-warp-settings", pk=project.pk)


class ProjectDeleteView(LoginRequiredMixin, View):
    template_name = "projects/project_confirm_delete.html"

    def _project(self, request, pk):
        return _require_owner(request, get_object_or_404(Project, pk=pk))

    def get(self, request, pk):
        project = self._project(request, pk)
        form = ProjectDeleteForm(project=project)
        return render(request, self.template_name, {"project": project, "form": form})

    def post(self, request, pk):
        project = self._project(request, pk)
        form = ProjectDeleteForm(request.POST, project=project)
        if not form.is_valid():
            return render(
                request, self.template_name, {"project": project, "form": form}
            )
        name = project.name
        delete_project(project, request.user)
        messages.success(request, f'Project "{name}" was deleted.')
        return redirect("project-list")


class ProjectMembersView(LoginRequiredMixin, View):
    def _setup(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        return _require_admin(request, project)

    def get(self, request, pk):
        project = self._setup(request, pk)
        members = ProjectMembership.objects.filter(project=project).select_related(
            "user"
        )
        return render(
            request,
            "projects/members.html",
            {"project": project, "members": members, "form": AddMemberForm()},
        )

    def post(self, request, pk):
        project = self._setup(request, pk)
        members = ProjectMembership.objects.filter(project=project).select_related(
            "user"
        )

        if "remove_user" in request.POST:
            user_id = request.POST.get("remove_user")
            if str(project.created_by_id) == str(user_id):
                messages.error(request, "The project owner cannot be removed.")
                return redirect("project-members", pk=project.pk)
            ProjectMembership.objects.filter(project=project, user_id=user_id).delete()
            messages.success(request, "Member removed.")
            return redirect("project-members", pk=project.pk)

        form = AddMemberForm(request.POST)
        if form.is_valid():
            user = form.cleaned_data["username"]  # cleaned to User instance
            role = form.cleaned_data["role"]
            if (
                user.pk == project.created_by_id
                and role != ProjectMembership.ROLE_ADMIN
            ):
                form.add_error("role", "The project owner must remain an admin.")
                return render(
                    request,
                    "projects/members.html",
                    {"project": project, "members": members, "form": form},
                )
            _, created = ProjectMembership.objects.update_or_create(
                project=project,
                user=user,
                defaults={"role": role},
            )
            AuditEvent.objects.create(
                actor=request.user,
                action="membership.update",
                target_type="Project",
                target_id=str(project.pk),
                diff={"user": user.pk, "role": role},
            )
            verb = "Added" if created else "Updated"
            messages.success(request, f"{verb} {user.username} as {role}.")
            return redirect("project-members", pk=project.pk)

        return render(
            request,
            "projects/members.html",
            {"project": project, "members": members, "form": form},
        )


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------


class RISImportView(LoginRequiredMixin, View):
    def _setup(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        return _require_admin(request, project)

    def get(self, request, pk):
        project = self._setup(request, pk)
        return render(
            request,
            "projects/ris_import.html",
            {"project": project, "form": RISImportForm()},
        )

    def post(self, request, pk):
        project = self._setup(request, pk)
        form = RISImportForm(request.POST, request.FILES)
        if not form.is_valid():
            return render(
                request, "projects/ris_import.html", {"project": project, "form": form}
            )

        try:
            created, skipped = import_ris_file(project, request.FILES["ris_file"])
        except ValueError as exc:
            form.add_error("ris_file", str(exc))
            return render(
                request, "projects/ris_import.html", {"project": project, "form": form}
            )

        messages.success(
            request,
            f"Imported {len(created)} record(s); {len(skipped)} duplicate(s) skipped.",
        )
        return redirect("project-detail", pk=project.pk)


class RISBundleImportView(LoginRequiredMixin, View):
    def _setup(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        return _require_admin(request, project)

    def get(self, request, pk):
        project = self._setup(request, pk)
        return render(
            request,
            "projects/ris_bundle_import.html",
            {"project": project, "form": RISBundleImportForm()},
        )

    def post(self, request, pk):
        project = self._setup(request, pk)
        form = RISBundleImportForm(request.POST, request.FILES)
        if not form.is_valid():
            return render(
                request,
                "projects/ris_bundle_import.html",
                {"project": project, "form": form},
            )

        try:
            result = import_zipped_ris_bundle(project, request.FILES["bundle_file"])
        except ValueError as exc:
            form.add_error("bundle_file", str(exc))
            return render(
                request,
                "projects/ris_bundle_import.html",
                {"project": project, "form": form},
            )

        messages.success(
            request,
            (
                f"Imported {len(result.created)} record(s); "
                f"{len(result.skipped)} duplicate(s) skipped; "
                f"attached {len(result.attached)} PDF(s)."
            ),
        )
        if result.already_had_pdf:
            messages.info(
                request,
                (
                    f"{len(result.already_had_pdf)} matched PDF(s) were skipped "
                    "because the document already had a PDF."
                ),
            )
        if result.unmatched_pdfs:
            messages.warning(
                request,
                "Could not match PDF(s): " + ", ".join(result.unmatched_pdfs[:10]),
            )
        if result.attached:
            messages.info(
                request,
                f"{len(result.attached)} PDF(s) are queued for conversion to text; "
                "each can be annotated once it is converted.",
            )
        return redirect("project-detail", pk=project.pk)


CONVERSION_QUEUED = (
    "The PDF is queued for conversion to text; it can be annotated once that "
    "finishes (usually a minute or two)."
)


class PDFUploadView(LoginRequiredMixin, View):
    def _setup(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        return _require_admin(request, project)

    def get(self, request, pk):
        project = self._setup(request, pk)
        return render(
            request,
            "projects/pdf_upload.html",
            {"project": project, "form": PDFUploadForm()},
        )

    def post(self, request, pk):
        project = self._setup(request, pk)
        form = PDFUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return render(
                request, "projects/pdf_upload.html", {"project": project, "form": form}
            )

        upload = request.FILES["pdf_file"]
        title = form.cleaned_data["title"] or upload.name.removesuffix(".pdf")

        try:
            with transaction.atomic():
                doc = Document.objects.create(
                    project=project,
                    source=Document.SOURCE_PDF_UPLOAD,
                    title=title,
                )
                doc = attach_pdf_to_document(
                    doc, upload, upload.name, actor=request.user
                )
        except (OSError, ValueError) as exc:
            form.add_error("pdf_file", _pdf_upload_error_message(exc))
            return render(
                request,
                "projects/pdf_upload.html",
                {"project": project, "form": form},
            )

        messages.success(request, f'Uploaded "{doc.title}".')
        messages.info(request, CONVERSION_QUEUED)
        return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)


class DocumentDetailView(LoginRequiredMixin, View):
    def get(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        _, membership = _get_membership(request, project)  # raises if not member
        doc = get_object_or_404(Document, pk=doc_pk, project=project)
        assignments = list(
            Assignment.objects.filter(document=doc)
            .select_related("annotator")
            .annotate(active_seconds=Sum("sessions__active_seconds"))
            .order_by("assigned_at")
        )
        for a in assignments:
            a.can_unassign = can_unassign(a)
            a.review_url = _review_url(project, doc, a)
        is_reviewer = membership is not None and membership.role in (
            ProjectMembership.ROLE_ADMIN,
            ProjectMembership.ROLE_REVIEWER,
        )
        my_assignment = next(
            (a for a in assignments if a.annotator_id == request.user.pk),
            None,
        )
        can_edit_bib = (
            request.user.is_superuser
            or is_reviewer
            or (my_assignment is not None and assignment_is_editable(my_assignment))
        )
        return render(
            request,
            "projects/document_detail.html",
            {
                "project": project,
                "document": doc,
                "assignments": assignments,
                "my_assignment": my_assignment,
                "is_admin": _is_admin(request, membership),
                "can_review": request.user.is_superuser or is_reviewer,
                "can_edit_bib": can_edit_bib,
                "bib_form": (
                    DocumentBibliographyForm.for_document(doc) if can_edit_bib else None
                ),
                "has_manual_work": any(
                    a.review_url and a.workflow == Workflow.MANUAL for a in assignments
                ),
            },
        )


class DocumentBibliographyView(LoginRequiredMixin, View):
    """POST: edit a document's bibliographic fields or pull them from Crossref by DOI."""

    def post(self, request, pk, doc_pk):
        from apps.documents import bibliography

        project = get_object_or_404(Project, pk=pk)
        _, membership = _get_membership(request, project)
        doc = get_object_or_404(Document, pk=doc_pk, project=project)
        is_reviewer = membership is not None and membership.role in (
            ProjectMembership.ROLE_ADMIN,
            ProjectMembership.ROLE_REVIEWER,
        )
        my_assignment = Assignment.objects.filter(
            document=doc, annotator=request.user
        ).first()
        can_edit = (
            request.user.is_superuser
            or is_reviewer
            or (my_assignment is not None and assignment_is_editable(my_assignment))
        )
        if not can_edit:
            raise PermissionDenied

        if request.POST.get("action") == "crossref":
            from apps.interstitial import services as interstitial_services

            raw_doi = (request.POST.get("doi") or "").strip()
            if not raw_doi:
                messages.error(request, "Enter a DOI to pull from Crossref.")
                return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)
            try:
                result = bibliography.lookup_doi_for_document(
                    doc, raw_doi, actor=request.user
                )
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)
            synced = 0
            if result.get("record"):
                synced = interstitial_services.sync_document_to_papers(
                    doc,
                    request.user,
                    source="crossref",
                    fields=bibliography.FIELDS,
                    clear_missing=False,
                    matched_on="doi",
                )
            for warning in result.get("warnings") or []:
                messages.warning(request, warning)
            if (result.get("skipped") or {}).get("doi"):
                messages.warning(
                    request,
                    "That DOI is already used by another document in this project.",
                )
            if result.get("changes"):
                messages.success(
                    request,
                    "Updated from Crossref: " + ", ".join(result["changes"]) + ".",
                )
            elif synced:
                messages.success(
                    request,
                    "Synced Crossref metadata to open annotation.",
                )
            elif not result.get("warnings"):
                messages.info(
                    request, "Crossref matched, and all fields already match."
                )
            return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)

        form = DocumentBibliographyForm(request.POST)
        if not form.is_valid():
            for field, errs in form.errors.items():
                for err in errs:
                    messages.error(request, f"{field}: {err}")
            return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)
        changes, skipped = bibliography.update_document(
            doc, form.cleaned_data, actor=request.user, source="human"
        )
        from apps.interstitial import services as interstitial_services

        synced = interstitial_services.sync_document_to_papers(
            doc,
            request.user,
            source="human",
            fields=bibliography.EDITABLE_FIELDS,
            clear_missing=True,
        )
        if skipped.get("doi"):
            messages.warning(
                request, "That DOI is already used by another document in this project."
            )
        if changes or synced:
            messages.success(request, "Source document updated.")
        elif not skipped:
            messages.info(request, "No changes to save.")
        return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)


class AttachPDFView(LoginRequiredMixin, View):
    def _setup(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        _require_admin(request, project)
        return project, get_object_or_404(Document, pk=doc_pk, project=project)

    def get(self, request, pk, doc_pk):
        project, doc = self._setup(request, pk, doc_pk)
        return render(
            request,
            "projects/attach_pdf.html",
            {"project": project, "document": doc, "form": AttachPDFForm()},
        )

    def post(self, request, pk, doc_pk):
        project, doc = self._setup(request, pk, doc_pk)
        form = AttachPDFForm(request.POST, request.FILES)
        if not form.is_valid():
            return render(
                request,
                "projects/attach_pdf.html",
                {"project": project, "document": doc, "form": form},
            )
        upload = request.FILES["pdf_file"]
        try:
            attach_pdf_to_document(doc, upload, upload.name)
        except (OSError, ValueError) as exc:
            form.add_error("pdf_file", _pdf_upload_error_message(exc))
            return render(
                request,
                "projects/attach_pdf.html",
                {"project": project, "document": doc, "form": form},
            )

        messages.success(request, f'PDF attached to "{doc.title[:60]}".')
        messages.info(request, CONVERSION_QUEUED)
        return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)


class AssignDocumentView(LoginRequiredMixin, View):
    template_name = "projects/document_assign.html"

    def _setup(self, request, pk, doc_pk):
        project = get_object_or_404(Project, pk=pk)
        _require_admin(request, project)
        return project, get_object_or_404(Document, pk=doc_pk, project=project)

    def _render(self, request, project, doc, form):
        existing = list(
            Assignment.objects.filter(document=doc)
            .select_related("annotator")
            .order_by("assigned_at")
        )
        for a in existing:
            a.can_unassign = can_unassign(a)
        return render(
            request,
            self.template_name,
            {"project": project, "document": doc, "form": form, "existing": existing},
        )

    def get(self, request, pk, doc_pk):
        project, doc = self._setup(request, pk, doc_pk)
        return self._render(
            request, project, doc, AssignmentForm(project=project, document=doc)
        )

    def post(self, request, pk, doc_pk):
        project, doc = self._setup(request, pk, doc_pk)
        form = AssignmentForm(request.POST, project=project, document=doc)
        if not form.is_valid():
            return self._render(request, project, doc, form)
        annotators = list(form.cleaned_data["annotators"])
        created, _, problems = assign_documents(
            project, [doc], annotators, request.user
        )
        if not created:
            for problem in problems:
                form.add_error(None, problem)
            return self._render(request, project, doc, form)
        for problem in problems:
            messages.error(request, f"Not assigned: {problem}")
        messages.success(request, f"Assigned {created} annotator{pluralize(created)}.")
        return redirect("document-detail", pk=project.pk, doc_pk=doc.pk)


class BulkAssignView(LoginRequiredMixin, View):
    """POST: assign the selected documents to the selected members."""

    def post(self, request, pk):
        project = _require_admin(request, get_object_or_404(Project, pk=pk))
        documents = list(
            Document.objects.filter(
                project=project, pk__in=request.POST.getlist("documents")
            )
        )
        member_ids = ProjectMembership.objects.filter(project=project).values_list(
            "user_id", flat=True
        )
        annotators = list(
            get_user_model()
            .objects.filter(pk__in=request.POST.getlist("annotators"))
            .filter(pk__in=member_ids)
        )
        if not documents or not annotators:
            messages.error(
                request, "Select at least one document and one person to assign."
            )
            return redirect("project-detail", pk=project.pk)

        created, skipped, problems = assign_documents(
            project, documents, annotators, request.user
        )
        summary = f"Created {created} assignment{pluralize(created)}"
        if skipped:
            summary += f"; {skipped} existing one{pluralize(skipped)} left unchanged"
        messages.success(request, summary + ".")
        for problem in problems[:10]:
            messages.error(request, f"Not assigned: {problem}")
        if len(problems) > 10:
            messages.error(request, f"…and {len(problems) - 10} more not assigned.")
        return redirect("project-detail", pk=project.pk)


class UnassignView(LoginRequiredMixin, View):
    """POST: withdraw an assignment that has not been started."""

    def post(self, request, pk, doc_pk, assignment_pk):
        project = _require_admin(request, get_object_or_404(Project, pk=pk))
        assignment = get_object_or_404(
            Assignment.objects.select_related("annotator"),
            pk=assignment_pk,
            project=project,
            document_id=doc_pk,
        )
        if not can_unassign(assignment):
            messages.error(
                request,
                f"{assignment.annotator.username} has already started this document, "
                "so the assignment can't be removed.",
            )
        else:
            AuditEvent.objects.create(
                actor=request.user,
                action="assignment.delete",
                target_type="Assignment",
                target_id=str(assignment.pk),
                diff={
                    "document_id": assignment.document_id,
                    "annotator": assignment.annotator.username,
                },
            )
            assignment.delete()
            messages.success(
                request, f"Removed {assignment.annotator.username} from this document."
            )
        return redirect("document-detail", pk=project.pk, doc_pk=doc_pk)


# ---------------------------------------------------------------------------
# Time-on-task report
# ---------------------------------------------------------------------------


class TimeReportView(LoginRequiredMixin, View):
    """CSV: active time per (document, annotator) for the project."""

    def get(self, request, pk):
        project = get_object_or_404(Project, pk=pk)
        _require_admin(request, project)

        rows = (
            WorkSession.objects.filter(assignment__project=project)
            .values(
                "assignment__document__id",
                "assignment__document__title",
                "annotator__username",
                "assignment__workflow",
            )
            .annotate(
                session_count=Count("id"),
                active_seconds=Sum("active_seconds"),
                open_seconds=Sum("open_seconds"),
            )
            .order_by("assignment__document__title", "annotator__username")
        )

        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = (
            f'attachment; filename="time-report-project-{pk}.csv"'
        )
        w = csv.writer(resp)
        w.writerow(
            [
                "document_id",
                "document_title",
                "annotator",
                "sessions",
                "active_seconds",
                "active_minutes",
                "open_seconds",
                # Appended, so existing readers of the columns above are
                # unaffected: manual or interstitial (model-assisted)
                # time, the comparison the time measure exists for.
                "workflow",
            ]
        )
        for r in rows:
            active = r["active_seconds"] or 0
            w.writerow(
                [
                    r["assignment__document__id"],
                    r["assignment__document__title"],
                    r["annotator__username"],
                    r["session_count"],
                    active,
                    round(active / 60, 1),
                    r["open_seconds"] or 0,
                    r["assignment__workflow"],
                ]
            )
        return resp


# ── Work-session heartbeat (every workflow) ──────────────────────────────────


class HeartbeatView(LoginRequiredMixin, View):
    def post(self, request, session_pk):
        session = get_object_or_404(
            WorkSession.objects.select_related("assignment"),
            pk=session_pk,
            annotator=request.user,
        )

        try:
            data = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        if not isinstance(data, dict):
            return JsonResponse({"error": "JSON body must be an object"}, status=400)
        if session.ended_at is not None:
            return JsonResponse({"error": "Session has already ended"}, status=409)
        if not assignment_is_editable(session.assignment):
            return JsonResponse({"error": "Assignment is read-only"}, status=409)

        try:
            active_delta = _nonnegative_int(data.get("active_delta", 0))
            idle_delta = _nonnegative_int(data.get("idle_delta", 0))
        except (TypeError, ValueError):
            return JsonResponse(
                {"error": "Time deltas must be non-negative integers"}, status=400
            )
        ended = data.get("ended", False)
        if not isinstance(ended, bool):
            return JsonResponse({"error": "ended must be a boolean"}, status=400)

        heartbeat(session, active_delta, idle_delta)
        if ended:
            close_session(session)

        return JsonResponse({"ok": True, "active_seconds": session.active_seconds})


def _nonnegative_int(value) -> int:
    if isinstance(value, bool):
        raise TypeError
    parsed = int(value)
    if parsed < 0:
        raise ValueError
    return parsed
