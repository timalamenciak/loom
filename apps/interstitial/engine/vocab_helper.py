#!/usr/bin/env python3
"""PDFs/findings -> reconciled concepts -> reviewed EcoSKOS TSV updates.

Run --help or read VOCAB_HELPER.md. Model calls reuse schema_test_support.
The authoritative TSV is modified ONLY by apply, after preview and validation.
"""
from __future__ import annotations

import argparse
import copy
import csv
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from apps.interstitial.engine import vocab_prompts as prompts
from apps.interstitial.engine import vocab_sources as sources_module
from apps.interstitial.engine.vocab_sources import (
    HttpCache,
    LookupError,
    Sources,
    digest,
    normalize,
    rank,
    write_json,
)

# A retrieved ontology record this close to the concept's own name takes
# precedence over a Wikidata item for the same concept.
PRECEDENCE_FLOOR = .90
# The actions whose `broader` reaches the vocabulary; on the others the field is
# unused and a stray value is cleared rather than held.
BROADER_ACTIONS = ("new", "merge", "map", "repair")
# The actions whose `synonyms` reach the vocabulary. An external match records
# only the target ID, so its synonyms are inert.
SYNONYM_ACTIONS = ("new", "reuse", "synonym", "merge")

HERE = Path(__file__).resolve().parent
# The CAMO checkout the vocabulary stages read. $CAMO_REPO overrides the
# default, so a second workstation needs no edit to a tracked file, and
# --repo overrides both. Read when asked rather than at import, so setting it
# takes effect in the same process.
CAMO_REPO_ENV = "CAMO_REPO"
DEFAULT_REPO_FALLBACK = Path("~/Documents/RacoonLab/repos/causalmosaic")


def default_repo() -> Path:
    """Where to look for the CAMO checkout when --repo is not given.

    A `~` that cannot be expanded -- no home in the environment, which a test
    that clears it has -- is left as written rather than raised. This is only
    the default for an argument the caller can always pass, so it must not be
    able to stop the parser from being built.
    """
    named = (os.environ.get(CAMO_REPO_ENV) or "").strip()
    path = Path(named or DEFAULT_REPO_FALLBACK)
    try:
        return path.expanduser()
    except RuntimeError:
        return path


REVIEW_FIELDS = ["candidate_id", "decision", "action", "target_id", "label", "definition",
                 "broader", "synonyms", "kind", "occurrences", "papers", "reusable",
                 "reason", "source", "example_usage", "blocked", "mapping_type"]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def builder(repo):
    path = Path(repo) / "vocab/build_vocab.py"
    spec = importlib.util.spec_from_file_location("ecoskos_builder", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def table_text(rows, fields):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def read_table(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def atomic_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                     delete=False, suffix=".tmp") as stream:
        temp = Path(stream.name)
        stream.write(text)
    try:
        for attempt in range(5):
            try:
                temp.replace(path)
                break
            except PermissionError as exc:
                if attempt == 4:
                    raise PermissionError(
                        f"Cannot replace {path}. Close any application holding the file "
                        "(for example Excel), check write permissions, and rerun the "
                        "same command. Saved model and lookup caches will be reused."
                    ) from exc
                time.sleep(0.25 * 2 ** attempt)
    finally:
        temp.unlink(missing_ok=True)


def make_caller(args):
    from apps.interstitial.engine import schema_test_support as support
    settings = dict(model=args.model, max_tokens=args.max_tokens, temperature=args.temperature,
                    structured=True, verbose=False)
    # timeout=None leaves the SDK's own default in place.
    extra = {"timeout": args.timeout} if getattr(args, "timeout", None) else {}
    if args.base_url:
        import openai
        key = ("ollama" if args.backend == "ollama" else os.environ.get(args.api_key_env))
        if not key:
            raise ValueError(f"Set {args.api_key_env} for --base-url")
        return support.OpenAICompatCaller(
            client=openai.OpenAI(base_url=args.base_url, api_key=key, **extra),
            thinking=args.thinking, backend=args.backend, **settings)
    import anthropic
    return support.ModelCaller(client=anthropic.Anthropic(**extra), effort=args.effort, **settings)


class Model:
    def __init__(self, args, caller=None):
        self.args, self.caller = args, caller

    def call(self, stage, system, data, schema):
        key = digest([prompts.VERSION, stage, system, data, schema, self.args.model,
                      self.args.base_url, self.args.effort, self.args.max_tokens,
                      self.args.backend, self.args.thinking, self.args.temperature])
        path = self.args.out / "model_cache" / (key + ".json")
        if path.exists():
            return read_json(path)["result"]
        if self.args.offline:
            raise ValueError("Model result not cached; offline mode cannot make model calls")
        if self.caller is None:
            self.caller = make_caller(self.args)
        from apps.interstitial.engine import schema_test_support as support
        try:
            result, info = self.caller.call("vocab_" + stage, support.with_output_schema(system, schema),
                                           json.dumps(data, ensure_ascii=False), schema)
        except Exception as exc:
            raise RuntimeError(f"Model call failed during {stage}: {exc}") from exc
        write_json(path, {"result": result, "usage": info, "model": self.args.model,
                          "prompt_version": prompts.VERSION})
        return result


def load_findings(path):
    data = read_json(path)
    findings = data.get("findings", data.get("claims"))
    if findings is None:
        raise ValueError(f"Expected claims/findings JSON: {path}")
    meta = data.get("metadata", {})
    paper = data.get("paper", {}).get("paper_id") or meta.get("source_pdf") or str(path.resolve())
    citation = data.get("citation") or meta.get("article_title") or paper
    fits_path = path.with_name(path.name.replace(".findings.json", ".fits.json"))
    fits = {}
    if fits_path != path and fits_path.exists():
        fits = {f["finding_id"]: f.get("camo_record") for f in read_json(fits_path).get("fits", [])}
    results = []
    for finding in findings:
        checks = finding.get("checks", finding.get("validation", {}))
        if checks.get("excluded") or checks.get("errors"):
            continue
        if checks.get("span_status") not in ("exact", "fuzzy"):
            continue
        results.append({"paper": paper, "source": citation,
                        "finding_id": finding.get("finding_id", finding.get("claim_id")),
                        "sentence": finding["sentence"], "source_span": finding["source_span"],
                        "checks": checks, "fit_hint": fits.get(finding.get("finding_id")),
                        "input_file": str(path.resolve())})
    return results


def extract_pdf(path, args, model):
    from apps.interstitial.engine import schema_test_support as support
    from apps.interstitial.engine.extract_findings import (
        build_article_text,
        convert_pdf,
        section_of_span,
        section_spans,
        split_sections,
        split_sentences,
        verify_span,
    )
    key = digest(path.read_bytes())
    folder = args.out / "extractions" / key
    folder.mkdir(parents=True, exist_ok=True)
    result_path = folder / "findings.json"
    # The content hash avoids same-name collisions and stale conversion reuse.
    text = convert_pdf(path, folder / "article.docling.md")
    prompt = support.parse_prompts(HERE / "schema_test_mode_prompts.md").stages[1]
    # Use stage 1's schema-agnostic extraction contract; no fitting/gap grading.
    data = model.call("extract", prompt.system,
                      {"citation": path.name, "full_text": build_article_text(split_sections(text), False)},
                      prompt.schema)
    spans = section_spans(text)
    for i, finding in enumerate(data["findings"], 1):
        quote = finding["source_span"]["text"]
        from apps.interstitial.engine.extract_findings import (
            normalize as span_normalize,
        )
        status, ratio = verify_span(quote, span_normalize(text), [span_normalize(s) for s in split_sentences(text)])
        section = section_of_span(quote, text, spans) or finding["source_span"]["section"]
        finding["finding_id"] = finding.get("finding_id") or f"f{i}"
        finding["checks"] = {"span_status": status, "span_match_ratio": ratio,
                             "excluded": "section_not_in_scope" if section not in
                             ("results", "discussion", "conclusion") else ""}
    write_json(result_path, {"paper": {"paper_id": key}, "citation": path.name,
                            "metadata": {"source_pdf": str(path.resolve()), "sha256": key}, **data})
    return load_findings(result_path)


def collect(args, model):
    files = []
    for raw in args.inputs:
        path = Path(raw).resolve()
        if path.is_dir():
            if (path / "papers").is_dir():
                files.extend(sorted((path / "papers").glob("*.findings.json")))
            else:
                files.extend(sorted(p for p in (path.rglob("*") if args.recursive else path.iterdir())
                                    if p.is_file() and p.suffix.lower() == ".pdf"))
        elif path.is_file():
            files.append(path)
        else:
            raise ValueError(f"Input does not exist: {path}")
    if not files:
        raise ValueError("No PDFs or findings found")
    seen, findings = set(), []
    for path in files:
        key = digest(path.read_bytes())
        if key in seen:
            continue
        seen.add(key)
        print(f"Reading {path.name}", flush=True)
        findings.extend(extract_pdf(path, args, model) if path.suffix.lower() == ".pdf" else load_findings(path))
    # A repeated run or repeated finding is not evidence of concept reuse.
    unique = {(f["paper"], f["finding_id"], f["sentence"]): f for f in findings}
    return list(unique.values())[:args.limit] if args.limit else list(unique.values())


def forms(word):
    """Singular/plural variants of one word, so a match survives "lengths"/"length"."""
    variants = {word, word + "s"}
    for suffix in ("es", "s"):
        if word.endswith(suffix) and len(word) > len(suffix) + 1:
            variants.add(word[: -len(suffix)])
    return variants


def words(text):
    """Word tokens without the punctuation that would otherwise hide "lengths."."""
    return re.findall(r"\w+", text)


def evidence_status(evidence, finding):
    """Grade a concept's evidence_text against the finding it was drawn from.

    "exact" is a normalized substring. "distributed" covers a concept the model
    correctly un-distributed out of a coordination - "antennule length" drawn
    from "antennule and carapace lengths" - where every word is present but not
    contiguous. "" means the evidence is not in the finding at all, which is the
    fabrication this check exists to catch.
    """
    needle = normalize(evidence or "")
    if not needle:
        return ""
    texts = [t for t in (normalize(finding["sentence"]),
                         normalize(finding["source_span"]["text"])) if t]
    if any(needle in text for text in texts):
        return "exact"
    for text in texts:
        present = set().union(*(forms(token) for token in words(text)), set())
        if all(forms(token) & present for token in words(needle)):
            return "distributed"
    return ""


# Head nouns of a measured attribute, and the organism groups that were being
# folded into them. "bird total abundance" is a composite node: the attribute
# belongs in measured_attribute and the organism in applied_to.entity_term.
# Words that merely qualify a measurement ("total", "species", "relative") are
# not organisms and leave an attribute label intact.
ATTRIBUTE_HEADS = {
    "abundance", "richness", "diversity", "density", "cover", "biomass", "cover index",
    "survival", "mortality", "growth", "recruitment", "establishment", "composition",
    "occupancy", "count", "counts", "frequency", "height", "length", "mass", "yield",
    "productivity", "evenness", "dominance", "colonisation", "colonization",
}
# Words that qualify the measurement itself. They stay with the attribute, so
# "species richness" and "relative abundance" are not composites.
ATTRIBUTE_QUALIFIERS = {
    "total", "relative", "mean", "average", "median", "effective", "species",
    "taxonomic", "overall", "final", "initial", "maximum", "minimum", "percent",
    "percentage", "proportional", "proportion", "absolute", "estimated", "annual",
    "cumulative", "net", "gross", "per",
}
ORGANISM_GROUPS = {
    "bird", "birds", "songbird", "songbirds", "passerine", "passerines", "waterfowl",
    "plant", "plants", "vegetation", "tree", "trees", "sapling", "saplings", "seedling",
    "seedlings", "shrub", "shrubs", "forb", "forbs", "graminoid", "graminoids", "grass",
    "grasses", "sedge", "sedges", "legume", "legumes", "conifer", "conifers",
    "coniferous", "deciduous", "hardwood", "hardwoods", "moss", "mosses", "bryophyte",
    "bryophytes", "lichen", "lichens", "fern", "ferns", "pteridophyte", "pteridophytes",
    "invertebrate", "invertebrates", "macroinvertebrate", "macroinvertebrates",
    "zooplankton", "phytoplankton", "cladoceran", "cladocerans", "copepod", "copepods",
    "insect", "insects", "beetle", "beetles", "fish", "fishes", "mammal", "mammals",
    "amphibian", "amphibians", "ungulate", "ungulates", "microbe", "microbes",
    "microbial", "fungal", "fungi", "algae", "algal", "weed", "weeds",
}


def composite_split(concept):
    """An attribute label carrying the organism it was measured on, or None.

    Returns (attribute, entity) when a quality or process label ends in a
    measured-attribute head noun and an organism group qualifies it, as in
    "bird total abundance" -> ("total abundance", "bird") and "woody plant
    cover" -> ("cover", "woody plant"). Measurement qualifiers stay with the
    attribute, so "relative abundance" and "species richness" are not splits.
    Both halves are spans of the label itself; nothing is invented. The caller
    holds the row with the split named, so a curator re-decomposes it rather
    than the pipeline writing a composite concept into the vocabulary.
    """
    if concept["kind"] not in ("quality", "process"):
        return None
    parts = concept["label"].split()
    tokens = [normalize(part) for part in parts]
    for size in (2, 1):
        if len(tokens) <= size or " ".join(tokens[-size:]) not in ATTRIBUTE_HEADS:
            continue
        head, modifiers = parts[-size:], list(zip(parts[:-size], tokens[:-size]))
        if not any(token in ORGANISM_GROUPS for _, token in modifiers):
            return None
        qualifiers = [part for part, token in modifiers if token in ATTRIBUTE_QUALIFIERS]
        entity = [part for part, token in modifiers if token not in ATTRIBUTE_QUALIFIERS]
        return " ".join(qualifiers + head), " ".join(entity)
    return None


def group_concepts(concepts):
    grouped = {}
    for concept in concepts:
        # Definition is part of identity: homonyms must not be silently merged.
        key = digest([normalize(concept["label"]), concept["kind"], normalize(concept["definition"]),
                      concept.get("existing_id")])[:20]
        if key not in grouped:
            grouped[key] = {**concept, "candidate_id": key, "occurrences": []}
        for occurrence in concept["occurrences"]:
            if occurrence not in grouped[key]["occurrences"]:
                grouped[key]["occurrences"].append(occurrence)
        grouped[key]["synonyms"] = list(dict.fromkeys(grouped[key]["synonyms"] + concept["synonyms"]))
    return list(grouped.values())


def close_ontology_candidates(concept, search):
    """Retrieved ontology records that closely match the concept's own names.

    Used to enforce source precedence after the fact: a Wikidata match is not
    acceptable while one of these is on the table, and a taxon held with its
    NCBITaxon record in hand is a decision a curator needs to see.
    """
    names = [n for n in [concept["label"], *concept.get("synonyms", [])] if n.strip()]
    close = []
    for candidate in search["candidates"]:
        # Derive the tier when a stored proposal predates it, rather than
        # assuming an untiered record is an ontology one.
        tier = candidate.get("source_tier")
        if tier is None:
            tier = sources_module.TIERS.get(candidate.get("provider"),
                                            sources_module.TIERS["ols"])
        if tier > sources_module.TIERS["ols"] or candidate["id"].startswith("wd:"):
            continue
        if candidate.get("provider") == "ecoskos" and candidate.get("status") in (
                "deprecated", "mapped"):
            continue
        if candidate.get("obsolete"):
            continue
        if candidate.get("identifier_match") or max(
                (rank(name, candidate.get("label", ""), candidate.get("synonyms", ()))
                 for name in names), default=0) >= PRECEDENCE_FLOOR:
            close.append(candidate)
    return close


def guard_decision(concept, decision, search):
    decision = dict(decision)
    candidates = {c["id"]: c for c in search["candidates"]}
    problems = []
    action = decision["action"]
    target = candidates.get(decision["target_id"])
    parent = candidates.get(decision["broader"])
    # Source precedence is policy, not a preference the model may trade away.
    # Wikidata is a fallback for concepts no ontology covers; it is never a
    # parent in the EcoSKOS hierarchy and never preferred to a retrieved
    # ontology record for the same concept. An audited existing term keeps its
    # parent through map and merge, so its broader is live whatever action the
    # model chose.
    if action in BROADER_ACTIONS or concept.get("existing_id"):
        if decision["broader"].startswith("wd:"):
            problems.append("broader must be an EcoSKOS, OBO or ELMO concept, not Wikidata")
    elif decision["broader"]:
        # An unused field the prompt asks to leave empty is not worth a hold.
        decision["broader"] = ""
    if action == "match" and decision["target_id"].startswith("wd:"):
        # The prompt requires the reason to name the ontology candidates that
        # were rejected. An unexplained precedence inversion is held; an
        # explained one goes to review on the curator's terms.
        close = close_ontology_candidates(concept, search)
        if close and not any(c["id"] in decision["reason"] for c in close):
            problems.append("Ontology record available and not addressed in the reason; "
                            "Wikidata is a fallback only: " +
                            ", ".join(f"{c['id']} ({c.get('label', '')})" for c in close[:4]))
    if concept["kind"] == "taxon" and action == "hold":
        taxonomy = [c for c in close_ontology_candidates(concept, search)
                    if c["id"].startswith("NCBITaxon:")]
        if taxonomy:
            problems.append("Held although NCBITaxon records were retrieved: " +
                            ", ".join(f"{c['id']} ({c.get('label', '')})" for c in taxonomy[:4]))
    split = composite_split(concept)
    if split and action != "hold":
        problems.append("Composite label: decompose into '%s' (measured_attribute) and "
                        "'%s' (applied_to.entity_term)" % split)
    if action in ("reuse", "synonym", "match"):
        if not target or target.get("obsolete") or target.get("status") == "deprecated":
            problems.append("Target must be a retrieved, active record")
        elif action in ("reuse", "synonym") and (target.get("provider") != "ecoskos"
                                                  or target.get("status") == "mapped"):
            problems.append("Reuse/synonym target must be an active, unmapped EcoSKOS concept")
        elif action == "match" and target.get("provider") == "ecoskos":
            problems.append("External match cannot point to EcoSKOS")
    if action == "new":
        if concept["kind"] == "taxon":
            problems.append("Taxa cannot become EcoSKOS concepts")
        if search["errors"]:
            problems.append("Incomplete lookup; cannot establish a vocabulary gap")
        if not parent or parent.get("obsolete") or parent.get("status") in ("deprecated", "mapped"):
            problems.append("A retrieved active broader concept is required")
        if not decision["definition"].strip():
            problems.append("Definition is required")
    allowed = {normalize(s) for s in [concept["label"], *concept["synonyms"]]}
    if action in ("reuse", "synonym", "match") and target:
        # Repeating the selected record's documented names is harmless. The
        # model often echoes them when explaining a match, and only reuse,
        # synonym and merge ever write these names into EcoSKOS.
        allowed.update(normalize(s) for s in [target.get("label", ""), *target.get("synonyms", [])])
    if action in SYNONYM_ACTIONS or concept.get("existing_id"):
        if any(normalize(s) not in allowed for s in decision["synonyms"]):
            problems.append("Suggested synonym not present in extracted labels")
    elif decision["synonyms"]:
        # An external match never writes synonyms, so an invented one is not
        # worth discarding a correct ontology match over; it was costing
        # PCO:0000010 for "richness" over an unsupported "species richness".
        # The model's suggestion stays in the proposal for audit, and the field
        # is cleared so a later action change cannot smuggle it into EcoSKOS.
        decision["synonyms"] = []
    if problems:
        decision["action"] = "hold"
        decision["reason"] += "; " + "; ".join(problems)
    return decision, problems


def batch_results(model, stage, system, items, item_schema):
    """Require exactly one response per input; never silently drop a batch item."""
    schema = prompts.obj({"results": {"type": "array", "items": prompts.obj({
        "item_id": prompts.TEXT, "result": item_schema})}})
    payload = model.call(stage, system +
        "\nProcess each item independently. Return exactly one result per item_id. "
        "Compare peer concepts too: hold possible duplicate new concepts for review.",
        {"items": [{"item_id": str(i), "input": item} for i, item in enumerate(items)]}, schema)
    results = payload["results"]
    ids = [r["item_id"] for r in results]
    if len(ids) != len(items) or set(ids) != {str(i) for i in range(len(items))}:
        raise ValueError(f"{stage}: missing, duplicate or unknown batch item_id")
    indexed = {r["item_id"]: r["result"] for r in results}
    return [indexed[str(i)] for i in range(len(items))]


def decompose_findings(findings, args, model):
    if not getattr(args, "terms_only", False):
        from apps.interstitial.engine.camo_digest import build_digest
        system = prompts.DECOMPOSE + "\n" + build_digest(args.repo / "causalmosaic.yaml")
        for finding in findings:
            yield finding, model.call("concepts", system, finding, prompts.DECOMPOSE_SCHEMA)
        return
    # No schema digest, fitted records or per-finding model round trips.
    system = prompts.DECOMPOSE.replace("Follow the supplied CAMO schema digest. ", "")
    for start in range(0, len(findings), args.term_batch_size):
        batch = findings[start:start + args.term_batch_size]
        inputs = [{"sentence": f["sentence"], "source_span": f["source_span"]} for f in batch]
        results = batch_results(model, "concepts_batch", system, inputs, prompts.DECOMPOSE_SCHEMA)
        yield from zip(batch, results)


def reconcile_concepts(concepts, args, model, sources):
    size = args.term_batch_size if getattr(args, "terms_only", False) else 1
    for start in range(0, len(concepts), size):
        batch = concepts[start:start + size]
        searches = [sources.search(c) for c in batch]
        for concept, search in zip(batch, searches):
            search["candidates"] = [c for c in search["candidates"]
                                    if c["id"] != concept.get("existing_id")]
        inputs = [{"concept": c, **search} for c, search in zip(batch, searches)]
        if getattr(args, "terms_only", False):
            decisions = batch_results(model, "reconcile_batch", prompts.RECONCILE,
                                      inputs, prompts.DECISION_SCHEMA)
        else:
            decisions = [model.call("reconcile", prompts.RECONCILE, inputs[0], prompts.DECISION_SCHEMA)]
        for concept, search, decision in zip(batch, searches, decisions):
            # The caller inserts accepted draft proposals between yields. Search
            # the entire current local index again, including earlier batch peers.
            if decision["action"] == "new":
                names = {normalize(n) for n in [concept["label"], *concept["synonyms"],
                                               *decision["synonyms"]] if n.strip()}
                collisions = [t for t in sources.local.values()
                              if t["id"] != concept.get("existing_id") and names &
                              {normalize(n) for n in [t["label"], *t.get("synonyms", [])]}]
                if collisions:
                    known = {t["id"] for t in search["candidates"]}
                    search["candidates"].extend(t for t in collisions if t["id"] not in known)
                    decision = dict(decision, action="hold", reason=decision["reason"] +
                        "; Local label/synonym collision: " + ", ".join(t["id"] for t in collisions))
            yield concept, search, decision


def run(args, caller=None):
    args.out.mkdir(parents=True, exist_ok=True)
    module = builder(args.repo)
    source = args.repo / "vocab/ecoskos_terms.tsv"
    terms, errors = module.read_terms(source)
    if errors:
        raise ValueError("; ".join(errors))
    prefixes = module.load_prefixes(args.repo / "causalmosaic.yaml")
    baseline_errors, warnings = module.validate(terms, prefixes)
    if baseline_errors:
        print(f"Preflight: {len(baseline_errors)} existing vocabulary errors. Reconciliation can run; apply needs repairs.", flush=True)
    model = Model(args, caller=caller)
    if args.audit_existing:
        concepts = []
        for term in terms:
            if term.status in ("mapped", "deprecated"):
                continue
            result = model.call("audit_classify", prompts.DECOMPOSE +
                                "\nClassify this existing vocabulary concept. Return exactly one concept,"
                                " preserving its meaning; parent_query should search for its genus.",
                                {"sentence": term.definition, "source_span": {"text": term.definition}},
                                prompts.DECOMPOSE_SCHEMA)
            if len(result["concepts"]) != 1:
                raise ValueError("Audit requires exactly one concept for " + term.id)
            concept = result["concepts"][0]
            concept.update(label=term.label, definition=term.definition, synonyms=term.synonyms,
                           existing_id=term.id, occurrences=[{"paper": "existing-vocabulary", "source": term.source,
                           "finding_id": term.id, "sentence": term.example_usage or term.definition,
                           "source_span": {"text": term.definition}}])
            concepts.append(concept)
    elif args.concepts:
        concepts = read_json(args.concepts)
        if not isinstance(concepts, list):
            raise ValueError("--concepts expects a JSON array of concepts with occurrences")
        import jsonschema
        for concept in concepts:
            jsonschema.validate({k: concept[k] for k in prompts.CONCEPT["required"]}, prompts.CONCEPT)
            if not concept.get("occurrences"):
                raise ValueError("Every concept needs source occurrences")
    else:
        findings = collect(args, model)
        write_json(args.out / "findings.json", {"findings": findings})
        concepts, ungrounded = [], []
        for i, (finding, result) in enumerate(decompose_findings(findings, args, model), 1):
            print(f"Decomposing {i}/{len(findings)}", flush=True)
            for concept in result["concepts"]:
                status = evidence_status(concept["evidence_text"], finding)
                if not status:
                    # One ungrounded concept is not worth losing the whole corpus
                    # over. Hold it for a person, the way guard_decision holds a
                    # bad decision, and keep decomposing.
                    ungrounded.append({"paper": finding["paper"], "finding_id": finding["finding_id"],
                                       "label": concept["label"],
                                       "evidence_text": concept["evidence_text"],
                                       "sentence": finding["sentence"]})
                    continue
                concept["evidence_status"] = status
                split = composite_split(concept)
                if split:
                    # Recorded, not rewritten: splitting the label here would
                    # invent two decompositions a person never checked.
                    concept["composite"] = {"measured_attribute": split[0],
                                            "applied_to_entity_term": split[1]}
                concept["occurrences"] = [{k: finding[k] for k in
                                           ("paper", "source", "finding_id", "sentence", "source_span")}]
                concepts.append(concept)
        write_json(args.out / "ungrounded_concepts.json", ungrounded)
        if ungrounded:
            print(f"Held {len(ungrounded)} concept(s) whose evidence is not in the finding; "
                  "they are in ungrounded_concepts.json and are not proposed.", flush=True)
    concepts = group_concepts(concepts)
    write_json(args.out / "concepts.json", concepts)
    atomic_text(args.out / "concepts.jsonl", "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in concepts))
    http = HttpCache(args.out / "http_cache", args.offline, args.refresh_lookups)
    sources = Sources(http, prefixes, terms, args.elmo)
    proposals, review = [], []
    old = {r["candidate_id"]: r for r in read_table(args.out / "review.tsv")} if (args.out / "review.tsv").exists() else {}
    manifest = {"version": prompts.VERSION, "repo": str(args.repo), "complete": False,
                "mode": "terms-only" if getattr(args, "terms_only", False) else "standard",
                "term_batch_size": getattr(args, "term_batch_size", 1),
                "source_sha256": digest(source.read_bytes()),
                "schema_sha256": digest((args.repo / "causalmosaic.yaml").read_bytes()),
                "baseline_errors": baseline_errors, "baseline_warnings": warnings,
                "candidate_ids": [c["candidate_id"] for c in concepts], "model": args.model,
                "base_url": args.base_url, "backend": args.backend, "thinking": args.thinking,
                "elmo": str(args.elmo) if args.elmo else None}
    write_json(args.out / "run.json", manifest)
    try:
        for i, (concept, search, decision) in enumerate(
                reconcile_concepts(concepts, args, model, sources), 1):
            print(f"Reconciling {i}/{len(concepts)}: {concept['label']}", flush=True)
            decision, blocked = guard_decision(concept, decision, search)
            if concept.get("existing_id") and decision["action"] == "new":
                decision["action"] = "repair"
                decision["target_id"] = concept["existing_id"]
            elif concept.get("existing_id") and decision["action"] == "match":
                # An audit proposes an upstream mapping but never deletes the local ID.
                decision["action"] = "map"
            elif concept.get("existing_id") and decision["action"] in ("reuse", "synonym"):
                decision["action"] = "merge"
            proposal = {"concept": concept, "search": search, "suggestion": decision, "blocked": blocked}
            proposals.append(proposal)
            occurrences = concept["occurrences"]
            row = dict(candidate_id=concept["candidate_id"], decision="pending", **decision,
                       label=concept["label"], kind=concept["kind"], occurrences=len(occurrences),
                       papers=len({o["paper"] for o in occurrences}), reusable="",
                       source=" | ".join(dict.fromkeys(o["source"] for o in occurrences)),
                       example_usage=occurrences[0]["sentence"], blocked="; ".join(blocked),
                       mapping_type="exact" if decision["action"] == "map" else "")
            row["synonyms"] = "|".join(decision["synonyms"])
            # Keep decisions only when the original proposal is identical.
            prior = old.get(row["candidate_id"])
            proposal_path = args.out / "proposals" / (row["candidate_id"] + ".json")
            if prior and proposal_path.exists() and read_json(proposal_path) == proposal:
                row = prior
            write_json(proposal_path, proposal)
            review.append(row)
            done = {r["candidate_id"] for r in review}
            remainder = [old[c["candidate_id"]] for c in concepts
                         if c["candidate_id"] in old and c["candidate_id"] not in done]
            atomic_text(args.out / "review.tsv", table_text(review + remainder, REVIEW_FIELDS))
            if decision["action"] == "new":
                sources.local["draft:" + concept["candidate_id"]] = {
                    "id": "draft:" + concept["candidate_id"], "provider": "ecoskos", "status": "proposed",
                    "label": concept["label"], "definition": decision["definition"],
                    "synonyms": decision["synonyms"], "broader": decision["broader"]}
    finally:
        atomic_text(args.out / "search_log.jsonl", "".join(json.dumps(x) + "\n" for x in http.log))
    atomic_text(args.out / "review.tsv", table_text(review, REVIEW_FIELDS))
    write_json(args.out / "run.json", {**manifest, "complete": True})
    atomic_text(args.out / "matches.tsv", table_text([r for r in review if r["action"] in
                ("match", "reuse", "synonym")], REVIEW_FIELDS))
    print(f"Wrote {len(review)} review rows to {args.out / 'review.tsv'}")
    if baseline_errors:
        print(f"Existing vocabulary has {len(baseline_errors)} errors; see run.json. Apply will require repairs.")
    return 0


def add_unique(current, values):
    seen = {normalize(v) for v in current}
    for value in values:
        value = value.strip()
        if value and normalize(value) not in seen:
            current.append(value)
            seen.add(normalize(value))


def apply(args):
    run_data = read_json(args.out / "run.json")
    if not run_data.get("complete"):
        raise ValueError("Run is incomplete; resume reconciliation before applying")
    repo = Path(run_data["repo"])
    module = builder(repo)
    source = repo / "vocab/ecoskos_terms.tsv"
    ttl = repo / "docs/ecoskos/ecoskos.ttl"
    html = repo / "docs/ecoskos/index.html"
    prefixes = module.load_prefixes(repo / "causalmosaic.yaml")
    if digest((repo / "causalmosaic.yaml").read_bytes()) != run_data["schema_sha256"]:
        raise ValueError("Schema changed; rerun reconciliation before applying")
    rows = read_table(args.out / "review.tsv")
    if len({r["candidate_id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate review candidate IDs")
    if any(r["decision"] not in ("pending", "approve", "reject") for r in rows):
        raise ValueError("decision must be pending, approve or reject")
    receipt_path = args.out / "applied.json"
    receipt = read_json(receipt_path) if receipt_path.exists() else {"decisions": {}, "ids": {}}
    accepted = [r for r in rows if r["decision"] == "approve"]
    accepted = [r for r in accepted if receipt["decisions"].get(r["candidate_id"]) != digest(r)]
    if not accepted:
        print("No unapplied approved rows.")
        return 0
    sources = Sources(HttpCache(args.out / "http_cache", args.offline), prefixes, [], run_data.get("elmo"))
    # Lock prevents two helper writers allocating the same ID. A final content
    # check also detects edits made by applications which do not honor the lock.
    lock = source.with_suffix(".tsv.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise ValueError(f"Vocabulary lock exists: {lock}; check for another running apply") from exc
    os.close(fd)
    try:
        original = source.read_bytes()
        expected_hash = receipt.get("source_sha256", run_data["source_sha256"])
        if any(r["action"] == "new" for r in accepted) and digest(original) != expected_hash:
            raise ValueError("Vocabulary changed since reconciliation; rerun before creating new terms")
        terms, errors = module.read_terms(source)
        if errors:
            raise ValueError("; ".join(errors))
        terms = copy.deepcopy(terms)
        sources.local = Sources(sources.http, prefixes, terms).local
        by_id = {t.id: t for t in terms}
        changes, ids = [], dict(receipt["ids"])
        next_number = int(module.next_id(terms, ttl).split(":")[1])
        for row in accepted:
            cid = row["candidate_id"]
            if cid not in run_data["candidate_ids"]:
                raise ValueError("Unknown candidate ID: " + cid)
            proposal = read_json(args.out / "proposals" / (cid + ".json"))
            concept = proposal["concept"]
            action = row["action"]
            names = [row["label"], *row["synonyms"].split("|")]
            if row["target_id"].startswith("draft:"):
                draft = row["target_id"].split(":", 1)[1]
                if draft not in ids:
                    raise ValueError("Approve/apply the referenced draft first: " + draft)
                row = dict(row, target_id=ids[draft])
            if action in ("reuse", "synonym", "merge"):
                target = by_id.get(row["target_id"])
                if not target or target.status not in ("proposed", "requested"):
                    raise ValueError("Reuse/synonym requires an active unmapped EcoSKOS ID")
                # Human approval certifies semantic equivalence. Do not overwrite
                # definitions or turn narrow/broad matches into synonymy.
                for name in names:
                    if not name.strip():
                        continue
                    for other in terms:
                        if other.id not in (target.id, concept.get("existing_id") if action == "merge" else None) and normalize(name) in {
                                normalize(n) for n in [other.label, *other.synonyms]}:
                            raise ValueError(f"Synonym collision: {name!r} also belongs to {other.id}")
                add_unique(target.synonyms, [n for n in names if normalize(n) != normalize(target.label)])
                note = f"Vocabulary helper {cid}: {row['source']}; {row['reason']}"
                if note not in target.rationale:
                    target.rationale = (target.rationale + "\n" + note).strip()
                ids[cid] = target.id
                changes.append({"action": "enrich", "id": target.id, "synonyms": target.synonyms})
                if action == "merge":
                    previous = by_id.get(concept.get("existing_id"))
                    if not previous or previous.id == target.id:
                        raise ValueError("Merge requires a distinct audited source term")
                    previous.status, previous.replaced_by = "deprecated", target.id
                    # Kept rows still require a parent. Preserve the old parent
                    # if present; an identical successor is not a broader kind.
                    if row["broader"]:
                        sources.verify(row["broader"])
                        previous.broader = row["broader"]
                    changes.append({"action": "deprecate_duplicate", "id": previous.id, "replaced_by": target.id})
            elif action in ("match", "map"):
                target = sources.verify(row["target_id"])
                if target.get("obsolete") or target.get("provider") == "ecoskos":
                    raise ValueError("Match must be an active external term")
                ids[cid] = target["id"]
                changes.append({"action": "external_match", "id": target["id"]})
                if action == "map":
                    existing = by_id.get(concept.get("existing_id"))
                    if not existing:
                        raise ValueError("Map is only available for an existing-term audit")
                    mapping_type = row.get("mapping_type") or "exact"
                    if mapping_type not in ("exact", "close", "broad", "narrow"):
                        raise ValueError("mapping_type must be exact, close, broad or narrow")
                    existing.status, existing.mapped_to, existing.mapping_type = "mapped", target["id"], mapping_type
                    if row["broader"]:
                        sources.verify(row["broader"])
                        existing.broader = row["broader"]
                    existing.rationale = (existing.rationale + "\n" + row["reason"]).strip()
                    changes.append({"action": "map", "id": existing.id, "mapped_to": target["id"]})
            elif action == "repair":
                target = by_id.get(concept.get("existing_id"))
                if not target or row["target_id"] != target.id:
                    raise ValueError("Repair must refer to the audited existing term")
                parent = sources.verify(row["broader"])
                if parent.get("obsolete") or parent.get("status") in ("mapped", "deprecated"):
                    raise ValueError("Repair parent must be active")
                target.broader = row["broader"]
                target.rationale = (target.rationale + "\n" + row["reason"] + "\nSearches: " +
                                    json.dumps(proposal["search"]["searched"])).strip()
                ids[cid] = target.id
                changes.append({"action": "repair", "id": target.id, "broader": target.broader})
            elif action == "new":
                if concept["kind"] == "taxon" or row["kind"] == "taxon":
                    raise ValueError("Taxa cannot become EcoSKOS terms")
                if proposal["search"]["errors"]:
                    raise ValueError("Lookup was incomplete; rerun with --refresh-lookups before creating terms")
                if len(concept["occurrences"]) < 2 and row["reusable"].lower() != "yes":
                    raise ValueError("Single-occurrence term needs reusable=yes after curator review")
                for name in names:
                    if not name.strip():
                        continue
                    for term in terms:
                        if normalize(name) in {normalize(n) for n in [term.label, *term.synonyms]}:
                            raise ValueError(f"{name!r} already exists on {term.id}; choose reuse/synonym")
                broader = row["broader"]
                if broader.startswith("draft:"):
                    broader = ids.get(broader.split(":", 1)[1], "")
                parent = sources.verify(broader)
                if parent.get("obsolete") or parent.get("status") in ("deprecated", "mapped"):
                    raise ValueError("Parent is retired; choose an active broader term")
                term_id = f"ecoskos:{next_number:07d}"
                next_number += 1
                rationale = row["reason"] + "\nSearches: " + json.dumps(proposal["search"]["searched"], ensure_ascii=False)
                term = module.Term(id=term_id, label=row["label"], definition=row["definition"],
                                   broader=broader, status="proposed", proposed_by=args.proposed_by,
                                   proposed_on=datetime.now().date().isoformat(), source=row["source"],
                                   rationale=rationale, example_usage=row["example_usage"])
                add_unique(term.synonyms, [n for n in names[1:] if normalize(n) != normalize(term.label)])
                terms.append(term)
                by_id[term_id] = term
                sources.local[term_id] = {"id": term_id, "label": term.label, "status": "proposed"}
                ids[cid] = term_id
                changes.append({"action": "new", "id": term_id, "label": term.label})
            else:
                raise ValueError("Approved row must have action reuse, synonym, match, new, repair or map")
        errors, warnings = module.validate(terms, prefixes)
        errors.extend(f"Published ID removed: {i}" for i in module.existing_ids(ttl) - set(by_id))
        if errors:
            raise ValueError("Vocabulary validation failed; nothing written:\n" + "\n".join(errors))
        fields = module.REQUIRED_COLUMNS + module.OPTIONAL_COLUMNS
        term_rows = []
        for term in terms:
            data = asdict(term)
            data["synonyms"] = "|".join(term.synonyms)
            term_rows.append({k: data[k] for k in fields})
        tsv_text = table_text(term_rows, fields)
        ttl_text = module.render_ttl(terms, prefixes)
        html_text = module.render_html(ttl_text)  # also parses generated RDF
        preview = args.out / "preview"
        for filename, text in (("ecoskos_terms.tsv", tsv_text), ("ecoskos.ttl", ttl_text), ("index.html", html_text)):
            atomic_text(preview / filename, text)
        write_json(preview / "changes.json", {"changes": changes, "warnings": warnings,
                   "source_changed_since_run": digest(original) != run_data["source_sha256"]})
        if not args.write:
            print(f"Validated preview: {preview}. Use apply --write to update the repository.")
            return 0
        if source.read_bytes() != original:
            raise ValueError("Vocabulary changed while applying; rerun apply")
        backup = args.out / "backups" / digest(original)
        for path in (source, ttl, html):
            if path.exists():
                backup.mkdir(parents=True, exist_ok=True)
                (backup / path.name).write_bytes(path.read_bytes())
        # All content has been validated before any authoritative file changes.
        before = {p: p.read_bytes() if p.exists() else None for p in (source, ttl, html)}
        try:
            for path, content in ((source, tsv_text), (ttl, ttl_text), (html, html_text)):
                atomic_text(path, content)
            write_json(receipt_path, {"decisions": {**receipt["decisions"], **{r["candidate_id"]: digest(r) for r in accepted}},
                                      "ids": ids, "source_sha256": digest(source.read_bytes())})
        except BaseException:
            for path, content in before.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(content)
            raise
        print(f"Applied {len(accepted)} decisions. Backup: {backup}")
    finally:
        lock.unlink(missing_ok=True)
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Extract, decompose and reconcile; never changes the vocabulary")
    run_parser.add_argument("inputs", nargs="*", help="PDFs, PDF folder, findings/claims JSON or schema-test run")
    run_parser.add_argument("-o", "--out", type=Path, required=True)
    run_parser.add_argument("--repo", type=Path, default=default_repo())
    run_parser.add_argument("--concepts", type=Path, help="Reuse/exported concepts JSON; skip extraction and decomposition")
    run_parser.add_argument("--audit-existing", action="store_true", help="Search upstream for existing active EcoSKOS terms and propose parent repairs/mappings")
    run_parser.add_argument("--terms-only", action="store_true",
                            help="Low-cost vocabulary mode: batch sentences and term reconciliation; no schema evaluation")
    run_parser.add_argument("--term-batch-size", type=int, default=8,
                            help="Items per model call in --terms-only mode (default: 8)")
    run_parser.add_argument("--recursive", action="store_true")
    run_parser.add_argument("--limit", type=int, help="Pilot: process only the first N eligible findings")
    run_parser.add_argument("--model", default="claude-opus-5-5")
    run_parser.add_argument("--base-url")
    run_parser.add_argument("--backend", choices=("openai", "ollama"), default="openai",
                            help="Ollama uses a placeholder key and its native thinking controls")
    run_parser.add_argument("--api-key-env", default="BRINE_API_KEY")
    run_parser.add_argument("--thinking", action="store_true")
    run_parser.add_argument("--temperature", type=float, default=0.0)
    run_parser.add_argument("--effort", default="medium")
    run_parser.add_argument("--max-tokens", type=int, default=16000)
    run_parser.add_argument("--timeout", type=float, default=None,
                            help="seconds to wait for one model call (default: the "
                                 "SDK's own, 600s). Raise it for a slow local backend")
    run_parser.add_argument("--elmo", type=Path, help="Pinned local ELMO OBO Graph JSON (elmo.json)")
    run_parser.add_argument("--offline", action="store_true", help="Require cached model and HTTP results")
    run_parser.add_argument("--refresh-lookups", action="store_true", help="Refresh HTTP responses; model cache is content-keyed")
    apply_parser = commands.add_parser("apply", help="Validate approved decisions and generate a preview")
    apply_parser.add_argument("out", type=Path)
    apply_parser.add_argument("--proposed-by", required=True)
    apply_parser.add_argument("--write", action="store_true", help="Update repository TSV and regenerate SKOS/HTML")
    apply_parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    args.out = args.out.resolve()
    if args.command == "run":
        args.repo = args.repo.resolve()
        if not args.inputs and not args.concepts and not args.audit_existing:
            parser.error("run requires inputs, --concepts or --audit-existing")
        if sum((bool(args.inputs), bool(args.concepts), args.audit_existing)) != 1:
            parser.error("Choose exactly one input mode: inputs, --concepts, or --audit-existing")
        if args.term_batch_size < 1:
            parser.error("--term-batch-size must be positive")
        if args.terms_only and args.audit_existing:
            parser.error("--terms-only is for article terms, not --audit-existing")
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        if args.offline and args.refresh_lookups:
            parser.error("--offline and --refresh-lookups cannot be combined")
        if args.backend == "ollama" and not args.base_url:
            parser.error("--backend ollama requires --base-url")
    return args


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["warp"]:
        # WARP proposals (warp_vocab.py): separate schema source, terminology
        # sources and proposal destination. Everything below is EcoSKOS.
        from apps.interstitial.engine import warp_vocab
        return warp_vocab.main(argv[1:])
    args = parse_args(argv)
    try:
        return run(args) if args.command == "run" else apply(args)
    except (ValueError, OSError, LookupError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
