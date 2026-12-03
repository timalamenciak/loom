# Pattern discovery and the saturation question

**Semantic extraction saturation is a hypothesis, not a finding.** The question
is whether the number of genuinely new extraction patterns falls off as an
annotated corpus grows — and if it does, how much of extraction could be
formalised into deterministic procedures. This module exists to let that be
tested. It does not assume the answer, it does not report one, and every result
it produces carries the caveats that bound what it can support.

Nothing here calls a model. A label or an explanation for a discovered cluster
may come from a person or from an LLM — `label()` records which — but the
analysis never needs one.

## Contents

- [What it reads](#what-it-reads)
- [Abstraction levels](#abstraction-levels)
- [Pattern families and their statistics](#pattern-families-and-their-statistics)
- [Novelty: structure against wording](#novelty-structure-against-wording)
- [Saturation analysis](#saturation-analysis)
- [Automation opportunity](#automation-opportunity)
- [Exploring and labelling families](#exploring-and-labelling-families)
- [Exports](#exports)
- [Running it](#running-it)
- [Assumptions](#assumptions)
- [Files](#files)

## What it reads

The corpus the earlier phases built: the parallel corpus records, the semantic
alignments and their transformation operations, the dependency analyses, the
pattern abstractions and the controlled sentences. One finding is one unit of
analysis, assembled from all of them.

Two entry points, and the second is the reproducible one:

```powershell
python manage.py interstitial warp_cli discover web_data --out discovery
```

```powershell
python manage.py interstitial warp_cli discover --export corpus_2026_11 --out discovery
```

An analysis run from an exported corpus directory depends on nothing but those
files and the configuration it records — no application state, no model, no
network.

## Abstraction levels

A pattern family is an artefact of the abstraction that produced it. Imposing
one representation would decide the saturation question in advance, so several
are reported side by side and none is privileged:

| view | abstraction | structural | groups findings by |
|---|---|---|---|
| `dependency` | grammatical | yes | the root's voice and its argument arcs, with words and order abstracted away |
| `semantic_role` | semantic | yes | which semantic roles are present and how they relate |
| `predicate_family` | semantic | yes | the normalized predicate family, its direction, whether it claims causation, whether it is a null |
| `operation_sequence` | transformation | yes | the sequence of transformation operations, role by role |
| `feature_combination` | mixed | yes | voice, root part of speech, roles present, predicate family, and the negation / modality / conditionality / comparison / coordination flags |
| `pos` | grammatical | yes | the part-of-speech sequence |
| `lemma` | lexical | no | the sentence with roles slotted and the rest lemmatized |
| `surface` | lexical | no | the sentence with roles slotted and every other word verbatim |
| `ontology_constrained` | semantic | no | the semantic pattern with role fillers replaced by selected ontology terms |

A view that has nothing to read reports no families rather than guessing: with
no controlled sentences in the corpus, `predicate_family` is empty.

## Pattern families and their statistics

Per family, at a configured minimum support:

- **occurrences** and **distinct documents**;
- **journals** and **ecological domains**, with `metadata_available` saying
  whether that metadata existed at all — a journal comes from Crossref, and a
  domain only from a mapping the user supplies (`--domains`);
- **lexical diversity**: distinct surface patterns, distinct lemma patterns,
  surface patterns per occurrence, and the type-token ratio of the words inside
  the role fillers;
- **semantic role consistency**: the share of members sharing the most common
  role set, predicate family and evidence class, and their mean — reported
  separately because a family can be structurally tight and semantically mixed,
  which is the thing worth seeing rather than averaging away;
- **transformation operation frequencies** and evidence classes;
- **validation and correction rates** from the review history;
- **problems** carried by its members (alignment guards that fired, controlled
  sentences that would not parse) and the resulting error rate;
- **three representative examples**, each with its sentence, source passages,
  controlled sentence, roles with their operations, and dependency tree.

## Novelty: structure against wording

A new surface pattern over a dependency structure the corpus has already seen
is a **lexical variation**, not a discovery. Conflating the two is the easiest
way to make saturation look impossible, so `novelty()` classifies every finding
in document order as `novel_structure`, `lexical_variation` or `seen`, against
the `dependency` view as the structural reference.

This is the module's one modelling decision. It is recorded in every
configuration under `view_definitions` and `structure_reference` so a reader can
disagree with it and re-run.

## Saturation analysis

Two curves per view, both seeded and recorded:

- **cumulative discovery**: distinct patterns against documents, over many
  randomised document orderings, reporting the mean, minimum, maximum and
  standard deviation at each position, plus the new patterns each document
  brought. One ordering says as much about the order as about the corpus.
- **rarefaction**: distinct patterns against subsample size, over repeated
  subsamples without replacement — the same question without an ordering.

And comparisons across **sections**, **journals** and **domains**, with
`patterns_per_finding` alongside the raw counts, because a group with fewer
documents shows fewer patterns for that reason alone. A comparison whose
metadata does not exist reports `available: false` and why.

Every curve carries an interpretation note: a falling count of new patterns per
document is *consistent with* saturation and does not demonstrate it. Over a
small corpus the curve is dominated by how much each document happens to
contain.

## Automation opportunity

Per family: its frequency and spread, its semantic consistency, its error and
correction rates, which transformation operations it uses, and a verdict —
`deterministic_candidate` — with `blocked_by` listing every reason it is not
one. A family is blocked when its alignments declare `INFER` or `GENERALIZE`
(which a deterministic rule cannot reproduce), when they use `OTHER` (so what
was done is not described), when its semantic consistency is below the
configured threshold, when its problem rate is above the configured ceiling, or
when the view is lexical.

`estimated_rule_coverage` is **an estimate**, labelled as one in the record
itself (`estimate: true`, `empirically_validated: false`): the share of this
corpus's findings a family accounts for, which is an upper bound on what one
rule for it could cover. It is not a measured extraction result. Measuring
coverage is the rule subsystem's job, against held-out documents.

## Exploring and labelling families

The CLI ranks families by frequency per view and prints representatives
(`--limit`, `--examples`). Researchers can then name and reorganise candidate
families, with nothing overwritten:

```python
store = discover.load_labels("labels.json")
discover.label(store, "fam:dependency:abc123", label="simple directed effect",
               by="A. Reviewer")                       # agent="llm" is allowed too
discover.merge(store, ["fam:...a", "fam:...b"], into="fam:...c", note="one structure")
discover.split(store, "fam:...d", into=["fam:...e", "fam:...f"], note="two readings")
discover.save_labels("labels.json", store)
```

Every operation appends a revision with its time, author and agent kind, and a
merge or split marks both sides rather than deleting either. `--labels` reads
the store back into the CLI listing and the CSV export.

## Exports

`write()` produces a directory: `pattern_families.jsonl` and `.csv`,
`examples.jsonl`, `saturation.jsonl` and `.csv`, `novelty.jsonl`,
`comparisons.jsonl`, `automation_assessment.jsonl`, plus `configuration.json`,
`summary.json`, `manifest.json` and a `README.md` that repeats the caveats
inside the artefact.

## Assumptions

Stated here because an analysis whose assumptions are implicit cannot be
argued with:

1. **One finding is the unit.** A sentence, not a passage and not a statement.
   A passage that produced two findings contributes two units.
2. **A family is a set of findings sharing one key at one view.** Nothing is
   clustered by similarity; keys match exactly. That makes families
   reproducible and makes them coarser than a human would draw them.
3. **`dependency` is the structural reference** for the lexical/structural
   distinction, and the `structural` flag on each view is this module's
   judgement, not a property of language.
4. **Semantic consistency is measured over whatever annotations exist.** Most
   of a growing corpus is unreviewed, so a "consistent" family may be
   consistently wrong, and `measured_over` says how many of the three measures
   had anything to measure.
5. **Documents are identified by content.** The same PDF saved twice is one
   document, which is right for a saturation curve and will surprise anyone
   counting paper directories.
6. **Minimum support, iteration count, seed, consistency threshold and error
   ceiling are configuration**, recorded with every result, not thresholds with
   a claim behind them.
7. **A corpus digest is part of the configuration**, so two analyses can be
   compared only when they really ran over the same material.

## Files

| File | What it is |
|---|---|
| `corpus_discover.py` | the views, the families and their statistics, novelty, the curves, the comparisons, the assessment, the labelling store and the exports |
| `test_corpus_discover.py` | reproducible analytical tests over synthetic multi-document corpora, including the case where one view saturates and another does not |
