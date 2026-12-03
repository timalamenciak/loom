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
python manage.py interstitial warp_snapshot acquire
```

```powershell
python manage.py interstitial warp_snapshot verify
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
| cnl | `corpus_cnl.py`, `corpus_cnl_grammar.lark`, `corpus_cnl_adapters.py` | the controlled language: a Lark grammar over semantic roles, a versioned predicate registry, a typed semantic record, a canonical serializer, and adapters into CAMO and WARP that report every distinction the target schema cannot hold ([CNL.md](CNL.md)) |
| rules | `corpus_rules.py`, `corpus_rules_induce.py`, `corpus_rules_eval.py` | the experimental symbolic extraction subsystem: a declarative rule language a person can read and edit, an executor that abstains rather than guesses, template induction from validated alignments, and a hybrid pipeline whose four modes keep the rule pathway and the model pathway apart. Nothing here imports a model ([RULES.md](RULES.md)) |

Review semantics: **verifying** a sentence says its wording is right;
**accepting** an annotation says its structure says what the source says.
Only accepted, current and valid annotations reach the StatementSet; an edit,
a sentence change, a model change or a new WARP release voids acceptance or
makes the annotation stale (the server decides; the reasons are shown).

**Saved CAMO work** stays readable. To convert it, preview first, then write
to a separate folder (originals are never changed); see `migrate_camo.py`:

```powershell
python manage.py interstitial migrate_camo preview web_data/<paper id>
```

```powershell
python manage.py interstitial migrate_camo apply web_data/<paper id> --out migrated_warp
```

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

**Vocabulary**: `python manage.py interstitial vocab_helper warp collect ...` gathers draft local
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

The CAMO modes below remain available for existing work and for comparison.
Papers saved before the migration stay readable and keep their CAMO records.

## CAMO modes (legacy)

**Local web interface:** [WEB_INTERFACE.md](WEB_INTERFACE.md) explains the PDF
upload, editable sentence review, CAMO annotation, and YAML download workflow.
Run `pip install -e ".[web]"`, then `interstitial-web` (or `python web_app.py`)
and open http://127.0.0.1:5000. Model dropdowns are configured in
`web_models.yaml`; CAMO and EcoSKOS are fetched from the latest repository revision.

**EcoSKOS vocabulary helper:** [VOCAB_HELPER.md](VOCAB_HELPER.md) documents
`vocab_helper.py`: process PDF folders or saved findings, check existing EcoSKOS
and external terminology, propose synonyms or new terms, and apply reviewed
updates to the canonical TSV with regenerated SKOS and HTML.

For **low-cost SKOS growth only**, run the batched mode instead of schema-test:

```powershell
python manage.py interstitial vocab_helper run gemma_goldset --terms-only -o skos_terms --base-url http://spark-1267:11434/v1 --backend ollama --model gemma4:31b
```

Replace `gemma_goldset` with a PDF folder to extract new articles. Saved findings
avoid extraction calls. This mode batches sentence-to-term extraction and
reconciliation, checks existing SKOS labels/synonyms and definitions, and writes
review candidates. See [the terms-only workflow](VOCAB_HELPER.md#low-cost-article-to-skos-mode)
for costs, duplicate checks and the preview/apply commands that merge into the
canonical TSV and regenerate SKOS.

To include this in the full schema-test pipeline on Spark's Gemma model:

```powershell
python manage.py interstitial schema_test run gemma_goldset --papers "../gold_set/pdf/*.pdf" --batch-size 3 --base-url "http://spark-1267:11434/v1" --backend ollama --model "gemma4:31b" --structured-output --schema "C:\Users\Tim Alamenciak\Documents\RacoonLab\repos\causalmosaic\causalmosaic.yaml" --prompts schema_test_mode_prompts.md --retry-errors --concurrency 1 --with-vocab
```

This runs extraction, fitting, residue labelling, round trip, vocabulary
reconciliation, then reporting. `--with-vocab` writes
`gemma_goldset/vocab/review.tsv`; it does not publish terms or alter the fitted
records. The vocabulary stage uses the same model, endpoint and usage tracking;
`--model-vocab` can override its model. Its output ceiling defaults to 16,000
tokens (`--vocab-max-tokens`); a global `--max-tokens` overrides that too.
Vocabulary processing includes all eligible findings in the selected papers;
the existing `--limit` flag still limits fitting only.

`--backend ollama` uses a placeholder API key and the endpoint's
`reasoning_effort` control, with thinking disabled unless `--thinking` is set.
No BRINE or Anthropic key is needed. Use a new run directory when changing
models. `--concurrency 1` keeps the local model's fitting/round-trip requests
serial. Existing non-Ollama commands retain their original transport behavior.

To resume only vocabulary reconciliation after the earlier stages have run:

```powershell
python manage.py interstitial schema_test vocab gemma_goldset --base-url "http://spark-1267:11434/v1" --backend ollama --model "gemma4:31b" --structured-output
```

The vocabulary checkout defaults to the directory of the run's schema. Use
`--vocab-repo` for another checkout containing the same schema and the EcoSKOS
builder/TSV. The stage verifies this before model calls. Completed vocabulary
model calls are cached, and unchanged proposals retain edits to the review
worksheet. Stage status lives in the pipeline's `run.json`, under `vocabulary`.
`--dry-run` and `--mock` skip vocabulary model calls and ontology lookups and
record the skip explicitly. To publish reviewed changes, use the helper's
separate `apply` command as documented in [VOCAB_HELPER.md](VOCAB_HELPER.md).

Annotation, schema evaluation and vocabulary curation share the same machinery.

**Annotation mode** (`extract_findings.py`) extracts findings from one ecological
research article (PDF) into structured, stand-alone claims for a trained
annotator to review.

```
PDF --docling--> sectioned markdown --Claude--> claims --validation--> JSON + CSV
```

**Schema-test mode** (`schema_test.py`) runs a corpus through four stages to
measure whether CAMO - or any schema - can hold what the papers actually say.
It is documented in [Schema-test mode](#schema-test-mode) below.

```
PDFs --> findings --> CAMO records + fit grade + residue --> gap types --> report
```

## Install

Python 3.12 or newer, from this folder:

```powershell
pip install -e ".[web]"
```

The install is editable because the modules sit at the top level of this folder
and find their prompts, grammar and templates beside themselves; see the comment
at the top of `pyproject.toml`.

| What you want to do | Install |
|---|---|
| The pipeline, mock runs, fitting text that is already extracted | `pip install -e .` |
| Start from PDFs | `pip install -e ".[pdf]"` |
| The annotation server ([WEB_INTERFACE.md](WEB_INTERFACE.md)) | `pip install -e ".[web]"` |
| Validate as a CausalGraph, or build the vocabulary ([VOCAB_HELPER.md](VOCAB_HELPER.md)) | `pip install -e ".[camo]"` |
| The linguistic layer and the controlled language ([PARSING.md](PARSING.md), [CNL.md](CNL.md)) | `pip install -e ".[parse]"` |
| An OpenAI-compatible endpoint instead of the Anthropic API (`--base-url`) | `pip install -e ".[openai]"` |
| Everything, and the test and lint tools | `pip install -e ".[all,dev]"` |

Most of the optional parts -- docling, PyMuPDF, spaCy, Lark, the OpenAI SDK --
are imported inside the functions that use them and report themselves
unavailable with the command that fixes it, so a narrower install fails on the
stage that needs the missing piece rather than on startup. The server is the
exception: Flask is imported at the top of `web_app.py`, so the server needs
`[web]` to start at all.

Three commands go on `PATH`: `interstitial-warp` (the pipeline, `warp_cli.py`),
`interstitial-web` (the server) and `interstitial-snapshot` (the WARP
dependency, which a new machine runs `acquire` on first).

The linguistic layer also needs a spaCy model, which pip does not carry:

```powershell
python -m spacy download en_core_web_sm
```

Set your API key (PowerShell):

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```

> This environment runs `anthropic` 2.3.0, so `--effort` takes effect. (`pip list`
> reports 0.46.0 from a stale dist-info; `python -c "import anthropic;
> print(anthropic.__version__)"` gives the real one.) On an SDK without
> `output_config` the script detects it and runs without effort control rather
> than failing.

### Paths, and how to move them

Four locations are resolved when they are used, not at import, and each is
overridable from the environment, so a second workstation needs no edit to a
tracked file:

| Variable | What it names | Default |
|---|---|---|
| `WARP_CHECKOUT` | the WARP checkout `warp_snapshot.py acquire` reads Git objects from | the paths under `acquisition.checkout` in `warp_dependency.yaml`, first that exists |
| `CAMO_REPO` | the CAMO checkout the vocabulary stages read (`vocab_helper.py run --repo` overrides it) | `~/Documents/RacoonLab/repos/causalmosaic` |
| `INTERSTITIAL_DATA_DIR` | the papers saved through the web interface (`web_app.py --data-dir` overrides it) | `web_data/`, beside the code |
| `INTERSTITIAL_CACHE_DIR` | the CAMO clone and the HTTP caches | `.web_cache/`, beside the code |

`WARP_CHECKOUT` is tried before the configured paths, and a value naming
nothing falls through to them rather than failing -- the configured path may
still be there. Where no checkout is found and no verified snapshot can be
reused, `acquire` reports every path it tried, with where each came from, and
the `git clone` command that makes one.

Nothing here affects loading a snapshot that already exists: that needs no
checkout and no network, as before.

## Run

```bash
python manage.py interstitial extract_findings paper.pdf
```

```bash
python manage.py interstitial extract_findings paper.pdf -o out/ --effort max
```

Convert and inspect the sections without spending anything on the API:

```bash
python manage.py interstitial extract_findings paper.pdf --dry-run
```

### Options

| Flag | Meaning |
|---|---|
| `-o, --outdir` | Where outputs go (default: next to the PDF) |
| `--model` | Default `claude-opus-5-5` |
| `--effort` | `low`/`medium`/`high`/`xhigh`/`max` (default `high`) |
| `--max-tokens` | Default 64000; raise if a run reports truncation |
| `--schema` | CAMO LinkML schema (default `../gold_set/causalmosaic_0.9.0.yaml`) |
| `--prompt` | Prompt template (default `prompt_template.txt`) |
| `--dry-run` | Convert the PDF and list sections; no API call |
| `--revalidate` | Re-run validation over an existing `claims.json` and rewrite the outputs; no API call. Use after a schema bump or a check change. |
| `--refresh-conversion` | Re-run docling even if a cached `.md` exists |
| `--heading-levels` | Where section nesting comes from: `flat` (default), `docling`, `font`, `docling+font`. See [Heading levels](#heading-levels) |
| `--keep-references` | Also send the reference list (dropped by default) |
| `--drop-failed` | Omit claims with validation errors instead of flagging them |

## Outputs

For `paper.pdf` you get three files:

- **`paper.docling.md`** — the converted article, cached. Delete it or pass
  `--refresh-conversion` to re-convert. This is also the text every source span
  is checked against, so keep it with the results. Under a `--heading-levels`
  mode other than `flat` the name carries the mode (`paper.docling.font.md`),
  so modes never overwrite each other and `flat` keeps the path it always had.
- **`paper.claims.json`** — `metadata` (model, token usage, sections sent),
  `summary` (counts), `claims` (each with a nested `validation` block), and
  `rejected` (claims that failed the schema, with the raw JSON for debugging).
- **`paper.claims.csv`** — one row per claim, flattened for a spreadsheet.
  Nested fields become `outcome_*` / `stat_*` columns; `moderators` is
  `|`-joined; `intervention_components` stays JSON in its cell. Written as
  UTF-8 with BOM so Excel reads accented species names correctly.

Sort the CSV on `validation_status` (`fail` / `review` / `pass`) to triage.

## Validation

Three layers run between the model and the outputs.

**1. Schema (pydantic).** Every claim is validated on its own, so one malformed
claim lands in `rejected` instead of failing the run. `direction` is a closed
enum here; `scope` is checked against the schema's `ScopeEnum` in layer 2
instead, so an off-vocabulary scope is flagged on the claim rather than sinking
it. Statistics are kept as reported — never coerced to numbers (rule 8).

**2. Errors — the claim contradicts the source or the vocabularies:**

| Check | Rule |
|---|---|
| `source_span_not_in_article` | 10 — the quoted span is matched against the converted text, verbatim first, then fuzzily per sentence. This is the main guard against fabricated quotations. |
| `certainty_word_not_in_source` | 4 — "probably", "likely" etc. in the rendered sentence but not in the span |
| `predicate_not_in_CausalPredicateEnum` | outside the schema's 11 predicates |
| `study_design_not_in_EvidenceTypeEnum` | outside the schema's 15 evidence types |
| `scope_not_in_ScopeEnum` | outside the schema's 5 scope values |
| `ecosystem_context_not_in_EcosystemFunctionalGroupEnum` | 5 — outside the 110 IUCN functional groups |
| `ecosystem_context_is_label_not_key` | a label was written where the enum key belongs; names the right key |
| `section_not_in_DocumentSectionEnum` | outside the schema's 8 section keys |
| `null_result_must_set_negated_true` | CAMO invariant: `negated == (causal_language == no_relationship)` |
| `negated_true_requires_direction_no_effect` | the same invariant, other way round |
| `sentence_empty`, `subject_empty`, … | required field blank |

**3. Warnings — heuristics for the annotator, not grounds for rejection:**

`source_span_inexact` (fuzzy match, with the ratio) · `possible_multiple_findings`
(rule 1, two or more direction verbs) · `sentence_not_standalone` (rule 2, names
the dangling reference found) · `expected_past_tense_for_study_finding` /
`expected_present_tense_for_general_claim` (rule 3) ·
`no_effect_but_sentence_states_a_direction` (rule 9) ·
`non_causal_predicate_with_directional_claim` (CausalEdge rule 1: `associated_with`,
`correlated_with` and `precedes` may only carry associational or no_relationship
strength) · `section_is_not_a_findings_section` (not results/discussion/conclusion) ·
`section_not_present_in_this_article` · `near_duplicate_of_claim_NNN` ·
`study_design_missing` · `scope_not_offered_by_prompt` (`unclear` — valid in
`ScopeEnum`, but not one of the four the prompt asks for) · `unexpected_fields`

The tense, standalone and one-finding checks are regex heuristics — treat them
as prompts to look, not verdicts. The span check is the one that is reliable.

By default nothing is thrown away: failing claims stay in the outputs with their
flags, because the annotator may still want them. `--drop-failed` changes that.

## Configuration

**`prompt_template.txt`** is the extraction prompt, verbatim, with three
placeholders — `{ECOSYSTEM_VOCAB}`, `{CAMO_PREDICATE}`, `{EVIDENCE_TYPE_ENUM}`.
Because the ecosystem list runs to 110 values, the placeholders become pointers
and the enumerations are appended as a `VOCABULARIES` block. Also appended: an
output envelope asking for `{"claims": [...]}` rather than a bare array so the
response can be schema-validated, and the enum-key / `negated` rules. Edit the
file to change the prompt; no code change needed.

### Vocabularies come from the CAMO schema

Nothing is hardcoded. `--schema` is read at run time and these enums drive
both the prompt and the validator:

| Field | CAMO enum | Values |
|---|---|---|
| `predicate` | `CausalPredicateEnum` | 11 |
| `study_design` | `EvidenceTypeEnum` | 15 |
| `ecosystem_context` | `EcosystemFunctionalGroupEnum` | 110 (IUCN GET) |
| `source_span.section` | `DocumentSectionEnum` | 8 |
| `scope` | `ScopeEnum` | 5 (validator only — the prompt offers 4) |
| — | `ClaimStrengthEnum`, `ComparatorTypeEnum` | carried for reference |

A schema bump needs no edit here, as long as the enum names hold. The script
exits with a clear message if one is missing.

Two schema details are handled deliberately:

- **Keys, not labels.** The model is told to emit `temperate_subhumid_grasslands`,
  never `T4.5 Temperate subhumid grasslands`. If it writes a label anyway the
  validator recognises it — with or without the IUCN code prefix — and reports
  the key that should have been used. This is the same bug the 0.8.0 upgrade
  brief flagged in loom's enum widget.
- **The null-result invariant.** CAMO requires
  `negated == (causal_language == no_relationship)`, with the object node keeping
  a real qualifier rather than `unchanged`. In this format that projects onto
  `direction == "no_effect"` ⟺ `negated == true`, enforced as an error in both
  directions.

### Where this format and CAMO 0.9.0 still differ

The prompt is an interstitial layer, not a CAMO serializer, and three fields do
not line up with `CausalEdge`. Worth knowing before anyone wires the output into
loom:

- **`causal_language`.** Here it is the authors' verbatim hedge ("suggest",
  "may"), per rule 4. In CAMO `causal_language` is `ClaimStrengthEnum`
  (`no_relationship` / `associational` / `uncertain_causal` / `direct_causal`) —
  the slot `claim_strength` was renamed to, and it is required. The free text
  here is the evidence for that judgement, not the judgement.
- **`direction`.** Here a four-value field. In CAMO the edge carries a
  `DirectionAnnotation` and the increase/decrease sits on the object node as a
  `StateOrChangeQualifierEnum`.
- **`comparator`.** Free text here; in CAMO a list of `ComparatorAnnotation`
  typed by `ComparatorTypeEnum`.

`scope` now lines up: 0.9.0 replaced `token_or_type` with
`CausalEdge.scope: ScopeEnum`, whose values are this format's four plus
`unclear`, and the validator checks it against that enum. The prompt still
offers only the four, because an annotator should commit to one; a claim that
comes back `unclear` is kept and flagged rather than rejected.

So a claim that passes validation here is ready for an annotator, not ready to
export as a `CausalEdge`.

## Notes on how it works

- The whole article is sent in one request, with
  `[SECTION: <DocumentSectionEnum key> | heading: <printed heading>]` markers from
  the markdown headings, so the model can cite a section and can read context
  (location, design, ecosystem) out of the methods while only extracting
  findings from results, discussion and conclusion. The heading is mapped onto a
  `DocumentSectionEnum` key so the model cites the key, not the printed wording.
  Reference lists are dropped by default:
  they are large and invite extracting claims attributed to other studies.
- The system prompt is cached (`cache_control: ephemeral`), so repeated runs over
  a batch of papers re-read the prompt cheaply. `cache_read_input_tokens` in the
  JSON metadata tells you whether that is working.
- The request is streamed, which is what lets `--max-tokens` be 64000 without
  hitting an HTTP timeout.
- If the response is not parseable JSON, the script shows the model the error and
  asks once for a repair before giving up.
- A truncated response (`stop_reason: max_tokens`) prints a warning and is
  recorded in the JSON metadata — re-run with a larger `--max-tokens`.

---

# Schema-test mode

`schema_test.py` answers a different question from the rest of this tool. Not
"what does this paper say" but "can the schema hold it". It runs a corpus
through the four stages in `schema_test_mode_prompts.md` and writes a report
with fit rates, a gap list, saturation and a round-trip comparison.

```
stage 1  paper      -> findings            schema-agnostic; CAMO is never mentioned
stage 2  finding    -> CAMO record, fit grade, residue
stage 3  residue    -> gap types           one call per batch; a person approves
stage 4  record     -> Rosetta sentence    graded against the original
```

Stage 1 deliberately does not know about CAMO. If it were asked for dose, scope
or comparator, the test would only ever find what CAMO already expects.

## Run it

```bash
python manage.py interstitial schema_test run test-run --papers ../gold_set/pdf/Murphy2005.pdf
```

Every stage, in order, resuming whatever is already done. The run directory
comes first: `--papers` takes a list, so anything after it is read as another
paper. (`run_dir` in the usage line is the placeholder for that directory, not a
word to type. Put it in the wrong place and the error says so, with the command
you meant.)

Stage 1 converts each PDF with docling, which is the slowest step of a run and
is cached per run at `<run>/papers/<paper_id>.docling.md`. `--heading-levels`
applies here too, and each mode caches to its own file, so only `flat` uses that
name. If the annotation mode has already converted the same papers, copy its
`.docling.md` files in and stage 1 will use them:

```bash
mkdir -p murphy2005/papers && cp out/Murphy2005.docling.md murphy2005/papers/
```

For a corpus, give it a manifest so the fit rates can be broken down by study
design:

```bash
python manage.py interstitial schema_test run test-run --papers papers.csv --batch-size 10
```

`papers.csv` needs a `pdf` column; `paper_id`, `citation`, `study_design` and
`batch` are optional.

```csv
pdf,paper_id,citation,study_design
../gold_set/pdf/Murphy2005.pdf,Murphy2005,"Murphy & Deitz 2005",quasi_experiment
```

One stage at a time, to watch the cost:

```bash
python manage.py interstitial schema_test extract test-run
```

```bash
python manage.py interstitial schema_test fit test-run --limit 5
```

```bash
python manage.py interstitial schema_test report test-run
```

See the prompts that would be sent, without spending anything:

```bash
python manage.py interstitial schema_test fit test-run --dry-run --force
```

### Options

Every stage command takes the same flags.

| Flag | Meaning |
|---|---|
| `--papers` | PDFs, a glob, or a `.csv`/`.json` manifest. Only `run` adds papers |
| `--schema` | the schema under test (default `../gold_set/causalmosaic_0.9.0.yaml`) |
| `--prompts` | the stage prompts (default `schema_test_mode_prompts.md`) |
| `--batch-size` | papers per batch, for stage 3 and saturation (default 10) |
| `--paper ID...` | limit this command to some papers |
| `--limit N` | fit only the first N findings per paper, for a pilot |
| `--concurrency` | parallel requests inside a stage (default 4) |
| `--force` | redo work that already has an output file |
| `--revalidate` | re-run the stage 1 checks over findings already extracted; no API call |
| `--sections` | which sections' findings get fitted (default results,discussion,conclusion; `all` for every section) |
| `--keep-unverified-spans` | fit findings whose quoted span is not in the article |
| `--drop-duplicates` | also hold back findings that nearly repeat an earlier one |
| `--duplicate-threshold` | similarity at which two findings are near-duplicates (default 0.90) |
| `--retry-errors` | re-run only the stage 2 fits whose call failed |
| `--fit-missing` | fit findings that came into scope later, keeping the fits already paid for |
| `--model` | model for stages with no override (default `claude-opus-5-5`) |
| `--model-extract`, `--model-fit`, `--model-label`, `--model-roundtrip` | per-stage model; label and roundtrip default to `claude-sonnet-5-5` |
| `--effort`, `--max-tokens` | as in the annotation mode |
| `--label-chunk-size` | residue items per stage 3 call (default 50) |
| `--digest-in-user` | send the CAMO digest in the user turn instead of the cached system prompt |
| `--temperature` | default 0, dropped when the SDK has no such parameter |
| `--no-linkml` | skip the `CausalGraph` validation check |
| `--structured-output` | let the API enforce each stage's output schema (see below) |
| `--dry-run` | assemble and print the prompts; no API call |
| `--mock` | run the whole pipeline against canned answers; no API call |
| `--seed` | seed for the 10% agreement sample (default 20261101) |

`--mock` exists to test the plumbing offline. The answers are mechanical, built
from whatever text is in the prompt. A mock run tells you the code works; it
tells you nothing about CAMO.

## What a run directory holds

```
test-run/
  run.json                   config, the paper list with batches, token usage
  camo_digest.txt            exactly what the fit stage saw of the schema
  gap_types.json             the gap list, with status and full change history
  residue.json               every residue item, its gap type and relabel history
  papers/<id>.docling.md     the converted article (cached, as in the other mode)
  papers/<id>.findings.json  stage 1
  papers/<id>.fits.json      stage 2, with the code checks
  papers/<id>.roundtrip.json stage 4
  batches/batch-001.json             stage 3 output for batch 1
  batches/batch-001.decisions.json   the person's worksheet
  report.md, report.json     the report
  findings.csv fits.csv lossiness.csv gap_loss.csv residue.csv gaps.csv
  freetext_audit.csv roundtrip.csv roundtrip_differences.csv agreement.csv
```

Each stage writes per-paper files, so an interrupted run resumes and a single
paper can be redone with `--paper <id> --force`.

A call that fails does not take the paper down with it. The finding is recorded
with `fit: error` and the message, the other findings keep their results, and the
report gives failures their own column rather than quietly shrinking the
denominator. Pay for the failures again, and nothing else, with:

```bash
python manage.py interstitial schema_test fit test-run --retry-errors
```

Re-fitting replaces that paper's residue items, but an item that comes back
identical keeps the gap type it was given, so a re-fit does not throw away
labelling that has already been approved.

## What gets fitted, and why the count is high

Stage 1 is meant to over-collect: it asks for every finding, plus mechanisms,
predictions and null results. Under prompt version `schema-test/1` it also split
one statement reporting several outcomes into one finding per outcome, and on a
single paper that produced 57 findings where a CAMO annotator had recorded 11.

Two things changed in response. `schema-test/2` follows the paper's own
grouping instead of splitting (see the version note in the prompts file), and
three guardrails decide what is worth paying to fit. None of the guardrails
narrows what the model looks for, and nothing is deleted.

| Guardrail | On the test paper | Why |
|---|---|---|
| sections in scope | -7 | The abstract restates the results, so its findings are the same claims counted twice |
| span must be in the article | -6 | A quote that cannot be checked is not a second measurement |
| near-duplicates | 4 flagged, kept | Similarity cannot tell a split-out sibling from a distinct finding |

On the `schema-test/1` extraction that leaves 44 fitted, of which **23 are of a
kind that could become a `CausalEdge`** (causal, associational, null_result). 23
is the number to compare with an 11-claim CAMO annotation; the other 21 are the
mechanisms, predictions and asides stage 1 is asked for on purpose. The report
says all of this, so the headline count is interpretable instead of alarming.
Re-extracting under `schema-test/2` should bring the raw count down further,
since the outcome-splitting is what produced the five-sibling families.

Changing a guardrail costs nothing: `extract --revalidate` re-runs the checks
over findings already on disk.

```bash
python manage.py interstitial schema_test extract murphy2005 --revalidate --drop-duplicates
```

### Why not just limit it to the results section

It is the obvious guardrail and it is the wrong one. On the test paper
`--sections results` keeps 31 findings - but it drops all 13 discussion findings,
including all 6 predictions, and the discussion is the only place general claims
in the authors' own voice appear, so it is where `scope` of prototypical or
universal comes from. Several seed gap types (prediction, parts of mechanism
detail, uncertainty about direction) would become unreachable by construction,
and the gap list would then show them with no items - which reads as "CAMO has
no gap here" when the truth is that nothing was ever looked at. In a saturation
study a false negative costs more than noise does.

It also would not have fixed the real inflation, which was inside the results
section: 37 of the 57 findings came from there, in families of five or six that
split one sentence listing several outcomes. The span check catches those -
three of the six unverifiable quotes are the same sentence quoted with a
fabricated ellipsis, which is the model trying to obey "one finding per
outcome" and "quote verbatim" at once. That instruction is what
`schema-test/2` removes.

If you still want results only, the flag is there, and the report records what
scope the numbers were computed under.

## What a run costs, and which knobs matter

Measured on the first three-paper run (Murphy2005, Brown2014, Cardinal2012),
everything on `claude-opus-5-5` at effort `high`:

| | calls | input | output |
|---|---|---|---|
| stage 1 extract | 3 | 45,443 | 33,618 |
| stage 2 fit | 95 | 671,402 | 301,656 |
| **total** | **98** | **716,845** | **335,274** |

At Opus list prices that is about **$12 for three papers**, and **70% of it is
output tokens**, not input. Stage 2 is 95 of the 98 calls, because it runs once
per finding. Stages 3 and 4 had not run yet when this was measured.

So, in order of effect:

1. **Per-stage models.** Stage 3 classifies residue into gap types and stage 4
   compares two sentences; both are mechanical, and both default to
   `claude-sonnet-5-5`. Stages 1 and 2 are the measurement - what the paper
   says, and whether CAMO can hold it - so they keep `--model`. Moving stage 2
   to Sonnet as well takes the three-paper run from about $12 to about $7.60,
   and it is a real trade: that stage is the judgement the study rests on. For a
   pilot it is defensible; for the corpus run it is worth deciding on purpose.

   ```bash
   python manage.py interstitial schema_test run threepapers_test --model-fit claude-sonnet-5-5
   ```

2. **Effort.** `--effort high` on 95 calls generates a lot of reasoning, and
   reasoning is output. `--effort medium` on stage 2 is the next lever after the
   model.

3. **The digest is cached.** The prompts file puts the 17,600-character CAMO
   digest in the user turn, once per finding, which was 62% of stage 2's input
   tokens at full price. The same text now goes in the system prompt, which
   carries `cache_control`, so after the first call it is read from cache. The
   model sees exactly the same content in the same request. `--digest-in-user`
   restores the literal placement from the prompts file if you want it.

4. **The report is free.** Every number in `report.md` is computed in code - no
   model, no tokens. Re-run `report` as often as you like, and re-run
   `extract --revalidate` to change the stage 1 guardrails without paying for
   extraction again.

5. **Pay only for what is missing.** After retuning the guardrails brings more
   findings into scope, `fit --fit-missing` fits those and keeps every fit
   already paid for; `--retry-errors` does the same for calls that failed.
   `--force` is the expensive option - it re-fits the whole paper.

   ```bash
   python manage.py interstitial schema_test fit threepapers_test --fit-missing
   ```

Token counts are written to `run.json` after **every** stage, including one that
fails, so a crashed run still records what it spent. They are cumulative over
every invocation in that run directory.

## Stage 3 is chunked

Stage 3 answers with one object per residue item, so its output grows with its
input. Three papers produced 498 residue items, one call was asked for 498
assignments, and the answer was cut off at 32,000 tokens - losing the call.

Chunks of `--label-chunk-size` items (default 50) now run **in sequence**, and
each chunk is shown the gap types the earlier chunks proposed. That matters:
labelling chunks independently would undo the consolidation the stage exists
for. New gap types, merges and splits are merged into one batch file and one
decisions worksheet, as before.

## Code checks

Every stage is followed by checks that need no model. A failure is a result, not
something to retry away: it means the schema confused the model, or the model
confused itself, and both are worth counting.

**After stage 1.** Each `source_span.text` is matched against the converted
article, verbatim then fuzzily per sentence - the same span check the annotation
mode uses, and the same guard against fabricated quotations. Findings whose span
is not found are flagged and held back from fitting, never dropped. Then the
guardrails above mark what is out of scope or a near-duplicate, each with its
reason, in `findings.csv`.

The section a finding belongs to is read from **where its quoted span sits**,
not from the section the model named: the position is a fact about the text,
the citation is a claim. When they differ the finding carries a
`section_from_span_is_X_not_Y` flag, and the resolved section is what the scope
guardrail uses. This matters more than it sounds. docling ranks no heading of a
PDF, so by default a results subsection like "Effects of Cover Materials and
Woody Debris on Soil Properties" has nothing marking it as part of the results -
and `material` used to match it as *methods*, which sent 34 of Brown2014's 57
findings out of scope and left 3 edge-like findings out of 22 fitted. A heading
that maps to nothing of its own now inherits the last one that did, front and
back matter excepted, and `extract --revalidate` recovered those findings
without re-extracting anything: 22 to fit became 46, and 3 edge-like became 25.

### Heading levels

`--heading-levels` decides whether that inheritance has to be guessed at all.

| Mode | Where levels come from |
| --- | --- |
| `flat` (default) | nothing; every heading stays level 1, and position decides |
| `docling` | docling's heading-hierarchy stage: PDF bookmarks, then outline numbering, then font style. Needs docling 2.151 or newer |
| `font` | the type size and face each heading is set in, read from the PDF with PyMuPDF |
| `docling+font` | docling's stage, then the font pass if it left everything on one level |

With real levels a subsection inherits from the nearest genuinely shallower
heading above it, instead of from the last one that happened to map. Levels can
skip - docling's stage puts Murphy 2005's methods at 3 and their subsections at
5 - so nesting is read from the ordering of depths, never the gap between them.
Depths that are all equal count as flat, so `flat` behaves exactly as it always
has, which is why it stays the default: changing it changes what the model is
sent, and a run is only comparable with runs made the same way.

**After stage 2.**

| Check | What it catches |
|---|---|
| `linkml_invalid` | the record, wrapped as a `CausalGraph`, fails validation |
| `full_fit_with_residue` | graded `full` but residue was listed |
| `lossy_fit_with_no_residue` | graded `lossy` with nothing in the residue |
| `no_fit_without_reason` | graded `none` without saying why |
| `fit_claimed_without_edges` | a fit was claimed but no edge was built |
| `residue_text_not_in_sentence` | the residue quotes something the sentence does not say |
| `record_uses_unknown_slot_or_value` | a slot or enum value that is not in the digest |

Validation runs through the `linkml.validator` Python API with
`JsonschemaValidationPlugin(closed=True)`, which reports what
`linkml-validate -s <schema> -C CausalGraph` reports but builds the validator
once instead of recompiling the schema for every record.

**After stage 4.** The Rosetta renderer flags what it could not render:
`unresolved_curie`, `missing_state_or_change_qualifier`,
`missing_rosetta_template`, `unresolved_node_reference`.

## The gap list is a person's to approve

Stage 3 proposes; it does not decide. After each batch it writes
`batches/batch-NNN.decisions.json` with every new gap type and every merge or
split proposal set to `"decision": "pending"`.

```bash
python manage.py interstitial schema_test gaps list test-run
```

Edit the decisions file - set each `decision` to `approve` or `reject`, and edit
`label_edit` or `definition_edit` if you want different wording - then:

```bash
python manage.py interstitial schema_test gaps apply test-run --batch 1
```

Approving relabels every earlier item that carried the old name. Rejecting a new
gap type, or approving a split, returns its items to unassigned so the next
`label` run can place them again. Approving a merge redirects the merged labels
to the target.

Every change is recorded in `gap_types.json` under `history`, and every item
keeps its own relabel history, so counts can be recomputed under any version of
the list. A decision sticks: if a later batch asks for a gap type you rejected,
merged away or split, the item is left unassigned and the run says so rather
than quietly reviving the name you retired.

## Quantifying lossiness

"Lossy" is not a useful verdict. A schema is information reduction by
definition, so stage 2's three-way grade saturates: on the first real paper 56
of 57 findings came back `lossy`, one came back `none`, and nothing was `full`.
The grade is kept, because a `none` is a finding CAMO cannot express at all and
that is worth counting, but the measurement is a set of quantities computed in
code from what stage 2 already stored. They cost nothing to recompute, so
`report` produces them for a run that was fitted before they existed.

| Measure | What it asks | On the test paper |
|---|---|---|
| **residue share** | what share of a finding's content words have no structured slot | median 67%, IQR 56-78% |
| **dropped share** | how much of that was dropped rather than parked in free text | median 6%, up to 56% |
| **structure ratio** | of the slots the record filled, how many are structured rather than prose | median 77% |
| **round-trip retention** | what share of the finding's words survive the Rosetta rendering | median 36% |

Read them together. The usual result - a high structure ratio *and* a high
residue share - says the schema fills its own slots cleanly but those slots do
not span what the sentence says. That is a different diagnosis from a schema
whose slots are mostly free text, and the two would be indistinguishable under a
single verdict. Retention is computed from the text alone, with no model
judgement in it, so it is a check on stage 4's grade rather than a restatement
of it.

### Which gaps cost the most

`gap_loss.csv` and the report rank gap types by **volume of words**, not by
number of items, so a gap that swallows a long qualifier outranks one that
swallows a single word. On the test paper: mechanism detail 91 words over 23
items, comparison between treatments 79 over 21, subgroup 58 over 28, and
statistical detail 39 words of which 12 items were dropped outright rather than
parked anywhere - the highest drop rate of any gap, which is a sharper finding
than its item count alone would suggest.

### What these numbers are not

- **A lower bound, not an exact loss.** Residue text is often the model's
  paraphrase rather than a quotation - 41% of items on the test paper are not
  verbatim substrings of the sentence. Those are located by matching token
  blocks, and an item that matches nothing is counted as unlocated (6 of 280
  here) rather than silently scoring zero.
- **Not zero-based.** A sentence contains connectives and framing that belong in
  no slot of any schema, so 0% is unreachable. Compare between schema versions,
  between study designs and between finding kinds - not against zero.
- **Not a single index.** There is no weighted composite, because the weights
  would be invented. Four numbers that each mean something beat one that means
  nothing in particular.

Face validity on the test paper: the least lossy finding is a bare null result,
"Initial Sanguinaria canadensis density did not affect the number of Alliaria
petiolata seedlings in early spring" at 36% - which is the shape CAMO's core is
built for - and the most lossy at 94% is a leafing-phenology comparison, for
which the schema has no slot at all.

Per finding, the numbers are in `lossiness.csv`; sort on `residue_word_share` to
find what the schema handles worst, and on `dropped_word_share` to find what it
discards.

## Reading the report

`report.md` is the code-only half of the test. `impact` and `proposed change`
are left blank in the gap table and in `gaps.csv` on purpose: the prompts file
says they are a person's judgement, not the model's.

- **How much of a finding the schema holds** - the lossiness quantities below.
  This is the measurement; read it first.
- **Fit rates** - full / lossy / none, overall, by study design and by finding
  kind. Kept for the `none` and `full` counts, not as the headline: the grade
  saturates, because a schema reduces information by definition.
- **Validation rate** - share of records that validate, and the commonest errors.
- **Gap types** - items, papers and an example per gap type. Seed types that stay
  empty across the corpus are listed too: an empty seed is itself a result.
- **Saturation** - new gap types kept per batch, and whether two consecutive
  batches added none.
- **Free-text audit** - which free-text slots the fit stage leaned on, how often,
  and which gap types landed in each. A slot that is filled often is a place
  where the schema is holding prose instead of structure.
- **Round trip** - the match grades and the commonest aspect of loss.
- **Agreement check** - `agreement.csv` holds every `none` plus a seeded random
  10% of fits. Fill in `reviewer_fit` and re-run `report`; the agreement rate
  appears and the rows already filled in are preserved.

### Two things to know when reading the round trip

The Rosetta rendering follows section 1 of `camo-rendering-targets.md` exactly:
node labels from `rosetta_prefix` + `entity_term` + `measured_attribute`, the
`rosetta_template` for the predicate, **one** hedge (an aggregate certainty
grade if the schema has one, otherwise the claim strength - never both),
negation, and the mediation, context and strength clauses.

So a record can hold a comparator, a dose, a temporal extent, scope conditions
and the philosophical features and still lose all of them in the round trip:
Rosetta has nowhere to put them. Read stage 4 as a measure of that rendering
target as much as of the schema.

The second thing: `entity_term` CURIEs are not resolved to labels here, because
this tool has no ontology cache. A record whose nodes carry CURIEs falls back to
the composed `name` and is flagged `unresolved_curie`.

### Free text, and what counts as residue

A slot is free text when the schema lets it hold a string. For
`any_of: [uriorcurie, string]` slots - `entity_term`, `measured_attribute`,
`scope_conditions` - it depends on the value: a CURIE is structure, prose is
residue, and the audit counts them per value. Identifier slots are excluded even
though their range is string, because the stage 2 grading counts an identifier as
structured. `camo_digest.py` still marks `CausalEdge.id` `[free text]`, which is
why the audit decides this from the schema rather than from the digest.

## Running against a model other than Claude

`--base-url` points the four stages at any OpenAI-compatible endpoint (vLLM,
LiteLLM, Ollama, a hosted gateway) instead of the Anthropic API. The key is read
from an environment variable, never passed on the command line:

```bash
python manage.py interstitial schema_test run myrun --papers "../gold_set/pdf/*.pdf" --base-url https://brine.sharcnet.ca/v1 --api-key-env BRINE_API_KEY --model Qwen3.8-27B --structured-output
```

`GET /v1/models` on the endpoint lists the names `--model` will accept. The run
records `api`, `base_url` and `thinking` in `run.json` alongside the model, so
two runs made against different backends can never be mistaken for each other —
and a run directory pins all of it, so changing backend means a new run
directory or a `run --dry-run` to refresh the stored config.

Four things differ from the Anthropic path, all measured against a Qwen3.8-27B
rather than assumed:

- **Thinking is off by default, and should stay off.** A hybrid-reasoning model
  charges its reasoning against `max_tokens`. With thinking left on, a probe
  spent all 600 tokens of its budget in `reasoning_content` and returned empty
  `content` — which every stage would see as unparseable JSON. `--thinking`
  turns it back on; raise `--max-tokens` well above the stage defaults if you do.
- **Pass `--structured-output`.** It matters more here than on the Anthropic
  path. Unenforced, the probe model answered `"fit": "high"` where the enum is
  `full/lossy/none`, and omitted `residue[].label_is_new` even after the repair
  round-trip. Enforcement uses `grammar_schema`, which closes every object that
  declares properties but leaves `camo_record` open, so stage 2 is enforced
  where it helps without being flattened to `{}` (see `open_objects`).
- **`--effort` does nothing.** There is no equivalent parameter; it is recorded
  as `null`. `--temperature` does work, unlike on anthropic 2.x.
- **Cache counters stay empty.** There is no `cache_control`; servers of this
  kind do prefix caching themselves. Cached totals are read from
  `prompt_tokens_details.cached_tokens` where the server reports them.

`max_tokens` on these endpoints is bounded by the whole context rather than by
an output limit — the probe endpoint refuses a combined prompt and reply above
131,072. A refusal that names the limit is caught and the call retried once with
a smaller budget, the way a rejected temperature already is.

**A model swap is not a schema measurement.** Fit grades, residue counts and
round-trip grades all move with the model, so a run on one backend is not
comparable with a run on another — the same caution the prompts file gives about
prompt versions. Keep backends in separate run directories.

## Prompts and the digest

The four prompts, their output schemas and the 19 seed gap types are read out of
`schema_test_mode_prompts.md` at run time, including the prompt version
(`schema-test/4`), which is stored with every output. Editing that file changes
the run; no code change needed. If a stage heading, a fenced block or the seed
table goes missing, the run stops and says which stage is wrong.

One sharp edge when editing that file: the seed-table parser takes **any
two-cell table row** between `### Seed gap types` and the next `##` heading. A
second two-column table in that section would be read as extra seed gap types,
silently. The explanatory table there now has three columns for that reason.

`camo_digest.py` turns the schema into the 15-21k characters the fit stage
sees - the classes and enums reachable from `CausalNode` and `CausalEdge`,
without deprecated slots, loom-filled slots, or `annotation_notes` (so the model
cannot hide residue in it). It is importable now (`build_digest(path)`), and each
run stores the exact text it used in `camo_digest.txt`.

A class's LinkML `rules` are emitted after its slots, marked `! rule:`. This
was missing until the nine-paper `gemma_goldset` run: CAMO 0.10.0 constrains
which `causal_language` values each predicate may carry, the digest showed the
slots but not the constraint, and 21 records failed validation on an invariant
the model had never been given. A rule's whole description is kept on one line
rather than cut to its first sentence, because the condition is the point.

The digest is sent in the cached system prompt rather than the user turn, which
is where the prompt template puts it: identical text in an identical request,
but read from cache after the first call instead of charged in full on every one
of them. See "What a run costs" for what that was costing. `--digest-in-user`
restores the literal placement.

`camo_digest_example.txt` is the digest of 0.9.0, character for character; it
is regenerated with `python manage.py interstitial camo_digest ../gold_set/causalmosaic_0.9.0.yaml`.
Nothing in this mode is hardcoded to a version - slots, enums and the Rosetta
annotations are all read from whatever `--schema` points at - so a 0.10.0 needs
no edit here, only a new `--schema`.

## How the output schema reaches the model

Each stage's prompt ends by telling the model to return JSON "matching the
output schema", so the tool appends that stage's schema to its system prompt as
an `OUTPUT SCHEMA` block. Without it the model is being held to a contract it
was never shown, and it will invent its own field names. `--dry-run` prints the
assembled prompt, schema block included, so you can check before paying.

The schemas in the prompts file name no CAMO slots, so stage 1 seeing its own
schema does not undo the point of keeping that stage schema-agnostic.

`--structured-output` additionally sends the schema as `output_config.format`,
which makes the API *enforce* the shape rather than request it. It is off by
default, and it is deliberately refused for any stage whose schema accepts an
open object:

- Stage 2's `camo_record.nodes[]` and `edges[]` are declared `{"type":
  "object"}` with no properties, because they hold whatever CAMO slots the fit
  used. Enforcement requires `additionalProperties: false` on every object, and
  on an object with no declared properties that permits only `{}` - it would
  quietly empty every record the stage produces.
- Stages 1, 3 and 4 have closed schemas and are enforced when the flag is on.

The enforced copy is tightened to what the API wants (`additionalProperties:
false` everywhere, an explicit `type` on the enum-only properties); the copy
used for validation stays permissive, so a harmless extra key does not fail a
response that was not enforced. If the API refuses a schema anyway, the run
drops the format, says so once, and falls back on the copy in the prompt.

## Temperature

The prompts file asks for temperature 0, and `--temperature 0` is the default.
anthropic 2.x removed `temperature` from `messages.stream` entirely, replacing
it with `output_config` effort, so on that SDK the parameter is detected as
unavailable, a note says so once, and the run proceeds at the model's default.
The temperature actually used is recorded in every stage's metadata. If a model
refuses a temperature the SDK does accept, the first such request drops it and
carries on.

## When a call fails

A failed call is a missing measurement, not a result. One finding, one paper or
one comparison failing no longer ends the run: the error is recorded in that
stage's output, the rest of the work continues, the report counts the failures
in their own section, and the run exits non-zero. Re-run the stage to fill the
gaps - `fit --retry-errors` pays only for the stage 2 calls that failed.

## Files

| File | What it is |
|---|---|
| `schema_test.py` | the CLI and the four stages |
| `schema_test_support.py` | prompt parsing, model calls, schema introspection, Rosetta |
| `schema_test_report.py` | the steps that need no model |
| `schema_test_mock.py` | canned answers for `--mock` |
| `schema_test_mode_prompts.md` | the prompts, output schemas and seed gap types |
| `camo_digest.py` | the schema digest the fit stage is given |
