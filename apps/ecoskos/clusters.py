"""The curators' queue: open gap flags gathered into clusters.

A cluster is the open flags of one slot type (what the slots take: classes or
individuals, from which ontologies) whose phrases normalize alike: lowercase,
lemmatized, with whitespace and punctuation stripped. Curators may merge and
split clusters by hand; a cluster they have touched is `manual`, and
reclustering leaves its flags where they are. Merges and splits are logged
(ClusterAction) and can be undone like any curator action (curation.revert).

A cluster is "ready" for a term when its flags come from at least
ECOSKOS_MINT_THRESHOLD distinct source documents, unless a curator said
otherwise (`ready_override`) or tagged it priority.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any, Iterable

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q

from apps.audit.services import emit

from .models import ClusterAction, GapCluster, GapFlag

OPEN = "open"
_PUNCTUATION = re.compile(r"[^\w\s]+")
_SPACE = re.compile(r"\s+")


@functools.lru_cache(maxsize=1)
def _nlp():
    """spaCy's small English model, if installed (the `nlp` extra); None
    otherwise, and phrases are then lemmatized by a plural rule alone."""
    try:
        import spacy

        return spacy.load("en_core_web_sm", disable=["parser", "ner"])
    except Exception:  # not installed, or no model: the rule below is enough
        return None


def _rule_lemma(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "shes", "ches", "xes", "zzes")):
        return word[:-2]  # biomasses -> biomass, bushes -> bush, boxes -> box
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def normalize(phrase: str) -> str:
    """The phrase as clusters compare it: lowercase, lemmatized, without
    punctuation and with single spaces ("Shrub-covers " -> "shrub cover")."""
    text = unicodedata.normalize("NFKC", phrase or "").lower()
    text = _SPACE.sub(" ", _PUNCTUATION.sub(" ", text)).strip()
    if not text:
        return ""
    nlp = _nlp()
    if nlp is not None:
        words = [t.lemma_.lower() or t.text for t in nlp(text) if not t.is_space]
    else:
        words = [_rule_lemma(w) for w in text.split(" ")]
    return " ".join(w for w in words if w.strip())


def slot_kind(slot_type: dict[str, Any] | None) -> str:
    """What a flagged slot takes: "class:OBA|PATO", "individual:ENVO" ..."""
    slot_type = slot_type or {}
    prefixes = sorted({str(p) for p in slot_type.get("allowed_prefixes") or []})
    return f"{slot_type.get('needs') or 'value'}:{'|'.join(prefixes) or 'any'}"


def describe_kind(kind: str) -> str:
    """A slot kind in words, for curators."""
    needs, _, prefixes = kind.partition(":")
    noun = {"class": "a class", "individual": "an individual"}.get(needs, "a value")
    if prefixes in ("", "any"):
        return f"{noun} from any source"
    return f"{noun} from {' or '.join(prefixes.split('|'))}"


def threshold() -> int:
    return int(getattr(settings, "ECOSKOS_MINT_THRESHOLD", 2) or 2)


def documents(cluster: GapCluster) -> int:
    """How many distinct source documents its flags come from."""
    return cluster.flags.values("document").distinct().count()


def is_ready(cluster: GapCluster, count: int | None = None) -> bool:
    if cluster.priority:
        return True
    if cluster.ready_override is not None:
        return cluster.ready_override
    return (documents(cluster) if count is None else count) >= threshold()


@transaction.atomic
def recluster(project) -> int:
    """Put every open flag of the project without a manual cluster into the
    open cluster of its slot kind and phrase (making it if needed), and drop
    automatic clusters left empty. Returns how many flags moved."""
    moved = 0
    flags = GapFlag.objects.filter(project=project, status=GapFlag.STATUS_OPEN).filter(
        Q(cluster__isnull=True) | Q(cluster__manual=False, cluster__status=OPEN)
    )
    for flag in flags.select_related("cluster"):
        kind, key = slot_kind(flag.slot_type), normalize(flag.phrase)
        if flag.cluster and (flag.cluster.slot_kind, flag.cluster.phrase_key) == (
            kind,
            key,
        ):
            continue
        cluster = (
            GapCluster.objects.filter(
                project=project, slot_kind=kind, phrase_key=key, status=OPEN
            )
            .order_by("manual", "pk")
            .first()
        )
        if cluster is None:
            cluster = GapCluster.objects.create(
                project=project, slot_kind=kind, phrase_key=key
            )
        flag.cluster = cluster
        flag.save(update_fields=["cluster"])
        moved += 1
    GapCluster.objects.filter(project=project, manual=False, status=OPEN).annotate(
        n=Count("flags")
    ).filter(n=0).delete()
    return moved


def queue(
    project,
    *,
    kind: str = "",
    origin: str = "",
    documents_in: Iterable[int] = (),
    ready: str = "",
) -> list[dict[str, Any]]:
    """The open clusters with what the queue shows, filtered. `ready`: "ready",
    "waiting" or "priority"; `documents_in`: only clusters with a flag from
    one of these documents."""
    found = GapCluster.objects.filter(project=project, status=OPEN)
    if kind:
        found = found.filter(slot_kind=kind)
    if origin:
        found = found.filter(flags__origin=origin)
    wanted = [int(d) for d in documents_in]
    if wanted:
        found = found.filter(flags__document__in=wanted)
    if ready == "priority":
        found = found.filter(priority=True)
    # Counted over all of a cluster's flags, not only those the filters matched.
    found = GapCluster.objects.filter(pk__in=found.values("pk"))
    rows = []
    for cluster in found.annotate(
        n_flags=Count("flags", distinct=True),
        n_documents=Count("flags__document", distinct=True),
    ):
        ok = is_ready(cluster, cluster.n_documents)
        if (ready == "ready" and not ok) or (ready == "waiting" and ok):
            continue
        variants = sorted({f.phrase for f in cluster.flags.all()})
        rows.append(
            {
                "cluster": cluster,
                "variants": variants,
                "kind": describe_kind(cluster.slot_kind),
                "flags": cluster.n_flags,
                "documents": cluster.n_documents,
                "ready": ok,
            }
        )
    rows.sort(
        key=lambda r: (not r["cluster"].priority, not r["ready"], -r["documents"])
    )
    return rows


def kinds(project) -> list[tuple[str, str]]:
    found = (
        GapCluster.objects.filter(project=project, status=OPEN)
        .values_list("slot_kind", flat=True)
        .distinct()
    )
    return [(k, describe_kind(k)) for k in sorted(found)]


# ── a curator's hand ─────────────────────────────────────────────────────────


def _log(cluster, user, action, decision, changes, status_before) -> ClusterAction:
    made = ClusterAction.objects.create(
        cluster=cluster,
        action=action,
        by=user,
        decision=decision,
        changes=changes,
        cluster_status_before=status_before,
    )
    emit(
        user,
        f"gap.cluster.{action}",
        "GapCluster",
        cluster.pk,
        {"action": made.pk, "decision": decision, "changes": len(changes)},
    )
    return made


@transaction.atomic
def merge(into: GapCluster, others: Iterable[GapCluster], user) -> ClusterAction:
    """Move the flags of `others` into `into`. The others are kept, marked
    merged, so the merge can be undone."""
    others = [c for c in others if c.pk != into.pk]
    if not others:
        raise ValueError("choose at least one other cluster to merge")
    changes = []
    for other in others:
        if other.status != OPEN or other.project_id != into.project_id:
            raise ValueError(f"cluster {other.pk} cannot be merged")
        for flag in other.flags.all():
            changes.append({"flag": flag.key, "from": other.pk, "to": into.pk})
            flag.cluster = into
            flag.save(update_fields=["cluster"])
        other.status, other.merged_into, other.manual = "merged", into, True
        other.save()
    into.manual = True
    into.save()
    return _log(
        into, user, "merge", {"merged": [o.pk for o in others]}, changes, into.status
    )


@transaction.atomic
def split(cluster: GapCluster, flag_keys: Iterable[str], user) -> GapCluster:
    """Move the chosen flags out into a cluster of their own."""
    keys = set(flag_keys)
    moving = list(cluster.flags.filter(key__in=keys))
    if not moving or len(moving) == cluster.flags.count():
        raise ValueError("choose some, but not all, of the cluster's flags")
    made = GapCluster.objects.create(
        project=cluster.project,
        slot_kind=cluster.slot_kind,
        phrase_key=normalize(moving[0].phrase),
        manual=True,
        priority=cluster.priority,
    )
    changes = []
    for flag in moving:
        changes.append({"flag": flag.key, "from": cluster.pk, "to": made.pk})
        flag.cluster = made
        flag.save(update_fields=["cluster"])
    cluster.manual = True
    cluster.save()
    _log(cluster, user, "split", {"into": made.pk}, changes, cluster.status)
    return made


@transaction.atomic
def mark(cluster: GapCluster, user, *, priority=None, ready="keep") -> None:
    """Tag a cluster priority (or not), and override readiness: `ready` True,
    False, None (back to the threshold) or "keep"."""
    before = {"priority": cluster.priority, "ready_override": cluster.ready_override}
    if priority is not None:
        cluster.priority = bool(priority)
    if ready != "keep":
        cluster.ready_override = ready
    cluster.save()
    after = {"priority": cluster.priority, "ready_override": cluster.ready_override}
    emit(
        user,
        "gap.cluster.mark",
        "GapCluster",
        cluster.pk,
        {"before": before, "after": after},
    )
