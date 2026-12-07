# AGENTS.md

Guidance for working in the **Loom** repository. Read this before generating
code, schema handling, or migrations.

> This file is read by Codex and OpenCode; `CLAUDE.md` carries the same text
> for Claude Code. The single quality gate is **`./validate.sh`**, which
> mirrors `.github/workflows/ci.yml`. Don't re-enumerate individual checks
> elsewhere: point at the script so local, CI, and agent hooks can't drift.

---

## What Loom is

Loom is a self-hosted Django web application for annotating scientific journal
articles with **WARP**, the SEPIO profile for ecological evidence that
EcoWeaver uses. Annotators turn what a paper says into WARP statements: a
claim of one of WARP's predicate groups (causal, interaction, recommendation,
tolerance, cost, implementation, criteria ...) about nodes defined from WARP's
node templates, anchored to the passages it comes from. Loom checks every
statement against WARP, runs WARP's own derivation, check and rendering
scripts, and exports a WARP `StatementSet` that downstream EcoWeaver
pipelines (ingestion, RAG, evidence gap maps) consume.

Work is organized by **project**. An admin creates a project, loads references
into it (PDF uploads and/or RIS records that may carry no PDF), and assigns
documents to annotators. Each project is **pinned to one approved WARP
release**. Loom tracks who is responsible for each file and what they have
done to it, including active time on task.

Each project uses one of two workflows, chosen by its owner for every
document in it (`Project.workflow`, locked once work starts):

- **Manual** (`apps/annotation`): the annotator selects passages in the
  paper's text and fills WARP forms: statements, nodes (from node templates),
  supporting records. No model is involved.
- **Interstitial sentences** (`apps/interstitial`): a model reads chosen
  sections and writes short sentences, each stating one finding; the
  annotator verifies each sentence, a model fits it to a WARP statement, and
  the annotator accepts each statement.

Primary audience: **students annotating at speed** (e.g. Evidence Jam). Ease
and correctness of annotation is the product. Everything else is plumbing.

The name fits the EcoWeaver family: threads of evidence woven together.

## The one defining constraint

**Loom may name WARP's frame, never a predicate group.** The frame is what
every statement shares and Loom necessarily builds around: `StatementSet`,
`EcoStatement` (subject, predicate, object, scope, spans), `EcoProposition`,
`EcoEvidenceLine`, `EcoDocument`, `EcoAgent`, `CausalNode`, `NodeDefinition`,
`TextSpan`. Frame names live in `apps/warp/core/policy.py`, asserted against
the schema by tests. Everything about a particular group (its statement
class, predicates, slots, which collections it uses, its scripts) is read
from the pinned WARP release. If you find yourself writing `"causal"`,
`CostQualifiers` or a group's slot in Python, a template, or JavaScript,
stop: it belongs in WARP, or as an optional hint in `config/warp/loom_hints.yaml`.

The payoff: **adding a predicate group to WARP needs no Loom code.** It gets a
form, a workbook sheet, an extraction topic, checks and export in both
workflows as soon as a project is pinned to a release that has it. The
contract test (`manage.py warp contract`, `tests/warp/test_contract.py`)
proves it for every group of every approved release.

---

## Non-negotiable principles

1. **WARP is the schema, pinned and derived from.** Forms
   (`apps/warp/core/formspec.py`), binding of posted data (`binding.py`),
   workbooks (`excel.py`), the order of WARP's derivation and check scripts,
   extraction topics and the group pickers all come from the pinned release
   through `WarpSchema` (`warp_adapter.py`). Loom bakes in the frame and
   nothing else.

2. **Releases are approved, pinned and verified.** `config/warp/registry.yaml`
   (format `warp-registry/1`) lists the releases Loom may run on, with the
   facts recorded at approval. Snapshots in `config/warp/snapshots/<commit>/`
   are copied from Git objects and verified against their manifest on every
   load; the runtime never reads a WARP checkout. A project pins one release
   (`Project.warp_commit`); each manual annotation and each interstitial paper
   records the release it was made on.

3. **Config over code.** `config/warp/loom_hints.yaml` (format
   `loom-warp-hints/1`) holds optional UI hints (widget overrides, `prominent`
   slots) and the pipeline order for releases that don't declare it
   themselves (`warp_derivation` / `warp_checks` on `StatementSet` win).
   Model endpoints and profiles live in `config/interstitial/`. Hints augment
   WARP; they never contradict it.

4. **JSONB records around a thin relational layer, validated at the edges.**
   A manual annotation is rows (`AnnotationSet`, `Node`, `SupportingRecord`,
   `Statement`) whose WARP content is JSONB exactly as the form bound it; only
   what Loom queries is a column (handle, group, predicate, status, who,
   when). Posted data is bound against the release before it is stored; each
   statement is checked on save (LinkML and identifiers); WARP's own scripts
   check the whole set in the worker; an export is offered only if exactly
   what is written passes. Never widen the relational schema to chase WARP
   slots.

5. **Audit everything.** Every write goes through a service layer that emits
   an `AuditEvent` (`apps/audit/services.emit`): nodes, records, statements,
   status transitions, submissions, imports, exports. Exports and imports
   record the SHA-256 of the file, the WARP commit and the exporter version.

6. **Humans propose and approve.** Nothing but a person moves a statement to
   `complete`, `reviewed` or `gold`. The interstitial workflow is
   model-assisted by design and has its own per-project switch: its models
   only propose; every sentence is verified and every statement accepted by a
   person, a reviewer reviews at submission, and nothing unaccepted is
   exported. WARP's rendering is deterministic output, not a claim.

7. **`apps/warp/core` is framework-free.** It imports the standard library,
   `yaml`, `linkml_runtime` and `openpyxl`, never Django or another Loom app;
   `interstitial/engine` imports `apps.warp.core` and no other app; the manual
   and interstitial apps never import each other. `tests/warp/test_boundaries.py`
   enforces this.

8. **Scope discipline.** Loom annotates claims extracted from literature.
   Observational particulars (PREDICTS/TRY records) and sibling graphs (GloBI)
   live elsewhere. Don't grow Loom into the observational store.

9. **Minimal-footprint changes.** Prefer edits that work within existing
   structures over new insertions. Precise names over buzzwords. Small,
   legible diffs.

---

## Adding a predicate group, or moving to a new WARP release

1. Add the group in WARP, following its `docs/predicate-groups.md`. List its
   scripts in `warp_derivation` / `warp_checks` only if it brings its own.
2. Tag the release, then:
   ```bash
   python manage.py warp acquire --revision <tag>   # copy the Git objects into a snapshot
   python manage.py warp approve <commit> --default # print the facts and the diff, run the contract, record it
   ```
3. Optionally add hints for the group in `config/warp/loom_hints.yaml`.
4. Move the projects that want it, on their WARP settings page, which shows
   the upgrade report (groups added or removed, the open manual annotations
   that move and those that stay with the reasons, the interstitial papers
   that keep their release).

No Python changes. If the contract fails, the fix belongs in WARP or in a
generic part of `apps/warp/core`, never in a group-specific branch.

---

## Architecture at a glance

- **Stack:** Django + Postgres (JSONB). Front end is Django templates + HTMX +
  Alpine.js + PDF.js, no SPA build pipeline. Bespoke JS is small plain modules
  in `static/js/`: span selection, WARP form rows, term lookup, the graph
  preview, the session timer.
- **WARP core** (`apps/warp/core`): snapshot and registry, `WarpSchema`,
  hints, form specs and binding, fragments, identifiers and term lookup
  (WARP's register, an HTTP-cached OLS/Wikidata/ELMO gateway, `TODO:`
  placeholders), assembly (identity rule `warp-tool-identity/2`), validation
  and rendering through WARP's scripts in a worker process, workbooks, and the
  contract. `apps/warp` around it: per-project pins, the upgrade report, the
  system checks that keep pins approved, `manage.py warp`.
- **Projects** (`apps/projects`): projects, membership and roles, per-document
  assignment with status tracking, work sessions (active time), access
  policies, and the job queues the worker runs (`jobs.py`, `process_jobs`).
- **Documents** (`apps/documents`): PDF upload and RIS import; one docling
  conversion per document (`DocumentText`), whose canonical text both
  workflows' spans index; spans; the reader.
- **Manual annotation** (`apps/annotation`): models, services, fragments,
  the annotate and review pages, whole-set checks in the worker
  (`checking.py`), export, workbooks, the graph preview.
- **Interstitial** (`apps/interstitial`): `engine/` is the framework-free
  workflow (`engine/research/` holds its command-line and research tools);
  the Django app adds storage, views, the job worker and audit. Settings in
  `config/interstitial/`; runtime state in `media/interstitial/`.
- **Audit** (`apps/audit`) and **Accounts** (`apps/accounts`): roles are
  `annotator`, `reviewer`, `admin`, set per project membership.

## Why these choices (so they don't get "fixed")

- **Frame baked in, groups derived.** A schema as rich as WARP can't be driven
  by generic introspection alone (Loom tried that with CAMO), but its groups
  change far more often than its frame. Baking in the frame and deriving the
  rest keeps the code legible and the groups free to grow.
- **HTMX over React.** Self-hosting and long-term maintainability for a
  research group beat SPA ergonomics.
- **JSONB over per-slot columns.** This is what buys resilience to WARP
  releases. Do not normalize WARP slots into columns.
- **One docling text per document.** Offsets index the document's converted
  canonical text (`DocumentText`), shared by both workflows and every
  annotator, so their spans line up. PDF.js is for display only.
- **WARP's register, a cached gateway and `TODO:` placeholders over a local
  ontology index.** Term lookup searches WARP's own register offline first;
  online sources are a convenience cached on disk; a `TODO:label` placeholder
  is always accepted, so a network-restricted deployment never blocks work.
- **WARP's own scripts, unmodified.** Loom runs WARP's derivation, check and
  rendering scripts from the pinned snapshot instead of reimplementing them,
  so Loom and WARP can't disagree about what is valid.

---

## ecoskos (EcoWeaver prototype vocabulary) and term gaps

ecoskos is EcoWeaver's SKOS vocabulary of prototype terms: concepts we need that
don't yet exist in an ontology. It lives in its own repo (ecoskos) and is the
single source of truth. CURIE prefix `ecoskos:` expands to
`https://w3id.org/ecoskos/ECOSKOS_` (OBO-style: ecoskos:0000003 <->
https://w3id.org/ecoskos/ECOSKOS_0000003). Each release publishes `loom.json`:

{ "scheme": IRI, "version": "0.3.0", "generated": ISO datetime,
  "concepts": [ {
    "id": "ecoskos:0000003", "iri": "https://w3id.org/ecoskos/ECOSKOS_0000003",
    "label": str, "alt_labels": [str], "definition": str, "scope_note": str|null,
    "status": "proposed"|"submitted"|"accepted"|"deprecated"|"rejected",
    "deprecated": bool, "replaced_by": IRI|null,
    "broader": [IRI], "exact_match": [IRI], "close_match": [IRI], "broad_match": [IRI],
    "target_ontology": str|null,
    "linked_issues": [URL],   # vocab-repo term request and/or upstream request
    "created": date, "modified": date|null, "source": str|null } ] }

Lifecycle: proposed -> submitted -> accepted (replaced_by = upstream IRI),
or deprecated (replaced_by = another ecoskos term), or rejected (no replacement).
replaced_by can chain (ecoskos -> ecoskos -> upstream); always resolve to the end.

Interstitial-sentence workflow (where term gaps arise):
source passage -> interstitial sentence (standalone: site, conditions, dose
pulled in) -> controlled-language form -> structured statement whose slots
are filled through node templates (e.g. taxon / quality / process / change).
A gap is a phrase in the interstitial sentence that can't be grounded to a
term for a specific node-template slot.

Invariants for Loom:
- Annotators FLAG gaps; curators MINT. Loom never mints ecoskos IRIs. It imports
  ecoskos releases and sends batched term requests; minting happens in the
  ecoskos repo.
- A gap flag is anchored to (statement, slot, phrase span in the interstitial
  sentence). The interstitial sentence is the context a curator reads, so it
  is stored with the flag (snapshot, not only a reference).
- Flags come from people or from the LLM grounding step. Both use the same
  record, with `origin` set. LLM output never creates terms or proposals
  silently.
- Loom pins an ecoskos version (settings) and records which version each
  statement was grounded against.
- Concepts are never deleted. A concept missing from a newer release is an
  import error.
- Statements are never silently rewritten. Resolving a gap or replacing a
  deprecated term is a logged, reversible action that keeps the original
  value.
- Annotators are undergraduates. Flagging must be one click with no form and
  no SKOS jargon. Detailed modelling decisions belong to curators and node
  templates, not annotators.
- Existing ontology-term behaviour must keep working unchanged.

## Repo layout

```
loom/
  manage.py
  pyproject.toml
  loom/                       # project config (settings/, urls.py, asgi/wsgi)
  apps/
    warp/                     # pins, upgrade report, system checks, `manage.py warp`
      core/                   #   framework-free WARP core (see above)
    annotation/               # manual WARP workflow
    interstitial/             # interstitial sentences workflow
      engine/                 #   framework-free workflow; research/ = CLI + research tools
    documents/                # Document text (docling), TextSpan, reader
    projects/                 # Project, membership, Assignment, WorkSession, jobs, policies
    audit/                    # AuditEvent, emit()
    accounts/                 # users
  config/
    warp/                     # registry.yaml, loom_hints.yaml, snapshots/<commit>/
    interstitial/             # model endpoints and profiles
  static/js/                  # span-select.js, warp-form.js, term-lookup.js, graph-preview.js ...
  templates/
  tests/                      # tests/warp: boundaries, derived facts, contract, pins
  docs/                       # mkdocs site; docs/history: the CAMO era
```

## Commands

```bash
# Environment
make dev                                  # or: docker compose up
# Blocking checks need a running Postgres and env vars (SECRET_KEY, DB_HOST,
# DB_NAME, DB_USER, DB_PASSWORD). validate.sh sets these to match CI.

# Projects & references
python manage.py create_project "Grassland Map" --admin <user>
python manage.py import_ris <project_id> refs.ris        # bibliographic records, PDF optional
python manage.py attach_pdf <document_id> paper.pdf
python manage.py convert_documents --project <id>        # queue docling conversions

# WARP releases
python manage.py warp acquire --revision <tag>
python manage.py warp approve <commit> [--default]
python manage.py warp list|verify|show|groups
python manage.py warp contract [--scripts]               # every group gets a form, binds, checks, round-trips

# ecoskos releases (prototype terms; minted in the ecoskos repo, never here)
python manage.py import_ecoskos --source <path-or-URL> --user <user> [--activate] [--dry-run]
python manage.py ecoskos_sync [--apply --user <user>]       # after a release: minted requests, replacements
python manage.py ecoskos_sync --curies [--apply --user <user>]  # TODO:ecoskos-N placeholders -> ecoskos: CURIEs (--revert <run>)
python manage.py convert_legacy_gaps [--apply|--revert]     # stored plain-text values -> gap flags

# The worker: document conversion, interstitial steps, whole-set WARP checks
python manage.py process_jobs --watch                    # docker: the worker service

# Interstitial engine tools (each takes its own arguments)
python manage.py interstitial warp_cli --help
python manage.py import_llm_endpoints                    # copy web_models.yaml into LLM endpoints

# Quality: single source of truth, mirrors .github/workflows/ci.yml
./validate.sh
pytest -m slow                                           # tests that run WARP's scripts for real
```

`./validate.sh` runs, as **blocking** gates: the spaCy model check, `ruff
check`, `black --check`, the migration-drift check, the Django `--deploy`
check (`--fail-level WARNING`, `loom.settings.prod`), `mkdocs build --strict`,
`mypy apps/ loom/` (pinned in the `dev` extra), and `pytest` with a
**coverage floor of 85%**. It runs `pip-audit` as **advisory**
(non-blocking), matching CI. Install `.[dev,nlp,docs]` to run it.

---

## Conventions

- **Forms come from WARP.** To add a field to the annotation UI, add the slot
  in WARP; to change how it is drawn, add a hint to `loom_hints.yaml`. Do not
  write a Django form class for WARP content.
- **Validation is WARP's job.** Binding refuses what the release does not
  allow; LinkML and WARP's scripts do the rest. Surface their messages mapped
  to the statement or field; don't reimplement WARP's checks in Python.
- **Every write goes through a service layer** (`apps/annotation/services.py`,
  `apps/interstitial/services.py`), which emits an `AuditEvent`. No direct ORM
  writes to annotation rows from views.
- **Status lifecycle for statements:** `draft → complete → reviewed → gold`.
  The annotator marks a statement complete only when its current check
  passes; editing it, or a node it uses, makes it a draft again; reviewers
  move it on or send it back.
- **Spans are first-class.** A statement or node carries the spans it was
  made from, as offsets into the document's `DocumentText`. Never discard
  offsets.
- **Reproducibility on export:** the WARP commit and schema version, the
  identity rule, the exporter version and the SHA-256 of the output.
- **Statement IDs follow the identity rule** (`warp-tool-identity/2`): paper,
  annotation (`assignment-<pk>`), unit and handle, so two annotators of one
  paper never collide.
- **Time is active engagement, not wall clock.** A `WorkSession` accrues only
  while the tab is visible and the annotator is active (heartbeat + idle
  pause). Never report tab-open time as labour. This is the human baseline
  for the model-savings question, so the measure must be defensible.

## What Loom is NOT

- Not the observational data graph, and not a GloBI ingestion path.
- Not an automated extractor that writes statements. Models propose; people
  verify, accept and review.
- Not the expert-elicitation / construct-validity instrument (that's the
  separate React author-validation tool). Loom is for annotators; ecologists
  judge validity elsewhere.
- Not a WARP editor. WARP is changed in its own repository and reaches Loom
  as an approved release.

## Working with AI on this repo

- Before changing forms, checks or export, re-read "The one defining
  constraint." If a change names a predicate group, it's wrong.
- Don't introduce a JS build step. JS stays as plain modules in `static/js/`.
- Keep diffs minimal and within existing structures. Prefer a hint, or a
  generic change in `apps/warp/core`, over a new code path.
- Ask before changing: the storage model (JSONB → columns), the span offset
  model (docling `DocumentText`), the identity rule, the registry format, the
  hints format, or the frame list in `policy.py`. These are load-bearing.

# EcoWeaver AI development layer

Before making changes:
1. Read `.ecoweaver/index.md`.
2. Read the relevant `.ecoweaver/` file for the task.
3. Summarize the intended change before editing.
4. Prefer small, reviewable changes.
5. Run focused checks before broad checks.

Before finishing any task:
- Auto-fix formatting first: `ruff check --fix .` and `black .`.
- Then run the single quality gate: `./validate.sh` (mirrors CI: ruff, black,
  migration drift, deploy check, docs build, mypy, and pytest with the 85%
  coverage floor; runs pip-audit as advisory). This is the source of truth; do
  not re-enumerate individual checks that can drift from it.
- If `pre-commit` or `bandit` is configured for the repo, run it as well.
- Do not report a task complete while `./validate.sh` is red, or with any
  outstanding lint or format errors.
- If a required tool is not installed, say so and provide the install command;
  do not skip silently.

Always preserve:
- provenance
- schema validity
- human reviewability
- research reproducibility
- compatibility with existing data unless explicitly asked otherwise
- input validation at system boundaries
- authentication and authorization at the correct layer

Never:
- invent ontology terms
- modify generated files directly unless the source generator is also updated
- change database migrations casually
- remove provenance, evidence, or citation fields
- weaken validation merely to make tests pass
- introduce new dependencies without explaining why
- store secrets in source code, log output, or HTTP responses
- use `shell=True` with user-derived input
- remove accessibility attributes or suppress focus indicators
- use `# noqa`, `# type: ignore`, or inline lint suppressions without a documented reason
- disable lint rules globally to make a task pass
- skip linting because the change is "small"

For LinkML/schema work, read `.ecoweaver/linkml.md`.
For ontology or controlled-vocabulary work, read `.ecoweaver/ontology.md`.
For tests, read `.ecoweaver/testing.md`.
For linting commands and workflow, read the `lint` skill or `.ecoweaver/style.md`.
For security, read `.ecoweaver/security.md`.
For web UI work, read `.ecoweaver/accessibility.md`.
For publication-quality cleanup, read `.ecoweaver/publication.md`.
For pre-merge review, read `.ecoweaver/review.md`.
