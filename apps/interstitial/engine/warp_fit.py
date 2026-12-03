"""Fit one reviewed finding to WARP: an annotation fragment (Step 6).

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
strength and score are removed (CriteriaStatement's verdict excepted); an
evidence line without a stated direction is dropped, not made neutral; an
unstated evidence type is `not_stated`; a criteria set without a named
version, or an agent the source does not name, is refused, not invented.
"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from typing import Any, Callable

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import (
    review_state,
    warp_adapter,
    warp_grounding,
    warp_prompts,
)
from apps.interstitial.engine.vocab_sources import normalize

FIT_VERSION = "warp-fit/1"
FRAGMENT_FORMAT = "warp-fragment/1"
PROVENANCE_VERSION = "warp-provenance/1"
SOURCE, ANNOTATOR = "@source", "@annotator"
JUDGEMENT_SLOTS = ("direction", "strength", "score")
EXTRA_LISTS = {"study_results": "EcoStudyResult", "site_definitions": "SiteDefinition",
               "strategy_definitions": "StrategyDefinition", "criteria_sets": "CriteriaSet",
               "agents": "EcoAgent"}
# Source-document fields with a WARP home on EcoDocument; the rest of the
# lookup record stays in the review bundle, with its provenance.
DOCUMENT_FIELDS = {"title": "title", "doi": "doi", "pmid": "pmid"}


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
        document["title"] = state.get("citation") or state.get("filename") or "Uploaded article"
    year = record.get("year")
    if year:
        document["dateAuthored"] = str(year)  # publication date, never the study period
    authors = [{"id": f"@author-{n}", "type": "EcoAgent", "name": str(name),
                "agent_kind": "researcher", "subtype": "person"}
               for n, name in enumerate(record.get("authors") or [], 1)]
    used = set(DOCUMENT_FIELDS) | {"year", "authors"}
    unmapped = {key: {"value": value, "provenance": provenance.get(key)}
                for key, value in record.items() if key not in used and value not in (None, "", [])}
    return {"version": PROVENANCE_VERSION, "document": document, "authors": authors,
            "publication_year": str(year) if year else None, "unmapped": unmapped}


def annotator_agent(profile: dict[str, Any] | None) -> dict[str, Any]:
    model = (profile or {}).get("model", "unknown model")
    return {"id": ANNOTATOR, "type": "EcoAgent", "subtype": "software",
            "name": f"{model} (language model) via the interstitial sentences tool"}


# --- the fitter -----------------------------------------------------------------------

class WarpFitter:
    def __init__(self, schema: warp_adapter.WarpSchema, caller: Any, profile: dict[str, Any],
                 prompts: warp_prompts.WarpPrompts | None = None,
                 progress: Callable[[str], None] = lambda _: None, full_validation: bool = False) -> None:
        self.schema, self.caller, self.profile = schema, caller, profile
        # Full validation (warp_validate.validate_fragment) runs WARP's own
        # checks on the fragment assembled alone; the pipeline turns it on.
        self.full_validation = full_validation
        self.prompts = prompts or warp_prompts.load()
        self.progress = progress
        self._digests: dict[tuple[str, ...], str] = {}

    def context(self, choices: dict[str, Any] | None = None) -> review_state.AnnotationContext:
        snapshot = self.schema.snapshot
        return review_state.AnnotationContext(
            kind="warp", dependency={"commit": snapshot.commit,
                                     "files_sha256": snapshot.manifest.get("files_sha256")},
            prompt_version=self.prompts.version, digest_version=warp_adapter.DIGEST_VERSION,
            grounding_version=warp_grounding.GROUNDING_VERSION, fit_version=FIT_VERSION,
            renderer_rule=snapshot.manifest.get("renderer_rule"), model=self.profile,
            choices=choices or {})

    def digest(self, groups: list[str]) -> str:
        key = tuple(sorted(groups))
        if key not in self._digests:
            self._digests[key] = warp_adapter.build_digest(self.schema, key)
        return self._digests[key]

    def _call(self, name: str, values: dict[str, Any], label: str) -> tuple[dict[str, Any], dict[str, Any]]:
        stage = self.prompts.stage(name)
        payload, info = self.caller.call(name, support.with_output_schema(stage.system, stage.schema),
                                         support.fill(stage.user, values, where=f"warp {name}"),
                                         stage.schema, label)
        return payload, {**info, "stage": stage.stage_version}

    def route(self, finding: dict[str, Any], forced: list[str] | None = None) -> tuple[dict[str, Any], list[dict]]:
        """Which groups: the reviewer's choice when given, else the annotator's tests."""
        names = [g.name for g in self.schema.groups]
        if forced:
            unknown = [g for g in forced if g not in names]
            if unknown:
                raise ValueError(f"Unknown group(s) {unknown}; WARP {self.schema.version} has {names}")
            return {"status": "routed", "groups": list(forced), "reason": "chosen by the reviewer",
                    "by": "reviewer"}, []
        tests = (self.schema.snapshot.root / "docs" / "annotation-tests.md").read_text(encoding="utf-8")
        span = finding.get("source_span") or {}
        payload, info = self._call("route", {
            "sentence": finding["sentence"], "span_text": span.get("text", ""),
            "kind": finding.get("kind", ""), "topics": ", ".join(finding.get("topics") or []),
            "attribution": finding.get("attribution", ""), "groups": ", ".join(names),
            "tests": tests}, finding["finding_id"])
        groups = [g for g in payload.get("groups") or [] if g in names]
        routing = {"status": payload["status"], "groups": groups, "reason": payload.get("reason", ""),
                   "by": "model"}
        dropped = [g for g in payload.get("groups") or [] if g not in names]
        if dropped:
            routing["dropped"] = dropped
        if routing["status"] == "routed" and not groups:
            routing["status"] = "unresolved"
        return routing, [info]

    def annotate(self, state: dict[str, Any], finding: dict[str, Any], grounding: dict[str, Any],
                 previous: dict[str, Any] | None = None, groups: list[str] | None = None) -> dict[str, Any]:
        """Route, fit and check one finding; returns a review_state envelope."""
        choices = {finding["finding_id"]: {"groups": groups}} if groups else {}
        context = self.context(choices)
        calls: list[dict[str, Any]] = list(grounding.get("calls") or [])
        draft: dict[str, Any] = {}
        try:
            routing, route_calls = self.route(finding, groups)
            calls += route_calls
            draft["routing"] = routing
            payload = {"statements": [], "fit": "none", "residue": [], "notes": []}
            if routing["status"] == "routed":
                self.progress(f"Fitting {finding['finding_id']} to {', '.join(routing['groups'])}.")
                span = finding.get("source_span") or {}
                payload, info = self._call("fit", {
                    "finding_id": finding["finding_id"], "kind": finding.get("kind", ""),
                    "attribution": finding.get("attribution", "authors_data"),
                    "sentence": finding["sentence"], "span_text": span.get("text", ""),
                    "groups": ", ".join(routing["groups"]),
                    "nodes": json.dumps({"nodes": grounding.get("node_drafts") or [],
                                         "node_definitions": grounding.get("node_definitions") or []},
                                        ensure_ascii=False, indent=1),
                    "terms": json.dumps([{k: t.get(k) for k in ("id", "label", "definition")}
                                         for t in grounding.get("selected_terms") or []]
                                        + [{"id": v["value"], "label": v["label"], "for": v["target"]}
                                           for v in grounding.get("slot_values") or []],
                                        ensure_ascii=False, indent=1),
                    "digest": self.digest(routing["groups"])}, finding["finding_id"])
                calls.append(info)
                draft["fit"] = payload
            fragment = build_fragment(self.schema, state, finding, payload, routing, grounding,
                                      created=now())
        except Exception as exc:  # a failed call is recorded, never silently skipped
            return review_state.new_envelope(state, finding, context, error=str(exc),
                                             draft=draft or None, calls=calls, previous=previous)
        envelope = review_state.new_envelope(state, finding, context, fragment=fragment, draft=draft,
                                             calls=calls, previous=previous)
        envelope["residue"] = fragment["residue"]
        review_state.record_result(envelope, "grounding", grounding)
        structure = check_fragment(self.schema, fragment, grounding, source_records(state))
        if self.full_validation:
            from apps.interstitial.engine import warp_validate
            structure = warp_validate.validate_fragment(self.schema, state, finding, fragment, grounding,
                                                        model=self.profile.get("model"), structure=structure)
        review_state.record_result(envelope, "validation", structure)
        return envelope


# --- building the fragment ---------------------------------------------------------------

def strip(schema: warp_adapter.WarpSchema, obj: Any, class_name: str, path: str,
          removed: list[dict[str, str]]) -> Any:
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
            removed.append({"path": here, "reason": f"{class_name}.{key} is {view.role.replace('_', '-')}"})
            continue
        if view.kind == "reference":
            # A reference holds a handle. A model sometimes writes the whole
            # record instead; keep its handle when it has one, drop it if not,
            # and never let an object reach a slot WARP's scripts read as an id.
            items, kept_items = (value if isinstance(value, list) else [value]), []
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("id") or item.get("handle"), str):
                    kept_items.append(item.get("id") or item.get("handle"))
                    removed.append({"path": here, "reason": "an inline record where a reference belongs; "
                                                            "kept its handle"})
                elif isinstance(item, str):
                    kept_items.append(item)
                else:
                    removed.append({"path": here, "reason": "a reference must be a handle"})
            if not kept_items:
                continue
            value = kept_items if view.multivalued else kept_items[0]
        if view.kind == "class":
            if isinstance(value, list):
                value = [strip(schema, item, view.range, f"{here}[{i}]", removed) for i, item in enumerate(value)]
            else:
                value = strip(schema, value, view.range, here, removed)
        kept[key] = value
    return kept


def _section(schema: warp_adapter.WarpSchema, section: str | None) -> str | None:
    return section if section in schema.enum_values("DocumentSectionEnum") else None


def _named_in(text: str, *sources: str) -> bool:
    wanted = normalize(text or "")
    return bool(wanted) and any(wanted in normalize(source or "") for source in sources)


def build_fragment(schema: warp_adapter.WarpSchema, state: dict[str, Any], finding: dict[str, Any],
                   payload: dict[str, Any], routing: dict[str, Any], grounding: dict[str, Any],
                   created: str) -> dict[str, Any]:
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
        "node_definitions": copy.deepcopy(grounding.get("node_definitions") or [])}
    node_ids = {n["id"] for n in records["nodes"]}
    for i, node in enumerate(payload.get("nodes") or []):
        handle = str(node.get("id") or node.get("handle") or "")
        if not re.fullmatch(r"(node|site):h[0-9A-Za-z_-]+", handle) or handle in node_ids:
            refused.append({"record": node, "reason": "a new node needs a fresh node:hN (or site:hN) handle"})
            continue
        clean = {k: node[k] for k in ("name", "entity_term", "entity_type", "measured_attribute",
                                      "state_or_change_qualifier", "life_stage", "life_stage_term")
                 if node.get(k) not in (None, "")}
        records["nodes"].append({"id": handle, **strip(schema, clean, "CausalNode", f"nodes[{handle}]", removed)})
        node_ids.add(handle)

    # Agents the source names, then the other supporting records.
    agents_ok = set()
    for agent in payload.get("agents") or []:
        handle = str(agent.get("id") or agent.get("handle") or "")
        if not re.fullmatch(r"@agent-[0-9]+", handle) or not _named_in(agent.get("name", ""), sentence, quotation):
            refused.append({"record": agent, "reason": "an agent must be named in the sentence or quotation"})
            continue
        records.setdefault("agents", []).append({"id": handle, "type": "EcoAgent", "name": agent["name"],
                                                 **({"agent_kind": agent["agent_kind"]} if agent.get("agent_kind")
                                                    in schema.enum_values("AgentKindEnum") else {})})
        agents_ok.add(handle)
    criteria_ok = set()
    for key, class_name in EXTRA_LISTS.items():
        if key == "agents":
            continue
        for n, item in enumerate(payload.get(key) or [], 1):
            clean = strip(schema, item, class_name, f"{key}[{n - 1}]", removed)
            keyed = schema.slot(class_name, "node")
            if keyed is not None and keyed.identifier:
                # Sites and strategies are identified by their node.
                if clean.get("node") not in node_ids:
                    refused.append({"record": item, "reason": f"a {class_name} needs its node in nodes"})
                    continue
                handle = clean["node"]
            else:
                handle = str(item.get("id") or item.get("handle") or "")
                if not re.fullmatch(r"@[a-z]+[0-9]+", handle):
                    handle = f"@{key[0]}{n}"
                clean["id"] = handle
                if schema.slot(class_name, "type") is not None:
                    clean["type"] = class_name
            if key == "criteria_sets":
                missing = [f for f in ("version", "operationalizes", "issued_by") if not clean.get(f)]
                if missing or clean.get("issued_by") not in agents_ok:
                    refused.append({"record": item, "reason": "a criteria set needs a named, versioned "
                                    "definition and an issuer the source names; not manufactured "
                                    f"(missing: {', '.join(missing) or 'a named issuer'})"})
                    continue
                criteria_ok.add(handle)
            if key == "study_results":
                clean["reportedIn"] = [SOURCE]
            records.setdefault(key, []).append(clean)

    # Statements.
    groups = {g.name: g for g in schema.groups}
    statements = payload.get("statements") or []
    authors = (["@cited-1"] if finding.get("attribution") == "cited" else
               [a["id"] for a in source["authors"]])
    if not authors:
        notes.append("No source authors are known, so no author contribution was recorded.")
    handles: dict[str, str] = {}
    for n, entry in enumerate(statements, 1):
        group = groups.get(entry.get("group"))
        handle = f"@s{n}"
        handles[str(entry.get("handle") or handle)] = handle
        if group is None or group.name not in routing.get("groups", []):
            refused.append({"record": entry, "reason": f"group {entry.get('group')!r} was not routed"})
            continue
        record = strip(schema, entry.get("record") or {}, group.statement_class, handle, removed)
        if group.name != "criteria":
            for slot in JUDGEMENT_SLOTS:
                if slot in record:
                    removed.append({"path": f"{handle}.{slot}",
                                    "reason": "assessment-level judgement on a source statement"})
                    record.pop(slot)
        for slot in ("strength",):
            if slot in (entry.get("record") or {}):
                preserved.setdefault(handle, {})["certainty_grade"] = entry["record"][slot]
        lines = []
        for k, line in enumerate(record.get("hasEvidenceLines") or [], 1):
            if not line.get("directionOfEvidenceProvided"):
                removed.append({"path": f"{handle}.hasEvidenceLines[{k - 1}]",
                                "reason": "no stated direction: dropped, not filled with neutral"})
                continue
            line = dict(line)
            line.setdefault("evidence_type", "not_stated")
            line.update(id=f"{handle}-el{k}", type="EcoEvidenceLine",
                        contributions=[{"id": f"{handle}-el{k}-assessment", "type": "EcoContribution",
                                        "role": "evidence_assessor", "contributor": ANNOTATOR,
                                        "date": created[:10]}])
            lines.append(line)
        if lines:
            record["hasEvidenceLines"] = lines
        else:
            record.pop("hasEvidenceLines", None)
        record.update(id=handle, type=group.statement_class)
        if len(statements) == 1 or not record.get("statementText"):
            record["statementText"] = sentence
        record["original_text"] = quotation
        record["source_spans"] = [{"text": quotation, **({"section": _section(schema, span.get("section"))}
                                                        if _section(schema, span.get("section")) else {})}]
        record["reportedIn"] = [SOURCE]
        if source["publication_year"]:
            record["dateAuthored"] = source["publication_year"]
        record["contributions"] = [{"id": f"{handle}-author-{i}", "type": "EcoContribution", "role": "author",
                                    "contributor": agent} for i, agent in enumerate(authors, 1)]
        record["recordMetadata"] = {"dateRecordCreated": created, "contributions": [
            {"id": f"{handle}-annotation", "type": "EcoContribution", "role": "annotator",
             "contributor": ANNOTATOR, "date": created[:10]}]}
        if group.name == "criteria":
            set_handle = (record.get("predicate_qualifiers") or {}).get("criteria_set")
            if set_handle not in criteria_ok:
                refused.append({"record": entry, "reason": "a criteria statement needs a named, versioned "
                                "criteria set; none was established, so none was made up"})
                continue
            if not record.get("direction"):
                refused.append({"record": entry, "reason": "a criteria statement's verdict (direction) "
                                "was not stated"})
                continue
        records.setdefault(group.statements_slot, []).append(record)

    # Links to statements (and through them to derived propositions).
    present = {r["id"] for g in groups.values() for r in records.get(g.statements_slot, [])}
    links = []
    for group in groups.values():
        for record in records.get(group.statements_slot, []):
            for slot in ("justified_by", "explained_by", "outcome_reported"):
                if slot not in record:
                    continue
                kept = []
                for value in record[slot] if isinstance(record[slot], list) else [record[slot]]:
                    target = handles.get(value, value)
                    if target in present or re.fullmatch(r"f[0-9]+/@s[0-9]+", str(target)):
                        kept.append(target)
                        links.append({"from": record["id"], "slot": slot, "to": target})
                    else:
                        removed.append({"path": f"{record['id']}.{slot}",
                                        "reason": f"{value!r} is not a statement handle"})
                if kept:
                    record[slot] = kept
                else:
                    record.pop(slot)
    if finding.get("attribution") == "cited":
        records.setdefault("documents", []).append(
            {"id": "@cited-source", "type": "EcoDocument",
             "title": finding.get("cited_source") or "work cited by the source"})
    return {"format": FRAGMENT_FORMAT, "fit_version": FIT_VERSION, "finding_id": finding_id,
            "routing": routing, "fit": payload.get("fit", "none"), "records": records, "links": links,
            "residue": list(payload.get("residue") or []), "notes": notes, "removed": removed,
            "refused": refused, "preserved": preserved,
            "cited": ({"handle": "@cited-1", "source": finding.get("cited_source")}
                      if finding.get("attribution") == "cited" else None)}


# --- checking it ---------------------------------------------------------------------

def as_statement_set(fragment: dict[str, Any], source: dict[str, Any] | None = None,
                     annotator: dict[str, Any] | None = None) -> dict[str, Any]:
    """The fragment as a StatementSet, with the context its handles point at."""
    data = {"id": f"fragment:{fragment['finding_id']}", **copy.deepcopy(fragment["records"])}
    if source:
        data.setdefault("documents", []).insert(0, copy.deepcopy(source["document"]))
        data.setdefault("agents", [])
        data["agents"] = copy.deepcopy(source["authors"]) + data["agents"]
    if annotator:
        data.setdefault("agents", []).append(copy.deepcopy(annotator))
    if fragment.get("cited"):
        data.setdefault("agents", []).append({"id": "@cited-1", "type": "EcoAgent",
                                              "name": fragment["cited"]["source"] or "cited authors",
                                              "agent_kind": "researcher"})
    return {k: v for k, v in data.items() if v not in ([], None)}


def check_fragment(schema: warp_adapter.WarpSchema, fragment: dict[str, Any], grounding: dict[str, Any],
                   source: dict[str, Any]) -> dict[str, Any]:
    """Structure, LinkML and identifier checks of one fragment, with its context."""
    data = as_statement_set(fragment, source, annotator_agent({}))
    linkml_valid, messages = schema.validate(data)
    unknown = [p.as_dict() for p in schema.unknown_fields(data)]
    identifiers = [p.as_dict() for p in warp_grounding.check_identifiers(data, schema, grounding)]
    open_items = []
    routing = fragment.get("routing") or {}
    if routing.get("status") != "routed":
        open_items.append(f"routing {routing.get('status')}: {routing.get('reason', '')}".strip())
    if not any(data.get(g.statements_slot) for g in schema.groups):
        open_items.append("no statement was produced")
    open_items += [f"refused: {r['reason']}" for r in fragment.get("refused") or []]
    open_items += [f"terminology: {u['label']} ({u['target']})" for u in grounding.get("unresolved") or []]
    defined = {d["node"] for d in data.get("node_definitions") or []} |         {d["node"] for key in ("site_definitions", "strategy_definitions") for d in data.get(key) or []}
    open_items += [f"terminology: {n['id']} ({n.get('name')}) has no node definition, only the source's wording"
                   for n in data.get("nodes") or [] if n["id"] not in defined]
    if any(line for g in schema.groups for s in data.get(g.statements_slot, [])
           for line in s.get("hasEvidenceLines") or []):
        open_items.append("evidence line direction was judged by the model; confirm it against the source")
    valid = linkml_valid is True and not unknown and not identifiers
    return {"version": FIT_VERSION, "valid": None if linkml_valid is None else valid,
            "linkml_valid": linkml_valid, "linkml_messages": messages, "unknown_fields": unknown,
            "identifier_problems": identifiers, "open_items": open_items,
            "removed": fragment.get("removed") or []}
