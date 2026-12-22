"""The WARP annotation pipeline, shared by the web app and the command line.

    reviewed finding -> ground -> route + fit -> validate (fragment, in context)
        -> render -> envelope            (one finding; model calls)
    envelopes -> assemble -> derive -> validate -> render    (whole paper; no model)

Everything that needs a model is in `annotate_finding`; everything after a
manual correction or an acceptance (`correct`, `review`, `revalidate`,
`assemble`) is code only, so it never costs a call and never re-extracts.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Iterable

from apps.interstitial.engine import (
    review_state,
    warp_fit,
    warp_grounding,
    warp_prompts,
)
from apps.warp.core import (
    gap_text,
    warp_adapter,
    warp_assemble,
    warp_fragment,
    warp_snapshot,
    warp_validate,
)

PIPELINE_VERSION = "warp-pipeline/1"


class WarpPipeline:
    def __init__(self, snapshot: warp_snapshot.Snapshot | None = None,
                 prompts: warp_prompts.WarpPrompts | None = None,
                 judge_prompts: warp_prompts.WarpPrompts | None = None) -> None:
        self.snapshot = snapshot or warp_snapshot.load()
        self.schema = warp_adapter.open_schema(self.snapshot)
        self.prompts = prompts or warp_prompts.load()
        self._judge_prompts = judge_prompts

    @property
    def judge_prompts(self) -> warp_prompts.WarpPrompts:
        """The judging prompts (warp_judge_prompts.md), read on first use.

        Kept apart from `self.prompts` and out of `provenance()` on purpose: a
        judgement is about the work, not an input to it, so rewriting a judging
        prompt must not make a single annotation stale. Loaded lazily so a
        pipeline built for a step that never judges does not read the file.
        """
        if self._judge_prompts is None:
            from apps.interstitial.engine import warp_judge
            self._judge_prompts = warp_judge.load_prompts()
        return self._judge_prompts

    # --- what the paper is checked against -------------------------------------------

    def provenance(self) -> dict[str, Any]:
        return {**self.snapshot.provenance(), "prompt_version": self.prompts.version,
                "pipeline": PIPELINE_VERSION}

    def context(self, state: dict[str, Any], profile: dict[str, Any] | None) -> review_state.AnnotationContext:
        fitter = warp_fit.WarpFitter(self.schema, None, profile or {}, self.prompts)
        return fitter.context({f["finding_id"]: {"groups": groups} for f in state.get("findings", [])
                               if (groups := self.finding_groups(state, f))})

    @staticmethod
    def finding_groups(state: dict[str, Any], finding: dict[str, Any]) -> list[str] | None:
        group = state.get("predicate_group") or (state.get("extraction") or {}).get("predicate_group")
        if group:
            return [group]
        # Preserve historical fits for papers extracted before group selection existed.
        return (state.get("choices") or {}).get(finding["finding_id"]) or None

    # --- one finding (model calls) ----------------------------------------------------

    def annotate_finding(self, directory: Path, state: dict[str, Any], finding: dict[str, Any],
                         profile: dict[str, Any], caller: Any, *, gateway: Any = None,
                         progress: Callable[[str], None] = lambda _: None,
                         extra_search: Any = None) -> dict[str, Any]:
        previous = finding.get("annotation") if isinstance(finding.get("annotation"), dict) else None
        groups = self.finding_groups(state, finding)
        fitter = warp_fit.WarpFitter(self.schema, caller, profile, self.prompts, progress)
        try:
            grounder = warp_grounding.WarpGrounder(directory, caller, profile, self.schema, gateway=gateway,
                                                   prompts=self.prompts, progress=progress,
                                                   extra_search=extra_search)
            grounding = grounder.ground(finding)
        except Exception as exc:
            return review_state.new_envelope(state, finding, fitter.context(
                {finding["finding_id"]: {"groups": groups}} if groups else {}),
                error=f"grounding failed: {exc}", previous=previous)
        envelope = fitter.annotate(state, finding, grounding, previous=previous, groups=groups)
        if not envelope.get("error"):
            self.revalidate(state, finding, envelope)  # every layer, then WARP's readback
        return envelope

    # --- after the model (no calls) -----------------------------------------------------

    def revalidate(self, state: dict[str, Any], finding: dict[str, Any], envelope: dict[str, Any]) -> dict[str, Any]:
        """Validation and rendering of the envelope's current fragment."""
        grounding = {k: v for k, v in (envelope.get("grounding") or {}).items() if k != "fragment_hash"}
        fragment = envelope["fragment"]
        model = (envelope.get("model") or {}).get("model")
        structure = warp_fragment.check_fragment(self.schema, fragment, grounding, warp_fragment.source_records(state))
        try:
            built = warp_assemble.build(self.schema, state, {finding["finding_id"]: fragment}, model=model)
        except Exception:  # validate_fragment reports the failure
            built = None
        result = warp_validate.validate_fragment(self.schema, state, finding, fragment, grounding, model=model,
                                                 structure=structure, built=built)
        review_state.record_result(envelope, "validation", result)
        if grounding:
            review_state.record_result(envelope, "grounding", grounding)
        self.render_envelope(state, finding, envelope, built)
        return envelope

    def render_envelope(self, state: dict[str, Any], finding: dict[str, Any], envelope: dict[str, Any],
                        built: dict[str, Any] | None = None) -> None:
        """WARP's readback of this finding's statements (assembled alone), and metrics."""
        fragment = envelope["fragment"]
        grounding = envelope.get("grounding") or {}
        try:
            if built is None:
                raise RuntimeError("the annotation could not be assembled for rendering")
            rendered = warp_validate.render(self.schema, built["statement_set"],
                                            {finding["finding_id"]: grounding})
            handles = {final: handle for handle, final in _handle_map(finding["finding_id"], built).items()}
            statements = {handles.get(sid, sid): text for sid, text in rendered["statements"].items()}
            result = {"rule": rendered["rule"], "statements": statements,
                      "propositions": rendered["propositions"], "terms": rendered["terms"],
                      "config_problems": rendered["config_problems"]}
        except Exception as exc:
            result = {"rule": self.snapshot.manifest.get("renderer_rule"), "error": str(exc), "statements": {}}
        review_state.record_result(envelope, "rendering", result)
        valid = (envelope.get("validation") or {}).get("valid")
        envelope["metrics"] = warp_validate.fit_metrics(
            self.schema, fragment, valid=valid, grounding=grounding,
            versions={"prompt": self.prompts.version, "grounding": warp_grounding.GROUNDING_VERSION,
                      "fit": warp_fragment.FIT_VERSION})

    def correct(self, state: dict[str, Any], finding: dict[str, Any], *, by: str,
                corrections: Iterable[dict[str, Any]] = (), records: dict[str, Any] | None = None,
                note: str = "", chosen_terms: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        """A reviewer's correction: practical edits by statement handle and slot
        path or by node and template variable, or a whole replacement of the
        fragment's records (the structured editor). Stripped of anything the
        reviewer may not write, then revalidated; the raw drafts and every
        earlier version stay. `chosen_terms` adds terms the person chose from a
        lookup to the grounding, so the identifier check accepts them."""
        envelope = finding["annotation"]
        fragment = copy.deepcopy(envelope["fragment"])
        removed: list[dict[str, str]] = []
        if records is not None:
            selected = state.get("predicate_group") or (state.get("extraction") or {}).get("predicate_group")
            if selected and isinstance(records, dict):
                for group in self.schema.groups:
                    if group.name != selected and records.get(group.statements_slot):
                        raise ValueError(f"This paper's predicate group is fixed to {selected}; "
                                         "upload the PDF again to use another group.")
            fragment["records"] = _clean_records(self.schema, records, envelope["fragment"]["records"], removed)
        for correction in corrections:
            if "node" in correction and "definition" in correction:
                _set_definition(self.schema, fragment, correction)
            elif "node" in correction:
                _set_filler(self.schema, fragment, envelope.get("grounding") or {}, correction)
            else:
                _apply(self.schema, fragment, correction, removed)
        chosen = [dict(term) for term in chosen_terms or () if term.get("id")]
        if chosen:
            grounding = envelope.get("grounding") or {}
            known = {t.get("id") for t in grounding.get("selected_terms") or []}
            grounding["selected_terms"] = [*(grounding.get("selected_terms") or []),
                                           *(t for t in chosen if t["id"] not in known)]
            envelope["grounding"] = grounding
        fragment.setdefault("manual_removed", []).extend(removed)
        review_state.apply_manual_edit(envelope, fragment, by=by, note=note)
        return self.revalidate(state, finding, envelope)

    def review(self, finding: dict[str, Any], *, by: str, decision: str) -> dict[str, Any]:
        envelope = finding["annotation"]
        if decision == "pending":
            envelope["review"] = None
        else:
            review_state.accept(envelope, by=by, decision=decision)
        return envelope

    # --- the whole paper (no calls) -------------------------------------------------------

    def assemble(self, state: dict[str, Any], *, profile: dict[str, Any] | None = None,
                 accepted_only: bool = False, reviewer: str | None = None,
                 workdir: Path | None = None, kept: dict[str, str] | None = None,
                 exclude: dict[str, str] | None = None,
                 substitute: dict[str, str] | None = None) -> dict[str, Any]:
        """The paper's StatementSet from its fragments, derived, validated and rendered.

        Without `accepted_only` it assembles every valid current fragment, so a
        reviewer sees the paper as it stands; with it, only accepted ones (the
        export). Excluded findings are listed with their freshness. `kept`
        ({placeholder: phrase}): gaps a curator kept as text, which do not
        reach the StatementSet as placeholders (gap_text); `exclude`
        ({finding_id: reason}): findings the host leaves out (unresolved term
        gaps); `substitute` ({value: value}): terms written in place of others
        (replacements of retired terms), accepted by the identifier check."""
        context = self.context(state, profile)
        leave_out = exclude or {}
        fragments, accepted, findings, groundings, skipped = {}, [], {}, {}, []
        for finding in state.get("findings") or []:
            status = review_state.freshness(state, finding, context)
            usable = status["status"] in (("accepted",) if accepted_only else
                                          ("accepted", "current", "needs_review"))
            envelope = finding.get("annotation") if isinstance(finding.get("annotation"), dict) else None
            if not usable or not envelope or envelope.get("format") != review_state.ANNOTATION_FORMAT or \
                    (envelope.get("validation") or {}).get("valid") is not True:
                if finding.get("review") == "verified" or envelope:
                    skipped.append({"finding_id": finding["finding_id"], "status": status["status"],
                                    "reasons": status["reasons"]})
                continue
            if finding["finding_id"] in leave_out:
                skipped.append({"finding_id": finding["finding_id"], "status": status["status"],
                                "reasons": [leave_out[finding["finding_id"]]]})
                continue
            fragment = envelope["fragment"]
            if kept:
                fragment = {**fragment, "records": gap_text.keep_as_text(fragment["records"], kept)}
            grounding = envelope.get("grounding") or {}
            if substitute:
                fragment = {**fragment, "records": gap_text.substitute(fragment["records"], substitute)}
                grounding = {**grounding, "selected_terms": [
                    *(grounding.get("selected_terms") or []),
                    *({"id": v, "source": "replacement"} for v in sorted(set(substitute.values())))]}
            fragments[finding["finding_id"]] = {**fragment, "fragment_hash": envelope["fragment_hash"]}
            findings[finding["finding_id"]] = finding
            groundings[finding["finding_id"]] = grounding
            if status["status"] == "accepted":
                accepted.append(finding["finding_id"])
        from apps.interstitial.engine import warp_design

        studies = warp_design.verified_studies(state, include_pending=not accepted_only)
        record: dict[str, Any] = {"format": warp_assemble.ASSEMBLY_FORMAT, "accepted_only": accepted_only,
                                  "skipped": skipped, "dependency": self.provenance(), "created": review_state.now()}
        if not fragments and not studies:
            return {**record, "statement_set": None, "validation": None, "rendering": None,
                    "error": "no annotation or verified study is ready to assemble"}
        models = sorted({((f.get("annotation") or {}).get("model") or {}).get("model", "")
                         for f in findings.values()} - {""})
        try:
            built = warp_assemble.build(self.schema, state, fragments, model=models[0] if len(models) == 1 else
                                        ("+".join(models) or None), accepted=accepted, reviewer=reviewer,
                                        workdir=workdir, studies=studies)
        except Exception as exc:
            return {**record, "statement_set": None, "validation": None, "rendering": None, "error": str(exc)}
        if studies:
            study_terms = [
                {"id": curie, "source": "iso3166-2"}
                for s in studies
                for curie in (s.get("place") or [])
                if isinstance(curie, str) and curie.startswith("ISO3166-2:")
            ]
            if study_terms:
                groundings["_studies"] = {"selected_terms": study_terms}
        validation = warp_validate.validate(self.schema, built["statement_set"],
                                            statement_findings=built["statement_findings"],
                                            findings=findings, groundings=groundings)
        try:
            rendering = warp_validate.render(self.schema, built["statement_set"], groundings)
        except Exception as exc:
            rendering = {"error": str(exc)}
        return {**record, **{k: v for k, v in built.items()}, "validation": validation, "rendering": rendering,
                "error": None}


def _handle_map(finding_id: str, built: dict[str, Any]) -> dict[str, str]:
    """handle (@s1) -> final statement id, for one finding assembled alone."""
    out = {}
    for statement_id, owner in built["statement_findings"].items():
        if owner == finding_id:
            out["@" + statement_id.rsplit(f"{finding_id}-", 1)[-1]] = statement_id
    return out


def _clean_records(schema: warp_adapter.WarpSchema, records: dict[str, Any], original: dict[str, Any],
                   removed: list[dict[str, str]]) -> dict[str, Any]:
    """A reviewer's replacement records: authorable slots plus the code-written
    provenance the original had (which a reviewer cannot change here)."""
    if not isinstance(records, dict):
        raise ValueError("records must be an object of StatementSet lists")
    groups = {g.statements_slot: g for g in schema.groups}
    collections = {c.name for c in schema.collections}
    clean: dict[str, Any] = {}
    for key, items in records.items():
        if key not in original and key not in groups and key not in collections:
            removed.append({"path": key, "reason": "not a fragment list"})
            continue
        if not isinstance(items, list):
            raise ValueError(f"{key} must be a list")
        if key in groups:
            kept = []
            before = {s["id"]: s for s in original.get(key) or []}
            for statement in items:
                handle = statement.get("id")
                if handle not in before:
                    removed.append({"path": f"{key}[{handle}]", "reason": "a new statement needs a refit"})
                    continue
                edited = warp_fragment.strip(schema, statement, groups[key].statement_class, handle, removed)
                for slot in ("id", "type", "original_text", "source_spans", "reportedIn", "dateAuthored",
                             "contributions", "recordMetadata", "statementText"):
                    if slot in before[handle]:
                        edited[slot] = before[handle][slot]
                for line in edited.get("hasEvidenceLines") or []:
                    line.setdefault("type", "EcoEvidenceLine")
                kept.append(edited)
            clean[key] = kept
        else:
            clean[key] = copy.deepcopy(items)
    return clean


def _apply(schema: warp_adapter.WarpSchema, fragment: dict[str, Any], correction: dict[str, Any],
           removed: list[dict[str, str]]) -> None:
    """{"statement": "@s1", "path": "scope", "value": "contingent"} (value None removes)."""
    handle, path = correction.get("statement"), str(correction.get("path") or "")
    target = None
    for group in schema.groups:
        for statement in fragment["records"].get(group.statements_slot) or []:
            if statement["id"] == handle:
                target, class_name = statement, group.statement_class
    if target is None:
        raise ValueError(f"no statement {handle!r} in this annotation")
    parts = path.split(".")
    view = schema.slot(class_name, parts[0])
    if view is None or not view.authorable:
        raise ValueError(f"{class_name}.{parts[0]} cannot be corrected here "
                         f"({'unknown slot' if view is None else view.role.replace('_', '-')})")
    holder = target
    for part in parts[:-1]:
        holder = holder.setdefault(part, {})
        if not isinstance(holder, dict):
            raise ValueError(f"{path} is not a path to a value")
    if correction.get("value") is None:
        holder.pop(parts[-1], None)
    else:
        holder[parts[-1]] = correction["value"]


def _set_filler(schema: warp_adapter.WarpSchema, fragment: dict[str, Any], grounding: dict[str, Any],
                correction: dict[str, Any]) -> None:
    """{"node": "node:h1", "var": "taxon", "value": ..., "label": ...}: one
    variable of a node's definition. A node with no definition yet gets one
    only when every other variable has a value (a term or a gap) in its
    grounding; otherwise the request is refused, so a whole node is never
    replaced to fill one part of it."""
    handle, var = correction.get("node"), correction.get("var")
    value, label = correction.get("value"), correction.get("label") or ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a template variable needs a value")
    records = fragment["records"]
    if handle not in {n.get("id") for n in records.get("nodes") or []}:
        raise ValueError(f"no node {handle!r} in this annotation")
    definitions = records.setdefault("node_definitions", [])
    definition = next((d for d in definitions if d.get("node") == handle), None)
    planned: dict[str, Any] = next((n for n in grounding.get("nodes") or [] if n.get("handle") == handle), {})
    template = (definition or {}).get("template") or planned.get("template")
    if not template or template not in schema.templates:
        raise ValueError(f"{handle} has no node template")
    names = [v["name"] for v in schema.templates[template].get("vars") or []]
    if var not in names:
        raise ValueError(f"{template} has no variable {var!r}")
    if definition is None:
        known = {f["var"]: {"var": f["var"], "label": f.get("label") or "",
                            "value": f.get("value") or ("TODO:gap-" + f["gap"] if f.get("gap") else None)}
                 for f in planned.get("fillers") or []}
        known[var] = {"var": var, "value": value, "label": label}
        missing = [n for n in names if not (known.get(n) or {}).get("value")]
        if missing:
            raise ValueError(f"{handle}'s other parts ({', '.join(missing)}) are not grounded or "
                             "flagged yet, so it has no definition to change")
        definitions.append({"node": handle, "template": template,
                            "fillers": [known[n] for n in names]})
        return
    fillers = definition.setdefault("fillers", [])
    for filler in fillers:
        if filler.get("var") == var:
            filler.update(value=value, label=label or filler.get("label", ""))
            return
    fillers.append({"var": var, "value": value, "label": label})


def _set_definition(schema: warp_adapter.WarpSchema, fragment: dict[str, Any],
                    correction: dict[str, Any]) -> None:
    """{"node": "node:h1", "definition": {template, fillers} or None}: a
    curator's decomposition of a node (or its undoing). Every variable of the
    template must be filled."""
    handle, definition = correction.get("node"), correction.get("definition")
    records = fragment["records"]
    if handle not in {n.get("id") for n in records.get("nodes") or []}:
        raise ValueError(f"no node {handle!r} in this annotation")
    kept = [d for d in records.get("node_definitions") or [] if d.get("node") != handle]
    if definition is not None:
        template = definition.get("template")
        if template not in schema.templates:
            raise ValueError(f"no node template {template!r}")
        names = [v["name"] for v in schema.templates[template].get("vars") or []]
        fillers = {f.get("var"): f for f in definition.get("fillers") or []}
        missing = [n for n in names if not (fillers.get(n) or {}).get("value")]
        if missing:
            raise ValueError(f"{template} needs {', '.join(missing)}")
        kept.append({"node": handle, "template": template,
                     "fillers": [{"var": n, "value": fillers[n]["value"],
                                  "label": fillers[n].get("label") or ""} for n in names]})
    records["node_definitions"] = kept
