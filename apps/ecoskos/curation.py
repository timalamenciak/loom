"""What curators decide about a cluster of gap flags, applied to every flagged
slot of it, logged and reversible.

- map: ground every flagged slot with one term (an ontology term, or a
  prototype term as its placeholder);
- decompose: the phrase is a node built from a template: the curator fills
  its variables once, and each flagged node gets that definition;
- keep as text: no term is wanted; the slot stays unresolved, and exports
  carry the phrase as text instead of the placeholder (warp.core.gap_text);
- request: ask for a new ecoskos term (requests.py opens the issue). Loom
  never mints a term or an IRI: the flags wait, as "requested", for the
  release that brings it.

Each action is a ClusterAction holding, per flag, what its slot held before
and after (and the flag's status before), so `revert` can put everything
back. A revert refuses to overwrite a slot someone changed since.

A change reaches the annotations through their own services: a manual node
or statement through apps.annotation.services.curate (its checks run again,
a complete statement becomes a draft), an interstitial sentence through
apps.interstitial.services.curate (a manual edit there: the sentence must be
accepted again).
"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable

from django.db import transaction
from django.utils import timezone

from apps.audit.services import emit

from . import contract, gaps, picker
from .models import ClusterAction, GapCluster, GapFlag, TermRequest

DEFINITION_FORM = re.compile(r"^An? \S.* that \S.*\.$", re.S)


def _ecoskos(value: str) -> str | None:
    """The ecoskos CURIE a value names, as a placeholder or a CURIE."""
    value = (value or "").strip()
    return picker.curie_of(value) or (value if contract.CURIE.match(value) else None)


class Refused(ValueError):
    """The action cannot be applied as asked; nothing was changed."""


# ── where a flag's slot lives ────────────────────────────────────────────────


def _where(flag: GapFlag) -> str:
    if flag.workflow == "manual" and flag.node_id:
        return "node"
    if flag.workflow == "manual" and flag.statement_id:
        return "statement"
    if flag.workflow == "interstitial" and flag.paper_id and flag.node_handle:
        return "interstitial"
    return "flag"  # not placed in a slot: only the flag changes


def _read(flag: Any, where: str) -> Any:
    """`flag`: a GapFlag, or anything with its node, statement, paper,
    finding_id, node_handle and slot_path (sync.py)."""
    """What the flag's owner holds now (what an action changes)."""
    if where == "node":
        flag.node.refresh_from_db()
        return {"record": flag.node.record, "definition": flag.node.definition}
    if where == "statement":
        flag.statement.refresh_from_db()
        return {"record": flag.statement.record}
    if where == "interstitial":
        from apps.interstitial import services as interstitial

        found, _ = interstitial.node_definition(
            flag.paper, flag.finding_id, flag.node_handle
        )
        return {"definition": found}
    return None


def _write(flag, where, value, user, terms, why) -> None:
    if where in ("node", "statement"):
        from apps.annotation import services as annotation

        owner = flag.node if where == "node" else flag.statement
        annotation.curate(
            owner,
            user,
            record=value["record"],
            definition=value.get("definition"),
            terms_chosen=terms,
            why=why,
        )
    elif where == "interstitial":
        from apps.interstitial import services as interstitial

        definition = value["definition"]
        if definition is not None:
            definition = {k: v for k, v in definition.items() if k != "node"}
        interstitial.curate(
            flag.paper,
            user,
            flag.finding_id,
            [{"node": flag.node_handle, "definition": definition}],
            selected=[{**t, "target": flag.slot_path} for t in terms],
            note=why,
        )


def _replace(value: Any, old: str, new: str, label: str = "") -> Any:
    """`value` with every `old` string replaced (a template filler gets the
    new label too)."""
    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_replace(v, old, new, label) for v in value]
    if isinstance(value, dict):
        out = {k: _replace(v, old, new, label) for k, v in value.items()}
        if value.get("value") == old and "var" in value and label:
            out["label"] = label
        return out
    return value


def _flag_state(flag: GapFlag) -> dict[str, Any]:
    return {
        "status": flag.status,
        "resolved_value": flag.resolved_value,
        "resolved_by": flag.resolved_by_id,
        "resolved_at": flag.resolved_at.isoformat() if flag.resolved_at else None,
    }


def _settle(flag: GapFlag, status: str, user, value: str = "") -> None:
    flag.refresh_from_db()
    flag.status = status
    flag.resolved_value = value[:500]
    flag.resolved_by = user
    flag.resolved_at = timezone.now()
    flag.save()


def _open_flags(cluster: GapCluster) -> list[GapFlag]:
    if cluster.status != "open":
        raise Refused(f"this cluster is {cluster.get_status_display().lower()}")
    flags = list(
        cluster.flags.filter(status=GapFlag.STATUS_OPEN).select_related(
            "node", "statement", "paper"
        )
    )
    if not flags:
        raise Refused("this cluster has no open flags")
    return flags


def _finish(cluster, user, action, decision, changes, status) -> ClusterAction:
    before = cluster.status
    cluster.status = status
    cluster.save()
    made = ClusterAction.objects.create(
        cluster=cluster,
        action=action,
        by=user,
        decision=decision,
        changes=changes,
        cluster_status_before=before,
    )
    emit(
        user,
        f"gap.cluster.{action}",
        "GapCluster",
        cluster.pk,
        {
            "action": made.pk,
            "decision": decision,
            "flags": [c["flag"] for c in changes],
        },
    )
    return made


# ── map to an existing term ──────────────────────────────────────────────────


def chosen_term(value: str, label: str = "", provider: str = "") -> dict[str, Any]:
    """The term a curator chose, as the services record it. A prototype term
    must be selectable (proposed or submitted) in the active release."""
    value = (value or "").strip()
    if not value:
        raise Refused("choose a term")
    curie = _ecoskos(value)
    if curie:
        try:
            chosen = picker.selection(curie)
        except LookupError as exc:
            raise Refused(str(exc))
        return {k: v for k, v in chosen.items() if v}
    if gaps.PLACEHOLDER.match(value):
        raise Refused("a gap placeholder is not a term")
    return {
        "id": value,
        "label": (label or "").strip(),
        "source": provider or "curator",
    }


def _fits(term_id: str, flag: GapFlag) -> bool:
    if term_id.startswith("TODO:"):
        return True  # a prototype term's placeholder: WARP accepts it anywhere
    allowed = {p.lower() for p in (flag.slot_type or {}).get("allowed_prefixes") or []}
    return not allowed or term_id.partition(":")[0].lower() in allowed


@transaction.atomic
def map_to_term(
    cluster: GapCluster, user, value: str, label: str = "", provider: str = ""
):
    """Ground every open flagged slot of the cluster with one term."""
    flags = _open_flags(cluster)
    term = chosen_term(value, label, provider)
    misfits = [f.slot_path for f in flags if not _fits(term["id"], f)]
    if misfits:
        raise Refused(
            f"{term['id']} cannot fill {', '.join(sorted(set(misfits)))}"
            " (not one of the ontologies the slot takes)"
        )
    return ground(cluster, user, term, flags, action="map", status="resolved")


def ground(cluster, user, term, flags, *, action, status):
    """Put `term` in each flag's slot, settle the flags with `status` (a
    GapFlag status) and the cluster as `action` leaves it."""
    changes = []
    for flag in flags:
        where = _where(flag)
        state = _flag_state(flag)
        before = _read(flag, where)
        if where != "flag" and flag.placeholder in gaps_strings(before):
            after = _replace(
                before, flag.placeholder, term["id"], term.get("label", "")
            )
            _write(
                flag,
                where,
                after,
                user,
                [term],
                f"gap {flag.key}: {action} {term['id']}",
            )
        else:
            where, before = "flag", None
        _settle(flag, status, user, term["id"])
        changes.append(
            {
                "flag": flag.key,
                "where": where,
                "before": before,
                "after": _read(flag, where),
                "flag_before": state,
            }
        )
    cluster_status = {"map": "mapped", "mint": "minted"}[action]
    return _finish(cluster, user, action, {"term": term}, changes, cluster_status)


def gaps_strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return {s for v in value.values() for s in gaps_strings(v)}
    if isinstance(value, list):
        return {s for v in value for s in gaps_strings(v)}
    return set()


# ── decompose into a node template ───────────────────────────────────────────


def _schema_of(flag: GapFlag):
    from apps.warp import pins

    return pins.schema_for(flag.project)


def build_definition(schema, template: str, fillers: dict[str, dict[str, str]]):
    """{template, fillers} from a curator's form: every variable filled, each
    value fit for its variable."""
    if template not in schema.templates:
        raise Refused(f"no node template {template!r} in this WARP release")
    out = []
    for spec in schema.templates[template].get("vars") or []:
        filled = fillers.get(spec["name"]) or {}
        value = str(filled.get("value") or "").strip()
        if not value:
            raise Refused(f"{template} needs its {spec['name']}")
        allowed = {p.lower() for p in spec.get("allowed_prefixes") or []}
        prefix = value.partition(":")[0].lower()
        if allowed and prefix != "todo" and prefix not in allowed:
            raise Refused(f"{value} cannot fill {template}.{spec['name']}")
        out.append(
            {
                "var": spec["name"],
                "value": value,
                "label": str(filled.get("label") or "").strip(),
            }
        )
    return {"template": template, "fillers": out}


def _decomposed(flag: GapFlag, where: str, before: Any, definition: dict) -> Any:
    after = copy.deepcopy(before)
    if where == "interstitial":
        return {"definition": {**definition, "node": flag.node_handle}}
    after["definition"] = copy.deepcopy(definition)
    record = after["record"]
    for slot, value in list(record.items()):
        if value == flag.placeholder:
            record.pop(slot)  # the definition now says what the phrase meant
    return after


def _render(definition: Any) -> str:
    if not definition:
        return "(no definition)"
    parts = [
        f"{f.get('var')}={f.get('label') or f.get('value')}"
        for f in definition.get("fillers") or []
    ]
    return f"{definition.get('template')}({', '.join(parts)})"


def _statements(flag: GapFlag, where: str) -> list[dict[str, str]]:
    """The statements a change to the flag's node reaches, as the preview
    lists them."""
    if where == "node":
        from apps.annotation import fragments

        aset = flag.node.annotation_set
        return [
            {"handle": s.handle, "text": (s.rendering or {}).get("text") or s.group}
            for s in aset.statements.all()
            if flag.node.handle in fragments.strings(s.record)
        ]
    if where == "interstitial":
        return [{"handle": flag.finding_id, "text": flag.sentence}]
    return []


def preview_decompose(cluster: GapCluster, template: str, fillers: dict) -> list[dict]:
    """What decomposing would change, flag by flag, without changing it."""
    flags = _open_flags(cluster)
    definition = build_definition(_schema_of(flags[0]), template, fillers)
    rows = []
    for flag in flags:
        where = _where(flag)
        row: dict[str, Any] = {"flag": flag, "where": where}
        if where not in ("node", "interstitial"):
            row["refused"] = "this flag is not on a node, so it cannot be decomposed"
        else:
            before = _read(flag, where)
            row.update(
                before=_render((before or {}).get("definition")),
                after=_render(definition),
                statements=_statements(flag, where),
            )
        rows.append(row)
    return rows


@transaction.atomic
def decompose(cluster: GapCluster, user, template: str, fillers: dict):
    """Give every flagged node of the cluster the curator's definition."""
    flags = _open_flags(cluster)
    definition = build_definition(_schema_of(flags[0]), template, fillers)
    refused = [f.key for f in flags if _where(f) not in ("node", "interstitial")]
    if refused:
        raise Refused(
            "some flags are not on a node, so the cluster cannot be decomposed: "
            + ", ".join(refused)
            + " (split them out first)"
        )
    terms = [
        chosen_term(f["value"], f["label"], "curator")
        for f in definition["fillers"]
        if not gaps.PLACEHOLDER.match(f["value"])
    ]
    changes = []
    for flag in flags:
        where = _where(flag)
        status = _flag_state(flag)
        before = _read(flag, where)
        after = _decomposed(flag, where, before, definition)
        _write(flag, where, after, user, terms, f"gap {flag.key}: decomposed")
        _settle(flag, "decomposed", user, _render(definition))
        changes.append(
            {
                "flag": flag.key,
                "where": where,
                "before": before,
                "after": _read(flag, where),
                "flag_before": status,
            }
        )
    return _finish(
        cluster, user, "decompose", {"definition": definition}, changes, "decomposed"
    )


# ── keep as text, request a term ─────────────────────────────────────────────


def _flags_only(cluster, user, flags, status) -> list[dict[str, Any]]:
    changes = []
    for flag in flags:
        state = _flag_state(flag)
        _settle(flag, status, user)
        changes.append(
            {
                "flag": flag.key,
                "where": "flag",
                "before": None,
                "after": None,
                "flag_before": state,
            }
        )
    return changes


@transaction.atomic
def keep_as_text(cluster: GapCluster, user, note: str):
    """No term is wanted: the slots stay unresolved, and exports carry the
    phrase as text (or leave the node definition out)."""
    note = (note or "").strip()
    if not note:
        raise Refused("say briefly why the phrase stays as text")
    flags = _open_flags(cluster)
    changes = _flags_only(cluster, user, flags, "kept_as_text")
    cluster.note = note[:2000]
    return _finish(
        cluster, user, "keep_as_text", {"note": note}, changes, "kept_as_text"
    )


def variants(cluster: GapCluster) -> list[str]:
    return sorted({f.phrase for f in cluster.flags.all() if f.phrase})


def default_target(cluster: GapCluster) -> str:
    """The ontology a requested term is meant for, from the slot type."""
    _, _, prefixes = cluster.slot_kind.partition(":")
    first = prefixes.split("|")[0] if prefixes not in ("", "any") else ""
    return first


@transaction.atomic
def request_term(
    cluster: GapCluster,
    user,
    *,
    label: str,
    definition: str,
    nearest_upstream: str,
    target_ontology: str = "",
    synonyms: Iterable[str] | None = None,
) -> TermRequest:
    """Ask for a new term. Nothing is minted here: requests.py opens the issue
    in the ecoskos repository, where the term is made."""
    label, definition = (label or "").strip(), " ".join((definition or "").split())
    nearest_upstream = (nearest_upstream or "").strip()
    if not label:
        raise Refused("give the term a label")
    if not DEFINITION_FORM.match(definition):
        raise Refused('write the definition as "A ___ that ___."')
    if not nearest_upstream or _ecoskos(nearest_upstream):
        raise Refused("choose the nearest upstream term (not a prototype term)")
    if hasattr(cluster, "request"):
        raise Refused("a term was already requested for this cluster")
    flags = _open_flags(cluster)
    if synonyms is None:
        synonyms = [v for v in variants(cluster) if v.lower() != label.lower()]
    made = TermRequest.objects.create(
        cluster=cluster,
        label=label[:300],
        definition=definition,
        nearest_upstream=nearest_upstream[:500],
        target_ontology=(target_ontology or default_target(cluster)).strip()[:100],
        synonyms=list(dict.fromkeys(s.strip() for s in synonyms if s and s.strip())),
        requested_by=user,
    )
    changes = _flags_only(cluster, user, flags, "requested")
    decision = {
        "label": made.label,
        "definition": made.definition,
        "nearest_upstream": made.nearest_upstream,
        "target_ontology": made.target_ontology,
        "synonyms": made.synonyms,
    }
    _finish(cluster, user, "request", decision, changes, "requested")
    return made


# ── undo ─────────────────────────────────────────────────────────────────────


@transaction.atomic
def revert(action: ClusterAction, user) -> None:
    """Undo one action: slots back to what they held, flags back to their
    status, the cluster back to open (or as it was). Refused, changing
    nothing, if a slot was changed since."""
    action = ClusterAction.objects.select_for_update().get(pk=action.pk)
    if action.reverted_at:
        raise Refused("this action was already undone")
    cluster = action.cluster
    later = cluster.actions.filter(at__gt=action.at, reverted_at__isnull=True)
    if later.exists():
        raise Refused("undo the later actions on this cluster first")
    if action.action in ("merge", "split"):
        _revert_moves(action)
    else:
        flags = {
            f.key: f
            for f in GapFlag.objects.filter(
                key__in=[c["flag"] for c in action.changes]
            ).select_related("node", "statement", "paper")
        }
        for change in action.changes:
            if (
                change["where"] != "flag"
                and _read(flags[change["flag"]], change["where"]) != change["after"]
            ):
                raise Refused(
                    f"the slot of flag {change['flag']} was changed after this action; "
                    "it is not overwritten"
                )
        for change in reversed(action.changes):
            flag = flags[change["flag"]]
            if change["where"] != "flag":
                _write(
                    flag,
                    change["where"],
                    change["before"],
                    user,
                    [],
                    f"gap {flag.key}: {action.action} undone",
                )
            flag.refresh_from_db()
            before = change["flag_before"]
            flag.status = before["status"]
            flag.resolved_value = before["resolved_value"]
            flag.resolved_by_id = before["resolved_by"]
            flag.resolved_at = before["resolved_at"]
            flag.save()
        if action.action == "request":
            TermRequest.objects.filter(cluster=cluster).delete()
        if action.action == "keep_as_text":
            cluster.note = ""
    cluster.status = action.cluster_status_before
    cluster.save()
    action.reverted_at, action.reverted_by = timezone.now(), user
    action.save()
    emit(
        user,
        "gap.cluster.revert",
        "GapCluster",
        cluster.pk,
        {"action": action.pk, "undid": action.action},
    )


def _revert_moves(action: ClusterAction) -> None:
    for change in action.changes:
        GapFlag.objects.filter(key=change["flag"], cluster_id=change["to"]).update(
            cluster_id=change["from"]
        )
    if action.action == "merge":
        GapCluster.objects.filter(pk__in=action.decision.get("merged") or []).update(
            status="open", merged_into=None
        )
    else:
        made = GapCluster.objects.filter(pk=action.decision.get("into")).first()
        if made is not None and not made.flags.exists():
            made.delete()
