"""Measuring what the rule library actually does, reproducibly and without a model.

A rule library is only worth having if someone can say how well it works, on
what, and compared with what. This module is that measurement. It is
deliberately unforgiving: it reports what the rules got wrong, how much of the
corpus they decline, and which of its own numbers it could not compute.

Nothing here calls a model. `llm_calls_avoided` and the token figures are
arithmetic over what the corpus already recorded, not a counterfactual
experiment, and they are labelled as such.

What it does:

- **Partitions by document** (`partition`), never by sentence. Two findings
  from one paper share its wording, its authors and its subject, so splitting
  sentences across train and test would leak the answer and flatter the
  library. The partition records its seed, and `leakage` re-checks the split it
  just made rather than trusting it.
- **Compares component by component** (`compare`). A claim is not a string: it
  is a source, a target, a normalized predicate, a direction, a modality, a
  negation and a set of contextual qualifiers. Each is reported on its own,
  because a library that gets the entities right and the direction backwards is
  not 86% correct, it is wrong in the way that matters most.
- **Counts under two criteria** (`strict`, `relaxed`), both defined in the
  report. One number for "precision" with no definition attached is how
  evaluations become unfalsifiable.
- **Evaluates the negatives too** (`evaluate_negatives`). A library that never
  abstains can look excellent on findings alone. Paragraphs a person confirmed
  hold no finding are the other half of the measurement - and where nobody has
  done that review, the report says the specificity was not measured rather
  than reporting a number built out of nothing.
- **Breaks every metric down by pattern family, journal and domain**, so
  "it works" can be challenged with "on what".
- **Guards against regression** (`regression`). A new rule that raises coverage
  while lowering precision is a change a test can fail on.
- **Repeats the whole thing at several corpus sizes and library versions**
  (`sweep`, `across_versions`, `longitudinal`), seeded, with machine-readable
  reports.

What it refuses to do: score a library against a reference nobody validated
without saying so on every page of the result. `reference_level="accepted"` is
the default; `"parsed"` is available for exploring a corpus whose controlled
sentences are still a model's unreviewed output, and every report it produces
carries `reference_validated: False`.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from apps.interstitial.engine.research import corpus_rules

EVAL_VERSION = "corpus-rule-eval/1"
REPORT_FORMAT = "corpus-rule-eval-report/1"
PARTITION_FORMAT = "corpus-rule-partition/1"
LONGITUDINAL_FORMAT = "corpus-rule-longitudinal/1"

DEFAULT_SEED = 20261129
DEFAULT_RATIOS = (0.6, 0.2, 0.2)
SPLITS = ("train", "validation", "test")
DEFAULT_FAMILY_VIEW = "dependency"
# How much of an entity's wording two spans must share before `relaxed` counts
# them as the same filler. Reported in every configuration, because it is a
# choice and not a fact.
OVERLAP_THRESHOLD = 0.5

# What a claim is made of. Each is scored on its own; `correct` is the
# conjunction, under whichever criterion the caller asked for.
COMPONENTS = ("source_entity", "target_entity", "predicate", "direction",
              "modality", "negation", "contexts")
STRICT = ("source_entity", "target_entity", "predicate", "direction", "modality", "negation")
RELAXED = ("predicate", "direction", "modality", "negation")

REFERENCE_LEVELS = {
    "accepted": "only findings whose controlled sentence a person accepted; the only level "
                "whose results are evidence about the rules rather than about a model's "
                "agreement with itself",
    "parsed": "any finding whose controlled sentence the grammar parsed, reviewed or not. "
              "For exploring a corpus that has not been reviewed yet. Results at this level "
              "measure agreement with unvalidated output and are marked as such.",
}

# What the guarded metrics are, for `regression`. Coverage may rise or fall as a
# library changes shape; precision may not quietly fall.
GUARDED = ("precision_strict", "recall_strict", "f1_strict", "precision_relaxed",
           "predicate_accuracy", "direction_accuracy", "negation_accuracy",
           "modality_accuracy", "specificity")

CAVEATS = (
    "A result is about the corpus it ran on. Four papers are four papers, and a "
    "precision measured over them is not a precision over the literature.",
    "The reference is the corpus's own controlled sentences. At reference_level "
    "'accepted' that reference is a person's validated reading; at 'parsed' it is a "
    "model's unreviewed output, and agreement with it is not accuracy.",
    "llm_calls_avoided counts the items the rules covered, one call per item in the "
    "rule-first arm. The token figures are the tokens the corpus recorded for the calls "
    "that produced those references, attributed equally across the findings that shared a "
    "call. They are an attribution over past spending, not a measured saving.",
    "Specificity is measured only over paragraphs a person confirmed hold no finding. A "
    "corpus where nobody has done that review has no specificity, and the report says so "
    "rather than defaulting it to 1.0.",
    "A rule's own provenance records the evaluation it was measured in "
    "(corpus_rules.record_validation). A rule with no validation entry has never been "
    "measured, whatever the library's reported totals.",
)


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def now() -> str:
    from apps.interstitial.engine import review_state
    return review_state.now()


# --- the reference ---------------------------------------------------------------------------

@dataclass
class Item:
    """One finding the library can be measured on, with what it is measured against."""

    finding: Any
    reference: dict[str, Any]
    family: str | None = None

    @property
    def sentence_id(self) -> str:
        return self.finding.sentence_id

    @property
    def doc_id(self) -> str:
        return self.finding.doc_id

    @property
    def analysis(self) -> dict[str, Any]:
        # `items_of` admits only findings that carry a parse.
        return self.finding.parse


def reference_of(finding: Any, *, level: str = "accepted") -> dict[str, Any] | None:
    """The validated claim a finding is measured against, or None with no guessing.

    The corpus's controlled sentence is the reference because it is the only
    representation that is both typed and checkable: the grammar parsed it, so
    its components are not a reading of a sentence but the sentence's own
    structure (CNL.md).
    """
    if level not in REFERENCE_LEVELS:
        raise ValueError(f"reference_level must be one of {', '.join(REFERENCE_LEVELS)}")
    found = finding.cnl or {}
    if found.get("parse_status") != "parsed":
        return None
    record = found.get("record")
    if not isinstance(record, dict) or not record.get("predicate"):
        return None
    if level == "accepted":
        reviewed = found.get("reviewed") or {}
        if reviewed.get("decision") != "accepted":
            return None
    return record


def items_of(findings: Sequence[Any], *, level: str = "accepted",
             family_view: str = DEFAULT_FAMILY_VIEW) -> tuple[list[Item], dict[str, int]]:
    """The findings that can be measured, and a census of the ones that cannot.

    The census matters as much as the items: an evaluation over 3 of 126
    findings is a different claim from an evaluation over 120, and the reason
    for each exclusion is the thing a reader needs in order to judge it.
    """
    from apps.interstitial.engine.research import corpus_discover as discover
    view = discover.VIEWS.get(family_view)
    chosen: list[Item] = []
    gaps = {"no_parse": 0, "no_controlled_sentence": 0, "not_parsed": 0,
            "not_accepted": 0, "usable": 0}
    for finding in findings:
        if finding.parse is None or not (finding.parse.get("sentences") or []):
            gaps["no_parse"] += 1
            continue
        found = finding.cnl or {}
        if not found:
            gaps["no_controlled_sentence"] += 1
            continue
        if found.get("parse_status") != "parsed":
            gaps["not_parsed"] += 1
            continue
        reference = reference_of(finding, level=level)
        if reference is None:
            gaps["not_accepted"] += 1
            continue
        gaps["usable"] += 1
        chosen.append(Item(finding=finding, reference=reference,
                           family=view.key(finding) if view else None))
    return chosen, gaps


# --- partitions: by document, and checked --------------------------------------------------

def partition(findings: Sequence[Any], *, seed: int = DEFAULT_SEED,
              ratios: Sequence[float] = DEFAULT_RATIOS, level: str = "accepted",
              family_view: str = DEFAULT_FAMILY_VIEW) -> dict[str, Any]:
    """Split the corpus by document, so no paper appears in two partitions.

    Documents are shuffled by the seed and dealt out whole. With few documents
    a ratio cannot be honoured exactly; the partition records what it actually
    produced rather than what was asked for, and `warnings` says when a split
    came out empty - which is a fact about the corpus, not a bug to be hidden
    by borrowing a document from another split.
    """
    if len(ratios) != 3 or abs(sum(ratios) - 1) > 1e-9:
        raise ValueError("ratios must be three numbers summing to 1 "
                         "(train, validation, test)")
    chosen, gaps = items_of(findings, level=level, family_view=family_view)
    documents = sorted({item.doc_id for item in chosen})
    order = list(documents)
    random.Random(seed).shuffle(order)
    counts = _deal(len(order), ratios)
    assigned: dict[str, str] = {}
    at = 0
    for split, count in zip(SPLITS, counts):
        for doc_id in order[at:at + count]:
            assigned[doc_id] = split
        at += count
    splits = {split: [item for item in chosen if assigned.get(item.doc_id) == split]
              for split in SPLITS}
    warnings = [f"the {split} split is empty: {len(documents)} document(s) cannot be "
                f"divided {', '.join(str(ratio) for ratio in ratios)} without one"
                for split in SPLITS if not splits[split]]
    out = {
        "format": PARTITION_FORMAT, "version": EVAL_VERSION, "seed": seed,
        "ratios": list(ratios), "reference_level": level,
        "reference_validated": level == "accepted",
        "documents": len(documents), "items": len(chosen), "gaps": gaps,
        "by_split": {split: {"documents": sorted({item.doc_id for item in items}),
                             "items": len(items),
                             "sentence_ids": sorted(item.sentence_id for item in items)}
                     for split, items in splits.items()},
        "assignment": assigned, "warnings": warnings,
        "corpus_digest": digest(sorted(item.sentence_id for item in chosen))[:16],
    }
    out["leakage"] = leakage(out)
    out["splits"] = splits
    return out


def _deal(total: int, ratios: Sequence[float]) -> list[int]:
    """How many documents each split gets. The remainder goes to train."""
    counts = [int(total * ratio) for ratio in ratios]
    while sum(counts) < total:
        counts[0] += 1
    while sum(counts) > total:
        counts[0] -= 1
    return counts


def leakage(found: dict[str, Any]) -> dict[str, Any]:
    """Re-check the split: no document and no sentence in two partitions.

    A partition function is exactly the kind of code that looks right and
    quietly leaks, so the result is verified rather than asserted.
    """
    documents: dict[str, list[str]] = {}
    sentences: dict[str, list[str]] = {}
    for split, entry in found["by_split"].items():
        for doc_id in entry["documents"]:
            documents.setdefault(doc_id, []).append(split)
        for sentence_id in entry["sentence_ids"]:
            sentences.setdefault(sentence_id, []).append(split)
    shared_documents = sorted(key for key, splits in documents.items() if len(splits) > 1)
    shared_sentences = sorted(key for key, splits in sentences.items() if len(splits) > 1)
    return {"documents_in_two_splits": shared_documents,
            "sentences_in_two_splits": shared_sentences,
            "clean": not shared_documents and not shared_sentences}


def folds_by(findings: Sequence[Any], *, key: str = "journal", level: str = "accepted",
             family_view: str = DEFAULT_FAMILY_VIEW) -> list[dict[str, Any]]:
    """Leave-one-group-out folds, for evaluating across journals or subdisciplines.

    Generalising to a journal the library has never seen is a different
    question from generalising to a held-out paper of a journal it has, and the
    brief asks for both. A corpus with one journal, or none recorded, produces
    no folds and says why.
    """
    chosen, gaps = items_of(findings, level=level, family_view=family_view)
    groups: dict[Any, list[Item]] = {}
    for item in chosen:
        groups.setdefault(getattr(item.finding, key, None), []).append(item)
    named = {value: items for value, items in groups.items() if value is not None}
    if len(named) < 2:
        return [{"format": PARTITION_FORMAT, "key": key, "folds": 0, "gaps": gaps,
                 "reason": f"{len(named)} distinct {key} value(s) in this corpus, so a "
                           f"leave-one-{key}-out evaluation is not possible"}]
    out = []
    for value, held in sorted(named.items(), key=lambda pair: str(pair[0])):
        rest = [item for other, items in named.items() if other != value for item in items]
        out.append({"format": PARTITION_FORMAT, "key": key, "held_out": value,
                    "held_out_items": held, "remainder_items": rest,
                    "held_out_documents": sorted({item.doc_id for item in held}),
                    "items": len(held), "remainder": len(rest), "gaps": gaps})
    return out


# --- comparing a claim with its reference ----------------------------------------------------

def fold(text: str | None) -> str:
    """Whitespace, case and edge punctuation are surface, not content."""
    return re.sub(r"\s+", " ", (text or "").strip().lower()).strip(" .,;:")


def overlap(left: str | None, right: str | None) -> float:
    """Token F1 between two fillers: how much of each other's wording they share."""
    first = [token for token in re.split(r"\W+", fold(left)) if token]
    second = [token for token in re.split(r"\W+", fold(right)) if token]
    if not first or not second:
        return 1.0 if not first and not second else 0.0
    shared = 0
    pool = list(second)
    for token in first:
        if token in pool:
            pool.remove(token)
            shared += 1
    if not shared:
        return 0.0
    precision, recall = shared / len(first), shared / len(second)
    return round(2 * precision * recall / (precision + recall), 4)


def _filler(record: dict[str, Any], role: str) -> str | None:
    found = record.get("source" if role == "source_entity" else "target") or {}
    return found.get("text")


def _contexts(record: dict[str, Any]) -> set[tuple[str, str]]:
    return {(entry.get("key"), fold(entry.get("text")))
            for entry in record.get("contexts") or []}


def compare(reference: dict[str, Any], produced: dict[str, Any] | None) -> dict[str, Any]:
    """One claim against another, component by component.

    `None` for produced means the library abstained, which is not a wrong
    answer and is not scored as one: every component is `produced: False` and
    the item counts as a false negative, never as a false positive.
    """
    if produced is None:
        return {"produced": False,
                "components": {name: {"compared": False} for name in COMPONENTS},
                "strict": False, "relaxed": False}
    components: dict[str, dict[str, Any]] = {}
    for role in ("source_entity", "target_entity"):
        want, got = _filler(reference, role), _filler(produced, role)
        components[role] = {"compared": True, "reference": want, "produced": got,
                            "match": fold(want) == fold(got),
                            "overlap": overlap(want, got)}
    want_predicate = (reference.get("predicate") or {}).get("name")
    got_predicate = (produced.get("predicate") or {}).get("name")
    components["predicate"] = {"compared": True, "reference": want_predicate,
                               "produced": got_predicate,
                               "match": want_predicate == got_predicate}
    want_direction = (reference.get("predicate") or {}).get("direction")
    got_direction = (produced.get("predicate") or {}).get("direction")
    components["direction"] = {"compared": True, "reference": want_direction,
                               "produced": got_direction,
                               "match": want_direction == got_direction}
    want_modality = (reference.get("modality") or {}).get("token")
    got_modality = (produced.get("modality") or {}).get("token")
    components["modality"] = {"compared": True, "reference": want_modality,
                              "produced": got_modality,
                              "match": want_modality == got_modality,
                              "hedging_match": bool(reference.get("hedged"))
                              == bool(produced.get("hedged"))}
    components["negation"] = {"compared": True, "reference": bool(reference.get("negated")),
                              "produced": bool(produced.get("negated")),
                              "match": bool(reference.get("negated"))
                              == bool(produced.get("negated"))}
    want_contexts, got_contexts = _contexts(reference), _contexts(produced)
    union = want_contexts | got_contexts
    components["contexts"] = {
        "compared": True,
        "reference": sorted(f"{key}:{text}" for key, text in want_contexts),
        "produced": sorted(f"{key}:{text}" for key, text in got_contexts),
        "match": want_contexts == got_contexts,
        "fidelity": round(len(want_contexts & got_contexts) / len(union), 4) if union else 1.0,
        "keys_match": {entry[0] for entry in want_contexts} == {entry[0]
                                                                for entry in got_contexts},
        "dropped": sorted(f"{key}:{text}" for key, text in want_contexts - got_contexts),
        "added": sorted(f"{key}:{text}" for key, text in got_contexts - want_contexts),
    }
    strict = all(components[name]["match"] for name in STRICT)
    relaxed = (all(components[name]["match"] for name in RELAXED)
               and components["source_entity"]["overlap"] >= OVERLAP_THRESHOLD
               and components["target_entity"]["overlap"] >= OVERLAP_THRESHOLD)
    return {"produced": True, "components": components, "strict": strict, "relaxed": relaxed}


def _best(reference: dict[str, Any],
          candidates: Sequence[dict[str, Any]]) -> tuple[dict[str, Any] | None, int]:
    """The candidate closest to the reference, and how many others there were.

    A passage may yield several claims. Scoring the library against whichever
    one it happened to produce first would be generous; scoring it against its
    best is the weakest assumption that is still fair, and the extras are
    counted as spurious rather than ignored.
    """
    if not candidates:
        return None, 0
    scored = []
    for candidate in candidates:
        comparison = compare(reference, candidate.get("record"))
        score = (comparison["strict"], comparison["relaxed"],
                 comparison["components"]["predicate"]["match"],
                 comparison["components"]["source_entity"]["overlap"]
                 + comparison["components"]["target_entity"]["overlap"])
        scored.append((score, candidate))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1], len(candidates) - 1


# --- evaluating a library --------------------------------------------------------------------

def evaluate(rules: Sequence[dict[str, Any]], items: Sequence[Item], *,
             name: str = "test", reference_level: str = "accepted",
             groundings: dict[str, dict[str, Any]] | None = None,
             examples: int = 5, tokens: dict[str, dict[str, Any]] | None = None,
             negatives: Sequence[dict[str, Any]] = (),
             note: str | None = None) -> dict[str, Any]:
    """Run the library over the items and report everything it did.

    `rule-only`, always: an evaluation that could fall back to a model would be
    measuring the pair, not the library, and the number everyone would quote is
    the pair's.
    """
    rows: list[dict[str, Any]] = []
    for item in items:
        report = corpus_rules.extract(item.analysis, rules=rules, mode="rule-only",
                                      groundings=groundings, passage_id=item.sentence_id)
        candidate, spurious = _best(item.reference, report["findings"])
        comparison = compare(item.reference, (candidate or {}).get("record"))
        conflicted = bool(report["conflicts"])
        rows.append({
            "sentence_id": item.sentence_id, "doc_id": item.doc_id,
            "finding_id": item.finding.finding_id,
            "journal": item.finding.journal, "domain": item.finding.domain,
            "section": item.finding.section, "family": item.family,
            "sentence": item.finding.sentence,
            "reference": item.reference, "produced": (candidate or {}).get("record"),
            "controlled_sentence": (candidate or {}).get("controlled_sentence"),
            "rules": (candidate or {}).get("rules") or [],
            "spurious": spurious, "conflicted": conflicted,
            "abstentions": [entry.get("abstention") for entry in report["abstentions"]],
            "reasons": [reason for entry in report["abstentions"]
                        for reason in (entry.get("reasons") or [])],
            "comparison": comparison,
        })
    out: dict[str, Any] = {
        "format": REPORT_FORMAT, "version": EVAL_VERSION, "rules_version":
            corpus_rules.RULES_VERSION, "name": name, "at": now(),
        "reference_level": reference_level,
        "reference_validated": reference_level == "accepted",
        "mode": "rule-only",
        "criteria": {"strict": f"all of {', '.join(STRICT)} match exactly (entities after "
                               "whitespace, case and edge punctuation are folded)",
                     "relaxed": f"all of {', '.join(RELAXED)} match and each entity shares "
                                f"at least {OVERLAP_THRESHOLD} token F1 with its reference"},
        "library": [{"rule_id": rule["rule_id"], "version": rule["version"],
                     "status": rule["status"]} for rule in rules],
        "library_digest": digest([[rule["rule_id"], rule["version"]] for rule in rules])[:16],
        "corpus_digest": digest(sorted(item.sentence_id for item in items))[:16],
        "items": len(items),
        "documents": len(sorted({item.doc_id for item in items})),
        "note": note,
        "caveats": list(CAVEATS),
    }
    out.update(_metrics(rows))
    out["by_family"] = _grouped(rows, "family")
    out["by_journal"] = _grouped(rows, "journal")
    out["by_domain"] = _grouped(rows, "domain")
    out["by_section"] = _grouped(rows, "section")
    out["by_rule"] = _by_rule(rows, rules)
    out["llm"] = _llm(rows, tokens)
    out["negatives"] = evaluate_negatives(rules, negatives, groundings=groundings)
    out["specificity"] = out["negatives"].get("specificity")
    out["examples"] = _examples(rows, examples)
    out["rows"] = rows
    return out


def _metrics(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Precision, recall and F1 under both criteria, plus the component accuracies."""
    produced = [row for row in rows if row["comparison"]["produced"]]
    conflicted = [row for row in rows if row["conflicted"]]
    out: dict[str, Any] = {
        "produced": len(produced), "abstained": len(rows) - len(produced),
        "conflicted": len(conflicted),
        "spurious": sum(row["spurious"] for row in rows),
        "programmatic_coverage": _ratio(len(produced), len(rows)),
        "abstention_rate": _ratio(len(rows) - len(produced), len(rows)),
    }
    claims = len(produced) + sum(row["spurious"] for row in rows)
    for criterion in ("strict", "relaxed"):
        true_positive = sum(1 for row in produced if row["comparison"][criterion])
        false_positive = claims - true_positive
        # Every item carries exactly one reference, so a wrong answer is both a
        # false positive and a missed finding. Counting only the abstentions as
        # false negatives would let a library improve its recall by answering
        # wrongly instead of declining.
        false_negative = len(rows) - true_positive
        precision = _ratio(true_positive, claims)
        recall = _ratio(true_positive, len(rows))
        out[f"true_positive_{criterion}"] = true_positive
        out[f"false_positive_{criterion}"] = false_positive
        out[f"false_negative_{criterion}"] = false_negative
        out[f"precision_{criterion}"] = precision
        out[f"recall_{criterion}"] = recall
        out[f"f1_{criterion}"] = (
            round(2 * precision * recall / (precision + recall), 4)
            if precision and recall else (0.0 if precision is not None
                                          and recall is not None else None))
        out[f"claims_{criterion}"] = claims
        # Both rates are per item, so they can be read beside the coverage: how
        # often the library asserts something wrong, and how often the corpus's
        # finding does not come back.
        out[f"false_positive_rate_{criterion}"] = _ratio(false_positive, len(rows))
        out[f"false_negative_rate_{criterion}"] = _ratio(false_negative, len(rows))
    components: dict[str, Any] = {}
    for name in COMPONENTS:
        compared = [row for row in produced if row["comparison"]["components"][name]["compared"]]
        matched = sum(1 for row in compared
                      if row["comparison"]["components"][name]["match"])
        entry: dict[str, Any] = {"compared": len(compared), "matched": matched,
                                 "accuracy": _ratio(matched, len(compared))}
        if name in ("source_entity", "target_entity"):
            scores = [row["comparison"]["components"][name]["overlap"] for row in compared]
            entry["mean_overlap"] = round(statistics.fmean(scores), 4) if scores else None
        if name == "contexts":
            scores = [row["comparison"]["components"][name]["fidelity"] for row in compared]
            entry["mean_fidelity"] = round(statistics.fmean(scores), 4) if scores else None
            entry["dropped"] = sum(len(row["comparison"]["components"][name]["dropped"])
                                   for row in compared)
            entry["added"] = sum(len(row["comparison"]["components"][name]["added"])
                                 for row in compared)
        if name == "modality":
            hedging = sum(1 for row in compared
                          if row["comparison"]["components"][name]["hedging_match"])
            entry["hedging_accuracy"] = _ratio(hedging, len(compared))
        components[name] = entry
    out["components"] = components
    # The named metrics the brief asks for, spelled out rather than left to be
    # read off the component table.
    out["predicate_accuracy"] = components["predicate"]["accuracy"]
    out["direction_accuracy"] = components["direction"]["accuracy"]
    out["modality_accuracy"] = components["modality"]["accuracy"]
    out["negation_accuracy"] = components["negation"]["accuracy"]
    out["contextual_fidelity"] = components["contexts"]["mean_fidelity"]
    out["entity_accuracy"] = _ratio(
        sum(1 for row in produced
            if row["comparison"]["components"]["source_entity"]["match"]
            and row["comparison"]["components"]["target_entity"]["match"]), len(produced))
    confusion: dict[str, int] = {}
    for row in produced:
        entry = row["comparison"]["components"]["predicate"]
        if not entry["match"]:
            confusion[f"{entry['reference']} -> {entry['produced']}"] = confusion.get(
                f"{entry['reference']} -> {entry['produced']}", 0) + 1
    out["predicate_confusion"] = dict(sorted(confusion.items(), key=lambda pair: -pair[1]))
    reversals = sum(1 for row in produced
                    if row["comparison"]["components"]["direction"]["compared"]
                    and {row["comparison"]["components"]["direction"]["reference"],
                         row["comparison"]["components"]["direction"]["produced"]}
                    == {"positive", "negative"})
    out["direction_reversals"] = reversals
    out["abstention_reasons"] = _reasons(rows)
    return out


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _reasons(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Why the library declined, counted. The first thing to read after coverage."""
    counts: dict[str, int] = {}
    for row in rows:
        if row["comparison"]["produced"]:
            continue
        for reason in row["reasons"] or ["no rule was attempted"]:
            key = re.sub(r"'[^']*'", "'...'", reason)
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda pair: -pair[1]))


def _grouped(rows: Sequence[dict[str, Any]], key: str) -> dict[str, Any]:
    """Every headline metric again, per family, journal, domain or section."""
    groups: dict[Any, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row.get(key), []).append(row)
    out = {}
    for value, group in sorted(groups.items(), key=lambda pair: str(pair[0])):
        produced = [row for row in group if row["comparison"]["produced"]]
        correct = sum(1 for row in produced if row["comparison"]["strict"])
        out[str(value)] = {
            "items": len(group), "produced": len(produced),
            "programmatic_coverage": _ratio(len(produced), len(group)),
            "true_positive_strict": correct,
            "precision_strict": _ratio(correct, len(produced)),
            "recall_strict": _ratio(correct, len(group)),
            "documents": len(sorted({row["doc_id"] for row in group})),
        }
    return out


def _by_rule(rows: Sequence[dict[str, Any]],
             rules: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """What each rule did, so a rule can carry its own evaluation afterwards."""
    out = {rule["rule_id"]: {"version": rule["version"], "status": rule["status"],
                             "fired": 0, "correct_strict": 0, "correct_relaxed": 0,
                             "wrong": []}
           for rule in rules}
    for row in rows:
        for rule_id in row["rules"]:
            entry = out.setdefault(rule_id, {"version": None, "status": None, "fired": 0,
                                             "correct_strict": 0, "correct_relaxed": 0,
                                             "wrong": []})
            entry["fired"] += 1
            if row["comparison"]["strict"]:
                entry["correct_strict"] += 1
            if row["comparison"]["relaxed"]:
                entry["correct_relaxed"] += 1
            else:
                entry["wrong"].append(row["sentence_id"])
    for entry in out.values():
        entry["precision_strict"] = _ratio(entry["correct_strict"], entry["fired"])
        entry["wrong"] = entry["wrong"][:10]
    return out


def _llm(rows: Sequence[dict[str, Any]],
         tokens: dict[str, dict[str, Any]] | None) -> dict[str, Any]:
    """Calls and tokens the rules would have made unnecessary, as an attribution."""
    covered = [row for row in rows if row["comparison"]["produced"]]
    out: dict[str, Any] = {"items": len(rows), "calls_avoided": len(covered),
           "calls_still_needed": len(rows) - len(covered),
           "call_reduction": _ratio(len(covered), len(rows)),
           "note": "one call per item in the rule-first arm. This is arithmetic over the "
                   "items the rules covered, not a measured saving: no model was called in "
                   "this evaluation."}
    if not tokens:
        out["tokens_attributed"] = None
        out["tokens_note"] = ("no token costs were supplied, so the token figures were not "
                              "computed. `load_token_costs(papers)` reads them from the "
                              "calls the corpus recorded.")
        return out
    attributed = {"input_tokens": 0, "output_tokens": 0, "items": 0, "missing": 0}
    for row in covered:
        entry = tokens.get(row["sentence_id"])
        if not entry:
            attributed["missing"] += 1
            continue
        attributed["items"] += 1
        attributed["input_tokens"] += entry.get("input_tokens") or 0
        attributed["output_tokens"] += entry.get("output_tokens") or 0
    out["tokens_attributed"] = attributed
    out["tokens_note"] = ("the tokens the corpus recorded for the calls that produced these "
                          "references, attributed equally across the findings that shared a "
                          "call. Past spending, attributed; not a counterfactual.")
    return out


def _examples(rows: Sequence[dict[str, Any]], limit: int) -> dict[str, Any]:
    """A handful of each failure, because a metric is not a diagnosis."""
    def shown(row):
        return {"sentence_id": row["sentence_id"], "sentence": row["sentence"],
                "reference": _claim(row["reference"]),
                "produced": _claim(row["produced"]),
                "controlled_sentence": row["controlled_sentence"],
                "rules": row["rules"], "reasons": row["reasons"][:3]}
    wrong = [row for row in rows if row["comparison"]["produced"]
             and not row["comparison"]["strict"]]
    missed = [row for row in rows if not row["comparison"]["produced"]]
    return {"wrong": [shown(row) for row in wrong[:limit]],
            "missed": [shown(row) for row in missed[:limit]],
            "correct": [shown(row) for row in rows
                        if row["comparison"]["strict"]][:limit]}


def _claim(record: dict[str, Any] | None) -> str | None:
    if not record:
        return None
    modality = (record.get("modality") or {}).get("token") or ""
    return (f"[{_filler(record, 'source_entity')}] {modality} "
            f"{'NOT ' if record.get('negated') else ''}"
            f"{(record.get('predicate') or {}).get('name')} "
            f"[{_filler(record, 'target_entity')}]").strip()


# --- the negatives: passages confirmed to hold no finding --------------------------------

def evaluate_negatives(rules: Sequence[dict[str, Any]],
                       negatives: Sequence[dict[str, Any]], *,
                       groundings: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run the library over paragraphs a person confirmed are empty.

    The other half of the measurement. A library that fires on a paragraph
    somebody has read and found nothing in has produced a false positive, and
    no amount of precision over findings makes that acceptable.
    """
    if not negatives:
        return {"items": 0, "specificity": None,
                "note": "no paragraph in this corpus has been confirmed to hold no finding "
                        "(`warp_cli.py cover --status confirmed_absent`), so specificity "
                        "was not measured. It is not 1.0; it is unknown."}
    true_negative, false_positive, fired = 0, 0, []
    for entry in negatives:
        analysis = entry.get("analysis") or entry
        report = corpus_rules.extract(analysis, rules=rules, mode="rule-only",
                                      groundings=groundings,
                                      passage_id=entry.get("unit_id"),
                                      confirmed_empty=True)
        if report["findings"]:
            false_positive += 1
            fired.append({"unit_id": entry.get("unit_id"),
                          "doc_id": entry.get("doc_id"),
                          "claims": [_claim(finding.get("record"))
                                     for finding in report["findings"]],
                          "rules": sorted({rule_id for finding in report["findings"]
                                           for rule_id in finding.get("rules") or []})})
        else:
            true_negative += 1
    return {"items": len(negatives), "true_negative": true_negative,
            "false_positive": false_positive,
            "specificity": _ratio(true_negative, len(negatives)),
            "false_positives": fired[:10],
            "note": "paragraphs a person recorded as confirmed_absent. A rule firing here "
                    "is a false positive against a labelled negative, not an uncovered "
                    "passage."}


def load_negatives(papers: Iterable[tuple[dict[str, Any], Path]], *,
                   statuses: Sequence[str] = ("confirmed_absent",)) -> list[dict[str, Any]]:
    """The confirmed-empty paragraphs of saved papers, as parsed analyses.

    Read from the cached document analysis, so this needs no parser and no
    model. A paper with no cached parse contributes nothing and is counted in
    the `skipped` entry rather than passed over silently.
    """
    from apps.interstitial.engine import corpus, corpus_parse
    out: list[dict[str, Any]] = []
    for state, directory in papers:
        structure = corpus.load_structure(Path(directory), state)
        document = corpus_parse.load_document_analysis(state, Path(directory))
        if structure is None or document is None:
            continue
        for row in corpus.coverage(state, structure):
            if row["status"] not in statuses:
                continue
            view = corpus_parse.passage_view(document, {"passage_id": row["unit_id"],
                                                        "text_id": row.get("text_id"),
                                                        "start": row["start"],
                                                        "end": row["end"]})
            if not view.get("sentences"):
                continue
            out.append({"unit_id": row["unit_id"], "doc_id": row.get("doc_id"),
                        "paper_id": row.get("paper_id"), "status": row["status"],
                        "section": row.get("section"), "analysis": view})
    return out


def load_token_costs(papers: Iterable[tuple[dict[str, Any], Path]]) -> dict[str, Any]:
    """What the recorded model calls cost, attributed per finding.

    A controlled sentence is generated for several findings in one call, and
    each of them stores the same call record. The tokens are therefore divided
    equally across the findings that share a call - an attribution, which the
    report says plainly rather than presenting it as a per-sentence cost.
    """
    from apps.interstitial.engine import corpus
    out: dict[str, Any] = {}
    for state, _ in papers:
        doc_id = corpus.doc_id_of(state)
        shared: dict[str, list[str]] = {}
        calls: dict[str, dict[str, Any]] = {}
        for finding in state.get("findings") or []:
            found = finding.get("cnl")
            call = (found or {}).get("call")
            if not isinstance(call, dict):
                continue
            run_id = (corpus.run_of(state, finding) or {}).get("run_id") or ""
            sentence_id = corpus.sentence_id(doc_id, run_id, finding["finding_id"])
            key = digest(call)[:16]
            shared.setdefault(key, []).append(sentence_id)
            calls[key] = call
        for key, sentence_ids in shared.items():
            call = calls[key]
            count = len(sentence_ids)
            for sentence_id in sentence_ids:
                out[sentence_id] = {
                    "input_tokens": round((call.get("input_tokens") or 0) / count, 2),
                    "output_tokens": round((call.get("output_tokens") or 0) / count, 2),
                    "shared_with": count, "call_digest": key,
                }
    return out


# --- regression -------------------------------------------------------------------------------

def regression(baseline: dict[str, Any], current: dict[str, Any], *,
               tolerance: float = 0.0,
               guarded: Sequence[str] = GUARDED) -> dict[str, Any]:
    """Did this library get worse? The question a test can fail on.

    Coverage is allowed to move in either direction - a library that abstains
    more may be a better library - but a guarded metric falling by more than
    the tolerance is a regression, and a metric that was measured before and
    cannot be measured now is one too.
    """
    deltas, degradations, improvements, unmeasured = {}, [], [], []
    for metric in guarded:
        was, now_value = baseline.get(metric), current.get(metric)
        if was is None and now_value is None:
            continue
        if now_value is None:
            unmeasured.append(f"{metric} was {was} and is no longer measured")
            continue
        if was is None:
            deltas[metric] = {"baseline": None, "current": now_value, "delta": None}
            continue
        delta = round(now_value - was, 6)
        deltas[metric] = {"baseline": was, "current": now_value, "delta": delta}
        if delta < -tolerance:
            degradations.append(f"{metric} fell from {was} to {now_value} "
                                f"({delta:+.4f})")
        elif delta > tolerance:
            improvements.append(f"{metric} rose from {was} to {now_value} ({delta:+.4f})")
    comparable = (baseline.get("corpus_digest") == current.get("corpus_digest")
                  and baseline.get("reference_level") == current.get("reference_level"))
    return {
        "format": "corpus-rule-regression/1", "version": EVAL_VERSION,
        "passed": not degradations and not unmeasured and comparable,
        "comparable": comparable,
        "comparability_note": (
            "" if comparable else
            "the two reports were not computed over the same corpus or at the same "
            "reference level, so their metrics are not comparable and the result is a "
            "failure rather than a pass"),
        "tolerance": tolerance, "deltas": deltas,
        "degradations": degradations, "improvements": improvements,
        "unmeasured": unmeasured,
        "coverage": {"baseline": baseline.get("programmatic_coverage"),
                     "current": current.get("programmatic_coverage"),
                     "note": "not guarded: a library that covers less may be a better "
                             "library. Precision is guarded; coverage is reported."},
        "baseline": {"name": baseline.get("name"), "at": baseline.get("at"),
                     "library_digest": baseline.get("library_digest")},
        "current": {"name": current.get("name"), "at": current.get("at"),
                    "library_digest": current.get("library_digest")},
    }


def save_baseline(path: Path | str, report: dict[str, Any]) -> None:
    """A report without its rows: a baseline is for comparing, not for reading."""
    slim = {key: value for key, value in report.items() if key not in ("rows", "examples")}
    Path(path).write_text(json.dumps(slim, indent=2, ensure_ascii=False, default=str),
                          encoding="utf-8")


def load_baseline(path: Path | str) -> dict[str, Any] | None:
    found = Path(path)
    if not found.exists():
        return None
    return json.loads(found.read_text(encoding="utf-8"))


# --- longitudinal: corpus sizes and library versions ------------------------------------

def sweep(rules: Sequence[dict[str, Any]], findings: Sequence[Any], *,
          sizes: Sequence[int] | None = None, iterations: int = 5,
          seed: int = DEFAULT_SEED, reference_level: str = "accepted",
          family_view: str = DEFAULT_FAMILY_VIEW,
          tokens: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The same library measured over corpora of growing size, by document.

    Documents, not sentences, so a size-two corpus is two papers and not two
    sentences of one. Each size is sampled `iterations` times from the seed, and
    the spread is reported beside the mean: a metric whose standard deviation is
    larger than the difference between two sizes has not told you anything.
    """
    chosen, gaps = items_of(findings, level=reference_level, family_view=family_view)
    documents = sorted({item.doc_id for item in chosen})
    sizes = list(sizes or range(1, len(documents) + 1))
    by_size = []
    for size in sizes:
        if size < 1 or size > len(documents):
            continue
        runs: list[dict[str, Any]] = []
        for iteration in range(iterations):
            sampler = random.Random(f"{seed}-{size}-{iteration}")
            sample = set(sampler.sample(documents, size))
            items = [item for item in chosen if item.doc_id in sample]
            if not items:
                continue
            report = evaluate(rules, items, name=f"size-{size}-{iteration}",
                              reference_level=reference_level, tokens=tokens, examples=0)
            runs.append({"documents": sorted(sample), "items": len(items),
                         **{metric: report.get(metric) for metric in
                            ("programmatic_coverage", "precision_strict", "recall_strict",
                             "f1_strict", "predicate_accuracy", "direction_accuracy",
                             "negation_accuracy", "modality_accuracy")}})
        by_size.append({"documents": size, "iterations": len(runs),
                        "items_mean": round(statistics.fmean([run["items"] for run in runs]), 2)
                        if runs else None,
                        "metrics": _spread(runs), "runs": runs})
    return {"format": LONGITUDINAL_FORMAT, "version": EVAL_VERSION, "kind": "corpus_size",
            "seed": seed, "iterations": iterations, "sizes": sizes,
            "reference_level": reference_level, "reference_validated":
                reference_level == "accepted",
            "documents_available": len(documents), "items_available": len(chosen),
            "gaps": gaps, "by_size": by_size,
            "library_digest": digest([[rule["rule_id"], rule["version"]]
                                      for rule in rules])[:16],
            "caveats": list(CAVEATS) + [
                "A trend over this many documents is a trend over this many documents. The "
                "spread per size is reported so a reader can see whether a difference "
                "between two sizes is larger than the noise within one."]}


def _spread(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for metric in ("programmatic_coverage", "precision_strict", "recall_strict", "f1_strict",
                   "predicate_accuracy", "direction_accuracy", "negation_accuracy",
                   "modality_accuracy"):
        values = [run[metric] for run in runs if run.get(metric) is not None]
        out[metric] = {
            "mean": round(statistics.fmean(values), 4) if values else None,
            "stdev": round(statistics.stdev(values), 4) if len(values) > 1 else None,
            "minimum": min(values) if values else None,
            "maximum": max(values) if values else None,
            "measured_in": len(values),
        }
    return out


def across_versions(libraries: Sequence[tuple[str, Sequence[dict[str, Any]]]],
                    items: Sequence[Item], *, reference_level: str = "accepted",
                    tokens: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """One report per library version, over one fixed corpus.

    The other axis of the longitudinal question: as the rule library grows, does
    it cover more without getting worse? Each entry carries the library's digest,
    so a number can be tied to the exact rules that produced it.
    """
    entries = []
    previous = None
    for name, rules in libraries:
        report = evaluate(rules, items, name=name, reference_level=reference_level,
                          tokens=tokens, examples=0)
        entry = {"name": name, "rules": len(rules),
                 "library_digest": report["library_digest"],
                 **{metric: report.get(metric) for metric in
                    ("items", "produced", "programmatic_coverage", "abstention_rate",
                     "precision_strict", "recall_strict", "f1_strict", "precision_relaxed",
                     "predicate_accuracy", "direction_accuracy", "negation_accuracy",
                     "modality_accuracy", "contextual_fidelity", "specificity")}}
        entry["regression_against_previous"] = (
            regression(previous, report) if previous is not None else None)
        entries.append(entry)
        previous = report
    return {"format": LONGITUDINAL_FORMAT, "version": EVAL_VERSION,
            "kind": "library_version", "reference_level": reference_level,
            "reference_validated": reference_level == "accepted",
            "corpus_digest": digest(sorted(item.sentence_id for item in items))[:16],
            "items": len(items), "versions": entries, "caveats": list(CAVEATS)}


def longitudinal(libraries: Sequence[tuple[str, Sequence[dict[str, Any]]]],
                 findings: Sequence[Any], *, sizes: Sequence[int] | None = None,
                 iterations: int = 5, seed: int = DEFAULT_SEED,
                 reference_level: str = "accepted",
                 family_view: str = DEFAULT_FAMILY_VIEW,
                 tokens: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Both axes at once: corpus size for the newest library, and every version."""
    chosen, _ = items_of(findings, level=reference_level, family_view=family_view)
    newest = libraries[-1][1] if libraries else ()
    return {"format": LONGITUDINAL_FORMAT, "version": EVAL_VERSION, "at": now(),
            "reference_level": reference_level,
            "by_corpus_size": sweep(newest, findings, sizes=sizes, iterations=iterations,
                                    seed=seed, reference_level=reference_level,
                                    family_view=family_view, tokens=tokens),
            "by_library_version": across_versions(libraries, chosen,
                                                  reference_level=reference_level,
                                                  tokens=tokens),
            "caveats": list(CAVEATS)}


# --- machine-readable output ------------------------------------------------------------------

ROW_FIELDS = ("sentence_id", "doc_id", "finding_id", "journal", "domain", "section", "family",
              "produced", "strict", "relaxed", "rules", "reference_claim", "produced_claim",
              "predicate_reference", "predicate_produced", "direction_reference",
              "direction_produced", "modality_reference", "modality_produced",
              "negation_reference", "negation_produced", "source_overlap", "target_overlap",
              "context_fidelity", "spurious", "conflicted", "abstention_reasons")


def _flat(row: dict[str, Any]) -> dict[str, Any]:
    comparison = row["comparison"]
    components = comparison["components"]

    def part(name, field_name, default=None):
        entry = components.get(name) or {}
        return entry.get(field_name, default)

    return {
        "sentence_id": row["sentence_id"], "doc_id": row["doc_id"],
        "finding_id": row["finding_id"], "journal": row["journal"], "domain": row["domain"],
        "section": row["section"], "family": row["family"],
        "produced": comparison["produced"], "strict": comparison["strict"],
        "relaxed": comparison["relaxed"], "rules": " ".join(row["rules"]),
        "reference_claim": _claim(row["reference"]),
        "produced_claim": _claim(row["produced"]),
        "predicate_reference": part("predicate", "reference"),
        "predicate_produced": part("predicate", "produced"),
        "direction_reference": part("direction", "reference"),
        "direction_produced": part("direction", "produced"),
        "modality_reference": part("modality", "reference"),
        "modality_produced": part("modality", "produced"),
        "negation_reference": part("negation", "reference"),
        "negation_produced": part("negation", "produced"),
        "source_overlap": part("source_entity", "overlap"),
        "target_overlap": part("target_entity", "overlap"),
        "context_fidelity": part("contexts", "fidelity"),
        "spurious": row["spurious"], "conflicted": row["conflicted"],
        "abstention_reasons": " | ".join(row["reasons"][:3]),
    }


def write(report: dict[str, Any], directory: Path | str, *,
          longitudinal_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """The whole evaluation on disk: JSONL, CSV, the summary and a manifest."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    files = []

    rows = report.get("rows") or []
    path = directory / "items.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    files.append({"file": "items.jsonl", "records": len(rows),
                  "what": "one row per evaluated finding, with its reference, what the "
                          "library produced and every component comparison"})

    path = directory / "items.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(ROW_FIELDS))
        writer.writeheader()
        for row in rows:
            writer.writerow(_flat(row))
    files.append({"file": "items.csv", "records": len(rows),
                  "what": "the same rows, flattened for a spreadsheet"})

    summary = {key: value for key, value in report.items() if key not in ("rows",)}
    (directory / "report.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    files.append({"file": "report.json", "records": 1,
                  "what": "every metric, the criteria that define them, the breakdowns, the "
                          "examples and the caveats"})

    for name, group in (("by_family", report.get("by_family") or {}),
                        ("by_journal", report.get("by_journal") or {}),
                        ("by_rule", report.get("by_rule") or {})):
        path = directory / f"{name}.csv"
        keys = sorted({key for entry in group.values() for key in entry})
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=[name] + keys)
            writer.writeheader()
            for value, entry in group.items():
                writer.writerow({name: value,
                                 **{key: _cell(entry.get(key)) for key in keys}})
        files.append({"file": f"{name}.csv", "records": len(group),
                      "what": f"every metric broken down by {name.replace('by_', '')}"})

    if longitudinal_report is not None:
        (directory / "longitudinal.json").write_text(
            json.dumps(longitudinal_report, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8")
        files.append({"file": "longitudinal.json", "records": 1,
                      "what": "the same library at several corpus sizes, and every library "
                              "version over one corpus"})

    (directory / "README.md").write_text(_readme(report, files), encoding="utf-8")
    files.append({"file": "README.md", "records": 1,
                  "what": "what this evaluation measured, and what it does not support"})

    manifest = {
        "format": "corpus-rule-eval-manifest/1", "version": EVAL_VERSION,
        "written": now(), "name": report.get("name"),
        "reference_level": report.get("reference_level"),
        "reference_validated": report.get("reference_validated"),
        "library_digest": report.get("library_digest"),
        "corpus_digest": report.get("corpus_digest"),
        "items": report.get("items"), "documents": report.get("documents"),
        "headline": {metric: report.get(metric) for metric in
                     ("programmatic_coverage", "abstention_rate", "precision_strict",
                      "recall_strict", "f1_strict", "predicate_accuracy",
                      "direction_accuracy", "negation_accuracy", "modality_accuracy",
                      "contextual_fidelity", "specificity")},
        "files": files, "caveats": list(CAVEATS),
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return manifest


def _cell(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _readme(report: dict[str, Any], files: Sequence[dict[str, Any]] = ()) -> str:
    lines = [
        f"# Rule evaluation: {report.get('name')}",
        "",
        f"Written {report.get('at')} by `corpus_rules_eval.py` ({EVAL_VERSION}).",
        "No model was called to produce anything in this directory.",
        "",
        "## What was measured",
        "",
        f"- {report.get('items')} finding(s) over {report.get('documents')} document(s)",
        f"- library: {len(report.get('library') or [])} rule(s), digest "
        f"`{report.get('library_digest')}`",
        f"- reference level: `{report.get('reference_level')}` - "
        f"{REFERENCE_LEVELS.get(str(report.get('reference_level')), '')}",
        f"- reference validated: **{report.get('reference_validated')}**",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "| --- | --- |",
    ]
    for metric in ("programmatic_coverage", "abstention_rate", "precision_strict",
                   "recall_strict", "f1_strict", "precision_relaxed", "predicate_accuracy",
                   "direction_accuracy", "negation_accuracy", "modality_accuracy",
                   "contextual_fidelity", "entity_accuracy", "specificity"):
        value = report.get(metric)
        lines.append(f"| {metric} | {'not measured' if value is None else value} |")
    lines += [
        "",
        "`precision_strict` requires " + report.get("criteria", {}).get("strict", ""),
        "",
        "`precision_relaxed` requires " + report.get("criteria", {}).get("relaxed", ""),
        "",
        "## What this does not support",
        "",
    ]
    lines += [f"- {caveat}" for caveat in report.get("caveats") or CAVEATS]
    lines += ["", "## Files", "", "| File | Records | What |", "| --- | --- | --- |"]
    lines += [f"| `{entry['file']}` | {entry['records']} | {entry['what']} |"
              for entry in files]
    return "\n".join(lines) + "\n"


def summarize(report: dict[str, Any]) -> list[str]:
    """The report as lines for a terminal, with the unmeasured named as unmeasured."""
    lines = [
        f"{report['name']}: {report['items']} finding(s) over {report['documents']} "
        f"document(s), {len(report['library'])} rule(s)",
        f"reference level {report['reference_level']} "
        f"(validated: {report['reference_validated']})",
        f"coverage {_shown(report['programmatic_coverage'])}, "
        f"abstention {_shown(report['abstention_rate'])}, "
        f"{report['produced']} produced, {report['conflicted']} conflicted",
        f"strict   P {_shown(report['precision_strict'])} "
        f"R {_shown(report['recall_strict'])} F1 {_shown(report['f1_strict'])} "
        f"(TP {report['true_positive_strict']}, FP {report['false_positive_strict']}, "
        f"FN {report['false_negative_strict']})",
        f"relaxed  P {_shown(report['precision_relaxed'])} "
        f"R {_shown(report['recall_relaxed'])} F1 {_shown(report['f1_relaxed'])}",
        f"predicate {_shown(report['predicate_accuracy'])}, "
        f"direction {_shown(report['direction_accuracy'])} "
        f"({report['direction_reversals']} reversal(s)), "
        f"negation {_shown(report['negation_accuracy'])}, "
        f"modality {_shown(report['modality_accuracy'])}, "
        f"contexts {_shown(report['contextual_fidelity'])}",
        f"entities {_shown(report['entity_accuracy'])} exact, source overlap "
        f"{_shown(report['components']['source_entity']['mean_overlap'])}, target "
        f"{_shown(report['components']['target_entity']['mean_overlap'])}",
        f"specificity {_shown(report['specificity'])} over "
        f"{report['negatives']['items']} confirmed-empty paragraph(s)",
        f"llm calls avoided {report['llm']['calls_avoided']} of {report['llm']['items']}",
    ]
    if report["predicate_confusion"]:
        lines.append("predicate confusions: " + ", ".join(
            f"{key} x{count}" for key, count in list(report["predicate_confusion"].items())[:5]))
    if report["abstention_reasons"]:
        lines.append("why it declined:")
        for reason, count in list(report["abstention_reasons"].items())[:5]:
            lines.append(f"  {count:>4}x {reason}")
    return lines


def _shown(value: Any) -> str:
    return "not measured" if value is None else f"{value}"
