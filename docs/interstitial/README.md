# Interstitial workflow: technical overview

*Technical documentation, for developers and site admins. The annotator's
side is [Interstitial sentences](../user-guide/interstitial.md); the
reviewer's is [Reviewing](../user-guide/reviewing.md).*

The interstitial sentences workflow is Loom's model-assisted path from a PDF
to WARP statements. A model reads the sections an annotator chooses and writes
one short sentence per finding, with the quotation it comes from; the
annotator verifies each sentence; a model fits each verified sentence to a
WARP statement of the paper's predicate group, grounds its terms, and WARP's
own scripts check and render it; the annotator accepts each statement; a
reviewer reviews the submission. Models only propose. Nothing a person has not
verified and accepted reaches the exported `StatementSet`.

The workflow began as a stand-alone tool and was merged into Loom in November
2026. Its earlier history is kept in the repository, in `docs/interstitial/history/`.

## Where it lives

| Part | Path | What it holds |
|---|---|---|
| Engine | `apps/interstitial/engine/` | The workflow itself, framework-free: it imports `apps.warp.core` and no other part of Loom (`tests/warp/test_boundaries.py`). `review_service.py` (`ReviewService`, the API every caller uses), `pipeline.py` (conversion and the steps), `warp_extract.py`, `warp_grounding.py`, `warp_fit.py`, `warp_judge.py`, `warp_export.py`, the corpus modules, and the prompts (`warp_mode_prompts.md`, `warp_judge_prompts.md`, `corpus_*_prompts.md`). |
| Research tools | `apps/interstitial/engine/research/` | The command-line tools and the research subsystems (rules, discovery, evaluation). Nothing in Loom's web app imports them. |
| Django app | `apps/interstitial/` | `models.py` (`InterstitialPaper`, `InterstitialJob`, `LLMEndpoint`), `store.py` (the engine's paper store over the database), `services.py` (builds one `ReviewService` per process, links papers to assignments, queues jobs, audits every change), `views.py` and `urls.py` (the page, its JSON API, submission and review), `endpoints.py` (model profiles from `LLMEndpoint` rows). |
| Page | `templates/interstitial/review.html`, `static/interstitial/review.js`, `review.css` | The annotator's page. Plain JS, no build step. |
| Reviewer page | `templates/interstitial/reviewer.html` | The read-only page a reviewer decides from. |
| Settings | `config/interstitial/web_models.yaml` | Model profiles, used only while no `LLMEndpoint` is enabled. |
| Runtime state | `media/interstitial/papers/<identifier>/`, `media/interstitial/cache/` | Each paper's working files (PDF copy, conversions, caches); the HTTP caches of term and bibliographic lookups. |

`$INTERSTITIAL_CONFIG_DIR`, `$INTERSTITIAL_DATA_DIR` and
`$INTERSTITIAL_CACHE_DIR` move the settings, the papers and the caches
(`engine/paths.py`).

## A paper, end to end in Loom

1. **Assignment.** A project admin assigns a document with the
   *interstitial* workflow. The project must have the workflow switched on
   (`Project.interstitial_enabled`) and the document must have a PDF.
2. **First open.** `services.open_paper` creates the `InterstitialPaper` from
   the document's PDF, pinned to the project's WARP release
   (`InterstitialPaper.warp_commit`), applies the project's defaults
   (predicate group and models, `Project.interstitial_settings`), audits
   `interstitial.paper.open`, and moves the assignment to *in progress*. Each
   later open reuses the paper. A work session counts active time exactly as
   in the manual workflow.
3. **Steps.** The page's buttons call `POST .../api/documents/<id>/<step>`
   for one of `convert`, `extract`, `annotate`, `assemble`, `align`, `judge`.
   `ReviewService.start` checks the step may run, marks the paper busy and
   queues an `InterstitialJob`; the worker (`process_jobs`) runs it and the
   page polls until it finishes. One job runs per paper at a time.
4. **Shared text.** `convert` and `extract` start from the document's own
   docling conversion for the chosen heading mode when one exists, and leave
   theirs for the document when it had none (`services._shared_conversion`,
   `apps/documents/text.py`), so both workflows index the same characters.
   A finished conversion also runs the bibliographic pass: the engine finds
   the article's DOI or printed title and asks Crossref, and the fields
   Crossref establishes replace a PDF upload's title, authors, year, journal
   and DOI (`apps/documents/bibliography.py`). A RIS record keeps its own.
5. **People's decisions.** Verifying or ignoring a sentence, editing it,
   accepting or rejecting an annotation, correcting a statement's scope or
   its structured record, and reviewing alignments or judgements are engine
   calls made through `services.perform`, which records who acted in the
   paper's own history and writes an `AuditEvent` for every change.
5a. **Starting again.** While the assignment is editable and no job runs, the
   annotator can start the paper again (`services.restart_paper`, the page's
   **Start again**): the old paper is detached from the assignment, kept with
   its working files, and a new one opens from the document's PDF with the
   project's defaults, audited as `interstitial.paper.restart`.
6. **Submission.** Blocked until every sentence not ignored is verified and
   carries an accepted, current, valid annotation, and no job is running
   (`views.submission_problems`). Submitting closes the work session and
   audits `assignment.submit`.
7. **Review.** A reviewer or admin opens the reviewer page from the project
   dashboard, downloads what they need, and marks the assignment *reviewed*
   or *returned* with an optional note (`assignment.review` /
   `assignment.return`). The annotator sees a return's note on the page and
   in their queue until they submit again.
8. **Export.** Every download is audited as `interstitial.export` with the
   variant, file name, SHA-256, WARP commit, exporter version and paper
   version, and the response carries `X-Content-SHA256` and
   `X-Exporter-Version`.

A paper keeps the WARP release it was made on when its project moves to
another release, so its model fits stay reproducible; the project's upgrade
report lists the papers that use a group the new release lacks.

## The pipeline

| Stage | Module | What happens |
|---|---|---|
| convert | `pipeline.py`, `corpus_text.py` | docling conversion in the chosen heading mode (`docling+font` by default; `docling`, `font`, `flat`); sections mapped to WARP's `DocumentSectionEnum`; the canonical text hashed; the bibliographic pass (`source_lookup.py`, Crossref) |
| extract | `warp_extract.py`, `warp_mode_prompts.md#extract` | atomic findings for the paper's predicate group from the chosen sections: a standalone sentence, a verbatim quotation, kind, topics, attribution; hedging and citations checked; the quotation located in the canonical text (exact, fuzzy or not found) |
| ground | `warp_grounding.py` | nodes planned with WARP's node templates; target-specific OLS searches, ELMO, Wikidata and WARP's own register supply terms; draft local terms proposed, never published |
| fit | `warp_fit.py` | statements and supporting records of the paper's group under local handles; provenance, quotation and authorship written by code; judgements (direction, strength, evidence) never filled in to pass validation |
| validate | `apps/warp/core/warp_validate.py` | LinkML, WARP's check scripts in the order the release declares, node definitions, identifiers, source fidelity; a check that did not run is not a pass |
| render | `apps/warp/core/warp_validate.py` | WARP's own `render_statements` readback of each statement; fit metrics |
| judge | `warp_judge.py`, `warp_judge_prompts.md` | optional: a second model reads each sentence against its passage and each fit against its sentence (below) |
| assemble | `apps/warp/core/warp_assemble.py` | one `StatementSet` per paper under identity rule `warp-tool-identity/2`; WARP's derivation scripts; links resolved to derived propositions |
| export | `warp_export.py` | `<paper>.warp.statements.yaml` (accepted, valid annotations only, validated as written) and `<paper>.warp.review.yaml` (`interstitial-warp-review/2`: everything that explains it) |
| corpus | `corpus_text.py`, `corpus.py`, `corpus_export.py` | the parallel corpus, built as a by-product of every stage ([CORPUS.md](CORPUS.md)) |
| align | `corpus_align.py`, `corpus_align_prompts.md` | semantic alignments of each sentence to its source, role by role ([ALIGNMENT.md](ALIGNMENT.md)) |
| cnl | `corpus_cnl.py`, `corpus_cnl_grammar.lark` | optional: each sentence also written in a controlled grammar ([CNL.md](CNL.md)) |

The **annotate** step runs ground, fit, validate and render for every verified
sentence whose annotation is missing, failed or stale. The judge runs at the
end of the extract and annotate jobs when the project leaves it on and the
paper has a judge model (not **No judge**); **Judge again** reruns it over
existing work. Alignments are proposed in the extract job; **Propose
alignments again** reruns them.

### Optional parts

A project owner can switch off two parts on **Settings → Interstitial
sentences**: *LLM-as-a-judge* (`judge_enabled`) and *controlled natural
language* (`cnl_enabled`). A part never set is on. The switches are read when
a step runs (`services.paper_switches`), so a change applies to the next step
of every open paper; what was already produced stays.

### Models

Each step (extract, annotate, judge) uses a model profile. Profiles come from
the enabled `LLMEndpoint` rows a site admin keeps in the Django admin
(backend, model, base URL, an API key or the environment variable holding
one, generation settings, and which endpoint is the default for each step).
While no endpoint is enabled, `config/interstitial/web_models.yaml` is read
instead, and `manage.py import_llm_endpoints` copies it into endpoints. API
keys never enter a profile: profiles are copied into queued jobs and paper
state, and the key is read from the endpoint when the call is made, so a
rotated key applies to jobs already queued. For Anthropic endpoints
`ANTHROPIC_API_KEY` is the fallback.

## Review semantics

**Verifying** a sentence says its wording is right. **Accepting** an
annotation says its structure says what the source says. Only accepted,
current and valid annotations reach the `StatementSet`.

The engine decides each annotation's state (its *freshness*) and the page
shows it with its reasons:

| State | Shown as | Meaning |
|---|---|---|
| `none` | not annotated | the verified sentence has no annotation yet |
| `failed` | failed | the last attempt failed; annotate again to retry |
| `stale` | stale | the sentence, the model, the prompts or the release changed since it was made |
| `unvalidated` | not yet validated | WARP's checks have not run on it |
| `invalid` | invalid | WARP's checks refuse it |
| `needs_review` | needs terminology review | valid, but a term is unresolved |
| `current` | draft | valid and current, not yet accepted |
| `accepted` | accepted | accepted by a person, and still current and valid |

An edit to the sentence, a correction to the record, a model change or a new
release voids acceptance or makes the annotation stale.

## A second model as judge

Every extracted sentence can be read back against the passage it was written
from, and every fitted annotation against the sentence a person approved, by
a model chosen separately from the one that did the work. Eight criteria per
stage: for a sentence, supported, atomic, standalone, complete, hedging,
attribution, group match and quotation verbatim; for a fit, says the same, no
overclaim, negation and direction, placement, grounding fits, residue honest,
readback and invented nothing. Each criterion comes back met, unmet or
unclear; each concern carries a severity and a verbatim quotation; a sentence
may come back with a suggested rewording.

Four things make it a check rather than a second opinion dressed as a result:

- **A verdict decides nothing.** No sentence, review decision, acceptance,
  fragment or rewording is written by a judgement; `warp_judge.py` imports
  neither the pipeline nor the web app. A suggested sentence is stored as a
  suggestion; applying it is an edit a person makes. **Accept judgement** on
  the page records only that the annotator read it.
- **The code computes its own verdict** from the severities the judge gave
  (blocking → reject; a concern or an unmet criterion → revise; otherwise
  accept) and keeps the judge's own label beside it as `model_verdict`. When
  the two disagree, `checks.verdict_disagreement` keeps both.
- **Every quotation a concern gives as evidence is looked for** in the texts
  the judge was shown and recorded as `found: false` when it is not there. A
  suggested rewording meets the extraction's own hedging and certainty
  checks.
- **Self-judging is recorded, never refused.** When the judge is the same
  model at the same endpoint as the one whose work it reads, it is told so,
  and the judgement is marked `self_judged`.

A judgement is keyed to what it judged: a sentence's by its wording and
revision, a fit's by its fragment hash. Editing makes it no longer apply. The
judge model is not an input to an annotation's freshness, so swapping judges
never makes the annotation stale. A judge that fails costs only its own calls:
it runs last in its job and is reported rather than raised.

## Command-line tools

`python manage.py interstitial <tool> [arguments]` runs one of the engine's
tools; `--help` after the tool's name is that tool's help.

| Tool | What it does |
|---|---|
| `warp_cli` | The pipeline without the web page, on the same paper directories: `extract`, `verify`, `fit`, `accept`, `validate`, `report`, `export`, `align`, `judge`, `cover`, `corpus`, `parse`, `patterns`, `discover`, `cnl`, `induce`, `rules`, `apply-rules`, `evaluate` |
| `warp_vocab` | Gathers draft local terms and gaps from annotations for review; publishes nothing ([VOCAB_HELPER.md](VOCAB_HELPER.md)) |
| `warp_eval` | The extraction evaluation (track B of [EVALUATION.md](EVALUATION.md)) |
| `warp_retrieval_smoke` | Replays term retrieval for known concepts, offline or live |
| `migrate_corpus` | Backfills the parallel corpus of papers saved before it existed, naming every missing piece of provenance |
| `prune_paper_dirs` | Lists, and with `--delete` removes, paper directories no paper row owns |

A command-line run, end to end (`--model` names a profile, `--mock` runs on
offline fixtures and proves mechanics only):

```bash
python manage.py interstitial warp_cli extract paper.pdf --out papers --predicate-group <group> --model <profile>
python manage.py interstitial warp_cli verify papers/<id> --finding f1 f2 f3
python manage.py interstitial warp_cli fit papers/<id> --model <profile>
python manage.py interstitial warp_cli accept papers/<id> --finding f1 f3 --reviewer "A. Reviewer"
python manage.py interstitial warp_cli export papers/<id> --out exports
```

Papers made on the web page are in `media/interstitial/papers/<id>/`, and the
same tools read them. A command-line paper is not linked to an assignment, so
it never appears in Loom.

## Research subsystems

The workflow also records what research on extraction needs. None of these
changes what an annotator verifies or accepts.

- **Parallel corpus** ([CORPUS.md](CORPUS.md)): every annotation is also a
  reusable example: the source passage with exact offsets into a hashed
  canonical text, the sentence, the structured record, the revision history,
  and the paragraphs that produced nothing. Exported as JSONL with a
  manifest.
- **Semantic alignments** ([ALIGNMENT.md](ALIGNMENT.md)): which source
  characters became which sentence characters, and what was done to them,
  with deterministic checks that catch a dropped hedge, an added certainty, a
  reversed negation or causal wording over an association.
- **Linguistic analysis** ([PARSING.md](PARSING.md)): a dependency parse of
  passages and sentences, abstracted into recurring structures. No model, no
  network.
- **Pattern discovery** ([DISCOVERY.md](DISCOVERY.md)): whether new
  extraction patterns level off as the corpus grows, treated as a hypothesis
  to test.
- **Controlled natural language** ([CNL.md](CNL.md)): an optional closed
  grammar for findings, parsed and converted into WARP deterministically.
- **Executable extraction rules** ([RULES.md](RULES.md)): declarative rules
  induced from validated alignments, an executor that abstains rather than
  guesses, and an evaluation. Experimental: the committed starter library
  (`research/rule_library.yaml`) extracts very little of the real corpus, and
  no rule has an evaluation worth quoting yet.
- **Evaluation** ([EVALUATION.md](EVALUATION.md)): prepared, waiting for a
  model and a budget.

## Limitations

- Nothing here has been evaluated against a real model at scale. Mocked runs
  test mechanics only, and fixture verdicts are fixtures.
- WARP's checks take a few seconds per annotation (its check and derivation
  scripts and the renderer, in a persistent worker per release).
- The generated OWL of the current release fails the OWL 2 DL profile (a
  known limitation recorded in `config/warp/registry.yaml`), so there is no
  OWL export.
- No node template variable in the current release accepts a local `term:`
  class, so a concept no ontology has stays unresolved, with a draft proposal
  where the target allows one.
- The fit prompt does not state every WARP group rule; WARP's checks report a
  fit that misses one as invalid.

Papers saved in the CAMO era are refused with a pointer to
[Upgrading to WARP-only Loom](../upgrade-to-warp.md). The removed CAMO modes
are documented in `docs/interstitial/history/camo-modes.md` in the repository.
