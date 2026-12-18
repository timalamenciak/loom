"""Business logic for projects: RIS import, PDF attachment, assignment."""

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import rispy
from django.conf import settings
from django.core.files.base import File
from django.db import models, transaction

from apps.audit.models import AuditEvent
from apps.documents import text as document_text

from .models import Assignment, Document, Project, Workflow
from .upload_validation import (
    validate_bundle_upload,
    validate_pdf_upload,
    validate_ris_upload,
)

# ---------------------------------------------------------------------------
# RIS import
# ---------------------------------------------------------------------------


def _ris_title(rec: dict) -> str:
    return (rec.get("title") or rec.get("primary_title") or "").strip() or "Untitled"


def _ris_authors(rec: dict) -> list[str]:
    for key in ("authors", "first_authors", "secondary_authors"):
        val = rec.get(key)
        if val:
            return list(val)
    return []


def _ris_year(rec: dict) -> int | None:
    for key in ("year", "publication_year"):
        val = rec.get(key)
        if val:
            s = str(val).split("/")[0].split("-")[0].strip()
            if s.isdigit():
                return int(s)
    return None


def _ris_doi(rec: dict) -> str | None:
    doi = (rec.get("doi") or "").strip()
    return doi or None


def _ris_pmid(rec: dict) -> str:
    for key in ("pmid", "accession_number"):
        val = str(rec.get(key) or "").strip()
        if val and re.fullmatch(r"(?:PMID:\s*)?\d{4,12}", val, re.I):
            return re.sub(r"^PMID:\s*", "", val, flags=re.I)
    return ""


def _ris_journal(rec: dict) -> str:
    for key in ("journal_name", "secondary_title", "alternate_title3", "periodical"):
        val = (rec.get(key) or "").strip()
        if val:
            return val
    return ""


def _find_duplicate(project: Project, doi: str | None, title: str) -> Document | None:
    if doi:
        doc = Document.objects.filter(project=project, doi=doi).first()
        if doc:
            return doc
    return Document.objects.filter(project=project, title__iexact=title).first()


def import_ris_file(
    project: Project, file_obj
) -> tuple[list[Document], list[Document]]:
    """Parse *file_obj* as RIS and create Documents. Returns (created, skipped)."""
    validate_ris_upload(file_obj)
    file_obj.seek(0)
    raw = file_obj.read()
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw

    try:
        records = list(rispy.load(io.StringIO(text)))
    except Exception as exc:
        raise ValueError(f"Could not parse RIS file: {exc}") from exc

    created: list[Document] = []
    skipped: list[Document] = []

    for rec in records:
        title = _ris_title(rec)
        doi = _ris_doi(rec)

        duplicate = _find_duplicate(project, doi, title)
        if duplicate:
            skipped.append(duplicate)
            continue

        abstract = (rec.get("abstract") or "").strip()

        doc = Document.objects.create(
            project=project,
            source=Document.SOURCE_RIS_IMPORT,
            title=title,
            authors=_ris_authors(rec),
            year=_ris_year(rec),
            doi=doi,
            pmid=_ris_pmid(rec),
            journal=_ris_journal(rec),
            abstract=abstract,
            ris_raw=rec,
        )
        # Abstract-only records are annotatable at once, on their abstract.
        document_text.request(doc)
        created.append(doc)

    return created, skipped


# ---------------------------------------------------------------------------
# ZIP bundle import
# ---------------------------------------------------------------------------


@dataclass
class BundleImportResult:
    created: list[Document] = field(default_factory=list)
    skipped: list[Document] = field(default_factory=list)
    attached: list[Document] = field(default_factory=list)
    already_had_pdf: list[Document] = field(default_factory=list)
    unmatched_pdfs: list[str] = field(default_factory=list)


def _normalized_match_key(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _attachment_names(rec: dict) -> list[str]:
    names: list[str] = []
    for key in ("file_attachments1", "file_attachments2"):
        values = rec.get(key) or []
        if isinstance(values, str):
            values = [values]
        for value in values:
            for part in str(value).split(";"):
                name = part.strip().replace("\\", "/").rsplit("/", 1)[-1]
                if name:
                    names.append(name)
    return names


def _document_for_ris_record(project: Project, rec: dict) -> Document | None:
    return _find_duplicate(project, _ris_doi(rec), _ris_title(rec))


def _pdf_match_indexes(
    project: Project,
    records: list[dict],
) -> tuple[dict[str, Document], list[tuple[str, Document]]]:
    exact: dict[str, Document] = {}
    doi_refs: list[tuple[str, Document]] = []

    for rec in records:
        doc = _document_for_ris_record(project, rec)
        if not doc:
            continue

        title_key = _normalized_match_key(_ris_title(rec))
        if title_key:
            exact[title_key] = doc

        doi_key = _normalized_match_key(_ris_doi(rec))
        if doi_key:
            doi_refs.append((doi_key, doc))

        for name in _attachment_names(rec):
            attachment_key = _normalized_match_key(Path(name).stem)
            if attachment_key:
                exact[attachment_key] = doc

    return exact, doi_refs


def _match_pdf_to_document(
    filename: str,
    exact: dict[str, Document],
    doi_refs: list[tuple[str, Document]],
) -> Document | None:
    stem_key = _normalized_match_key(Path(filename).stem)
    if not stem_key:
        return None

    if stem_key in exact:
        return exact[stem_key]

    doi_matches = [doc for doi_key, doc in doi_refs if doi_key in stem_key]
    if len({doc.pk for doc in doi_matches}) == 1:
        return doi_matches[0]
    return None


def import_zipped_ris_bundle(project: Project, file_obj) -> BundleImportResult:
    """Import one RIS file and matching article PDFs from a ZIP archive.

    Each attached PDF is queued for conversion (the job worker converts it),
    so a large bundle never waits on docling inside a web request.
    """
    result = BundleImportResult()
    validate_bundle_upload(file_obj)
    file_obj.seek(0)

    try:
        archive = zipfile.ZipFile(file_obj)
    except zipfile.BadZipFile as exc:
        raise ValueError("Upload a valid .zip file.") from exc

    with archive:
        entries = [
            info
            for info in archive.infolist()
            if not info.is_dir() and not info.filename.startswith("__MACOSX/")
        ]
        if len(entries) > settings.MAX_BUNDLE_FILES:
            raise ValueError(
                f"The ZIP archive contains more than {settings.MAX_BUNDLE_FILES} files."
            )

        total_size = sum(info.file_size for info in entries)
        if total_size > settings.MAX_BUNDLE_UNCOMPRESSED_BYTES:
            limit_mb = settings.MAX_BUNDLE_UNCOMPRESSED_BYTES // (1024 * 1024)
            raise ValueError(
                f"The ZIP archive expands beyond the {limit_mb} MB safety limit."
            )

        for info in entries:
            if info.flag_bits & 0x1:
                raise ValueError("Encrypted ZIP entries are not supported.")
            if info.file_size and (
                info.file_size / max(1, info.compress_size)
                > settings.MAX_ZIP_COMPRESSION_RATIO
            ):
                raise ValueError(
                    f'The ZIP entry "{Path(info.filename).name}" has an unsafe '
                    "compression ratio."
                )
            if (
                info.filename.lower().endswith(".pdf")
                and info.file_size > settings.MAX_PDF_UPLOAD_BYTES
            ):
                raise ValueError(
                    f'The PDF "{Path(info.filename).name}" exceeds the upload limit.'
                )
            if (
                info.filename.lower().endswith(".ris")
                and info.file_size > settings.MAX_RIS_UPLOAD_BYTES
            ):
                raise ValueError("The RIS file in the ZIP exceeds the upload limit.")
        ris_entries = [
            info for info in entries if info.filename.lower().endswith(".ris")
        ]
        if not ris_entries:
            raise ValueError("The ZIP archive must contain one .ris file.")
        if len(ris_entries) > 1:
            raise ValueError("The ZIP archive must contain exactly one .ris file.")

        ris_bytes = archive.read(ris_entries[0])
        ris_text = ris_bytes.decode("utf-8", errors="replace")
        try:
            records = list(rispy.load(io.StringIO(ris_text)))
        except Exception as exc:
            raise ValueError(f"Could not parse RIS file: {exc}") from exc

        result.created, result.skipped = import_ris_file(project, io.StringIO(ris_text))
        exact, doi_refs = _pdf_match_indexes(project, records)

        for info in entries:
            if not info.filename.lower().endswith(".pdf"):
                continue

            safe_name = Path(info.filename).name
            doc = _match_pdf_to_document(safe_name, exact, doi_refs)
            if not doc:
                result.unmatched_pdfs.append(safe_name)
                continue
            if doc.has_pdf:
                result.already_had_pdf.append(doc)
                continue

            attach_pdf_to_document(doc, io.BytesIO(archive.read(info)), safe_name)
            result.attached.append(doc)

    return result


# ---------------------------------------------------------------------------
# PDF attachment
# ---------------------------------------------------------------------------


def attach_pdf_to_document(
    doc: Document, file_obj, filename: str = "document.pdf", actor=None
) -> Document:
    """Store *file_obj* as the Document's PDF; compute SHA-256. Returns the updated doc."""
    validate_pdf_upload(file_obj)
    file_obj.seek(0)
    sha256 = _hash_limited_upload(file_obj, settings.MAX_PDF_UPLOAD_BYTES, "PDF files")
    file_obj.seek(0)
    safe_name = Path(filename).name or "document.pdf"
    doc.pdf_file.save(safe_name, File(file_obj), save=False)
    doc.sha256 = sha256
    doc.save(update_fields=["pdf_file", "sha256"])
    document_text.request_on_commit(doc, actor=actor)
    return doc


def _hash_limited_upload(file_obj, maximum: int, label: str) -> str:
    hasher = hashlib.sha256()
    total = 0
    if hasattr(file_obj, "chunks"):
        chunks = file_obj.chunks()
    else:
        chunks = iter(lambda: file_obj.read(1024 * 1024), b"")
    for chunk in chunks:
        total += len(chunk)
        if total > maximum:
            limit_mb = maximum // (1024 * 1024)
            raise ValueError(f"{label} may not exceed {limit_mb} MB.")
        hasher.update(chunk)
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------


def assign_document(
    project: Project,
    document: Document,
    annotator,
    assigned_by,
) -> Assignment:
    """Create or replace an assignment for (document, annotator).

    The assignment takes the project's workflow. The interstitial workflow
    reads the paper's PDF; ValueError says when it is missing.
    """
    workflow = project.workflow
    if workflow == Workflow.INTERSTITIAL and not document.has_pdf:
        raise ValueError(
            "The interstitial workflow reads the paper's PDF; attach one first."
        )
    assignment, _ = Assignment.objects.update_or_create(
        document=document,
        annotator=annotator,
        defaults={
            "project": project,
            "assigned_by": assigned_by,
            "status": Assignment.STATUS_ASSIGNED,
            "workflow": workflow,
        },
    )
    return assignment


def assign_documents(
    project: Project,
    documents,
    annotators,
    assigned_by,
) -> tuple[int, int, list[str]]:
    """Assign every document to every annotator, leaving existing work alone.

    Unlike ``assign_document`` (which resets an existing pair to ``assigned``),
    pairs that already exist are skipped so a bulk action can never wipe an
    annotator's submitted status. A pair the project's workflow refuses (e.g.
    interstitial without a PDF) is left out and described in the returned
    problems. Returns ``(created, skipped, problems)``.
    """
    existing = set(
        Assignment.objects.filter(
            document__in=documents, annotator__in=annotators
        ).values_list("document_id", "annotator_id")
    )
    created = skipped = 0
    problems: list[str] = []
    for document in documents:
        for annotator in annotators:
            if (document.pk, annotator.pk) in existing:
                skipped += 1
                continue
            try:
                assign_document(project, document, annotator, assigned_by)
            except ValueError as exc:
                problems.append(f"{document.title[:60]} ({annotator.username}): {exc}")
            else:
                created += 1
    return created, skipped, problems


def started_assignments(project: Project):
    """The project's assignments that hold work in either workflow: past
    ``assigned``, or with a manual annotation set or an interstitial paper."""
    return project.assignments.filter(
        ~models.Q(status=Assignment.STATUS_ASSIGNED)
        | models.Q(annotation_set__isnull=False)
        | models.Q(interstitial_paper__isnull=False)
    )


def workflow_locked(project: Project) -> bool:
    """Whether the project's workflow can no longer change: once work has
    started, moving it would strand that work where its views refuse it."""
    return started_assignments(project).exists()


def set_project_workflow(project: Project, workflow: str, actor) -> int:
    """Move the project, and every assignment in it, to ``workflow``.

    Refused (ValueError) once any assignment has started. Returns how many
    assignments moved.
    """
    if workflow not in Workflow.values:
        raise ValueError(f"Unknown workflow: {workflow!r}.")
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project.pk)
        before = project.workflow
        if workflow == before:
            return 0
        if workflow_locked(project):
            raise ValueError(
                "Work has started in this project, so its workflow can no "
                "longer change."
            )
        moved = project.assignments.exclude(workflow=workflow).update(workflow=workflow)
        project.workflow = workflow
        project.save(update_fields=["workflow", "updated_at"])
        AuditEvent.objects.create(
            actor=actor,
            action="project.workflow.update",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "before": {"workflow": before},
                "after": {"workflow": workflow},
                "assignments_moved": moved,
            },
        )
    return moved


def return_notes(assignments) -> dict[int, dict]:
    """Why each returned assignment came back: the note, reviewer and time of
    its latest `assignment.return` event, by assignment pk.

    Both workflows record a reviewer's decision in the audit log, so the note
    is read from there rather than copied onto the assignment. Assignments
    that are not returned get nothing: an old note no longer applies.
    """
    returned = {
        str(a.pk): a.pk for a in assignments if a.status == Assignment.STATUS_RETURNED
    }
    notes: dict[int, dict] = {}
    if not returned:
        return notes
    events = AuditEvent.objects.filter(
        action="assignment.return",
        target_type="Assignment",
        target_id__in=list(returned),
    ).select_related("actor")
    for event in events.order_by("ts"):  # the latest return wins
        actor = event.actor
        notes[returned[event.target_id]] = {
            "note": (event.diff or {}).get("note", ""),
            "by": (actor.get_full_name() or actor.username) if actor else "",
            "at": event.ts,
        }
    return notes


def can_unassign(assignment: Assignment) -> bool:
    """An assignment can be withdrawn only before any work exists on it:
    no interstitial paper (deleting would cascade to it)."""
    return (
        assignment.status == Assignment.STATUS_ASSIGNED
        and getattr(assignment, "interstitial_paper", None) is None
    )


def delete_project(project: Project, actor) -> dict:
    """Delete a project transactionally and remove its stored PDFs after commit."""
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project.pk)
        files = [
            (document.pdf_file.storage, document.pdf_file.name)
            for document in project.documents.exclude(pdf_file="")
            if document.pdf_file
        ]
        summary = {
            "name": project.name,
            "documents": project.documents.count(),
            "members": project.memberships.count(),
            "assignments": project.assignments.count(),
        }
        AuditEvent.objects.create(
            actor=actor,
            action="project.delete",
            target_type="Project",
            target_id=str(project.pk),
            diff=summary,
        )
        project.delete()

        # Delete files immediately after project deletion
        for storage, name in files:
            if name:
                storage.delete(name)

    return summary
