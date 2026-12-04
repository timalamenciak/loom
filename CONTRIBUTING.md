# Contributing to Loom

Thank you for improving Loom. The central design constraint is that Loom may
name WARP's frame (`StatementSet`, `EcoStatement`, `CausalNode`,
`NodeDefinition` ...) but never a predicate group: everything about a group
comes from the project's pinned WARP release. Do not add a Django model field,
a handwritten form field or a branch in Python, a template or JavaScript for a
WARP group or slot. Change WARP, add an optional hint to
`config/warp/loom_hints.yaml`, or make a generic change in `apps/warp/core`.

## Development setup

Follow the README quick start, create a focused branch, and keep unrelated work
out of the change. Before submitting a pull request, run the quality gate CI
runs:

```bash
./validate.sh
```

PostgreSQL is the authoritative test database. The SQLite settings are a fast
fallback and do not cover PostgreSQL-specific behavior. `pytest -m slow` runs
the tests that call WARP's scripts for real.

## Change requirements

- Route annotation, span, assignment-status and other audited writes through a
  service layer that emits an `AuditEvent`.
- Add authorization tests for every new project-scoped endpoint.
- Add migrations for model changes and test upgrade behavior.
- Keep `manage.py warp contract` passing for every group of every approved
  release when changing forms, binding, workbooks or export.
- Preserve source spans, WARP pins and audit provenance.
- Update the documentation in the same pull request: the user guide (and the
  in-app help in `templates/docs/`) for what people see or do, the technical
  pages and README for setup, commands and architecture. See
  `docs/development.md`.
- Do not let automation move a statement to complete, reviewed or gold.

Use precise commit messages that explain the behavior changed. Pull requests
should describe risk, migrations, validation performed, and rollback behavior.
See `AGENTS.md` for the complete repository architecture and invariants.

## Bias and fairness considerations

When adding annotation features, or changing the models and prompts of the
interstitial workflow, consider:

- **Annotator bias.** Deep or ambiguous WARP slots may introduce systematic
  differences between annotators. Two annotators of one paper index the same
  docling text, so their statements and passages can be compared directly.
- **Model bias.** Model-written sentences and fits may reflect publication bias
  (positive results over null findings) or taxonomic bias (common species over
  rare ones). Every sentence is verified and every statement accepted by a
  person; compare annotations made with and without the model before relying
  on it.
- **Adjudication transparency.** When a reviewer moves a statement on or sends
  it back, the `AuditEvent` records who did it and from what, so disagreements
  are auditable, not silently erased.
