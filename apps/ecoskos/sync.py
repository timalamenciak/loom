"""After a new ecoskos release: close the loop on what Loom asked for and on
the prototype terms annotations already hold.

- `resolve_minted`: a requested cluster whose issue a concept now lists in
  its linked_issues is grounded with that concept (a ClusterAction "mint",
  undone like any other).
- `report`: the prototype terms in use that the release accepted, deprecated
  or rejected, grouped by term, with where each chain of replacements ends.
- `apply_replacements`: a dry run by default. Applied, an accepted or
  deprecated term is replaced in each slot by the end of its chain; a slot
  holding a rejected term (or one whose chain ends at nothing choosable)
  becomes a gap flag (origin "rejected_term") instead. The run keeps every
  slot before and after, the original IRI and the release it was chosen
  from, and `revert` undoes it.

A prototype term sits in a slot as its placeholder (`TODO:ecoskos-NNNNNNN`)
with its IRI recorded among the chosen terms, until WARP declares the
`ecoskos:` prefix. Values change through the annotations' own services, so
their checks (and WARP's rendering) are redone and each change is audited.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Iterator

from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit
from apps.warp import pins, terms
from apps.warp.core import policy, warp_identifiers

from . import contract, curation, gaps, picker
from .models import GapCluster, GapFlag, PrototypeConcept, ReplacementRun, TermRequest
from .services import active_release

CHANGED = ("accepted", "deprecated", "rejected")


# ── where prototype terms are used ───────────────────────────────────────────


@dataclass
class Use:
    where: str  # node | statement | interstitial
    owner: Any  # the Node or Statement, or the InterstitialPaper
    slot: str  # template:<id>.<var> or <Class>.<slot>
    placeholder: str
    project: Any
    document: str
    handle: str
    finding: str = ""
    chosen: list = field(default_factory=list)  # the owner's selected terms

    @property
    def ref(self) -> dict[str, Any]:
        if self.where == "interstitial":
            return {
                "paper": self.owner.identifier,
                "finding": self.finding,
                "node": self.handle,
            }
        return {"pk": self.owner.pk, "handle": self.handle}


def _in_definition(definition: Any) -> Iterator[tuple[str, str]]:
    for filler in (definition or {}).get("fillers") or []:
        value = filler.get("value")
        if isinstance(value, str) and picker.PLACEHOLDER.match(value):
            yield f"template:{definition.get('template')}.{filler.get('var')}", value


def _in_record(class_name: str, record: Any) -> Iterator[tuple[str, str]]:
    for key, value in (record or {}).items():
        for found in sorted(picker.used_in(value)):
            yield f"{class_name}.{key}", found


def uses(project) -> list[Use]:
    """Every prototype-term placeholder in the project's annotations."""
    from apps.annotation.models import Node, Statement
    from apps.interstitial.models import InterstitialPaper

    schema = pins.schema_for(project)
    classes = {g.name: g.statement_class for g in schema.groups}
    found: list[Use] = []
    for node in Node.objects.filter(
        annotation_set__assignment__project=project
    ).select_related("annotation_set__assignment__document"):
        aset = node.annotation_set
        title = aset.assignment.document.title
        for slot, value in [
            *_in_record(policy.NODE_CLASS, node.record),
            *_in_definition(node.definition),
        ]:
            found.append(
                Use(
                    "node",
                    node,
                    slot,
                    value,
                    project,
                    title,
                    node.handle,
                    chosen=aset.selected_terms,
                )
            )
    for statement in Statement.objects.filter(
        annotation_set__assignment__project=project
    ).select_related("annotation_set__assignment__document"):
        aset = statement.annotation_set
        name = classes.get(statement.group, statement.group)
        for slot, value in _in_record(name, statement.record):
            found.append(
                Use(
                    "statement",
                    statement,
                    slot,
                    value,
                    project,
                    aset.assignment.document.title,
                    statement.handle,
                    chosen=aset.selected_terms,
                )
            )
    for paper in InterstitialPaper.objects.filter(
        assignment__project=project
    ).select_related("assignment__document"):
        for finding in (paper.state or {}).get("findings") or []:
            envelope = finding.get("annotation") or {}
            if not isinstance(envelope, dict):
                continue
            records = (envelope.get("fragment") or {}).get("records") or {}
            chosen = (envelope.get("grounding") or {}).get("selected_terms") or []
            for definition in records.get("node_definitions") or []:
                for slot, value in _in_definition(definition):
                    found.append(
                        Use(
                            "interstitial",
                            paper,
                            slot,
                            value,
                            project,
                            paper.assignment.document.title,
                            definition.get("node") or "",
                            finding=finding["finding_id"],
                            chosen=chosen,
                        )
                    )
    return found


# ── replacements ─────────────────────────────────────────────────────────────


def _concepts() -> dict[str, PrototypeConcept]:
    release = active_release()
    if release is None:
        return {}
    return {c.iri: c for c in picker.concepts(release)}


def replacement(concept, by_iri, prefixes) -> dict[str, Any] | None:
    """Where an accepted or deprecated concept's chain ends, if that can be
    put in a slot: an upstream term, or a prototype term still choosable."""
    records = {
        iri: {"iri": iri, "replaced_by": c.replaced_by} for iri, c in by_iri.items()
    }
    try:
        end = contract.resolve(concept.iri, records)[-1]
    except ValueError:
        return None
    if end == concept.iri:
        return None
    if contract.is_ecoskos(end):
        last = by_iri.get(end)
        if last is None or last.status not in picker.SELECTABLE:
            return None
        return {
            "id": picker.placeholder(last.curie),
            "iri": end,
            "label": last.label,
            "kind": "prototype",
            "curie": last.curie,
        }
    curie = prefixes.compact(end)
    if not curie or curie == end:
        return None  # WARP has no prefix for it: nothing a slot could hold
    return {"id": curie, "iri": end, "label": curie, "kind": "upstream"}


def _version(use: Use) -> str:
    entries = picker.recorded(use.chosen, use.placeholder)
    return entries[0]["ecoskos_version"] if entries else ""


def report(project) -> list[dict[str, Any]]:
    """Terms in use that are now accepted, deprecated or rejected, by term."""
    by_iri = _concepts()
    by_curie = {c.curie: c for c in by_iri.values()}
    prefixes = warp_identifiers.PrefixMap(pins.schema_for(project))
    groups: dict[str, dict[str, Any]] = {}
    for use in uses(project):
        concept = by_curie.get(picker.curie_of(use.placeholder) or "")
        if concept is None or concept.status not in CHANGED:
            continue
        group = groups.get(concept.curie)
        if group is None:
            group = groups[concept.curie] = {
                "curie": concept.curie,
                "iri": concept.iri,
                "label": concept.label,
                "status": concept.status,
                "replacement": (
                    None
                    if concept.status == "rejected"
                    else replacement(concept, by_iri, prefixes)
                ),
                "uses": [],
            }
        group["uses"].append(use)
    return sorted(groups.values(), key=lambda g: (g["status"], g["label"]))


def _owner(use: Use) -> SimpleNamespace:
    """What curation._read and _write take, for a use's slot."""
    return SimpleNamespace(
        node=use.owner if use.where == "node" else None,
        statement=use.owner if use.where == "statement" else None,
        paper=use.owner if use.where == "interstitial" else None,
        finding_id=use.finding,
        node_handle=use.handle,
        slot_path=use.slot,
    )


def _reopen(use: Use, concept, schema, user) -> GapFlag:
    """A gap flag for a slot whose rejected term was taken out."""
    try:
        slot_type = terms.target(schema, use.slot).as_dict()
    except LookupError:
        slot_type = {}
    if use.where == "interstitial":
        assignment = use.owner.assignment
        finding = next(
            f for f in use.owner.state["findings"] if f["finding_id"] == use.finding
        )
        sentence, source = gaps.sentence_context(finding)
    else:
        assignment = use.owner.annotation_set.assignment
        sentence, source = "", {}
    start, end = gaps.locate(concept.label, sentence)
    made = GapFlag.objects.create(
        key=gaps.new_key(),
        project=assignment.project,
        document=assignment.document,
        assignment=assignment,
        workflow="interstitial" if use.where == "interstitial" else "manual",
        paper=use.owner if use.where == "interstitial" else None,
        finding_id=use.finding,
        node_handle=use.handle if use.where != "statement" else "",
        statement_handle=use.handle if use.where == "statement" else "",
        slot_path=use.slot,
        slot_type=slot_type,
        phrase=concept.label,
        phrase_start=start,
        phrase_end=end,
        sentence=sentence,
        source_span=source,
        origin="rejected_term",
        created_by=user,
        note=f"{concept.curie} was rejected in ecoskos "
        f"{getattr(active_release(), 'version', '')}.",
        original_value=use.placeholder,
        ecoskos_version=_version(use),
    )
    emit(
        user,
        "gap.flag",
        "GapFlag",
        made.pk,
        {
            "key": made.key,
            "slot": use.slot,
            "origin": "rejected_term",
            "was": concept.iri,
        },
    )
    return made


def _key(use: Use) -> tuple:
    return (use.where, use.owner.pk, use.finding, use.handle)


def apply_replacements(project, user=None, *, dry_run: bool = True) -> dict[str, Any]:
    """{changes, run}. A dry run lists what would change and writes nothing."""
    groups = report(project)
    schema = pins.schema_for(project)
    by_owner: dict[tuple, list[tuple[Use, dict]]] = {}
    for group in groups:
        for use in group["uses"]:
            by_owner.setdefault(_key(use), []).append((use, group))
    planned = []
    for items in by_owner.values():
        for use, group in items:
            planned.append(
                {
                    "where": use.where,
                    "ref": use.ref,
                    "slot": use.slot,
                    "document": use.document,
                    "term": group["curie"],
                    "iri": group["iri"],
                    "status": group["status"],
                    "version": _version(use),
                    "replacement": group["replacement"],
                    "action": "replace" if group["replacement"] else "reopen as a gap",
                }
            )
    if dry_run:
        return {"changes": planned, "run": None}
    if user is None:
        raise ValueError("applying replacements needs a person to record")
    with transaction.atomic():
        changes = []
        for items in by_owner.values():
            first = items[0][0]
            owner = _owner(first)
            before = curation._read(owner, first.where)
            after = copy.deepcopy(before)
            replaced, flags, chosen = [], [], []
            for use, group in items:
                target = group["replacement"]
                concept = PrototypeConcept.objects.get(curie=group["curie"])
                if target is not None:
                    value = target["id"]
                    if target["kind"] == "prototype":
                        chosen.append(picker.selection(target["curie"]))
                    else:
                        chosen.append(
                            {
                                "id": value,
                                "label": target["label"],
                                "source": "ecoskos replacement",
                            }
                        )
                else:
                    flag = _reopen(use, concept, schema, user)
                    flags.append(flag.key)
                    value = flag.placeholder
                after = curation._replace(
                    after, use.placeholder, value, (target or {}).get("label", "")
                )
                replaced.append(
                    {
                        "slot": use.slot,
                        "placeholder": use.placeholder,
                        "iri": group["iri"],
                        "status": group["status"],
                        "version": _version(use),
                        "now": value,
                    }
                )
            curation._write(
                owner, first.where, after, user, chosen, "ecoskos release: replacements"
            )
            changes.append(
                {
                    "where": first.where,
                    "ref": first.ref,
                    "slot": first.slot,
                    "before": before,
                    "after": curation._read(owner, first.where),
                    "replaced": replaced,
                    "flags": flags,
                }
            )
        release = active_release()
        run = ReplacementRun.objects.create(
            project=project,
            by=user,
            changes=changes,
            release_version=release.version if release else "",
        )
        emit(
            user,
            "ecoskos.replacements.apply",
            "ReplacementRun",
            run.pk,
            {
                "project": project.pk,
                "slots": len(changes),
                "terms": sorted({r["iri"] for c in changes for r in c["replaced"]}),
            },
        )
    return {"changes": planned, "run": run}


def _owner_of(change: dict[str, Any]) -> SimpleNamespace:
    from apps.annotation.models import Node, Statement
    from apps.interstitial.models import InterstitialPaper

    ref, where = change["ref"], change["where"]
    if where == "node":
        return SimpleNamespace(
            node=Node.objects.get(pk=ref["pk"]),
            statement=None,
            paper=None,
            finding_id="",
            node_handle="",
            slot_path=change["slot"],
        )
    if where == "statement":
        return SimpleNamespace(
            node=None,
            statement=Statement.objects.get(pk=ref["pk"]),
            paper=None,
            finding_id="",
            node_handle="",
            slot_path=change["slot"],
        )
    return SimpleNamespace(
        node=None,
        statement=None,
        paper=InterstitialPaper.objects.get(identifier=ref["paper"]),
        finding_id=ref["finding"],
        node_handle=ref["node"],
        slot_path=change["slot"],
    )


@transaction.atomic
def revert(run: ReplacementRun, user) -> None:
    """Put back every slot the run changed, and drop the flags it opened.
    Refused, changing nothing, if a slot was changed since."""
    run = ReplacementRun.objects.select_for_update().get(pk=run.pk)
    if run.reverted_at:
        raise curation.Refused("this run was already undone")
    owners = [(_owner_of(c), c) for c in run.changes]
    for owner, change in owners:
        if curation._read(owner, change["where"]) != change["after"]:
            raise curation.Refused(
                f"{change['ref']} was changed after the run; it is not overwritten"
            )
    for owner, change in reversed(owners):
        curation._write(
            owner,
            change["where"],
            change["before"],
            user,
            [],
            "ecoskos release: replacements undone",
        )
        GapFlag.objects.filter(key__in=change["flags"]).delete()
    run.reverted_at, run.reverted_by = timezone.now(), user
    run.save()
    emit(user, "ecoskos.replacements.revert", "ReplacementRun", run.pk, {})


# ── requested terms, minted ──────────────────────────────────────────────────


def _issue(url: str) -> str:
    return (url or "").strip().rstrip("/")


def minted(project=None) -> list[dict[str, Any]]:
    """Requested clusters whose issue a concept of the active release links."""
    by_issue: dict[str, PrototypeConcept] = {}
    for concept in _concepts().values():
        for url in concept.linked_issues or []:
            by_issue[_issue(url)] = concept
    found = TermRequest.objects.filter(cluster__status="requested").exclude(
        issue_url=""
    )
    if project is not None:
        found = found.filter(cluster__project=project)
    out = []
    for request in found.select_related("cluster", "cluster__project"):
        linked = by_issue.get(_issue(request.issue_url))
        if linked is not None:
            out.append(
                {"request": request, "cluster": request.cluster, "concept": linked}
            )
    return out


def _term_for(concept, project) -> dict[str, Any] | None:
    if concept.status in picker.SELECTABLE:
        return picker.selection(concept.curie)
    if concept.status == "rejected":
        return None
    prefixes = warp_identifiers.PrefixMap(pins.schema_for(project))
    target = replacement(concept, _concepts(), prefixes)
    if target is None:
        return None
    if target["kind"] == "prototype":
        return picker.selection(target["curie"])
    return {
        "id": target["id"],
        "label": target["label"],
        "source": "ecoskos replacement",
    }


def resolve_minted(
    user=None, project=None, *, dry_run: bool = False
) -> list[dict[str, Any]]:
    """Ground each requested cluster whose term was minted. Returns, per
    cluster, the concept, the term put in its slots, and whether it was."""
    results = []
    for item in minted(project):
        cluster: GapCluster = item["cluster"]
        term = _term_for(item["concept"], cluster.project)
        item = {**item, "term": term, "applied": False}
        if term is not None and not dry_run:
            if user is None:
                raise ValueError("grounding minted terms needs a person to record")
            flags = list(
                cluster.flags.filter(status="requested").select_related(
                    "node", "statement", "paper"
                )
            )
            curation.ground(cluster, user, term, flags, action="mint", status="minted")
            item["applied"] = True
        results.append(item)
    return results
