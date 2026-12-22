"""The paper's study design & Pass 1 EcoStudy records.

Reads the paper's Methods (and Data Availability where present) once per paper
and extracts:
1. Structured Pass 1 `EcoStudy` records (`studies`), one per empirical study in
   the paper, with every value paired with a verbatim quotation (or explicit
   `reported: false`), enriched by Pass 0 deterministic code (decimal-degree
   coordinates, ISO 3166-2 place CURIE, dataset DOIs, derived `study_design`
   preview).
2. Concise prose context `summary` + `facts` used by Pass 2 fits (`for_fit`).

A person confirms the study count, checks each field against its quotation,
edits or clears anything wrong, and verifies each study. Only verified records
are exported to WARP `StatementSet.studies` or passed to Pass 2 fits.

Format stays backwards-compatible with `interstitial-design/1` (`studies` is
additive on `state["design"]`).
"""
from __future__ import annotations

import copy
import re
from typing import Any

from apps.interstitial.engine import corpus, review_state, warp_prompts
from apps.interstitial.engine import model_support as support
from apps.interstitial.engine.extract_findings import (
    build_article_text,
    section_overview,
    split_headed_sections,
    split_sentences,
    verify_span,
)
from apps.warp.core import coordinates, places, study_design

DESIGN_FORMAT = "interstitial-design/1"
CODE_VERSION = "warp-design/2"
TEXT_LIMIT = 4000
REVIEWS = ("pending", "verified")
YES_NO_UNCLEAR = ("yes", "no", "unclear")
PERIOD_RE = re.compile(r"^[0-9]{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12][0-9]|3[01]))?)?$")

# Structured Pass 1 EcoStudy fields supported in `study["fields"]`.
STUDY_FIELDS = (
    "study_country",
    "study_state_or_province",
    "printed_coordinates",
    "study_period_start",
    "study_period_end",
    "study_temporal_note",
    "study_duration_months",
    "source_study_design",
    "has_comparator",
    "has_before_period",
    "randomised",
    "treatments_applied",
    "units_lost",
    "inferential_statistics",
    "sample_size_value",
    "sample_size_unit",
    "sampling_effort_protocol",
    "is_sampling_effort_reported",
    "dataset_dois",
)
DESIGN_FACT_FIELDS = (
    "has_comparator",
    "has_before_period",
    "randomised",
    "treatments_applied",
    "units_lost",
    "inferential_statistics",
)
CHECK_CLOSELY_FIELDS = (
    "printed_coordinates",
    "sample_size_value",
    "sample_size_unit",
    "has_before_period",
    "units_lost",
)


def _blank_field(name: str) -> dict[str, Any]:
    return {
        "value": [] if name == "dataset_dois" else None,
        "original_value": [] if name == "dataset_dois" else None,
        "reported": False,
        "source_span": {"text": "", "section": ""},
        "checks": {"span_status": "none", "span_match_ratio": 0.0},
    }


def _clean_field_value(name: str, raw: Any) -> Any:
    if raw in (None, "", []):
        return [] if name == "dataset_dois" else None
    if name in DESIGN_FACT_FIELDS:
        val = str(raw).strip().lower()
        return val if val in YES_NO_UNCLEAR else "unclear"
    if name in ("study_duration_months", "sample_size_value"):
        try:
            num = float(raw)
        except (TypeError, ValueError):
            return None
        return num if num >= 0 else None
    if name == "is_sampling_effort_reported":
        if isinstance(raw, bool):
            return raw
        low = str(raw).strip().lower()
        if low in ("true", "yes", "1"):
            return True
        if low in ("false", "no", "0"):
            return False
        return None
    if name == "dataset_dois":
        items = raw if isinstance(raw, list) else re.split(r"[\s,;]+", str(raw))
        out = []
        for item in items:
            cleaned = str(item).strip().rstrip(".").lower()
            if cleaned and cleaned not in out:
                out.append(cleaned)
        return out
    if name in ("study_period_start", "study_period_end"):
        val = str(raw).strip()
        return val if PERIOD_RE.fullmatch(val) else None
    return " ".join(str(raw).split())[:TEXT_LIMIT]


def _enrich_study_pass0(study: dict[str, Any]) -> None:
    """Compute Pass 0 deterministic fields (decimal coordinates, ISO 3166-2
    place, computed duration in months, derived study_design preview) onto
    `study['derived']`."""
    fields = study.get("fields") or {}
    country = (fields.get("study_country") or {}).get("value")
    region = (fields.get("study_state_or_province") or {}).get("value")
    printed = (fields.get("printed_coordinates") or {}).get("value")
    start = (fields.get("study_period_start") or {}).get("value")
    end = (fields.get("study_period_end") or {}).get("value")
    computed_months = study_design.compute_duration_months(start, end)
    dur_slot = fields.get("study_duration_months")
    if isinstance(dur_slot, dict):
        if computed_months is not None and (
            dur_slot.get("value") is None or dur_slot.get("auto_calculated")
        ):
            dur_slot["value"] = computed_months
            dur_slot["reported"] = True
            dur_slot["auto_calculated"] = True
    coord_res = coordinates.parse_coordinates(printed)
    place_curie = places.resolve_iso3166_2(country, region)
    design_facts = {k: (fields.get(k) or {}).get("value") for k in DESIGN_FACT_FIELDS}
    study["derived"] = {
        "place": place_curie,
        "study_coordinates": coord_res["coordinates"],
        "coordinate_warnings": coord_res["warnings"],
        "computed_duration_months": computed_months,
        "study_design": study_design.derive_study_design_preview(design_facts),
    }


def empty_study(study_id: str = "@study-1", label: str = "Study 1",
                dataset_dois: list[str] | None = None) -> dict[str, Any]:
    """A blank structured Pass 1 study record ready for human entry."""
    fields = {name: _blank_field(name) for name in STUDY_FIELDS}
    if dataset_dois:
        fields["dataset_dois"]["value"] = list(dataset_dois)
        fields["dataset_dois"]["original_value"] = list(dataset_dois)
        fields["dataset_dois"]["reported"] = True
    study = {
        "study_id": study_id,
        "label": label,
        "summary": "",
        "fields": fields,
        "review": "pending",
        "revision": 0,
        "revisions": [],
    }
    _enrich_study_pass0(study)
    return study


def sections_for_design(markdown: str) -> tuple[list[tuple[str, str]], list[int], list[int]]:
    """The article's sections, their depths, and the indices to send.

    The Methods sections (as the heading classifier resolves them, subsections
    included), plus any Data Availability section (for dataset DOIs). An
    article with no Methods sends its body sections instead.
    """
    headed = split_headed_sections(markdown)
    sections = [(heading, body) for heading, body, _ in headed]
    depths = [depth for _, _, depth in headed]
    overview = section_overview(sections, depths)
    chosen = [entry["index"] for entry in overview if entry["section"] == "methods"]
    if not chosen:
        chosen = [entry["index"] for entry in overview if entry["role"] in ("title", "body")]
    else:
        for entry in overview:
            if entry["index"] not in chosen and re.search(
                r"data availability|open research|data accessibility",
                entry.get("heading") or "",
                re.I,
            ):
                chosen.append(entry["index"])
    return sections, depths, chosen


def _build_study(index: int, raw: dict[str, Any], doc_norm: str, sentences: list[str],
                 detected_dois: list[str]) -> dict[str, Any]:
    raw_fields = raw.get("fields") or {}
    fields: dict[str, Any] = {}
    for name in STUDY_FIELDS:
        entry = raw_fields.get(name)
        if isinstance(entry, dict) and ("value" in entry or "reported" in entry):
            val = _clean_field_value(name, entry.get("value"))
            reported = bool(entry.get("reported", val not in (None, "", [])))
            span = entry.get("source_span") or {}
            quote = str(span.get("text", ""))
            section = str(span.get("section", ""))
            if quote:
                status, ratio = verify_span(quote, doc_norm, sentences)
            else:
                status, ratio = "none", 0.0
            fields[name] = {
                "value": val,
                "original_value": copy.deepcopy(val),
                "reported": reported and val not in (None, "", []),
                "source_span": {"text": quote, "section": section},
                "checks": {"span_status": status, "span_match_ratio": ratio},
            }
        else:
            val = _clean_field_value(name, entry)
            fields[name] = {
                "value": val,
                "original_value": copy.deepcopy(val),
                "reported": val not in (None, "", []),
                "source_span": {"text": "", "section": ""},
                "checks": {"span_status": "none", "span_match_ratio": 0.0},
            }
    # Merge Pass 0 regex-detected dataset DOIs onto study 1 if not already listed.
    if index == 1 and detected_dois:
        existing_dois = list(fields["dataset_dois"]["value"] or [])
        for doi in detected_dois:
            if doi not in existing_dois:
                existing_dois.append(doi)
        fields["dataset_dois"]["value"] = existing_dois
        fields["dataset_dois"]["original_value"] = list(existing_dois)
        if existing_dois:
            fields["dataset_dois"]["reported"] = True

    label = " ".join(str(raw.get("label") or f"Study {index}").split())[:200]
    summary = " ".join(str(raw.get("summary") or "").split())[:TEXT_LIMIT]
    study = {
        "study_id": f"@study-{index}",
        "label": label,
        "summary": summary,
        "fields": fields,
        "review": "pending",
        "revision": 0,
        "revisions": [],
    }
    _enrich_study_pass0(study)
    return study


def extract(caller: Any, markdown: str, *, citation: str = "", label: str = "",
            prompts: warp_prompts.WarpPrompts | None = None,
            article_doi: str | None = None) -> dict[str, Any]:
    """One model call over the Methods; a new pending record, its quotations checked."""
    prompts = prompts or warp_prompts.load()
    stage = prompts.stage("design")
    sections, depths, chosen = sections_for_design(markdown)
    text = build_article_text(sections, keep_references=False, include=chosen, depths=depths)
    system = support.with_output_schema(stage.system, stage.schema)
    variables = {"citation": citation or "Uploaded article", "full_text": text}
    user = support.fill(stage.user, variables, where="warp design")
    prompt = corpus.prompt_record(stage.stage_version, stage.version, stage.name, system,
                                  stage.user, variables, rendered_user=user)
    started = corpus.now()
    payload, info = caller.call("design", system, user, stage.schema, label)
    doc_norm = support.normalize(markdown)
    sentences = [support.normalize(s) for s in split_sentences(markdown)]
    facts = []
    for index, raw in enumerate(payload.get("facts") or [], 1):
        span = raw.get("source_span") or {}
        status, ratio = verify_span(str(span.get("text", "")), doc_norm, sentences)
        text_of = " ".join(str(raw.get("text", "")).split())[:TEXT_LIMIT]
        facts.append({"fact_id": f"d{index}", "aspect": str(raw.get("aspect", "other")),
                      "text": text_of, "original_text": text_of,
                      "source_span": {"text": str(span.get("text", "")),
                                      "section": str(span.get("section", ""))},
                      "checks": {"span_status": status, "span_match_ratio": ratio},
                      "included": True})
    summary = " ".join(str(payload.get("summary", "")).split())[:TEXT_LIMIT]
    detected_dois = study_design.extract_dataset_dois(
        markdown, exclude_dois=[article_doi] if article_doi else ()
    )
    raw_studies = payload.get("studies") or []
    if raw_studies:
        studies = [
            _build_study(idx, item, doc_norm, sentences, detected_dois)
            for idx, item in enumerate(raw_studies, 1)
            if isinstance(item, dict)
        ]
    else:
        fallback = empty_study("@study-1", "Study 1", dataset_dois=detected_dois)
        fallback["summary"] = summary
        studies = [fallback]
    return {"format": DESIGN_FORMAT, "code_version": CODE_VERSION,
            "prompt_version": stage.stage_version, "prompt": prompt, "call": info,
            "started_at": started, "completed_at": corpus.now(),
            "sections_sent": [{"index": i, "heading": sections[i][0]} for i in chosen],
            "characters_sent": len(text), "summary": summary, "original_summary": summary,
            "facts": facts, "studies": studies,
            "review": "pending", "revision": 0, "revisions": [], "error": None}


def manual_container(dataset_dois: list[str] | None = None) -> dict[str, Any]:
    """A manually started design record (without an LLM call)."""
    return {
        "format": DESIGN_FORMAT,
        "code_version": CODE_VERSION,
        "prompt_version": None,
        "summary": "",
        "original_summary": "",
        "facts": [],
        "studies": [empty_study("@study-1", "Study 1", dataset_dois=dataset_dois)],
        "review": "pending",
        "revision": 0,
        "revisions": [],
        "error": None,
    }


def failed(error: str) -> dict[str, Any]:
    """A run that produced no record, kept so the page can say why."""
    return {"format": DESIGN_FORMAT, "code_version": CODE_VERSION, "error": error,
            "summary": "", "facts": [], "studies": [], "review": "pending",
            "revision": 0, "revisions": []}


def _sync_overall_review(design: dict[str, Any]) -> None:
    studies = design.get("studies") or []
    if studies:
        design["review"] = (
            "verified" if all(s.get("review") == "verified" for s in studies) else "pending"
        )


def update(design: dict[str, Any], body: dict[str, Any], *, by: str) -> None:
    """A person's edits and decision, in place. Raises ValueError on a bad request.

    Supports both legacy prose `summary`/`facts` edits and structured Pass 1
    `studies` edits (including adding/removing studies and per-study verify).
    """
    if not isinstance(design, dict) or design.get("format") != DESIGN_FORMAT or design.get("error"):
        raise ValueError("This paper has no study design record to edit.")
    design.setdefault("studies", [])
    before = copy.deepcopy({
        "summary": design.get("summary"),
        "facts": [{k: f.get(k) for k in ("fact_id", "text", "included")} for f in design["facts"]],
        "studies": [
            {
                "study_id": s.get("study_id"),
                "label": s.get("label"),
                "summary": s.get("summary"),
                "fields": {k: (s.get("fields") or {}).get(k, {}).get("value") for k in STUDY_FIELDS},
            }
            for s in design["studies"]
        ],
    })
    if body.get("add_study"):
        taken = {s["study_id"] for s in design["studies"]}
        n = len(design["studies"]) + 1
        while f"@study-{n}" in taken:
            n += 1
        design["studies"].append(empty_study(f"@study-{n}", f"Study {n}"))
    if body.get("remove_study"):
        target_id = str(body["remove_study"])
        kept = [s for s in design["studies"] if s.get("study_id") != target_id]
        if len(kept) == len(design["studies"]):
            raise ValueError(f"Unknown study {target_id!r}.")
        design["studies"] = kept

    if "summary" in body:
        summary = body["summary"]
        if not isinstance(summary, str) or len(summary) > TEXT_LIMIT:
            raise ValueError(f"The summary must be text of at most {TEXT_LIMIT} characters.")
        design["summary"] = " ".join(summary.split())
    by_id = {fact["fact_id"]: fact for fact in design["facts"]}
    for edit in body.get("facts") or []:
        if not isinstance(edit, dict) or edit.get("fact_id") not in by_id:
            raise ValueError("Unknown design fact.")
        fact = by_id[edit["fact_id"]]
        if "text" in edit:
            text = edit["text"]
            if not isinstance(text, str) or not text.strip() or len(text) > TEXT_LIMIT:
                raise ValueError(f"A design fact must contain between 1 and {TEXT_LIMIT} "
                                 "characters; leave it out instead of emptying it.")
            fact["text"] = " ".join(text.split())
        if "included" in edit:
            if not isinstance(edit["included"], bool):
                raise ValueError("`included` must be true or false.")
            fact["included"] = edit["included"]

    studies_by_id = {s["study_id"]: s for s in design["studies"]}
    for sedit in body.get("studies") or []:
        if not isinstance(sedit, dict) or sedit.get("study_id") not in studies_by_id:
            raise ValueError("Unknown study.")
        study = studies_by_id[sedit["study_id"]]
        study_before = copy.deepcopy({
            "label": study.get("label"),
            "summary": study.get("summary"),
            "fields": {k: (study.get("fields") or {}).get(k, {}).get("value") for k in STUDY_FIELDS},
        })
        if "label" in sedit:
            if not isinstance(sedit["label"], str) or len(sedit["label"]) > 200:
                raise ValueError("Study label must be text of at most 200 characters.")
            study["label"] = " ".join(sedit["label"].split())
        if "summary" in sedit:
            if not isinstance(sedit["summary"], str) or len(sedit["summary"]) > TEXT_LIMIT:
                raise ValueError(f"Study summary must be text of at most {TEXT_LIMIT} characters.")
            study["summary"] = " ".join(sedit["summary"].split())
        sfields = study.setdefault("fields", {k: _blank_field(k) for k in STUDY_FIELDS})
        for fname, raw_val in (sedit.get("fields") or {}).items():
            if fname not in STUDY_FIELDS:
                raise ValueError(f"Unknown study field {fname!r}.")
            cleaned = _clean_field_value(fname, raw_val)
            if fname in ("study_period_start", "study_period_end") and raw_val not in (None, "") and cleaned is None:
                raise ValueError(f"{fname} must be YYYY, YYYY-MM, or YYYY-MM-DD.")
            slot = sfields.setdefault(fname, _blank_field(fname))
            if fname == "study_duration_months" and cleaned != slot.get("value"):
                # A manual edit clears the auto_calculated flag unless emptied.
                slot["auto_calculated"] = cleaned is None
            slot["value"] = cleaned
            slot["reported"] = cleaned not in (None, "", [])
        _enrich_study_pass0(study)
        study_after = {
            "label": study.get("label"),
            "summary": study.get("summary"),
            "fields": {k: (study.get("fields") or {}).get(k, {}).get("value") for k in STUDY_FIELDS},
        }
        if study_after != study_before:
            study["revision"] = study.get("revision", 0) + 1
            study["review"] = "pending"
            corpus.log_revision(study, action="corrected", agent="human", by=by,
                                before=study_before, after=study_after, status="corrected")
        sdec = sedit.get("review")
        if sdec is not None:
            if sdec not in REVIEWS:
                raise ValueError("Unknown review decision.")
            if sdec != study.get("review"):
                study["review"] = sdec
                corpus.log_revision(study, action="verified" if sdec == "verified" else "reset",
                                    agent="human", by=by,
                                    status=corpus.sentence_review_status(sdec))

    after = {
        "summary": design.get("summary"),
        "facts": [{k: f.get(k) for k in ("fact_id", "text", "included")} for f in design["facts"]],
        "studies": [
            {
                "study_id": s.get("study_id"),
                "label": s.get("label"),
                "summary": s.get("summary"),
                "fields": {k: (s.get("fields") or {}).get(k, {}).get("value") for k in STUDY_FIELDS},
            }
            for s in design["studies"]
        ],
    }
    if after != before:
        design["revision"] = design.get("revision", 0) + 1
        if not body.get("studies"):
            design["review"] = "pending"
            for study in design["studies"]:
                study["review"] = "pending"
        corpus.log_revision(design, action="corrected", agent="human", by=by,
                            before=before, after=after, status="corrected")
    decision = body.get("review")
    if decision is not None:
        if decision not in REVIEWS:
            raise ValueError("Unknown review decision.")
        has_content = bool(
            design.get("summary")
            or any(fact.get("included") for fact in design["facts"])
            or any(
                s.get("summary") or any(
                    (s.get("fields") or {}).get(k, {}).get("value") not in (None, "", [])
                    for k in STUDY_FIELDS
                )
                for s in design["studies"]
            )
        )
        if decision == "verified" and not has_content:
            raise ValueError("Keep a summary, study or at least one fact before verifying.")
        for study in design["studies"]:
            if study.get("review") != decision:
                study["review"] = decision
                corpus.log_revision(study, action="verified" if decision == "verified" else "reset",
                                    agent="human", by=by,
                                    status=corpus.sentence_review_status(decision))
        if decision != design.get("review"):
            design["review"] = decision
            corpus.log_revision(design, action="verified" if decision == "verified" else "reset",
                                agent="human", by=by,
                                status=corpus.sentence_review_status(decision))
    elif body.get("studies") or body.get("add_study") or body.get("remove_study"):
        _sync_overall_review(design)


def study_to_warp(study: dict[str, Any], *, model_name: str | None = None,
                  created: str | None = None) -> dict[str, Any]:
    """Convert one structured Pass 1 study entry into an EcoStudy record dict."""
    fields = study.get("fields") or {}
    derived = study.get("derived") or {}
    rec: dict[str, Any] = {
        "id": study.get("study_id") or "@study-1",
        "_verified": study.get("review") == "verified",
        "_created": created or corpus.now(),
        **({"_model": model_name} if model_name else {}),
    }
    if study.get("label"):
        rec["label"] = study["label"]
    if study.get("summary"):
        rec["description"] = study["summary"]
    direct = (
        "study_country",
        "study_state_or_province",
        "study_temporal_note",
        "study_duration_months",
        "source_study_design",
        "has_comparator",
        "has_before_period",
        "randomised",
        "treatments_applied",
        "units_lost",
        "inferential_statistics",
        "sample_size_value",
        "sample_size_unit",
        "sampling_effort_protocol",
        "is_sampling_effort_reported",
        "dataset_dois",
    )
    for key in direct:
        val = (fields.get(key) or {}).get("value")
        if val not in (None, "", []):
            rec[key] = copy.deepcopy(val)
    start = (fields.get("study_period_start") or {}).get("value")
    end = (fields.get("study_period_end") or {}).get("value")
    if start:
        period = {"start": start}
        if end:
            period["end"] = end
        rec["study_period"] = period
    if derived.get("place"):
        rec["place"] = [derived["place"]]
    if derived.get("study_coordinates"):
        rec["study_coordinates"] = copy.deepcopy(derived["study_coordinates"])
    return rec


def verified_studies(state: dict[str, Any], *, include_pending: bool = False) -> list[dict[str, Any]]:
    """Structured EcoStudy records from `state['design']` ready for assembly."""
    design = state.get("design")
    if not isinstance(design, dict) or design.get("error"):
        return []
    studies = design.get("studies") or []
    model_name = (design.get("model") or {}).get("model")
    created = design.get("completed_at")
    out = []
    for study in studies:
        if not include_pending and study.get("review") != "verified":
            continue
        rec = study_to_warp(study, model_name=model_name, created=created)
        # Skip completely empty placeholder studies (no fields and no description).
        meaningful = {k for k in rec if not k.startswith("_") and k not in ("id", "label")}
        if meaningful or rec.get("label"):
            out.append(rec)
    return out


def for_fit(state: dict[str, Any]) -> str:
    """The verified design as the fit prompt shows it."""
    design = review_state.verified_design(state)
    if design is None:
        return "None verified for this paper."
    lines = [f"Summary: {design['summary']}"] if design["summary"] else []
    for study in design.get("studies") or []:
        parts = []
        if study.get("label"):
            parts.append(study["label"])
        if study.get("study_design"):
            parts.append(f"design={study['study_design']}")
        for key in ("study_country", "study_state_or_province", "study_period_start",
                    "study_period_end", "sample_size_value", "sample_size_unit"):
            if study.get(key) not in (None, "", []):
                parts.append(f"{key}={study[key]}")
        if parts:
            lines.append("- Study: " + ", ".join(parts))
    for fact in design["facts"]:
        lines.append(f"- {fact['aspect'].replace('_', ' ')}: {fact['text']}"
                     + (f' (source: "{fact["quotation"]}")' if fact["quotation"] else ""))
    return "\n".join(lines)


def for_extract(state: dict[str, Any]) -> str:
    """Verified study design treatment levels, doses, sites, and timing for
    Stage 3 sentence extraction so quantitative treatment doses from Methods
    flow automatically into atomic sentences."""
    design = review_state.verified_design(state)
    if design is None:
        return "None verified yet (read treatment doses and definitions from the Methods sections if included)."
    return for_fit(state)
