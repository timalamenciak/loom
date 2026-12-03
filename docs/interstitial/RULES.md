# Executable extraction rules

The experimental symbolic extraction subsystem: a declarative rule language, an
executor, template induction from the corpus, and a hybrid pipeline with four
arms. It exists to find out **which parts of scientific knowledge extraction
can be formalised** into transparent, reusable, deterministic procedures — and
which cannot. Reducing model calls is a by-product, not the objective. A rule
that is fast and wrong is worse than no rule.

Nothing in `corpus_rules.py` or `corpus_rules_induce.py` imports a model
client, and a test asserts that. A model may *propose* a rule and may serve as
a fallback the caller wires in; execution, testing and evaluation never touch
one.

- `corpus_rules.py` — the schema, the executor, the library, the hybrid pipeline
- `corpus_rules_induce.py` — template induction, and the extension points
- `corpus_rules_eval.py` — partitions, the comparison, the metrics, regression,
  and the longitudinal experiments
- `rule_library.yaml` — the committed starter library: four hand-written rules,
  all `experimental`
- `rule_library_baseline.json` — what that library measures, as a regression guard
- `test_corpus_rules.py` (58 tests), `test_corpus_rules_eval.py` (48) and
  `test_rule_library.py` (28), all model-free
- CLI: `warp_cli.py induce`, `rules`, `apply-rules`, `evaluate`

## A rule is data, not code

There is deliberately no generated Python. A rule is a document a person can
read, edit and argue with; an induced program nobody can read is not
inspectable, whatever its F1. The schema is itself data (`corpus_rules.SCHEMA`),
so it can be printed and exported, and `corpus_rules.readable(rule)` renders any
rule as prose:

```
rule:hand:0001 v1  [validated]  active transitive directed effect

It matches a sentence where:
  - the voice is active
  - the root is VERB, and has lemma increase or reduce or enhance
  - root has a nsubj that is NOUN or PROPN, bound as source
  - root has a dobj that is NOUN or PROPN, bound as target
  - negation is False

It refuses to match when:
  - lemma_anywhere: associate, correlate

It then assigns:
  - source_entity <- the subtree of source
  - target_entity <- the subtree of target
  - predicate <- INCREASES when the root lemma is 'increase'
  - modality <- parse, OBSERVED when the parse has no modal

What has been measured: nothing. This rule has never been evaluated.
```

### The document

| Field | What it holds |
| --- | --- |
| `rule_id`, `version` | a persistent id, and an integer raised by every revision |
| `name`, `notes` | what a person calls it, and anything a reader should know |
| `status` | `proposed` → `experimental` → `validated`, or `deprecated` / `rejected` |
| `pattern_families` | the discovered families it was written for (`DISCOVERY.md`) |
| `match` | the conditions on the parsed sentence |
| `assign` | which matched token becomes which semantic role |
| `predicate` | how the matched predicate normalizes to the CNL registry |
| `modality` | how modality and negation are read off the parse |
| `output` | the templates that build the controlled sentence and a readable one |
| `provenance` | where it came from and everything that has happened to it |

`match` takes:

- `voice` — `active`, `passive`, or omitted for either
- `root` — `pos`, `tag`, `lemma`, `lemma_prefix` on the sentence's root token
- `dependency` — a list of arcs `{from, dep, pos, lemma, bind, optional, first}`,
  where `from` is `root` or an earlier arc's `bind`. Validation refuses an arc
  whose `from` nothing binds, so a chain that cannot be walked is caught before
  the rule is ever run.
- `require` — flags that must hold: `negation`, `modal`, `conditional`,
  `comparative`, `coordinated`
- `exclude` — conditions that must not: `lemma_anywhere`, `dep_present`,
  `pos_present`, `text_matches`
- `entity` — per binding, `entity_types` and `ontology_prefixes`, checked
  against groundings the caller supplies. A rule that wants an `ecoskos:` id and
  finds no grounding **abstains**; it never invents one.
- `context` — per binding, contextual constraints on what must accompany a match

### The output is a controlled sentence

A rule does not emit a graph. It emits controlled text, which
`corpus_cnl.parse` then has to accept (`CNL.md`). That is what makes the whole
path checkable: the grammar decides whether the rule's output is well formed,
the typed record says what it claims, and the existing adapters convert it to
CAMO or WARP. A rule whose output the grammar refuses has **failed**, loudly, at
the point of failure — `built: False`, `abstention: invalid_output` — rather
than producing a record nobody validated.

## Three things it will not do

**Guess.** A rule that does not match abstains and says which condition failed,
so a rule that never fires can be debugged instead of guessed at. Two tokens
satisfying one arc is an ambiguity, not a match: the rule did not say which, so
it does not pick. Two rules that make the same claim collapse into one finding
with both recorded; two rules that make *different* claims about one sentence
are a conflict and **neither** is kept.

**Promote itself.** `proposed → experimental → validated` moves only through
`set_status`, with an author and a reason, and `PROMOTABLE` refuses the jumps
that would skip evidence (a `proposed` rule cannot become `validated`). Passing
a test promotes nothing. Induction promotes nothing. `warp_cli.py rules
--promote` refuses to run without `--by` and `--reason`.

**Need a model.** See above.

## Coverage: the distinction that matters

A passage with no matching rule is **not covered**. A passage a person
confirmed holds no relevant finding is **confirmed empty**. These are different
facts — one is a gap in the rule library, the other is a labelled negative — and
`_coverage` never merges them. The statuses are:

| Status | Meaning |
| --- | --- |
| `extracted` | a rule produced a finding for this sentence |
| `conflicted` | rules disagreed, so nothing was kept |
| `extracted_by_llm` | the fallback answered where the library did not |
| `confirmed_empty` | a person recorded that there is no finding here |
| `not_covered` | no rule matched, and nobody has said whether there is anything to find |

`programmatic_coverage` counts **rule-pathway** extractions only, over this
passage's own sentences. A sentence the fallback answered is a sentence the
library did not cover, however the report reads.

## The hybrid pipeline

`extract(analysis, rules=…, mode=…, llm=…)`. The four modes are the experiment's
arms:

- `llm-only` — the baseline; no rule is run
- `rule-only` — what the library can do alone
- `rule-first` — the production shape: rules first, then the fallback for the
  sentences they did not cover (**partial extraction**, not the whole passage
  again)
- `parallel` — both run independently on the same passage so they can be
  compared without either influencing the other

`llm` is a callable the caller supplies and this module never builds. With
`llm=None`, `rule-first` is still useful: it reports exactly what a model would
have been asked. Every finding carries its `pathway` (`rule` or `llm`) and
`mode`, so the extraction pathway survives into the corpus.

`llm_calls_avoided` is counted, but it is a secondary number. The primary ones
are correctness and coverage.

## Induction

`corpus_rules_induce.py` is the deliberately simple end of rule induction:
take findings whose alignment a person **accepted**, read the dependency arc
that actually carried each semantic role, generalise over the group, and write a
rule document. No program synthesis, no search, no model.

The join it rests on: the alignment says which characters of the sentence are
the source (`ALIGNMENT.md`), the parse says which token heads those characters
(`PARSING.md`), and the path from the root to that token is what a rule can be
written against.

It is conservative on purpose. A constraint is written only where the whole
group agrees, and every narrowing is recorded in `generalisations` and
`refusals`:

```
no rule for pat:depe:ca90dbac6f6a (5 member(s)):
  - source_entity sat on 3 different paths (nsubj, nsubj>amod, nsubj>compound);
    the rule takes nsubj, which 1 of 5 member(s) sat on, and is narrower than the group
  - every core role resolved to the same path (nsubj), so no rule was written:
    one token cannot be both the source and the target
```

Refusals it makes by design:

- a path longer than two arcs (`MAX_PATH`) — refused rather than approximated
- a path whose final arc is not an argument arc — no role is bound to it
- both core roles on the same path — that is a coincidence of the group, not a rule
- a group that normalizes to more than one predicate — a rule cannot choose
- a group whose alignments declare `INFER`, `GENERALIZE` or another inferring
  operation — marked, because no deterministic rule reproduces an inference

A family that cannot bind both core roles gets **no proposal**: a rule that can
never build an output would only produce abstentions.

### Extension points

Each is a function you replace, and nothing else:

| To change | Replace |
| --- | --- |
| which findings may inform a rule | `candidates()` — its filter is the definition of *validated* |
| how a group becomes constraints | `generalise()` — antiunification over subtrees, a version-space search, a synthesiser over the CNL all slot in here |
| how findings are grouped | pass different groups to `induce()`, or another `view` |
| a model's proposal | `from_proposal()` — validates the document, records `author: "llm"` with the model's name, leaves it `proposed` |

## The starter library

`rule_library.yaml` holds four hand-written rules, every one `experimental`.
`test_rule_library.py` is their specification: what each one does, as a table of
sentences and the controlled sentences they produce.

| Rule | Structure | Example |
| --- | --- | --- |
| `rule:core:0001` | active transitive directed effect | "The grazing treatment increased plant diversity." → `[The grazing treatment] OBSERVED INCREASES [plant diversity] .` |
| `rule:core:0002` | the same, negated | "The grazing treatment did not increase plant diversity." → `… OBSERVED NOT INCREASES …` |
| `rule:core:0003` | passive, with an agent | "Plant diversity was increased by the grazing treatment." → `[the grazing treatment] OBSERVED INCREASES [Plant diversity] .` |
| `rule:core:0004` | passive association | "Soil moisture was associated with seedling survival." → `… OBSERVED ASSOCIATED_WITH …` |

`rule:core:0003` exists for directionality: the agent is the source and the
grammatical subject is the target, and reading them the other way round would
reverse every claim it produces. `rule:core:0004` normalizes to
`ASSOCIATED_WITH` and never to a causal predicate, and the three directed rules
exclude association wording, so a correlation cannot be read as a cause.
`rule:core:0002` is a separate rule rather than a flag so that a denied claim is
never turned into a measured null — `NO_DETECTED_EFFECT_ON` is a different
predicate and no rule here produces it.

**Nothing in it is `validated`**, so `apply-rules` and `evaluate` will not run it
without `--statuses experimental`. Promotion needs an evaluation on a corpus of
distinct documents, which this repository does not have yet.

Every rule records what it is known to get wrong. The sharpest one, on
`rule:core:0001`: "The revised protocol increased the sampling effort." fires and
produces a finding, because the rule has no notion of what a study entity is. (A
pronoun subject is already excluded by its `NOUN`/`PROPN` constraint; a noun one
is not.) That sentence is one of the three confirmed-empty paragraphs in the
test corpus, which is why the committed baseline's specificity is 0.6667 rather
than 1.0 — the weakness is measured, not hidden.

### The regression guard

`rule_library_baseline.json` is the evaluation of that library over the
eight-sentence corpus in `test_rule_library.py`:

| | |
| --- | --- |
| items / documents | 8 / 4 |
| programmatic coverage | 0.75 (it misses "Grazing caused an increase…" and "Fencing prevented…") |
| precision / recall / F1 (strict) | 1.0 / 0.75 / 0.8571 |
| predicate, direction, negation, modality | 1.0 each |
| specificity | 0.6667 over 3 confirmed-empty paragraphs |

`test_the_library_has_not_regressed` fails when a guarded metric falls, and
`test_the_baseline_belongs_to_this_library` fails as soon as any rule changes
version — so a library edit cannot quietly keep an old baseline. After reading
the new numbers, refresh it on purpose:

```powershell
$env:REFRESH_RULE_BASELINE=1; python -m pytest test_rule_library.py; Remove-Item Env:\REFRESH_RULE_BASELINE
```

Reversing `rule:core:0003`'s roles — the exact mistake the library must not make
— fails eight of those tests, including the behaviour table, the digest check
and the regression check.

The corpus behind the baseline is eight sentences built in the test. It is small
enough to read and large enough to catch a reversed direction, a lost negation, a
causal reading of a correlation and a rule firing on a methods sentence. It is
**not** a benchmark, and no number from it should be quoted as one.

## Evaluation

`corpus_rules_eval.py`. No model is called to produce any number in it, and a
test asserts that `evaluate` has no way to accept one: an evaluation that could
fall back to a model would be measuring the pair, and the number everyone would
quote is the pair's.

### Partitions are by document

Two findings from one paper share its wording, its authors and its subject, so
splitting sentences across train and test would leak the answer and flatter the
library. `partition` shuffles **documents** by a recorded seed and deals them
out whole, then `leakage` re-checks the split it just made — a partition
function is exactly the kind of code that looks right and quietly leaks.

A corpus too small to divide says so (`warnings`) instead of borrowing a
document from another split. `folds_by(findings, key="journal")` gives
leave-one-journal-out folds, because generalising to a journal the library has
never seen is a different question from generalising to a held-out paper.

### The reference

The corpus's own **controlled sentence** (`CNL.md`), because it is the only
representation that is both typed and checkable: the grammar parsed it, so its
components are the sentence's structure rather than a reading of it.

| `reference_level` | What it means |
| --- | --- |
| `accepted` (default) | only controlled sentences a person accepted. The only level whose results are evidence about the rules. |
| `parsed` | any parsed controlled sentence, reviewed or not. For exploring an unreviewed corpus; every report it produces carries `reference_validated: False`. |

`items_of` returns the measurable findings **and a census of the excluded**
(`no_parse`, `no_controlled_sentence`, `not_parsed`, `not_accepted`). An
evaluation over 3 of 126 findings is a different claim from one over 120, and
the reason for each exclusion is what a reader needs to judge it.

### A claim is compared component by component

`compare` scores the source, the target, the normalized predicate, the
direction, the modality (and its hedging), the negation and the contextual
qualifiers, each on its own. A library that gets the entities right and the
direction backwards is not 86% correct; it is wrong in the way that matters
most, and `direction_reversals` counts exactly that case.

Two criteria, both defined in every report:

- **strict** — source, target, predicate, direction, modality and negation all
  match exactly, after whitespace, case and edge punctuation are folded.
- **relaxed** — predicate, direction, modality and negation match, and each
  entity shares at least 0.5 token F1 with its reference. It forgives wording
  and nothing else.

Each item carries exactly one reference, so `recall = TP / items` and
`precision = TP / claims`: a wrong answer is both a false positive and a missed
finding. Counting only abstentions as false negatives would let a library raise
its recall by answering wrongly instead of declining.

An abstention is **not** a wrong answer. `compare(reference, None)` returns
every component uncompared and the item counts as a false negative, never as a
false positive.

### What a report holds

| Metric | |
| --- | --- |
| `precision_*`, `recall_*`, `f1_*` | under both criteria, with `true_positive`, `false_positive`, `false_negative`, `claims` and both rates |
| `programmatic_coverage`, `abstention_rate` | what share of the corpus the rules answered at all |
| `components` | per-component accuracy, plus mean token overlap for the entities and mean fidelity for the contexts |
| `predicate_accuracy`, `predicate_confusion` | and `direction_accuracy`, `direction_reversals` |
| `modality_accuracy` (+ hedging), `negation_accuracy`, `contextual_fidelity` | the preservation metrics the brief asks for by name |
| `by_family`, `by_journal`, `by_domain`, `by_section` | every headline metric again, so "it works" can be met with "on what" |
| `by_rule` | what each rule fired on and got right, which is what `--record` writes into its provenance |
| `specificity` | over paragraphs a person confirmed hold no finding |
| `llm` | calls avoided, and the tokens the corpus recorded for the calls that produced those references |
| `examples` | correct, wrong and missed, with the reference beside what was produced |
| `abstention_reasons` | why it declined, counted — the first thing to read after coverage |

### The negatives

A library that never abstains looks excellent on findings alone.
`evaluate_negatives` runs the library over paragraphs a person recorded as
`confirmed_absent` (`warp_cli.py cover`); a rule firing there is a false
positive against a labelled negative, not an uncovered passage.

Where nobody has done that review, specificity is **`None` and the report says
so**: "It is not 1.0; it is unknown." Defaulting an unmeasured metric is the
easiest way to publish a flattering number, and the test that holds this line is
`test_specificity_is_unknown_rather_than_perfect_without_negatives`.

### Calls and tokens

`llm_calls_avoided` is the number of items the rules covered — one call per item
in the rule-first arm. It is arithmetic over what the corpus recorded, not a
counterfactual experiment, and it says so in the report.

`load_token_costs(papers)` reads the token counts of the calls that actually
produced the references. One call generates controlled sentences for several
findings, so its tokens are divided equally across the findings that shared it:
an attribution over past spending, stated as such.

### Regression

`regression(baseline, current)` compares two reports and fails on a guarded
metric falling by more than a tolerance the caller sets:

- **Guarded**: precision, recall, F1, and the predicate, direction, negation and
  modality accuracies, plus specificity.
- **Reported, not guarded**: coverage. A library that abstains more may be a
  better library.
- **Also a failure**: a metric that was measured before and cannot be measured
  now, and two reports that were not computed over the same corpus at the same
  reference level — those are not comparable, so a pass would be meaningless.

`save_baseline` writes a report without its rows (a baseline is for comparing,
not for reading), and `warp_cli.py evaluate --baseline` exits non-zero on a
regression, so a build can fail on one.

### Longitudinal

- `sweep` measures the same library over corpora of growing size, **by
  document**, sampling each size several times from the seed and reporting the
  spread beside the mean: a metric whose standard deviation is larger than the
  difference between two sizes has not told you anything.
- `across_versions` measures every library version over one fixed corpus, each
  entry carrying the library's digest and a regression check against the version
  before it.
- `longitudinal` does both and `write` puts the lot on disk: `items.jsonl`,
  `items.csv`, `report.json`, `by_family.csv`, `by_journal.csv`, `by_rule.csv`,
  `longitudinal.json`, a `README.md` that states what the numbers do not
  support, and a `manifest.json` with the headline figures and the caveats.

A library's digest covers the rules in force — each rule's id and version — so
recording an evaluation does not change it. The digest identifies what the
library *does*, not what is known about it.

## Using it

```powershell
python manage.py interstitial warp_cli parse papers/                       # dependency parses, no model
python manage.py interstitial warp_cli apply-rules papers/ --library rule_library.yaml --statuses experimental
python manage.py interstitial warp_cli induce papers/ --out proposals.json # propose rules, no model
python manage.py interstitial warp_cli rules rules.yaml --show rule:dependency:0001
python manage.py interstitial warp_cli rules rules.yaml --promote rule:dependency:0001 --to experimental --by "A. Reviewer" --reason "evaluated on held-out documents"
python manage.py interstitial warp_cli apply-rules papers/ --library rules.yaml --verbose
python manage.py interstitial warp_cli evaluate papers/ --library rules.yaml --split test --out evaluation/
python manage.py interstitial warp_cli evaluate papers/ --library rules.yaml --baseline baseline.json --record
```

`induce` prints every proposal's generalisations and refusals, and every family
it refused to write a rule for. `--add rules.yaml` writes the proposals into a
library, still `proposed`. `apply-rules` runs `validated` rules only unless
`--statuses` says otherwise: a proposal is not run until somebody promotes it.

A library is YAML (or JSON) and keeps **every version** of every rule, with a
`history` of what was added when and a `digest` over the whole thing, so a
result can be tied to the exact library that produced it.

## Limitations, honestly

- **Rules are induced from, and execute on, the interstitial sentence**, not the
  source prose. The alignment records sentence offsets, so that is what the
  inducer can read. What this formalises is therefore the
  *sentence → structured record* step, not finding detection in raw prose.
  Inducing against `source_spans` and the document parse is the obvious next
  extension, and `role_arcs()` is where it goes.
- **Coverage is low and that is the measurement.** Two hand-written rules over
  139 real interstitial sentences extracted 1 (0.7%). The uncovered sentences
  use `causes`, `tends to outcompete`, `resulted in`, `was effective at` —
  constructions no one has written a rule for yet. This is the baseline the
  research question is about, not a defect to be hidden.
- **Induction needs accepted alignments.** On a corpus whose alignments are
  unreviewed, `--all-alignments` will explore, and every proposal records that
  it did. Proposals from mock or unreviewed alignments are usually refused by
  the same-path guard, because arbitrary spans resolve to one token.
- **The parser's limits are the rules' limits.** `en_core_web_sm` tags `altered`
  and `affected` as adjectives in `The treatment altered diversity`, leaving the
  sentence with no verbal root — so no rule matches, correctly but unhelpfully.
  See `PARSING.md`; a larger model parses terse scientific prose better.
- **The evaluation framework is built; nothing has been evaluated on a real
  corpus.** The committed library's only numbers come from the eight-sentence
  fixture corpus in `test_rule_library.py`, which exists to catch regressions,
  not to support a claim about the literature. No rule in this repository has a
  validation entry from a corpus worth measuring on. The four-paper corpus to hand is one document converted twice with
  unreviewed mock controlled sentences, so `partition` warns that its validation
  and test splits are empty, `specificity` is unknown for want of a single
  `confirmed_absent` paragraph, and every metric the two hand-written rules
  produce on it is `not measured` or zero. The framework reports that honestly;
  it does not make the corpus adequate.
- **An evaluation at `reference_level="parsed"` is not accuracy.** It is
  agreement with a model's unreviewed output. Only `accepted` — the default —
  measures the rules against a person's validated reading, and that needs
  somebody to review controlled sentences first.
- **Nothing here should be read as evidence that any rule works.**
