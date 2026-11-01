# Changelog

All notable changes to Loom are documented here. The project follows
Semantic Versioning. Application versions are independent of CAMO schema
versions.

---

## [Unreleased]

### TS4NFDI as the primary terminology service (2026-10-31)

Public ontologies are no longer bulk-downloaded and indexed. Decisions taken
with the project owner: the local index is kept only for custom vocabularies;
routing is hybrid; reproducibility comes from version pins plus persisted picks.

- `config/ontologies.yaml` gains a `terminology_service` block and a per-entry
  `backend`. ENVO, PATO, GO, ChEBI, BFO, RO and ECO are `backend: ols`, searched on
  TS4NFDI member OLS4 APIs (TIB by default, EBI for ENVO/ECO) with ontology and
  `allChildrenOf` branch filters. AGROVOC is `backend: gateway`, served through the
  federated API gateway. The gateway's `/search` ignores `ontology=` and has no
  subtree filter, so it is used only where OLS can't reach. ELMO stays
  `backend: local`, and `preload` is now just `elmo`.
- New `apps/ontology/terminology.py` client, and `services.search_sources` merges
  local and remote results. Search responses carry
  `meta.terminology_status: "unavailable"` when TS4NFDI can't be reached, and the
  autocomplete shows a notice and a service badge.
- Remote picks persist per project (`OntologyRelease.source_kind="remote_picks"`,
  new `OntologyTerm.iri` / `source_version`, migration `0012`). The label is
  re-resolved server-side, with the browser hint as fallback (marked `unverified`).
  The Wikidata hint inputs are renamed `<field>_term_label` / `_term_def` and are
  rendered for every ontology field.
- Validation checks remote CURIEs against the service and never errors when it
  is unreachable.
- Project snapshots pin `PREFIX:remote:<service>:<version>` alongside local
  release hashes (local-only manifests keep their old digest). Export's
  `ontology_snapshot` provenance appends `;picks:<sha256>` of the project's picks.
- `load_ontology` and update checks skip remote entries. Existing ENVO/PATO
  releases stay in the DB for graphs already pinned to them.
- New `format: skos` for local sources (rdflib): a custom SKOS vocabulary can
  be indexed now and moved to TIB TS later by changing its `backend`.
- Project Settings can register a remote ontology: a TS4NFDI OLS id
  (checked against the service before it is saved) or a gateway database
  plus IRI prefix, alongside the existing OWL/OBO URL.
  `AdHocOntologySource` gains `backend`, `ols_id`, `service`, `database` and
  `iri_prefix`, and `url` is now optional (migration `0013`). A
  "Register another ontology" card covers prefixes the schema doesn't name.
- Creating a project (view or `create_project`) and saving Project Settings
  with schema inference on now add the schema's ontologies and auto-register
  unresolved schema prefixes that a TS4NFDI OLS service serves (matched by
  preferred prefix or declared namespace), add them to the project and
  audits each as `ontology.source.auto_registered`.
- New `prune_ontology_releases` command (report-only unless
  `--apply --actor`). It deletes unpinned inactive snapshots, bulk releases
  in no kept snapshot (always keeping the newest ready release of each
  local ontology) and their terms, plus update-check rows for now-remote
  ontologies, under one `ontology.cache.prune` audit event.

### CAMO 0.8.0 upgrade and export fix (2026-10-30)

Implements the brief now archived at
[`docs/archive/camo-0.8.0-upgrade-brief-2026-10-30.md`](docs/archive/camo-0.8.0-upgrade-brief-2026-10-30.md),
on branch `camo-0.8.0-upgrade` (not pushed). The four gold-set exports were
invalid against every CAMO schema, including the 0.7.4 they were annotated
under. Each confirmed cause is fixed below, and Loom can now upgrade graphs
to CAMO 0.8.0 without hardcoding 0.8.0. Steps are in commit order.

**Decisions taken with the project owner:**

- Span offsets keep indexing Loom's own text layers (`canonical_text`, and
  the plain text of `canonical_markdown`); the external corpus markdown was
  not adopted.
- Users with no ORCID export as `camo_agent:loom-user-<username>`; export is
  not blocked.
- YAML download for an invalid graph stays available, as deliberately
  introduced in `f4797c9`, though the brief assumed it was blocked. Only the
  copyable preview is withheld.

**Step 0: reproduce and close the leak.**

- `templates/export/export_detail.html` called LinkML validation *errors*
  "warnings (export still available)" and always rendered the full YAML
  preview, which is how invalid YAML was copied out. Errors are now called
  errors and link to the validation report. The preview is rendered (and
  placed in the view context) only for a valid graph. The download button
  reads "Download draft YAML (fails validation)" for an invalid one.
- `tests/regression_fixtures.py`: a 0.7.4 graph built through the real
  node/edge create views. It reproduces the gold-set causes: two nodes on
  one `WD:` QID, a bare ORCID, a span, `claim_strength`, and
  `taxonomic_scope`. `tests/test_export_regression.py` asserts that its
  export validates against the pinned schema. It started as a strict xfail
  and passes from step 2 on.

**Step 1: schema engine and sidecar (brief 1.1–1.3).**

- Bundled `config/schema/camo-0.8.0.yaml`, copied unedited from causalmosaic.
- `schema_engine.resolve_slot(view, class, name_or_alias)`: the schema's
  own `aliases` are the rename map. Every reader and writer goes through it:
  the form spec (layers, widget overrides, routing, help text, hidden
  slots), `bind_form_data` (each path segment), the serializer, the
  migration, the form builder and `check_ui_config`.
- `schema_engine.normalize_curie(view, value)`: case-insensitive matching
  against the schema's `prefixes`, emitting the declared spelling
  (`WD:` → `wd:`, `ELMO:` → `elmo:`).
- `apps/schemas/bindings.py` and a `bindings:` block in
  `config/loom_ui.yaml` declare the structural roles the exporter,
  renderers and migration need. Each binding names a slot or alias, with
  candidate lists for older schemas:
  - the node and edge lists, and the node label
  - the span text and offsets
  - the `GraphProvenance` slots Loom fills
  - the promoted `Edge` columns, as `{column, slot}` pairs
  - the id and annotator prefixes

  Classes, identifier slots, inlining and multivaluedness come from
  `SchemaView`. A binding that doesn't resolve in a version switches that
  part of the export off.
- `check_ui_config` is alias-aware, checks bindings, takes
  `--schema-version`, and now exits non-zero on drift. Names present in only
  some versions go under `version_specific_slots` and are reported as notes.
  The dead `slot_help_text.description` entry was removed.
- Enum widgets store the permissible-value key: a fully typed label or key
  resolves to the key on blur, and anything else reverts. The gold set's
  `ecosystem_scope: "T4.5 Temperate subhumid grasslands"` turned out not to
  be a widget bug. In 0.7.4 that slot is free text; 0.8.0 made it an enum,
  and the migration maps the label to its key.

**Step 2: the export (brief Part 2).**

- `apps/export/serializer.py` was rewritten to be fully schema-driven:
  - It emits each class's identifier slot (`id`, or `node_id` under 0.4.0)
    instead of the DB UUID. `subject`/`object` are the referenced nodes'
    identifiers.
  - A non-inlined slot whose range has an identifier is emitted as a
    reference, so 0.8.0 edge `source_document` becomes the `document_id`.
  - It emits graph-level `source_documents` (`document_id` =
    `doi:<DOI>` or `loom-document-<pk>`) and the graph `schema_version`.
    No `schema_version_str` under 0.8.0.
  - Output is closed-world. Keys resolve through aliases, and anything else
    is dropped and reported in the export messages. Multivalued slots are
    always lists, CURIEs come out in the declared spelling, and duplicate
    identifiers are an export error.
  - Span offsets are emitted only when `layer[start:end] == text`;
    otherwise the span exports text only, with a warning. The text layer's
    name and SHA-256 go into `provenance.source_corpus`.
  - `build_export()` is now the single pipeline for the export page,
    download, `export_graph`, `validate_graph` and submission.
- Renderers: Rosetta and FCM read through bindings, and the predicate enum
  is the range of the bound `relation` slot. The vis-network preview
  adapter moved to `apps/export/graph_preview.py`. Its output keys are
  vis-network's own, and its reads go through bindings.
  `scripts/check_slot_literals.py` (run by `validate.sh` and CI) fails on
  any CAMO slot name or alias used as a literal in `serializer.py` or
  `renderers.py`.
- Node ids: `_auto_node_id`, which returned `entity_term` as the id, was
  removed. `create_node` generates `node:<doc-key>_<slug>`, unique within
  the graph, and mirrors it in `Node.node_id`. An explicit duplicate raises
  `DuplicateNodeIdError`, and `update_node` keeps the existing id.
- Annotator: `orcid:<ORCID>`, else `camo_agent:loom-user-<username>`. LLM
  proposals get `camo_agent:<model>`. Legacy values are normalised on
  export, and the 0.8.0 node pattern is enforced by validation.
- Promoted `Edge.predicate` / `Edge.claim_strength` columns are bound to
  their slots in config. They were not renamed, and no migration was added.
- Spans:
  - `create_span` requires `layer[start:end] == text` for anchored spans.
  - Editing an anchored span so that it no longer matches is refused.
    Corrected wording goes in a free-text excerpt. This narrows 1.1.0's
    inline correction for anchored spans.
  - Unmatched markdown selections become free-text excerpts instead of
    dummy `0..len` offsets. Those dummy offsets were the source of the
    gold set's `start_char: 0` spans.
  - `_search_canonical` returned offsets into the *normalised* text; it now
    maps them back to the original.
- The Source Document form hides and excludes the SourceDocument identifier
  (derived at export). Its bibliographic pre-fill uses the same bindings as
  the exporter.
- Importer and Excel are keyed on identifier slots. Loom's `node_id` /
  `edge_id` / `subject_node_id` / `object_node_id` columns are unchanged.
- `apps/ontology/adhoc.py` and `validation.py` recognise Wikidata CURIEs
  case-insensitively through one helper.

**Step 3: `migrate_graph --apply` (brief 1.4).**

- New `apps/export/migration.py`; `migrate_graph` gains `--dry-run`,
  `--apply`, `--approve-id-rewrites` and `--actor`.
- Applied automatically (mechanical, lossless), with the rules taken from
  the target schema:
  - alias renames
  - list-wrapping for newly multivalued slots (`comparator`)
  - enum label → key
  - boolean `equals_expression` invariants (`negated: true` when
    `causal_language: no_relationship`)
  - legacy annotator spellings
- Also applied, from `loom_ui.yaml` `migration:`:
  - `null_enum_values` (`unspecified` → absent)
  - `slot_merges` (`taxonomic_scope` → `applied_to`, adding
    `entity_type: taxon` for `wd:` values)
- Reported, never applied:
  - data in removed slots (free-text `study_sample_size`)
  - non-permissible values (`positively_regulates`)
  - `negated: true` with other language
  - edges whose object node is `unchanged`
  - duplicate node ids (new ids are proposed and written only with
    `--approve-id-rewrites`)
  - every error the target validator reports, such as 0.8.0's
    predicate/language rules

  These go into the report and onto the graph's assignment, the reviewers'
  ⚠ Flagged queue.
- One `AuditEvent` per changed record (`node.migrate`, `edge.migrate`,
  `graph.source_document.migrate`), keeping the stored annotator. The graph
  re-pins only once it validates against the target with nothing left to
  review. Re-running is idempotent, and `--dry-run` applies inside a
  rolled-back transaction.
- `document_id` is derived from the DOI at export rather than stored by the
  migration.

**Step 4: activation and docs (brief 1.5).**

- New `manage.py activate_schema <version>`. It pins projects that have no
  schema of their own to the current schema before switching, so only new
  projects use 0.8.0. `--include-existing-projects` and `--dry-run` are
  available.
- `docs/operations.md` gained "Upgrading the CAMO schema"; README,
  AGENTS.md, CLAUDE.md, `docs/core-functions.md` and `docs/architecture.md`
  were updated.
- The form builder resolves aliases when showing and importing config.

**Step 5: tests.**

- Golden export, parametrised over every bundled schema (0.4.0–0.8.0) from
  a schema-synthesised fixture (`tests/export_fixtures.py`), validated with
  the real LinkML validator.
- Unit tests:
  - distinct ids for nodes sharing an entity term
  - annotator pattern
  - alias read/write
  - enum keys
  - `document_id` references
  - node spans using `text`
  - closed-world drops reported
  - span/layer agreement
- Migration tests: apply, review items, idempotent re-run, audit events,
  dry run.
- Next-schema test (done-when 5): a copy of 0.8.0 renaming
  `causal_language` again loads, migrates and exports with no Python change.
- Stale fixtures asserting `node_id`, `claim_strength`, `span_text` or
  `schema_version_str` under the latest schema were rewritten. Tests pinned
  to 0.4.0 still check 0.4.0's own names.

**Step 6: housekeeping.**

- Root-directory markdown was tidied. Finished working notes and this brief
  moved to `docs/archive/` (see its README), and a duplicate
  `UPDATES.md.bak` was deleted.
- `ARCHITECTURE_NOTES.md` and `DEV_TASKS.MD` moved into `docs/`.
- `SCHEMA_CHANGES.md` and `SCHEMA-CHANGELOG.md` were merged into
  `docs/camo-schema-notes.md`, which now opens with the schema issues found
  in this work for the causalmosaic maintainers.

**Deviations from the brief, and why:**

- CURIE prefixes are normalised at every schema boundary (export,
  validation), but stored values are not rewritten. The local ontology
  index and autocomplete are case-sensitive and use `WD:`/`ELMO:`;
  rewriting storage would make later edits treat `elmo:` terms as free text.
- The gold set (`gold_set/`) and upstream
  `helpers/migrate_0_7_9_to_0_8_0.py` were not available here, so the
  gold-shape test (`gold_lint.py`) and exporting the four real graphs
  (done-when 3) still need running where they live.
- 0.7.4 graphs can't carry `exporter_version` / `export_sha256` /
  `exported_at` in a valid export, because 0.7.4's `GraphProvenance` lacks
  them. Closed-world output drops them with a warning.

**Step 7: IRR CSV fix.** The project IRR export read
`data["philosophical_account"]` (CAMO 0.4.0's singular slot), so the column was
empty for every 0.4.1+ graph. It now resolves the slot through a new
`bindings.edge.accounts` role (`[philosophical_accounts,
philosophical_account]`) against each edge's own pinned schema, joining a
multivalued value with `; `. `certainty_grade` goes through the existing
`certainty` binding the same way. The CSV header is unchanged.

**Not done; needs a human:** activating 0.8.0 (`activate_schema`), and
running `migrate_graph --apply` (especially `--approve-id-rewrites`) on real
graphs.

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
