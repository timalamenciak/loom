"""Pattern discovery over the corpus, and a way to test the saturation hypothesis.

The question this module exists to ask - and it is a question, not a finding -
is whether scientific knowledge extraction **saturates**: whether the number of
genuinely new extraction patterns falls off as an annotated corpus grows. If it
does, a growing share of extraction can be formalised into deterministic
procedures. If it does not, that is worth knowing too, and nothing here
presumes the answer.

Nothing in this module is evidence for saturation on its own. A discovery curve
over four papers is a curve over four papers. Every analysis records the
configuration that produced it, and every report carries the caveats that bound
what it can support.

What it does:

- **Groups findings at several abstraction levels at once** (`VIEWS`), because
  imposing one pattern representation would decide the answer in advance. A
  dependency structure, a semantic role structure, a predicate family, a
  sequence of transformation operations and a combination of grammatical and
  semantic features are five different questions about the same finding.
- **Counts what a family is made of**: occurrences, documents, journals, the
  lexical diversity inside it, how consistently its members mean the same
  thing, which transformation operations it uses, and how often a person
  corrected or rejected its members.
- **Separates a new structure from a new wording.** A sentence whose surface
  pattern is new but whose dependency structure is already in the corpus is a
  lexical variation, not a new pattern. Conflating the two is the easiest way
  to make saturation look impossible.
- **Produces discovery curves** over randomised document orderings and
  rarefaction curves over repeated subsamples, both seeded, so a run is
  reproducible from its configuration alone.
- **Assesses automation opportunity** per family, with estimates labelled as
  estimates. A projected rule coverage is arithmetic over a corpus, not a
  measured result; `corpus_rules.py` is where coverage is actually measured.

No model is called anywhere in this module. A label or an explanation may come
from a person or, if someone wants, from an LLM - `label()` records who said it
- but nothing here needs one, and the analysis never asks.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from apps.interstitial.engine import corpus_align, corpus_cnl, corpus_patterns

DISCOVERY_VERSION = "corpus-discovery/1"
CONFIG_FORMAT = "corpus-discovery-config/1"
FAMILY_FORMAT = "corpus-pattern-family/1"
SATURATION_FORMAT = "corpus-saturation/1"
ASSESSMENT_FORMAT = "corpus-automation-assessment/1"
LABELS_FORMAT = "corpus-pattern-labels/1"

# How much of a family's membership must agree before its semantics are called
# consistent, and how many errors make it unattractive to formalise. Both are
# configuration, recorded with every analysis, not thresholds with a claim
# behind them.
DEFAULT_CONSISTENCY = 0.8
DEFAULT_ERROR_CEILING = 0.2
DEFAULT_MINIMUM = 2
DEFAULT_ITERATIONS = 20
DEFAULT_SEED = 20261129


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


# --- the unit of analysis ---------------------------------------------------------------------

@dataclass
class Finding:
    """One interstitial sentence with everything the corpus knows about it.

    Assembled from the export's own records, so an analysis can be run from a
    corpus directory on another machine with none of this tool's state.
    """

    sentence_id: str
    doc_id: str
    paper_id: str | None
    finding_id: str
    sentence: str | None = None
    section: str | None = None
    journal: str | None = None
    year: int | None = None
    domain: str | None = None
    kind: str | None = None
    attribution: str | None = None
    review_status: str | None = None
    patterns: dict[str, dict[str, Any]] = field(default_factory=dict)
    alignments: list[dict[str, Any]] = field(default_factory=list)
    cnl: dict[str, Any] | None = None
    parse: dict[str, Any] | None = None
    revisions: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    corrected: bool = False
    validated: bool = False

    # --- what the views read -----------------------------------------------------
    @property
    def operations(self) -> list[tuple[str, tuple[str, ...]]]:
        """Each role's transformation operations, in the registry's role order."""
        by_role: dict[str, set[str]] = {}
        for record in self.alignments:
            role = record.get("role")
            if role:
                by_role.setdefault(role, set()).update(record.get("operations") or [])
        return [(role, tuple(sorted(by_role[role])))
                for role in corpus_patterns.ROLE_ORDER if role in by_role]

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(role for role in corpus_patterns.ROLE_ORDER
                     if any(record.get("role") == role for record in self.alignments))

    @property
    def evidence_classes(self) -> tuple[str, ...]:
        return tuple(sorted({found for record in self.alignments
                             if (found := record.get("evidence_class"))}))

    @property
    def predicate(self) -> dict[str, Any] | None:
        record = (self.cnl or {}).get("record") or {}
        return record.get("predicate")

    @property
    def grammar(self) -> dict[str, Any]:
        """The grammatical features the parse found, as flags."""
        sentences = (self.parse or {}).get("sentences") or []
        sentence = sentences[0] if sentences else {}
        return {"voice": sentence.get("voice"),
                "negation": bool(sentence.get("negation")),
                "modal": bool(sentence.get("modals")),
                "conditional": bool(sentence.get("conditionals")),
                "comparative": bool(sentence.get("comparatives")),
                "coordinated": bool(sentence.get("coordinated_clauses")),
                "root_pos": (sentence.get("root") or {}).get("pos")}

    def pattern(self, level: str) -> dict[str, Any] | None:
        found = self.patterns.get(level)
        return found if found and found.get("available") else None


# --- the views: several abstractions, none of them privileged -----------------------------------

@dataclass(frozen=True)
class View:
    """One way of grouping findings, and what it abstracts away.

    `structural` marks the views whose novelty is a new *structure* rather than
    a new wording. That flag is the one modelling decision in this module, and
    it is recorded in every configuration so a reader can disagree with it.
    """

    name: str
    abstraction: str
    structural: bool
    description: str
    key: Callable[[Finding], str | None]
    display: Callable[[Finding], str | None] | None = None


def _pattern_view(level: str) -> Callable[[Finding], str | None]:
    def key(finding: Finding) -> str | None:
        found = finding.pattern(level)
        return found["pattern_id"] if found else None
    return key


def _pattern_display(level: str) -> Callable[[Finding], str]:
    def display(finding: Finding) -> str:
        found = finding.pattern(level)
        return (found or {}).get("pattern") or ""
    return display


def _operation_sequence(finding: Finding) -> str | None:
    found = finding.operations
    if not found:
        return None
    return " | ".join(f"{role}:{'+'.join(operations)}" for role, operations in found)


def _predicate_family(finding: Finding) -> str | None:
    predicate = finding.predicate
    if not predicate:
        return None
    return (f"{predicate['family']}/{predicate['direction']}"
            f"{'/causal' if predicate.get('causal') else '/non-causal'}"
            f"{'/null' if predicate.get('null_result') else ''}")


def _feature_combination(finding: Finding) -> str | None:
    grammar = finding.grammar
    if not grammar.get("voice") and not finding.roles:
        return None
    family = _predicate_family(finding) or "predicate:unknown"
    flags = [name for name in ("negation", "modal", "conditional", "comparative",
                               "coordinated") if grammar.get(name)]
    return (f"voice:{grammar.get('voice') or 'unknown'} "
            f"root:{grammar.get('root_pos') or 'unknown'} "
            f"roles:{','.join(finding.roles) or 'none'} "
            f"{family}"
            + (" +" + " +".join(flags) if flags else ""))


VIEWS: dict[str, View] = {view.name: view for view in (
    View("dependency", "grammatical", True,
         "the abstract dependency structure of the sentence: its root's voice and its "
         "argument arcs, with the words and their order abstracted away "
         "(corpus_patterns.py)",
         _pattern_view("dependency"), _pattern_display("dependency")),
    View("semantic_role", "semantic", True,
         "which semantic roles the sentence carries and how they relate, with the grammar "
         "abstracted away (corpus_align.py's roles)",
         _pattern_view("semantic_role"), _pattern_display("semantic_role")),
    View("predicate_family", "semantic", True,
         "the normalized predicate family: its family, its direction, whether it claims "
         "causation and whether it is a null result (the controlled language's registry)",
         _predicate_family, _predicate_family),
    View("operation_sequence", "transformation", True,
         "the sequence of transformation operations the alignment proposes, role by role in "
         "the registry's order",
         _operation_sequence, _operation_sequence),
    View("feature_combination", "mixed", True,
         "a combination of grammatical and semantic features: voice, root part of speech, "
         "the roles present, the predicate family, and the negation, modality, "
         "conditionality, comparison and coordination flags",
         _feature_combination, _feature_combination),
    View("pos", "grammatical", True,
         "the part-of-speech sequence of the sentence (corpus_patterns.py)",
         _pattern_view("pos"), _pattern_display("pos")),
    View("lemma", "lexical", False,
         "the sentence with its role fillers slotted and everything else lemmatized: a "
         "lexical view, so a new one of these is not a new structure",
         _pattern_view("lemma"), _pattern_display("lemma")),
    View("surface", "lexical", False,
         "the sentence with its role fillers slotted and every other word verbatim: the most "
         "lexical view there is",
         _pattern_view("surface"), _pattern_display("surface")),
    View("ontology_constrained", "semantic", False,
         "the semantic pattern with role fillers replaced by the ontology terms an annotation "
         "selected; lexical in the sense that it varies with the terms, not the structure",
         _pattern_view("ontology_constrained"), _pattern_display("ontology_constrained")),
)}
STRUCTURAL_VIEWS = tuple(name for name, view in VIEWS.items() if view.structural)
# The view a lexical novelty is checked against: a new surface pattern over an
# already-seen dependency structure is a variation, not a discovery.
STRUCTURE_REFERENCE = "dependency"


# --- loading the corpus ---------------------------------------------------------------------------

def from_records(collected: dict[str, Any], *,
                 domains: dict[str, str] | None = None) -> list[Finding]:
    """Assemble the unit of analysis from the export's own record types."""
    documents = {record["doc_id"]: record for record in collected.get("documents") or []}
    findings: dict[str, Finding] = {}
    for record in collected.get("interstitial_sentences") or []:
        document = documents.get(record.get("doc_id")) or {}
        checks = record.get("extraction_checks") or {}
        revisions = record.get("revisions") or []
        findings[record["sentence_id"]] = Finding(
            sentence_id=record["sentence_id"], doc_id=record.get("doc_id"),
            paper_id=record.get("paper_id"), finding_id=record.get("finding_id"),
            sentence=record.get("sentence"),
            section=checks.get("section") or checks.get("section_resolved"),
            journal=document.get("journal"), year=document.get("year"),
            domain=(domains or {}).get(record.get("doc_id")),
            kind=record.get("kind"), attribution=record.get("attribution"),
            review_status=record.get("review_status"), revisions=revisions,
            corrected=any(entry.get("action") == "corrected" for entry in revisions),
            validated=record.get("review_status") == "accepted")
    for record in collected.get("patterns") or []:
        found = findings.get(record.get("sentence_id"))
        if found is not None:
            found.patterns[record["level"]] = record
    for record in collected.get("alignments") or []:
        found = findings.get(record.get("sentence_id"))
        if found is not None:
            found.alignments.append(record)
            found.problems += [f"alignment:{problem.split(':')[0]}"
                               for problem in record.get("problems") or []]
    for record in collected.get("controlled_sentences") or []:
        found = findings.get(record.get("sentence_id"))
        if found is not None:
            found.cnl = record
            if record.get("parse_status") != "parsed":
                found.problems.append(f"cnl:{record.get('parse_status')}")
    for record in collected.get("parses") or []:
        if record.get("unit") != "interstitial_sentence":
            continue
        found = findings.get(record.get("sentence_id"))
        if found is not None:
            found.parse = record
    return list(findings.values())


def load_export(directory: Path | str, *,
                domains: dict[str, str] | None = None) -> list[Finding]:
    """Load an exported corpus directory. No application state needed.

    This is the reproducible path: an analysis run from an export depends on
    nothing but the files and the configuration it records.
    """
    directory = Path(directory)
    collected: dict[str, list[dict[str, Any]]] = {}
    for name, filename in (("documents", "documents.jsonl"),
                           ("interstitial_sentences", "interstitial_sentences.jsonl"),
                           ("patterns", "patterns.jsonl"),
                           ("alignments", "alignments.jsonl"),
                           ("controlled_sentences", "controlled_sentences.jsonl"),
                           ("parses", "parses.jsonl")):
        path = directory / filename
        collected[name] = ([json.loads(line) for line in
                            path.read_text(encoding="utf-8").splitlines() if line.strip()]
                           if path.is_file() else [])
    return from_records(collected, domains=domains)


def load_papers(papers: Iterable[tuple[dict[str, Any], Path]], *,
                domains: dict[str, str] | None = None) -> list[Finding]:
    """Load straight from saved papers, for an analysis without an export first."""
    from apps.interstitial.engine import corpus_export
    return from_records(corpus_export.collect(papers, include_text=False), domains=domains)


# --- configuration ---------------------------------------------------------------------------------

def configuration(*, views: Sequence[str], minimum: int = DEFAULT_MINIMUM,
                  iterations: int = DEFAULT_ITERATIONS, seed: int = DEFAULT_SEED,
                  consistency: float = DEFAULT_CONSISTENCY,
                  error_ceiling: float = DEFAULT_ERROR_CEILING,
                  findings: Sequence[Finding] = (), note: str | None = None) -> dict[str, Any]:
    """The analysis's own configuration, recorded with every result it produces.

    Includes a digest of the corpus the analysis ran over, so two results can be
    compared only when they really were computed over the same material.
    """
    corpus_key = digest(sorted(finding.sentence_id for finding in findings))
    return {
        "format": CONFIG_FORMAT, "version": DISCOVERY_VERSION,
        "views": list(views),
        "view_definitions": {name: {"abstraction": VIEWS[name].abstraction,
                                    "structural": VIEWS[name].structural,
                                    "description": VIEWS[name].description}
                             for name in views},
        "structure_reference": STRUCTURE_REFERENCE,
        "minimum_support": minimum, "iterations": iterations, "seed": seed,
        "consistency_threshold": consistency, "error_ceiling": error_ceiling,
        "corpus": {"findings": len(findings),
                   "documents": len({finding.doc_id for finding in findings}),
                   "journals": len({finding.journal for finding in findings
                                    if finding.journal}),
                   "digest": corpus_key},
        "pattern_versions": {"patterns": corpus_patterns.PATTERN_VERSION,
                             "alignment": corpus_align.ALIGNMENT_FORMAT,
                             "cnl_registry": corpus_cnl.REGISTRY_VERSION},
        "note": note,
        "caveats": list(CAVEATS),
    }


CAVEATS = (
    "a discovery curve over a few documents is a curve over a few documents: "
    "nothing here establishes that extraction patterns saturate, and the module "
    "exists to let that hypothesis be tested rather than assumed",
    "a pattern family is an artefact of the abstraction that produced it; the "
    "same corpus grouped by another view gives other families, which is why "
    "several views are reported side by side and none is privileged",
    "the structural/lexical distinction is this module's own modelling "
    "decision, recorded in `view_definitions`, not a property of language",
    "a family's semantic consistency is measured over whatever annotations "
    "exist, and most of a growing corpus is unreviewed; a consistent family may "
    "be consistently wrong",
    "estimated rule coverage is arithmetic over this corpus and is not a "
    "measured extraction result; only an evaluation against held-out documents "
    "can give that",
)


# --- families ------------------------------------------------------------------------------------------

def families(findings: Sequence[Finding], *, view: str,
             minimum: int = DEFAULT_MINIMUM) -> list[dict[str, Any]]:
    """Every pattern family at one view, with the statistics that describe it."""
    grouped: dict[str, list[Finding]] = {}
    for finding in findings:
        key = VIEWS[view].key(finding)
        if key:
            grouped.setdefault(key, []).append(finding)
    out = [family(key, members, view=view) for key, members in grouped.items()
           if len(members) >= minimum]
    return sorted(out, key=lambda entry: (-entry["occurrences"], entry["family_id"]))


def family(key: str, members: Sequence[Finding], *, view: str) -> dict[str, Any]:
    """One family: what it is, what it is made of, and how reliable it looks."""
    display = VIEWS[view].display
    lexical = _lexical_diversity(members)
    consistency = _semantic_consistency(members)
    operations = Counter(operation for finding in members
                         for _, operations in finding.operations
                         for operation in operations)
    problems = Counter(problem for finding in members for problem in finding.problems)
    reviewed = [finding for finding in members if finding.review_status in
                ("accepted", "rejected")]
    return {
        "format": FAMILY_FORMAT,
        "family_id": f"fam:{view}:{digest([view, key])[:12]}",
        "view": view,
        "abstraction": VIEWS[view].abstraction,
        "structural": VIEWS[view].structural,
        "key": key,
        "pattern": (display(members[0]) if display else key),
        "occurrences": len(members),
        "documents": len({finding.doc_id for finding in members}),
        "journals": sorted({finding.journal for finding in members if finding.journal}),
        "journal_count": len({finding.journal for finding in members if finding.journal}),
        "domains": sorted({finding.domain for finding in members if finding.domain}),
        "domain_count": len({finding.domain for finding in members if finding.domain}),
        "metadata_available": {"journal": any(finding.journal for finding in members),
                               "domain": any(finding.domain for finding in members)},
        "sections": dict(Counter(finding.section or "unplaced" for finding in members)),
        "kinds": dict(Counter(finding.kind for finding in members if finding.kind)),
        "lexical_diversity": lexical,
        "semantic_consistency": consistency,
        "operations": dict(operations),
        "evidence_classes": dict(Counter(name for finding in members
                                         for name in finding.evidence_classes)),
        "validation": {"reviewed": len(reviewed),
                       "accepted": sum(1 for finding in members
                                       if finding.review_status == "accepted"),
                       "rejected": sum(1 for finding in members
                                       if finding.review_status == "rejected"),
                       "corrected": sum(1 for finding in members if finding.corrected),
                       "validation_rate": round(len(reviewed) / len(members), 3),
                       "correction_rate": round(sum(1 for finding in members
                                                    if finding.corrected) / len(members), 3)},
        "problems": dict(problems),
        "error_rate": round(sum(1 for finding in members if finding.problems) / len(members), 3),
        "members": [finding.sentence_id for finding in members],
        "examples": [_example(finding) for finding in members[:3]],
    }


def _lexical_diversity(members: Sequence[Finding]) -> dict[str, Any]:
    """How much the wording varies inside a family.

    Reported three ways because they answer different questions: distinct
    surface patterns, distinct lemma patterns, and the type-token ratio of the
    words in the role fillers.
    """
    surfaces = {(finding.pattern("surface") or {}).get("pattern_id") for finding in members}
    lemmas = {(finding.pattern("lemma") or {}).get("pattern_id") for finding in members}
    words: Counter = Counter()
    for finding in members:
        for record in finding.alignments:
            for span in record.get("sentence_spans") or []:
                words.update((span.get("text") or "").lower().split())
    total = sum(words.values())
    return {"distinct_surface_patterns": len(surfaces - {None}),
            "distinct_lemma_patterns": len(lemmas - {None}),
            "surface_patterns_per_occurrence": round(
                len(surfaces - {None}) / len(members), 3) if members else 0.0,
            "filler_type_token_ratio": round(len(words) / total, 3) if total else None,
            "filler_tokens": total}


def _semantic_consistency(members: Sequence[Finding]) -> dict[str, Any]:
    """How often a family's members mean the same thing.

    The share of members carrying the most common role set, the most common
    predicate family and the most common evidence class. A family can be
    structurally tight and semantically mixed, which is exactly what this is
    for.
    """
    def share(values: list[Any]) -> float | None:
        present = [value for value in values if value]
        if not present:
            return None
        return round(Counter(present).most_common(1)[0][1] / len(present), 3)

    roles = share([finding.roles for finding in members])
    predicate = share([_predicate_family(finding) for finding in members])
    evidence = share([finding.evidence_classes for finding in members])
    measured = [value for value in (roles, predicate, evidence) if value is not None]
    return {"role_set_agreement": roles, "predicate_family_agreement": predicate,
            "evidence_class_agreement": evidence,
            "overall": round(statistics.mean(measured), 3) if measured else None,
            "measured_over": len(measured),
            "note": "measured over the annotations that exist; an unannotated corpus gives "
                    "fewer of these than it looks"}


def _example(finding: Finding) -> dict[str, Any]:
    """A representative, with enough to inspect it without the corpus to hand."""
    passages = []
    for record in finding.alignments:
        for span in record.get("source_spans") or []:
            if span.get("text") and span["text"] not in passages:
                passages.append(span["text"])
    sentences = (finding.parse or {}).get("sentences") or []
    return {
        "sentence_id": finding.sentence_id, "doc_id": finding.doc_id,
        "finding_id": finding.finding_id, "sentence": finding.sentence,
        "section": finding.section, "journal": finding.journal,
        "source_passages": passages[:3],
        "controlled_sentence": (finding.cnl or {}).get("controlled_sentence"),
        "roles": [{"role": record.get("role"), "operations": record.get("operations"),
                   "evidence_class": record.get("evidence_class"),
                   "text": " ".join(span.get("text") or ""
                                    for span in record.get("sentence_spans") or [])}
                  for record in finding.alignments],
        "dependency_tree": (sentences[0].get("dependency_tree") if sentences else None),
        "voice": (sentences[0].get("voice") if sentences else None),
        "review_status": finding.review_status, "corrected": finding.corrected,
        "problems": sorted(set(finding.problems)),
    }


# --- novelty ------------------------------------------------------------------------------------------

def novelty(findings: Sequence[Finding], *, view: str,
            order: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """Each finding in order, and whether it brought a new pattern with it.

    A new key at a lexical view whose structural reference is already seen is a
    `lexical_variation`; a new key that brings a new structure with it is
    `novel_structure`. Everything else is `seen`.
    """
    by_document: dict[str, list[Finding]] = {}
    for finding in findings:
        by_document.setdefault(finding.doc_id, []).append(finding)
    sequence = list(order) if order is not None else sorted(by_document)
    seen_keys: set[str] = set()
    seen_structures: set[str] = set()
    out = []
    for position, doc_id in enumerate(sequence, 1):
        for finding in by_document.get(doc_id) or []:
            key = VIEWS[view].key(finding)
            if key is None:
                continue
            structure = VIEWS[STRUCTURE_REFERENCE].key(finding)
            if key in seen_keys:
                kind = "seen"
            elif VIEWS[view].structural or structure is None or \
                    structure not in seen_structures:
                kind = "novel_structure"
            else:
                kind = "lexical_variation"
            out.append({"document_position": position, "doc_id": doc_id,
                        "sentence_id": finding.sentence_id, "view": view, "key": key,
                        "novelty": kind})
            seen_keys.add(key)
            if structure:
                seen_structures.add(structure)
    return out


# --- saturation ---------------------------------------------------------------------------------------

def discovery_curve(findings: Sequence[Finding], *, view: str, iterations: int,
                    seed: int) -> dict[str, Any]:
    """Cumulative distinct patterns against documents, over randomised orderings.

    One ordering says as much about the order as about the corpus, so many are
    run from a recorded seed and the spread is reported with the mean.
    """
    documents = sorted({finding.doc_id for finding in findings})
    by_document: dict[str, list[Finding]] = {}
    for finding in findings:
        by_document.setdefault(finding.doc_id, []).append(finding)
    keys = {doc_id: {key for finding in members
                     if (key := VIEWS[view].key(finding)) is not None}
            for doc_id, members in by_document.items()}
    random_source = random.Random(seed)
    curves: list[list[int]] = []
    novel: list[list[int]] = []
    for _ in range(max(1, iterations)):
        order = documents[:]
        random_source.shuffle(order)
        seen: set[str] = set()
        curve, new = [], []
        for doc_id in order:
            before = len(seen)
            seen |= keys.get(doc_id, set())
            curve.append(len(seen))
            new.append(len(seen) - before)
        curves.append(curve)
        novel.append(new)
    at = []
    for index in range(len(documents)):
        column = [curve[index] for curve in curves]
        fresh = [run[index] for run in novel]
        at.append({"documents": index + 1,
                   "patterns_mean": round(statistics.mean(column), 2),
                   "patterns_min": min(column), "patterns_max": max(column),
                   "patterns_sd": round(statistics.stdev(column), 2) if len(column) > 1 else 0.0,
                   "new_patterns_mean": round(statistics.mean(fresh), 2),
                   "new_patterns_max": max(fresh)})
    total = len({key for keys_of in keys.values() for key in keys_of})
    last = at[-1]["new_patterns_mean"] if at else 0.0
    first = at[0]["new_patterns_mean"] if at else 0.0
    return {
        "format": SATURATION_FORMAT, "view": view, "kind": "cumulative_discovery",
        "documents": len(documents), "iterations": max(1, iterations), "seed": seed,
        "distinct_patterns": total,
        "curve": at,
        "new_patterns_first_document": first,
        "new_patterns_last_document": last,
        "ratio_last_to_first": round(last / first, 3) if first else None,
        "interpretation": "a falling `new_patterns_mean` is consistent with saturation and "
                          "does not demonstrate it; with this few documents the curve is "
                          "dominated by how much each document happens to contain",
    }


def rarefaction(findings: Sequence[Finding], *, view: str, iterations: int,
                seed: int) -> dict[str, Any]:
    """Distinct patterns against subsample size, over repeated subsamples.

    The same question asked without an ordering: how many patterns does a
    corpus of *k* documents hold? Repeated sampling without replacement, from a
    recorded seed.
    """
    documents = sorted({finding.doc_id for finding in findings})
    by_document: dict[str, set[str]] = {}
    for finding in findings:
        key = VIEWS[view].key(finding)
        if key:
            by_document.setdefault(finding.doc_id, set()).add(key)
    random_source = random.Random(seed)
    rows = []
    for size in range(1, len(documents) + 1):
        counts = []
        for _ in range(max(1, iterations)):
            sample = random_source.sample(documents, size)
            counts.append(len({key for doc_id in sample
                               for key in by_document.get(doc_id, set())}))
        rows.append({"documents": size, "patterns_mean": round(statistics.mean(counts), 2),
                     "patterns_min": min(counts), "patterns_max": max(counts),
                     "patterns_sd": round(statistics.stdev(counts), 2)
                     if len(counts) > 1 else 0.0})
    return {"format": SATURATION_FORMAT, "view": view, "kind": "rarefaction",
            "documents": len(documents), "iterations": max(1, iterations), "seed": seed,
            "curve": rows}


def compare(findings: Sequence[Finding], *, view: str, by: str,
            minimum: int = DEFAULT_MINIMUM) -> dict[str, Any]:
    """Pattern discovery split by section, journal or domain, where metadata permits."""
    getters = {"section": lambda finding: finding.section,
               "journal": lambda finding: finding.journal,
               "domain": lambda finding: finding.domain,
               "kind": lambda finding: finding.kind}
    if by not in getters:
        raise ValueError(f"compare by one of {sorted(getters)}, not {by!r}")
    groups: dict[str, list[Finding]] = {}
    for finding in findings:
        value = getters[by](finding)
        if value:
            groups.setdefault(value, []).append(finding)
    if not groups:
        return {"format": SATURATION_FORMAT, "view": view, "kind": "comparison", "by": by,
                "available": False,
                "reason": f"no finding in this corpus carries a {by}; the comparison needs "
                          "that metadata and nothing was assumed in its place",
                "groups": []}
    rows = []
    for value, members in sorted(groups.items()):
        keys = {VIEWS[view].key(finding) for finding in members} - {None}
        rows.append({by: value, "findings": len(members),
                     "documents": len({finding.doc_id for finding in members}),
                     "distinct_patterns": len(keys),
                     "patterns_per_finding": round(len(keys) / len(members), 3),
                     "families_at_minimum": len(families(members, view=view,
                                                         minimum=minimum))})
    shared = None
    if len(rows) > 1:
        sets = [{VIEWS[view].key(finding) for finding in members} - {None}
                for members in groups.values()]
        shared = len(set.intersection(*sets)) if sets else 0
    return {"format": SATURATION_FORMAT, "view": view, "kind": "comparison", "by": by,
            "available": True, "groups": rows, "patterns_shared_by_all_groups": shared,
            "caveat": "a group with fewer documents will show fewer patterns for that reason "
                      "alone; compare `patterns_per_finding` rather than the raw counts"}


# --- automation opportunity -------------------------------------------------------------------------------

def assess(family_record: dict[str, Any], *, total_findings: int,
           consistency: float = DEFAULT_CONSISTENCY,
           error_ceiling: float = DEFAULT_ERROR_CEILING) -> dict[str, Any]:
    """Whether a family looks worth formalising, with every number labelled.

    `estimated_rule_coverage` is the share of this corpus's findings the family
    accounts for. It is arithmetic, not a measurement: a rule written for the
    family might match none of them. `corpus_rules.py` is where coverage is
    measured against held-out documents.
    """
    semantics = (family_record["semantic_consistency"] or {}).get("overall")
    operations = set(family_record["operations"])
    inferring = operations & set(corpus_align.INFERRING)
    unclassified = "OTHER" in operations
    error_rate = family_record["error_rate"]
    consistent = semantics is not None and semantics >= consistency
    reasons = []
    if not consistent:
        reasons.append("semantic consistency is below the configured threshold"
                       if semantics is not None else
                       "no annotation in this family measures its semantic consistency")
    if inferring:
        reasons.append("its alignments declare inference (" + ", ".join(sorted(inferring))
                       + "), which a deterministic rule cannot reproduce")
    if unclassified:
        reasons.append("some alignments use OTHER, so what was done is not described")
    if error_rate > error_ceiling:
        reasons.append("its members carry problems above the configured ceiling")
    if not family_record["structural"]:
        reasons.append("the view is lexical, so the family is a wording rather than a "
                       "structure")
    return {
        "format": ASSESSMENT_FORMAT,
        "family_id": family_record["family_id"], "view": family_record["view"],
        "occurrences": family_record["occurrences"],
        "documents": family_record["documents"],
        "semantic_consistency": semantics,
        "error_rate": error_rate,
        "validation_rate": family_record["validation"]["validation_rate"],
        "correction_rate": family_record["validation"]["correction_rate"],
        "operations": family_record["operations"],
        "deterministic_candidate": bool(consistent and not inferring and not unclassified
                                        and error_rate <= error_ceiling
                                        and family_record["structural"]),
        "blocked_by": reasons,
        "ambiguity_signals": {name: count for name, count in family_record["problems"].items()},
        "estimated_rule_coverage": {
            "share_of_findings": round(family_record["occurrences"] / total_findings, 4)
            if total_findings else None,
            "findings": family_record["occurrences"],
            "of_findings": total_findings,
            "estimate": True, "empirically_validated": False,
            "basis": "the share of this corpus's findings that fall in this family, which is "
                     "an upper bound on what one rule for it could cover and is not a "
                     "measured extraction result",
        },
    }


# --- the analysis -----------------------------------------------------------------------------------------

def analyse(findings: Sequence[Finding], *, views: Sequence[str] | None = None,
            minimum: int = DEFAULT_MINIMUM, iterations: int = DEFAULT_ITERATIONS,
            seed: int = DEFAULT_SEED, consistency: float = DEFAULT_CONSISTENCY,
            error_ceiling: float = DEFAULT_ERROR_CEILING,
            note: str | None = None) -> dict[str, Any]:
    """One reproducible analysis: families, novelty, saturation and assessment.

    Deterministic given its configuration, which it returns alongside the
    results so a run can be repeated or disputed.
    """
    views = list(views or STRUCTURAL_VIEWS)
    unknown = [name for name in views if name not in VIEWS]
    if unknown:
        raise ValueError(f"unknown view(s): {', '.join(unknown)}; "
                         f"available: {', '.join(sorted(VIEWS))}")
    config = configuration(views=views, minimum=minimum, iterations=iterations, seed=seed,
                           consistency=consistency, error_ceiling=error_ceiling,
                           findings=findings, note=note)
    out: dict[str, Any] = {"format": "corpus-discovery-analysis/1",
                           "version": DISCOVERY_VERSION, "configuration": config,
                           "families": {}, "saturation": {}, "rarefaction": {},
                           "novelty": {}, "comparisons": {}, "assessment": {},
                           "summary": {}}
    for view in views:
        found = families(findings, view=view, minimum=minimum)
        out["families"][view] = found
        out["saturation"][view] = discovery_curve(findings, view=view, iterations=iterations,
                                                  seed=seed)
        out["rarefaction"][view] = rarefaction(findings, view=view, iterations=iterations,
                                               seed=seed)
        out["novelty"][view] = novelty(findings, view=view)
        out["comparisons"][view] = {by: compare(findings, view=view, by=by, minimum=minimum)
                                    for by in ("section", "journal", "domain")}
        out["assessment"][view] = [assess(record, total_findings=len(findings),
                                          consistency=consistency,
                                          error_ceiling=error_ceiling)
                                   for record in found]
    out["summary"] = summarize(out, findings)
    return out


def summarize(analysis: dict[str, Any], findings: Sequence[Finding]) -> dict[str, Any]:
    """The analysis in one block, with the novelty split that matters."""
    summary: dict[str, Any] = {
        "findings": len(findings),
        "documents": len({finding.doc_id for finding in findings}),
        "journals": sorted({finding.journal for finding in findings if finding.journal}),
        "sections": dict(Counter(finding.section or "unplaced" for finding in findings)),
        "by_view": {},
        "caveats": list(CAVEATS),
    }
    for view, found in analysis["families"].items():
        novel = Counter(entry["novelty"] for entry in analysis["novelty"][view])
        assessment = analysis["assessment"][view]
        summary["by_view"][view] = {
            "abstraction": VIEWS[view].abstraction,
            "structural": VIEWS[view].structural,
            "distinct_patterns": analysis["saturation"][view]["distinct_patterns"],
            "families_at_minimum": len(found),
            "largest_family": found[0]["occurrences"] if found else 0,
            "novelty": dict(novel),
            "new_patterns_first_document": analysis["saturation"][view][
                "new_patterns_first_document"],
            "new_patterns_last_document": analysis["saturation"][view][
                "new_patterns_last_document"],
            "deterministic_candidates": sum(1 for entry in assessment
                                            if entry["deterministic_candidate"]),
            "estimated_coverage_of_candidates": round(sum(
                entry["estimated_rule_coverage"]["share_of_findings"] or 0
                for entry in assessment if entry["deterministic_candidate"]), 4),
        }
    return summary


# --- labelling, with its history ------------------------------------------------------------------------------

def load_labels(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"format": LABELS_FORMAT, "version": DISCOVERY_VERSION, "families": {}}


def save_labels(path: Path | str, store: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def _entry(store: dict[str, Any], family_id: str) -> dict[str, Any]:
    return store["families"].setdefault(family_id, {"family_id": family_id, "label": None,
                                                    "note": None, "status": "candidate",
                                                    "merged_into": None, "split_into": [],
                                                    "revisions": []})


def _record(entry: dict[str, Any], *, action: str, by: str, agent: str,
            **fields: Any) -> dict[str, Any]:
    from apps.interstitial.engine import review_state
    revision = {"at": review_state.now(), "action": action, "by": by, "agent": agent,
                **fields}
    entry["revisions"].append(revision)
    return revision


def label(store: dict[str, Any], family_id: str, *, label: str | None = None,
          note: str | None = None, status: str | None = None, by: str = "local reviewer",
          agent: str = "human") -> dict[str, Any]:
    """Name or annotate a candidate family, keeping every earlier name.

    `agent` is who said it: a person, or a language model asked to suggest a
    label. Either is allowed and neither is required, and the record says which
    it was - a label is never mistaken for a finding.
    """
    if agent not in ("human", "llm", "program"):
        raise ValueError("agent must be human, llm or program")
    entry = _entry(store, family_id)
    before = {"label": entry["label"], "note": entry["note"], "status": entry["status"]}
    if label is not None:
        entry["label"] = label
    if note is not None:
        entry["note"] = note
    if status is not None:
        entry["status"] = status
    _record(entry, action="labelled", by=by, agent=agent, before=before,
            after={"label": entry["label"], "note": entry["note"],
                   "status": entry["status"]})
    return entry


def merge(store: dict[str, Any], family_ids: Sequence[str], *, into: str,
          by: str = "local reviewer", agent: str = "human",
          note: str | None = None) -> dict[str, Any]:
    """Declare several families one, without deleting any of them."""
    target = _entry(store, into)
    merged = []
    for family_id in family_ids:
        if family_id == into:
            continue
        entry = _entry(store, family_id)
        entry["merged_into"] = into
        entry["status"] = "merged"
        _record(entry, action="merged", by=by, agent=agent, into=into, note=note)
        merged.append(family_id)
    target.setdefault("merged_from", [])
    target["merged_from"] = sorted(set(target["merged_from"] + merged))
    _record(target, action="merged_in", by=by, agent=agent, families=merged, note=note)
    return target


def split(store: dict[str, Any], family_id: str, *, into: Sequence[str],
          by: str = "local reviewer", agent: str = "human",
          note: str | None = None) -> dict[str, Any]:
    """Declare one family several, keeping the original and its history."""
    entry = _entry(store, family_id)
    entry["split_into"] = sorted(set(entry["split_into"]) | set(into))
    entry["status"] = "split"
    _record(entry, action="split", by=by, agent=agent, into=list(into), note=note)
    for child in into:
        child_entry = _entry(store, child)
        child_entry.setdefault("split_from", family_id)
        _record(child_entry, action="split_from", by=by, agent=agent, parent=family_id,
                note=note)
    return entry


def with_labels(analysis: dict[str, Any], store: dict[str, Any]) -> dict[str, Any]:
    """The analysis with each family's label and history attached, for display."""
    labelled = json.loads(json.dumps(analysis))
    for view, found in labelled["families"].items():
        for record in found:
            entry = store.get("families", {}).get(record["family_id"])
            record["labelling"] = entry
    return labelled


# --- exports ------------------------------------------------------------------------------------------------------

FAMILY_COLUMNS = ("family_id", "view", "abstraction", "structural", "pattern", "occurrences",
                  "documents", "journal_count", "domain_count", "distinct_surface_patterns",
                  "filler_type_token_ratio", "semantic_consistency", "validation_rate",
                  "correction_rate", "error_rate", "deterministic_candidate",
                  "estimated_coverage_share", "label", "status")
SATURATION_COLUMNS = ("view", "kind", "documents", "patterns_mean", "patterns_min",
                      "patterns_max", "patterns_sd", "new_patterns_mean", "seed", "iterations")


def write(analysis: dict[str, Any], out: Path | str, *,
          labels: dict[str, Any] | None = None) -> dict[str, Any]:
    """Write the analysis as JSONL and CSV, with its configuration beside it."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    store = labels or {"families": {}}
    assessment = {entry["family_id"]: entry for view in analysis["assessment"]
                  for entry in analysis["assessment"][view]}
    files = []

    def jsonl(name: str, rows: Iterable[dict[str, Any]]) -> None:
        path = out / name
        count = 0
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                count += 1
        files.append({"file": name, "lines": count})

    all_families = [record for view in analysis["families"]
                    for record in analysis["families"][view]]
    jsonl("pattern_families.jsonl", all_families)
    jsonl("examples.jsonl", [{"family_id": record["family_id"], "view": record["view"],
                              **example}
                             for record in all_families for example in record["examples"]])
    jsonl("saturation.jsonl", [analysis["saturation"][view] for view in analysis["saturation"]]
          + [analysis["rarefaction"][view] for view in analysis["rarefaction"]])
    jsonl("novelty.jsonl", [entry for view in analysis["novelty"]
                            for entry in analysis["novelty"][view]])
    jsonl("comparisons.jsonl", [found for view in analysis["comparisons"]
                                for found in analysis["comparisons"][view].values()])
    jsonl("automation_assessment.jsonl", list(assessment.values()))

    path = out / "pattern_families.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FAMILY_COLUMNS)
        writer.writeheader()
        for record in all_families:
            entry = store.get("families", {}).get(record["family_id"]) or {}
            found = assessment.get(record["family_id"]) or {}
            writer.writerow({
                "family_id": record["family_id"], "view": record["view"],
                "abstraction": record["abstraction"], "structural": record["structural"],
                "pattern": record["pattern"], "occurrences": record["occurrences"],
                "documents": record["documents"], "journal_count": record["journal_count"],
                "domain_count": record["domain_count"],
                "distinct_surface_patterns":
                    record["lexical_diversity"]["distinct_surface_patterns"],
                "filler_type_token_ratio":
                    record["lexical_diversity"]["filler_type_token_ratio"],
                "semantic_consistency": record["semantic_consistency"]["overall"],
                "validation_rate": record["validation"]["validation_rate"],
                "correction_rate": record["validation"]["correction_rate"],
                "error_rate": record["error_rate"],
                "deterministic_candidate": found.get("deterministic_candidate"),
                "estimated_coverage_share":
                    (found.get("estimated_rule_coverage") or {}).get("share_of_findings"),
                "label": entry.get("label"), "status": entry.get("status")})
    files.append({"file": "pattern_families.csv", "lines": len(all_families)})

    path = out / "saturation.csv"
    rows = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SATURATION_COLUMNS)
        writer.writeheader()
        for source in (analysis["saturation"], analysis["rarefaction"]):
            for view, record in source.items():
                for point in record["curve"]:
                    writer.writerow({"view": view, "kind": record["kind"],
                                     "documents": point["documents"],
                                     "patterns_mean": point["patterns_mean"],
                                     "patterns_min": point["patterns_min"],
                                     "patterns_max": point["patterns_max"],
                                     "patterns_sd": point["patterns_sd"],
                                     "new_patterns_mean": point.get("new_patterns_mean"),
                                     "seed": record["seed"],
                                     "iterations": record["iterations"]})
                    rows += 1
    files.append({"file": "saturation.csv", "lines": rows})

    (out / "configuration.json").write_text(
        json.dumps(analysis["configuration"], ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps(analysis["summary"], ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "README.md").write_text(README, encoding="utf-8", newline="\n")
    manifest = {"format": "corpus-discovery-export/1", "version": DISCOVERY_VERSION,
                "configuration": analysis["configuration"], "files": files,
                "summary": analysis["summary"]}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return manifest


README = """# Pattern discovery and saturation analysis

One analysis of one corpus, at several abstraction levels. Everything here is
reproducible from `configuration.json`: the views used, the minimum support, the
random seed, the iteration count and a digest of the corpus it ran over.

| file | one row is |
|---|---|
| `pattern_families.jsonl` / `.csv` | one pattern family at one view, with its counts, lexical diversity, semantic consistency, validation and correction rates, and problems |
| `examples.jsonl` | one representative of one family: its sentence, its source passages, its controlled sentence, its roles and operations, and its dependency tree |
| `saturation.jsonl` / `.csv` | one discovery curve or rarefaction curve per view, over randomised orderings or repeated subsamples |
| `novelty.jsonl` | one finding in document order, and whether it brought a new structure, a lexical variation, or nothing new |
| `comparisons.jsonl` | pattern discovery split by section, journal or domain, or the reason that split was unavailable |
| `automation_assessment.jsonl` | one family's suitability for a deterministic rule, with every number labelled as an estimate or a measurement |

## What this does not show

**Saturation is the hypothesis under test, not a result reported here.** A
falling count of new patterns per document is consistent with saturation and
does not demonstrate it; over a small corpus the curve is dominated by how much
each document happens to contain. `configuration.json` carries the full list of
caveats, and every one of them is part of the output rather than a footnote.

A pattern family is an artefact of the abstraction that produced it. The same
corpus grouped by another view gives other families, which is why several views
are reported side by side and none is treated as the pattern representation.

`estimated_rule_coverage` is arithmetic over this corpus: the share of findings
a family accounts for. It is an upper bound on what one rule for that family
could cover, and it is not a measured extraction result.
"""
