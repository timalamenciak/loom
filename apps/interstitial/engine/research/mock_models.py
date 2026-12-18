"""Offline, mechanical answers for every WARP stage (`warp_cli --mock`).

The answers are built from the prompt text so the plumbing (extraction
checks, grounding, routing, fitting, assembly, derivation, validation,
export) can run without a model or a terminology service. The synthetic
fixture paper's three sentences (CAUSAL, GUIDANCE, NULL) get canned answers,
which the tests share (tests/interstitial/py). Its term
identifiers are fixtures in a 9000000 range, not real terms. A mock run says
the code works and nothing about WARP or a model; never report one as a
result.
"""
from __future__ import annotations

import json
import re
from typing import Any

from apps.interstitial.engine import model_support as support

CAUSAL = ("Planting Ammophila breviligulata increased mean dune height by 0.4 m (95% CI 0.2 to 0.6) "
          "after two growing seasons.")
GUIDANCE = ("Managers should fence new Ammophila breviligulata plantings, because fencing reduces "
            "browsing of the culms.")
NULL = "Fencing did not change the cover of Cakile edentula."

RECORDS = {
    "planting": {"id": "ELMO:9000001", "label": "planting", "definition": "Putting plants into the ground."},
    "Ammophila breviligulata": {"id": "NCBITaxon:9000002", "label": "Ammophila breviligulata", "definition": ""},
    "height": {"id": "PATO:9000003", "label": "height", "definition": "A length in the vertical direction."},
    "dune": {"id": "ENVO:9000004", "label": "dune", "definition": "A hill of sand built by wind."},
    "fencing": {"id": "ELMO:9000005", "label": "fencing", "definition": "Erecting a fence around an area."},
    "browsing": {"id": "GO:9000006", "label": "browsing", "definition": "Feeding on shoots and leaves."},
    "cover": {"id": "PATO:9000007", "label": "cover", "definition": "The proportion of ground covered."},
    "Cakile edentula": {"id": "NCBITaxon:9000008", "label": "Cakile edentula", "definition": ""},
}


class FakeGateway:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    def search(self, concept, target=None):
        if self.fail:
            return {"candidates": [], "errors": ["TS4NFDI unreachable (fixture)"], "searched": []}
        record = RECORDS.get(concept["label"])
        found = [dict(record, provider="ts4nfdi")] if record else []
        return {"candidates": found, "errors": [], "searched": [concept["label"]]}


def _filler(var: str, label: str, kind: str) -> dict[str, str]:
    return {"var": var, "label": label, "definition": label, "kind": kind, "evidence_text": label}


PLANS: dict[str, dict[str, Any]] = {
    CAUSAL: {"nodes": [
        {"handle": "n1", "label": "planting Ammophila breviligulata", "entity_type": "management_intervention",
         "template": "intervention_involving_taxon",
         "fillers": [_filler("action", "planting", "intervention"),
                     _filler("taxon", "Ammophila breviligulata", "taxon")]},
        {"handle": "n2", "label": "dune height", "entity_type": "environmental_variable",
         "template": "attribute_of_environmental_material",
         "fillers": [_filler("attribute", "height", "quality"), _filler("material", "dune", "environment")]}],
        "terms": []},
    GUIDANCE: {"nodes": [
        {"handle": "n1", "label": "fencing", "entity_type": "management_intervention", "template": "", "fillers": []},
        {"handle": "n2", "label": "browsing of culms", "entity_type": "environmental_process", "template": "",
         "fillers": []},
        {"handle": "n3", "label": "protected plantings", "entity_type": "environmental_variable", "template": "",
         "fillers": []}], "terms": []},
    NULL: {"nodes": [
        {"handle": "n1", "label": "fencing", "entity_type": "management_intervention", "template": "", "fillers": []},
        {"handle": "n2", "label": "cover of Cakile edentula", "entity_type": "taxon", "template": "",
         "fillers": []}], "terms": []},
}
FITS: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    CAUSAL: ({"status": "routed", "groups": ["causal"], "reason": "a change in one thing brings a change in another"},
             {"fit": "lossy", "residue": [{"text": "mean", "placed_in": "quantitative_value", "label": "statistic"}],
              "statements": [{"handle": "@s1", "group": "causal", "record": {
                  "subject": "node:h1", "predicate": "causes", "object": "node:h2", "scope": "assertional",
                  "modality": "observed", "causal_language": "direct_causal",
                  "temporal_extent": {"time_since_intervention_text": "after two growing seasons"},
                  "predicate_qualifiers": {"effect_strength": {
                      "quantitative_value": "0.4 m", "quantitative_numeric": 0.4, "interval_lower": 0.2,
                      "interval_upper": 0.6, "interval_level": 0.95, "interval_type": "confidence",
                      "effect_metric": "raw_mean_difference"}}}}]}),
    GUIDANCE: ({"status": "routed", "groups": ["causal", "recommendation"],
                "reason": "tells someone what to do, and why"},
               {"fit": "lossy", "residue": [], "statements": [
                   {"handle": "@s1", "group": "causal", "record": {
                       "subject": "node:h1", "predicate": "prevents", "object": "node:h2", "scope": "contingent",
                       "modality": "inferred", "statementText": "Fencing reduces browsing of the culms."}},
                   {"handle": "@s2", "group": "recommendation", "record": {
                       "subject": "node:h1", "predicate": "suggested_to", "object": "node:h3", "scope": "contingent",
                       "predicate_qualifiers": {"guidance": "do"}, "justified_by": ["@s1"],
                       "statementText": "Managers should fence new plantings."}}]}),
    NULL: ({"status": "routed", "groups": ["causal"], "reason": "a null result about an effect"},
           {"fit": "full", "residue": [], "statements": [{"handle": "@s1", "group": "causal", "record": {
               "subject": "node:h1", "predicate": "causes", "object": "node:h2", "negated": True,
               "causal_language": "no_relationship", "scope": "assertional", "modality": "observed"}}]}),
}


# Semantic alignments for the three fixture sentences, as a model would propose
# them: quotations only, no offsets, and labels that are deliberately a mixed
# bag - a clean copy, a resolved coreference with a second source span, a
# dropped hedge and a role with no source at all - so the resolver and every
# guard have something real to act on offline.
ALIGNMENTS: dict[str, list[dict[str, Any]]] = {
    CAUSAL: [
        {"role": "source_entity", "source_quotations": ["Planting Ammophila breviligulata"],
         "sentence_quotations": ["Planting Ammophila breviligulata"], "operations": ["COPY"]},
        {"role": "target_entity", "source_quotations": ["mean dune height"],
         "sentence_quotations": ["mean dune height"], "operations": ["COPY"]},
        {"role": "predicate", "source_quotations": ["increased"],
         "sentence_quotations": ["increased"], "operations": ["COPY"]},
        {"role": "direction", "source_quotations": ["increased"],
         "sentence_quotations": ["increased"], "operations": ["COPY"]},
        {"role": "quantity",
         "source_quotations": ["by 0.4 m (95% CI 0.2 to 0.6)"],
         "sentence_quotations": ["by 0.4 m (95% CI 0.2 to 0.6)"], "operations": ["COPY"]},
        {"role": "temporal_context", "source_quotations": ["after two growing seasons"],
         "sentence_quotations": ["after two growing seasons"], "operations": ["COPY"]},
        {"role": "experimental_context",
         "source_quotations": ["We planted Ammophila breviligulata in twelve plots"],
         "sentence_quotations": ["Planting Ammophila breviligulata"],
         "operations": ["MERGE", "REORDER"], "note": "the treatment named in the methods"},
        {"role": "spatial_context", "implicit": True,
         "implicit_reason": "the sentence names no site; the article says only \"a degraded "
                            "foredune\" in the methods",
         "sentence_quotations": ["dune"], "operations": ["INFER"]},
    ],
    GUIDANCE: [
        {"role": "source_entity", "source_quotations": ["fencing"],
         "sentence_quotations": ["fence"], "operations": ["NORMALIZE"]},
        {"role": "target_entity", "source_quotations": ["browsing of the culms"],
         "sentence_quotations": ["browsing of the culms"], "operations": ["COPY"]},
        {"role": "predicate", "source_quotations": ["reduces"],
         "sentence_quotations": ["reduces"], "operations": ["COPY"]},
        {"role": "population_context",
         "source_quotations": ["Ammophila breviligulata", "new Ammophila breviligulata plantings"],
         "sentence_quotations": ["new Ammophila breviligulata plantings"],
         "operations": ["RESOLVE_COREFERENCE", "MERGE"],
         "note": "\"the culms\" are the plantings' culms, named earlier in the passage"},
        {"role": "attribution", "implicit": True,
         "implicit_reason": "the recommendation is the authors' own claim, not marked in the text",
         "sentence_quotations": ["Managers should"], "operations": ["EXPLICITATE"]},
    ],
    NULL: [
        {"role": "source_entity", "source_quotations": ["Fencing"],
         "sentence_quotations": ["Fencing"], "operations": ["COPY"]},
        {"role": "target_entity", "source_quotations": ["the cover of Cakile edentula"],
         "sentence_quotations": ["the cover of Cakile edentula"], "operations": ["COPY"]},
        {"role": "negation", "source_quotations": ["did not change"],
         "sentence_quotations": ["did not change"], "operations": ["COPY"]},
        {"role": "predicate", "source_quotations": ["change"],
         "sentence_quotations": ["change"], "operations": ["COPY"]},
    ],
}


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
                         "topics": ["causal"], "attribution": "authors_data",
                         "source_span": {"section": section, "text": sentence}})
    return {"findings": findings}


def design(user: str) -> dict[str, Any]:
    """The study design stage: the first sentences of the methods it is sent,
    each quoted as itself. Mechanical, like every mock answer."""
    text = user.split("with headings:", 1)[-1]
    sentences = []
    for line in re.split(r"\n\s*\n", text):
        if line.lstrip().startswith("[SECTION"):
            line = line.split("]", 1)[-1]
        sentences += [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(line.split()))
                      if len(s.split()) >= 6]
    facts = [{"aspect": "other", "text": s, "source_span": {"section": "methods", "text": s}}
             for s in sentences[:3]]
    first_span = {"section": "methods", "text": sentences[0] if sentences else ""}
    studies = [{
        "label": "Fixture study 1",
        "summary": sentences[0] if sentences else "",
        "fields": {
            "has_comparator": {"value": "yes", "reported": True, "source_span": first_span},
            "has_before_period": {"value": "no", "reported": True, "source_span": first_span},
            "randomised": {"value": "yes", "reported": True, "source_span": first_span},
            "treatments_applied": {"value": "yes", "reported": True, "source_span": first_span},
            "units_lost": {"value": "unclear", "reported": False, "source_span": {"section": "", "text": ""}},
            "inferential_statistics": {"value": "yes", "reported": True, "source_span": first_span},
        },
    }]
    return {"summary": sentences[0] if sentences else "", "facts": facts, "studies": studies}


def _known(user: str) -> str | None:
    return next((s for s in PLANS if s in user), None)


def ground(user: str) -> dict[str, Any]:
    known = _known(user)
    if known:
        return json.loads(json.dumps(PLANS[known]))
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
        return dict(FITS[known][0])
    return {"status": "routed", "groups": ["causal"], "reason": "mock: every sentence is routed to causal"}


def fit(user: str) -> dict[str, Any]:
    known = _known(user)
    if known:
        return json.loads(json.dumps(FITS[known][1]))
    negated = bool(re.search(r"did not|no effect", user.split("WARP DIGEST", 1)[0], re.I))
    record: dict[str, Any] = {"subject": "node:h1", "predicate": "causes", "object": "node:h2",
              "scope": "assertional",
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
        known = ALIGNMENTS.get(sentence)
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
                               "fit": fit, "align": align, "cnl": cnl, "design": design,
                               "judge_extraction": judge_extraction,
                               "judge_annotation": judge_annotation})


class Gateway(FakeGateway):
    """The fixture records, and nothing for anything else (offline)."""
