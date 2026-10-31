# Brief for Claude Code: upgrade loom to CAMO 0.8.0 and fix the YAML export

**Where to run this:** the loom repo (`RacoonLab/repos/loom`). Read loom's `AGENTS.md` first. Its rules apply throughout, especially:
- **schema-driven, no hardcoded CAMO slot names**
- **config over code**
- **humans approve; automation never rewrites the graph silently**
- **`./validate.sh` is the only quality gate**

**Why this brief exists:** the four gold-set exports (`gold_set/yaml/*.yaml`) are invalid against every CAMO schema, including loom's own `config/schema/camo-0.7.4.yaml`. The causes are in loom's exporter and in how loom stores ids and annotators. The review is in `gold_set/GOLD_SET_REVIEW_2026-10-30.md`, section A. Hand-built 0.8.0 reference files are in `gold_set/drafts/*.draft.yaml`; use them as the target shape.

Work on a branch, and commit in the order of the tasks below. Don't push. Don't edit the CAMO schema; it's owned by the `causalmosaic` repo. If you find a schema bug, write it down for a human.

---

## Part 0: Reproduce, and close the leak (do this first)

### 0.1 Reproduce the broken export
Run `linkml-validate -s config/schema/camo-0.7.4.yaml <gold_set>/yaml/Stover2017.yaml` (linkml 1.11.1, which loom pins in `requirements.lock`). Expect errors like these:
- `Additional properties are not allowed ('node_id' …)`
- `('span_text' …)`
- `('edge_id' …)`
- `('source_document' was unexpected) in /`
- `('schema_version_str', … were unexpected) in /provenance`
- `'schema_version' is a required property`

### 0.2 How the invalid YAML got out
Validation itself works: `ExportGraphView` returns HTTP 422 on download, and `export_graph` aborts. The leak is the export page:
- `templates/export/export_detail.html:23` labels validation **errors** "Schema validation warnings (export still available)".
- The same page renders the full YAML preview (`yaml_preview`, around line 108) whether or not the graph is valid, so annotators copied it.

**Fix it.**
- Say "errors" when they are errors.
- When `is_valid` is false, don't render copyable YAML. Show the error list and a link to the validation report instead.
- Add a test asserting the preview is absent when the graph is invalid.

### 0.3 Regression fixture
- Add a small graph fixture built under 0.7.4 that reproduces the gold-set problems:
  - two nodes whose `entity_term` is the same `WD:` QID
  - an annotator ORCID with no prefix
  - a span
  - an edge carrying `claim_strength`
  - `taxonomic_scope` on a node
- Write a failing test: "export validates against the graph's pinned schema". Parts 1 and 2 make it pass.

---

## Part 1: Upgrade to CAMO 0.8.0 without hardcoding 0.8.0

Loom must stay schema-agnostic: each graph exports against **its own pinned `SchemaVersion`**, and no code path names a CAMO slot that the active schema could rename. Loom bundles schemas only up to 0.7.4, so this upgrade spans five upstream releases. The authoritative list is `causalmosaic/CHANGELOG.md`. The breaking changes that matter here are:

| Release | Change | Effect on stored loom data |
|---|---|---|
| 0.7.7 | `CausalNode.taxonomic_scope` removed and merged into `applied_to` (`AppliedToEntity {entity_type, entity_term}`) | each scope entry becomes `{entity_term: x}`, plus `entity_type: taxon` when `x` is a `wd:` QID |
| 0.7.8 | `SourceDocument.document_id` required (identifier); `study_sample_size` replaced by `sample_size_value` / `sample_size_unit` / `sampling_effort_protocol`; `unspecified` qualifier removed; `NodeCategoryEnum` and `RenderingTargetEnum` removed | `document_id` = `doi:<DOI>` or a stable local id. Don't invent numbers from free-text sample sizes: move ambiguous text to `sampling_effort_protocol`. `unspecified` → absent. Check `Node.category` (`apps/annotation/models.py:110`) and the renderers for these enums. |
| 0.7.9 | `comparator` added (additive) | none |
| 0.8.0 | `comparator` becomes a list; `claim_strength` renamed to `causal_language` (kept as an alias); null results canonicalised (`negated` ⇔ `no_relationship`, never an `unchanged` object); predicate/language rules | wrap `comparator` in a list; rename the key; null encoding needs review (below) |

### 1.1 Load the schema
- Copy `causalmosaic/causalmosaic.yaml` to `config/schema/camo-0.8.0.yaml`.
- Run `python manage.py load_schema config/schema/camo-0.8.0.yaml`, but **don't** activate it yet.
- Run `python manage.py check_ui_config` against it. It should fail on `claim_strength` in `config/loom_ui.yaml:24` (see 1.3).

### 1.2 Remove CAMO slot names from code
Grep `apps/` (not tests or migrations) for CAMO slot literals. Known hits:
- `apps/export/serializer.py` (the whole Part 2)
- `apps/export/renderers.py:8,35,154-160` (`claim_strength`)
- `apps/schemas/schema_engine.py:12`
- `apps/annotation/services.py:180,207` (`claim_strength`)
- `templates/annotation/review_document.html:93`, `templates/export/export_detail.html:47,91`

Replace each with a schema lookup.

- **Aliases are the rename map.** 0.8.0 declares `causal_language` with `aliases: [claim_strength]`. Write one helper in `apps/schemas/schema_engine.py`, for example `resolve_slot(view, class_name, name_or_alias) -> slot_name`. Every reader and writer of edge or node data goes through it. Don't add a 0.7→0.8 lookup table in Python.
- **Promoted DB columns are indexes, not field names.** `Edge.claim_strength` and `Edge.predicate` (`apps/annotation/models.py:157-158`) exist to query on. Bind each column to a schema slot in config (for example a `promoted_slots:` block in `loom_ui.yaml`: `{column: claim_strength, slot: causal_language}`), and resolve it through aliases. Renaming the column is optional and needs a Django migration. Don't widen the relational schema.
- **Class-shaped details come from `SchemaView`:**
  - the identifier slot of each class (`view.get_identifier_slot(...)`)
  - whether a slot is inlined or a reference (a range class with an identifier, not inlined, is emitted as the referenced id)
  - multivalued-ness (`comparator` is now a list)
  - each class's induced slots, for closed-world output
- **Span and provenance bindings that `SchemaView` can't infer** go in `loom_ui.yaml`, checked by `check_ui_config`. For example: span text slot = `text`, offsets = `start_char` / `end_char`; graph version slot = `schema_version`; and which `GraphProvenance` slots loom fills.

### 1.3 UI sidecar
- In `config/loom_ui.yaml`, layer 1 lists `claim_strength`. Change it to `causal_language`, or have `check_ui_config` and the form builder resolve aliases so both work. Prefer resolving aliases, so the next rename doesn't break the UI.
- Make `check_ui_config` fail when the sidecar names a slot that isn't in the schema and isn't an alias of one.
- **Enum widgets must store the permissible-value key, not its label.** The gold exports contain `ecosystem_scope: "T4.5 Temperate subhumid grasslands"` where the enum value is `temperate_subhumid_grasslands`. Find the widget that wrote the label and fix it.

### 1.4 Data migration command
`migrate_graph` (`apps/export/management/commands/migrate_graph.py`) only reports today. Add an `--apply` mode that moves a graph from its pinned schema to a target `SchemaVersion`:

- **Applied automatically** (mechanical, lossless):
  - alias renames (`claim_strength` → `causal_language`)
  - wrap `comparator` in a list
  - `taxonomic_scope` → `applied_to` entries
  - `unspecified` → absent
  - `document_id` from the DOI
  - `negated: false` + `no_relationship` → `negated: true`

  The upstream helper `causalmosaic/helpers/migrate_0_7_9_to_0_8_0.py` has the 0.8.0 rules; port its logic or call it.
- **Reported, never applied** (these are semantic; a human decides):
  - `negated: true` with non-null language
  - edges whose object node is `unchanged`
  - edges breaking the predicate/`causal_language` rules
  - free-text `study_sample_size`
  - duplicate node ids (see 2.2)

  Put these in the report and in the review queue.
- Write an `AuditEvent` per changed record. Re-pin the graph's `schema_version` only once the migrated graph validates against the target schema.
- Make it idempotent, and support `--dry-run`.

### 1.5 Activate
- Activate 0.8.0 for new projects only.
- Existing projects keep their pinned version until an admin runs the migration.
- Document the procedure in `docs/operations.md`.

---

## Part 2: Fix the export

All of this is in `apps/export/serializer.py`, plus id and annotator generation in `apps/annotation`. Each point below is a confirmed cause of the gold-set failures.

### 2.1 Use the schema's identifier slots and references
- `_serialize_node` (line 91) emits `node_id` (the DB UUID). Emit the class's identifier slot (`id`) from `node.data["id"]` instead, and don't emit `node_id`.
- `_serialize_edge` (lines 112-114) emits `edge_id`, and sets `subject` / `object` to the **UUID**. Emit `id`, and set `subject` / `object` to the referenced nodes' **identifier values** (`edge.subject.data["id"]`). Otherwise they point at nothing once `node_id` is gone.

### 2.2 Make node ids unique
`_auto_node_id` (`apps/annotation/views.py:60-70`) returns `entity_term` whenever it contains a colon. That makes every node about the same taxon or term share one id: in Woosaree, `ELMO:3620609` was used for five unrelated nodes.

- Generate ids from the graph and node, never from `entity_term`. The CAMO guide's convention is `node:<doc-key>_<slug>`; any scheme under a prefix declared in the schema works.
- Enforce uniqueness within the graph in `services.create_node`.
- For existing graphs, the migration should **report** duplicate ids and propose new ones, then rewrite edge references only after a human approves.
- `_auto_edge_id` (line 73) is fine as long as the `causal_mosaic:` prefix stays declared.

### 2.3 Spans
- `_serialize_spans` (line 100) emits `span_text`; emit the bound text slot (`text`).
- **Node spans don't go through `_serialize_spans`.** They're whatever sits in `node.data["source_spans"]`, so they also carry `span_text`. Route node spans through the same binding.
- **Offsets aren't reproducible.** None of 242 gold-set spans has `text[start:end] == span_text`, and 22 have `start_char: 0`. To fix:
  - Find where spans get created without an anchor (0 looks like a fallback).
  - Store the text layer that offsets index into (and its sha256) per document.
  - Record that layer in `provenance`.
  - Refuse to save a span whose text doesn't match the stored layer at its offsets.

  The gold set will use the corpus markdown as the canonical layer, so check with the human whether loom should adopt that markdown or keep its PDF.js layer and convert offsets on export.

### 2.4 Source document
- Remove the graph-level `source_document` block built by `_serialize_source_document` (lines 137-150, the `doc_*` keys). 0.8.0's `CausalGraph` has `source_documents` (a list of `SourceDocument`).
- Emit `source_documents: [ … ]`, each item with `document_id` (`doi:<DOI>` or a stable local id) plus the bibliographic and study fields from `_build_graph_source_document`.
- On edges, emit `source_document` as the **`document_id` reference**, not the inlined dict (line 125). The schema range is a class with an identifier, so it isn't inlined; derive that from `SchemaView` (see 1.2).

### 2.5 Version and provenance
- `build_provenance` (line 234) writes `schema_version_str` into provenance. Write the graph-level `schema_version` slot instead (required in 0.8.0).
- Fill only slots that `GraphProvenance` defines. 0.8.0 has `exporter_version`, `export_sha256`, `exported_at`, `ontology_snapshot_id` and `causal_mosaic_version`.
- Update `templates/export/export_detail.html:47`.

### 2.6 Annotator
`_annotate_with_orcid` (`apps/annotation/services.py:153-158`) stores the bare ORCID, or `user:<username>`. Both fail the 0.8.0 pattern `^(orcid:\d{4}-\d{4}-\d{4}-\d{3}[\dX]|camo_agent:[A-Za-z0-9._-]+)$`.

- Store or emit `orcid:<ORCID>`.
- For users with no ORCID, either block export with a clear message or emit `camo_agent:loom-user-<username>`; ask the human which.
- Read the pattern from the slot definition, and fail validation rather than emitting something that doesn't match.
- The LLM seam should use `camo_agent:<model>`.

### 2.7 CURIE prefixes
The exports use `WD:` and `ELMO:`, but the schema declares `wd` and `elmo`, which `linkml-validate` doesn't catch.

- Make prefix handling case-insensitive against the schema's `prefixes` block, and emit the declared form.
- `apps/ontology/adhoc.py` hardcodes `WD:Q` (lines 3, 44, 61, 74, 126, 139). Route it through the same normaliser, and migrate stored values in 1.4.

### 2.8 Closed-world output
- After building each object, drop keys the class doesn't define (after alias resolution).
- **Never drop silently:** add each dropped key to the validation messages, so the annotator sees the loss and data doesn't vanish.
- This is what would have caught `taxonomic_scope` and `edge_id`.

---

## Tests (add to the existing suites; keep `./validate.sh` green)

- **Golden export.** Build fixture graphs under 0.7.4 and under 0.8.0, export each against its pinned schema, and validate with the real LinkML validator. Parametrise over every bundled schema version, so schema agnosticism is tested and not just assumed.
- **Migration.** Migrate the 0.7.4 fixture to 0.8.0 with `--apply`, then confirm:
  - it validates
  - the report lists the review-only items
  - running it again is a no-op
  - an `AuditEvent` was written
- **Unit tests:**
  - two nodes sharing an entity term get distinct ids
  - annotator output matches the pattern
  - alias resolution (`claim_strength` read and written as `causal_language`)
  - enum widgets store keys
  - edges reference `document_id`
  - node spans use `text`
- **Gold shape.** Export a fixture equivalent to `gold_set/drafts/Stover2017.draft.yaml`. It should validate, and pass `gold_set/drafts/gold_lint.py --text <canonical text>` (exact offsets, no orphans, null encoding, comparators present).
- **Rewrite stale fixtures.** Existing tests in `tests/test_export.py` assert `node_id` in output (lines 72-83, 182-283, 419-477). Rewrite them to the identifier slot; don't keep the old keys alive for the tests' sake.

## Done when

1. `./validate.sh` passes.
2. The serializer and renderers contain no CAMO slot-name literals. The only allowed mentions are in `loom_ui.yaml` bindings and tests. Make this a check in `validate.sh`.
3. Exporting the four gold-set graphs after `migrate_graph --apply` passes `linkml-validate -s causalmosaic.yaml` (0.8.0, linkml 1.11.1) with no errors. Anything the migration couldn't do automatically is in the review report, not silently fixed.
4. Invalid graphs can't be copied from the export page.
5. Loading a hypothetical next schema (for example, a copy of 0.8.0 with a slot renamed and the old name kept as an alias) needs **no Python changes**: load, migrate, export. Prove it with a test.

## Ask the human before

- choosing the canonical text layer for span offsets (2.3)
- deciding what to do about users with no ORCID (2.6)
- renaming DB columns
- applying any semantic (review-only) migration to real graphs
- activating 0.8.0 for existing projects
