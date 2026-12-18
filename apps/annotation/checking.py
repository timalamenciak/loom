"""WARP's own checks over a whole annotation, and its export.

A statement's quick check (services.check_statement) is LinkML and
identifiers on the statement alone, in process. This is the rest: the set's
statements that pass their quick check are assembled as one StatementSet,
derived with WARP's scripts, checked with WARP's scripts and rendered, in
the snapshot's worker. It runs in the job worker (`process_jobs`, queue
"annotation"), because WARP's scripts take seconds. Each statement keeps its
rendering; the set keeps the messages, by statement.

The export is the same assembly over the statements a person has finished
(complete, reviewed, gold; or gold only), refused with every reason unless
exactly what is written passes.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable

import yaml
from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit
from apps.warp.core import gap_text, warp_assemble, warp_fragment, warp_validate

from . import fragments
from .models import AnnotationSet, Statement

CHECK_FORMAT = "loom-manual-check/1"
EXPORTER_VERSION = "loom-manual-export/1"
FINISHED = (Statement.STATUS_COMPLETE, Statement.STATUS_REVIEWED, Statement.STATUS_GOLD)


class ExportError(RuntimeError):
    def __init__(self, message: str, reasons: Iterable[str] = ()):
        self.reasons = list(reasons)
        super().__init__(message)


def _schema(aset):
    from . import services

    return services.schema_of(aset)


def passing(statements: Iterable[Statement]) -> list[Statement]:
    return [s for s in statements if (s.validation or {}).get("valid")]


def handle_of(statement_id: str) -> str:
    """`warp:statement/.../m-s4` -> `@s4`: the manual unit's handle."""
    return "@" + statement_id.rsplit(f"/{warp_fragment.MANUAL_UNIT}-", 1)[-1]


def statements_hash(aset: AnnotationSet, schema, statements) -> str:
    """What a check of these statements covers: their fragment as of a fixed
    moment, so the hash changes with the records and not with the clock."""
    return fragments.fragment_hash(
        fragments.build(
            aset, schema, statements, reach_only=True, created=fragments.CHECKED_AS_OF
        )
    )


def assemble(
    aset: AnnotationSet, schema, statements, *, created=None, kept=None, substitute=None
) -> dict:
    """The StatementSet of `statements`. `kept` ({placeholder: phrase}): gaps a
    curator kept as text, which an export does not carry as placeholders."""
    fragment = fragments.build(
        aset, schema, statements, reach_only=True, created=created
    )
    if kept:
        fragment = {
            **fragment,
            "records": gap_text.keep_as_text(fragment["records"], kept),
        }
    if substitute:
        fragment = {
            **fragment,
            "records": gap_text.substitute(fragment["records"], substitute),
        }
    if fragment["refused"]:
        raise warp_assemble.AssemblyError(
            "; ".join(r["reason"] for r in fragment["refused"])
        )
    return warp_assemble.build(
        schema,
        fragments.source_state(aset),
        {warp_fragment.MANUAL_UNIT: fragment},
        person=fragments.person(aset),
        annotation=fragments.annotation_key(aset),
    )


def kept_as_text(aset: AnnotationSet) -> dict[str, str]:
    """{placeholder: phrase} of this set's gaps a curator kept as text."""
    from apps.ecoskos.models import GapFlag

    return {
        flag.placeholder: flag.phrase
        for flag in GapFlag.objects.filter(
            assignment=aset.assignment, status="kept_as_text"
        )
    }


def _grounding(aset, substitute=None) -> dict[str, dict]:
    chosen = list(aset.selected_terms)
    chosen += [
        {"id": v, "source": "replacement"}
        for v in sorted(set((substitute or {}).values()))
    ]
    for rec in aset.records.filter(collection="studies"):
        for curie in (rec.record or {}).get("place") or []:
            if isinstance(curie, str) and curie.startswith("ISO3166-2:"):
                chosen.append({"id": curie, "source": "iso3166-2"})
    return {warp_fragment.MANUAL_UNIT: {"selected_terms": chosen}}


# ── the worker's queue ───────────────────────────────────────────────────────


def request(aset: AnnotationSet, user=None) -> None:
    """Queue a check of the set (again, if one is queued or done)."""
    now = timezone.now()
    # A running check is not interrupted; it sees the later request and is
    # queued again when it ends.
    AnnotationSet.objects.filter(
        pk=aset.pk, check_status=AnnotationSet.CHECK_RUNNING
    ).update(check_requested_at=now)
    AnnotationSet.objects.filter(pk=aset.pk).exclude(
        check_status=AnnotationSet.CHECK_RUNNING
    ).update(check_status=AnnotationSet.CHECK_PENDING, check_requested_at=now)
    aset.refresh_from_db(fields=["check_status", "check_requested_at"])
    if user is not None:
        emit(user, "annotation.check.request", "AnnotationSet", aset.pk, {})


def recover_interrupted() -> int:
    return AnnotationSet.objects.filter(
        check_status=AnnotationSet.CHECK_RUNNING
    ).update(check_status=AnnotationSet.CHECK_PENDING)


def claim() -> AnnotationSet | None:
    with transaction.atomic():
        aset = (
            AnnotationSet.objects.select_for_update(skip_locked=True)
            .filter(check_status=AnnotationSet.CHECK_PENDING)
            .order_by("check_requested_at")
            .first()
        )
        if aset is None:
            return None
        aset.check_status = AnnotationSet.CHECK_RUNNING
        aset.save(update_fields=["check_status"])
        return aset


def run(aset: AnnotationSet) -> AnnotationSet:
    """Check one claimed set to the end. Never raises: a failure is saved."""
    try:
        result = check(aset)
        status = AnnotationSet.CHECK_DONE
    except Exception as exc:  # the check could not be made: say so
        result = {"format": CHECK_FORMAT, "error": str(exc), "valid": None}
        status = AnnotationSet.CHECK_FAILED
    aset.check_result = result
    aset.check_finished_at = timezone.now()
    # A request made while this ran asks for another run.
    requested_since = bool(aset.check_requested_at) and (
        AnnotationSet.objects.filter(
            pk=aset.pk, check_requested_at__gt=aset.check_requested_at
        ).exists()
    )
    aset.check_status = AnnotationSet.CHECK_PENDING if requested_since else status
    aset.save(update_fields=["check_result", "check_finished_at", "check_status"])
    return aset


def check(aset: AnnotationSet) -> dict[str, Any]:
    """Assemble, derive, check and render the set's passing statements;
    save each one's rendering and return the set's result."""
    schema = _schema(aset)
    statements = list(aset.statements.all())
    included = passing(statements)
    result: dict[str, Any] = {
        "format": CHECK_FORMAT,
        "warp_commit": aset.warp_commit,
        "checked_at": timezone.now().isoformat(timespec="seconds"),
        "included": [s.handle for s in included],
        "skipped": [s.handle for s in statements if s not in included],
        "statements_hash": statements_hash(aset, schema, included) if included else "",
        "valid": None,
        "errors": 0,
        "warnings": 0,
        "not_run": [],
        "by_statement": {},
        "general": [],
        "error": None,
    }
    studies = [r for r in aset.records.all() if r.collection == "studies"]
    if not included and not studies:
        result["error"] = "no statement passes its own check yet"
        return result
    try:
        built = assemble(aset, schema, included)
    except Exception as exc:
        result["error"] = f"the statements could not be assembled: {exc}"
        return result
    validation = warp_validate.validate(
        schema,
        built["statement_set"],
        statement_findings=built["statement_findings"],
        groundings=_grounding(aset),
    )
    result.update(
        valid=validation["valid"],
        errors=validation["errors"],
        warnings=validation["warnings"],
        not_run=validation["not_run"],
    )
    for layer in validation["layers"]:
        for message in layer["messages"]:
            entry = {
                "layer": layer["layer"],
                "check": layer["check"],
                "severity": message["severity"],
                "message": message["message"],
            }
            sid = message.get("statement_id")
            if sid:
                result["by_statement"].setdefault(handle_of(sid), []).append(entry)
            else:
                result["general"].append(entry)
    for item in built.get("ungrouped") or []:
        result["by_statement"].setdefault(handle_of(item["statement"]), []).append(
            {
                "layer": "group",
                "check": "derivation",
                "severity": "warning",
                "message": item["reason"],
            }
        )
    try:
        rendered = warp_validate.render(
            schema, built["statement_set"], _grounding(aset)
        )
        texts = {handle_of(sid): text for sid, text in rendered["statements"].items()}
        rule = rendered.get("rule")
    except Exception as exc:
        texts, rule = {}, None
        result["general"].append(
            {
                "layer": "render",
                "check": "render_statements",
                "severity": "warning",
                "message": f"could not render: {exc}",
            }
        )
    for statement in included:
        readback = texts.get(statement.handle) or {}
        if isinstance(readback, str):  # a renderer that gives the sentence only
            readback = {"sentence": readback}
        statement.rendering = {
            "fragment_hash": (statement.validation or {}).get("fragment_hash"),
            "text": readback.get("sentence", ""),
            # Slots the sentence leaves out (a claim without a scope, say).
            "missing": readback.get("missing") or [],
            "rule": rule,
        }
        statement.save(update_fields=["rendering", "updated_at"])
    return result


def is_current(aset: AnnotationSet, schema=None) -> bool:
    """Whether the last check covers the set's passing statements as they are."""
    result = aset.check_result or {}
    if not result.get("statements_hash"):
        return False
    schema = schema or _schema(aset)
    included = passing(aset.statements.all())
    return (
        [s.handle for s in included] == result.get("included")
        and statements_hash(aset, schema, included) == result["statements_hash"]
        and result.get("warp_commit") == aset.warp_commit
    )


def rendering_is_current(statement: Statement) -> bool:
    return bool(
        statement.rendering
        and statement.rendering.get("fragment_hash")
        == (statement.validation or {}).get("fragment_hash")
    )


# ── export ───────────────────────────────────────────────────────────────────


def filename(aset: AnnotationSet, gold_only: bool) -> str:
    title = re.sub(r"[^a-z0-9]+", "-", aset.assignment.document.title.lower()).strip(
        "-"
    )
    stem = f"{title[:40] or 'document'}-assignment-{aset.assignment_id}"
    return f"{stem}{'.gold' if gold_only else ''}.warp.statements.yaml"


def export(
    aset: AnnotationSet,
    user,
    *,
    gold_only: bool = False,
    unresolved: bool = False,
    replacements: bool = False,
) -> tuple[bytes, str]:
    """(the StatementSet's bytes, a file name). Raises ExportError with every
    reason when there is nothing to export or what would be written does not
    pass WARP's checks. Statements with open term gaps are left out unless
    `unresolved`; `replacements` writes retired prototype terms as their
    replacements (apps.ecoskos.export)."""
    from apps.ecoskos import export as ecoskos_export

    schema = _schema(aset)
    wanted = (Statement.STATUS_GOLD,) if gold_only else FINISHED
    chosen = [s for s in aset.statements.all() if s.status in wanted]
    kept = kept_as_text(aset)
    gapped = [
        s
        for s in chosen
        if {gap_text.GAP + k for k in (s.validation or {}).get("gaps") or []}
        - set(kept)
    ]
    if not unresolved:
        chosen = [s for s in chosen if s not in gapped]
    studies = [r for r in aset.records.all() if r.collection == "studies"]
    if not chosen and (gold_only or not studies):
        reasons = [
            (
                "no statement is gold"
                if gold_only
                else "no statement or study record is ready yet"
            )
        ]
        if gapped:
            reasons = [
                f"{len(gapped)} statement(s) have unresolved term gaps; "
                "include them for review with ?unresolved=1"
            ]
        raise ExportError("Nothing to export.", reasons)
    failing = [s.handle for s in chosen if not (s.validation or {}).get("valid")]
    if failing:
        raise ExportError(
            "Some statements do not pass their own check.",
            [f"{h} does not pass its check" for h in failing],
        )
    try:
        reached = fragments.build(aset, schema, chosen, reach_only=True)["records"]
        terms = ecoskos_export.context(reached, schema, replacements=replacements)
        built = assemble(
            aset, schema, chosen, kept=kept, substitute=terms["substitute"]
        )
    except Exception as exc:
        raise ExportError("The statements could not be assembled.", [str(exc)])
    validation = warp_validate.validate(
        schema,
        built["statement_set"],
        statement_findings=built["statement_findings"],
        groundings=_grounding(aset, terms["substitute"]),
    )
    if validation["valid"] is not True:
        reasons = [
            f"{layer['check']}: {m['message']}"
            for layer in validation["layers"]
            for m in layer["messages"]
            if m["severity"] == "error"
        ]
        reasons += [f"{check} did not run" for check in validation["not_run"]]
        raise ExportError("The StatementSet does not pass WARP's checks.", reasons)
    data = yaml.safe_dump(built["statement_set"], sort_keys=False, allow_unicode=True)
    excluded = 0 if unresolved else len(gapped)
    payload = ecoskos_export.header(
        terms, excluded=excluded, unresolved=unresolved
    ) + data.encode("utf-8")
    if yaml.safe_load(payload) != built["statement_set"]:
        raise ExportError(
            "The written StatementSet does not read back as the checked one."
        )
    emit(
        user,
        "annotation.export",
        "AnnotationSet",
        aset.pk,
        {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "warp_commit": aset.warp_commit,
            "schema_version": schema.version,
            "exporter": EXPORTER_VERSION,
            "identity_rule": built["identity_rule"],
            "gold_only": gold_only,
            "statements": [s.handle for s in chosen],
            **ecoskos_export.log(terms, excluded=excluded, unresolved=unresolved),
        },
    )
    return payload, filename(aset, gold_only)
