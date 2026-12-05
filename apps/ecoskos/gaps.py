"""Gap flags: phrases that could not be grounded, and the placeholders that
stand for them in slots.

Every write goes through here and is audited (when a person is behind it).
A flag is anchored to one slot, the most specific one: a node template's
variable, or a statement slot. The slot holds `TODO:gap-<key>`, which every
WARP check accepts as a placeholder; a statement holding one is "partially
grounded" (a label derived from its values, not a status) and stays editable.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Iterable

from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit

from .models import GapFlag
from .services import active_release

PLACEHOLDER = re.compile(r"^TODO:gap-([0-9a-f]{8,32})$")
# Results a flag keeps of what the annotator (or the model) saw.
KEEP_CANDIDATES = 5
CANDIDATE_FIELDS = ("id", "label", "provider", "score", "ineligible", "prototype")


def placeholder(key: str) -> str:
    return "TODO:gap-" + key


def new_key() -> str:
    return uuid.uuid4().hex[:16]


def keys_in(value: Any) -> list[str]:
    """The flag keys of every gap placeholder in a record (any depth), in order."""
    if isinstance(value, str):
        found = PLACEHOLDER.match(value)
        return [found.group(1)] if found else []
    if isinstance(value, dict):
        return [key for item in value.values() for key in keys_in(item)]
    if isinstance(value, list):
        return [key for item in value for key in keys_in(item)]
    return []


def partially_grounded(*values: Any) -> bool:
    """Whether any of these records holds a gap placeholder."""
    return any(keys_in(value) for value in values)


def locate(phrase: str, sentence: str) -> tuple[int | None, int | None]:
    """The characters of `phrase` in `sentence` (first match, any case)."""
    if not phrase or not sentence:
        return None, None
    start = sentence.lower().find(phrase.lower())
    return (start, start + len(phrase)) if start >= 0 else (None, None)


def shortlist(candidates: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The best few candidates seen, with only what a curator needs."""
    kept = []
    for candidate in list(candidates or [])[:KEEP_CANDIDATES]:
        if isinstance(candidate, dict):
            kept.append({k: candidate[k] for k in CANDIDATE_FIELDS if k in candidate})
    return kept


def _strings(values: Any, limit: int = 20) -> list[str]:
    if not isinstance(values, list):
        return []
    return [str(v)[:200] for v in values if isinstance(v, str) and v.strip()][:limit]


@transaction.atomic
def flag(
    *,
    user,
    workflow: str,
    assignment,
    slot_path: str,
    slot_type: dict[str, Any],
    phrase: str,
    sentence: str = "",
    source_span: dict[str, Any] | None = None,
    note: str = "",
    searches: Any = (),
    candidates: Any = (),
    paper=None,
    finding_id: str = "",
    node_handle: str = "",
    statement_handle: str = "",
) -> GapFlag:
    """An annotator's flag on one slot. If the model already flagged the same
    slot of the same sentence, that flag is confirmed rather than doubled."""
    phrase = (phrase or "").strip()[:500]
    if not phrase:
        raise ValueError("say which phrase could not be grounded")
    existing = None
    if paper is not None:
        existing = GapFlag.objects.filter(
            paper=paper,
            finding_id=finding_id,
            node_handle=node_handle,
            slot_path=slot_path,
            status=GapFlag.STATUS_OPEN,
        ).first()
    searches = _strings(list(searches))
    seen = shortlist(candidates)
    if existing is not None:
        existing.confirmed_by = user
        existing.confirmed_at = timezone.now()
        existing.note = (note or "").strip()[:2000] or existing.note
        existing.searches = list(dict.fromkeys([*existing.searches, *searches]))
        existing.candidates = seen or existing.candidates
        existing.save()
        emit(user, "gap.confirm", "GapFlag", existing.pk, {"key": existing.key})
        return existing
    start, end = locate(phrase, sentence)
    release = active_release()
    made = GapFlag.objects.create(
        key=new_key(),
        project=assignment.project,
        document=assignment.document,
        assignment=assignment,
        workflow=workflow,
        paper=paper,
        finding_id=finding_id,
        node_handle=node_handle,
        statement_handle=statement_handle,
        slot_path=slot_path,
        slot_type=slot_type or {},
        phrase=phrase,
        phrase_start=start,
        phrase_end=end,
        sentence=sentence,
        source_span=source_span or {},
        origin="annotator",
        created_by=user,
        note=(note or "").strip()[:2000],
        searches=searches,
        candidates=seen,
        ecoskos_version=release.version if release else "",
    )
    emit(
        user,
        "gap.flag",
        "GapFlag",
        made.pk,
        {"key": made.key, "slot": slot_path, "phrase": phrase, "origin": "annotator"},
    )
    return made


def resolve(flag: GapFlag, user, value: str) -> None:
    """A term now fills the flagged slot: the flag is resolved, keeping what
    it was resolved with."""
    if flag.status != GapFlag.STATUS_OPEN:
        return
    flag.status = GapFlag.STATUS_RESOLVED
    flag.resolved_value = (value or "")[:500]
    flag.resolved_by = user
    flag.resolved_at = timezone.now()
    flag.save()
    if user is not None:
        emit(user, "gap.resolve", "GapFlag", flag.pk, {"key": flag.key, "value": value})


# ── the manual workflow ──────────────────────────────────────────────────────


def _slot_value(owner, flag: GapFlag) -> str:
    """What the owner's flagged slot now holds (a template variable or a slot)."""
    if flag.slot_path.startswith("template:"):
        variable = flag.slot_path.rpartition(".")[2]
        for filler in (getattr(owner, "definition", None) or {}).get("fillers") or []:
            if filler.get("var") == variable:
                return str(filler.get("value") or "")
        return ""
    slot = flag.slot_path.partition(".")[2]
    value = (owner.record or {}).get(slot)
    return value if isinstance(value, str) else ""


@transaction.atomic
def link_manual(owner, user) -> None:
    """After a node or statement is saved: tie the flags its values point at to
    it (with the text it was made from), and resolve the flags whose
    placeholder a term has replaced."""
    field = "node" if owner.__class__.__name__ == "Node" else "statement"
    values = [owner.record, getattr(owner, "definition", None)]
    keys = set(keys_in(values))
    spans = list(owner.spans.all())
    sentence = " … ".join(span.text for span in spans if span.text)
    source = {
        "span_ids": [span.pk for span in spans],
        "ranges": [[span.start_char, span.end_char] for span in spans],
    }
    for made in GapFlag.objects.filter(key__in=keys):
        changed = getattr(made, f"{field}_id") != owner.pk
        if changed or (sentence and made.sentence != sentence):
            setattr(made, field, owner)
            made.sentence = sentence or made.sentence
            made.source_span = source if spans else made.source_span
            made.phrase_start, made.phrase_end = locate(made.phrase, made.sentence)
            made.save()
    for made in GapFlag.objects.filter(
        **{field: owner}, status=GapFlag.STATUS_OPEN
    ).exclude(key__in=keys):
        resolve(made, user, _slot_value(owner, made))


# ── the interstitial workflow ────────────────────────────────────────────────


def sentence_context(finding: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """An interstitial sentence and where it came from."""
    return finding.get("sentence") or "", {
        "quotation": finding.get("source_span") or {},
        "passage_ids": finding.get("passage_ids") or [],
        "revision": finding.get("revision"),
    }


@transaction.atomic
def sync_model(paper, state: dict[str, Any], user=None) -> int:
    """Record the model's gaps (grounding `gaps`) of every annotated sentence
    as flags with origin "model". A flag already recorded keeps its status
    and whatever people added to it. Returns how many were new."""
    assignment = paper.assignment
    if assignment is None:
        return 0
    release = active_release()
    new = 0
    for finding in state.get("findings") or []:
        envelope = finding.get("annotation")
        if not isinstance(envelope, dict):
            continue
        sentence, source = sentence_context(finding)
        for gap in (envelope.get("grounding") or {}).get("gaps") or []:
            target = gap.get("target") or {}
            made, created = GapFlag.objects.get_or_create(
                key=gap["key"],
                defaults={
                    "project": assignment.project,
                    "document": assignment.document,
                    "assignment": assignment,
                    "workflow": "interstitial",
                    "paper": paper,
                    "finding_id": finding["finding_id"],
                    "node_handle": gap.get("node") or "",
                    "slot_path": target.get("path", ""),
                    "slot_type": target,
                    "phrase": gap.get("label") or "",
                    "phrase_start": gap.get("start"),
                    "phrase_end": gap.get("end"),
                    "sentence": sentence,
                    "source_span": source,
                    "origin": "model",
                    "searches": _strings(gap.get("searches") or []),
                    "candidates": shortlist(gap.get("candidates")),
                    "note": str(gap.get("why") or "")[:2000],
                    "ecoskos_version": release.version if release else "",
                },
            )
            if created:
                new += 1
                if user is not None:
                    emit(
                        user,
                        "gap.flag",
                        "GapFlag",
                        made.pk,
                        {"key": made.key, "slot": made.slot_path, "origin": "model"},
                    )
    return new


def kept_as_text_for(state: dict[str, Any]) -> dict[str, str]:
    """{placeholder: phrase} of an interstitial paper's gaps kept as text."""
    return {
        flag.placeholder: flag.phrase
        for flag in GapFlag.objects.filter(
            paper__identifier=state.get("id") or "", status="kept_as_text"
        )
    }
