"""The curators' pages: the queue of gap clusters, a cluster and what to do
with it, and the batch of term requests. Curators are the project's admins
and reviewers. Every change goes through clusters.py, curation.py or
requests.py, which audit it."""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.projects.models import Document, Project, ProjectMembership
from apps.warp import pins, terms

from . import clusters, curation, requests
from .models import ClusterAction, GapCluster, GapFlag, ReplacementRun, TermRequest

CURATORS = (ProjectMembership.ROLE_ADMIN, ProjectMembership.ROLE_REVIEWER)


def _project(request, pk) -> Project:
    project = get_object_or_404(Project, pk=pk)
    if not (request.user.is_superuser or project.member_role(request.user) in CURATORS):
        raise PermissionDenied
    return project


def _cluster(request, pk) -> GapCluster:
    cluster = get_object_or_404(GapCluster, pk=pk)
    _project(request, cluster.project_id)
    return cluster


def _highlight(flag: GapFlag) -> dict[str, str]:
    sentence, start, end = flag.sentence or "", flag.phrase_start, flag.phrase_end
    if start is None or end is None or not (0 <= start < end <= len(sentence)):
        return {"before": sentence, "phrase": "", "after": ""}
    return {
        "before": sentence[:start],
        "phrase": sentence[start:end],
        "after": sentence[end:],
    }


def _back(cluster: GapCluster):
    return redirect("ecoskos-cluster", pk=cluster.pk)


class QueueView(LoginRequiredMixin, View):
    def get(self, request, pk):
        project = _project(request, pk)
        clusters.recluster(project)
        wanted = [d for d in request.GET.getlist("document") if d.isdigit()]
        rows = clusters.queue(
            project,
            kind=request.GET.get("kind", ""),
            origin=request.GET.get("origin", ""),
            documents_in=wanted,
            ready=request.GET.get("ready", ""),
        )
        return render(
            request,
            "ecoskos/queue.html",
            {
                "project": project,
                "rows": rows,
                "kinds": clusters.kinds(project),
                "origins": GapFlag.ORIGIN_CHOICES,
                "documents": Document.objects.filter(project=project).order_by("title"),
                "chosen": {
                    "kind": request.GET.get("kind", ""),
                    "origin": request.GET.get("origin", ""),
                    "ready": request.GET.get("ready", ""),
                    "documents": [int(d) for d in wanted],
                },
                "threshold": clusters.threshold(),
                "pending": len(requests.pending(project)),
            },
        )


class MergeView(LoginRequiredMixin, View):
    def post(self, request, pk):
        project = _project(request, pk)
        chosen = [c for c in request.POST.getlist("cluster") if c.isdigit()]
        found = list(GapCluster.objects.filter(project=project, pk__in=chosen))
        if len(found) < 2:
            messages.error(request, "Choose two or more clusters to merge.")
            return redirect("ecoskos-queue", pk=project.pk)
        try:
            clusters.merge(found[0], found[1:], request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("ecoskos-queue", pk=project.pk)
        messages.success(request, f"Merged {len(found)} clusters.")
        return redirect("ecoskos-cluster", pk=found[0].pk)


class ClusterView(LoginRequiredMixin, View):
    def get(self, request, pk):
        cluster = _cluster(request, pk)
        return render(request, "ecoskos/cluster.html", self.context(cluster))

    @staticmethod
    def context(cluster: GapCluster, **extra: Any) -> dict[str, Any]:
        flags = list(
            cluster.flags.select_related("document").order_by("document_id", "pk")
        )
        seen: dict[str, dict[str, Any]] = {}
        for flag in flags:
            for candidate in flag.candidates or []:
                if candidate.get("id") and candidate["id"] not in seen:
                    seen[candidate["id"]] = candidate
        schema = pins.schema_for(cluster.project)
        return {
            "cluster": cluster,
            "project": cluster.project,
            "kind": clusters.describe_kind(cluster.slot_kind),
            "flags": [{"flag": f, "text": _highlight(f)} for f in flags],
            "variants": curation.variants(cluster),
            "documents": clusters.documents(cluster),
            "ready": clusters.is_ready(cluster),
            "threshold": clusters.threshold(),
            "candidates": sorted(seen.values(), key=lambda c: -(c.get("score") or 0)),
            "target": flags[0].slot_path if flags else "",
            "templates": sorted(schema.templates),
            "default_target": curation.default_target(cluster),
            "actions": cluster.actions.select_related("by"),
            "term_request": TermRequest.objects.filter(cluster=cluster).first(),
            **extra,
        }


def parts(text: str) -> dict[str, dict[str, str]]:
    """The decompose form's parts: lines of `part = identifier | label`."""
    found = {}
    for line in text.splitlines():
        name, equals, rest = line.partition("=")
        if not equals or not name.strip():
            continue
        value, _, label = rest.partition("|")
        found[name.strip()] = {"value": value.strip(), "label": label.strip()}
    return found


class ClusterTermsView(LoginRequiredMixin, View):
    """GET ?q=&online=0|1: the shared lookup for the cluster's slot."""

    def get(self, request, pk):
        cluster = _cluster(request, pk)
        flag = cluster.flags.first()
        if flag is None:
            return JsonResponse({"error": "this cluster has no flags"}, status=400)
        try:
            found = terms.lookup(
                pins.schema_for(cluster.project),
                flag.slot_path,
                request.GET.get("q", ""),
                online=request.GET.get("online") == "1",
            )
        except LookupError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse(found)


class ActionView(LoginRequiredMixin, View):
    """POST: one curator action on a cluster (`action` in the URL)."""

    def post(self, request, pk, action):
        cluster = _cluster(request, pk)
        data, user = request.POST, request.user
        try:
            if action == "map":
                curation.map_to_term(
                    cluster,
                    user,
                    data.get("id", ""),
                    data.get("label", ""),
                    data.get("provider", ""),
                )
                messages.success(request, "Every flagged slot now holds the term.")
            elif action == "decompose":
                fillers = parts(data.get("parts", ""))
                template = data.get("template", "")
                if data.get("confirm") != "1":
                    rows = curation.preview_decompose(cluster, template, fillers)
                    return render(
                        request,
                        "ecoskos/cluster.html",
                        ClusterView.context(
                            cluster, preview=rows, template=template, fillers=fillers
                        ),
                    )
                curation.decompose(cluster, user, template, fillers)
                messages.success(request, "Every flagged node now has the definition.")
            elif action == "keep":
                curation.keep_as_text(cluster, user, data.get("note", ""))
                messages.success(request, "Kept as text.")
            elif action == "request":
                synonyms = [
                    s for s in data.get("synonyms", "").splitlines() if s.strip()
                ]
                curation.request_term(
                    cluster,
                    user,
                    label=data.get("label", ""),
                    definition=data.get("definition", ""),
                    nearest_upstream=data.get("nearest_upstream", ""),
                    target_ontology=data.get("target_ontology", ""),
                    synonyms=synonyms,
                )
                messages.success(
                    request, "Term requested. Send the batch from Term requests."
                )
            elif action == "split":
                made = clusters.split(cluster, data.getlist("flag"), user)
                messages.success(request, "Split into a new cluster.")
                return redirect("ecoskos-cluster", pk=made.pk)
            elif action == "mark":
                ready = {"yes": True, "no": False, "auto": None}.get(
                    data.get("ready", ""), "keep"
                )
                priority = {"1": True, "0": False}.get(data.get("priority", ""))
                clusters.mark(cluster, user, priority=priority, ready=ready)
            else:
                raise PermissionDenied
        except (curation.Refused, ValueError) as exc:
            messages.error(request, str(exc))
        return _back(cluster)


class RevertView(LoginRequiredMixin, View):
    def post(self, request, pk):
        action = get_object_or_404(ClusterAction, pk=pk)
        _project(request, action.cluster.project_id)
        try:
            curation.revert(action, request.user)
            messages.success(request, f"Undid “{action.get_action_display()}”.")
        except curation.Refused as exc:
            messages.error(request, str(exc))
        return _back(action.cluster)


class RequestsView(LoginRequiredMixin, View):
    """The project's term requests: send the batch, or export it."""

    def get(self, request, pk):
        project = _project(request, pk)
        return render(
            request,
            "ecoskos/requests.html",
            {
                "project": project,
                "requests": TermRequest.objects.filter(cluster__project=project)
                .select_related("cluster", "requested_by")
                .order_by("-requested_at"),
                "can_send": requests.can_send(),
                "pending": requests.pending(project),
            },
        )

    def post(self, request, pk):
        project = _project(request, pk)
        if request.POST.get("issue_for"):
            made = get_object_or_404(
                TermRequest, pk=request.POST["issue_for"], cluster__project=project
            )
            try:
                requests.record_issue(made, request.POST.get("url", ""), request.user)
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect("ecoskos-requests", pk=project.pk)
        try:
            results = requests.send(requests.pending(project), request.user)
        except requests.SendError as exc:
            messages.error(request, str(exc))
            return redirect("ecoskos-requests", pk=project.pk)
        sent = [r for r in results if r["url"]]
        failed = [r for r in results if r["error"]]
        if sent:
            messages.success(request, f"Opened {len(sent)} issues.")
        for result in failed:
            messages.error(request, f"{result['request'].label}: {result['error']}")
        return redirect("ecoskos-requests", pk=project.pk)


class ExportView(LoginRequiredMixin, View):
    """GET: the pending requests as Markdown (`md`) or a shell file (`sh`)."""

    def get(self, request, pk, kind):
        project = _project(request, pk)
        batch = requests.export(requests.pending(project), request.user)
        if kind not in ("md", "sh"):
            raise Http404
        if kind == "md":
            body, mime = batch["markdown"], "text/markdown"
        else:
            body, mime = batch["shell"], "text/x-shellscript"
        response = HttpResponse(body, content_type=f"{mime}; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="ecoskos-requests-{project.pk}.{kind}"'
        )
        return response


class ReplacementsView(LoginRequiredMixin, View):
    """Prototype terms the active release accepted, deprecated or rejected:
    the report, a dry run, applying it, and undoing a run."""

    def get(self, request, pk):
        project = _project(request, pk)
        from . import sync

        return render(
            request,
            "ecoskos/replacements.html",
            {
                "project": project,
                "groups": sync.report(project),
                "plan": (
                    sync.apply_replacements(project)["changes"]
                    if request.GET.get("preview")
                    else None
                ),
                "runs": ReplacementRun.objects.filter(project=project),
            },
        )

    def post(self, request, pk):
        project = _project(request, pk)
        from . import sync

        try:
            if request.POST.get("revert"):
                run = get_object_or_404(
                    ReplacementRun, pk=request.POST["revert"], project=project
                )
                sync.revert(run, request.user)
                messages.success(
                    request, f"Undid the run: {run.get_kind_display().lower()}."
                )
            else:
                run = sync.apply_replacements(project, request.user, dry_run=False)[
                    "run"
                ]
                messages.success(
                    request, f"Replaced terms in {len(run.changes)} places."
                )
        except curation.Refused as exc:
            messages.error(request, str(exc))
        return redirect("ecoskos-replacements", pk=project.pk)
