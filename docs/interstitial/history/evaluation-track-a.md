# Evaluation track A: CAMO against WARP (record)

Moved from `EVALUATION.md` when Loom became WARP-only. The tooling it
describes (`warp_eval freeze|fit|compare|subset|camo-run`, `warp_cli fit-run`,
`schema_test`) was removed with CAMO; the commands below no longer run. Kept
for the reasoning and the smoke-test results.

## Track A: representation (same sentences, CAMO vs WARP)

*The track A tooling (`warp_eval freeze|fit|compare|subset|camo-run`, `warp_cli fit-run`) was removed with CAMO; what follows is the record of the comparison.*

Prepared sample: `eval/frozen-a-gemma_goldset.json`, 40 sentences drawn
with seed 20261124 from the `gemma_goldset` run, stratified by finding kind
(18 associational, 9 causal, 6 null result, 4 mechanism, 2 other,
1 prediction) across its ten papers. Only findings the CAMO fit stage fitted
without error are eligible. The CAMO side is already paid for: those fits
were made with `gemma4:31b`, prompts `schema-test/3`, CAMO 0.10.0.

To fit the same 40 sentences with WARP on the same model (about 40 × (ground
+ reconcile + route + fit) = 160 calls):

```bash
python manage.py interstitial warp_eval fit eval/frozen-a-gemma_goldset.json --model <profile in web_models.yaml>
```

```bash
python manage.py interstitial warp_eval compare eval/frozen-a-gemma_goldset.json
```

`compare` writes `eval/frozen-a-gemma_goldset.compare.json`: per sentence,
CAMO's model grade, validity, residue and dropped items beside WARP's model
grade, computed fit (`warp-fit-metrics/1`), validity, structured/prose
values, omitted items, unresolved terminology, open review items and groups;
summary rates; WARP results by predicate group. Both schemas see identical
sentence text (stage-1 sentences, unreviewed). Model grades and validity
rates compare like with like; WARP's computed fit is a different rubric from
CAMO's residue share and is reported beside it, not against it. The versions
of both sides are in the report; results from different versions are not
pooled.

Caution: the CAMO fits used `schema-test/3` prompts and WARP uses
`warp-mode/1`. A difference is the combined effect of the schema and its
prompt; that is inherent in comparing two schemas, and the report says so.


## Run plan for track A (agreed 2026-11-25)

Decisions: WARP side on **Spark Gemma 4 31B** (`spark-gemma`, the model the
CAMO fits used); CAMO side **refitted** with the current prompts
(`schema-test/4`) on the same model; track B deferred until track A is read.

Both sides then differ only in schema and its prompts: same 40 sentences,
same model, same endpoint, temperature 0, thinking off, structured output on.
The CAMO side uses the CAMO 0.10.0 file vendored in the pinned WARP snapshot
(`config/warp/snapshots/130d694…/src/warp/schema/upstream/causalmosaic.yaml`,
SHA-256 `6a2261c6…`), not the causalmosaic working tree the old run pointed
at, so it is the exact CAMO that WARP imports.

0. **Tooling** (no model calls): `warp_eval.py fit --limit N` for the smoke
   test; `warp_eval.py camo-run FROZEN --out eval/camo-a`, which writes a
   schema-test run directory holding only the 40 frozen findings (their
   quotations and checks copied from `gemma_goldset`); `compare --camo-run`
   to read the CAMO side from it. Checked with `schema_test.py fit
   eval/camo-a --dry-run` (prompt version `schema-test/4`, 40 findings,
   pinned schema) and mocked tests.
1. **Smoke test** (about 12 calls, Spark): 3 sentences through WARP and the
   same 3 through CAMO. Confirms real responses parse, measures time per
   finding, and shows the first real fits before the long run.
2. **CAMO refit** (40 calls): `python manage.py interstitial schema_test fit eval/camo-a
   --schema <pinned CAMO> --base-url http://spark-1267:11434/v1 --backend
   ollama --model gemma4:31b --structured-output --concurrency 1`.
3. **WARP fit** (about 160 calls: ground, reconcile, route, fit per
   sentence): `python manage.py interstitial warp_eval fit eval/frozen-a-gemma_goldset.json
   --model spark-gemma`. Resumable: finished sentences are kept.
4. **Compare**: `python manage.py interstitial warp_eval compare eval/frozen-a-gemma_goldset.json
   --camo-run eval/camo-a`, then a short written reading of the results.

What leaves this machine: model calls go only to Spark. WARP grounding sends
each concept's label and synonyms (short phrases from the sentences, not the
sentences) to OLS and, for place or taxon bridging, Wikidata. ELMO is downloaded
from its public repository. Responses are cached under `eval/`. Track A makes
no Crossref lookups.

Cost: no API charges. Time is measured in step 1; the 200 calls run serially
(`--concurrency 1`) on Spark.

### Smoke test (2026-11-25, Spark gemma4:31b, 3 sentences)

Sample `eval/smoke/frozen-smoke.json` (Brown2014#f10 associational,
Labaj2014#f13 causal, Brown2014#f6 null result). Both sides ran without call
errors.

| | CAMO (schema-test/4, pinned 0.10.0) | WARP (warp-mode/1) |
|---|---|---|
| calls / time | 3 calls, 301 s (~100 s each) | 11 calls, 852 s (~280 s per sentence) |
| model grade | lossy ×3 | none, lossy, lossy |
| valid | 3 of 3 | 2 of 3 (one derivation crash, below) |
| residue / omitted | 8 items, 3 dropped | 1 omitted, 8 prose values |
| unresolved terminology | n/a | 14 |

What it found:

1. **Tool bug (fixed):** the model wrote a whole node object as a
   statement's `subject`; the tool passed it on and WARP's
   `derive_propositions` crashed. References now keep the object's handle or
   are dropped with a reason (`test_warp_fit.py`). The eval output now keeps
   each fragment and its drafts for inspection.
2. **Retrieval is not target-aware:** grounding searches all of TS4NFDI. For
   "soil" (ENVO allowed) it returned a contaminated-soil record and other
   ontologies' "Soil" but not ENVO's soil; for "peat" only peatland records;
   ELMO actions never come back, so intervention nodes can never get a node
   definition. Several searches also count an empty or failed detail fetch
   as an incomplete lookup.
3. **Routing:** "no significant interactions between cover soil and woody
   debris treatments" (a statistical interaction) was routed to WARP's
   biotic *interaction* group; a comparison between two materials
   (associational) was routed `no_fit`, where WARP's causal group would hold
   it with `causal_language: associational`.

Estimated full run on Spark: WARP ~3.1 h (40 × ~280 s), CAMO ~1.1 h (40 ×
~100 s). Run as is, items 2 and 3 would largely decide WARP's numbers.

### Retrieval and routing follow-up (2026-11-25)

The interrupted retrieval implementation is now completed as
`warp-grounding/3`, with routing guidance in `warp-mode/2`. Broad predicate
groups remain reviewer-selectable; individual predicate controls are outside
this change. Clearing the choice returns to automatic routing.

Live retrieval returned all eight expected terms: ENVO soil and peat soil,
PATO height, NCBITaxon Cakile edentula, and ELMO fencing, planting, seeding and
fertilizer application processes. Every search completed without provider
errors. Cached provider records and the replay report are in
`eval/retrieval-smoke/`. Reproduce without model calls:

```bash
python manage.py interstitial warp_retrieval_smoke
python manage.py interstitial warp_retrieval_smoke --offline
```

Three new routing-only calls to Spark Gemma placed all three original smoke
sentences in `causal`, including the material comparison and the statistical
treatment interaction. The responses and token usage are recorded in
`eval/retrieval-smoke/routing.json`. This verifies routing only, not the final
fitted records or the full 40-sentence comparison.

The original smoke results remain unchanged. For a new end-to-end smoke run,
copy `eval/smoke/frozen-smoke.json` into a new evaluation directory before
running `warp_eval.py fit`: that command resumes saved results and does not
automatically replace them after a code or prompt change. The previously
agreed Spark model, CAMO refit and deferred track B decisions above still apply.

Regression verification: 155 distinct tests passed across grounding, retrieval,
vocabulary sources, fitting, web review, extraction, evaluation, CLI group
validation and worker snapshot protection. JavaScript syntax and the 96-file
snapshot integrity check passed. Browser verification on disposable fixture
data confirmed group selection, persistence across reload, and automatic reset.
The validation worker now disables bytecode writes so imports cannot invalidate
the immutable snapshot. Pre-edit files are preserved in
`_codex_resume_backup_2026-11-25/` because this workspace has no Git repository.
