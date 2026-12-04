"""Loom's side of the interstitial workflow.

The workflow itself is the engine's `ReviewService`. This module builds one per
process over the database store, links papers to assignments, queues jobs for
the worker, and writes an `AuditEvent` for every change (CLAUDE.md principle 4).
Views call `perform`, never the engine directly, so nothing that changes a paper
goes unaudited.
"""

from __future__ import annotations

import contextvars
import logging
import threading
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.interstitial.engine.review_service import (
    NO_JUDGE,
    OPTIONAL_PARTS,
    ReviewService,
    ServiceError,
)
from apps.projects.models import Assignment, ProjectMembership, Workflow
from apps.projects.policies import (
    assignment_is_editable,
    require_annotation_assignment,
)
from apps.warp import pins

from . import endpoints
from .models import InterstitialJob, InterstitialPaper
from .store import DatabaseStore

log = logging.getLogger("loom.interstitial")

# Who asked for the request being served, so a queued job records it.
_actor = contextvars.ContextVar("interstitial_actor", default=None)

_service = None
_service_lock = threading.Lock()


def build_service(**overrides) -> ReviewService:
    """A ReviewService over the database store. `overrides` replace any of its
    constructor arguments (tests pass fakes for the model and the pipeline).
    Without a `config` override the model list is re-read from the LLM
    endpoints each time `get_service` is called, so admin edits apply at once."""
    options = dict(
        config=endpoints.model_config(),
        store=DatabaseStore(),
        submit=enqueue,
        caller_factory=endpoints.make_caller,
        logger=log,
        switches=paper_switches,
    )
    if "engine" not in overrides:
        from apps.interstitial.engine.pipeline import Pipeline

        options["engine"] = Pipeline()
    if "warp" not in overrides:
        options["warp"] = load_warp()
        options["warp_for"] = warp_release
    options.update(overrides)
    service = ReviewService(**options)
    service.config_source = None if "config" in overrides else endpoints.model_config
    return service


def pipeline_switches(project) -> dict[str, bool]:
    """Which optional parts of the pipeline (the judge, the controlled
    sentences) the project's owner left on. A part never set is on."""
    chosen = (project.interstitial_settings or {}).get("steps") or {}
    return {part: bool(chosen.get(part, True)) for part in OPTIONAL_PARTS}


def paper_switches(identifier: str) -> dict[str, bool]:
    """The service's `switches`: read at the moment a step runs, so turning a
    part off applies to papers already open, not only to new ones."""
    paper = (
        InterstitialPaper.objects.select_related("assignment__project")
        .filter(identifier=identifier)
        .first()
    )
    if paper is None or paper.assignment is None:
        return {}
    return pipeline_switches(paper.assignment.project)


def load_warp(commit=None):
    """An approved WARP release's pipeline (the default one without `commit`),
    or None when it is not acquired (the service then refuses work on its
    papers with the command that fixes it)."""
    from apps.interstitial.engine import warp_pipeline
    from apps.warp.core import warp_snapshot

    try:
        return warp_pipeline.WarpPipeline(warp_snapshot.load(commit=commit))
    except warp_snapshot.SnapshotError as exc:
        log.warning("WARP %s is not ready: %s", commit or "default", exc)
        return None


_RELEASES: dict = {}
_RELEASES_LOCK = threading.Lock()


def warp_release(commit):
    """The service's `warp_for`: one pipeline per release per process. A
    release that does not load is not remembered, so acquiring it fixes it
    without a restart."""
    with _RELEASES_LOCK:
        if commit not in _RELEASES:
            pipeline = load_warp(commit)
            if pipeline is None:
                return None
            _RELEASES[commit] = pipeline
        return _RELEASES[commit]


def get_service() -> ReviewService:
    global _service
    with _service_lock:
        if _service is None:
            _service = build_service()
        elif getattr(_service, "config_source", None):
            _service.config = _service.config_source()
        return _service


def set_service(service: ReviewService | None) -> None:
    """Replace the process's service (tests); None rebuilds it on next use."""
    global _service
    with _service_lock:
        _service = service


def enqueue(identifier: str, step: str, profile) -> InterstitialJob:
    """The service's `submit`: a row the worker will pick up."""
    paper = InterstitialPaper.objects.get(identifier=identifier)
    return InterstitialJob.objects.create(
        paper=paper, step=step, profile=profile, requested_by=_actor.get()
    )


@contextmanager
def acting(user):
    token = _actor.set(user)
    try:
        yield
    finally:
        _actor.reset(token)


def display_name(user) -> str:
    """The name the engine writes into a sentence's revision history."""
    return user.get_full_name() or user.get_username()


# ── Access ────────────────────────────────────────────────────────────────────


def require_interstitial_assignment(assignment: Assignment, user) -> Assignment:
    """The annotator's own interstitial assignment, or PermissionDenied."""
    assignment = require_annotation_assignment(
        assignment.document, user, workflow=Workflow.INTERSTITIAL
    )
    if not assignment.project.interstitial_enabled:
        raise PermissionDenied(
            "The interstitial workflow is turned off for this project."
        )
    return assignment


def can_review(project, user) -> bool:
    if user.is_superuser:
        return True
    return ProjectMembership.objects.filter(
        project=project,
        user=user,
        role__in=(ProjectMembership.ROLE_REVIEWER, ProjectMembership.ROLE_ADMIN),
    ).exists()


# ── Papers ────────────────────────────────────────────────────────────────────


def open_paper(assignment: Assignment, user) -> InterstitialPaper:
    """The assignment's paper, created from the document's PDF on first open
    with the project's defaults applied."""
    existing = InterstitialPaper.objects.filter(assignment=assignment).first()
    if existing:
        return existing
    document = assignment.document
    if not document.has_pdf:
        raise ServiceError(
            409, "This document has no PDF. Attach one before working on it."
        )
    service = get_service()
    with document.pdf_file.open("rb") as handle:
        content = handle.read()
    filename = document.pdf_file.name.rsplit("/", 1)[-1] or "article.pdf"
    with transaction.atomic():
        state = service.upload(
            filename, content, commit=pins.commit_for(assignment.project) or None
        )
        paper = InterstitialPaper.objects.get(identifier=state["id"])
        paper.assignment = assignment
        paper.save(update_fields=["assignment"])
        defaults = project_defaults(assignment.project, service, service.warp_of(state))
        if defaults:
            state = service.update(
                paper.identifier,
                {"version": state["version"], **defaults},
                by=display_name(user),
            )
        audit(
            user,
            "interstitial.paper.open",
            paper,
            {"document": document.pk, "defaults": defaults},
        )
    if assignment.status == Assignment.STATUS_ASSIGNED:
        assignment.status = Assignment.STATUS_IN_PROGRESS
        assignment.save(update_fields=["status"])
    return paper


@transaction.atomic
def restart_paper(assignment: Assignment, user) -> InterstitialPaper:
    """Start the assignment's paper again from its PDF, with the project's
    defaults, so the annotator can choose another predicate group or
    conversion after sentences were generated.

    The old paper is detached from the assignment, not deleted: its sentences,
    annotations and working files stay, and the audit log links the two.
    """
    paper = (
        InterstitialPaper.objects.select_for_update()
        .filter(assignment=assignment)
        .first()
    )
    if paper is None:
        raise ServiceError(404, "This assignment has no paper to start again.")
    if paper.busy or get_service().document(paper.identifier).get("busy"):
        raise ServiceError(409, "Wait for the current job to finish.")
    paper.assignment = None
    paper.save(update_fields=["assignment"])
    fresh = open_paper(assignment, user)
    audit(
        user,
        "interstitial.paper.restart",
        fresh,
        {
            "assignment": assignment.pk,
            "previous": paper.identifier,
            "previous_predicate_group": paper.predicate_group,
        },
    )
    return fresh


def project_defaults(project, service, warp) -> dict:
    """The project's interstitial settings, as the engine's update body takes
    them. Only names the paper's release and the engine know are passed on."""
    chosen = project.interstitial_settings or {}
    body = {}
    group = chosen.get("predicate_group")
    if group and group in service.group_names(warp):
        body["predicate_group"] = group
    models = {}
    for step in ("extract", "annotate", "judge"):
        key = (chosen.get("models") or {}).get(step)
        if key and (
            key in service.config["models"] or (step == "judge" and key == NO_JUDGE)
        ):
            models[step] = key
    if models:
        body["models"] = models
    return body


# ── Changes ───────────────────────────────────────────────────────────────────

# The engine methods a person may call, and whether each changes the paper.
READS = {"document", "coverage", "alignments", "download"}
CHANGES = {
    "update",
    "review_annotation",
    "correct_annotation",
    "confirm_coverage",
    "review_alignments",
    "review_judgement",
    "start",
}
# Methods that take `by=`: who acted is recorded in the paper's own history.
TAKES_BY = {
    "update",
    "review_annotation",
    "correct_annotation",
    "confirm_coverage",
    "review_alignments",
    "review_judgement",
}


def perform(paper: InterstitialPaper, user, method: str, *args, **kwargs):
    """Call one engine method for a person, and audit it if it changed anything."""
    if method not in READS | CHANGES:
        raise ValueError(f"not an engine request: {method}")
    service = get_service()
    if method in CHANGES:
        assignment = paper.assignment
        if assignment is None or not assignment_is_editable(assignment):
            raise ServiceError(
                409,
                "This assignment is submitted or reviewed; it is read-only "
                "unless a reviewer returns it.",
            )
    if method in TAKES_BY:
        kwargs["by"] = display_name(user)
    with acting(user):
        result = getattr(service, method)(paper.identifier, *args, **kwargs)
    if method in CHANGES:
        audit(user, f"interstitial.{method}", paper, describe(method, args, result))
    return result


def describe(method, args, result) -> dict:
    """What an audit event records: the request, not the whole paper."""
    diff = {"version": result.get("version") if isinstance(result, dict) else None}
    if method == "start":
        diff["step"] = args[0]
    elif args:
        # finding id and/or request body, as the person sent them
        diff["request"] = list(args)
    return diff


def audit(user, action, paper, diff=None):
    AuditEvent.objects.create(
        actor=user,
        action=action[:50],
        target_type="InterstitialPaper",
        target_id=paper.identifier,
        diff=diff or {},
    )


# ── Jobs (worker side) ───────────────────────────────────────────────────────


def recover_interrupted() -> int:
    """At worker start: jobs a stopped worker left running failed, and their
    papers are marked interrupted so the person can retry. Papers whose jobs
    are still queued stay busy: the worker is about to run them."""
    stale = InterstitialJob.objects.filter(status=InterstitialJob.STATUS_RUNNING)
    count = stale.update(
        status=InterstitialJob.STATUS_FAILED,
        error="Interrupted by a worker restart.",
        finished_at=timezone.now(),
    )
    queued = InterstitialJob.objects.filter(
        status=InterstitialJob.STATUS_PENDING
    ).values_list("paper__identifier", flat=True)
    get_service().store.recover_interrupted(keep=set(queued))
    return count


def next_job() -> InterstitialJob | None:
    with transaction.atomic():
        job = (
            InterstitialJob.objects.select_for_update(skip_locked=True)
            .filter(status=InterstitialJob.STATUS_PENDING)
            .order_by("created_at")
            .first()
        )
        if job is None:
            return None
        job.status = InterstitialJob.STATUS_RUNNING
        job.started_at = timezone.now()
        job.save(update_fields=["status", "started_at"])
        return job


def _shared_conversion(service, paper, step):
    """(document, conversion, the paper's cache path) for a step that reads
    the converted text, or None. A paper and its document share one
    conversion per heading mode, so both workflows' offsets index the same
    characters (apps/documents/text.py)."""
    from apps.interstitial.engine.pipeline import DEFAULT_CONVERSION, conversion_cache

    if step not in ("convert", "extract") or not paper.assignment_id:
        return None
    state = service.store.read(paper.identifier)
    key = "conversion" if step == "convert" else "converted_with"
    conversion = state.get(key) or (DEFAULT_CONVERSION if step == "convert" else "flat")
    directory = service.store.directory(paper.identifier)
    return (
        paper.assignment.document,
        conversion,
        conversion_cache(directory, conversion),
    )


def run_job(job: InterstitialJob) -> InterstitialJob:
    """Run one job to the end. `ReviewService.work` never raises: it saves a
    failure on the paper, which is where this reads the outcome from.

    A step that converts or reads the converted text starts from the
    document's conversion when it has one, and leaves its own for the
    document when it had none."""
    from apps.documents import text as document_text
    from apps.documents.models import DocumentText

    service = get_service()
    paper = job.paper
    shared = _shared_conversion(service, paper, job.step)
    if shared:
        document, conversion, cache = shared
        made = document.texts.filter(
            conversion=conversion, status=DocumentText.STATUS_DONE
        ).first()
        if made and made.markdown and not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(made.markdown, encoding="utf-8")
    service.work(paper.identifier, job.step, job.profile)
    state = service.store.read(paper.identifier)
    if shared and not state.get("error") and cache.exists():
        from apps.interstitial.engine import corpus

        document_text.record(
            document,
            conversion,
            cache.read_text(encoding="utf-8"),
            f"docling {corpus.docling_version() or 'unknown'}",
        )
    if shared and job.step == "convert" and not state.get("error"):
        from apps.documents import bibliography

        bibliography.apply(document, state.get("source_document"), job.requested_by)
    job.error = state.get("error") or ""
    job.status = (
        InterstitialJob.STATUS_FAILED if job.error else InterstitialJob.STATUS_DONE
    )
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "error", "finished_at"])
    if job.requested_by_id:
        audit(
            job.requested_by,
            f"interstitial.job.{job.status}",
            paper,
            {
                "job": job.pk,
                "step": job.step,
                "model": (job.profile or {}).get("model"),
                "seconds": round((job.finished_at - job.started_at).total_seconds(), 1),
                "error": job.error[:500],
                "message": state.get("message"),
            },
        )
    return job
