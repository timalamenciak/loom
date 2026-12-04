# Project history

How the tool got here, not how to use it. Nothing in this folder is
documentation for a user, and nothing here is kept up to date -- each file is
a record of a decision or a state at the time it was written. Current
documentation is `../README.md` (the workflow inside Loom) and the design
docs beside it (`CORPUS.md`, `RULES.md`, `ALIGNMENT.md`, `CNL.md`,
`PARSING.md`, `DISCOVERY.md`, `EVALUATION.md`, `VOCAB_HELPER.md`).
`WEB_INTERFACE.md`, the guide to the stand-alone server Loom replaced, is
kept here.

Kept because the reasoning is hard to reconstruct and is cited from the
current docs and from Loom's WARP registry.

| File | What it is |
|---|---|
| `dev_plan-11-24-2026.md` | The plan for the WARP migration, in 14 steps, with the review notes and decisions that preceded it. Cited by step number from `warp_dependency.yaml`, `EVALUATION.md` and `warp_mode_prompts.md`. |
| `warp_migration_progress.md` | Step-by-step evidence for that plan as it was carried out, including what was got wrong on the way and why each design choice settled where it did. The long-form record. |
| `WARP_COMPLETION_REPORT.md` | What was finished on 2026-11-24, the exact commands and their results, the limitations that remained, and what was left awaiting a model and a budget. |
| `camo-modes.md` | The documentation of the CAMO modes and schema-test mode, removed when Loom became WARP-only. |
| `ecoskos-vocab-helper.md` | The EcoSKOS vocabulary helper (`vocab_helper.py`), removed with CAMO. |
| `VOCAB_VERIFICATION.md` | Notes on the CAMO-era vocabulary verification stage. |
| `evaluation-track-a.md` | Evaluation track A (CAMO fits against WARP fits of the same sentences), its run plan and the 2026-11-25 smoke test; moved out of `EVALUATION.md` when CAMO was removed. |

Note that these predate version control -- the tool's first commit is
2026-11-30. For anything after that date the git history is the record, and
these files are not updated to match it.
