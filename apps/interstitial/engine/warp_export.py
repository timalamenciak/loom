"""The two WARP downloads, shared by the web app and the command line (Step 10).

1. **StatementSet** (`<paper>.warp.statements.yaml`): a real WARP
   StatementSet, nothing else in it, built from **accepted** annotations only,
   assembled, derived with WARP's own scripts and validated exactly as it is
   written out. It is refused (with every reason) if that exact payload does
   not pass: an invalid file is never offered as export-ready. Statements
   that cite something outside the export are excluded with the reason. Every
   statement keeps its author, annotator and reviewer contributions.

2. **Review bundle** (`<paper>.warp.review.yaml`, format
   `interstitial-warp-review/2`): everything needed to explain each export
   decision: per finding the reviewed and generated sentences, the immutable
   quotation, sentence review, the annotation envelope (drafts, manual edits,
   acceptance, grounding, fit and residue, validation, rendering, metrics,
   calls), its freshness, and whether and why it is in the StatementSet; the
   source record including the fields WARP has no slot for; the dependency;
   and the export assembly itself. Available even when nothing is accepted.

Neither is labelled as the other: the bundle is not a StatementSet and the
StatementSet carries no envelope.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from apps.interstitial.engine import review_state
from apps.warp.core import warp_fragment

# /2 adds each sentence's judgement and the judging runs (warp_judge.py).
# Additive, but bumped rather than smuggled in: in a /1 bundle a missing
# judgement means the bundle predates judging, and in a /2 bundle it means
# nothing judged that sentence. A reader could not otherwise tell.
BUNDLE_FORMAT = "interstitial-warp-review/2"
BUNDLE_FORMATS = ("interstitial-warp-review/1", BUNDLE_FORMAT)
STATEMENTS_SUFFIX = ".warp.statements.yaml"
BUNDLE_SUFFIX = ".warp.review.yaml"


class ExportError(RuntimeError):
    def __init__(self, message: str, reasons: list[str] | None = None) -> None:
        self.reasons = list(reasons or [])
        super().__init__(message + ("\n" + "\n".join("  - " + r for r in self.reasons) if self.reasons else ""))


def dump(data: Any) -> bytes:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf-8")


def statement_export(pipeline: Any, state: dict[str, Any], *, profile: dict[str, Any] | None = None,
                     reviewer: str | None = None, workdir: Path | None = None,
                     terms: dict[str, Any] | None = None) -> tuple[bytes, dict[str, Any]]:
    """(the StatementSet's bytes, the assembly record). Raises ExportError.
    `terms`: what the host says about terms (Loom: apps.ecoskos.export):
    `kept`, `exclude` and `substitute` for WarpPipeline.assemble, and a
    comment `header` written before the records."""
    terms = terms or {}
    assembly = pipeline.assemble(state, profile=profile, accepted_only=True, reviewer=reviewer, workdir=workdir,
                                 kept=terms.get("kept"), exclude=terms.get("exclude"),
                                 substitute=terms.get("substitute"))
    if assembly.get("statement_set") is None:
        excluded_gaps = [
            s for s in assembly.get("skipped") or []
            if s.get("status") == "accepted" and "unresolved term gaps" in (s.get("reasons") or [])
        ]
        if excluded_gaps:
            msg = (
                f"Nothing to export: {len(excluded_gaps)} accepted annotation(s) were excluded "
                "due to unresolved term gaps. Resolve them in Stage 5 or download with "
                "unresolved gaps included (?unresolved=1)."
            )
        else:
            msg = "Nothing to export: no annotation is accepted, current and valid."
        raise ExportError(msg,
                          [f"{s['finding_id']}: {s['status']}" + (
                              f" ({'; '.join(s['reasons'])})" if s.get("reasons") else ""
                          ) for s in assembly.get("skipped") or []]
                          or [assembly.get("error") or "no annotations"])
    validation = assembly["validation"]
    if validation["valid"] is not True:
        reasons = [f"{layer['check']}: {m['message']}" for layer in validation["layers"]
                   for m in layer["messages"] if m["severity"] == "error"]
        reasons += [f"{check} did not run" for check in validation.get("not_run") or []]
        raise ExportError("The StatementSet did not pass validation, so it is not offered.", reasons)
    data = (terms.get("header") or b"") + dump(assembly["statement_set"])
    # Validate exactly what will be written: the bytes, read back.
    reread = yaml.safe_load(data)
    if reread != assembly["statement_set"]:
        raise ExportError("The written StatementSet does not read back as the validated one.")
    return data, assembly


def review_bundle(pipeline: Any, state: dict[str, Any], *, profile: dict[str, Any] | None = None,
                  reviewer: str | None = None, workdir: Path | None = None,
                  export: dict[str, Any] | None = None, export_error: str | None = None) -> dict[str, Any]:
    """Everything that explains the export, as a versioned bundle."""
    if export is None and export_error is None:
        try:
            _, export = statement_export(pipeline, state, profile=profile, reviewer=reviewer, workdir=workdir)
        except ExportError as exc:
            export_error = str(exc)
            export = None
    context = pipeline.context(state, profile)
    in_export = set((export or {}).get("included") or [])
    excluded = {e["finding_id"]: e["reason"] for e in (export or {}).get("excluded") or []}
    findings = []
    for finding in state.get("findings") or []:
        freshness = review_state.freshness(state, finding, context)
        if finding["finding_id"] in excluded:
            decision = f"excluded: {excluded[finding['finding_id']]}"
        elif finding["finding_id"] in in_export:
            decision = "in the StatementSet"
        elif export_error:
            decision = "not exported: the StatementSet was refused"
        else:
            decision = f"not exported: {freshness['status']}" + (
                f" ({'; '.join(freshness['reasons'])})" if freshness["reasons"] else "")
        findings.append({
            "finding_id": finding["finding_id"], "sentence": finding.get("sentence"),
            "original_sentence": finding.get("original_sentence"), "source_span": finding.get("source_span"),
            "kind": finding.get("kind"), "topics": finding.get("topics"), "attribution": finding.get("attribution"),
            "cited_source": finding.get("cited_source"), "extraction_checks": finding.get("checks"),
            "sentence_review": finding.get("review"), "revision": finding.get("revision"),
            "freshness": freshness, "export_decision": decision,
            # A second model's verdict on the sentence (warp_judge.py). The
            # verdict on the annotation travels inside the annotation envelope.
            # Neither decided anything; both explain what a reader is looking
            # at, which is what this bundle is for.
            "judgement": copy.deepcopy(finding.get("judgement")),
            "annotation": copy.deepcopy(finding.get("annotation"))})
    source = warp_fragment.source_records(state)
    return {"format": BUNDLE_FORMAT, "exported_at": review_state.now(), "paper": {
                "id": state.get("id"), "filename": state.get("filename"), "citation": state.get("citation")},
            "dependency": pipeline.provenance(), "snapshot_manifest_sha256": pipeline.snapshot.manifest.get("files_sha256"),
            "source_document": {"record": (state.get("source_document") or {}).get("record"),
                                "provenance": (state.get("source_document") or {}).get("provenance"),
                                "warnings": (state.get("source_document") or {}).get("warnings"),
                                "fields_without_a_warp_slot": source["unmapped"]},
            "extraction": state.get("extraction"), "design": copy.deepcopy(state.get("design")),
            "choices": state.get("choices") or {},
            "judgement_runs": {"extraction": state.get("extraction_judgement"),
                               "annotation": state.get("annotation_judgement")},
            "findings": findings,
            "statement_set_export": ({"included": export["included"], "excluded": export["excluded"],
                                      "removed_links": export["removed_links"], "ungrouped": export["ungrouped"],
                                      "identity_rule": export["identity_rule"], "identities": export["identities"],
                                      "derivation": export["derivation"], "validation": export["validation"],
                                      "statement_set": export["statement_set"]} if export else None),
            "statement_set_refused": export_error}


def filenames(state: dict[str, Any]) -> tuple[str, str]:
    stem = Path(state.get("filename") or "article.pdf").stem
    return stem + STATEMENTS_SUFFIX, stem + BUNDLE_SUFFIX
