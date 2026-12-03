"""The steps of the schema test that need no model.

Everything under "Code, not prompts" in `schema_test_mode_prompts.md`: fit
rates, the free-text audit, the gap list, saturation, the validation rate, the
round-trip summary, and the agreement sample a person fills in.

`build(run, camo, seed)` reads a run directory and writes `report.md`,
`report.json` and the CSVs beside them. It makes no API call, so it is cheap to
re-run after a `gaps apply`, and the counts then reflect the current gap list.
"""

from __future__ import annotations

import csv
import difflib
import json
import random
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apps.interstitial.engine import schema_test_support as support

SATURATION_BATCHES = 2  # two consecutive batches with no new gap type


# --------------------------------------------------------------------------- #
# Reading a run                                                               #
# --------------------------------------------------------------------------- #

def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class Corpus:
    """Everything a run has produced so far, loaded once."""

    def __init__(self, run: Any) -> None:
        self.run = run
        self.config = run.config
        self.papers = run.papers
        self.findings: dict[str, Any] = {}
        self.fits: dict[str, Any] = {}
        self.roundtrips: dict[str, Any] = {}
        for paper in self.papers:
            for attr, store in (("findings", self.findings), ("fits", self.fits),
                                ("roundtrip", self.roundtrips)):
                path = getattr(run, attr)(paper)
                if path.is_file():
                    store[paper.paper_id] = _read(path)
        self.residue: list[dict[str, Any]] = (
            _read(run.residue_path) if run.residue_path.is_file() else [])
        self.gaps: dict[str, Any] = (
            _read(run.gaps_path) if run.gaps_path.is_file() else {"types": [], "history": []})
        self.batches: list[dict[str, Any]] = [
            _read(p) for p in sorted(run.batches_dir.glob("batch-[0-9]*.json"))
            if not p.name.endswith(".decisions.json")]

    @property
    def design_of(self) -> dict[str, str]:
        return {p.paper_id: (p.study_design or "unknown") for p in self.papers}

    def all_fits(self) -> list[dict[str, Any]]:
        return [fit for payload in self.fits.values() for fit in payload.get("fits", [])]

    def all_findings(self) -> list[tuple[str, dict[str, Any]]]:
        return [(paper_id, finding)
                for paper_id, payload in self.findings.items()
                for finding in payload.get("findings", [])]

    def all_comparisons(self) -> list[dict[str, Any]]:
        return [c for payload in self.roundtrips.values()
                for c in payload.get("comparisons", [])]


# --------------------------------------------------------------------------- #
# The analyses                                                                #
# --------------------------------------------------------------------------- #

def fit_rates(corpus: Corpus) -> dict[str, Any]:
    """Counts of full, lossy and none, overall and by study design."""
    overall: Counter[str] = Counter()
    by_design: dict[str, Counter[str]] = defaultdict(Counter)
    by_kind: dict[str, Counter[str]] = defaultdict(Counter)
    design_of = corpus.design_of

    for fit in corpus.all_fits():
        grade = fit.get("fit", "?")
        overall[grade] += 1
        by_design[design_of.get(fit.get("paper_id", ""), "unknown")][grade] += 1
        by_kind[fit.get("kind") or "?"][grade] += 1

    return {
        "overall": dict(overall),
        "total": sum(overall.values()),
        "errors": overall.get("error", 0),
        "by_study_design": {k: dict(v) for k, v in sorted(by_design.items())},
        "by_finding_kind": {k: dict(v) for k, v in sorted(by_kind.items())},
    }


def validation_rate(corpus: Corpus) -> dict[str, Any]:
    """Share of stage 2 records that pass linkml validation, and what failed."""
    counts: Counter[str] = Counter()
    messages: Counter[str] = Counter()
    for fit in corpus.all_fits():
        checks = fit.get("checks") or {}
        valid = checks.get("linkml_valid")
        counts["pass" if valid is True else "fail" if valid is False else "not_run"] += 1
        if valid is False:
            for message in checks.get("linkml_messages") or []:
                # Keep the shape of the complaint, not the particular value.
                messages[message.split(" in ")[0][:120]] += 1
    checked = counts["pass"] + counts["fail"]
    return {
        "counts": dict(counts),
        "rate": round(counts["pass"] / checked, 3) if checked else None,
        "common_errors": messages.most_common(10),
    }


def flag_counts(corpus: Corpus) -> dict[str, Any]:
    """Everything the code checks flagged, across stages 1, 2 and 4."""
    stage1: Counter[str] = Counter()
    for _, finding in corpus.all_findings():
        stage1.update((finding.get("checks") or {}).get("flags") or [])
    stage2: Counter[str] = Counter()
    schema_problems: Counter[str] = Counter()
    for fit in corpus.all_fits():
        checks = fit.get("checks") or {}
        stage2.update(checks.get("flags") or [])
        schema_problems.update(p[:120] for p in checks.get("schema_problems") or [])
    stage4: Counter[str] = Counter()
    for comparison in corpus.all_comparisons():
        stage4.update(comparison.get("render_flags") or [])
    return {
        "stage1": dict(stage1.most_common()),
        "stage2": dict(stage2.most_common()),
        "stage2_schema_problems": schema_problems.most_common(10),
        "stage4_render": dict(stage4.most_common()),
    }


def gap_list(corpus: Corpus) -> list[dict[str, Any]]:
    """Per gap type: how many residue items, how many papers, one example."""
    by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in corpus.residue:
        if item.get("gap_type"):
            by_label[item["gap_type"]].append(item)

    rows = []
    for entry in corpus.gaps.get("types", []):
        items = by_label.get(entry["label"], [])
        if not items and entry["status"] in ("merged", "split", "rejected"):
            continue
        example = items[0] if items else None
        rows.append({
            "label": entry["label"],
            "status": entry["status"],
            "definition": entry.get("definition", ""),
            "items": len(items),
            "papers": len({i["paper_id"] for i in items}),
            "first_seen_batch": entry.get("first_seen_batch"),
            "example_text": (example or {}).get("text", ""),
            "example_sentence": (example or {}).get("sentence", ""),
            "example_placed_in": (example or {}).get("placed_in", ""),
            # Left for a person: the prompts file says impact and the proposed
            # change to the schema are not the model's to judge.
            "impact": "",
            "proposed_change": "",
        })
    unassigned = [i for i in corpus.residue if not i.get("gap_type")]
    if unassigned:
        rows.append({
            "label": "(unassigned)", "status": "unlabelled",
            "definition": "residue items no stage 3 run has placed yet",
            "items": len(unassigned),
            "papers": len({i["paper_id"] for i in unassigned}),
            "first_seen_batch": None,
            "example_text": unassigned[0]["text"],
            "example_sentence": unassigned[0]["sentence"],
            "example_placed_in": unassigned[0]["placed_in"],
            "impact": "", "proposed_change": "",
        })
    return sorted(rows, key=lambda r: (-r["items"], r["label"]))


def saturation(corpus: Corpus) -> dict[str, Any]:
    """New gap types per batch. Stop when two consecutive batches add none."""
    per_batch: dict[int, dict[str, Any]] = {}
    for batch in corpus.batches:
        number = batch["batch"]
        proposed = [n.get("label") for n in batch.get("new_gap_types") or []]
        per_batch[number] = {
            "papers": len(batch.get("papers") or []),
            "items_labelled": len(batch.get("items_labelled") or []),
            "new_gap_types_proposed": proposed,
            "merge_proposals": len(batch.get("merge_proposals") or []),
            "split_proposals": len(batch.get("split_proposals") or []),
        }
    # Count a gap type against the batch it was first seen in, after approval.
    approved_in: Counter[int] = Counter()
    for entry in corpus.gaps.get("types", []):
        if entry["status"] in ("approved", "proposed") and entry.get("first_seen_batch"):
            approved_in[entry["first_seen_batch"]] += 1
    for number, row in per_batch.items():
        row["new_gap_types_kept"] = approved_in.get(number, 0)

    numbers = sorted(per_batch)
    tail_numbers = numbers[-SATURATION_BATCHES:]
    tail = [per_batch[n]["new_gap_types_kept"] for n in tail_numbers]
    saturated = len(numbers) >= SATURATION_BATCHES and not any(tail)
    if not numbers:
        verdict = "no batch has been labelled yet"
    elif saturated:
        verdict = (f"saturated: batches {tail_numbers[0]}-{tail_numbers[-1]} each added "
                   "no gap type")
    else:
        counts = ", ".join(f"batch {n}: {per_batch[n]['new_gap_types_kept']}"
                           for n in tail_numbers)
        verdict = (f"not saturated ({counts}); the test ends when "
                   f"{SATURATION_BATCHES} consecutive batches add none")
    return {
        "per_batch": {str(n): per_batch[n] for n in numbers},
        "batches_run": len(numbers),
        "saturated": saturated,
        "verdict": verdict,
    }


def free_text_audit(corpus: Corpus, camo: support.CamoSchema) -> list[dict[str, Any]]:
    """For each free-text slot: how often it is filled, with what, and which gaps land there.

    A free-text slot is where residue goes when the schema has no structure for
    something, so this table and the gap list are two views of the same thing.
    Slots that residue was placed in but that are not free text are listed too,
    marked `free_text: false`: a residue item in a structured slot is worth
    seeing, because one of the two judgements is wrong.
    """
    free_text = {f"{cls}.{slot}" for cls, slot in camo.free_text_slots()}
    filled: Counter[str] = Counter()
    examples: dict[str, list[str]] = defaultdict(list)

    records = 0
    for fit in corpus.all_fits():
        record = fit.get("camo_record") or {}
        if not (record.get("nodes") or record.get("edges")):
            continue
        records += 1
        seen: dict[str, Any] = {}
        for observation in camo.walk(record):
            if observation.free_text:   # a CURIE in an any_of slot is structure
                seen.setdefault(observation.key, observation)
        for key, observation in seen.items():
            filled[key] += 1
            if len(examples[key]) < 3:
                value = observation.value
                text = ("; ".join(str(v) for v in value) if isinstance(value, list)
                        else str(value))
                examples[key].append(text[:200])

    # Which gap types ended up in each slot, via the residue's placed_in path.
    slot_index: dict[str, list[str]] = defaultdict(list)
    for class_name in camo.reachable_classes():
        for slot_name in camo.attributes(class_name):
            slot_index[slot_name].append(f"{class_name}.{slot_name}")

    by_slot: dict[str, Counter[str]] = defaultdict(Counter)
    unresolved: Counter[str] = Counter()
    for item in corpus.residue:
        tail = _slot_tail(item.get("placed_in", ""))
        label = item.get("gap_type") or "(unassigned)"
        if tail == "dropped":
            by_slot["(dropped)"][label] += 1
        elif tail in slot_index:
            for key in slot_index[tail]:
                by_slot[key][label] += 1
        else:
            by_slot[f"(no such slot: {tail})"][label] += 1
            unresolved[tail] += 1

    rows = []
    for key in sorted(free_text | set(by_slot)):
        synthetic = key.startswith("(")
        rows.append({
            "slot": key,
            "free_text": None if synthetic else (key in free_text),
            "filled_in_records": sum(by_slot[key].values()) if synthetic else filled[key],
            "share_of_records": (None if synthetic or not records
                                 else round(filled[key] / records, 3)),
            "residue_items": sum(by_slot[key].values()),
            "gap_types": dict(by_slot[key].most_common()),
            "examples": examples.get(key, []),
        })
    rows.sort(key=lambda r: (-r["filled_in_records"], -r["residue_items"], r["slot"]))
    return rows


def _slot_tail(placed_in: str) -> str:
    """'edges[0].context_dependence.scope_conditions' -> 'scope_conditions'."""
    cleaned = re.sub(r"\[\d*\]", "", (placed_in or "").strip()).strip(".")
    if cleaned.lower() in ("dropped", "drop", "none", "n/a", ""):
        return "dropped"
    return cleaned.split(".")[-1]


def roundtrip_summary(corpus: Corpus) -> dict[str, Any]:
    """Share of records at each match grade, and the most common aspect of loss."""
    grades: Counter[str] = Counter()
    aspects: Counter[str] = Counter()
    aspect_change: Counter[str] = Counter()
    skipped = 0
    for payload in corpus.roundtrips.values():
        skipped += len(payload.get("skipped") or [])
    for comparison in corpus.all_comparisons():
        grades["error" if comparison.get("error")
               else comparison.get("match") or "?"] += 1
        for difference in comparison.get("differences") or []:
            aspects[difference.get("aspect", "?")] += 1
            aspect_change[f"{difference.get('aspect', '?')} {difference.get('change', '?')}"] += 1
    total = sum(grades.values())
    return {
        "compared": total,
        "skipped": skipped,
        "by_match": dict(grades),
        "shares": {k: round(v / total, 3) for k, v in grades.items()} if total else {},
        "aspects_of_loss": aspects.most_common(),
        "aspect_and_change": aspect_change.most_common(10),
    }


def agreement(corpus: Corpus, out_path: Path, seed: int) -> dict[str, Any]:
    """A random 10% of stage 2 outputs plus every `none`, for a person to check.

    The sample is written once and then kept: re-running the report preserves
    whatever a reviewer has already filled in and adds rows for new fits.
    """
    fits = corpus.all_fits()
    keyed = {f"{f.get('paper_id')}:{f.get('finding_id')}": f for f in fits}
    rng = random.Random(seed)
    sample = {k for k, f in keyed.items() if f.get("fit") == "none"}
    rest = sorted(k for k in keyed if k not in sample)
    take = round(0.10 * len(keyed))
    sample |= set(rng.sample(rest, min(take, len(rest)))) if rest else set()

    existing: dict[str, dict[str, str]] = {}
    if out_path.is_file():
        with out_path.open(newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                existing[row.get("key", "")] = row

    columns = ["key", "paper_id", "finding_id", "sentence", "model_fit",
               "residue_items", "model_flags", "reviewer_fit", "agrees", "notes"]
    rows = []
    for key in sorted(sample):
        fit = keyed[key]
        previous = existing.get(key, {})
        rows.append({
            "key": key,
            "paper_id": fit.get("paper_id", ""),
            "finding_id": fit.get("finding_id", ""),
            "sentence": fit.get("sentence", ""),
            "model_fit": fit.get("fit", ""),
            "residue_items": len(fit.get("residue") or []),
            "model_flags": "|".join((fit.get("checks") or {}).get("flags") or []),
            "reviewer_fit": previous.get("reviewer_fit", ""),
            "agrees": previous.get("agrees", ""),
            "notes": previous.get("notes", ""),
        })
    # Keep rows a reviewer filled in even if the sample has moved on.
    for key, previous in existing.items():
        if key not in sample and (previous.get("reviewer_fit") or previous.get("notes")):
            rows.append({c: previous.get(c, "") for c in columns})
    write_csv(out_path, columns, rows)

    reviewed = [r for r in rows if r["reviewer_fit"]]
    agree = sum(1 for r in reviewed if r["reviewer_fit"].strip().lower()
                == (r["model_fit"] or "").strip().lower())
    return {
        "sampled": len(rows),
        "sample_rule": "every fit of none, plus a seeded random 10% of all fits",
        "seed": seed,
        "reviewed": len(reviewed),
        "agreed": agree,
        "agreement": round(agree / len(reviewed), 3) if reviewed else None,
        "file": out_path.name,
    }


def stage_errors(corpus: Corpus) -> dict[str, int]:
    """Calls that failed outright, per stage. A run with any is not a clean run."""
    return {
        "extract": sum(1 for payload in corpus.findings.values() if payload.get("error")),
        "fit": sum(1 for fit in corpus.all_fits() if fit.get("error")),
        "roundtrip": sum(1 for c in corpus.all_comparisons() if c.get("error")),
    }


EDGE_KINDS = frozenset({"causal", "associational", "null_result"})


def coverage(corpus: Corpus) -> dict[str, Any]:
    kinds: Counter[str] = Counter()
    spans: Counter[str] = Counter()
    sections: Counter[str] = Counter()
    held: Counter[str] = Counter()
    edge_like = fitted_edge_like = 0
    for _, finding in corpus.all_findings():
        checks = finding.get("checks") or {}
        kinds[finding.get("kind", "?")] += 1
        spans[checks.get("span_status", "?")] += 1
        sections[(finding.get("source_span") or {}).get("section", "?")] += 1
        if finding.get("kind") in EDGE_KINDS:
            edge_like += 1
            if not checks.get("excluded"):
                fitted_edge_like += 1
        if checks.get("excluded"):
            # "section_not_in_scope (abstract)" -> "section_not_in_scope"
            held[str(checks["excluded"]).split(" (")[0].split(";")[0]] += 1
    return {
        "findings_by_section": dict(sections.most_common()),
        "edge_like_findings": edge_like,
        "edge_like_fitted": fitted_edge_like,
        "held_back": dict(held.most_common()),
        "held_back_total": sum(held.values()),
        "papers_in_run": len(corpus.papers),
        "papers_extracted": len(corpus.findings),
        "papers_fitted": len(corpus.fits),
        "papers_round_tripped": len(corpus.roundtrips),
        "findings": sum(kinds.values()),
        "findings_by_kind": dict(kinds.most_common()),
        "source_span_check": dict(spans.most_common()),
        "residue_items": len(corpus.residue),
        "residue_unassigned": sum(1 for i in corpus.residue if not i.get("gap_type")),
    }


# --------------------------------------------------------------------------- #
# Lossiness                                                                   #
# --------------------------------------------------------------------------- #
# A schema is information reduction by definition, so stage 2's three-way grade
# saturates: on the first real paper 56 of 57 findings came back "lossy", one
# came back "none", and nothing was "full". These measures replace that verdict
# with quantities, computed in code from what stage 2 already stored, so they
# can be recomputed over an old run without refitting anything.

STOPWORDS = frozenset("""
a an the and or but of in on at to from by for with without as is are was were
be been being this that these those it its their his her they we our us you
than then so such which who whom whose what when where while if because into
over under between among about after before during above below up down out
no not nor only also both each more most other some any all same very can could
may might will would shall should do does did done has have had having
""".split())

# Residue sent here was not kept at all, which is worse than prose in a slot.
DROPPED = ("dropped", "drop", "none", "n/a", "not represented", "")


def content_words(text: str) -> list[str]:
    """Meaning-bearing words, so connectives do not pad the denominator.

    `.`, `/` and `-` are kept inside a token, for `ramets/m2` and `late-spring`,
    but stripped from the end: otherwise `spring.` never matches the `spring` in
    a residue item and the loss is under-counted. Single digits are kept, since a
    dose of 9 is content.
    """
    words = re.findall(r"[a-z0-9][a-z0-9./%-]*", support.normalize(text))
    words = [w.rstrip("./-") for w in words]
    return [w for w in words if w and w not in STOPWORDS
            and (len(w) > 1 or w.isdigit())]


def covered_indices(sentence: list[str], residue: list[str]) -> set[int]:
    """Which of the sentence's words a residue item accounts for.

    Residue text is often the model's paraphrase rather than a quotation - 41%
    of it on the first real paper - so this matches token blocks instead of
    requiring a substring, and an item that matches nothing is counted as
    unlocated rather than silently scoring zero.
    """
    if not sentence or not residue:
        return set()
    matcher = difflib.SequenceMatcher(None, sentence, residue, autojunk=False)
    return {i for block in matcher.get_matching_blocks()
            for i in range(block.a, block.a + block.size)}


def is_dropped(placed_in: Any) -> bool:
    return str(placed_in or "").strip().lower() in DROPPED


def fit_lossiness(fit: dict[str, Any], camo: support.CamoSchema) -> dict[str, Any]:
    """How much of one finding the schema could not hold, as quantities."""
    sentence = content_words(fit.get("sentence", ""))
    items = fit.get("residue") or []

    covered: set[int] = set()
    dropped_cover: set[int] = set()
    unlocated = 0
    per_item: list[int] = []
    for item in items:
        hit = covered_indices(sentence, content_words(item.get("text", "")))
        per_item.append(len(hit))
        if not hit:
            unlocated += 1
        covered |= hit
        if is_dropped(item.get("placed_in")):
            dropped_cover |= hit

    observations = camo.walk(fit.get("camo_record") or {})
    free_text = sum(1 for o in observations if o.free_text)
    structured = sum(1 for o in observations if not o.free_text and not o.problems)

    total = len(sentence)
    return {
        "sentence_words": total,
        "residue_items": len(items),
        "residue_dropped": sum(1 for i in items if is_dropped(i.get("placed_in"))),
        "residue_free_text": sum(1 for i in items if not is_dropped(i.get("placed_in"))),
        "residue_unlocated_items": unlocated,
        "residue_words": len(covered),
        "residue_word_share": round(len(covered) / total, 3) if total else None,
        "dropped_words": len(dropped_cover),
        "dropped_word_share": round(len(dropped_cover) / total, 3) if total else None,
        "structured_slots": structured,
        "free_text_slots": free_text,
        "structure_ratio": (round(structured / (structured + free_text), 3)
                            if structured + free_text else None),
        "words_per_residue_item": per_item,
    }


def retention(original: str, generated: str) -> float | None:
    """Share of a finding's content words that survive the Rosetta rendering.

    Independent of any model judgement, so it is a check on stage 4's grade
    rather than a restatement of it.
    """
    words = content_words(original)
    if not words:
        return None
    rendered = set(content_words(generated))
    return round(sum(1 for w in words if w in rendered) / len(words), 3)


def quantiles(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "min": None, "p25": None, "median": None, "p75": None,
                "max": None, "mean": None}
    ordered = sorted(values)

    def at(q: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 3)

    return {
        "n": len(ordered),
        "min": round(ordered[0], 3),
        "p25": at(0.25),
        "median": at(0.50),
        "p75": at(0.75),
        "max": round(ordered[-1], 3),
        "mean": round(sum(ordered) / len(ordered), 3),
    }


def lossiness(corpus: Corpus, camo: support.CamoSchema) -> dict[str, Any]:
    """Lossiness per finding, then distributions and what accounts for the loss."""
    design_of = corpus.design_of
    rows: list[dict[str, Any]] = []
    for fit in corpus.all_fits():
        if fit.get("error") or fit.get("fit") == "none":
            continue
        rows.append({
            "paper_id": fit.get("paper_id"),
            "finding_id": fit.get("finding_id"),
            "kind": fit.get("kind"),
            "study_design": design_of.get(fit.get("paper_id", ""), "unknown"),
            "fit": fit.get("fit"),
            "sentence": fit.get("sentence", ""),
            **fit_lossiness(fit, camo),
        })

    # Round-trip retention, keyed to the same findings.
    retained: dict[tuple[str, str], float] = {}
    for comparison in corpus.all_comparisons():
        if comparison.get("error"):
            continue
        value = retention(comparison.get("sentence", ""),
                          comparison.get("rosetta_sentence", ""))
        if value is not None:
            retained[(comparison.get("paper_id"), comparison.get("finding_id"))] = value
    for row in rows:
        row["roundtrip_retention"] = retained.get((row["paper_id"], row["finding_id"]))

    def dist(key: str, subset: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        source = rows if subset is None else subset
        return quantiles([r[key] for r in source if r.get(key) is not None])

    return {
        "findings_measured": len(rows),
        "residue_word_share": dist("residue_word_share"),
        "dropped_word_share": dist("dropped_word_share"),
        "structure_ratio": dist("structure_ratio"),
        "roundtrip_retention": dist("roundtrip_retention"),
        "residue_items_per_finding": dist("residue_items"),
        "by_study_design": {
            design: dist("residue_word_share",
                         [r for r in rows if r["study_design"] == design])
            for design in sorted({r["study_design"] for r in rows})},
        "by_finding_kind": {
            kind: dist("residue_word_share",
                       [r for r in rows if (r["kind"] or "?") == kind])
            for kind in sorted({r["kind"] or "?" for r in rows})},
        "totals": {
            "sentence_words": sum(r["sentence_words"] for r in rows),
            "residue_words": sum(r["residue_words"] for r in rows),
            "dropped_words": sum(r["dropped_words"] for r in rows),
            "residue_items": sum(r["residue_items"] for r in rows),
            "residue_unlocated_items": sum(r["residue_unlocated_items"] for r in rows),
            "share_of_all_words_in_residue": (
                round(sum(r["residue_words"] for r in rows)
                      / sum(r["sentence_words"] for r in rows), 3)
                if sum(r["sentence_words"] for r in rows) else None),
        },
        "rows": rows,
    }


def loss_by_gap_type(corpus: Corpus, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which gaps account for the most lost information, by volume not count.

    Joins each residue item to the words it covered, so a gap type that swallows
    long qualifiers ranks above one that swallows a single word.
    """
    words_at: dict[str, int] = {}
    for row in rows:
        for i, count in enumerate(row["words_per_residue_item"], 1):
            words_at[f"{row['paper_id']}:{row['finding_id']}:r{i}"] = count

    by_label: dict[str, dict[str, Any]] = {}
    papers: dict[str, set[str]] = defaultdict(set)
    for item in corpus.residue:
        label = item.get("gap_type") or "(unassigned)"
        entry = by_label.setdefault(label, {
            "gap_type": label, "items": 0, "words": 0, "dropped_items": 0,
            "example": item.get("text", "")})
        entry["items"] += 1
        entry["words"] += words_at.get(item["item_id"], 0)
        entry["dropped_items"] += 1 if is_dropped(item.get("placed_in")) else 0
        papers[label].add(item["paper_id"])

    out = []
    for label, entry in by_label.items():
        entry["papers"] = len(papers[label])
        entry["words_per_item"] = (round(entry["words"] / entry["items"], 2)
                                   if entry["items"] else 0)
        out.append(entry)
    return sorted(out, key=lambda e: (-e["words"], -e["items"]))


# --------------------------------------------------------------------------- #
# Writing it out                                                              #
# --------------------------------------------------------------------------- #

def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: _cell(row.get(c)) for c in columns})


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "; ".join(f"{k}: {v}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return "|".join(str(v) for v in value)
    return str(value)


def _pct(value: Any) -> str:
    """A share as a percentage, or blank when there is nothing to show."""
    return "" if value is None else f"{value:.0%}"


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_nothing yet._\n"
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        out.append("| " + " | ".join(_cell(c).replace("|", "\\|") for c in row) + " |")
    return "\n".join(out) + "\n"


def _grade_row(counts: dict[str, int], order: tuple[str, ...]) -> list[Any]:
    total = sum(counts.values())
    cells: list[Any] = []
    for grade in order:
        n = counts.get(grade, 0)
        cells.append(f"{n} ({n / total:.0%})" if total else "0")
    return cells + [total]


FIT_ORDER = ("full", "lossy", "none")
MATCH_ORDER = ("equivalent", "minor_loss", "major_loss", "wrong")


def _order(counts: dict[str, Any], base: tuple[str, ...]) -> tuple[str, ...]:
    """Add an `error` column only when a call actually failed."""
    return base + ("error",) if counts.get("error") else base


def build(run: Any, camo: support.CamoSchema, seed: int = 20261101) -> dict[str, Any]:
    """Run every code-only step and write report.md, report.json and the CSVs."""
    corpus = Corpus(run)
    out = run.dir
    report = {
        "run_dir": str(out.resolve()),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "camo_schema": corpus.config.get("schema"),
        "camo_schema_version": corpus.config.get("schema_version"),
        "prompt_version": corpus.config.get("prompt_version"),
        "model": corpus.config.get("model"),
        "effort": corpus.config.get("effort"),
        "usage": corpus.config.get("usage", {}),
        "coverage": coverage(corpus),
        "fit_rates": fit_rates(corpus),
        "validation": validation_rate(corpus),
        "gap_types": gap_list(corpus),
        "saturation": saturation(corpus),
        "free_text_audit": free_text_audit(corpus, camo),
        "round_trip": roundtrip_summary(corpus),
        "flags": flag_counts(corpus),
        "errors": stage_errors(corpus),
    }
    report["lossiness"] = lossiness(corpus, camo)
    report["loss_by_gap_type"] = loss_by_gap_type(corpus, report["lossiness"]["rows"])
    report["agreement"] = agreement(corpus, out / "agreement.csv", seed)

    _write_csvs(corpus, report, out)
    (out / "report.md").write_text(_markdown(corpus, report), encoding="utf-8")
    (out / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    cov = report["coverage"]
    fits = report["fit_rates"]["overall"]
    loss = report["lossiness"]["residue_word_share"]
    if loss["n"]:
        print(f"\n[report] residue share of a finding\'s words: median "
              f"{loss['median']:.0%}, p25-p75 {loss['p25']:.0%}-{loss['p75']:.0%}, over {loss['n']} findings")
    print(f"\n[report] {cov['findings']} findings from {cov['papers_extracted']} paper(s); "
          f"fit " + ", ".join(f"{k} {fits.get(k, 0)}" for k in FIT_ORDER)
          + (f"; {fits['error']} call(s) failed" if fits.get("error") else ""))
    print(f"[report] {cov['residue_items']} residue items, "
          f"{sum(1 for g in report['gap_types'] if g['items'] and g['label'] != '(unassigned)')}"
          f" gap types in use; {report['saturation']['verdict']}")
    failed = report["errors"]
    if any(failed.values()):
        print("[report] calls that failed: "
              + ", ".join(f"{k} {v}" for k, v in failed.items() if v)
              + "  (see the error column in the CSVs; --retry-errors re-runs stage 2)")
    print(f"[report] wrote report.md, report.json and 9 CSVs in {out}")
    return report


def _write_csvs(corpus: Corpus, report: dict[str, Any], out: Path) -> None:
    write_csv(out / "findings.csv",
              ["paper_id", "finding_id", "kind", "edge_like", "excluded", "section",
               "sentence", "depends_on", "source_span", "span_status",
               "span_match_ratio", "near_duplicate_of", "near_duplicate_ratio",
               "flags"],
              [{"paper_id": paper_id,
                "finding_id": f.get("finding_id"),
                "kind": f.get("kind"),
                "sentence": f.get("sentence"),
                "depends_on": f.get("depends_on"),
                "section": (f.get("source_span") or {}).get("section"),
                "source_span": (f.get("source_span") or {}).get("text"),
                "span_status": (f.get("checks") or {}).get("span_status"),
                "span_match_ratio": (f.get("checks") or {}).get("span_match_ratio"),
                "near_duplicate_of": (f.get("checks") or {}).get("near_duplicate_of"),
                "near_duplicate_ratio": (f.get("checks") or {}).get("near_duplicate_ratio"),
                "edge_like": f.get("kind") in EDGE_KINDS,
                "excluded": (f.get("checks") or {}).get("excluded"),
                "flags": (f.get("checks") or {}).get("flags")}
               for paper_id, f in corpus.all_findings()])

    write_csv(out / "fits.csv",
              ["paper_id", "finding_id", "kind", "fit", "residue_items", "nodes", "edges",
               "linkml_valid", "free_text_slots_filled", "flags", "no_fit_reason",
               "sentence", "annotator_notes"],
              [{"paper_id": f.get("paper_id"),
                "finding_id": f.get("finding_id"),
                "kind": f.get("kind"),
                "fit": f.get("fit"),
                "residue_items": len(f.get("residue") or []),
                "nodes": len((f.get("camo_record") or {}).get("nodes") or []),
                "edges": len((f.get("camo_record") or {}).get("edges") or []),
                "linkml_valid": (f.get("checks") or {}).get("linkml_valid"),
                "free_text_slots_filled": (f.get("checks") or {}).get("free_text_slots_filled"),
                "flags": (f.get("checks") or {}).get("flags"),
                "no_fit_reason": f.get("no_fit_reason"),
                "sentence": f.get("sentence"),
                "annotator_notes": f.get("annotator_notes")}
               for f in corpus.all_fits()])

    write_csv(out / "lossiness.csv",
              ["paper_id", "finding_id", "kind", "study_design", "fit",
               "sentence_words", "residue_words", "residue_word_share",
               "dropped_words", "dropped_word_share", "residue_items",
               "residue_dropped", "residue_free_text", "residue_unlocated_items",
               "structured_slots", "free_text_slots", "structure_ratio",
               "roundtrip_retention", "sentence"],
              report["lossiness"]["rows"])

    write_csv(out / "gap_loss.csv",
              ["gap_type", "words", "items", "words_per_item", "dropped_items",
               "papers", "example"],
              report["loss_by_gap_type"])

    write_csv(out / "residue.csv",
              ["item_id", "paper_id", "batch", "finding_id", "gap_type", "proposed_label",
               "label_is_new", "assigned_by", "assigned_batch", "placed_in",
               "text_in_sentence", "text", "sentence"],
              corpus.residue)

    write_csv(out / "gaps.csv",
              ["label", "status", "items", "papers", "first_seen_batch", "definition",
               "example_text", "example_placed_in", "example_sentence",
               "impact", "proposed_change"],
              report["gap_types"])

    write_csv(out / "freetext_audit.csv",
              ["slot", "free_text", "filled_in_records", "share_of_records",
               "residue_items", "gap_types", "examples"],
              report["free_text_audit"])

    write_csv(out / "roundtrip.csv",
              ["paper_id", "finding_id", "fit", "match", "aspects", "sentence",
               "rosetta_sentence", "render_flags"],
              [{"paper_id": c.get("paper_id"),
                "finding_id": c.get("finding_id"),
                "fit": c.get("fit"),
                "match": c.get("match"),
                "aspects": [f"{d.get('aspect')}:{d.get('change')}"
                            for d in c.get("differences") or []],
                "sentence": c.get("sentence"),
                "rosetta_sentence": c.get("rosetta_sentence"),
                "render_flags": c.get("render_flags")}
               for c in corpus.all_comparisons()])

    write_csv(out / "roundtrip_differences.csv",
              ["paper_id", "finding_id", "match", "aspect", "change",
               "original_text", "generated_text"],
              [{"paper_id": c.get("paper_id"), "finding_id": c.get("finding_id"),
                "match": c.get("match"), **{k: d.get(k) for k in
                                            ("aspect", "change", "original_text",
                                             "generated_text")}}
               for c in corpus.all_comparisons() for d in c.get("differences") or []])


def _markdown(corpus: Corpus, report: dict[str, Any]) -> str:
    cov = report["coverage"]
    rates = report["fit_rates"]
    lines: list[str] = []
    add = lines.append

    add(f"# Schema test report: CAMO {report['camo_schema_version']}")
    add("")
    add(f"Run `{Path(report['run_dir']).name}` - built {report['built_at']}  ")
    add(f"Model `{report['model']}` (effort {report['effort']}), prompts "
        f"`{report['prompt_version']}`, schema `{Path(report['camo_schema'] or '?').name}`")
    add("")
    add("This report is the code-only half of the test. Impact and the change a gap "
        "implies are left blank on purpose: they are a person's judgement, not the "
        "model's.")
    add("")

    add("## Coverage")
    add("")
    add(_table(["", "count"], [
        ["papers in run", cov["papers_in_run"]],
        ["papers extracted (stage 1)", cov["papers_extracted"]],
        ["papers fitted (stage 2)", cov["papers_fitted"]],
        ["papers round-tripped (stage 4)", cov["papers_round_tripped"]],
        ["findings", cov["findings"]],
        ["residue items", cov["residue_items"]],
        ["residue items not yet labelled", cov["residue_unassigned"]],
    ]))
    add(f"Findings by kind: {_cell(cov['findings_by_kind']) or 'none'}  ")
    add(f"Findings by section: {_cell(cov['findings_by_section']) or 'none'}  ")
    add(f"Source-span check: {_cell(cov['source_span_check']) or 'none'}")
    add("")
    add(f"**{cov['edge_like_fitted']} of {cov['findings']} findings are both in "
        f"scope and of a kind that could become a `CausalEdge`** (causal, "
        f"associational, null_result). That is the number to compare with a CAMO "
        f"annotation of the same paper; the rest are mechanisms, predictions and "
        f"other statements that stage 1 is asked for on purpose, and findings the "
        f"guardrails held back.")
    add("")
    if cov["held_back_total"]:
        add(_table(["held back from fitting", "findings"],
                   [[reason, n] for reason, n in cov["held_back"].items()]))
        add("Held-back findings stay in `findings.csv` with the reason. They were "
            "not fitted, so they are not in the fit rates. Change `--sections`, "
            "`--keep-unverified-spans` or `--duplicate-threshold` and re-run "
            "`extract --revalidate` to move the line.")
        add("")

    add("## 1. How much of a finding does the schema hold?")
    add("")
    loss = report["lossiness"]
    if not loss["findings_measured"]:
        add("_nothing fitted yet._")
        add("")
    else:
        totals = loss["totals"]
        add(f"Measured over {loss['findings_measured']} fitted findings "
            f"({totals['sentence_words']:,} content words in all). A schema is "
            "information reduction by design, so the question is not whether it "
            "loses something but how much, where it goes, and which gaps account "
            "for it.")
        add("")
        add(_table(["measure", "median", "p25", "p75", "min", "max", "n"],
                   [[name, *(_pct(d[k]) for k in
                             ("median", "p25", "p75", "min", "max")), d["n"]]
                    for name, d in (
                        ("residue share of a finding's words", loss["residue_word_share"]),
                        ("of which dropped outright", loss["dropped_word_share"]),
                        ("structured share of the slots filled", loss["structure_ratio"]),
                        ("words surviving the Rosetta round trip",
                         loss["roundtrip_retention"]),
                    )]))
        add("")
        add(f"Across the corpus, **{_pct(totals['share_of_all_words_in_residue'])} of "
            f"all content words in all findings had no structured slot** "
            f"({totals['residue_words']:,} of {totals['sentence_words']:,}), and "
            f"{totals['dropped_words']:,} were dropped rather than parked in a "
            f"free-text slot. Residue items per finding: median "
            f"{loss['residue_items_per_finding']['median']}.")
        add("")
        add("Read the four measures together. A high structured share with a high "
            "residue share - which is the usual result - means the schema fills its "
            "own slots cleanly but those slots do not span what the sentence says. "
            "The round-trip figure is computed from the text alone, with no model "
            "judgement in it, so it is a check on stage 4's grade rather than a "
            "restatement of it.")
        add("")
        add("**What these numbers are not.** Residue text is often the model's "
            "paraphrase rather than a quotation, so an item that cannot be located "
            "in the sentence contributes nothing to the share: "
            f"{totals['residue_unlocated_items']} of {totals['residue_items']} items "
            "here, which makes the share a lower bound. And a sentence contains "
            "connectives that belong in no slot, so 0% is not reachable even for a "
            "perfect schema. Compare these figures between schema versions and "
            "between subsets, not against zero.")
        add("")
        add(_table(["finding kind", "median residue share", "n"],
                   [[kind, _pct(d["median"]), d["n"]]
                    for kind, d in loss["by_finding_kind"].items()]))
        add("")
        if len(loss["by_study_design"]) > 1:
            add(_table(["study design", "median residue share", "n"],
                       [[design, _pct(d["median"]), d["n"]]
                        for design, d in loss["by_study_design"].items()]))
            add("")

    gaps_by_loss = report["loss_by_gap_type"][:15]
    if gaps_by_loss:
        add("### Which gaps account for the most lost information")
        add("")
        add("Ranked by volume of words, not by number of items, so a gap that "
            "swallows long qualifiers outranks one that swallows a single word. "
            "`dropped` counts the items that went nowhere at all.")
        add("")
        add(_table(["gap type", "words", "items", "words per item", "dropped", "papers"],
                   [[g["gap_type"], g["words"], g["items"], g["words_per_item"],
                     g["dropped_items"], g["papers"]] for g in gaps_by_loss]))
        add("")

    add("## 2. Fit rates (the model's own grade)")
    add("")
    add("Stage 2's three-way grade saturates: a schema reduces information by "
        "definition, so almost everything is `lossy` and the split carries little "
        "signal. It is kept because `none` and `full` are still worth seeing - a "
        "`none` is a finding CAMO cannot express at all - but the quantities in "
        "section 1 are the measurement.")
    add("")
    fit_order = _order(rates["overall"], FIT_ORDER)
    add(_table(["set", *fit_order, "n"],
               [["all findings", *_grade_row(rates["overall"], fit_order)]]
               + [[f"design: {k}", *_grade_row(v, fit_order)]
                  for k, v in rates["by_study_design"].items()]
               + [[f"kind: {k}", *_grade_row(v, fit_order)]
                  for k, v in rates["by_finding_kind"].items()]))
    add("`full` means every piece of the sentence landed in a structured slot; "
        "`lossy` means something went to free text or was dropped; `none` means the "
        "finding could not be represented as CAMO edges at all.")
    add("")

    add("## 3. Validation rate")
    add("")
    validation = report["validation"]
    add(f"{validation['counts'].get('pass', 0)} of "
        f"{validation['counts'].get('pass', 0) + validation['counts'].get('fail', 0)} "
        f"records validate as a `CausalGraph`"
        + (f" ({validation['rate']:.0%})" if validation["rate"] is not None else "")
        + (f"; {validation['counts']['not_run']} not checked (no nodes or edges to "
           "validate, or --no-linkml)" if validation["counts"].get("not_run") else "")
        + ".")
    add("")
    if validation["common_errors"]:
        add(_table(["validation error", "records"],
                   [[message, count] for message, count in validation["common_errors"]]))
        add("")

    add("## 4. Gap types")
    add("")
    in_use = [g for g in report["gap_types"] if g["items"]]
    add(_table(["gap type", "status", "items", "papers", "first seen in batch",
                "impact (person)", "proposed change (person)"],
               [[g["label"], g["status"], g["items"], g["papers"],
                 g["first_seen_batch"], "", ""] for g in in_use]))
    unused = [g["label"] for g in report["gap_types"] if not g["items"]]
    if unused:
        add("")
        add(f"No residue item has been placed in {len(unused)} other gap type(s) yet: "
            + ", ".join(f"_{label}_" for label in sorted(unused)) + ". "
            "A seed type that stays empty across the corpus is itself a result.")
    add("")
    examples = [g for g in report["gap_types"] if g["example_text"]][:12]
    if examples:
        add("One example per gap type:")
        add("")
        for gap in examples:
            add(f"- **{gap['label']}** - \"{gap['example_text']}\" "
                f"(went to `{gap['example_placed_in']}`)")
        add("")

    add("## 5. Saturation")
    add("")
    add(_table(["batch", "papers", "items labelled", "new gap types proposed",
                "kept", "merge proposals", "split proposals"],
               [[number, row["papers"], row["items_labelled"],
                 _cell(row["new_gap_types_proposed"]), row["new_gap_types_kept"],
                 row["merge_proposals"], row["split_proposals"]]
                for number, row in report["saturation"]["per_batch"].items()]))
    add(f"**{report['saturation']['verdict']}.**")
    add("")

    add("## 6. Free-text audit")
    add("")
    add("Which free-text slots the fitting stage leaned on, and which gap types "
        "ended up in each. A slot that is filled often is a place where the schema "
        "is holding prose instead of structure. `records` counts records where the "
        "slot held prose, so a slot that may hold either an ontology CURIE or free "
        "text (`entity_term`, `scope_conditions`) is counted only when it held text.")
    add("")
    add(_table(["slot", "free text?", "records", "share", "residue items",
                "gap types seen there", "example"],
               [[row["slot"],
                 "" if row["free_text"] is None else ("yes" if row["free_text"] else "no"),
                 row["filled_in_records"],
                 f"{row['share_of_records']:.0%}" if row["share_of_records"] is not None else "",
                 row["residue_items"],
                 _cell(row["gap_types"]),
                 (row["examples"] or [""])[0]]
                for row in report["free_text_audit"]
                if row["filled_in_records"] or row["residue_items"]]))
    add("")
    structured_residue = [r for r in report["free_text_audit"]
                          if r["free_text"] is False and r["residue_items"]]
    if structured_residue:
        add("Residue was recorded in "
            + ", ".join(f"`{r['slot']}`" for r in structured_residue)
            + ", which cannot hold free text at all. Either the slot did not hold "
              "what the finding said, or the fit called something residue that the "
              "schema structured. Worth reading those items in `residue.csv`.")
        add("")

    add("## 7. Round trip")
    add("")
    trip = report["round_trip"]
    match_order = _order(trip["by_match"], MATCH_ORDER)
    add(_table(["match", *match_order, "n"],
               [["Rosetta vs original", *_grade_row(trip["by_match"], match_order)]]))
    add(f"{trip['skipped']} record(s) were not compared (no edges, failed validation, "
        "or fit of none)."
        + (f" {trip['by_match']['error']} comparison call(s) failed; those records still "
           "need a run." if trip["by_match"].get("error") else ""))
    add("")
    if trip["aspects_of_loss"]:
        add(_table(["aspect", "differences"],
                   [[aspect, count] for aspect, count in trip["aspects_of_loss"]]))
        add("")
        add("The Rosetta target renders node labels, the predicate, one hedge, "
            "negation and the mediation, context and strength clauses. Anything else "
            "a record holds - comparator, dose, temporal extent, scope conditions, "
            "the philosophical features - cannot appear in a Rosetta statement, so it "
            "shows up here as loss. Read this table as a measure of that target, not "
            "only of the schema.")
        add("")

    add("## 8. Agreement check")
    add("")
    agree = report["agreement"]
    add(f"{agree['sampled']} fits are in `{agree['file']}` ({agree['sample_rule']}, "
        f"seed {agree['seed']}). ")
    if agree["reviewed"]:
        add(f"A reviewer has graded {agree['reviewed']}; they agree with the model on "
            f"{agree['agreed']} ({agree['agreement']:.0%}).")
    else:
        add("No reviewer grades yet: fill in `reviewer_fit` and re-run `report`.")
    add("")

    failed = report["errors"]
    if any(failed.values()):
        add("## 9. Calls that failed")
        add("")
        add(_table(["stage", "failed calls"],
                   [[k, v] for k, v in failed.items() if v]))
        add("A failed call is a missing measurement, not a result: the counts above "
            "are over what came back. `--retry-errors` re-runs the stage 2 failures.")
        add("")

    add("## 10. What the code checks flagged")
    add("")
    for title, key in (("Stage 1 (findings)", "stage1"), ("Stage 2 (fits)", "stage2"),
                       ("Stage 4 (rendering)", "stage4_render")):
        counts = report["flags"][key]
        add(f"**{title}**: {_cell(counts) or 'nothing flagged'}  ")
    problems = report["flags"]["stage2_schema_problems"]
    if problems:
        add("")
        add("Slots or enum values the fitting stage used that are not in the digest:")
        add("")
        add(_table(["problem", "records"], [[p, n] for p, n in problems]))
    add("")

    add("## Files")
    add("")
    for name, what in (
        ("findings.csv", "stage 1, one row per finding, with the span check"),
        ("fits.csv", "stage 2, one row per finding, with the fit grade and checks"),
        ("residue.csv", "every residue item and the gap type it carries now"),
        ("gaps.csv", "the gap list, with blank impact and proposed-change columns"),
        ("lossiness.csv", "one row per fitted finding: how much of it the schema held"),
        ("gap_loss.csv", "gap types ranked by the volume of information they absorb"),
        ("freetext_audit.csv", "free-text slot usage"),
        ("roundtrip.csv", "stage 4, one row per compared record"),
        ("roundtrip_differences.csv", "stage 4, one row per difference"),
        ("agreement.csv", "the review sample; fill in reviewer_fit"),
        ("report.json", "every number in this report, for recomputation"),
    ):
        add(f"- `{name}` - {what}")
    add("")
    return "\n".join(lines)
