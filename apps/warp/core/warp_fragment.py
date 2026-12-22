"""Annotation fragments: what one unit of annotation contributes to a StatementSet.

The model-free half of fitting, shared by every workflow: the interstitial
fitter (apps/interstitial/engine/warp_fit.py) passes a model's payload
through `build_fragment`, and `check_fragment` checks any fragment.

The fragment (`warp-fragment/1`) is what one finding contributes to its
paper's StatementSet, under local handles that assembly (Step 7) turns into
final identifiers:

    {format, finding_id, routing, fit, records: {nodes, node_definitions,
     <group>_statements..., study_results, site_definitions,
     strategy_definitions, criteria_sets, agents}, links, residue, notes,
     removed, refused, preserved}

Handles: statements `@s1`, `@s2`; evidence lines `@s1-el1`; study results
`@r1`; agents the source names `@agent-1`; nodes `node:h1` (from grounding);
and the paper-level records application code supplies: `@source` (the
article), `@author-1..n` (its authors), `@cited-1` (a work it cites, for a
cited finding) and `@annotator` (the model that made the annotation). A link
to another finding's statement is `f3/@s1`.

What the model writes and what code writes are kept apart. The model writes
authorable slots only (warp_adapter's authoring policy); anything else it
writes is removed and listed in `removed`. Code writes: id, type,
statementText (the reviewed sentence when the finding is one statement),
original_text and source_spans (the verbatim quotation), reportedIn,
dateAuthored (the publication year), author contributions (the source's
authors, or the cited work for a cited finding), record metadata with the
annotator contribution, and evidence-assessor contributions on any evidence
line the model proposed.

Judgements are never filled to satisfy validation: a statement's direction,
strength and score are removed (unless its class requires the verdict, as a
group of verdicts does, and then a statement without one is refused); an
evidence line without a stated direction is dropped, not made neutral; an
unstated evidence type is `not_stated`. A supporting record (a criteria set,
say) missing a slot its class requires, or naming an agent the source does
not name, is refused, not invented; so is a statement whose required
reference to such a record was not established.

Which lists are supporting records, which slots are links and which groups
are verdicts all come from the schema (warp_adapter.WarpSchema), never from
group names.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any, Sequence

from apps.warp.core import hints, policy, warp_adapter, warp_identifiers
from apps.warp.core.vocab_sources import normalize

FIT_VERSION = "warp-fit/1"
FRAGMENT_FORMAT = "warp-fragment/1"
PROVENANCE_VERSION = "warp-provenance/1"
# Source-document fields with a WARP home on EcoDocument; the rest of the
# lookup record stays in the review bundle, with its provenance.
DOCUMENT_FIELDS = {"title": "title", "doi": "doi", "pmid": "pmid"}
SOURCE, ANNOTATOR = "@source", "@annotator"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- what application code knows -------------------------------------------------------


def source_records(state: dict[str, Any]) -> dict[str, Any]:
    """The article and its authors as WARP records under handles, from the
    bibliographic lookup. Nothing is added that the lookup did not establish."""
    source = state.get("source_document") or {}
    record = dict(source.get("record") or {})
    provenance = source.get("provenance") or {}
    document: dict[str, Any] = {"id": SOURCE, "type": "EcoDocument"}
    for key, slot in DOCUMENT_FIELDS.items():
        if record.get(key) not in (None, "", []):
            document[slot] = str(record[key])
    if not document.get("title"):
        document["title"] = (
            state.get("citation") or state.get("filename") or "Uploaded article"
        )
    year = record.get("year")
    if year:
        document["dateAuthored"] = str(year)  # publication date, never the study period
    authors = [
        {
            "id": f"@author-{n}",
            "type": "EcoAgent",
            "name": str(name),
            "agent_kind": "researcher",
            "subtype": "person",
        }
        for n, name in enumerate(record.get("authors") or [], 1)
    ]
    used = set(DOCUMENT_FIELDS) | {"year", "authors"}
    unmapped = {
        key: {"value": value, "provenance": provenance.get(key)}
        for key, value in record.items()
        if key not in used and value not in (None, "", [])
    }
    return {
        "version": PROVENANCE_VERSION,
        "document": document,
        "authors": authors,
        "publication_year": str(year) if year else None,
        "unmapped": unmapped,
    }


def annotator_agent(profile: dict[str, Any] | None) -> dict[str, Any]:
    model = (profile or {}).get("model", "unknown model")
    return {
        "id": ANNOTATOR,
        "type": "EcoAgent",
        "subtype": "software",
        "name": f"{model} (language model) via the interstitial sentences tool",
    }


# --- building the fragment ---------------------------------------------------------------


def strip(
    schema: warp_adapter.WarpSchema,
    obj: Any,
    class_name: str,
    path: str,
    removed: list[dict[str, str]],
) -> Any:
    """Keep only authorable slots, recursively through inlined objects."""
    if not isinstance(obj, dict):
        return obj
    class_name = schema.concrete_class(obj, class_name)
    kept = {}
    for key, value in obj.items():
        view = schema.slot(class_name, key)
        here = f"{path}.{key}"
        if view is None:
            removed.append({"path": here, "reason": f"{class_name} has no slot {key}"})
            continue
        if not view.authorable:
            removed.append(
                {
                    "path": here,
                    "reason": f"{class_name}.{key} is {view.role.replace('_', '-')}",
                }
            )
            continue
        if view.kind == "reference":
            # A reference holds a handle. A model sometimes writes the whole
            # record instead; keep its handle when it has one, drop it if not,
            # and never let an object reach a slot WARP's scripts read as an id.
            items, kept_items = (value if isinstance(value, list) else [value]), []
            for item in items:
                if isinstance(item, dict) and isinstance(
                    item.get("id") or item.get("handle"), str
                ):
                    kept_items.append(item.get("id") or item.get("handle"))
                    removed.append(
                        {
                            "path": here,
                            "reason": "an inline record where a reference belongs; "
                            "kept its handle",
                        }
                    )
                elif isinstance(item, str):
                    kept_items.append(item)
                else:
                    removed.append(
                        {"path": here, "reason": "a reference must be a handle"}
                    )
            if not kept_items:
                continue
            value = kept_items if view.multivalued else kept_items[0]
        if view.kind == "class":
            if isinstance(value, list):
                value = [
                    strip(schema, item, view.target, f"{here}[{i}]", removed)
                    for i, item in enumerate(value)
                ]
            else:
                value = strip(schema, value, view.target, here, removed)
        kept[key] = value
    return kept


def _section(schema: warp_adapter.WarpSchema, section: str | None) -> str | None:
    return section if section in schema.enum_values("DocumentSectionEnum") else None


def _named_in(text: str, *sources: str) -> bool:
    wanted = normalize(text or "")
    return bool(wanted) and any(wanted in normalize(source or "") for source in sources)


def _values(value: Any) -> list[Any]:
    if value in (None, "", []):
        return []
    return list(value) if isinstance(value, list) else [value]


def _listed(names: list[str]) -> str:
    if len(names) < 2:
        return "".join(names) or "nothing more"
    return ", ".join(names[:-1]) + " and " + names[-1]


def _supporting_references(
    schema: warp_adapter.WarpSchema, class_name: str, depth: int = 0
) -> list[tuple[tuple[str, ...], str, bool]]:
    """(slot path, range, required all the way) for each reference from a
    statement class to an id-keyed supporting record, through inlined classes."""
    targets = {
        c.class_name
        for c in schema.supporting
        if not c.node_keyed and c.class_name != policy.AGENT_CLASS
    }
    found: list[tuple[tuple[str, ...], str, bool]] = []
    for view in schema.authoring_slots(class_name):
        if view.kind == "reference" and view.range in targets:
            found.append(((view.name,), view.target, view.required))
        elif view.kind == "class" and depth < 3 and not view.multivalued:
            for path, rng, required in _supporting_references(
                schema, view.target, depth + 1
            ):
                found.append(((view.name, *path), rng, view.required and required))
    return found


def _unestablished(
    schema: warp_adapter.WarpSchema,
    class_name: str,
    record: dict[str, Any],
    established: dict[str, set[str]],
) -> str | None:
    """The supporting record a statement needs or names but this annotation did
    not establish (refused or never written), or None."""
    for path, rng, required in _supporting_references(schema, class_name):
        value: Any = record
        for part in path:
            value = value.get(part) if isinstance(value, dict) else None
        values = _values(value)
        if (required and not values) or any(
            v not in established.get(rng, set()) for v in values
        ):
            return rng
    return None


def build_fragment(
    schema: warp_adapter.WarpSchema,
    state: dict[str, Any],
    finding: dict[str, Any],
    payload: dict[str, Any],
    routing: dict[str, Any],
    grounding: dict[str, Any],
    created: str,
) -> dict[str, Any]:
    finding_id = finding["finding_id"]
    span = finding.get("source_span") or {}
    quotation, sentence = span.get("text", ""), finding.get("sentence", "")
    source = source_records(state)
    removed: list[dict[str, str]] = []
    refused: list[dict[str, Any]] = []
    notes = list(payload.get("notes") or [])
    preserved: dict[str, Any] = {}
    records: dict[str, list[dict[str, Any]]] = {
        "nodes": copy.deepcopy(grounding.get("node_drafts") or []),
        "node_definitions": copy.deepcopy(grounding.get("node_definitions") or []),
    }
    node_ids = {n["id"] for n in records["nodes"]}
    for i, node in enumerate(payload.get("nodes") or []):
        handle = str(node.get("id") or node.get("handle") or "")
        if (
            not re.fullmatch(r"(node|site):h[0-9A-Za-z_-]+", handle)
            or handle in node_ids
        ):
            refused.append(
                {
                    "record": node,
                    "reason": "a new node needs a fresh node:hN (or site:hN) handle",
                }
            )
            continue
        clean = {
            k: node[k]
            for k in (
                "name",
                "entity_term",
                "entity_type",
                "measured_attribute",
                "state_or_change_qualifier",
                "life_stage",
                "life_stage_term",
            )
            if node.get(k) not in (None, "")
        }
        records["nodes"].append(
            {
                "id": handle,
                **strip(schema, clean, "CausalNode", f"nodes[{handle}]", removed),
            }
        )
        node_ids.add(handle)

    # Agents the source names, then the other supporting records.
    agents_ok = set()
    for agent in payload.get("agents") or []:
        handle = str(agent.get("id") or agent.get("handle") or "")
        if not re.fullmatch(r"@agent-[0-9]+", handle) or not _named_in(
            agent.get("name", ""), sentence, quotation
        ):
            refused.append(
                {
                    "record": agent,
                    "reason": "an agent must be named in the sentence or quotation",
                }
            )
            continue
        records.setdefault("agents", []).append(
            {
                "id": handle,
                "type": "EcoAgent",
                "name": agent["name"],
                **(
                    {"agent_kind": agent["agent_kind"]}
                    if agent.get("agent_kind") in schema.enum_values("AgentKindEnum")
                    else {}
                ),
            }
        )
        agents_ok.add(handle)
    established: dict[str, set[str]] = {}  # class -> handles of records kept
    for collection in schema.supporting:
        key, class_name = collection.name, collection.class_name
        if class_name == policy.AGENT_CLASS:
            continue
        required = [v.name for v in schema.authoring_slots(class_name) if v.required]
        for n, item in enumerate(payload.get(key) or [], 1):
            clean = strip(schema, item, class_name, f"{key}[{n - 1}]", removed)
            if collection.node_keyed:
                # Sites and strategies are identified by their node.
                if clean.get("node") not in node_ids:
                    refused.append(
                        {
                            "record": item,
                            "reason": f"a {class_name} needs its node in nodes",
                        }
                    )
                    continue
                handle = clean["node"]
            else:
                handle = str(item.get("id") or item.get("handle") or "")
                if not re.fullmatch(r"@[a-z]+[0-9]+", handle):
                    handle = f"@{key[0]}{n}"
                clean["id"] = handle
                if schema.slot(class_name, "type") is not None:
                    clean["type"] = class_name
                missing = [f for f in required if not clean.get(f)]
                unnamed = [
                    value
                    for view in schema.authoring_slots(class_name)
                    if view.kind == "reference" and view.reference_target == "agent"
                    for value in _values(clean.get(view.name))
                    if value not in agents_ok
                ]
                if missing or unnamed:
                    refused.append(
                        {
                            "record": item,
                            "reason": f"a {class_name} needs {_listed(required)} "
                            "and agents the source names; not manufactured "
                            f"(missing: {', '.join(missing) or 'a named agent'})",
                        }
                    )
                    continue
            if "reportedIn" in schema.induced(class_name):
                clean["reportedIn"] = [SOURCE]
            established.setdefault(class_name, set()).add(handle)
            records.setdefault(key, []).append(clean)

    # Statements.
    groups = {g.name: g for g in schema.groups}
    statements = payload.get("statements") or []
    authors = (
        ["@cited-1"]
        if finding.get("attribution") == "cited"
        else [a["id"] for a in source["authors"]]
    )
    if not authors:
        notes.append(
            "No source authors are known, so no author contribution was recorded."
        )
    handles: dict[str, str] = {}
    for n, entry in enumerate(statements, 1):
        group = groups.get(entry.get("group"))
        handle = f"@s{n}"
        handles[str(entry.get("handle") or handle)] = handle
        if group is None or group.name not in routing.get("groups", []):
            refused.append(
                {
                    "record": entry,
                    "reason": f"group {entry.get('group')!r} was not routed",
                }
            )
            continue
        record = strip(
            schema, entry.get("record") or {}, group.statement_class, handle, removed
        )
        req_authorable = [
            v.name for v in schema.authoring_slots(group.statement_class) if v.required
        ]
        if req_authorable and not any(
            record.get(slot) not in (None, "", []) for slot in req_authorable
        ):
            refused.append(
                {
                    "record": entry,
                    "reason": f"empty {group.statement_class} shell missing required slots "
                    f"({', '.join(req_authorable)})",
                }
            )
            continue
        never_draft = set(hints.load().get("never_model_draft") or ())
        for slot in list(record):
            if slot in never_draft or f"{group.statement_class}.{slot}" in never_draft:
                record.pop(slot)
                removed.append(
                    {
                        "path": f"{handle}.{slot}",
                        "reason": "requires human authority; never drafted by a model",
                    }
                )
        if not group.verdict_required:
            for slot in policy.JUDGEMENT_SLOTS:
                if slot in record:
                    removed.append(
                        {
                            "path": f"{handle}.{slot}",
                            "reason": "assessment-level judgement on a source statement",
                        }
                    )
                    record.pop(slot)
        for slot in ("strength",):
            if slot in (entry.get("record") or {}):
                preserved.setdefault(handle, {})["certainty_grade"] = entry["record"][
                    slot
                ]
        spans = [
            {
                "text": quotation,
                **(
                    {"section": _section(schema, span.get("section"))}
                    if _section(schema, span.get("section"))
                    else {}
                ),
            }
        ]
        finish_statement(
            record,
            handle,
            group,
            text=sentence,
            replace_text=len(statements) == 1,
            spans=spans,
            source=source,
            authors=authors,
            contributor=ANNOTATOR,
            created=created,
            removed=removed,
        )
        unestablished = _unestablished(
            schema, group.statement_class, record, established
        )
        if unestablished:
            refused.append(
                {
                    "record": entry,
                    "reason": f"a {group.statement_class} needs a {unestablished} "
                    "established in this annotation; none was, so none was made up",
                }
            )
            continue
        if group.verdict_required and not record.get(policy.VERDICT_SLOT):
            refused.append(
                {
                    "record": entry,
                    "reason": f"a {group.statement_class}'s verdict "
                    f"({policy.VERDICT_SLOT}) was not stated",
                }
            )
            continue
        records.setdefault(group.statements_slot, []).append(record)

    # Links to statements (and through them to derived propositions).
    present = {
        r["id"] for g in groups.values() for r in records.get(g.statements_slot, [])
    }
    links = []
    for group in groups.values():
        for record in records.get(group.statements_slot, []):
            for slot in schema.link_slots:
                if slot not in record:
                    continue
                kept = []
                for value in (
                    record[slot] if isinstance(record[slot], list) else [record[slot]]
                ):
                    target = handles.get(value, value)
                    if target in present or re.fullmatch(
                        r"f[0-9]+/@s[0-9]+", str(target)
                    ):
                        kept.append(target)
                        links.append({"from": record["id"], "slot": slot, "to": target})
                    else:
                        removed.append(
                            {
                                "path": f"{record['id']}.{slot}",
                                "reason": f"{value!r} is not a statement handle",
                            }
                        )
                if kept:
                    record[slot] = kept
                else:
                    record.pop(slot)
    if finding.get("attribution") == "cited":
        records.setdefault("documents", []).append(
            {
                "id": "@cited-source",
                "type": "EcoDocument",
                "title": finding.get("cited_source") or "work cited by the source",
            }
        )
    return {
        "format": FRAGMENT_FORMAT,
        "fit_version": FIT_VERSION,
        "finding_id": finding_id,
        "routing": routing,
        "fit": payload.get("fit", "none"),
        "records": records,
        "links": links,
        "residue": list(payload.get("residue") or []),
        "notes": notes,
        "removed": removed,
        "refused": refused,
        "preserved": preserved,
        "cited": (
            {"handle": "@cited-1", "source": finding.get("cited_source")}
            if finding.get("attribution") == "cited"
            else None
        ),
    }


def finish_statement(
    record: dict[str, Any],
    handle: str,
    group: warp_adapter.Group,
    *,
    text: str,
    replace_text: bool,
    spans: list[dict[str, Any]],
    source: dict[str, Any],
    authors: list[str],
    contributor: str,
    created: str,
    removed: list[dict[str, str]],
) -> None:
    """What code writes on a statement, from facts it holds: its id and type,
    its text and quotation, the source and its authors, the annotation's
    contributor (a model or a person) and its evidence lines' assessor.

    `text` is the statementText to write when `replace_text` is set or none
    was written (the reviewed sentence, for a finding); an annotator-written
    one is otherwise kept. An evidence
    line without a stated direction is dropped, not made neutral."""
    lines = []
    for k, line in enumerate(record.get("hasEvidenceLines") or [], 1):
        if not line.get("directionOfEvidenceProvided"):
            removed.append(
                {
                    "path": f"{handle}.hasEvidenceLines[{k - 1}]",
                    "reason": "no stated direction: dropped, not filled with neutral",
                }
            )
            continue
        line = dict(line)
        line.setdefault("evidence_type", "not_stated")
        line.update(
            id=f"{handle}-el{k}",
            type="EcoEvidenceLine",
            contributions=[
                {
                    "id": f"{handle}-el{k}-assessment",
                    "type": "EcoContribution",
                    "role": "evidence_assessor",
                    "contributor": contributor,
                    "date": created[:10],
                }
            ],
        )
        lines.append(line)
    if lines:
        record["hasEvidenceLines"] = lines
    else:
        record.pop("hasEvidenceLines", None)
    record.update(id=handle, type=group.statement_class)
    if replace_text or not record.get("statementText"):
        record["statementText"] = text
    record["original_text"] = " … ".join(s["text"] for s in spans)
    record["source_spans"] = spans
    record["reportedIn"] = [SOURCE]
    if source["publication_year"]:
        record["dateAuthored"] = source["publication_year"]
    record["contributions"] = [
        {
            "id": f"{handle}-author-{i}",
            "type": "EcoContribution",
            "role": "author",
            "contributor": agent,
        }
        for i, agent in enumerate(authors, 1)
    ]
    record["recordMetadata"] = {
        "dateRecordCreated": created,
        "contributions": [
            {
                "id": f"{handle}-annotation",
                "type": "EcoContribution",
                "role": "annotator",
                "contributor": contributor,
                "date": created[:10],
            }
        ],
    }


MANUAL_UNIT = "m"


def person_agent(key: str, name: str) -> dict[str, Any]:
    """A person who annotated by hand, under the annotator handle."""
    return {"id": ANNOTATOR, "type": "EcoAgent", "subtype": "person", "name": name}


def build_manual_fragment(
    schema: warp_adapter.WarpSchema,
    source: dict[str, Any],
    *,
    statements: list[dict[str, Any]],
    nodes: Sequence[dict[str, Any]] = (),
    node_definitions: Sequence[dict[str, Any]] = (),
    supporting: dict[str, list[dict[str, Any]]] | None = None,
    created: str,
    unit: str = MANUAL_UNIT,
) -> dict[str, Any]:
    """One hand annotation (all of it, or the part being checked) as a fragment.

    `statements`: `{handle: "@s<n>", group, record, spans: [TextSpan]}`, with
    the record as the form bound it (authorable slots, references as
    handles); `nodes` (`node:h<n>`) and `node_definitions` likewise; and
    `supporting`, StatementSet collection name -> records with their handle in
    `id` (or `node`, for a node-keyed collection). The whole annotation is one
    unit, so a record two statements share is one record. Code fills what it
    fills for a model's annotation (`finish_statement`), with the person as
    the annotator; what the schema does not allow is removed or refused here,
    never written."""
    removed: list[dict[str, str]] = []
    refused: list[dict[str, Any]] = []
    authors = [a["id"] for a in source["authors"]]
    notes = (
        []
        if authors
        else ["No source authors are known, so no author contribution was recorded."]
    )
    records: dict[str, list[dict[str, Any]]] = {
        "nodes": [
            {**strip(schema, n, policy.NODE_CLASS, n["id"], removed), "id": n["id"]}
            for n in nodes
        ],
        "node_definitions": [copy.deepcopy(d) for d in node_definitions],
    }
    node_ids = {n["id"] for n in records["nodes"]}
    established: dict[str, set[str]] = {}
    for collection in schema.supporting:
        for item in (supporting or {}).get(collection.name) or []:
            class_name = collection.class_name
            handle = item.get(collection.key)
            if handle is None:
                refused.append(
                    {
                        "record": item,
                        "reason": f"a {class_name} needs its {collection.key}",
                    }
                )
                continue
            clean = strip(
                schema, item, class_name, f"{collection.name}:{handle}", removed
            )
            if collection.node_keyed:
                if handle not in node_ids:
                    refused.append(
                        {"record": item, "reason": f"a {class_name} needs its node"}
                    )
                    continue
            else:
                clean["id"] = handle
                if schema.slot(class_name, "type") is not None:
                    clean["type"] = class_name
            if "reportedIn" in schema.induced(class_name):
                clean["reportedIn"] = [SOURCE]
            established.setdefault(class_name, set()).add(handle)
            records.setdefault(collection.name, []).append(clean)
    groups = {g.name: g for g in schema.groups}
    kept: list[tuple[warp_adapter.Group, dict[str, Any]]] = []
    taken = node_ids | {h for handles in established.values() for h in handles}
    for entry in statements:
        handle, group = entry["handle"], groups.get(entry.get("group") or "")
        if handle in taken:
            refused.append(
                {"record": entry, "reason": f"handle {handle} is already in use"}
            )
            continue
        taken.add(handle)
        if group is None:
            refused.append(
                {
                    "record": entry,
                    "reason": f"no group {entry.get('group')!r} in WARP "
                    f"{schema.version}",
                }
            )
            continue
        record = strip(
            schema, entry.get("record") or {}, group.statement_class, handle, removed
        )
        never_draft = set(hints.load().get("never_model_draft") or ())
        for slot in list(record):
            if slot in never_draft or f"{group.statement_class}.{slot}" in never_draft:
                record.pop(slot)
                removed.append(
                    {
                        "path": f"{handle}.{slot}",
                        "reason": "requires human authority; never drafted by a model",
                    }
                )
        if not group.verdict_required:
            for slot in policy.JUDGEMENT_SLOTS:
                if record.pop(slot, None) is not None:
                    removed.append(
                        {
                            "path": f"{handle}.{slot}",
                            "reason": "assessment-level judgement on a source "
                            "statement",
                        }
                    )
        spans = [
            {
                k: s[k]
                for k in ("text", "start_char", "end_char", "section")
                if s.get(k) not in (None, "")
            }
            for s in entry.get("spans") or []
        ]
        if not spans:
            refused.append(
                {
                    "record": entry,
                    "reason": "a statement needs the text it " "was annotated from",
                }
            )
            continue
        finish_statement(
            record,
            handle,
            group,
            text=" ".join(s["text"] for s in spans),
            replace_text=False,
            spans=spans,
            source=source,
            authors=authors,
            contributor=ANNOTATOR,
            created=created,
            removed=removed,
        )
        unestablished = _unestablished(
            schema, group.statement_class, record, established
        )
        if unestablished:
            refused.append(
                {
                    "record": entry,
                    "reason": f"a {group.statement_class} "
                    f"needs a {unestablished} established in this annotation",
                }
            )
            continue
        if group.verdict_required and not record.get(policy.VERDICT_SLOT):
            refused.append(
                {
                    "record": entry,
                    "reason": f"a {group.statement_class}'s "
                    f"verdict ({policy.VERDICT_SLOT}) was not stated",
                }
            )
            continue
        kept.append((group, record))
    present = {record["id"] for _, record in kept}
    links = []
    for group, record in kept:
        for slot in schema.link_slots:
            if slot not in record:
                continue
            values = record[slot] if isinstance(record[slot], list) else [record[slot]]
            targets = [v for v in values if v in present]
            for value in values:
                if value in present:
                    links.append({"from": record["id"], "slot": slot, "to": value})
                else:
                    removed.append(
                        {
                            "path": f"{record['id']}.{slot}",
                            "reason": f"{value!r} is not a statement here",
                        }
                    )
            if targets:
                record[slot] = targets
            else:
                record.pop(slot)
        records.setdefault(group.statements_slot, []).append(record)
    return {
        "format": FRAGMENT_FORMAT,
        "fit_version": FIT_VERSION,
        "finding_id": unit,
        "routing": {"status": "routed", "groups": sorted({g.name for g, _ in kept})},
        "fit": "manual",
        "records": records,
        "links": links,
        "residue": [],
        "notes": notes,
        "removed": removed,
        "refused": refused,
        "preserved": {},
        "cited": None,
    }


# --- checking it ---------------------------------------------------------------------


def as_statement_set(
    fragment: dict[str, Any],
    source: dict[str, Any] | None = None,
    annotator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The fragment as a StatementSet, with the context its handles point at."""
    data = {
        "id": f"fragment:{fragment['finding_id']}",
        **copy.deepcopy(fragment["records"]),
    }
    if source:
        data.setdefault("documents", []).insert(0, copy.deepcopy(source["document"]))
        data.setdefault("agents", [])
        data["agents"] = copy.deepcopy(source["authors"]) + data["agents"]
    if annotator:
        data.setdefault("agents", []).append(copy.deepcopy(annotator))
    if fragment.get("cited"):
        data.setdefault("agents", []).append(
            {
                "id": "@cited-1",
                "type": "EcoAgent",
                "name": fragment["cited"]["source"] or "cited authors",
                "agent_kind": "researcher",
            }
        )
    return {k: v for k, v in data.items() if v not in ([], None)}


def check_fragment(
    schema: warp_adapter.WarpSchema,
    fragment: dict[str, Any],
    grounding: dict[str, Any],
    source: dict[str, Any],
    annotator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structure, LinkML and identifier checks of one fragment, with its context.
    `annotator` is the `@annotator` record (a model's, by default)."""
    data = as_statement_set(fragment, source, annotator or annotator_agent({}))
    linkml_valid, messages = schema.validate(data)
    unknown = [p.as_dict() for p in schema.unknown_fields(data)]
    identifiers = [
        p.as_dict() for p in warp_identifiers.check_identifiers(data, schema, grounding)
    ]
    open_items = []
    routing = fragment.get("routing") or {}
    if routing.get("status") != "routed":
        open_items.append(
            f"routing {routing.get('status')}: {routing.get('reason', '')}".strip()
        )
    if not any(data.get(g.statements_slot) for g in schema.groups):
        open_items.append("no statement was produced")
    open_items += [f"refused: {r['reason']}" for r in fragment.get("refused") or []]
    open_items += [
        f"terminology: {u['label']} ({u['target']})"
        for u in grounding.get("unresolved") or []
    ]
    defined = {d["node"] for d in data.get("node_definitions") or []} | {
        d["node"]
        for key in ("site_definitions", "strategy_definitions")
        for d in data.get(key) or []
    }
    open_items += [
        f"terminology: {n['id']} ({n.get('name')}) has no node definition, only the source's wording"
        for n in data.get("nodes") or []
        if n["id"] not in defined
    ]
    if any(
        line
        for g in schema.groups
        for s in data.get(g.statements_slot, [])
        for line in s.get("hasEvidenceLines") or []
    ):
        open_items.append(
            "evidence line direction was judged by the model; confirm it against the source"
        )
    valid = linkml_valid is True and not unknown and not identifiers
    return {
        "version": FIT_VERSION,
        "valid": None if linkml_valid is None else valid,
        "linkml_valid": linkml_valid,
        "linkml_messages": messages,
        "unknown_fields": unknown,
        "identifier_problems": identifiers,
        "open_items": open_items,
        "removed": fragment.get("removed") or [],
    }
