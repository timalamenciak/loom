# Evaluating the interstitial workflow

Four tracks, prepared and tested offline but not yet run against a real model
at scale: running them costs model calls, so they wait for a choice of model,
endpoint and spending limit. The plan they come from is step 13 of
`docs/interstitial/history/dev_plan-11-24-2026.md` in the repository.

Mocked runs (`--mock`) show the code works. They say nothing about WARP or
any model and are labelled `mock: true` in every output.

Track A, which compared CAMO fits with WARP fits of the same sentences, ended
with CAMO; its record and the 2026-11-25 smoke test are in
`docs/interstitial/history/evaluation-track-a.md` in the repository. The retrieval
check from that work still runs, offline or live:

```bash
python manage.py interstitial warp_retrieval_smoke --offline
python manage.py interstitial warp_retrieval_smoke
```

## Track B: extraction

Prepared sample: `eval/papers-b-gold_set.json`, all 9 PDFs in
`../gold_set/pdf` (seed 20261124; the sampler takes `--n` of a larger folder).
One extraction call per paper:

```bash
python manage.py interstitial warp_eval extract eval/papers-b-gold_set.json --model <profile> --out eval/track-b
```

```bash
python manage.py interstitial warp_eval extract-report eval/track-b
```

The report counts findings by kind and topic (costs, work carried out,
guidance, tolerances, interactions and criteria assessments included) and by
check flag (unverified quotations, cited findings, lost hedges). It describes
what the extraction prompt finds, not how well WARP represents it: track B
changes what is extracted, so its numbers are never attributed to WARP's
representation.

## Track C: deterministic extraction (the parallel corpus)

The long-term objective is to replace LLM-based extraction with deterministic
linguistic and semantic methods, which needs a benchmark no prompt re-run can
provide: the source passage with exact character offsets, the sentence that was
written from it, the structured representation it was fitted to, whether a
person accepted or corrected either, and the passages that produced nothing.
Every annotation made in this tool now contributes one, as a by-product of the
review ([CORPUS.md](CORPUS.md)):

```bash
python manage.py interstitial warp_cli corpus media/interstitial/papers/* --out eval/corpus-<date>
```

Nothing to run and nothing to pay for: the corpus accumulates from work already
done. Two cautions when it is used as a benchmark. Filter on
`provenance_complete` for experiments that must reproduce the run that produced
a sentence — a paper annotated before the corpus existed cannot, and says so
rather than pretending otherwise. And treat only `confirmed_absent` coverage as
a labelled negative: `no_findings_reported` is a model's silence, which is the
very thing under test.

The **semantic alignments** ([ALIGNMENT.md](ALIGNMENT.md)) are the part of the
corpus a rule induction or program synthesis experiment reads first:
`alignments.jsonl` gives, per semantic role, the source characters, the
sentence characters and the transformation that connects them. Three cautions
of their own. The operations are the model's proposals about its own work, so an
experiment that treats them as ground truth is measuring the model's
self-description, not the transformation — start from `status == "valid"`, where
the labels have been checked against both texts. Keep
`evidence_class in ("copied", "explicated")` as the supported set and the
`inferred` ones as the contrast set; mixing them is the one mistake that would
make a learned extractor confidently wrong. And an alignment describes one
wording: `sentence_revision` and `alignment_status` say which, and whether it
still holds.

This track costs one model call per six sentences, paid when a paper is
extracted. It has not been run against a real model either: the mechanics are
tested offline (`test_corpus_align.py`), and the fixture labels are fixtures.

## Track D: a second model as judge

Every extraction and every fit can now be read back by a model you choose
separately, against eight stated criteria per stage
([README](README.md) → *A second model as judge*, `warp_judge.py`):

```bash
python manage.py interstitial warp_cli judge media/interstitial/papers/<id> --judge-model claude-sonnet
```

This has not been run against a real model. Its mechanics are tested offline
(`test_warp_judge.py`) and the fixture verdicts are fixtures.

Three cautions for anyone using judgements as evidence, in the order they bite.

**A verdict is the judge's proposal and the code's arithmetic, not a
measurement.** Each record carries two: `model_verdict`, the label the judge
wrote, and `verdict`, computed here from the severities it gave. Start from
`verdict`, and treat a record with `checks.verdict_disagreement` as a reply that
said two things rather than one — the disagreement rate is itself worth
reporting, because it says how carefully the judge used its own severity scale.

**Filter on the judge's own reliability before reading its findings.**
`checks.problems` holds what the deterministic checks found in the reply itself:
`quotation_not_found:<criterion>` is a concern whose evidence is not in either
text the judge was shown, `criterion_not_judged` and `unmet_without_concern` are
assessments it left incomplete, and `suggestion_drops_hedge` /
`suggestion_adds_certainty` are reworded sentences that fail the extraction's own
checks. An experiment that pools concerns without excluding the unfound
quotations is measuring the judge's fluency, not the work.

**`self_judged` is the one flag that invalidates a comparison.** A judgement
whose judge is the model that did the work is a self-assessment; pooling those
with independent ones produces a number about neither. The run report carries it
too, so a whole run can be excluded in one test.

A judgement of a sentence states the wording and revision it judged
(`sentence_sha256`, `finding_revision`); one of a fit states the `fragment_hash`.
A judgement whose key no longer matches describes work that no longer exists and
is not evidence about what is there.

**Measuring a deterministic extractor** is `warp_cli.py evaluate`
([RULES.md](RULES.md#evaluation)), and it needs no model at all:

```bash
python manage.py interstitial warp_cli evaluate media/interstitial/papers --library rules.yaml --split test --out eval/rules-<date>
```

It partitions by **document**, never by sentence, and re-checks the split; it
scores each component of a claim separately, so a reversed causal direction
cannot be averaged away; it reports precision and recall under two criteria that
the report itself defines; it measures specificity only over `confirmed_absent`
paragraphs, and reports it as unknown rather than 1.0 where nobody has confirmed
one; and it fails a regression check when a guarded metric falls, so a build can
stop on it.

Two things to settle before any number from it is worth quoting. The default
`--reference-level accepted` measures the rules against controlled sentences a
person validated; `parsed` measures agreement with a model's unreviewed output,
which is not accuracy, and every report says which was used. And the corpus
needs genuinely distinct documents: the four papers to hand are one PDF
converted twice, so the partition's validation and test splits come out empty
and the framework says so rather than reporting a test score computed on the
training set.
