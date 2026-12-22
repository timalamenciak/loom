"""Review state: the storage format, the annotation envelope and freshness.

One paper is one `state.json`, in format `interstitial-review-state/2`: the
paper-level fields (id, filename, version, busy, sections, source_document,
extraction, findings, models, ...) plus `format`, `schema` (which kind of
annotation the paper holds and the dependency it was made against), `assembly` (the
  paper-level StatementSet, kept apart from the per-finding fragments) and
`corpus` (the parallel corpus: the document's identity and canonical text,
the extraction runs, the source passages and the reviewer's passage-level
decisions - see `corpus.py`). Papers saved in the CAMO era without a `format`
are refused (docs/upgrade-to-warp.md).

A finding carries:

| field | meaning |
|---|---|
| `finding_id` | stable within the paper (f1, f2, ...) |
| `sentence` | the reviewed wording, authoritative for annotation |
| `original_sentence` | what the extraction model generated, kept as history |
| `source_span` | the verbatim quotation (`text`, `section`), never edited |
| `revision` | bumped on every sentence edit |
| `revisions` | every edit and review decision, appended, never overwritten |
| `review` | sentence review: pending, verified, ignored |
| `kind`, `checks` | extraction's finding kind and span check |
| `run_id` | the extraction run that generated this sentence |
| `passage_ids` | the source passages it quotes, by character range |
| `alignments` | the semantic alignment envelope: which source characters became which sentence characters, role by role |
| `cnl` | the controlled sentence, its deterministic parse and its typed record |
| `annotation` | the annotation envelope (below) |

The annotation envelope (`interstitial-annotation/1`) is schema-neutral: the
schema-specific part is `fragment`, whatever the annotation kind defines (for
WARP, statement drafts and supporting records under local handles). Around it:
`inputs` and `inputs_hash` (everything the fit depended on), `drafts` (raw
model output, never overwritten), `manual_edits`, `fragment_hash`, and the
results computed from the fragment — `validation`, `grounding`, `residue`,
`rendering` — each recording the `fragment_hash` it was computed from, plus
`calls` (model usage), `dependency` and `review` (annotation acceptance).

Freshness (`interstitial-freshness/1`) is computed here and nowhere else: the
server attaches it to every finding it returns and the browser only reads it.
A changed input (sentence, relevant source metadata, snapshot, prompt or digest
version, model configuration, grounding or template choice, the verified study
design record) makes a fit **stale**: only a new fit can fix it. A manual correction changes the fragment,
not the inputs: it voids validation, rendering, acceptance and assembly, which
are recomputed without a model call. A renderer change only marks the rendering
stale.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

STATE_FORMAT = "interstitial-review-state/2"
ANNOTATION_FORMAT = "interstitial-annotation/1"
FRESHNESS_RULE = "interstitial-freshness/1"

# Source-document fields that reach an annotation (authorship, the document
# record). Study fields the reviewer has not confirmed do not, and lookup logs
# never do: a Crossref retry must not stale every annotation.
SOURCE_FIELDS = ("doi", "title", "authors", "year", "journal", "pmid", "document_id")
# Model settings that change what a fit can say. Labels and timeouts do not.
MODEL_FIELDS = ("backend", "model", "base_url", "effort", "temperature", "structured",
                "thinking", "annotate_max_tokens")

STATUSES = ("none", "failed", "stale", "unvalidated", "invalid", "needs_review", "current",
            "accepted")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


# --- formats ---------------------------------------------------------------------

def annotation_kind(state: dict[str, Any]) -> str:
    """Which annotation the paper holds (schema.kind)."""
    return (state.get("schema") or {}).get("kind", "warp")


def new_state(identifier: str, filename: str, *, schema: dict[str, Any],
              models: dict[str, Any], conversion: str) -> dict[str, Any]:
    """A fresh format-2 paper. `schema` is {kind, dependency (snapshot provenance)}."""
    created = now()
    return upgrade({
        "format": STATE_FORMAT, "id": identifier, "filename": filename,
        "created": created, "updated": created, "version": 0, "busy": True, "error": None,
        "message": "Queued for convert.", "findings": [], "sections": None,
        "schema": copy.deepcopy(schema), "conversion": conversion, "converted_with": None,
        "source_document": None, "models": copy.deepcopy(models)})


def upgrade(state: dict[str, Any]) -> dict[str, Any]:
    """Fill format-2 defaults; idempotent.

    Upgrading never changes a value that is already there, so running it on a
    saved paper twice, or on one saved by a later version of this function,
    gives the same result.
    """
    if not state.get("format"):
        raise ValueError("This paper was saved in the CAMO era, before review states had a "
                         "format; Loom no longer reads it (see docs/upgrade-to-warp.md).")
    if state.get("format") != STATE_FORMAT:
        raise ValueError(f"Unknown review state format {state.get('format')!r}; "
                         f"this tool reads {STATE_FORMAT}.")
    state.setdefault("schema", {"kind": "warp"})
    state.setdefault("assembly", None)
    state.setdefault("history", [])
    # The parallel corpus (corpus.py): the document's identity and canonical
    # text, the extraction runs, the source passages and the reviewer's
    # passage-level decisions. None until the paper is converted, or until
    # `migrate_corpus.py` backfills a paper saved before it existed.
    state.setdefault("corpus", None)
    # The study design record (warp_design.py), None until one is extracted.
    state.setdefault("design", None)
    for finding in state.get("findings") or []:
        finding.setdefault("revision", 0)
        finding.setdefault("review", "pending")
        finding.setdefault("annotation", None)
        finding.setdefault("original_sentence", finding.get("sentence"))
        # Sentence revisions, appended and never overwritten (corpus.log_revision).
        # Empty on a paper saved before the history existed, which is why
        # corpus.revisions reports that as a gap rather than as "no changes".
        finding.setdefault("revisions", [])
        # The semantic alignments of this sentence to its source passages
        # (corpus_align.py): which characters became which, and what was done to
        # them. None until the paper is aligned; its own staleness rule is in
        # corpus_align.staleness, because the only thing it depends on is the
        # sentence and the article text.
        finding.setdefault("alignments", None)
        # The controlled natural language representation (corpus_cnl.py):
        # the third representation, beside the prose and the sentence and
        # never over either. None until one is written for this sentence.
        finding.setdefault("cnl", None)
        if isinstance(finding.get("annotation"), dict) and \
                finding["annotation"].get("format") == ANNOTATION_FORMAT:
            upgrade_envelope(finding["annotation"])
    return state


def upgrade_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    # `judgement` is a second model's assessment of this fit (warp_judge.py).
    # It is stored with record_result, so it carries the fragment hash it was
    # made from and stops applying when a reviewer corrects the fit. The judge
    # model is deliberately not in `annotation_inputs`: changing judges must
    # not make an annotation stale.
    for key, default in (("drafts", []), ("manual_edits", []), ("calls", []), ("residue", []),
                         ("validation", None), ("grounding", None), ("rendering", None),
                         ("judgement", None),
                         ("review", None), ("error", None), ("fragment", None)):
        envelope.setdefault(key, copy.deepcopy(default))
    if "fragment_hash" not in envelope:
        envelope["fragment_hash"] = digest(envelope.get("fragment"))
    return envelope


# --- inputs ------------------------------------------------------------------------

@dataclass
class AnnotationContext:
    """What the current configuration would fit a finding with.

    Built by the pipeline (Step 6/9) from the loaded snapshot and prompts; the
    browser never builds one.
    """
    kind: str = "warp"
    dependency: dict[str, Any] = field(default_factory=dict)    # snapshot commit + files_sha256
    prompt_version: str | None = None
    digest_version: str | None = None
    grounding_version: str | None = None
    fit_version: str | None = None
    renderer_rule: str | None = None
    model: dict[str, Any] | None = None
    choices: dict[str, Any] = field(default_factory=dict)       # per finding: groups, templates


def source_inputs(state: dict[str, Any]) -> dict[str, Any]:
    record = (state.get("source_document") or {}).get("record") or {}
    return {key: record.get(key) for key in SOURCE_FIELDS if record.get(key) not in (None, "", [])}


def model_inputs(profile: dict[str, Any] | None) -> dict[str, Any]:
    return {key: (profile or {}).get(key) for key in MODEL_FIELDS if (profile or {}).get(key) is not None}


def verified_design(state: dict[str, Any]) -> dict[str, Any] | None:
    """The study design a fit may use (warp_design.py): the verified record's
    summary, included facts, and verified structured studies, or None while
    nothing is verified."""
    design = state.get("design")
    if not isinstance(design, dict) or design.get("error"):
        return None
    studies = [
        {
            "study_id": s.get("study_id"),
            "label": s.get("label") or "",
            "summary": s.get("summary") or "",
            "study_design": (s.get("derived") or {}).get("study_design"),
            **{
                k: v.get("value")
                for k, v in (s.get("fields") or {}).items()
                if isinstance(v, dict) and v.get("value") not in (None, "", [])
            },
        }
        for s in design.get("studies") or []
        if s.get("review") == "verified"
    ]
    top_verified = design.get("review") == "verified"
    if not top_verified and not studies:
        return None
    return {
        "summary": (design.get("summary") or "") if top_verified else "",
        "facts": [
            {
                "aspect": fact["aspect"],
                "text": fact["text"],
                "quotation": (fact.get("source_span") or {}).get("text", ""),
            }
            for fact in (design.get("facts") or [] if top_verified else [])
            if fact.get("included")
        ],
        **({"studies": studies} if studies else {}),
    }


def annotation_inputs(state: dict[str, Any], finding: dict[str, Any],
                      context: AnnotationContext) -> dict[str, Any]:
    """Everything a fit of this finding depends on, as one comparable record.

    The study design is an input only once a person has verified it, and the
    key is absent until then, so a paper without one keeps the inputs (and the
    fits) it had."""
    span = finding.get("source_span") or {}
    inputs = {
        "rule": FRESHNESS_RULE,
        "kind": context.kind,
        "finding": {"revision": finding.get("revision", 0),
                    "sentence_sha256": digest(finding.get("sentence", "")),
                    "quotation_sha256": digest([span.get("text"), span.get("section")])},
        "source": source_inputs(state),
        "dependency": {key: context.dependency.get(key) for key in ("commit", "files_sha256")
                       if context.dependency.get(key)},
        "versions": {"prompt": context.prompt_version, "digest": context.digest_version,
                     "grounding": context.grounding_version, "fit": context.fit_version},
        "model": model_inputs(context.model),
        "choices": (context.choices or {}).get(finding.get("finding_id") or "", {}),
    }
    design = verified_design(state)
    if design is not None:
        inputs["design"] = digest(design)
    return inputs


def changed_inputs(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    """Which input groups differ, in words a reviewer can act on."""
    if not old:
        return ["no recorded inputs"]
    names = {"finding": "the sentence or its quotation changed",
             "source": "the source document's bibliographic record changed",
             "dependency": "the WARP release changed",
             "versions": "a prompt, digest, grounding or fit version changed",
             "model": "the annotation model or its settings changed",
             "choices": "the group or template choice changed",
             "design": "the verified study design record changed",
             "kind": "the annotation schema changed", "rule": "the freshness rule changed"}
    return [names.get(key, key) for key in names if old.get(key) != new.get(key)]


# --- envelopes -----------------------------------------------------------------------

def new_envelope(state: dict[str, Any], finding: dict[str, Any], context: AnnotationContext,
                 *, fragment: Any = None, draft: Any = None, calls: list[Any] | None = None,
                 error: str | None = None, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """A new fit result. Drafts and manual edits of a previous envelope carry
    over as history, so a refit never loses what was there."""
    inputs = annotation_inputs(state, finding, context)
    envelope = upgrade_envelope({
        "format": ANNOTATION_FORMAT, "kind": context.kind, "created": now(),
        "finding_revision": finding.get("revision", 0), "inputs": inputs,
        "inputs_hash": digest(inputs), "model": copy.deepcopy(context.model),
        "dependency": copy.deepcopy(context.dependency),
        "fragment": copy.deepcopy(fragment), "error": error, "calls": list(calls or [])})
    history = []
    if previous and previous.get("format") == ANNOTATION_FORMAT:
        history = list(previous.get("drafts") or [])
        if previous.get("manual_edits"):
            envelope["superseded_manual_edits"] = copy.deepcopy(previous["manual_edits"])
    if draft is not None:
        history.append({"created": envelope["created"], "inputs_hash": envelope["inputs_hash"],
                        "draft": copy.deepcopy(draft)})
    envelope["drafts"] = history
    envelope["fragment_hash"] = digest(envelope["fragment"])
    return envelope


def apply_manual_edit(envelope: dict[str, Any], fragment: Any, *, by: str, note: str = "") -> dict[str, Any]:
    """Replace the fragment with a reviewer's correction, keeping the history.

    Validation, rendering and acceptance were computed from the old fragment,
    so they stop applying (their fragment_hash no longer matches); the fit
    inputs are untouched, so no model call is needed.
    """
    envelope["manual_edits"].append({"at": now(), "by": by, "note": note,
                                     "before_hash": envelope["fragment_hash"],
                                     "before": copy.deepcopy(envelope["fragment"])})
    envelope["fragment"] = copy.deepcopy(fragment)
    envelope["fragment_hash"] = digest(envelope["fragment"])
    return envelope


def record_result(envelope: dict[str, Any], key: str, value: dict[str, Any]) -> dict[str, Any]:
    """Store validation/grounding/rendering computed from the current fragment."""
    envelope[key] = {**copy.deepcopy(value), "fragment_hash": envelope["fragment_hash"]}
    return envelope


def accept(envelope: dict[str, Any], *, by: str, decision: str = "accepted") -> dict[str, Any]:
    if decision not in ("accepted", "rejected"):
        raise ValueError("decision must be accepted or rejected")
    envelope["review"] = {"decision": decision, "by": by, "at": now(),
                          "inputs_hash": envelope["inputs_hash"],
                          "fragment_hash": envelope["fragment_hash"]}
    return envelope


# --- freshness ----------------------------------------------------------------------

def _applies(result: dict[str, Any] | None, envelope: dict[str, Any]) -> bool:
    if not result:
        return False
    return result.get("fragment_hash") == envelope.get("fragment_hash")


def freshness(state: dict[str, Any], finding: dict[str, Any],
              context: AnnotationContext | None = None) -> dict[str, Any]:
    """The one freshness decision. Returns status, reasons and what is reusable.

    Statuses, most to least work needed: none, failed, stale (refit),
    unvalidated (revalidate, no model), invalid, needs_review (terminology or
    routing left open), current (valid draft), accepted (reviewed, export-ready).
    """
    annotation = finding.get("annotation")
    if finding.get("review") != "verified":
        reasons = ["the sentence is not verified"]
        status = "none" if not annotation else "stale"
        return _result(status, reasons, finding)
    if not annotation:
        return _result("none", ["not annotated"], finding)
    if annotation.get("format") != ANNOTATION_FORMAT:
        return _result("stale", ["the annotation is in a format this tool no longer reads"],
                       finding)
    if annotation.get("error"):
        return _result("failed", [annotation["error"]], finding, annotation)
    reasons = []
    if annotation.get("finding_revision") != finding.get("revision"):
        reasons.append("the sentence was edited after this annotation")
    if context is not None:
        current = annotation_inputs(state, finding, context)
        if annotation.get("origin") == "migration":
            # Converted from a CAMO annotation (by the former migrate_camo
            # tool), not fitted: no prompt, model or grounding version applies,
            # so only the sentence, its source and the WARP release can make it
            # stale.
            recorded = annotation.get("inputs") or {}
            for key in ("finding", "source", "dependency", "kind"):
                if recorded.get(key) != current.get(key):
                    reasons += changed_inputs({key: recorded.get(key)}, {key: current.get(key)})
        elif digest(current) != annotation.get("inputs_hash"):
            reasons += changed_inputs(annotation.get("inputs"), current)
    if reasons:
        return _result("stale", sorted(set(reasons)), finding, annotation)
    validation = annotation.get("validation")
    rendering_stale = not _applies(annotation.get("rendering"), annotation) or bool(
        context and context.renderer_rule and
        (annotation.get("rendering") or {}).get("rule") != context.renderer_rule)
    if not _applies(validation, annotation):
        return _result("unvalidated", ["the annotation has not been validated since it last changed"],
                       finding, annotation, rendering_stale)
    if validation.get("valid") is not True:
        why = "validation could not run" if validation.get("valid") is None else "validation failed"
        return _result("invalid", [why], finding, annotation, rendering_stale)
    open_items = list(validation.get("open_items") or [])
    grounding = annotation.get("grounding")
    if grounding and _applies(grounding, annotation) and grounding.get("status") not in (None, "complete"):
        open_items.append("terminology needs review")
    review = annotation.get("review") or {}
    accepted = (review.get("decision") == "accepted" and
                review.get("fragment_hash") == annotation["fragment_hash"] and
                review.get("inputs_hash") == annotation["inputs_hash"])
    if open_items and not accepted:
        return _result("needs_review", open_items, finding, annotation, rendering_stale)
    if accepted:
        return _result("accepted", [], finding, annotation, rendering_stale)
    reasons = ["valid draft awaiting annotation review"]
    if review.get("decision") == "accepted":
        reasons.append("an earlier acceptance no longer applies: the annotation changed")
    if review.get("decision") == "rejected" and review.get("fragment_hash") == annotation["fragment_hash"]:
        return _result("needs_review", ["the reviewer rejected this annotation"], finding,
                       annotation, rendering_stale)
    return _result("current", reasons, finding, annotation, rendering_stale)


def _result(status: str, reasons: list[str], finding: dict[str, Any],
            annotation: dict[str, Any] | None = None,
            rendering_stale: bool = False) -> dict[str, Any]:
    return {"rule": FRESHNESS_RULE, "status": status, "reasons": reasons,
            "exportable": status == "accepted",
            "rendering_stale": bool(rendering_stale),
            "finding_revision": finding.get("revision"),
            "inputs_hash": (annotation or {}).get("inputs_hash")}


def with_freshness(state: dict[str, Any],
                   context: AnnotationContext | None = None) -> dict[str, Any]:
    """A copy of the state with `freshness` on every finding, for a reply."""
    reply = copy.deepcopy(state)
    for finding in reply.get("findings") or []:
        finding["freshness"] = freshness(state, finding, context)
    counts: dict[str, int] = {}
    for finding in reply.get("findings") or []:
        counts[finding["freshness"]["status"]] = counts.get(finding["freshness"]["status"], 0) + 1
    reply["freshness_summary"] = {"rule": FRESHNESS_RULE, "counts": counts,
                                  "exportable": sum(f["freshness"]["exportable"]
                                                    for f in reply.get("findings") or [])}
    return reply


def needs_fit(state: dict[str, Any], finding: dict[str, Any], context: AnnotationContext) -> bool:
    """Whether annotating should spend a model call on this finding."""
    status = freshness(state, finding, context)["status"]
    return finding.get("review") == "verified" and status in ("none", "failed", "stale")


def strip_freshness(finding: dict[str, Any]) -> dict[str, Any]:
    """Freshness is computed, never stored: drop it from anything about to be saved."""
    finding.pop("freshness", None)
    return finding
