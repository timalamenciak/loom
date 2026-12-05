# Changelog

All notable changes to Loom are documented here. The project follows
Semantic Versioning. Application versions are independent of WARP releases,
which are pinned per project.

---

## [Unreleased]

### Prototype terms as `ecoskos:` CURIEs

WARP 711ae33 (the merge of WARP's ecoskos branch; untagged, approved and now
the registry default) declares the `ecoskos:` prefix and allows it in every
node template variable except taxa and assemblage membership. Where an
annotation's release declares the prefix and the slot takes it, the term
picker writes a prototype term as `ecoskos:NNNNNNN`; elsewhere it keeps the
`TODO:ecoskos-NNNNNNN` placeholder. `ecoskos_sync --curies` rewrites
placeholders stored earlier, as a logged run (`ReplacementRun.kind`
`curies`, migration `ecoskos.0005`) that `--revert` undoes; the rewrite
changes notation only, so statements keep their status. Exports say in their
header and audit event whether the WARP release declares the prefix.

### Term requests match the ecoskos repository

`config/ecoskos/new-term.yaml` now mirrors the repository's actual issue
form (field labels, the `new term` label, `[term]` titles) and the arguments
of `scripts/ecoskos.py new` (`--target`, `--alt`, and the required
`--creator`). A new source, `orcid`, sends the requester's ORCID iD; when
none is on record, the exported shell file asks for `ECOSKOS_ORCID`.

### Gap clusters without spaCy

Without the `nlp` extra (as in CI), the plural rule turned "biomasses" into
"biomasse", so phrases spaCy treats alike fell into separate clusters. The
rule now strips `-es` after `ss`, `sh`, `ch`, `x` and `zz`.

### Returned work shows the reviewer's note

When a reviewer returns an assignment, the annotator now sees who returned it
and their **Note to the annotator** in **My queue** and at the top of the
paper, in both workflows, until they submit again. The note is read from the
audit log, where it was already recorded; no migration.

### Starting an interstitial paper again

**Start again** on the interstitial page starts the paper again from its PDF,
so an annotator can choose another predicate group, heading method or
sections after sentences were generated (previously the page said to upload
the PDF again, which Loom has no control for). The old paper is detached from
the assignment and kept, not deleted; the change is audited as
`interstitial.paper.restart`.

### Development and CI

- New extras: `nlp` (spaCy 3.7 with `en_core_web_sm` 3.7.1, pinned together
  because model 3.8 parses terse sentences differently and fails the parser
  tests) and `docs` (MkDocs). The `interstitial` extra pins the same spaCy.
  CI installs `.[dev,nlp,docs]`, so the linguistic-layer tests run there
  instead of skipping, and builds the documentation with
  `mkdocs build --strict`; `./validate.sh` does both and names the missing
  install when the model is absent.
- Tests for the research command line, the work-session heartbeat, member
  removal and PDF attachment bring coverage back over the 85% floor.
- Removed dead CAMO code from `apps/projects/views.py` (ad-hoc ontology
  registration patterns, the IRR slot list).
- mypy is now a blocking gate in CI and `./validate.sh`, pinned
  (`mypy==2.4.1` in the `dev` extra) with migrations excluded. The 196
  errors it reported were annotation gaps, fixed without suppressions:
  typed report dictionaries, explicit handling of optional values, and
  `SlotView.target` and `WarpSchema.induced_slot` for slots the schema is
  known to have. One behaviour change: a manual supporting record that
  lacks its key is now refused with a reason, as other malformed records
  are, rather than written with an empty id.
- The research command line's `--mock` mode no longer imports from `tests/`
  (it failed in the Docker image, which does not ship them): its canned
  answers moved to `apps/interstitial/engine/research/mock_models.py`, which
  the test fixtures now import, and a boundary test keeps application code
  from importing the tests.

### Documentation split by audience

The documentation is now in two marked parts. **User documentation**
(`docs/user-guide/`) covers both workflows for annotators, with new pages for
reviewers (`reviewing.md`) and project admins and owners
(`project-admin.md`), and a rewritten guide to the interstitial sentences
page, step by step. **Technical documentation** covers operations (now with
the outbound hosts Loom contacts), site administration (WARP releases, model
endpoints, the worker, command-line tools), a new development page, the
architecture and data model, and the interstitial workflow as it runs inside
Loom. The interstitial research docs use Loom's paths and routes; evaluation
track A, whose tooling left with CAMO, moved to `docs/interstitial/history/`.
The in-app **Help** gains a walkthrough of the interstitial workflow, and the
role descriptions on the Members page now say that reviewers, not only
admins, mark statements gold.

### Project dashboard and bulk assignment

A project admin's project page shows every document by stage (needs review,
in progress, unassigned, reviewed) with filters, search by title, author or
annotator, and bookmarkable filtered views. Selecting documents opens a bar
to assign them to several people at once, with an optional workflow for all
of them. Project settings, the interstitial workflow and the WARP release are
changed only by the project's owner (its creator) or a superuser.

### Bibliographic records from Crossref

Once an uploaded PDF is converted, Loom looks the article up in Crossref (by
its DOI, or its printed title) and replaces the upload's title, authors,
year, journal and DOI with the fields Crossref establishes. RIS records keep
their own. `manage.py fill_bibliography` applies the lookup to uploads
converted before it existed.

### Archive command for the move to WARP-only Loom

`manage.py dump_camo_archive <outdir>` writes every CAMO graph as YAML (with
its annotator, document, schema version and edge statuses), every loaded
schema version, and every legacy CAMO interstitial paper with its working
files, plus a SHA-256 manifest. Nothing is validated, so graphs that no longer
fit their schema are archived too. Run it on this release before upgrading to
WARP-only Loom, which drops CAMO-era data; the procedure is in
`docs/upgrade-to-warp.md`. The command ships only in the `camo-final` release:
the removal of the CAMO apps below takes it away again.

### WARP core moved to `apps/warp`

The parts of the interstitial engine that are about WARP rather than about
models now live in `apps/warp/core`: the snapshot, the schema adapter,
fragments, identifiers and term lookup, assembly, validation and the worker
that runs WARP's scripts. The pin and its snapshots moved from
`config/interstitial/` to `config/warp/` (`snapshots/` replaces
`warp_snapshots/`; move an acquired snapshot or acquire it again). The
snapshot tools are now `manage.py warp acquire|verify|show|groups|digest|inspect`,
replacing `manage.py interstitial warp_snapshot` and `warp_adapter`.
`$WARP_CONFIG_DIR` replaces `$INTERSTITIAL_CONFIG_DIR` for the pin. No version
of any rule changed, so no paper goes stale.

### Predicate groups read from WARP, not named in code

What used to be per-group lists in Loom is now read from the pinned release:
the supporting record lists (sites, strategies, criteria sets, study
results), the links between statements, which groups' statements are verdicts
(criteria), and the group a fragment list belongs to on the review page.
WARP's derivation and check scripts run in the order the release declares
(`warp_derivation` / `warp_checks` on StatementSet), or, for releases that do
not declare it yet, the order in the new `config/warp/loom_hints.yaml`.
Fits are unchanged except the wording of two refusals (a criteria set missing
a required slot, a criteria statement without an established criteria set).
An assembled StatementSet now lists its collections in the schema's order.

### Interstitial workflow is WARP-only

The CAMO side of the interstitial workflow is gone: the CAMO annotation mode
and its prompts, `schema_test`, `camo_digest`, the EcoSKOS `vocab_helper`,
`migrate_camo`, the CAMO controlled-language adapter, evaluation track A
(`warp_eval freeze|fit|compare|subset|camo-run`, `warp_cli fit-run`) and the
CAMO result and round-trip views on the review page. `extract_findings` is no
longer a command; what remains of it is the PDF conversion and section helpers
the WARP path uses. The WARP vocabulary tool is now
`manage.py interstitial warp_vocab` (was `vocab_helper warp`).

Papers saved in the CAMO era (no review-state format) are refused with a
pointer to `docs/upgrade-to-warp.md` (HTTP 410 on the review API), and an
annotation in the old shape reads as stale. Migration
`interstitial.0002_drop_camo_era_papers` deletes those rows; it refuses to run
while any exist unless `LOOM_CAMO_DATA_ARCHIVED=1` is set, so archive them
first with `dump_camo_archive`. `manage.py interstitial prune_paper_dirs
[--delete]` then removes paper directories no row owns. The source-document
lookup no longer asks a model for study-level fields
(`source-document/2`).

### One docling text per document, shared by both workflows

- **`documents.DocumentText`.** Holds a document's canonical text: one
  docling conversion per heading mode, the characters every span and
  interstitial passage offset indexes. It replaces `Document.canonical_text`,
  `page_map` and `canonical_markdown`, and the pdfplumber extraction.
- **Conversion is queued, not run in the request.** Uploading or attaching a
  PDF (also through a RIS bundle or `attach_pdf`) queues it. The job worker
  converts it with docling. The reader shows "Preparing the text…" until it
  is ready.
  - An abstract-only document's text is its abstract, made at once.
  - `manage.py convert_documents --project <id>` queues a project's
    documents.
  - `extract_text` and `extract_markdown` are gone, along with `.md`
    sidecars in RIS bundles.
- **Interstitial papers share the document's conversion.** A convert step
  starts from the document's conversion when there is one, and leaves its own
  for the document when there is none. Migration `interstitial.0003` adopts
  existing papers' conversions.
- **The worker is `manage.py process_jobs`.** It handles document conversions
  and interstitial steps, taking the queues in turn; apps register theirs in
  `apps/projects/jobs.py`. `process_interstitial_jobs` still works.
  - Docker: the dev `interstitial-worker` service runs `process_jobs`.
  - `docker-compose.prod.yml` gains the `worker` service it lacked, and gets
    back the top-level `volumes:` key that the CAMO removal dropped.

**Upgrade.** Run `migrate`. Then run
`manage.py convert_documents --project <id>` for projects whose PDFs should
be converted ahead of use; otherwise opening a document asks for its text.

### Workbooks for hand annotations

"Workbook" on the annotation page downloads the annotation as an Excel
workbook. While the annotation is empty, it is a blank template. "Import
workbook" uploads one back.

- **Layout comes from the WARP release** (`apps/warp/core/excel.py`), so a
  new predicate group gets its own sheet with no code. There is:
  - a sheet for nodes, with template variables as `var:<name>` columns;
  - a sheet for each supporting collection;
  - a sheet for each group;
  - a child sheet for each repeatable inlined slot (comparators, evidence
    lines);
  - a README sheet carrying the format and the WARP commit.

  Headers mark the required columns and describe each one. Enum columns get
  drop-downs.
- **Importing shows a preview first.** Every row is checked the way its form
  would check it, and each passage must be found in the paper. Nothing is
  written unless every row passes, and then it is all written at once.
  - A row whose handle the annotation already has is updated.
  - Any other row is added, and references between rows follow it.
  - Imported statements start as drafts.
  - A reviewed or gold statement is not overwritten.

  The import is audited with the workbook's SHA-256.
- **Passage search** used by imports and the reader is now
  `documents.services.find_passage`. It tolerates ligatures, curly quotes,
  dashes and spacing. Its last fallback used to return offsets into the
  normalised text; it now returns offsets into the paper's own text.
- The contract gains step 4: every group's minimal annotation round-trips
  through a workbook.

### Graph preview of a hand annotation

"Show graph" on the annotation page and the review page draws the
annotation's nodes, with each statement as an arrow from its subject to its
object. Arrows are coloured by predicate group and dashed while the
statement is a draft. An object that is a value rather than a node gets its
own box. The drawing is built from the stored annotation
(`apps/annotation/graph.py`), so it needs no worker. `graph-preview.js` and
its vendored vis-network are kept.

### Review and export of hand annotations (manual workflow, part 3)

- **WARP's checks of the whole annotation.** "Run WARP's checks" queues a job
  for the worker (`process_jobs`, queue `annotation`). It assembles every
  statement that passes its own check, runs WARP's derivation and check
  scripts on the result, and has WARP render each statement. The page shows
  the outcome by statement, says when the statements have changed since the
  check, and shows each statement's WARP sentence along with anything the
  sentence leaves out. Submitting queues the check too.
- **Submitting.** The annotator submits for review. Unfinished or failing
  statements don't block submission; they are recorded for the reviewer.
- **Review page.** For each annotator of a document, it shows each statement
  with WARP's sentence, its quoted passages and its problems. Reviewers mark
  statements reviewed, adjudicate them as gold, or send them back to draft.
  They then mark the annotation reviewed, or return it with a note.
- **Download StatementSet.** Downloads the complete, reviewed and gold
  statements, or the gold ones only. A StatementSet is offered only if
  exactly what is written passes WARP's checks; otherwise every reason is
  listed. The audit log records the file's SHA-256, the WARP commit, the
  schema version and the exporter version.
- **`loom_hints.yaml` `prominent`.** Lists slots shown beside the required
  ones instead of under "More fields". It is set to `scope` and `modality`,
  because WARP puts a statement's claim into its sentence only once the
  statement has a scope.

### Annotating by hand on WARP (manual workflow, part 2)

Manual assignments open the WARP annotation page again, in place of the
"being rebuilt" page.

- **The page.** The document's converted text sits beside a panel of the
  annotation's statements, nodes and supporting records. Select a passage,
  choose "Use this passage", then start a statement of any group of the
  project's WARP release, or a node. Until the text is converted, the page
  says so and reloads.
- **Forms come from the release.** Required fields are shown first and the
  rest are folded. Repeatable fields add and remove rows. References offer
  the annotation's nodes, statements and records. Each statement is checked
  on save, and the problems are listed. It can be marked complete only when
  its check passes; editing a complete statement, or a node it uses, makes it
  a draft again.
- **Nodes from templates.** Choosing one of WARP's node templates asks for
  each of its variables, sets the entity type, and names the node from the
  template's pattern when the name is left blank.
- **Term lookup.** It searches WARP's own register first, then online
  sources (OLS, Wikidata, ELMO). Terms a field cannot take are shown with the
  reason and cannot be chosen. A `TODO:label` placeholder is always accepted,
  so a missing network never blocks work.
- **Storage** (`apps/annotation`). `AnnotationSet`, `Node`,
  `SupportingRecord` and `Statement` hold WARP records as JSON. Every change
  goes through `services.py` and is audited.
- `span-select.js` announces new spans (`loom:span-created`) instead of
  driving the CAMO excerpt bin, which is removed.

### Forms and hand annotations from WARP (manual workflow, part 1)

The groundwork for annotating by hand on WARP. These modules have no UI yet;
the manual workflow still shows its "being rebuilt" page.

- **`apps/warp/core/formspec.py`.** A form spec for any WARP class, read from
  the schema:
  - a widget per authorable slot, each enum's values and its allowed term
    prefixes;
  - a slot's pattern, and a class's "one of these is required";
  - nested fieldsets.

  `statement_form` asks the judgement slots only of a group whose statements
  are verdicts. Widgets can be overridden in `loom_hints.yaml` (`widgets`).
- **`binding.py`.** Turns posted form data (`slot__0__child` keys) back into a
  record, refusing what the release does not allow: values outside an enum,
  disallowed prefixes, unknown handles, broken patterns, missing required
  slots. `flatten` prefills a form.
- **`warp_fragment.build_manual_fragment`.** Builds a fragment from a hand
  annotation, with the person as the annotator. It shares `finish_statement`
  (ids, text, spans, source, contributions) with the interstitial fitter, and
  refuses a handle that is already in use.
- **Assembly** takes `person=` instead of a model. The person becomes
  `warp:agent/person/<key>`.
- **`manage.py warp contract [--scripts]`** (`apps/warp/core/contract.py`,
  `tests/warp/test_contract.py`). Checks that every group of a release:
  - gets a form;
  - binds a minimal annotation back to itself;
  - builds a clean fragment that LinkML accepts;
  - with `--scripts`, passes WARP's frame-level checks and renders.

  A group that meets the contract needs no Loom code.

### Statement IDs name the annotation; topics come from WARP

**Every existing interstitial fit reads as stale after this release.**
Re-annotate a paper to refresh its fits.

- **Identity rule `warp-tool-identity/2`.** IDs minted from a finding now
  carry the annotation they were made in, so two annotators of one paper never
  share an ID for different claims:
  - statements: `warp:statement/<paper>/<annotation>/<finding>-s<n>`;
  - study results: `warp:result/...`, with the same segment;
  - sites and strategy-local nodes.

  For an interstitial paper the segment is `p-<first 12 of its id>`, one per
  assignment. Assembly reruns from scratch, so a paper's next assembly or
  export uses the new IDs.
- **Prompt `warp-mode/4` (extractor `warp-extract/3`).** A sentence's topics
  are the paper's WARP release's predicate groups plus `other`, listed in the
  extraction prompt, replacing the fixed list (`cause_effect`, ...). Because
  the prompt version changed, existing fits read as stale.
- **Frame policy.** The grounding targets outside node templates (a
  statement's `place`, a quantity's `unit`) are now frame policy. Tests check
  that every snapshot declares them.

### Approved WARP releases, pinned per project

`config/warp/registry.yaml` (format `warp-registry/1`) replaces
`warp_dependency.yaml`. It lists the WARP releases an admin approved and names
the default one.

- **Approving a release.** `manage.py warp approve <commit> [--default]`
  checks the acquired snapshot. It verifies the files, checks WARP's
  requirements against this environment, and opens the schema as Loom uses
  it (derivation and check plans, hints). It then records the release's
  facts: schema and CAMO versions, the upstream commits from UPSTREAM.md, the
  groups and the rule versions. It prints how they differ from the default.
- **Loading checks the approval.** Every load checks the snapshot against
  those facts. `warp acquire --pin` is gone: acquire, then approve. `warp
  list` shows the approved releases; `warp verify --all` checks every one.
  The configured acquisition path is now a WARP checkout beside Loom
  (`../../../warp`), after `$WARP_CHECKOUT`.
- **Each project pins a release.** `Project.warp_commit` is set from the
  default when the project is made; migration `projects.0004` pins existing
  projects. The owner moves it on *Settings → WARP release*, after reading an
  upgrade report: groups added and removed, papers whose group the new
  release lacks, and whether the project's default group survives. The move
  is audited (`project.warp.upgrade`).
- **Papers stay on their release.** New interstitial papers use the
  project's release. A paper keeps the release it was made against, and the
  review service loads that release for it. The page's group list is the
  paper's release's.
- **Checks.** System checks report an unreadable registry (`warp.E001`), no
  default or an unacquired default (`warp.W001`, `W002`), and projects pinned
  to an unapproved or unacquired release (`warp.E002`, `W003`).
- **Workers.** At most `WARP_MAX_WORKERS` (default 2) persistent WARP worker
  processes run at once, least recently used closed first. A worker asked for
  by path no longer collapses every path onto one worker.

### CI runs the WARP tests

CI now checks out WARP, acquires every approved release (cached by the
registry) and verifies the snapshots before the tests, so the tests that need
a release run instead of skipping; `validate.sh` verifies the local snapshots
the same way. A nightly job, also runnable by hand, runs `pytest -m slow`,
the tests that call WARP's scripts. `warp acquire --revision <commit>` of an
approved commit now acquires it as that release: its tag is checked and its
known limitations are recorded in the manifest.

### Documentation for WARP-only Loom

The README, CONTRIBUTING, CITATION.cff, the annotator guide, the admin guide,
the architecture and data model pages, operations and the in-app help now
describe Loom as it is: WARP statements, nodes from node templates, supporting
records, per-project releases and how to approve and move between them, the
worker, workbooks and the interstitial workflow as Loom serves it. The
annotator guide gains pages on statements, supporting records, workbooks and
the interstitial workflow; the CAMO-era guides (edges, the source document,
causal claims) are gone. CAMO-era plans, reviews and references moved to
`docs/history/`; the stand-alone interstitial server's guide moved to
`docs/interstitial/history/`.

### Approving a WARP release runs the contract

`manage.py warp approve` now refuses a release on which any predicate group
breaks the contract (its form builds, a minimal statement binds through it
and passes its check), as well as on unresolved script plans or stale hints
as before. `warp contract --scripts` remains the slower check with WARP's
own scripts.

### Hand annotations move with their project's WARP release

Moving a project to another approved release now takes its manual
annotations with it: each one still open for editing whose nodes, records
and statements all bind against the new release moves, every statement is
checked again, and WARP's checks of the whole annotation are queued
(`annotation.release.move` in the audit log). Statuses stay; an export still
refuses a statement that no longer passes. Submitted work, and annotations
with something the new release refuses, keep the release they were made on;
the upgrade report on the project's WARP page lists them with the reasons.

### CAMO apps removed

**Upgrading drops data.** Archive first on `camo-final`; see
`docs/upgrade-to-warp.md`.

- **Apps:** `schemas`, `ontology`, `export` and `llm` are gone, with the CAMO
  graph editor, its models (`CausalGraph`, `Node`, `Edge`), IRR export, the
  schema update banner, the form builder, hidden slots, the ontology status
  page and the LLM proposal seam. `config/schema/`, `config/loom_ui.yaml`,
  `config/ontologies.yaml`, the `ontology-worker` service and the `pronto`
  dependency go with them.
- **Settings removed:** `LLM_PROPOSALS_ENABLED`, `CAMO_SCHEMA_GITHUB_REPO`,
  `GEONAMES_USERNAME`, `LOOM_IMPORT_PLAN_TTL_SECONDS` and the schema,
  ontology and graph-import upload limits.
- **Projects:** a project no longer pins a schema or an ontology snapshot.
  Its settings page holds only its name and description.
- **Workflows:** the `graph` workflow is now `manual` (manual WARP
  annotation). Until the WARP editor lands, a manual assignment opens a
  "being rebuilt" page.
- **Spans:** text spans no longer link to nodes or edges.
- **Migrations:** each kept app's migrations are squashed into
  `0001_squashed_warp`. A database must have applied all the old ones first;
  check `projects.E001` names any that are missing.
  - `projects.0002_drop_camo_data` drops the removed apps' tables and columns
    and every text span. It refuses to run while graphs, nodes, edges or spans
    exist, unless `LOOM_CAMO_DATA_ARCHIVED=1` is set.
  - `projects.0003_workflow_manual` moves graph assignments to `manual`,
    resets them to *assigned*, keeps their work sessions, and writes each
    previous status to the audit log.

## [1.1.0] — 2026-08-28

### Submission never blocked by validation errors

Final submission (**Submit for review**) now always succeeds for the
annotator — a graph that fails LinkML validation against its pinned schema no
longer blocks submission or surfaces raw schema-validation text, which was
unreadable to annotators unfamiliar with LinkML. The assignment still records
the outcome (`Assignment.has_validation_issues`, `validation_issues`) and
reviewers/admins see a **⚠ Flagged** badge on the project document table and
the review page, with the underlying messages available there for follow-up.

### Free-text excerpts and inline excerpt correction

Annotators can pin a manually typed passage as an excerpt bin entry with no
in-document position, alongside PDF/canonical-text highlights, and correct
imperfect extracted text in place from the excerpt bin. A canonical-text or
markdown excerpt keeps its offsets anchored to the original highlight — an
edit there must preserve the highlighted length, since the schema exports
that span's `start_char`/`end_char` alongside its text — while a free-text
excerpt's offsets track its edited length. Reviewers viewing another
annotator's excerpt bin can still jump to a highlight's position in the
document without edit rights.

### Bulk import/export (Excel and YAML)

A graph's Export page now offers Excel (`.xlsx`) download alongside the
existing YAML download, and a web-based bulk **Import / override** flow for
both the project admin and the document's assigned annotator (while their
assignment is editable). Rows upsert by `node_id`/`edge_id` — a matching id
updates the existing row, a new id creates one — with an optional "replace
rows missing from this file" full-sync mode that deletes anything the
upload doesn't mention. Import is a two-step upload → preview (per-row
diff, zero writes) → apply flow; a stashed preview expires after
`LOOM_IMPORT_PLAN_TTL_MIN` minutes (default 15).

Column discovery, per-row validation, and writes all route through the same
schema-driven machinery the live annotation form uses (`bind_form_data`
against the graph's pinned `SchemaView`, `apps/annotation/services.py`'s
create/update functions) — the importer never hardcodes a CAMO slot name,
and every write still emits the normal `AuditEvent` trail plus one wrapping
`graph.import` event per applied import.

CLI equivalents: `export_import_template` (write a blank, schema-driven
template) and `import_nodes_edges` (`--apply`/`--full-sync`), both thin
wrappers over the same core the web views use. See
[`docs/roadmap/v1.1.0-excel-import.md`](docs/roadmap/v1.1.0-excel-import.md)
for the design and [the admin guide](docs/admin-guide.md#bulk-import-and-export)
for usage.

---

## [1.0.0] — 2026-07-11

Schema/ontology administration UI, an LLM pre-annotation seam with few-shot
examples and acceptance-rate metrics, and a release-hardening pass covering
end-to-end schema-agnosticism testing, a security review, N+1 query fixes,
admin/annotator documentation, a production Docker Compose stack, and a
pre-upgrade readiness check.

### Schema administration and form builder

**Schema upload and activation.** Staff can upload a LinkML YAML file
(`.yaml`/`.yml`, size-limited, parse-validated) as a new `SchemaVersion` and
activate it; exactly one schema is active at a time, and existing graphs stay
pinned to whichever version they were created under.

**Form builder.** A drag-and-drop editor (`SchemaUIConfig`, keyed to
`(schema_version, project)`) lets a project admin regroup slots into layers,
hide fields, override widgets, set help text, and map each slot to its
ontology autocomplete source(s) — all without touching the LinkML file or
`config/loom_ui.yaml`. Config exports/imports as YAML.

**Upstream update checks.** `check_all_updates` (and a periodic background
trigger) compares the active schema and loaded ontologies against upstream
CAMO releases; staff see a dismissible banner and can view a diff and apply
an update from the UI or `update_schema`/management commands.

### Ontology manager

Staff-only ontology management UI (`/ontology/manage/`): upload an
`.obo`/`.owl`/`.yaml`/`.yml` source directly (extension-allowlisted,
size-limited, and — for `.obo` — checked for a `format-version:` header
before parsing), browse and search what actually loaded, reload a release
from its source URL, or delete one. Project admins can additionally request
project-scoped ontology loads, processed asynchronously by
`process_ontology_loads --watch` and surfaced as live status in project
settings.

### LLM proposal seam (off by default, per project)

**`ProposerConfig` and `ClaudeProposer`.** Each project independently opts in
via its own `ProposerConfig` — model choice, a *named* environment variable
holding the API key (never the key itself), a manual-or-on-assignment
trigger, and a cap on proposals per document. `ClaudeProposer` builds its
system prompt entirely from the active schema's `form_spec()` — no CAMO slot
name is hardcoded — and returns `([], [])` on any API error or malformed
response rather than raising.

**Few-shot examples.** A project admin selects from that project's own
`complete`/`gold` edges as worked examples (`FewShotExample`, with an
optional label and display order); `ClaudeProposer` prepends them to the
prompt as alternating user/assistant turns, capped at `max_shots`.

**Review queue.** Proposals land as `origin=llm_proposed`, `status=draft`
edges — inert until a human acts. The review queue lets an assigned
annotator or project admin accept (advances to `complete` under their name),
edit-then-accept (opens the normal annotation workspace), or reject (deletes
the draft). Nothing but that explicit human action ever promotes a proposal.

**Acceptance-rate metrics.** Every proposal's outcome (`ProposalOutcome`) is
recorded automatically on accept/reject — accepted/rejected timestamps, edit
distance between what was proposed and what was ultimately accepted, and
time-to-review. A project admin's metrics dashboard shows acceptance rate, a
per-document accepted/rejected breakdown, and average edit distance/review
time. `ProposalOutcome` intentionally survives edge deletion (`SET_NULL`, not
`CASCADE`) so a rejected proposal's outcome isn't lost the instant it's
rejected.

### Release hardening

**Schema-agnosticism end-to-end test.** A single Django `TestClient` test
walks the complete annotator journey — schema upload/activation, ontology
upload, project/document/assignment setup, annotation, export, and LinkML
validation — against a hand-written, non-CAMO-vocabulary LinkML schema
(`tests/fixtures/toy_schema.yaml`), proving the pipeline is driven by the
active schema rather than hardcoded CAMO field names.

**Security review.** Fixed a stored-XSS gap where Markdown rendered from
`canonical_markdown` (settable via an uploaded ZIP bundle's `.md` sidecar)
was marked safe with no sanitization; now sanitized with `nh3` before
`mark_safe()`. Added extension/size validation to schema and ontology
uploads (`LOOM_MAX_SCHEMA_UPLOAD_MB`, `LOOM_MAX_ONTOLOGY_UPLOAD_MB`, both
default 1024MB). Converted a hand-written `<script type="application/json">`
block in the form builder to Django's `json_script` filter. Full findings in
`docs/security-review-v1.0.md`.

**Query-count fixes.** Fixed an N+1 in `serialize_graph()` (one query per
edge for grounding spans — now `prefetch_related`) and redundant
`Project`/`SchemaVersion` refetches on the annotation page load (now
`select_related`). Full findings in `docs/performance-review-v1.0.md`.

**Documentation.** Added `docs/admin-guide.md` (schema/ontology/form-builder/
LLM administration) and `docs/annotator-guide.md` (reviewing LLM proposals;
links to the existing multi-page annotator workflow guide for everything
else), and `docs/migration-v0-to-v1.md` for upgrading a v0.x deployment.

**Production Docker Compose.** `docker-compose.prod.yml` adds a `cache`
(Redis) service and a `django-redis` cache backend in `loom.settings.prod`,
replacing the default per-process cache so the schema/ontology update-check
debounce is actually shared across gunicorn workers. Verified end-to-end
(`docker compose -f docker-compose.prod.yml up`): `db`, `cache`, `migrate`,
`web`, and `ontology-worker` all start and reach a healthy state, including a
live Redis round-trip from inside the running container.

**Migration readiness.** `scripts/check_migration_readiness.py` checks that
an active `SchemaVersion` and at least one `OntologySnapshot` exist, that no
`Node`/`Edge` references a graph with a missing `schema_version`, and that
every existing `CausalGraph` still exports without LinkML validation errors
— exits 0 if every check passes, 1 with descriptive messages otherwise. The
`validate_graph` management command gained an `--all` flag sharing the same
underlying check.

> **Known issue carried into this release:** `apps/export/serializer.py`
> emits a few bookkeeping keys (`node_id`, `edge_id`, `id`, `annotator`, a
> graph-level `source_document`) that the *current* CAMO schema no longer
> declares at the class level it's written to, so `validate_graph_data()` can
> fail closed-schema validation for graphs annotated under the current active
> schema. Discovered while building the schema-agnosticism end-to-end test;
> tracked, not fixed, in this release — see `docs/migration-v0-to-v1.md` and
> `docs/performance-review-v1.0.md`.

---

## [0.3.0] — 2026-07-10

First stable release of Loom, the self-hosted annotation workbench for the
Causal Mosaic (CAMO) schema.

### Core annotation workflow

**Two-pane annotation interface.** A resizable split view places the source
document on the left and the annotation sidebar on the right. Annotators drag a
handle to adjust the split to their screen.

**Document views.** The document pane has three switchable views: PDF rendered
page-by-page via PDF.js, extracted plain text with inline span highlights, and
rendered Markdown when available.

**Text span selection.** Selecting any text in the canonical-text or Markdown
view surfaces a floating "Create span" tooltip. Character offsets are computed
by TreeWalker over the live DOM so highlights survive `<mark>` injections and
other inline elements. Spans are stored with `start_char`/`end_char` offsets
into the canonical text and can be linked to any node or edge.

**Schema-driven forms.** Annotation forms for nodes and edges are generated at
runtime from the active CAMO LinkML schema via `linkml-runtime SchemaView`. No
CAMO slot names are hardcoded in Python; when the schema changes, forms follow
automatically.

**CAMO four-layer edge annotation.** The edge form is organised into collapsible
layers defined in `config/loom_ui.yaml`:
- Layer 1 — Claim & Predicate: predicate, claim strength, negated, original sentence
- Layer 2 — Philosophical Account
- Layer 3 — Causal Features: fifteen slots, collapsed by default
- Layer 4 — Evidential Basis: source spans, evidential basis, annotation confidence, notes

**ELMO nodes.** Nodes carry entity type, name, description, taxonomic scope,
measured attribute, and applied-to relationships. The `applied_to` slot uses a
dedicated widget that routes ontology lookups by `entity_type` value (taxon →
Wikidata, management_intervention → ELMO, environmental_process → ENVO, etc.).

**Edge status lifecycle.** Edges follow `draft → complete → reviewed → gold`.
Annotators advance their own edges to `complete`; reviewers and admins can mark
`gold`. Nothing but a human transitions to `complete` or `gold`.

**SourceDocument form.** A dedicated form pre-populated from bibliographic
metadata captures study-level attributes (geographic scope, temporal scope, study
coordinates, sample size, etc.) and stores them once per graph rather than per
edge.

**Study coordinates widget.** A `coordinate_list` widget lets annotators enter
`lat,lng` pairs one at a time, stored as a multivalued nested list. When
`LOOM_GEONAMES_USERNAME` is set, saving a coordinate automatically fills
`study_country` and `study_state_or_province` via GeoNames reverse-geocode.

**Excerpt bin.** Source spans gathered from the document are held in a sidebar
bin before being attached to a node or edge, letting annotators collect
supporting passages from multiple locations before committing.

**Active-time tracking.** A `WorkSession` accrues `active_seconds` only while
the tab is visible and the annotator has interacted within the last 90 seconds
(Page Visibility API + idle threshold). Heartbeats are sent every 15 seconds; a
final keepalive is sent on page unload. `active_seconds`, `idle_seconds`, and
`open_seconds` are stored separately so wall-clock tab-open time is never
reported as labour.

### Project and document management

**Projects with roles.** Projects have three membership roles: `admin`,
`reviewer`, and `annotator`. Admins create projects, manage members, and load
references. Reviewers adjudicate submissions. Annotators see only their queue.

**My Queue dashboard.** A cross-project view shows every assignment an annotator
holds and its current status.

**Per-document assignment.** Admins assign individual documents to annotators.
Each assignment follows its own status workflow:
`assigned → in_progress → submitted → reviewed → returned`.
A reviewer can return an assignment; the annotator picks it back up as
in-progress.

**RIS import.** Bibliographic records can be imported from a `.ris` file via the
web UI or the `import_ris` management command. Records without a PDF are
accepted; the abstract is used as canonical text if no PDF is later attached.

**PDF upload and attachment.** PDFs can be uploaded at import time or attached
later with `attach_pdf`. SHA-256 fingerprints are stored at upload.

**ZIP bundle import.** A ZIP containing a `.ris` file, one or more PDFs, and
optional `.md` Markdown sidecars can be imported in a single web request.
Sidecars produced by `helper-scripts/marker_convert.py` are ingested
automatically.

**Hidden-slot configuration.** Admins can hide specific schema slots from their
project's annotation forms without touching the schema or code.

**Source-document rollup rules.** Admins configure `{slot, source, attribute,
operation}` rules in project settings. The rollup engine in
`apps/annotation/rollup.py` aggregates JSONB attribute values from nodes and
edges into the `SourceDocument` at form-display and export time.

**Time report and IRR export.** Project admins can download a CSV of
active/idle/open seconds per annotator, and a CSV of edge-level inter-rater
metrics.

### Text extraction and Markdown

**pdfplumber extraction (default).** Text is extracted from PDFs using pdfplumber
with `layout=True` for multi-column reading-order preservation. A `page_map` of
`{page, start_char, end_char}` entries is stored so the PDF viewer can scroll to
the page containing any character offset.

**Marker Markdown (optional).** An optional heavy dependency
(`pip install "loom[marker]"`) enables GPU-accelerated PDF-to-Markdown conversion
via Marker. The `helper-scripts/marker_convert.py` script runs on a separate
machine with or without an LLM endpoint for post-processing, producing `.md`
sidecars named after the source PDF. The `extract_markdown` management command
backfills or refreshes `canonical_markdown` for documents already in the
database. When Markdown is present, a third tab appears in the annotation pane
with full syntax rendering and span-selection support.

### Ontology support

**Local ontology index.** OBO/OWL ontologies are loaded into a local
`OntologyTerm` index with trigram (`pg_trgm`) GIN indexes on label and synonyms
for sub-100 ms prefix search. Sources are configured in `config/ontologies.yaml`.

**OntologyRelease and OntologySnapshot.** Each load of an ontology file produces
an immutable `OntologyRelease` content-addressed by the SHA-256 of the source
file and the scope root CURIEs. A project pins an `OntologySnapshot` (a manifest
of releases) so every export is reproducible against the exact ontology state
active when annotation was done.

**Term scoping.** Ontologies can be loaded scoped to a set of root CURIEs plus
descendants (MIREOT pattern), keeping the local index focused without fetching a
full OBO dump.

**Slot-level ontology routing.** `config/loom_ui.yaml` maps each slot to the
ontology prefix(es) or Wikidata live-search configuration appropriate for it.
The autocomplete widget respects these routes and never hardcodes ontology names
in JavaScript.

**Live Wikidata search.** Slots configured with `wikidata_live` perform a
two-step call (wbsearchentities → SPARQL filter against an optional root QID) so
annotators can pick taxa, ecosystems, and other Wikidata entities without
pre-loading a full dump. Terms picked this way are accumulated in a per-project
ad-hoc `OntologyRelease`.

**Free-text fallback and term suggestions.** Slots configured with
`allow_free_text: true` accept unmatched input as free text. Unmatched terms are
logged as `OntologyTermSuggestion` records with `pending` status for curator
review and upstream filing.

**Ad-hoc ontology registration.** Admins can register additional OBO/OWL sources
via the UI without editing `ontologies.yaml`.

**Queued ontology loads.** Large ontology loads run as background jobs tracked
via `OntologyLoadRequest` and `OntologyLoadItem`, keeping the web request
non-blocking. A `process_ontology_loads` management command drives the queue.

### Schema management

**Versioned schema store.** CAMO LinkML YAML files are loaded into a versioned
`SchemaVersion` model (SHA-256 fingerprinted). Only one schema is active at a
time; loading a new version does not drop the old one. Graphs and nodes pin their
schema version at creation.

**Schema update check.** `check_schema_updates` compares on-disk schema files in
`config/schema/` against the database and reports versions not yet loaded.

**UI config validation.** `check_ui_config` cross-references `loom_ui.yaml`
against the active schema and warns about slots referenced in the sidecar that
no longer exist in the schema.

Schemas shipped with this release: CAMO 0.4.0, 0.4.1, 0.4.2, 0.7.1, 0.7.2,
0.7.3, 0.7.4.

### Export and validation

**YAML export.** `export_graph` serializes a `CausalGraph` to a CAMO-compatible
YAML file. Provenance (schema version SHA-256, ontology snapshot SHA-256,
exporter version, output SHA-256, export timestamp) is embedded in every file.

**LinkML validation.** Validation against the pinned schema runs on every export
and on assignment submission. Validation messages are mapped back to the
offending field. Supports both legacy and current LinkML validator APIs and fails
closed when validation is unavailable.

**Rosetta Statements.** Natural-language edge summaries are rendered from the
`rosetta_template` annotation on `PredicateEnum` permissible values and included
in the export view.

**FCM weights.** Signed numeric weights (`sign × strength`) are derived from the
`fcm_sign` annotation on `PredicateEnum` and the `claim_strength` of each edge.
Both Rosetta and FCM rendering operate on the serialized dict, not Django models,
so they are equally available from the web UI and from management commands.

**Schema migration assistant.** `migrate_graph` generates a diff report between a
graph's pinned schema version and a target version, identifying slots that have
been renamed, dropped, or added.

### Audit and reproducibility

**Append-only audit log.** Every create, update, and delete on nodes, edges,
spans, and status transitions emits an `AuditEvent` with actor, timestamp,
action, target type/id, and a JSON diff. No direct ORM writes to graph objects
bypass this log.

**SHA-256 content addressing.** PDF uploads, schema versions, ontology releases,
ontology snapshots, and YAML exports are all content-addressed. Every exported
graph is self-describing: it carries the exact schema version SHA and ontology
snapshot SHA used to produce it.

### Authorization and security

**Assignment-owned graph writes.** Annotators can only mutate their own graphs.
Submitted and reviewed assignments are server-side read-only. Reviewer
adjudication is gated to users with the `reviewer` or `admin` role in the
project.

**Upload validation.** PDF, RIS, and bundle uploads have configurable
service-level size limits. PDF signatures and ZIP expansion, entry count,
encryption status, and compression ratios are checked before processing.

**Container security.** The Docker build uses separate build/runtime stages and a
non-root runtime user. The build context excludes environment files, uploaded
media, Git metadata, caches, and local build artefacts.

### LLM seam (disabled by default)

A pluggable `Proposer` interface in `apps/llm` defines the contract for
LLM-proposed draft nodes and edges. The default implementation is a no-op. The
seam is gated by `LLM_PROPOSALS_ENABLED = False` in settings. When enabled,
proposals land as `origin=llm_proposed` drafts that an annotator must explicitly
accept — no automated transition to `complete` or `gold` is possible.

### Management commands

| Command | Description |
|---|---|
| `create_project` | Create a project and set its admin |
| `import_ris` | Import a RIS file into a project |
| `attach_pdf` | Attach a PDF to an existing document |
| `extract_text` | (Re)extract canonical text from PDFs |
| `extract_markdown` | Backfill or refresh Markdown from PDFs or `.md` sidecars |
| `load_schema` | Load a CAMO LinkML YAML file and optionally activate it |
| `update_schema` | Load and activate a new schema file |
| `list_schemas` | List all loaded schema versions |
| `check_schema_updates` | Compare on-disk schema files to the database |
| `check_ui_config` | Validate `loom_ui.yaml` against the active schema |
| `load_ontology` | Load one or all configured ontologies |
| `process_ontology_loads` | Process queued per-project ontology load requests |
| `create_trgm_index` | Create `pg_trgm` GIN indexes for ontology search |
| `validate_graph` | Validate a graph against its pinned schema |
| `export_graph` | Export a graph to CAMO YAML |
| `migrate_graph` | Report schema migration diff for a graph |

### Stack

- Python ≥ 3.11, Django ≥ 5.1, PostgreSQL with `pg_trgm`
- `linkml-runtime` and `linkml` for schema introspection and validation
- `pdfplumber` for default text and Markdown extraction
- `pronto` for OBO/OWL ontology loading
- `rispy` for RIS bibliographic import
- `markdown` for server-side Markdown rendering in the annotation view
- `marker-pdf` as an optional heavy dependency for GPU-accelerated PDF
  conversion (`pip install "loom[marker]"`)
- Front end: Django templates, HTMX, Alpine.js, PDF.js — no SPA build step

### Helper scripts

`helper-scripts/marker_convert.py` — run on a GPU-equipped machine (or against
a local Ollama endpoint) to convert a directory of PDFs to Markdown. Supports
filtering by RIS file attachment tags, optional LLM post-processing, and
`--force` re-conversion. Output `.md` files can be bundled into a Loom ZIP
import or ingested individually with `extract_markdown`.

---

## [0.1.0] — Initial private development

- Initial private development version.
