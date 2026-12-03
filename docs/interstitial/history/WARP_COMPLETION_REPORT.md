# WARP migration: completion report

2026-11-24. Plan: `dev_plan-11-24-2026.md` (reviewed and completed first; its
"Review notes and decisions" section records what was checked and decided).
Step-by-step evidence: `warp_migration_progress.md`.

## What is done

Steps 1–13 of the plan. The interstitial sentences tool now annotates new
papers in WARP for all seven predicate groups, in the web interface and on the
command line, while keeping the sentence-first review method and every saved
CAMO paper readable.

- **Dependency**: WARP `draft-0.7.0` = `130d694d…` (schema 0.7.0, CAMO 0.10.0,
  renderer `warp-rosetta/2`), verified against the remote tag, copied from Git
  objects into an immutable, hash-checked snapshot; nothing is fetched at start
  and a bad snapshot stops the tool before any model call.
- **Pipeline**: schema-agnostic extraction of all seven categories → sentence
  review → template-aware terminology grounding → routing with WARP's annotator
  tests → fitting under local handles, with provenance, quotations and
  authorship written by code → validation with WARP's own checks → WARP's own
  readback → review, correction and acceptance → paper assembly with WARP's
  derivation → two exports (a validated StatementSet of accepted annotations;
  a review bundle that explains every decision).
- **Migration** of saved CAMO work (web papers, downloads, schema-test runs),
  loss-accounted field by field, originals untouched.
- **Vocabulary**: draft WARP local terms and gaps collected for review, applied
  only by an explicit curation step to a WARP working copy.
- **Evaluation**: both tracks prepared with frozen, seeded samples; mechanics
  tested; not run against a real model.

## Exact commands and results

Full suite (from this folder):

```powershell
python -m pytest -q -p no:cacheprovider
```

Result: **346 passed** in 18 min 2 s (2026-11-24), plus `test_warp_eval.py` (3 passed), written after that run started: 349 tests in all, 0 failures, 0 skipped.

Baseline before the migration: 165 passed. No pre-existing failures; none of
the 165 regressed (the 72 CAMO web tests pass unchanged).

Other checks run during the work:

- `python manage.py interstitial warp_snapshot verify` → OK: WARP 0.7.0 @ 130d694d9247, 96 files.
- WARP's own scripts from the snapshot over its released examples:
  check_statements, check_refs (549 references, 0 unresolved), check_values,
  check_tolerance, check_cost, check_sites all 0 errors;
  render_statements --check clean; derivation reproduces all seven released
  derived files exactly (parsed).
- A tool-exported StatementSet passes WARP's check_statements, check_refs,
  check_values, check_cost, check_tolerance, check_sites and
  render_statements --check (`test_warp_export.py`).
- Manual browser review on fixtures (no model or network): causal and
  mixed-group findings, accept, scope correction, paper rebuild; no console
  errors.
- Migration preview of the real saved web paper and the `gemma_goldset` run:
  25 + all fits mapped, 0 failures, originals byte-identical.

## Remaining limitations

- OWL: the release's generated schema fails OWL 2 DL (WARP TODOS.md 8.3); no
  OWL export is offered. Optional Step 14 (RDF) is not started.
- WARP's group checks are stricter than the fit prompt states (a cost
  total's `includes_categories` and `price_year`; a tolerance object's node
  kind). Fits that miss them are reported invalid, not passed. Adding these
  rules to the prompt is a candidate change for after the evaluation.
- No template variable in this release accepts a local `term:` class, so
  concepts without an ontology term stay unresolved for node definitions.
- About 4 s of WARP checks per annotation; the full test suite takes about
  18 minutes because it runs WARP's scripts end to end many times. In that
  run one assembly test stalled for 340 s; alone it takes 3 s and the stall
  did not recur. The worker has a 600 s timeout and restarts after a failure,
  so a stall delays a job rather than corrupting it, but its cause is not
  known.
- The migrated CAMO records carry their own defects into the report:
  41 `state_or_change_qualifier` values written on edges and 14 edges naming
  undefined nodes in `gemma_goldset`.

## Awaiting execution

The real-model evaluation (`EVALUATION.md`): track A, 40 frozen sentences
fitted with WARP (about 160 calls) and compared with their existing CAMO fits;
track B, WARP extraction of 9 gold-set papers (9 calls). Both need your model
profile, endpoint and spending decision.
