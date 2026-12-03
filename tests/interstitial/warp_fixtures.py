"""Offline fixtures for the WARP web workflow: a fake conversion/extraction
pipeline, a mocked model and a fake terminology gateway.

Used by the tests and by `python warp_fixtures.py serve`, which starts the
local interface on fixture data for a manual browser review without any model,
Crossref or TS4NFDI call. Identifiers are fixtures in a 9000000 range, not
real terms, and the paper is synthetic.
"""
from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

from apps.interstitial.engine import model_support as support

SECTIONS = [
    dict(index=0, heading="Restoring a coastal dune", section=None, inherited=False, role="title",
         characters=30, words=5, depth=1, include=True),
    dict(index=1, heading="Methods", section="methods", inherited=False, role="body", characters=600,
         words=100, depth=1, include=True),
    dict(index=2, heading="Results", section="results", inherited=False, role="body", characters=600,
         words=100, depth=1, include=True),
    dict(index=3, heading="Discussion", section="discussion", inherited=False, role="body", characters=600,
         words=100, depth=1, include=True),
]
SOURCE = {"version": "camo-source-document/1",
          "record": {"doi": "10.9999/fixture.dune", "title": "Restoring a coastal dune (fixture)",
                     "authors": ["A. Fixture", "B. Fixture"], "year": 2019, "journal": "Journal of Fixtures"},
          "provenance": {"doi": {"source": "crossref"}, "title": {"source": "crossref"},
                         "authors": {"source": "crossref"}, "year": {"source": "crossref"},
                         "journal": {"source": "crossref"}},
          "article": {}, "crossref": {"matched_on": "doi", "record": {}, "retrievals": []}, "warnings": []}
CAUSAL = ("Planting Ammophila breviligulata increased mean dune height by 0.4 m (95% CI 0.2 to 0.6) "
          "after two growing seasons.")
GUIDANCE = ("Managers should fence new Ammophila breviligulata plantings, because fencing reduces "
            "browsing of the culms.")
NULL = "Fencing did not change the cover of Cakile edentula."
# The fixture article itself. The fake pipeline writes it where docling would
# have written its conversion, so the corpus has a real canonical text to take
# character offsets in and the quotations below are really found in it.
ARTICLE = """# Restoring a coastal dune

## Methods

We planted Ammophila breviligulata in twelve plots on a degraded foredune in
the spring of 2016. Six plots were fenced to exclude deer. Dune height was
measured at the end of each growing season with a laser level.

Cover of Cakile edentula was estimated in the same plots, in quadrats of one
square metre, by two observers working independently.

## Results

{causal} Fenced and unfenced plots did not differ in sand accretion.

{null} Browsing scars were counted on 240 culms.

## Discussion

{guidance} The cost of fencing is recovered within three seasons at this site.

Whether this holds on dunes with heavier deer pressure is unknown, and we did
not test it.
"""


def article_markdown() -> str:
    return ARTICLE.format(causal=CAUSAL, guidance=GUIDANCE, null=NULL)

FINDINGS = [
    {"sentence": CAUSAL, "kind": "result", "topics": ["cause_effect"], "attribution": "authors_data",
     "source_span": {"section": "results", "text": CAUSAL}},
    {"sentence": GUIDANCE, "kind": "guidance", "topics": ["guidance", "cause_effect"],
     "attribution": "authors_claim", "source_span": {"section": "discussion", "text": GUIDANCE}},
    {"sentence": NULL, "kind": "null_result", "topics": ["cause_effect"], "attribution": "authors_data",
     "source_span": {"section": "results", "text": NULL}},
]


class FakeWebPipeline:
    """Conversion and extraction without docling, Crossref or a model."""

    def __init__(self) -> None:
        self.extractions = 0

    def convert(self, directory, progress, conversion="docling+font"):
        from apps.interstitial.engine import corpus
        progress("Converting (fixture)")
        # Where the real pipeline writes its conversion and its canonical text,
        # so the corpus takes real offsets in a text that really holds the
        # fixture's quotations.
        Path(directory).mkdir(parents=True, exist_ok=True)
        corpus.markdown_path(directory, conversion).write_text(article_markdown(), encoding="utf-8")
        corpus.write_canonical(directory, article_markdown())
        return {"citation": "Restoring a coastal dune (fixture)", "converted_with": conversion,
                "sections": copy.deepcopy(SECTIONS), "source_document": copy.deepcopy(SOURCE)}

    def extract_warp(self, directory, profile, progress, include=None, conversion="flat", *,
                     predicate_group, schema=None, prompts=None):
        from apps.interstitial.engine import corpus
        self.extractions += 1
        corpus.write_canonical(directory, article_markdown())
        findings = []
        for index, finding in enumerate(copy.deepcopy(FINDINGS), 1):
            findings.append({**finding, "finding_id": f"f{index}", "original_sentence": finding["sentence"],
                             "review": "pending", "revision": 0, "annotation": None,
                             "checks": {"span_status": "exact", "flags": [], "section": finding["source_span"]["section"]}})
        chosen = [s for s in SECTIONS if include is None or s["index"] in set(include)]
        started = corpus.now()
        return {"findings": findings, "source_document": copy.deepcopy(SOURCE),
                "citation": "Restoring a coastal dune (fixture)",
                "extraction": {"prompt_version": "warp-mode/3#extract", "model": profile,
                               "conversion": conversion, "predicate_group": predicate_group,
                               "call": {"stop_reason": "end_turn", "attempts": 1},
                               "started_at": started, "completed_at": corpus.now(),
                               "characters_sent": len(article_markdown()),
                               "prompt": corpus.prompt_record(
                                   "warp-mode/3#extract", "warp-mode/3", "extract",
                                   "Fixture extraction system prompt.", "Article: {{full_text}}",
                                   {"full_text": article_markdown()},
                                   rendered_user="Article: " + article_markdown()),
                               "sections_synthesized": [dict(index=s["index"], heading=s["heading"])
                                                        for s in chosen]}}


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


class FixtureParser:
    """A dependency parser's shape without a dependency parser.

    Whitespace and punctuation tokenization, a small part-of-speech lexicon, the
    first finite verb as the root, the nominal before it as the subject and the
    nominals after it as the object. It produces structurally valid analyses -
    every field `corpus_parse` records, with real character offsets - so the
    cache, the role mapping, the pattern abstraction and the exports can all be
    tested offline and on every machine.

    Like every other fixture here it is mechanics only. Its tags are not
    linguistics and a run against it says nothing about a sentence; the real
    parser's own behaviour is tested separately, and skipped where spaCy or its
    model is not installed.
    """

    name = "fixture"
    VERBS = {"increased", "enhanced", "reduced", "raised", "lowered", "planted", "fenced",
             "limited", "measured", "counted", "affected", "changed", "thinned", "browsed",
             "is", "was", "were", "had", "did", "reduces", "limits", "increases"}
    AUX = {"was", "were", "is", "are", "be", "been", "being", "did", "do", "does", "have",
           "has", "had"}
    MODALS = {"may", "might", "could", "should", "would", "must", "can", "will", "shall"}
    DETERMINERS = {"the", "a", "an", "this", "that", "these", "those", "its", "their"}
    PREPOSITIONS = {"in", "on", "at", "by", "of", "for", "with", "after", "before", "from",
                    "to", "across", "during", "than"}
    ADVERBS = {"not", "never", "directly", "clearly", "probably", "significantly"}

    def __init__(self, model: str = "fixture-en", version: str = "1") -> None:
        self.model, self.version = model, version

    def available(self) -> bool:
        return True

    def provenance(self) -> dict[str, Any]:
        return {"parser": self.name, "library_version": self.version, "model": self.model,
                "model_version": self.version, "model_name": self.model, "lang": "en",
                "pipeline": ["tokenizer", "tagger", "parser"], "disabled": [],
                "label_scheme": "clearnlp", "analysis_version": "corpus-parse/1",
                "note": "offline fixture parser: mechanics only, never linguistics"}

    def _pos(self, word: str) -> tuple[str, str]:
        low = word.lower()
        if not re.search(r"\w", word):
            return "PUNCT", "."
        if low in self.MODALS:
            return "AUX", "MD"
        if low in self.AUX:
            return "AUX", "VBD"
        if low in self.VERBS:
            return "VERB", "VBD" if low.endswith("ed") else "VBZ"
        if low in self.DETERMINERS:
            return "DET", "DT"
        if low in self.PREPOSITIONS:
            return "ADP", "IN"
        if low in self.ADVERBS:
            return "ADV", "RB"
        if re.fullmatch(r"[\d.,%]+", word):
            return "NUM", "CD"
        if word[:1].isupper():
            return "PROPN", "NNP"
        return "NOUN", "NN"

    def analyse(self, text: str, *, offset: int = 0, unit_id: str = "u") -> dict[str, Any]:
        from apps.interstitial.engine import corpus_parse
        words = [(match.group(0), match.start()) for match in
                 re.finditer(r"\w+(?:[%.\-]\w+)*|[^\w\s]", text)]
        tokens = []
        for index, (word, at) in enumerate(words):
            pos, tag = self._pos(word)
            tokens.append({"i": index, "text": word, "start": at, "end": at + len(word),
                           "pos": pos, "tag": tag,
                           "lemma": re.sub(r"(?<=\w)(ed|s)$", "", word.lower()) or word.lower()})
        root = next((token for token in tokens if token["pos"] == "VERB"), None)
        if root is None:
            root = next((token for token in tokens if token["pos"] in ("NOUN", "PROPN")),
                        tokens[0] if tokens else None)
        for token in tokens:
            if root is None or token["i"] == root["i"]:
                token.update(dep="ROOT", head=token["i"])
                continue
            if token["pos"] == "PUNCT":
                token.update(dep="punct", head=root["i"])
            elif token["text"].lower() == "not":
                token.update(dep="neg", head=root["i"])
            elif token["pos"] == "AUX" and token["tag"] == "MD":
                token.update(dep="aux", head=root["i"])
            elif token["pos"] == "AUX":
                token.update(dep="auxpass" if any(
                    later["pos"] == "VERB" and later["tag"] == "VBD"
                    and later["i"] > token["i"] for later in tokens) else "aux",
                    head=root["i"])
            elif token["pos"] == "DET":
                token.update(dep="det", head=min(token["i"] + 1, len(tokens) - 1))
            elif token["pos"] == "ADP":
                token.update(dep="prep", head=root["i"])
            elif token["pos"] == "ADV":
                token.update(dep="advmod", head=root["i"])
            elif token["i"] < root["i"]:
                before = [t for t in tokens
                          if t["i"] < root["i"] and t["pos"] in ("NOUN", "PROPN")]
                subject = before[-1]["i"] if before else None
                token.update(dep="nsubj" if token["i"] == subject else "compound",
                             head=root["i"] if token["i"] == subject
                             else (subject if subject is not None else root["i"]))
            else:
                nouns = [t for t in tokens if t["i"] > root["i"] and t["pos"] in ("NOUN", "PROPN")]
                last = nouns[-1]["i"] if nouns else token["i"]
                token.update(dep="dobj" if token["i"] == last else "compound",
                             head=root["i"] if token["i"] == last else last)
        passive = any(token["dep"] == "auxpass" for token in tokens)
        for token in tokens:
            if passive and token["dep"] == "nsubj":
                token["dep"] = "nsubjpass"
            token.update(format="corpus-token/1", head_text=tokens[token["head"]]["text"],
                         morph={}, sentence_id=f"{unit_id}#s0", entity=None,
                         is_punct=token["pos"] == "PUNCT", is_stop=False, is_space=False,
                         start=token["start"] + offset, end=token["end"] + offset)
        sentence = {
            "format": "corpus-parse-sentence/1", "sentence_id": f"{unit_id}#s0", "index": 0,
            "start": offset, "end": offset + len(text), "text": text,
            "tokens": [token["i"] for token in tokens],
            "dependency_tree": {"i": root["i"] if root else 0,
                                "text": root["text"] if root else "",
                                "lemma": root["lemma"] if root else "",
                                "pos": root["pos"] if root else "", "dep": "ROOT"},
            "root": {"i": root["i"], "text": root["text"], "lemma": root["lemma"],
                     "pos": root["pos"], "tag": root["tag"], "dep": "ROOT"} if root else {},
            "voice": "passive" if passive else ("active" if any(
                token["dep"].startswith("nsubj") for token in tokens) else "none"),
            "voice_evidence": [], "subjects": [], "objects": [],
            "negation": [{"i": token["i"], "text": token["text"], "lemma": token["lemma"],
                          "dep": token["dep"], "scope_head": token["head"],
                          "scope_head_text": token["head_text"], "scope": []}
                         for token in tokens if token["dep"] == "neg"],
            "modals": [{"i": token["i"], "text": token["text"], "lemma": token["lemma"],
                        "tag": token["tag"], "dep": token["dep"], "head": token["head"],
                        "head_text": token["head_text"]}
                       for token in tokens if token["tag"] == "MD"],
            "conjunctions": [], "coordinated_clauses": [], "conditionals": [],
            "comparatives": [], "noun_phrases": [], "predicate_arguments": [],
            "derived_by": "parser", "validated": False,
        }
        for token in tokens:
            if token["dep"].startswith("nsubj"):
                sentence["subjects"].append({"i": token["i"], "text": token["text"],
                                             "head_text": token["text"],
                                             "lemma": token["lemma"], "pos": token["pos"],
                                             "dep": token["dep"], "head": token["head"],
                                             "tokens": [token["i"]],
                                             "passive": token["dep"] != "nsubj"})
            if token["dep"] in ("dobj", "obj"):
                sentence["objects"].append({"i": token["i"], "text": token["text"],
                                            "head_text": token["text"],
                                            "lemma": token["lemma"], "pos": token["pos"],
                                            "dep": token["dep"], "head": token["head"],
                                            "tokens": [token["i"]], "direct": True})
        if root and (sentence["subjects"] or sentence["objects"]):
            sentence["predicate_arguments"].append({
                "predicate_i": root["i"], "predicate": root["text"],
                "predicate_lemma": root["lemma"], "predicate_pos": root["pos"],
                "predicate_tag": root["tag"], "voice": sentence["voice"],
                "arguments": [{"role": "patient" if subject["passive"] else "agent",
                               "dep": subject["dep"], "reliability": "high", "marker": None,
                               "head_i": subject["i"], "head_lemma": subject["lemma"],
                               "head_pos": subject["pos"], "tokens": [subject["i"]],
                               "text": subject["text"]}
                              for subject in sentence["subjects"]]
                + [{"role": "patient", "dep": obj["dep"], "reliability": "high", "marker": None,
                    "head_i": obj["i"], "head_lemma": obj["lemma"], "head_pos": obj["pos"],
                    "tokens": [obj["i"]], "text": obj["text"]}
                   for obj in sentence["objects"]],
                "derived_by": "parser", "validated": False, "rule": "fixture/1"})
        return {"format": "corpus-parse-analysis/1", "provenance": self.provenance(),
                "parser_key": corpus_parse.parser_key(self.provenance()),
                "text_sha256": __import__("apps.interstitial.engine.corpus_text", fromlist=["text_sha256"]).text_sha256(text),
                "characters": len(text), "offset": offset, "unit_id": unit_id,
                "tokens": tokens, "sentences": [sentence],
                "limitations": ["offline fixture parser: not linguistics"],
                "derived_by": "parser", "validated": False}


def _filler(var, label, kind):
    return {"var": var, "label": label, "definition": label, "kind": kind, "evidence_text": label}


PLANS = {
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
FITS = {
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


def _sentence(user: str) -> str:
    for sentence in PLANS:
        if sentence in user:
            return sentence
    raise KeyError("fixture has no answer for this sentence")


# Semantic alignments for the three fixture sentences, as a model would propose
# them: quotations only, no offsets, and labels that are deliberately a mixed
# bag - a clean copy, a resolved coreference with a second source span, a
# dropped hedge and a role with no source at all - so the resolver and every
# guard have something real to act on offline.
ALIGNMENTS = {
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


CONTROLLED = {
    CAUSAL: "[Planting Ammophila breviligulata] OBSERVED INCREASES [mean dune height] "
            "WHEN [after two growing seasons] AMOUNT [0.4 m (95% CI 0.2 to 0.6)] "
            "ATTRIBUTION [AUTHORS_DATA] .",
    GUIDANCE: "[fencing] MAY PREVENTS [browsing of the culms] "
              "POPULATION [new Ammophila breviligulata plantings] "
              "ATTRIBUTION [AUTHORS_CLAIM] .",
    # Deliberately not a controlled sentence: the offline tests need the path
    # where the grammar refuses what the model wrote.
    NULL: "Fencing had no effect on Cakile edentula cover.",
}


# Judgements for the three fixture sentences, as a judge would return them.
# Deliberately a mixed bag, because the interesting paths are the ones where
# the reply is not clean: the causal sentence is accepted with every criterion
# met; the guidance sentence raises a concern and offers a rewording, so the
# computed verdict is `revise`; the null sentence gets a blocking concern whose
# quotation is NOT in either text it was shown and a self-label of "accept", so
# `quotation_not_found` and the verdict disagreement both fire offline.
JUDGEMENTS = {
    CAUSAL: {
        "verdict": "accept",
        "summary": "fixture: the sentence is the passage, with its interval kept",
        "criteria": [{"criterion": name, "met": "yes", "note": "fixture"}
                     for name in ("supported", "atomic", "standalone", "complete", "hedging",
                                  "attribution", "group_match", "quotation_verbatim")],
        "concerns": [],
    },
    GUIDANCE: {
        "verdict": "revise",
        "summary": "fixture: two claims in one sentence",
        "criteria": [{"criterion": name,
                      "met": "no" if name == "atomic" else "yes", "note": "fixture"}
                     for name in ("supported", "atomic", "standalone", "complete", "hedging",
                                  "attribution", "group_match", "quotation_verbatim")],
        "concerns": [{"criterion": "atomic", "severity": "concern",
                      "note": "the recommendation and its justification are asserted together",
                      "quotation": "because fencing reduces"}],
        "suggested_sentence": "Managers should fence new Ammophila breviligulata plantings.",
    },
    NULL: {
        "verdict": "accept",
        "summary": "fixture: a reply whose own label does not match its severities",
        "criteria": [{"criterion": name,
                      "met": "no" if name == "supported" else "yes", "note": "fixture"}
                     for name in ("supported", "atomic", "standalone", "complete", "hedging",
                                  "attribution", "group_match", "quotation_verbatim")],
        "concerns": [{"criterion": "supported", "severity": "blocking",
                      "note": "the passage reports no test of Cakile edentula cover",
                      "quotation": "no statistical test of Cakile edentula was reported"}],
    },
}

# One judgement of a fit, used for every fixture annotation: the records are
# fixtures, so the only honest concern a fixture judge can raise is about the
# residue, and it raises it at note level.
ANNOTATION_JUDGEMENT = {
    "verdict": "accept",
    "summary": "fixture: the records are a fixture, not an assessment",
    "fit_grade": "agrees",
    "criteria": [{"criterion": name, "met": "unclear" if name == "residue_honest" else "yes",
                  "note": "fixture"}
                 for name in ("says_the_same", "no_overclaim", "negation_and_direction",
                              "placement", "grounding_fits", "residue_honest", "readback",
                              "invented_nothing")],
    "concerns": [{"criterion": "residue_honest", "severity": "note",
                  "note": "fixture: a fixture fit's residue cannot be assessed"}],
}


def mock_caller(fail_fit_for: set[str] | None = None, calls: list[str] | None = None):
    fail_fit_for = fail_fit_for or set()

    def record(stage):
        if calls is not None:
            calls.append(stage)

    def cnl(user):
        record("cnl")
        items = yaml.safe_load(user[user.index("- finding_id:"):])
        return {"sentences": [{"finding_id": item["finding_id"],
                               "controlled_sentence": CONTROLLED.get(
                                   item["interstitial_sentence"], "")}
                              for item in items]}

    def align(user):
        record("align")
        # The prompt hands over a YAML list of items, so the fixture reads it
        # back rather than pattern-matching a wrapped sentence out of the text.
        items = yaml.safe_load(user[user.index("- finding_id:"):])
        out = []
        for item in items:
            for proposal in copy.deepcopy(ALIGNMENTS.get(item["interstitial_sentence"]) or []):
                out.append({"finding_id": item["finding_id"], **proposal})
        return {"alignments": out}

    def ground(user):
        record("ground")
        return copy.deepcopy(PLANS[_sentence(user)])

    def reconcile(user):
        record("reconcile")
        items = json.loads(user)
        rows = []
        for item in items:
            eligible = [c for c in item["candidates"] if not c.get("ineligible")]
            if eligible:
                rows.append({"item_id": item["item_id"], "action": "match", "target_id": eligible[0]["id"],
                             "reason": "fixture match"})
            else:
                rows.append({"item_id": item["item_id"], "action": "hold", "target_id": "", "reason": "none"})
        return {"decisions": rows}

    def route(user):
        record("route")
        return copy.deepcopy(FITS[_sentence(user)][0])

    def fit(user):
        record("fit")
        sentence = _sentence(user)
        if sentence in fail_fit_for:
            raise RuntimeError("fixture endpoint timed out")
        return copy.deepcopy(FITS[sentence][1])

    def judge_extraction(user):
        record("judge_extraction")
        items = yaml.safe_load(user[user.index("- finding_id:"):])
        return {"judgements": [{"finding_id": item["finding_id"],
                                **copy.deepcopy(JUDGEMENTS[item["interstitial_sentence"]])}
                               for item in items
                               if item["interstitial_sentence"] in JUDGEMENTS]}

    def judge_annotation(user):
        record("judge_annotation")
        _sentence(user)  # a fit of a sentence the fixtures do not know is a test bug
        return copy.deepcopy(ANNOTATION_JUDGEMENT)

    return support.MockCaller({"ground": ground, "reconcile": reconcile, "route": route,
                               "fit": fit, "align": align, "cnl": cnl,
                               "judge_extraction": judge_extraction,
                               "judge_annotation": judge_annotation})


# `judge: none` so judging is off unless a test selects a judge: every other
# web test asserts a call sequence, and a judge would add calls to all of them.
MODELS_YAML = """defaults: {extract: fixture, annotate: fixture, judge: none}
models:
  fixture: {label: Fixture model (no calls), backend: openai, base_url: http://127.0.0.1:9/v1, model: fixture-model}
  other: {label: Other fixture, backend: openai, base_url: http://127.0.0.1:9/v1, model: other-model}
"""


def make_app(data_dir: Path, models_path: Path | None = None, **overrides):
    from apps.interstitial.engine import warp_pipeline
    from tests.interstitial.harness import create_app
    if models_path is None:
        models_path = Path(data_dir) / "models.yaml"
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        models_path.write_text(MODELS_YAML, encoding="utf-8")
    calls: list[str] = overrides.pop("calls", [])
    fail = overrides.pop("fail_fit_for", set())
    gateway_fail = overrides.pop("gateway_fail", False)
    options = dict(data_dir=data_dir, model_path=models_path, pipeline=FakeWebPipeline(),
                   warp=warp_pipeline.WarpPipeline(),
                   caller_factory=lambda profile, step: mock_caller(fail, calls),
                   gateway_factory=lambda directory: FakeGateway(gateway_fail),
                   parser_factory=FixtureParser, reviewer="Fixture Reviewer")
    options.update(overrides)
    return create_app(**options)


def serve(port: int = 5050) -> None:
    """The real interface on fixture data, for a manual browser review."""
    import tempfile

    from waitress import serve as waitress_serve
    data = Path(tempfile.mkdtemp(prefix="warp-fixture-"))
    app = make_app(data)
    print(f"Fixture interface (no model or network calls) on http://127.0.0.1:{port}; data in {data}",
          flush=True)
    waitress_serve(app, host="127.0.0.1", port=port, threads=4)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "serve":
        serve(int(sys.argv[2]) if len(sys.argv) > 2 else 5050)
    else:
        print(__doc__)
