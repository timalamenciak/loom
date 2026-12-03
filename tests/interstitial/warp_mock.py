"""Offline, mechanical answers for every WARP stage (`--mock`).

Like schema_test_mock.py for the CAMO stages: the answers are built from the
prompt text so the plumbing (extraction checks, grounding, routing, fitting,
assembly, derivation, validation, export) can run without a model or a
terminology service. Known fixture sentences (warp_fixtures.py) get their
fixture answers. A mock run says the code works and nothing about WARP or a
model; never report one as a result.
"""
from __future__ import annotations

import json
import re
from typing import Any

from apps.interstitial.engine import model_support as support
from tests.interstitial import warp_fixtures

DIRECTIONAL = re.compile(r"\b(increased|decreased|reduced|did not|no effect|higher|lower|cost|should|tolerat)",
                         re.I)


def _sentences(text: str) -> list[tuple[str, str]]:
    """(section, sentence) pairs from the article text the extract stage is sent."""
    section, out = "results", []
    for line in text.splitlines():
        marker = re.match(r"\[SECTION: ([a-z_]+)", line)
        if marker:
            section = marker.group(1)
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            if len(sentence.split()) >= 6 and DIRECTIONAL.search(sentence):
                out.append((section, sentence.strip()))
    return out


def extract(user: str) -> dict[str, Any]:
    text = user.split("with headings:", 1)[-1]
    findings = []
    for index, (section, sentence) in enumerate(_sentences(text)[:12], 1):
        kind = "null_result" if re.search(r"did not|no effect", sentence, re.I) else "result"
        findings.append({"finding_id": f"f{index}", "sentence": sentence, "kind": kind,
                         "topics": ["cause_effect"], "attribution": "authors_data",
                         "source_span": {"section": section, "text": sentence}})
    return {"findings": findings}


def _known(user: str) -> str | None:
    return next((s for s in warp_fixtures.PLANS if s in user), None)


def ground(user: str) -> dict[str, Any]:
    known = _known(user)
    if known:
        return json.loads(json.dumps(warp_fixtures.PLANS[known]))
    sentence = user.split("Reviewed sentence:", 1)[-1].split("Source quotation", 1)[0].strip()
    words = sentence.rstrip(".").split()
    return {"nodes": [{"handle": "n1", "label": " ".join(words[:3]), "entity_type": "environmental_variable",
                       "template": "", "fillers": []},
                      {"handle": "n2", "label": " ".join(words[-3:]), "entity_type": "environmental_variable",
                       "template": "", "fillers": []}], "terms": []}


def reconcile(user: str) -> dict[str, Any]:
    rows = []
    for item in json.loads(user):
        eligible = [c for c in item["candidates"] if not c.get("ineligible")]
        rows.append({"item_id": item["item_id"], "action": "match" if eligible else "hold",
                     "target_id": eligible[0]["id"] if eligible else "", "reason": "mock"})
    return {"decisions": rows}


def route(user: str) -> dict[str, Any]:
    known = _known(user)
    if known:
        return dict(warp_fixtures.FITS[known][0])
    return {"status": "routed", "groups": ["causal"], "reason": "mock: every sentence is routed to causal"}


def fit(user: str) -> dict[str, Any]:
    known = _known(user)
    if known:
        return json.loads(json.dumps(warp_fixtures.FITS[known][1]))
    negated = bool(re.search(r"did not|no effect", user.split("WARP DIGEST", 1)[0], re.I))
    record = {"subject": "node:h1", "predicate": "causes", "object": "node:h2", "scope": "assertional",
              "modality": "observed",
              "causal_language": "no_relationship" if negated else "uncertain_causal"}
    if negated:
        record["negated"] = True
    return {"fit": "lossy", "notes": ["mock fit"], "statements": [{"handle": "@s1", "group": "causal",
                                                                    "record": record}],
            "residue": [{"text": "everything but the two nodes", "placed_in": "dropped", "label": "mock"}]}


def align(user: str) -> dict[str, Any]:
    """Mechanical alignments: the first and last words of each sentence, quoted.

    A known fixture sentence gets its fixture alignments. Anything else gets two
    roles built by taking words from the sentence that also appear in the source
    text it was given, so the resolver, the offsets and the guards all run. The
    labels mean nothing: like every other `--mock` answer, this exercises the
    plumbing and is never a result.
    """
    import yaml
    items = yaml.safe_load(user[user.index("- finding_id:"):])
    out = []
    for item in items:
        sentence, source = item["interstitial_sentence"], item["source_text"]
        known = warp_fixtures.ALIGNMENTS.get(sentence)
        if known:
            out += [{"finding_id": item["finding_id"], **json.loads(json.dumps(proposal))}
                    for proposal in known]
            continue
        shared = [word for word in re.findall(r"[A-Za-z][A-Za-z-]{4,}", sentence)
                  if word in source][:2]
        for role, word in zip(("source_entity", "target_entity"), shared):
            out.append({"finding_id": item["finding_id"], "role": role,
                        "source_quotations": [word], "sentence_quotations": [word],
                        "operations": ["COPY"], "note": "mock alignment"})
    return {"alignments": out}


def cnl(user: str) -> dict[str, Any]:
    """A mechanically controlled sentence: the first and last nominals, joined.

    Like every other `--mock` answer this exercises the plumbing and says
    nothing about a sentence. Some of what it writes will not parse, which is
    the point: the grammar's refusal is part of the mechanism being tested.
    """
    import yaml
    items = yaml.safe_load(user[user.index("- finding_id:"):])
    out = []
    for item in items:
        sentence = (item.get("interstitial_sentence") or "").rstrip(".")
        words = re.findall(r"[A-Za-z][A-Za-z-]+", sentence)
        negated = bool(re.search(r"\bno\b|\bnot\b|did not", sentence, re.I))
        if len(words) >= 4:
            source, target = " ".join(words[:2]), " ".join(words[-2:])
            predicate = "NO_DETECTED_EFFECT_ON" if negated else "INFLUENCES"
            out.append({"finding_id": item["finding_id"],
                        "controlled_sentence": f"[{source}] REPORTED {predicate} "
                                               f"[{target}] ATTRIBUTION [AUTHORS_DATA] ."})
        else:
            out.append({"finding_id": item["finding_id"], "controlled_sentence": "",
                        "refusal": "mock: too short to express"})
    return {"sentences": out}


def judge_extraction(user: str) -> dict[str, Any]:
    """A mechanical verdict per item: every criterion met, nothing raised.

    Deliberately bland. A mock judge that invented concerns would make a
    mock run look like a finding about an extraction, which it never is; this
    one exercises the call, the checks and the record and says nothing.
    """
    import yaml

    from apps.interstitial.engine import warp_judge
    items = yaml.safe_load(user[user.index("- finding_id:"):])
    out = []
    for item in items:
        out.append({"finding_id": item["finding_id"], "verdict": "accept",
                    "summary": "mock judgement: the plumbing ran",
                    "criteria": [{"criterion": name, "met": "yes", "note": "mock"}
                                 for name in warp_judge.EXTRACTION_CRITERIA],
                    "concerns": []})
    return {"judgements": out}


def judge_annotation(user: str) -> dict[str, Any]:
    """One mechanical verdict, with the one concern a mock can honestly raise."""
    from apps.interstitial.engine import warp_judge
    # "accept" on purpose: a note-level concern is what `computed_verdict`
    # reads as accept, so a mock run shows no verdict disagreement either.
    return {"verdict": "accept", "summary": "mock judgement: the plumbing ran",
            "fit_grade": "agrees",
            "criteria": [{"criterion": name, "met": "yes" if name != "residue_honest" else "unclear",
                          "note": "mock"} for name in warp_judge.ANNOTATION_CRITERIA],
            "concerns": [{"criterion": "residue_honest", "severity": "note",
                          "note": "mock: a mock fit's residue is a fixture, not an assessment"}]}


def caller() -> support.MockCaller:
    return support.MockCaller({"extract": extract, "ground": ground, "reconcile": reconcile, "route": route,
                               "fit": fit, "align": align, "cnl": cnl,
                               "judge_extraction": judge_extraction,
                               "judge_annotation": judge_annotation})


class Gateway(warp_fixtures.FakeGateway):
    """The fixture records, and nothing for anything else (offline)."""
