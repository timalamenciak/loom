# Administrator guide

This guide covers the tasks a Loom **staff/superuser account** and a
**project admin** perform outside the annotation workspace itself: loading
the schema and ontologies the whole instance runs on, tuning how a project's
annotation forms look, bulk-editing a graph via Excel/YAML, and — for
projects that opt in — configuring the LLM proposal seam. It complements
[`operations.md`](operations.md) (deployment, backups, health checks) and the
[annotator guide](annotator-guide.md) (the day-to-day annotation workflow).

Two permission tiers matter here:

- **Staff/superuser** — instance-wide actions: loading a schema or ontology,
  activating a schema, applying upstream updates. Gated by `is_staff` (schema
  and ontology uploads) or `is_superuser` (activation, updates).
- **Project admin** — a `ProjectMembership` with `role=admin` on a specific
  project: form-builder tuning, hidden slots, rollup rules, and the LLM
  pipeline are all scoped to one project and available to that project's
  admins, not just instance staff.

## Uploading and activating a schema

Schema versions are instance-wide; a project's `active_schema` field pins it
to one of them.

1. **Schemas → Upload** (`/schemas/upload/`, staff-only). Upload a `.yaml`/
   `.yml` LinkML file. It's parsed with `linkml_runtime.SchemaView` before
   being stored — a file that doesn't parse as LinkML is rejected with the
   parse error shown inline, and nothing is written. Files over 1024MB are
   rejected outright (`LOOM_MAX_SCHEMA_UPLOAD_MB`, configurable). Uploading
   the exact same content twice (matched by SHA-256) is a no-op with a
   message, not a duplicate row.
2. **Schemas → Activate** (`/schemas/<pk>/activate/`, superuser-only). Marks
   one `SchemaVersion` as `is_active=True`; Loom enforces there is at most one
   active schema at a time. A new project with no explicit `active_schema`
   picks up whatever is currently active
   (`apps/projects/management/commands/create_project.py`).
3. Existing `CausalGraph` rows are **not** retroactively repinned — a graph
   stays on the schema version it was created under
   (`CausalGraph.schema_version`), by design (see CLAUDE.md's audit/
   reproducibility principle). Activating a new schema only changes what
   *new* graphs get pinned to.

Equivalent from the command line (useful for scripted deploys):

```bash
python manage.py load_schema config/schema/camo-0.7.4.yaml --activate
python manage.py list_schemas
```

## Configuring the form builder

**Schemas → \[a schema\] → Form Builder** (`/schemas/<pk>/form-builder/`,
staff-only) is a drag-and-drop editor over `SchemaUIConfig` — a sidecar
config keyed to `(schema_version, project)`, so the same schema can render
differently across projects without editing the LinkML file itself (this is
exactly the `config/loom_ui.yaml` sidecar pattern CLAUDE.md describes, just
with a UI over it and a DB-backed per-project override layer on top).

From this page you can, per `CausalNode`/`CausalEdge` slot:

- Drag it between layers (sections) or the "unassigned" pool, and rename
  layers — this controls grouping and display order in the annotation form.
- Toggle **hidden** — removes the field from the form entirely for that
  project (see also the standalone hidden-slots page below).
- Override the **widget** (text, select, ontology autocomplete, etc.) —
  independent of what the schema's `range` would default to.
- Set **help text** shown under the field.
- **Map ontology sources** — which ontology prefix(es) (`ENVO`, `CHEBI`,
  `WD`, …) the autocomplete widget searches for that slot. This is the "map
  ontologies to slots" task: it's not a separate screen, it's a per-slot
  setting right here in the form builder.

Nothing is saved until you click **Save**. Config can also be exported/
imported as YAML (`schema-form-builder-export`/`-import`) to move a layout
between environments or check it into version control alongside the schema.

A narrower, project-only alternative for just hiding fields (no layer/widget/
ontology editing) is **Project settings → Hidden slots**
(`/projects/<pk>/settings/hidden-slots/`), scoped to a project admin rather
than instance staff.

## Bulk import and export

Every graph's **Export** page (`/export/graphs/<pk>/`, reachable from the
annotation workspace or a document's detail page) offers Excel and YAML
downloads alongside a bulk **Import / override** flow — useful when a
project already has structured causal data to load, or when an annotator
wants to edit many rows in a spreadsheet rather than one at a time in the
form.

**Who can use it:** the project admin (any status, any edge — including
`reviewed`/`gold`) or the document's currently assigned annotator, but only
while their assignment is editable (`assigned`, `in_progress`, or
`returned`) — the same rule that gates manual edits in the annotation
workspace. A submitted or reviewed assignment is read-only to its annotator
until a reviewer returns it.

**Download** (`Download Excel` / `Download YAML` on the Export page, or
`Download a blank template` on the Import page) gives you the graph's
current nodes and edges. The Excel workbook has two sheets — **Nodes** and
**Edges** — with one column per schema slot, so the columns always match
whatever CAMO version the project is pinned to; the blank template is the
same workbook with headers but no data rows.

**Import** (`Import / override` on the Export page) is a two-step,
nothing-happens-until-you-confirm flow:

1. Upload a `.xlsx`, `.yaml`, or `.yml` file. Rows are matched to existing
   nodes/edges by `node_id`/`edge_id` — a row whose id already exists on the
   graph **updates** it; a new id **creates** a row. A blank cell/omitted
   column means "leave this field as it is," not "clear it."
2. Optionally check **Replace rows missing from this file** (off by
   default) — this deletes any node or edge already on the graph that the
   upload doesn't mention. Leave it unchecked for a plain "create/update a
   few rows" import that doesn't touch anything else.
3. Review the **preview**: a per-row report (create / update / unchanged /
   delete / error) and summary counts, with nothing written to the graph
   yet. An edge that would survive but references a node the upload is about
   to delete (full-sync mode) is flagged as an error rather than silently
   orphaned.
4. Click **Apply** to commit. Rows with errors are skipped; everything else
   applies inside one transaction. Every created/updated/deleted row gets
   the normal audit trail, plus one wrapping `graph.import` audit event
   recording the format, full-sync flag, and row counts, so "was this graph
   bulk-imported" doesn't require diffing dozens of individual entries.

A stashed preview expires after `LOOM_IMPORT_PLAN_TTL_MIN` minutes (15 by
default) — re-upload if you take a break between preview and Apply.

Equivalent from the command line (no preview step needed — a single process
can't straddle a request boundary, so `--apply` builds and commits in one
call):

```bash
python manage.py export_import_template <graph_id> -o template.xlsx
python manage.py import_nodes_edges <graph_id> template.xlsx                    # dry-run report
python manage.py import_nodes_edges <graph_id> template.xlsx --apply            # commit
python manage.py import_nodes_edges <graph_id> template.xlsx --apply --full-sync
```

## Loading and browsing ontologies

### Where terms come from

Each entry in `config/ontologies.yaml` names a `backend`:

- **`ols`** (ENVO, PATO, GO, ChEBI, BFO, RO, ECO): searched live on a
  [TS4NFDI](https://base4nfdi.de/projects/ts4nfdi) member OLS4 service (TIB
  Terminology Service by default, EBI OLS4 where TIB lags or lacks the
  ontology). Results are restricted to that ontology and, with `root_terms`,
  to that branch. Nothing is downloaded.
- **`gateway`** (e.g. AGROVOC): searched through the federated TS4NFDI API
  gateway, for Skosmos/OntoPortal sources. `iri_prefix` is required because
  the gateway can't filter by ontology.
- **`local`** (ELMO, and any in-house vocabulary): loaded and indexed in
  Loom as described below. `format: skos` loads a SKOS Turtle/RDF file
  (`prefLabel`/`altLabel`/`definition`; `root_terms` scope via
  `broader`/`narrower`).

Service URLs, timeout and cache lifetime live in the file's
`terminology_service` block. A project's snapshot records the version each
remote ontology's service reports. Every term an annotator picks is stored
with that version (as a per-project "picks" release), and the export's
`ontology_snapshot` provenance hashes both. If TS4NFDI is unreachable,
annotators see a notice and can still save free text. Picks made from the
browser's hint while the service was down are marked `unverified`.

To move a custom vocabulary to TS4NFDI later (e.g. once it is published on
TIB TS), change its entry to `backend: ols` with an `ols_id`. Its CURIE
prefix and concept IRIs must stay the same.

### Local ontologies

**Ontology → Manage** (`/ontology/manage/`, staff-only) lists every loaded
`OntologyRelease` with its term count and status.

- **Upload** (`/ontology/manage/upload/`): give it a name and a short prefix
  (max 10 chars, e.g. `ENVO`), then upload an `.obo`, `.owl`, `.yaml`, or
  `.yml` source file directly — this registers an ad hoc source and loads it
  synchronously in the same request. `.obo` files are checked for a
  `format-version:` header before parsing; files over 1024MB are rejected
  (`LOOM_MAX_ONTOLOGY_UPLOAD_MB`, configurable).
- **Reload** re-fetches a release from its original source URL (not
  applicable to ad hoc uploads, which have no stable URL) and reports the new
  term count.
- **Browse** (`/ontology/manage/<pk>/browse/`) and its search endpoint let
  you spot-check what actually loaded — label, definition, synonyms — before
  trusting it in production forms.
- **Delete** removes a release and every one of its terms.

Local ontologies configured in `config/ontologies.yaml` can also be loaded
from the command line (remote entries report "nothing to load"):

```bash
python manage.py load_ontology elmo
python manage.py load_ontology --all      # every backend: local entry
```

Per-project, a project admin can additionally request specific ontologies be
included in that project's snapshot from **Project settings** — matched
prefixes show up with their source and reasons (inferred from the active
schema's ontology routing). The project creator can register a source for
any prefix nothing already covers, either under **Register missing ontology
sources** (prefixes the schema routes to) or **Register another ontology**.
There are three source types:

- **TS4NFDI terminology service (OLS)**: an OLS ontology id (e.g. `pco`)
  and service (`tib`/`ebi`). Loom checks that the service serves that id
  before saving, and refuses if it can't be reached. The ontology is added
  at once with its version pinned; nothing is downloaded.
- **TS4NFDI federated gateway**: a gateway database name (e.g. `gemet`)
  and the IRI prefix its concept IRIs start with.
- **OWL/OBO file**: a URL, downloaded and indexed locally.

With **Automatically include ontologies inferred from the schema** on (the
default), creating a project (in the browser or with `create_project`) and
saving Project Settings both add the ontologies the schema names, and look up each unresolved schema prefix on the
configured OLS services (default service first) and registers the ones
found as TS4NFDI sources, using the schema's prefix spelling and declared
namespace. An ontology only counts when its preferred prefix matches, or one
of its base URIs is the declared namespace, so an unrelated ontology that
happens to share the id is ignored. Each one is audited as
`ontology.source.auto_registered`. Prefixes that are not found (project-local
namespaces such as `camo`), or that can't be checked because the service is
down, stay listed for manual registration. With CAMO 0.8.0 this picks up
`UO` and `sosa` from TIB.

Prefixes and names already defined in `config/ontologies.yaml` can't be
overridden here. Local loading runs asynchronously via `OntologyLoadRequest`
rows drained by the `process_ontology_loads --watch` worker (see
`docker-compose.yml`'s `ontology-worker` service) — the settings page polls
`/projects/<pk>/settings/ontology-status/` for progress.

### Pruning the old cache

Releases loaded before an ontology moved to TS4NFDI stay in the database
while some project or graph is pinned to a snapshot that contains them. To
remove what nothing references any more (unpinned inactive snapshots, bulk
releases in no kept snapshot, and update-check rows for now-remote
ontologies):

```bash
python manage.py prune_ontology_releases                         # report only
python manage.py prune_ontology_releases --apply --actor <admin> # delete + audit
```

The newest ready release of each local ontology (e.g. ELMO) is always kept,
so snapshots can still be composed without a re-download. Per-project picks
of Wikidata/TS4NFDI terms are never pruned.

## Configuring the LLM pipeline

The LLM proposal seam is **disabled by default** and configured **per
project**, not instance-wide — there is no global on/off switch. A project
admin manages it from **Project → LLM Config**
(`/projects/<pk>/settings/llm/`):

- **Enable LLM proposals for this project** — off by default. Turning it on
  requires the API key env var (below) to actually resolve on the server;
  saving fails validation otherwise, so a project can never end up "enabled"
  with no working key.
- **Model** — one of the three supported model IDs (`claude-haiku-4-5-...`,
  `claude-sonnet-5`, `claude-opus-4-8`).
- **API key environment variable name** — you type the *name* of a server
  environment variable (e.g. `ANTHROPIC_API_KEY_PROJECT_X`), never the key
  itself. The page checks live (as you type) whether a variable by that name
  is actually set on the server, showing a green check or a red warning — it
  only ever reports presence/absence, never the value. The key must already
  be set in the server's environment (e.g. added to `.env` and the container
  restarted) before you type its name here.
- **Trigger** — `manual` (an admin/annotator explicitly requests proposals)
  or `on_assignment` (proposals are generated automatically, in the
  background, the moment a document is assigned to an annotator).
- **Max proposals per document** and **max few-shot examples per prompt**.

**Few-shot examples** (**Project → LLM Config → Choose few-shot examples**,
`/projects/<pk>/settings/llm/few-shot/`): pick from this project's own
`complete`/`gold` edges — only human-approved annotations are eligible — to
show the model as worked examples before it drafts new proposals. Check the
edges to include, optionally leave yourself a label explaining why each one
is a good example, and save. Selection persists via `FewShotExample` rows;
unchecking an edge removes it as an example (it does not touch the edge
itself).

**Metrics** (**Project → LLM Config → View metrics**,
`/projects/<pk>/settings/llm/metrics/`): acceptance rate (with a colour-coded
bar), average edit distance between what the model proposed and what the
annotator ultimately accepted, average time-to-review, and a per-document
accepted/rejected/total breakdown — the numbers behind "is the LLM saving
time" for this project specifically.

Draft proposals — whether triggered manually or `on_assignment` — surface for
review at **Project → Review Proposals** (`/projects/<pk>/review-proposals/`),
covered from the annotator's side in the
[annotator guide](annotator-guide.md#reviewing-and-accepting-llm-proposals).
Nothing an LLM proposes ever lands as `complete` or `gold` without a human
explicitly accepting it there.

## Reviewing submitted work

Project admins and reviewers see every annotator's progress on a document at
**Project → [document] → Review** (`/projects/<pk>/documents/<pk>/review/`):
each annotator's assignment status, active annotation time, and full node/edge
list, with **Return for changes** to send a submitted assignment back for
further editing.

Final submission never blocks on schema validation — an annotator's graph
always reaches **Submitted** even if it fails LinkML validation against its
pinned schema, so a validation error is never shown to the annotator as
inscrutable schema text. Instead, an assignment whose graph didn't validate at
submission time carries a **⚠ Flagged** badge on the project document table
and on the review page, where the underlying validation messages are listed
under **Validation issues**. Treat a flagged assignment as needing a closer
look before returning it or adjudicating its edges further.

## Reviewing update notifications and applying updates

Loom can periodically check whether newer CAMO schema releases or ontology
sources are available upstream (`check_all_updates`), independent of any
specific project. When one is found, a dismissible banner appears for staff
users across the app (`apps/schemas/context_processors.py`).

From the banner or **Schemas** (`/schemas/`):

- **View diff** (`/schemas/updates/<pk>/diff/`, superuser-only) shows what
  changed — added/removed classes and slots for a schema update, or new
  terms for an ontology update.
- **Apply** (`/schemas/updates/<pk>/apply/`, superuser-only): schema updates
  apply synchronously with an "activate immediately" option; ontology
  updates apply on a background thread since a full reload can take a while,
  and you're told to check back rather than waiting on the request.
- **Dismiss** hides that banner for your session only — it doesn't cancel
  the update check or hide it from other staff.

Equivalent from the command line:

```bash
python manage.py check_all_updates
python manage.py check_schema_updates
python manage.py update_schema --to-version v0.7.4 --activate --yes
```
