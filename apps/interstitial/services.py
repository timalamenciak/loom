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

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.ecoskos import gaps, picker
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
from apps.warp import pins, terms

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
    # What exports do with term gaps and prototype terms.
    from apps.ecoskos import export as ecoskos_export

    service.export_terms = ecoskos_export.for_interstitial
    service.extra_search = ecoskos_grounding_search
    return service


def ecoskos_grounding_search(concept, target, prefixes):
    """Search active ecoskos prototype terms during automated grounding."""
    if target is None:
        return []
    queries = [concept.get("label") or "", *(concept.get("synonyms") or [])]
    seen = {}
    for q in queries:
        if not isinstance(q, str) or not q.strip():
            continue
        for candidate in picker.search(q.strip(), target, prefixes):
            cid = candidate.get("id")
            if cid and cid not in seen:
                seen[cid] = candidate
    return list(seen.values())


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
    """The annotator's own interstitial assignment, or PermissionDenied.

    An assignment is interstitial only if its project's workflow was when it
    was made (projects.services), so the project's choice is the switch.
    """
    return require_annotation_assignment(
        assignment.document, user, workflow=Workflow.INTERSTITIAL
    )


def can_review(project, user) -> bool:
    if user.is_superuser:
        return True
    return ProjectMembership.objects.filter(
        project=project,
        user=user,
        role__in=(ProjectMembership.ROLE_REVIEWER, ProjectMembership.ROLE_ADMIN),
    ).exists()


# ── Papers ────────────────────────────────────────────────────────────────────


def paper_can_move(paper: InterstitialPaper) -> bool:
    """Whether an existing interstitial paper has no extraction, findings or
    study design yet, so it can safely move with a project WARP upgrade."""
    state = paper.state or {}
    if not state.get("format") or paper.busy or state.get("busy"):
        return False
    if paper.assignment is None or not assignment_is_editable(paper.assignment):
        return False
    if (
        state.get("extraction")
        or state.get("findings")
        or state.get("design")
        or state.get("predicate_group_locked")
    ):
        return False
    return True


def move_paper_release(paper: InterstitialPaper, commit: str, user) -> bool:
    """Move an untouched interstitial paper to `commit`, updating its schema
    dependency and clearing any predicate group absent from the new release."""
    if not commit or paper.warp_commit == commit or not paper_can_move(paper):
        return False
    warp = warp_release(commit)
    if warp is None:
        return False
    service = get_service()
    old_commit = paper.warp_commit
    with service.store.lock:
        state = service.read(paper.identifier)
        if (
            state.get("busy")
            or state.get("extraction")
            or state.get("findings")
            or state.get("design")
            or state.get("predicate_group_locked")
        ):
            return False
        schema_block = dict(state.get("schema") or {"kind": "warp"})
        schema_block["dependency"] = warp.provenance()
        state["schema"] = schema_block
        cleared_group = None
        allowed = service.group_names(warp)
        if state.get("predicate_group") and state["predicate_group"] not in allowed:
            cleared_group = state.pop("predicate_group")
        state["version"] = state.get("version", 0) + 1
        service.store.save(state)
    paper.refresh_from_db(fields=["state", "warp_commit", "predicate_group", "busy"])
    audit(
        user,
        "interstitial.paper.move_release",
        paper,
        {
            "from": old_commit,
            "to": commit,
            **({"cleared_predicate_group": cleared_group} if cleared_group else {}),
        },
    )
    return True


def _document_source_record(document) -> tuple[dict, str]:
    """The bibliographic fields a Document can seed or backfill into an
    interstitial paper, paired with their provenance source tag."""
    has_bib_metadata = (
        document.source != document.SOURCE_PDF_UPLOAD
        or bool(
            document.doi
            or document.authors
            or document.year
            or document.journal
            or document.pmid
        )
        or AuditEvent.objects.filter(
            action="document.bibliography",
            target_type="Document",
            target_id=str(document.pk),
        ).exists()
    )
    doc_source = "ris" if document.source == document.SOURCE_RIS_IMPORT else "document"
    if not has_bib_metadata:
        return {}, doc_source
    record = {
        "title": document.title,
        "authors": list(document.authors or []),
        "year": document.year,
        "journal": document.journal,
        "doi": document.doi,
        "pmid": document.pmid,
    }
    return record, doc_source


def _backfill_paper_source(paper: InterstitialPaper, document, user) -> bool:
    """Fill blank source_document fields on an existing editable paper from its
    Loom Document (e.g. if Document was updated before or while the paper ran)."""
    doc_record, doc_source = _document_source_record(document)
    if not any(v not in (None, "", []) for v in doc_record.values()):
        return False
    updated = get_service().sync_source(
        paper.identifier,
        doc_record,
        source=doc_source,
        by=display_name(user),
        overwrite=False,
    )
    if updated is None:
        return False
    paper.refresh_from_db(fields=["state", "busy"])
    audit(
        user,
        "interstitial.sync_source",
        paper,
        {"document": document.pk, "source": doc_source, "mode": "backfill"},
    )
    return True


def sync_document_to_papers(
    document,
    user,
    *,
    source: str = "document",
    fields: tuple[str, ...] | None = None,
    clear_missing: bool = False,
    matched_on: str | None = None,
) -> int:
    """Push updated Document bibliographic fields into every editable, non-busy
    interstitial paper attached to `document`. Returns how many papers updated."""
    from apps.documents import bibliography

    wanted = fields or bibliography.EDITABLE_FIELDS
    record = {
        field: (
            list(document.authors or [])
            if field == "authors"
            else getattr(document, field)
        )
        for field in wanted
    }
    service = get_service()
    papers = InterstitialPaper.objects.select_related("assignment__project").filter(
        assignment__document=document
    )
    updated_count = 0
    for paper in papers:
        if (
            paper.assignment is None
            or not assignment_is_editable(paper.assignment)
            or paper.busy
        ):
            continue
        updated = service.sync_source(
            paper.identifier,
            record,
            source=source,
            by=display_name(user),
            overwrite=True,
            clear_missing=clear_missing,
            matched_on=matched_on,
        )
        if updated is not None:
            updated_count += 1
            audit(
                user,
                "interstitial.sync_source",
                paper,
                {"document": document.pk, "source": source, "mode": "overwrite"},
            )
    return updated_count


def open_paper(assignment: Assignment, user) -> InterstitialPaper:
    """The assignment's paper, created from the document's PDF on first open
    with the project's defaults applied."""
    existing = InterstitialPaper.objects.filter(assignment=assignment).first()
    if existing:
        target = pins.commit_for(assignment.project)
        if target and existing.warp_commit != target and paper_can_move(existing):
            move_paper_release(existing, target, user)
        if assignment_is_editable(assignment) and not existing.busy:
            _backfill_paper_source(existing, assignment.document, user)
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
        # Inherit bibliographic metadata from the Loom Document (clean RIS
        # imports, Crossref pulls, or manual edits) so the annotator only has
        # to verify it rather than re-enter.
        doc_record, doc_source = _document_source_record(document)
        if any(v not in (None, "", []) for v in doc_record.values()):
            seeded = service.seed_source(
                paper.identifier, doc_record, source=doc_source
            )
            if seeded is not None:
                state = seeded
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
    "update_source",
    "lookup_source_doi",
    "verify_source",
    "review_annotation",
    "correct_annotation",
    "confirm_coverage",
    "review_alignments",
    "review_judgement",
    "split_finding",
    "reanchor_finding",
    "review_design",
    "start",
}
# Methods that take `by=`: who acted is recorded in the paper's own history.
TAKES_BY = {
    "update",
    "update_source",
    "lookup_source_doi",
    "verify_source",
    "review_annotation",
    "correct_annotation",
    "confirm_coverage",
    "review_alignments",
    "review_judgement",
    "split_finding",
    "reanchor_finding",
    "review_design",
}


def sync_source_to_document(
    paper: InterstitialPaper,
    user,
    *,
    source: str = "human",
    matched_on: str | None = None,
) -> dict:
    """Sync the paper's current source_document fields back to its Loom Document.
    Returns any skipped fields (e.g. a DOI already held by another document)."""
    if not paper.assignment_id:
        return {}
    from apps.documents import bibliography

    paper.refresh_from_db(fields=["state"])
    record = (paper.state.get("source_document") or {}).get("record") or {}
    _, skipped = bibliography.update_document(
        paper.assignment.document,
        {
            field: record.get(field)
            for field in bibliography.EDITABLE_FIELDS
            if field in record or field in ("doi", "pmid", "journal", "year", "authors")
        },
        actor=user,
        source=source,
        matched_on=matched_on,
    )
    return skipped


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


# ── Terms and gaps (the reviewer's picker) ───────────────────────────────────


def _paper_state(paper: InterstitialPaper):
    service = get_service()
    state = service.read(paper.identifier)
    warp = service.warp_of(state)
    if warp is None:
        raise ServiceError(503, "WARP is not loaded.")
    return service, state, warp


def _finding(state, finding_id):
    for finding in state.get("findings") or []:
        if finding["finding_id"] == finding_id:
            return finding
    raise ServiceError(404, "Unknown sentence.")


def _require_editable(paper: InterstitialPaper):
    if paper.assignment is None or not assignment_is_editable(paper.assignment):
        raise ServiceError(
            409,
            "This assignment is submitted or reviewed; it is read-only "
            "unless a reviewer returns it.",
        )


def lookup_terms(paper: InterstitialPaper, target: str, query: str, online: bool):
    """The shared term lookup (apps.warp.terms), for this paper's release."""
    _, _, warp = _paper_state(paper)
    try:
        return terms.lookup(warp.schema, target, query, online=online)
    except LookupError as exc:
        raise ServiceError(400, str(exc))


def _node_slot(warp, state, finding, node: str, var: str) -> tuple[str, str]:
    """(the template variable's target path, what the variable holds now)."""
    envelope = finding.get("annotation") or {}
    records = (envelope.get("fragment") or {}).get("records") or {}
    definition = next(
        (d for d in records.get("node_definitions") or [] if d.get("node") == node),
        None,
    )
    planned: dict = next(
        (
            n
            for n in (envelope.get("grounding") or {}).get("nodes") or []
            if n.get("handle") == node
        ),
        {},
    )
    template = (definition or {}).get("template") or planned.get("template")
    if not template:
        raise ServiceError(400, f"{node} has no node template.")
    current = next(
        (
            f.get("value") or ""
            for f in (definition or {}).get("fillers") or []
            if f.get("var") == var
        ),
        "",
    )
    return f"template:{template}.{var}", current


def choose_term(paper: InterstitialPaper, user, finding_id: str, body: dict):
    """Put a term the reviewer chose into one template variable of a node. A
    prototype term goes in as the lookup offered it (its CURIE where the
    paper's release and the variable take it, its placeholder otherwise),
    with its IRI and release version recorded among the grounding's chosen
    terms."""
    _require_editable(paper)
    _, state, warp = _paper_state(paper)
    finding = _finding(state, finding_id)
    node, var = str(body.get("node") or ""), str(body.get("var") or "")
    path, before = _node_slot(warp, state, finding, node, var)
    value, label = str(body.get("id") or ""), str(body.get("label") or "")
    if not value:
        raise ServiceError(400, "Choose a term.")
    curie = picker.curie_of(value)
    if curie:
        try:
            chosen = picker.selection(curie, value)
        except LookupError as exc:
            raise ServiceError(400, str(exc))
        label = chosen["label"]
    else:
        chosen = {
            "id": value,
            "label": label,
            "source": str(body.get("provider") or ""),
        }
    chosen["target"] = path
    result = perform(
        paper,
        user,
        "correct_annotation",
        finding_id,
        {
            "version": body.get("version"),
            "corrections": [{"node": node, "var": var, "value": value, "label": label}],
            "note": f"term chosen for {node} {var}",
        },
        selected=[chosen],
    )
    for key in gaps.keys_in(before):
        for made in gaps.GapFlag.objects.filter(key=key):
            gaps.resolve(made, user, value)
    return result


def node_definition(paper: InterstitialPaper, finding_id: str, node: str):
    """(the node's definition in a sentence's annotation or None, whether the
    annotation has that node at all)."""
    _, state, _ = _paper_state(paper)
    finding = _finding(state, finding_id)
    records = ((finding.get("annotation") or {}).get("fragment") or {}).get(
        "records"
    ) or {}
    known = any(n.get("id") == node for n in records.get("nodes") or [])
    found = next(
        (d for d in records.get("node_definitions") or [] if d.get("node") == node),
        None,
    )
    return found, known


def curate(
    paper: InterstitialPaper,
    user,
    finding_id: str,
    corrections: list,
    *,
    selected=(),
    note: str = "",
):
    """A curator's correction of one sentence's annotation (apps.ecoskos
    .curation). Unlike a reviewer's, it applies to a submitted paper too: it
    decides gap flags across papers. It is a manual edit like any other: the
    earlier fragment is kept, and the sentence must be accepted again."""
    service = get_service()
    state = service.read(paper.identifier)
    with acting(user):
        result = service.correct_annotation(
            paper.identifier,
            finding_id,
            {
                "version": state["version"],
                "corrections": corrections,
                "note": note,
            },
            by=display_name(user),
            selected=list(selected),
        )
    audit(
        user,
        "interstitial.curate",
        paper,
        {"version": result.get("version"), "finding": finding_id, "note": note},
    )
    return result


def flag_gap(paper: InterstitialPaper, user, finding_id: str, body: dict):
    """One click: the phrase no term fits, at its own slot (a node's template
    variable, or a statement slot). A node variable then holds the flag's
    placeholder. Returns {state, flag, placed}."""
    _require_editable(paper)
    _, state, warp = _paper_state(paper)
    finding = _finding(state, finding_id)
    node, var = str(body.get("node") or ""), str(body.get("var") or "")
    if node:
        path, current = _node_slot(warp, state, finding, node, var)
    else:
        path, current = str(body.get("target") or ""), ""
    try:
        slot = terms.target(warp.schema, path)
    except LookupError as exc:
        raise ServiceError(400, str(exc))
    sentence, source = gaps.sentence_context(finding)
    try:
        made = gaps.flag(
            user=user,
            workflow="interstitial",
            assignment=paper.assignment,
            slot_path=slot.path,
            slot_type=slot.as_dict(),
            phrase=str(body.get("phrase") or ""),
            sentence=sentence,
            source_span=source,
            note=str(body.get("note") or ""),
            searches=body.get("searches") or [],
            candidates=body.get("candidates") or [],
            paper=paper,
            finding_id=finding_id,
            node_handle=node,
        )
    except ValueError as exc:
        raise ServiceError(400, str(exc))
    placed, result = False, None
    if node and made.key not in gaps.keys_in(current):
        try:
            result = perform(
                paper,
                user,
                "correct_annotation",
                finding_id,
                {
                    "version": body.get("version"),
                    "corrections": [
                        {
                            "node": node,
                            "var": var,
                            "value": made.placeholder,
                            "label": made.phrase,
                        }
                    ],
                    "note": f"gap flagged for {node} {var}",
                },
            )
            placed = True
        except ServiceError as error:
            # The flag stands; the node is not changed (its other parts are
            # not ready). Say so rather than fail the click.
            result = {"message": error.message}
    else:
        placed = made.key in gaps.keys_in(current)
    return {
        "state": result if isinstance(result, dict) and "findings" in result else None,
        "message": (result or {}).get("message") if not placed else None,
        "flag": {"key": made.key, "placeholder": made.placeholder},
        "placed": placed,
    }


# ── Stage 5: NetworkX Article Graph, Node Bulk Grounding & SKOS Export ───────


def _paper_synonyms(paper: InterstitialPaper) -> list[dict]:
    from apps.ecoskos.models import SynonymRecord

    return [
        {
            "id": row.pk,
            "target_curie": row.target_curie,
            "target_iri": row.target_iri,
            "target_label": row.target_label,
            "synonym_label": row.synonym_label,
            "slot_path": row.slot_path,
            "finding_id": row.finding_id,
        }
        for row in SynonymRecord.objects.filter(paper=paper)
    ]


def paper_graph(paper: InterstitialPaper):
    """Build the NetworkX MultiDiGraph and Stage 5 UI payload for one paper."""
    from apps.ecoskos import skos_export
    from apps.warp.core import article_graph

    service, state, warp = _paper_state(paper)
    shown = service.show(state)
    synonyms = _paper_synonyms(paper)
    candidates, syn_rows = skos_export.collect_paper_candidates(paper, shown)
    graph = article_graph.build_interstitial_graph(
        warp.schema, shown, synonyms=synonyms
    )
    payload = article_graph.to_ui_payload(
        graph,
        synonyms=synonyms,
        skos_counts={
            "skos_candidates": len(candidates),
            "skos_synonyms": len(syn_rows),
        },
    )
    return graph, payload


def choose_node_term(paper: InterstitialPaper, user, body: dict):
    """Apply a chosen term to a template variable across every occurrence of a
    merged canonical node in the paper's Stage 5 graph."""
    _require_editable(paper)
    occurrences = body.get("occurrences")
    if not isinstance(occurrences, list) or not occurrences:
        raise ServiceError(400, "Specify at least one node occurrence to update.")
    var = str(body.get("var") or "")
    term_id = str(body.get("id") or "")
    term_label = str(body.get("label") or "")
    provider = str(body.get("provider") or "")
    if not var or not term_id:
        raise ServiceError(400, "Choose a variable and term.")
    updated = 0
    last_state = None
    for occ in occurrences:
        fid = str((occ or {}).get("finding_id") or "")
        nh = str((occ or {}).get("node_handle") or "")
        if not fid or not nh:
            continue
        service = get_service()
        current_version = service.read(paper.identifier)["version"]
        last_state = choose_term(
            paper,
            user,
            fid,
            {
                "version": current_version,
                "node": nh,
                "var": var,
                "id": term_id,
                "label": term_label,
                "provider": provider,
            },
        )
        updated += 1
    if not updated:
        raise ServiceError(400, "No matching node occurrences were updated.")
    _, graph_payload = paper_graph(paper)
    return {"state": last_state, "graph": graph_payload, "updated": updated}


def flag_node_gap(paper: InterstitialPaper, user, body: dict):
    """Flag a template variable as a term gap across every occurrence of a
    merged canonical node in Stage 5."""
    _require_editable(paper)
    occurrences = body.get("occurrences")
    if not isinstance(occurrences, list) or not occurrences:
        raise ServiceError(400, "Specify at least one node occurrence to flag.")
    var = str(body.get("var") or "")
    phrase = str(body.get("phrase") or "").strip()
    if not var or not phrase:
        raise ServiceError(400, "Provide the variable and phrase to flag.")
    updated = 0
    last_state = None
    last_flag = None
    for occ in occurrences:
        fid = str((occ or {}).get("finding_id") or "")
        nh = str((occ or {}).get("node_handle") or "")
        if not fid or not nh:
            continue
        service = get_service()
        current_version = service.read(paper.identifier)["version"]
        made = flag_gap(
            paper,
            user,
            fid,
            {
                "version": current_version,
                "node": nh,
                "var": var,
                "phrase": phrase,
                "note": str(body.get("note") or ""),
                "searches": body.get("searches") or [],
                "candidates": body.get("candidates") or [],
            },
        )
        if made.get("state"):
            last_state = made["state"]
        last_flag = made.get("flag")
        updated += 1
    _, graph_payload = paper_graph(paper)
    return {
        "state": last_state or get_service().document(paper.identifier),
        "graph": graph_payload,
        "flag": last_flag,
        "updated": updated,
    }


def add_synonym(paper: InterstitialPaper, user, body: dict):
    """Record a reviewer-approved synonym (`skos:altLabel`) for an existing
    ontology or ecoskos term, emitted in Stage 5's `.ecoskos.ttl` export."""
    from apps.ecoskos import skos_export
    from apps.ecoskos.models import SynonymRecord
    from apps.ecoskos.services import active_release
    from apps.warp.core import warp_identifiers

    _require_editable(paper)
    if paper.assignment is None:
        raise ServiceError(409, "This paper is not attached to an assignment.")
    _, _, warp = _paper_state(paper)
    target_curie = str(body.get("target_curie") or body.get("id") or "").strip()
    synonym_label = " ".join(
        str(body.get("synonym_label") or body.get("phrase") or "").split()
    )
    target_label = " ".join(str(body.get("target_label") or "").split())
    if not target_curie or not synonym_label:
        raise ServiceError(400, "Provide both the target term and the synonym phrase.")
    if target_curie.startswith("TODO:gap-"):
        raise ServiceError(
            400, "Cannot attach a synonym to an unresolved gap placeholder."
        )
    prefixes = warp_identifiers.PrefixMap(warp.schema).map
    expanded = skos_export.expand_term_iri(
        str(body.get("target_iri") or target_curie), prefixes
    )
    if expanded is None:
        raise ServiceError(400, f"Cannot resolve IRI for {target_curie!r}.")
    release = active_release()
    rec, created = SynonymRecord.objects.get_or_create(
        paper=paper,
        target_iri=str(expanded),
        synonym_label=synonym_label[:500],
        defaults={
            "project": paper.assignment.project,
            "document": paper.assignment.document,
            "finding_id": str(body.get("finding_id") or "")[:40],
            "node_handle": str(body.get("node_handle") or "")[:120],
            "slot_path": str(body.get("slot_path") or "")[:300],
            "target_curie": target_curie[:120],
            "target_label": target_label[:500],
            "sentence": str(body.get("sentence") or "")[:2000],
            "ecoskos_version": release.version if release else "",
            "created_by": user,
        },
    )
    if created:
        audit(
            user,
            "ecoskos.synonym.add",
            paper,
            {
                "synonym_id": rec.pk,
                "target_curie": rec.target_curie,
                "target_iri": rec.target_iri,
                "synonym_label": rec.synonym_label,
            },
        )
    _, graph_payload = paper_graph(paper)
    return {
        "created": created,
        "synonym": {
            "id": rec.pk,
            "target_curie": rec.target_curie,
            "target_iri": rec.target_iri,
            "target_label": rec.target_label,
            "synonym_label": rec.synonym_label,
        },
        "graph": graph_payload,
    }


def export_graph(paper: InterstitialPaper, fmt: str) -> tuple[bytes, str, str]:
    """Export the paper's NetworkX article graph as JSON or GraphML."""
    from pathlib import Path

    from apps.warp.core import article_graph

    graph, _ = paper_graph(paper)
    stem = Path(graph.graph.get("filename") or paper.identifier).stem
    if fmt == "graphml":
        return (
            article_graph.to_graphml(graph),
            "application/graphml+xml; charset=utf-8",
            f"{stem}.article-graph.graphml",
        )
    return (
        article_graph.to_node_link_json(graph),
        "application/json; charset=utf-8",
        f"{stem}.article-graph.json",
    )


def export_skos(paper: InterstitialPaper, user) -> tuple[bytes, dict, str]:
    """Export the paper's ecoskos-compliant SKOS Turtle file."""
    from pathlib import Path

    from apps.ecoskos import skos_export
    from apps.warp.core import warp_identifiers

    service, state, warp = _paper_state(paper)
    shown = service.show(state)
    prefixes = warp_identifiers.PrefixMap(warp.schema).map
    data, summary = skos_export.export_paper_skos(
        paper, shown, prefix_map=prefixes, user=user
    )
    stem = Path(shown.get("filename") or paper.identifier).stem
    return data, summary, f"{stem}.ecoskos.ttl"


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
    if job.step == "annotate":
        # What the model could not ground, as flags a curator can see.
        gaps.sync_model(paper, state, job.requested_by)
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
