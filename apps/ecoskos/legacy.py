"""Converting values stored before gap flags existed into flags (origin "legacy").

What counts as a legacy gap (found in Stage 0):

- manual workflow: a `TODO:<label>` placeholder anywhere in a node, statement
  or supporting record (TODO: is only ever a term slot's "look it up later"),
  and a node's `entity_term` that is the source's own words rather than a
  term. Each becomes a flag and the slot holds its `TODO:gap-<key>`; the
  original text is kept on the flag, and `revert` puts it back.
- interstitial workflow: a concept the model's grounding left unresolved
  before grounding recorded gaps (`warp-grounding/3` and earlier). The flag is
  recorded, but the annotation is not changed: a correction would withdraw
  its acceptance. A new fit puts placeholders in.

Every change is audited, and nothing is written in a dry run.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterator

from django.db import transaction

from apps.audit.services import emit

from . import gaps
from .models import GapFlag
from .services import active_release

OLD_PLACEHOLDER = re.compile(r"^TODO:(?!gap-|ecoskos-)(.+)$")
CURIE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*:\S+$")


class DryRun(Exception):
    """Raised to roll a dry run back after counting."""


def _walk(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, f"{path}.{index}")


def _set(value: Any, path: str, new: str) -> None:
    parts = path.split(".")
    holder = value
    for part in parts[:-1]:
        holder = holder[int(part)] if isinstance(holder, list) else holder[part]
    last = parts[-1]
    if isinstance(holder, list):
        holder[int(last)] = new
    else:
        holder[last] = new


def _manual_slots(aset, schema) -> Iterator[tuple[Any, str, str, str, str]]:
    """(owner, record attribute, path in it, slot path, original value)."""
    from apps.warp.core import policy

    for node in aset.nodes.all():
        term = (node.record or {}).get("entity_term")
        if isinstance(term, str) and term.strip() and not CURIE.match(term):
            yield node, "record", "entity_term", "CausalNode.entity_term", term
        for path, value in _walk(node.record or {}):
            if OLD_PLACEHOLDER.match(value):
                yield node, "record", path, f"CausalNode.{path.split('.')[0]}", value
        definition = node.definition or {}
        for index, filler in enumerate(definition.get("fillers") or []):
            value = filler.get("value")
            if isinstance(value, str) and OLD_PLACEHOLDER.match(value):
                slot = f"template:{definition.get('template')}.{filler.get('var')}"
                yield node, "definition", f"fillers.{index}.value", slot, value
    groups = {g.name: g.statement_class for g in schema.groups}
    for statement in aset.statements.all():
        owner_class = groups.get(statement.group, policy.STATEMENT_CLASS)
        for path, value in _walk(statement.record or {}):
            if OLD_PLACEHOLDER.match(value):
                slot = f"{owner_class}.{path.split('.')[0]}"
                yield statement, "record", path, slot, value


def _recheck(aset, handle: str, schema=None) -> None:
    """Redo the checks of the statements that use a converted node. Unlike an
    annotator's edit, a conversion does not send a complete statement back to
    draft: the slot says the same thing ("no term yet"), now with a flag."""
    from apps.annotation import fragments
    from apps.annotation import services as annotation

    for statement in aset.statements.all():
        if handle in fragments.strings(statement.record):
            annotation.check_statement(statement, schema)


def _phrase(value: str) -> str:
    found = OLD_PLACEHOLDER.match(value)
    text = found.group(1) if found else value
    return text.replace("_", " ").strip() or value


def convert(user, *, dry_run: bool = True) -> Counter:
    """Convert every legacy gap; count them by kind. A dry run writes nothing."""
    counts: Counter = Counter()
    try:
        with transaction.atomic():
            _convert_manual(user, counts)
            _convert_interstitial(user, counts)
            if dry_run:
                raise DryRun
    except DryRun:
        pass
    return counts


def _convert_manual(user, counts: Counter) -> None:
    from apps.annotation import services as annotation
    from apps.annotation.models import AnnotationSet

    release = active_release()
    for aset in AnnotationSet.objects.select_related("assignment__document"):
        schema = annotation.schema_of(aset)
        touched: dict[Any, dict[str, Any]] = {}
        for owner, attribute, path, slot, original in _manual_slots(aset, schema):
            kind = (
                "manual entity_term text"
                if path == "entity_term" and not original.startswith("TODO:")
                else "manual TODO placeholder"
            )
            counts[kind] += 1
            made = GapFlag.objects.create(
                key=gaps.new_key(),
                project=aset.assignment.project,
                document=aset.assignment.document,
                assignment=aset.assignment,
                workflow="manual",
                node=owner if owner.__class__.__name__ == "Node" else None,
                statement=owner if owner.__class__.__name__ == "Statement" else None,
                slot_path=slot,
                phrase=_phrase(original),
                origin="legacy",
                original_value=original,
                ecoskos_version=release.version if release else "",
            )
            values = touched.setdefault(
                owner, {"record": owner.record, "definition": None}
            )
            if attribute == "definition":
                values["definition"] = owner.definition
                _set(owner.definition, path, made.placeholder)
            else:
                _set(owner.record, path, made.placeholder)
            if user is not None:  # a dry run is rolled back and records nothing
                emit(
                    user,
                    "gap.legacy",
                    "GapFlag",
                    made.pk,
                    {"key": made.key, "slot": slot, "original": original},
                )
        for owner in touched:
            owner.save()
            gaps.link_manual(owner, user)
            if owner.__class__.__name__ == "Statement":
                annotation.check_statement(owner, schema)
            else:
                _recheck(aset, owner.handle, schema)


def _convert_interstitial(user, counts: Counter) -> None:
    from apps.interstitial.models import InterstitialPaper

    release = active_release()
    for paper in InterstitialPaper.objects.exclude(assignment=None).select_related(
        "assignment__document"
    ):
        for finding in (paper.state or {}).get("findings") or []:
            envelope = finding.get("annotation")
            if not isinstance(envelope, dict):
                continue
            sentence, source = gaps.sentence_context(finding)
            for item in (envelope.get("grounding") or {}).get("unresolved") or []:
                if (
                    item.get("gap")
                    or GapFlag.objects.filter(
                        paper=paper,
                        finding_id=finding["finding_id"],
                        slot_path=item.get("target") or "",
                        phrase=item.get("label") or "",
                    ).exists()
                ):
                    continue  # a gap already, or converted before
                counts["interstitial unresolved (annotation unchanged)"] += 1
                start, end = gaps.locate(item.get("label") or "", sentence)
                made = GapFlag.objects.create(
                    key=gaps.new_key(),
                    project=paper.assignment.project,
                    document=paper.assignment.document,
                    assignment=paper.assignment,
                    workflow="interstitial",
                    paper=paper,
                    finding_id=finding["finding_id"],
                    slot_path=item.get("target") or "",
                    phrase=item.get("label") or "",
                    phrase_start=start,
                    phrase_end=end,
                    sentence=sentence,
                    source_span=source,
                    origin="legacy",
                    note=str(item.get("why") or "")[:2000],
                    ecoskos_version=release.version if release else "",
                )
                if user is not None:
                    emit(
                        user,
                        "gap.legacy",
                        "GapFlag",
                        made.pk,
                        {
                            "key": made.key,
                            "slot": made.slot_path,
                            "annotation": "unchanged",
                        },
                    )


@transaction.atomic
def revert(user) -> int:
    """Put every open legacy flag's original text back in its slot and remove
    the flag. Interstitial legacy flags changed no annotation; they are only
    removed."""
    from apps.annotation import services as annotation

    reverted = 0
    for made in GapFlag.objects.filter(origin="legacy", status=GapFlag.STATUS_OPEN):
        owner = made.node or made.statement
        if owner is not None:
            for attribute in ("record", "definition"):
                value = getattr(owner, attribute, None)
                for path, held in list(_walk(value or {})):
                    if held == made.placeholder:
                        _set(value, path, made.original_value)
            owner.save()
            if made.statement is not None:
                annotation.check_statement(made.statement)
            else:
                _recheck(made.node.annotation_set, made.node.handle)
        emit(
            user,
            "gap.legacy.revert",
            "GapFlag",
            made.pk,
            {"key": made.key, "restored": made.original_value},
        )
        made.delete()
        reverted += 1
    return reverted
