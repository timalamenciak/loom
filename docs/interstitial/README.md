> **Now part of Loom.** This tool's code lives in `apps/interstitial/engine/`
> (research and command-line tools in `engine/research/`), its settings in
> `config/interstitial/`, its runtime state in `media/interstitial/`, and its
> tests in `tests/interstitial/`. Commands written `python manage.py
> interstitial <tool> ...` below were `python <tool>.py ...` in the stand-alone
> repo. The stand-alone Flask server (`web_app.py`, WEB_INTERFACE.md) is
> replaced by Loom's own views; mentions of `web_data/` and `.web_cache/` now
> mean `media/interstitial/papers/` and `media/interstitial/cache/`. The rest of
> these documents describe the workflow as it was written for the stand-alone
> tool.

# Interstitial sentences tool

## WARP (the default for new work)

The tool annotates articles into **WARP** (the EcoWeaver profile of SEPIO and
CAMO), pinned to the release in `warp_dependency.yaml`: `draft-0.7.0` =
`130d694d…`, schema 0.7.0, CAMO 0.10.0, renderer `warp-rosetta/2`. The
release is copied once, from the Git objects of that commit in the local WARP
checkout, into an immutable, hash-verified snapshot; nothing is fetched at
start-up and a tampered, mixed or wrong snapshot stops the tool before any
model call.

```powershell
python manage.py warp acquire
```

```powershell
python manage.py warp verify
```

Then use the web interface (`python web_app.py`, see
[WEB_INTERFACE.md](WEB_INTERFACE.md#warp-papers-the-default)) or the command
line, which runs the same pipeline on the same paper directories:

```powershell
python manage.py interstitial warp_cli extract paper.pdf --out papers --predicate-group causal --model spark-gemma
```

```powershell
python manage.py interstitial warp_cli verify papers/<id> --finding f1 f2 f3
```

```powershell
python manage.py interstitial warp_cli fit papers/<id> --model spark-gemma
```

Choose one predicate group before generating sentences: use the web interface's
**Predicate group** selector or `extract --predicate-group causal` on the command
line. Extraction looks only for atomic claims of that type, and annotation uses
the same group. The choice is fixed when generation starts; upload the PDF again
for a different group. Older saved papers retain their original routing.

```powershell
python manage.py interstitial warp_cli accept papers/<id> --finding f1 f3 --reviewer "A. Reviewer"
```

```powershell
python manage.py interstitial warp_cli export papers/<id> --out exports
```

`--model` names a profile in `web_models.yaml` and `--judge-model` names the
profile that judges its work (`none` turns judging off); `--mock` runs every
stage on offline fixtures (mechanics only, never a result). `validate` assembles,
derives and runs every check; `report` prints each finding's sentence review,
model response, computed fit, validity and annotation status as separate
columns; `fit-run RUN_DIR` fits a schema-test run's findings with WARP beside
its CAMO fits (the representation comparison).

What a WARP annotation is, step by step:

| Stage | Module | What happens |
|---|---|---|
| extract | `warp_extract.py`, `warp_mode_prompts.md#extract` | atomic findings for the selected predicate group: standalone sentence, verbatim quotation, kind, topics, attribution; methods included; hedging and citations checked |
| ground | `warp_grounding.py` | nodes planned with WARP node templates; target-specific OLS searches, ELMO, Wikidata and WARP's local register supply terms for each variable or slot; draft local terms proposed, never published |
| route, fit | `warp_fit.py` | uses the paper's fixed predicate group (historical papers retain their routing); statements and supporting records are fitted under local handles; provenance, quotation and authorship are written by code; judgements (direction, strength, neutral evidence) are never filled to pass validation |
| judge | `warp_judge.py`, `warp_judge_prompts.md` | a second model reads each sentence against the passage it was written from, and each fit against its sentence: eight criteria per stage, concerns with verbatim evidence, an optional reworded sentence. Advice for a reviewer; nothing accepts, rejects, edits or re-runs on a verdict |
| validate | `warp_validate.py` | LinkML, WARP's check_statements, check_refs, check_values, check_tolerance, check_cost, check_sites, node definitions, identifiers, source fidelity; a check that did not run is not a pass |
| render | `warp_validate.py` | WARP's own render_statements readback per statement; fit metrics by predicate group |
| assemble | `warp_assemble.py` | one StatementSet per paper with versioned tool identities; WARP's derive_strategies, derive_projects and derive_propositions; links resolved to derived propositions |
| export | `warp_export.py` | `<paper>.warp.statements.yaml` (accepted, valid annotations only, validated as written) and `<paper>.warp.review.yaml` (`interstitial-warp-review/2`, everything that explains it, each sentence's judgement included) |
| corpus | `corpus_text.py`, `corpus.py`, `corpus_export.py` | the parallel corpus, built as a by-product of every step above: the canonical text and its structure with exact offsets, the run's model and exact prompt, each sentence's source passages and revision history, the paragraphs that produced nothing, exported as JSONL with a manifest ([CORPUS.md](CORPUS.md)) |
| align | `corpus_align.py`, `corpus_align_prompts.md#align` | semantic alignments per sentence: each role's source characters and sentence characters with computed offsets, the transformation operations the model proposes, and the deterministic checks that keep explication apart from inference ([ALIGNMENT.md](ALIGNMENT.md)) |
| parse | `corpus_parse.py`, `corpus_patterns.py` | conventional dependency analysis of the passages and the sentences, cached by content hash and parser version, joined onto the semantic roles, and abstracted into six pattern levels whose shared identifiers are the recurring structures a deterministic extractor could be written against ([PARSING.md](PARSING.md)) |
| cnl | `corpus_cnl.py`, `corpus_cnl_grammar.lark`, `corpus_cnl_adapters.py` | the controlled language: a Lark grammar over semantic roles, a versioned predicate registry, a typed semantic record, a canonical serializer, and an adapter into WARP that reports every distinction the target schema cannot hold ([CNL.md](CNL.md)) |
| rules | `corpus_rules.py`, `corpus_rules_induce.py`, `corpus_rules_eval.py` | the experimental symbolic extraction subsystem: a declarative rule language a person can read and edit, an executor that abstains rather than guesses, template induction from validated alignments, and a hybrid pipeline whose four modes keep the rule pathway and the model pathway apart. Nothing here imports a model ([RULES.md](RULES.md)) |

Review semantics: **verifying** a sentence says its wording is right;
**accepting** an annotation says its structure says what the source says.
Only accepted, current and valid annotations reach the StatementSet; an edit,
a sentence change, a model change or a new WARP release voids acceptance or
makes the annotation stale (the server decides; the reasons are shown).

**Saved CAMO work** is no longer read: archive it before upgrading
(`docs/upgrade-to-warp.md`).

**Parallel corpus**: every annotation is also a reusable extraction example —
the source passage with exact character offsets into a hashed canonical text,
the interstitial sentence, the structured representation, the full revision
history, and the paragraphs that produced nothing. It is built from the work
the reviewer is already doing and exports as JSONL with a manifest, usable
without this application ([CORPUS.md](CORPUS.md)):

```powershell
python manage.py interstitial warp_cli corpus web_data/* --out corpus_2026_11
```

**Semantic alignments**: each sentence is also aligned to its source role by
role — which exact characters became which, and what was done to them (COPY,
RESOLVE_COREFERENCE, EXPLICITATE, INFER and ten others), with deterministic
checks that refuse to let a dropped hedge, an added certainty, a reversed
negation or causal wording over an association pass as faithful copying.
Proposed in the same job as the sentences, inspectable as highlights, and
exported with the corpus ([ALIGNMENT.md](ALIGNMENT.md)):

```powershell
python manage.py interstitial warp_cli align papers/<id> --model spark-gemma
```

**A second model as judge**: every extracted sentence is read back against the
passage it was written from, and every fitted annotation against the sentence a
person approved, by a model you choose separately from the one that did the
work. Eight criteria per stage — for a sentence: supported, atomic, standalone,
complete, hedging, attribution, group match, quotation verbatim; for a fit: says
the same, no overclaim, negation and direction, placement, grounding fits,
residue honest, readback, invented nothing. Each criterion comes back met, unmet
or unclear, each concern carries a severity and a verbatim quotation, and a
sentence may come back with a reworded version offered as a suggestion.

```powershell
python manage.py interstitial warp_cli judge papers/<id> --judge-model claude-sonnet
```

Four things make it a check rather than a second opinion dressed as a result:

- **A verdict decides nothing.** No sentence, review decision, acceptance,
  fragment or rewording is written by a judgement — `warp_judge.py` imports
  neither the pipeline nor the web app. The judge's suggested sentence is stored
  as a suggestion; applying it is an edit a person makes.
- **The code computes its own verdict** from the severities the judge gave
  (blocking → reject, concern or an unmet criterion → revise, otherwise accept)
  and keeps the judge's own label beside it as `model_verdict`. A judge that
  lists a blocking concern and then labels the item "accept" has said two
  things, and `checks.verdict_disagreement` keeps both rather than picking one.
- **Every quotation a concern gives as evidence is looked for** in the texts the
  judge was actually shown, and recorded as `found: false` when it is not there
  — the cheapest available signal that a concern was invented. A suggested
  rewording meets the extraction's own hedging and certainty checks, so one that
  drops a hedge or adds a certainty word says so.
- **Self-judging is recorded, never refused.** When the judge names the same
  model at the same endpoint as the model whose work it is reading, the judge is
  told so in its prompt, and the judgement and the run are marked
  `self_judged`; a self-assessment is weaker evidence than an independent one,
  and the tool's job is to say which one you have.

A judgement is keyed to what it judged: a sentence's by the wording and
revision, so editing the sentence makes it stale; a fit's by the fragment hash,
so a reviewer's correction leaves it in place and no longer applying. The judge
model is deliberately not an input an annotation's freshness depends on —
swapping judges makes a second opinion worth asking for, not the first one out
of date.

Judging runs in the extract and annotate jobs whenever `defaults.judge` in
`web_models.yaml` names a model (set it to `none`, or pick **No judge** in the
interface, to turn it off), and `warp_cli.py judge` or the **Judge again**
button re-runs it over work that already exists. It is always last in its job
and always reported rather than raised: the sentences and the fits are already
paid for, so a judge that fails costs its own calls and nothing else.

**Linguistic analysis and pattern abstraction**: a conventional dependency
parser (spaCy) reads the article's passages and the generated sentences and
records every token's lemma, tag, dependency, head and morphology, and every
sentence's tree, voice, arguments, negation, modals, coordination, conditionals
and comparatives. Each finding is then represented at six levels of
abstraction, so "The grazing treatment increased plant diversity." and "The
fire treatment reduced shrub cover." come out as one shared structure with
their lexical and semantic distinctions intact. No model, no network, and
independently runnable ([PARSING.md](PARSING.md)):

```powershell
python manage.py interstitial warp_cli parse web_data
```

```powershell
python manage.py interstitial warp_cli patterns web_data --level dependency
```

**Pattern discovery and the saturation question**: whether the number of
genuinely new extraction patterns falls off as the corpus grows is a hypothesis
this tool can now test rather than assume. Findings are grouped at nine
abstraction levels at once, a new wording over a known structure is counted as a
lexical variation rather than a discovery, and the discovery and rarefaction
curves are seeded and reproducible ([DISCOVERY.md](DISCOVERY.md)):

```powershell
python manage.py interstitial warp_cli discover web_data --out discovery
```

**Controlled natural language**: an optional third representation of each
finding, in a closed grammar
(`[SOURCE] MODALITY NOT? PREDICATE [TARGET] CONTEXT* .`) with a versioned
predicate registry that keeps an influence apart from an association, a
prevention from a decrease, and a measured null from a denied claim. A model
writes the first draft; parsing it with Lark, validating it, serializing it and
converting it into CAMO or WARP are all deterministic, and a sentence that does
not conform is refused rather than guessed at ([CNL.md](CNL.md)):

```powershell
python manage.py interstitial warp_cli cnl "[fencing] MAY PREVENTS [browsing of culms] ."
```

**Executable extraction rules**: the long-term objective of this tool is to
replace model-based extraction with deterministic methods wherever that can be
done without losing the claim. A rule is a declarative document, not generated
code; its output is a controlled sentence the grammar has to accept; a rule that
does not apply abstains and says which condition failed; two rules that
disagree produce nothing. Rules are proposed by template induction from
validated alignments and promoted only by an explicit decision
([RULES.md](RULES.md)):

```powershell
python manage.py interstitial warp_cli induce web_data --out proposals.json
```

```powershell
python manage.py interstitial warp_cli apply-rules web_data --library rules.yaml
```

Measuring them is `warp_cli.py evaluate`: partitions by document with a
leakage check, precision and recall under two defined criteria, the component
accuracies (predicate, direction, modality, negation, contexts) on their own, a
breakdown by pattern family and journal, the specificity over paragraphs a
person confirmed are empty, a regression check a build can fail on, and the
same measurement repeated at several corpus sizes and library versions:

```powershell
python manage.py interstitial warp_cli evaluate web_data --library rule_library.yaml --out evaluation/
```

`rule_library.yaml` is the committed starter library: four hand-written rules
covering the active, negated, passive-with-an-agent and passive-association
structures. All four are `experimental`, so nothing runs them without
`--statuses experimental` — promotion needs an evaluation on a corpus of
distinct documents. Each one records what it is known to get wrong, and
`rule_library_baseline.json` guards the library against getting worse
(`test_rule_library.py`).

The honest state of it: two hand-written rules extract 1 of 139 real
interstitial sentences, and no rule in the repository has an evaluation worth
quoting - the corpus to hand is one paper converted twice with unreviewed
controlled sentences, which the framework reports rather than papers over. The
subsystem is a way to measure how far deterministic extraction gets, not a
claim that it gets far.

Papers saved before the corpus existed are backfilled from what was really
recorded, with every missing piece of provenance named rather than invented:

```powershell
python manage.py interstitial migrate_corpus preview web_data
```

**Vocabulary**: `python manage.py interstitial warp_vocab collect ...` gathers draft local
terms and gaps from annotations for review; nothing is published
([VOCAB_HELPER.md](VOCAB_HELPER.md#warp-proposals)). **Evaluation**:
[EVALUATION.md](EVALUATION.md) (prepared, waiting for a model and budget).

Every step's contract, decisions and test results are in
[docs/history/warp_migration_progress.md](docs/history/warp_migration_progress.md).

Limitations:

- The WARP release's generated OWL schema fails the OWL 2 DL profile (WARP
  TODOS.md 8.3), so the tool offers no OWL export; RDF export is optional
  Step 14, not done.
- WARP's checks take about 4 s per annotation (seven check scripts, three
  derive scripts and the renderer, in a persistent worker).
- No node template variable in this release accepts a local `term:` class,
  so a concept no ontology has stays unresolved (with a draft proposal only
  where the target allows one).
- The fit prompt does not yet state every WARP group rule (a cost total's
  `includes_categories` and `price_year`, a tolerance object's node kind);
  WARP's checks report a fit that misses them as invalid.
- The judge (`warp_judge.py`) has not been run against a real model either.
  Its mechanics are tested offline (`test_warp_judge.py`, 65 tests) and the
  fixture verdicts are fixtures. Nothing is known about how well any model
  judges this work, and a mock judgement is never a result.
- Mocked runs test mechanics only; the real-model evaluation has not run.

The CAMO modes, schema-test mode and their tools were removed when Loom became WARP-only; their documentation is kept in [history/camo-modes.md](history/camo-modes.md).
