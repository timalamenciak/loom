"""Canned stage responses, so the schema-test pipeline can be run without the API.

`schema_test.py --mock` uses this to exercise the code checks, the Rosetta round
trip and the report end to end. The answers are mechanical, not sensible: they
are built from whatever text the prompt happens to contain. A mock run tells you
the plumbing works; it tells you nothing about CAMO.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from apps.interstitial.engine import schema_test_support as support

KINDS = ("causal", "associational", "null_result", "mechanism", "prediction")
FITS = ("full", "lossy", "lossy", "none")
MATCHES = ("equivalent", "minor_loss", "major_loss", "wrong")


def _dial(text: str, options: tuple[str, ...]) -> str:
    """Pick deterministically from `options`, so a mock run is reproducible."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return options[int(digest[:8], 16) % len(options)]


def _section_before(text: str, position: int) -> str:
    sections = list(re.finditer(r"\[SECTION:\s*([\w]+)", text[:position]))
    return sections[-1].group(1) if sections else "results"


def _between(text: str, start: str, end: str) -> str:
    i = text.find(start)
    if i == -1:
        return ""
    i += len(start)
    j = text.find(end, i)
    return text[i:j if j != -1 else len(text)].strip()


def _json_after(text: str, marker: str) -> Any:
    """The first JSON array that follows `marker`, found by bracket matching."""
    start = text.find("[", text.find(marker))
    if start == -1:
        return []
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    return []


# --------------------------------------------------------------------------- #
# Stage 1                                                                     #
# --------------------------------------------------------------------------- #

def extract(user: str) -> dict[str, Any]:
    body = user[user.find("Full text"):]
    # Take sentences from the findings sections, so a mock run has something
    # left after the stage 1 guardrails; otherwise every finding is cited to the
    # abstract and held back, and the mock stops testing stages 2 to 4.
    findings_at = body.find("[SECTION: results")
    if findings_at != -1:
        body = body[findings_at:]
    candidates = [(m.start(), m.group(0).strip())
                  for m in re.finditer(r"[^\n.]{80,240}\.", body)
                  if "[SECTION" not in m.group(0)]
    findings = []
    for i, (position, sentence) in enumerate(candidates[:6], 1):
        findings.append({
            "finding_id": f"f{i}",
            "sentence": sentence,
            "kind": _dial(sentence, KINDS),
            "source_span": {"section": _section_before(body, position), "text": sentence},
            "depends_on": ["the site conditions reported in the methods"] if i % 2 else [],
        })
    if not findings:  # a very short or unusual document
        findings = [{"finding_id": "f1", "sentence": "No sentence was long enough to mock.",
                     "kind": "other",
                     "source_span": {"section": "results", "text": "mock"}}]
    return {"findings": findings}


# --------------------------------------------------------------------------- #
# Stage 2                                                                     #
# --------------------------------------------------------------------------- #

def fit(user: str) -> dict[str, Any]:
    finding_id = (_between(user, "Finding ", " from") or "f?").strip()
    sentence = _between(user, "Sentence:", "\n\nKind:")
    words = sentence.split()
    grade = _dial(sentence, FITS)

    if grade == "none":
        return {
            "finding_id": finding_id,
            "fit": "none",
            "camo_record": {},
            "residue": [{"text": sentence[:60], "placed_in": "dropped",
                         "label": "prediction", "label_is_new": False}],
            "no_fit_reason": "mock: this finding was dialled to 'none'",
        }

    record = {
        "nodes": [
            {"id": "n1", "name": " ".join(words[:3]) or "cause",
             "entity_term": " ".join(words[:3]) or "cause",
             "state_or_change_qualifier": "occurred"},
            {"id": "n2", "name": " ".join(words[-3:]) or "effect",
             "entity_term": " ".join(words[-3:]) or "effect",
             "measured_attribute": "abundance",
             "state_or_change_qualifier": "increased"},
        ],
        "edges": [{
            "id": f"e-{finding_id}",
            "subject": "n1",
            "predicate": "contributes_to",
            "object": "n2",
            "causal_language": "uncertain_causal",
            "philosophical_accounts": ["interventionist"],
            "mediation": {"status": "explicitly_asserted",
                          "pathway_description": "a mock pathway"},
            "context_dependence": {"status": "explicitly_asserted",
                                   "scope_conditions": [" ".join(words[:5])],
                                   "geographic_scope": "the study site"},
            "strength": {"status": "explicitly_asserted",
                         "quantitative_value": "a mock magnitude"},
        }],
    }
    residue = []
    if grade == "lossy":
        tail = " ".join(words[-4:]) if len(words) > 4 else sentence
        residue = [
            {"text": tail, "placed_in": "edges[0].context_dependence.scope_conditions",
             "label": "site condition", "label_is_new": False},
            {"text": " ".join(words[:4]), "placed_in": "edges[0].strength.quantitative_value",
             "label": "mock gap name", "label_is_new": True},
        ]
    return {
        "finding_id": finding_id,
        "fit": grade,
        "camo_record": record,
        "residue": residue,
        "annotator_notes": "mock output; not a judgement about the schema",
    }


# --------------------------------------------------------------------------- #
# Stage 3                                                                     #
# --------------------------------------------------------------------------- #

def label(user: str) -> dict[str, Any]:
    current = _json_after(user, "Current gap types:")
    items = _json_after(user, "Residue items:")
    known = {support_key(t.get("label", "")) for t in current}

    assignments, new_types = [], []
    for item in items:
        proposed = item.get("proposed_label") or "statistical detail"
        if support_key(proposed) in known:
            assignments.append({"item_id": item["item_id"], "gap_type": proposed})
            continue
        label_text = f"mock {proposed}"[:40]
        if support_key(label_text) not in known:
            known.add(support_key(label_text))
            new_types.append({
                "label": label_text,
                "definition": f"mock gap type consolidating {proposed!r}.",
                "example_item_id": item["item_id"],
            })
        assignments.append({"item_id": item["item_id"], "gap_type": label_text})

    merges = []
    if len(new_types) >= 2:
        merges = [{"labels": [new_types[0]["label"], new_types[1]["label"]],
                   "merged_label": new_types[0]["label"],
                   "reason": "mock merge proposal"}]
    return {"assignments": assignments, "new_gap_types": new_types,
            "merge_proposals": merges, "split_proposals": []}


def support_key(label_text: str) -> str:
    return re.sub(r"\s+", " ", (label_text or "").strip().lower())


# --------------------------------------------------------------------------- #
# Stage 4                                                                     #
# --------------------------------------------------------------------------- #

def roundtrip(user: str) -> dict[str, Any]:
    original = _between(user, "Original:", "\n\nGenerated from the record:")
    generated = user[user.find("Generated from the record:")
                     + len("Generated from the record:"):].strip()
    lost = [w for w in support.normalize(original).split()
            if w not in support.normalize(generated).split()]
    match = _dial(original + generated, MATCHES)
    differences = []
    if lost:
        differences.append({
            "aspect": _dial(original, ("magnitude", "condition", "timeframe",
                                       "certainty", "comparison", "scope")),
            "change": "lost",
            "original_text": " ".join(lost[:8]),
            "generated_text": "",
        })
    return {"match": match, "differences": differences}


def caller() -> support.MockCaller:
    return support.MockCaller({
        "extract": extract,
        "fit": fit,
        "label": label,
        "roundtrip": roundtrip,
    })
