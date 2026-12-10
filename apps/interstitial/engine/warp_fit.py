"""Fit one reviewed finding to WARP with a model (Step 6).

`WarpFitter` routes a finding to a predicate group and asks the model for its
statements; `apps.warp.core.warp_fragment` turns the model's payload into an
annotation fragment (`warp-fragment/1`) and checks it. The fragment format,
its handles and what code fills rather than the model are documented there.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import (
    review_state,
    warp_design,
    warp_grounding,
    warp_prompts,
)
from apps.warp.core import warp_adapter
from apps.warp.core.warp_fragment import (
    FIT_VERSION,
    build_fragment,
    check_fragment,
    now,
    source_records,
)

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
                    "design": warp_design.for_fit(state),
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
            from apps.warp.core import warp_validate
            structure = warp_validate.validate_fragment(self.schema, state, finding, fragment, grounding,
                                                        model=self.profile.get("model"), structure=structure)
        review_state.record_result(envelope, "validation", structure)
        return envelope
