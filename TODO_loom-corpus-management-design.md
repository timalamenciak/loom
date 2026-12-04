# Loom design note: corpus building and management

Status: draft for implementation · Author: Tim (drafted with Claude) · 30 Nov 2026

## For Claude Code: how to use this note

1. **Read Loom first.** Before writing any code, produce a short mapping note: the existing models for documents/sources, projects, users/roles, annotation tasks and statements, plus the task runner, storage backend, settings layout and test setup.
2. **Fit into Loom; don't fork it.** Where this note names a model that Loom already has an equivalent of (for example `Document`), extend the existing one. Do not create a parallel one.
3. **Propose before building.** Send the mapping and a milestone plan (section 11) back for approval before writing migrations.
4. **Keep the harvest library Django-free** (section 2). It must not import Django.
5. **No live network calls in tests.** Use recorded fixtures.
6. **Never auto-exclude a document.** Machines rank and suggest; people decide.

---

## 1. Purpose

Loom needs to build, screen and manage the **corpora** that feed annotation. A corpus is a set of sources (journal articles and grey literature such as agency reports) gathered for one area and one WARP predicate group. Example: "Great Lakes, causal".

A prototype was built outside Loom as scripts: Great Lakes causal corpus v0.1, Nov 2026. It produced:
- 96 seed syntheses;
- 8,965 literature records from their reference lists and from searches for named Areas of Concern;
- 617 official Area of Concern (AOC) documents from agency sites.

This note turns that prototype into a Loom feature.

### Goals

- **Repeatable corpora.** Each corpus is driven by a versioned config, so anyone can rerun it.
- **Provenance.** Every document records *why* it is in a corpus: which seed cited it, which query found it, or which page linked to it.
- **Overlap.** One document can belong to many corpora, as one record.
- **Human screening with audit trails.** LLM pre-screening is allowed, but recorded as an automatic assertion.
- **Clean handoff to annotation.** An included document becomes an annotation task. The statements annotated from it reference the same document record.
- **Compatibility.** Import and export the v0.1 bundle format.

### Non-goals (for now)

- A full systematic-review tool (PRISMA flow, risk-of-bias appraisal). Leave room for these, but don't build them.
- Storing closed-access full text.
- Crawling arbitrary websites from inside a web request.

---

## 2. Architecture

```
corpuskit/            pure Python library, no Django imports
  sources/openalex.py   search, batch hydrate, cited_by, references
  sources/crossref.py   metadata fallback
  sources/unpaywall.py  open-access full-text locations
  crawl/                hub crawler, URL-pattern probe, link checker
  score/                lexicon scoring per predicate group, LLM screening client
  bundle.py             read/write the v0.1 bundle format
  config.py             corpus config schema (pydantic) + validation
loom/corpora/         Django app: models, task wrappers, views, admin, management commands
```

- **`corpuskit`** returns plain dataclasses or dicts. It knows nothing about Loom's database.
  - Start it as a top-level package inside the Loom repo. It can be split out later.
  - It must be usable from a notebook or the CLI: `python -m corpuskit build areas/great-lakes.yaml --out bundle/`.
- **`loom.corpora`** owns state. Each pipeline stage is a background task. The task calls `corpuskit`, then writes the results and a `HarvestRun` record.
- **Task runner:** use whatever Loom already has (Celery, RQ, django-q, or Django's tasks framework). If there is none, stop and ask; don't add one silently.

---

## 3. Data model

Names are suggestions. Map them onto existing Loom models where they exist.

### `Document` (extend Loom's existing source model if there is one)

One record per real-world source. Maps to WARP `EcoDocument`.

- `kind`: `article | report | grey_document | book | chapter | thesis | dataset | other`
- `title`, `year`, `authors` (JSON list), `venue`, `language`, `abstract`, `abstract_source` (`openalex | crossref | manual | none`)
- `doi`: normalized to lowercase, no `https://doi.org/` prefix; unique when present
- `openalex_id`: unique when present
- `canonical_url`: for grey documents without a DOI
- `url_hash`: unique when there is no DOI or OpenAlex ID
- `oa_status`, `oa_url`, `license`
- `topic`, `external_ids` (JSON, e.g. `{pmid, isbn, catalogue_no}`)
- `link_status`, `content_type`, `last_checked`
- Identity rule: DOI, then OpenAlex ID, then `url_hash`. Write a `merge_documents(keep, drop)` service that re-points every foreign key and records the merge.

### `Corpus`

- `slug`, `name`, `description`
- `predicate_group`: `causal | interaction | tolerance | recommendation | cost | implementation | criteria`. Read the list from the WARP schema registry if Loom already loads WARP; otherwise use a choices list.
- `owner`, `members` (with roles)
- `status`: `draft | harvesting | screening | ready | archived`

### `CorpusConfigVersion`

- `corpus`, `version` (integer), `config` (JSON, validated against `corpuskit.config`), `created_by`, `created_at`, `note`
- Immutable once a run has used it. An edit creates a new version.

### `HarvestRun`

- `corpus`, `config_version`, `stage` (see section 4), `status`, `params` (JSON), `started_at`, `finished_at`, `counts` (JSON), `log` (text or file), `error`
- `corpuskit_version` and `code_version` (git SHA), for reproducibility

### `Membership` (corpus ↔ document)

- `corpus`, `document`; unique together
- `roles`: multiselect of `seed_synthesis | reference_of_seed | citing_seed | unit_literature | grey_document | manual`
- `tier`: `seed | core | candidate | low | exclude_type`
- `priority_score` (float), `score_detail` (JSON: cue counts, place match, n seeds citing)
- `themes` (JSON list), `units` (M2M to `ReportUnit`)
- `status`: `candidate → included | excluded | maybe → ready_for_annotation → in_annotation → annotated`
  - The status is derived from screening decisions. It is never set directly by a stage.

### `MembershipEvidence` (why the document is here; many per membership)

- `membership`, `run` (nullable for manual additions)
- `via`: `seed_query | cited_by_seed | cites_seed | unit_query | hub_crawl | url_probe | manual | bundle_import`
- `via_document` (FK to `Document`, nullable): the seed that cited it, or the page that linked it
- `detail` (JSON: query string, found-on URL, link text)

### `CitationLink`

- `citing` (Document), `cited` (Document), `source` (`openalex | crossref | manual`), `run`
- Unique on (citing, cited). Shared across corpora.

### `ReportUnit` (administrative units for grey literature)

- Examples: AOCs, watersheds, recovery-strategy species.
- `scheme` (e.g. `glwqa_aoc`), `code`, `name`, `jurisdiction`, `status` (e.g. `listed | in_recovery | delisted`), `aliases` (JSON list of match patterns)
- Seed the 43 Great Lakes AOCs from a fixture.

### `GreyDocumentInfo` (one-to-one with `Document` when `kind = grey_document`)

- `doc_kind`: `stage_1_plan | stage_2_plan | stage_3_plan | assessment | removal_or_redesignation | delisting | technical_study | plan_update | habitat_or_restoration_plan | work_plan | guidance | presentation_or_factsheet | other`
- `issuing_body`, `harvested_from`, `found_on`, `note`

### `ScreeningDecision` (append-only)

- `membership`, `stage` (`title_abstract | full_text | seed`)
- `decision`: `include | exclude | maybe`
- `reason_code`: config-defined list, e.g. `wrong_place`, `no_relation_of_group`, `methods_only`, `not_research`, `duplicate`
- `note`
- `screener` (user, nullable), `assertion_method` (`manual | automatic`), `model_run` (FK to `LLMScreeningRun`, nullable), `created_at`
- Assertion method follows WARP TODOS §1.1: `manual` maps to ECO:0000218, `automatic` to ECO:0000203. A human confirming an LLM suggestion records `manual`, with the model run linked.
- Conflict rule (configurable): two manual decisions that disagree put the membership in a `conflict` queue.

### `LLMScreeningRun`

- `corpus`, `model_name`, `endpoint` (an OpenAI-compatible base URL from settings, e.g. the vLLM server on Nibi via llm_lab_infra), `prompt_template`, `prompt_version`, `temperature`, `started_at`, `counts`
- Per-document outputs go in `ScreeningDecision` rows with `assertion_method = automatic`, plus `detail` JSON holding the label, the relation it found and the raw response.

### `FullText`

- `document`, `file`, `source_url`, `license`, `retrieved_at`, `sha256`, `pages`
- Store a file only when the license allows it (open access with a known license). Otherwise keep the link only.

---

## 4. Pipeline stages

Each stage is idempotent and resumable, and writes a `HarvestRun`. Stages read from the database and the config, never from the previous run's files.

| # | Stage | Does | Human gate |
|---|---|---|---|
| 1 | `discover_seeds` | OpenAlex searches: place terms × synthesis terms, plus `type:review`, with `referenced_works_count > 19`. Creates candidate seed memberships. | Seed screening (tier A/B, theme) |
| 2 | `snowball_back` | `referenced_works` of included seeds → memberships + `CitationLink`s | none |
| 3 | `snowball_forward` | Works citing tier-A seeds, filtered by place terms (optional, per config) | none |
| 4 | `unit_literature` | Per `ReportUnit`: `"<unit>" AND (<family terms>)` | none |
| 5 | `hydrate` | Batch metadata (50 IDs per call), rebuild abstracts from the inverted index, Crossref fallback | none |
| 6 | `score` | Lexicon score + tier (section 6) | none |
| 7 | `llm_prescreen` | Optional. Writes automatic `ScreeningDecision`s. | none |
| 8 | `grey_harvest` | Hub crawls, URL probes and manual lists from the config; attribution to units; doc-kind classification | Coverage review |
| 9 | `link_check` | Ranged GET on every URL | none |
| 10 | `screen` | UI queue (section 7) | Yes |
| 11 | `fetch_fulltext` | Unpaywall / `oa_url` → `FullText` where licensed | none |
| 12 | `handoff` | Included + ready → annotation tasks in Loom's existing workflow | Corpus owner approves |

Run stages from the UI (owner only) and from `manage.py corpus_run <slug> <stage>`.

---

## 5. Corpus config (YAML, validated by `corpuskit.config`)

```yaml
slug: great-lakes-causal
name: Laurentian Great Lakes — causal
predicate_group: causal
places:
  include: ["Laurentian Great Lakes", "Great Lakes basin", "Lake Erie", "Lake Ontario", "Lake Huron",
            "Lake Michigan", "Lake Superior", "Georgian Bay", "Saginaw Bay", "Green Bay", "Lake St. Clair"]
  exclude_patterns: ["African Great Lakes", "Lake Tanganyika", "Lake Victoria", "Lake Malawi"]
synthesis_terms: ["systematic review", "meta-analysis", "systematic map", "scoping review",
                  "evidence synthesis", "rapid review", "literature review", "review of", "synthesis"]
seed_filters: {min_referenced_works: 20, include_type_review: true}
themes: [invasive_species, nutrients_habs, nutrients_agriculture, contaminants, fisheries_foodweb,
         wetlands_restoration, sea_lamprey, climate_hydrology, multiple_stressors, areas_of_concern]
snowball: {backward: true, forward: {enabled: true, from_tiers: [A]}}
scoring:
  lexicon: causal_v1          # shipped with corpuskit; versioned
  thresholds: {core: 0.55, candidate: 0.35}
llm_prescreen:
  enabled: false
  model: null
  prompt: causal_screen_v1
screening:
  reason_codes: [wrong_place, no_relation_of_group, methods_only, not_research, duplicate, out_of_scope]
  dual_screen_fraction: 0.1   # share of records screened by two people
grey_literature:
  unit_scheme: glwqa_aoc
  family_terms: ["Area of Concern", "Areas of Concern", "beneficial use", "remedial action plan"]
  hubs:
    - {start_url: "https://www.epa.gov/great-lakes-aocs/list-great-lakes-aocs", path_scope: "/great-lakes-aocs", max_pages: 220}
    - {start_url: "https://dec.ny.gov/nature/waterbodies/lakes-rivers/great-lakes/areas-of-concern", path_scope: "/great-lakes/", max_pages: 40}
    - {start_url: "https://dnr.wisconsin.gov/topic/GreatLakes/AOC.html", path_scope: "/topic/GreatLakes/", max_pages: 40}
  url_probes:
    - pattern: "https://ijc.org/sites/default/files/{Name}AreaOfConcernStatusOfBeneficialUseImpairments.pdf"
      values_from: unit_aliases
  manual_list: grey/manual_docs.tsv
fulltext: {store_open_access: true, unpaywall_email: "${UNPAYWALL_EMAIL}"}
```

Secrets and emails come from settings or the environment, never from the YAML.

---

## 6. Scoring (corpuskit `score/`)

Lexicons are versioned files, one per predicate group. Start with `causal_v1`, taken from the prototype.

```
score = 0.6 · min(cue_count, 10)/10        # if an abstract exists
      | 0.45 · min(title_cues, 2)/2         # title-only fallback
      + 0.25 · place_match
      + 0.15 · min(n_seeds_citing, 3)/3
      − 0.20 · non_relational_cue           # taxonomy, checklist, protocol, primer, software
```

- Types `editorial | erratum | letter | paratext | peer-review` get `exclude_type`.
- Score and tier are ranking hints only, and are recomputed on demand.
- Store `score_detail` so the UI can show why a record ranked where it did.

### LLM pre-screen prompt

The prompt is versioned and stored with each run. It asks:

> Does this title and abstract report a relation of type ⟨group⟩ between named variables in ⟨area⟩?

Expected output, as JSON:

```json
{"label": "yes|no|unclear", "relation": "...", "evidence_span": "..."}
```

Constrained or JSON-mode decoding is recommended. Validate the output, and log failures rather than guessing.

---

## 7. Interface

1. **Corpus dashboard:**
   - counts by tier, status and role
   - a run history table
   - a stage buttons panel (owner)
   - a **coverage table** for report units: units × document count × kinds, with thin units highlighted
2. **Config editor:** YAML with server-side validation and a diff against the previous version. Saving creates a new version.
3. **Seed screening:** list of candidate syntheses with title, venue, year and reference count. Set tier (A/B/exclude) and theme; bulk actions.
4. **Screening queue**, sorted by priority score (pluggable: later, ASReview-style active learning):
   - Keyboard: `j/k` move, `i/e/m` include/exclude/maybe, `1–9` reason code, `n` note.
   - Show the title, the abstract with cue words highlighted, the place matches, the LLM suggestion (marked as automatic), and provenance ("cited by 3 seeds: …").
   - Separate tabs for conflicts and for dual-screen samples.
5. **Document detail:**
   - metadata and links
   - the provenance trail (all `MembershipEvidence`)
   - corpora it belongs to
   - screening history
   - citation neighbours
   - full-text status
6. **Grey documents view:** filter by unit, jurisdiction, kind and link status; inline fix for unit attribution.
7. **Export:** the v0.1 bundle, plus a WARP-ready `EcoDocument` YAML/JSON for included documents.

Permissions follow Loom's roles. Suggested: owner (config, runs, handoff), screener (decisions), viewer.

---

## 8. Handoff to annotation

- `handoff` creates one annotation task per included document, in Loom's existing task model. Each task links `Document` and `Corpus`.
- Statements annotated from the document reference it as their source (`EcoDocument`). Carry the corpus `themes` and `units` as suggested `place` and `ecosystem_context` hints. They are suggestions only; never prefill them as asserted values.
- Re-running a harvest must never delete or alter memberships that already have annotation tasks. It may only add evidence.

---

## 9. Import, export and bundle compatibility

- `manage.py import_corpus_bundle <zip> --corpus great-lakes-causal` loads the v0.1 bundle:
  - `gl_causal_corpus.jsonl` → Documents + Memberships
  - `seed_syntheses.csv` → seed memberships with tier and theme
  - `aoc_documents.csv` → grey Documents + `GreyDocumentInfo` + unit links
  - `cited_by_seeds` → `CitationLink`s
- Records the import as a `HarvestRun` with `via = bundle_import`.
- **Acceptance test:** importing the v0.1 bundle and exporting it again reproduces the same record count (8,965 literature, 617 grey, 96 seeds) and the same IDs.

---

## 10. Lessons from the prototype (build these in)

**OpenAlex**
- Page with `cursor=*`, 200 per page. Hydrate 50 IDs per `openalex_id:` filter.
- Send `mailto`. Check the current OpenAlex docs for authentication and rate limits before shipping.
- About 82% of listed references resolved to OpenAlex works. Log unresolved counts per seed.

**Abstracts**
- About 40% of references (mostly Elsevier) have no abstract in OpenAlex or Crossref. Score them on title only, and flag them in the UI.

**Formal syntheses are scarce regionally**
- About 15 of 96 Great Lakes seeds were formal syntheses. Tier B (narrative syntheses) carries the coverage. The seed screen must allow it.

**Grey literature**
- **Hub pages that cover several units** (one state page for five AOCs): attribute each document from its own title, URL and found-on page, never from the hub label. Use `ReportUnit.aliases`.
- **Sites to handle specially:**
  - JS-rendered sites (e.g. the Bay of Quinte RAP) need a manual list or a headless fetch.
  - Some sites block scripted access (e.g. the Hamilton Harbour RAP site).
  - Some government domains (canada.ca) refused requests from the cloud workspace's network.
- **Crawler etiquette:** depth ≤ 2, a path scope and a polite delay. Respect robots.txt and send an identifying user-agent with a contact address.
- **Link checks:** use a ranged GET (`Range: bytes=0-1023`). Some servers reject HEAD.

**Security**
- Treat downloaded pages and PDFs as untrusted. Don't execute or render them unsanitized.
- Parse PDFs in a worker, not in the web process.

---

## 11. Milestones

1. **M1. Models and import/export.** Models, migrations, admin, the bundle import/export command, a read-only dashboard and document detail. *Done when* the round-trip acceptance test (section 9) passes.
2. **M2. OpenAlex stages.** `corpuskit` sources, config schema, stages 1–6 as tasks, run history UI. *Done when* rebuilding Great Lakes from the config reproduces at least 95% of v0.1 records.
3. **M3. Screening.** Seed screen, screening queue, decisions and conflicts, LLM pre-screen client and run records. *Done when* 200 records are screened with keyboard only, and the LLM run is logged with its prompt version.
4. **M4. Grey literature.** Crawler, probes, manual lists, unit attribution, coverage table, link check. *Done when* the Great Lakes grey set has ≥ 600 documents across ≥ 41 AOCs.
5. **M5. Full text and handoff.** Unpaywall fetch, license gate, annotation task creation. *Done when* included documents appear in the annotation queue, and statements link back to them.

---

## 12. Open questions for Tim

1. Does Loom already have a source/document model? Should WARP `EcoDocument` be the canonical schema for it?
2. Which task runner and storage (local, S3-compatible) does the Loom deployment use?
3. Should screening be required to be dual for some share of records, as in the systematic map protocol? What is the conflict-resolution rule?
4. Who may run harvests: owners only, or screeners too?
5. How should community and Indigenous knowledge sources be handled? They should never be harvested automatically; add them manually, with a consent and CARE record. Is a `care_status` field on `Membership` enough, or do these need their own flow?
6. Should LLM pre-screen labels ever hide records from the queue, or only reorder them? (Recommended: reorder only.)
