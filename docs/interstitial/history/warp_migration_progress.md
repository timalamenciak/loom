# WARP migration progress

The handoff between sessions for `dev_plan-11-24-2026.md`. Each step adds a
section: dependency commit, what changed, commands and results, decisions,
unresolved issues, next step.

## Dependency

| | |
|---|---|
| Release | timalamenciak/warp `draft-0.7.0` = `130d694d9247c6bc7679411303f5933f1572160c` (tree `eaf315ac19a22f6cf702d577e5333943321b4cc0`) |
| Schema / CAMO / renderer | 0.7.0 / 0.10.0 (SHA-256 `6a2261c6…864f`) / `warp-rosetta/2` |
| Configuration | `warp_dependency.yaml` |
| Snapshot | `warp_snapshots/130d694d9247c6bc7679411303f5933f1572160c/` (96 files, `files_sha256` `36b2cde23ef02f75308f62f5d320003b2df15b23b4a7728a1e7b612e80107fe9`) |
| Acquisition checkout | `C:\Users\Tim Alamenciak\Documents\RacoonLab\repos\warp` (on branch `update/camo-0.10.0` @ 88d491a, *not* the release; read only through Git objects) |
| Rollback copy of the pre-migration sources | `_pre_warp_baseline_2026-11-24/` (SHA256SUMS inside) |

## Baseline (2026-11-24, before any change)

- `python -m pytest -q -p no:cacheprovider` → **165 passed** in 39 s.
- Python 3.12.2; linkml 1.11.1; linkml-runtime 1.11.1; PyYAML 6.0.2;
  rdflib 7.0.0; jsonschema 4.25.1.
- No pre-existing failures.

## Step 1 — dependency snapshot (done 2026-11-24)

Changed files:

- `warp_snapshot.py` (new): configuration loader, acquisition from Git
  objects, manifest (`warp-snapshot/1`), verification, `load()`, CLI.
- `warp_dependency.yaml` (new): the pinned release, expectations, acquisition
  checkout, snapshot root and the known OWL limitation.
- `test_warp_snapshot.py` (new): 17 tests on a synthetic Git repository.
- `.gitignore`: `warp_snapshots/`, `_pre_warp_baseline_*/`.
- `dev_plan-11-24-2026.md`: review notes and decisions section.

How it works:

- `acquire` resolves the configured commit in the checkout and, when a tag is
  configured, checks the tag resolves to the same commit (a moved or stale tag
  is reported and refused, never followed). It reads the files with
  `git ls-tree` + `git cat-file --batch`, so the checkout's branch and working
  tree are irrelevant. Included: schema (with vendored upstream), OWL
  relations, templates, config, vocab, scripts, docs (not proposals/html),
  examples, tests, README/CLAUDE/TODOS/CHANGELOG/requirements/Makefile.
  Excluded: generated `project/`, `patterns/`.
- Required files (`REQUIRED`) and local schema imports (followed
  recursively) must be present, or acquisition fails before writing anything.
  Writing is staged and renamed into place, so a failed acquisition leaves no
  partial snapshot.
- The manifest records commit, tree, tag, per-file SHA-256 and Git blob,
  `files_sha256` over the file list, schema id/version/imports, CAMO version
  and hash, UPSTREAM.md commits, the seven registered groups with their
  registry annotations, every script's `RULE_VERSION`, WARP's requirements, the
  acquiring interpreter and package versions, the known limitations and
  capabilities (`owl_export_validated: false`).
- `load` (no Git, no network) checks: manifest format, commit = configured
  commit, `files_sha256`, every file's hash, no file outside the manifest
  (catches a mixed snapshot), required files, imports, then the expectations
  (schema/CAMO version and hash, CAMO and SEPIO commits, renderer rule, the
  group list) and WARP's requirements against this interpreter. Every problem
  is listed in one `SnapshotError`.
- Refresh: `acquire --refresh` re-reads the commit and requires identical
  bytes; `acquire --revision <rev>` writes a separate snapshot; `--pin` rewrites
  `commit`/`tag` in the config, after which `verify` fails until `expect` is
  updated on purpose.

Commands and results:

- `python manage.py interstitial warp_snapshot acquire` → snapshot written.
- `python manage.py interstitial warp_snapshot verify` → `OK: WARP 0.7.0 @ 130d694d9247, 96 files verified.`
- From the snapshot root, WARP's own checks over its released examples:
  `check_statements` 0 errors/0 warnings (10 files); `check_refs` 549 references,
  0 unresolved; `check_values`, `check_tolerance`, `check_cost`, `check_sites`
  0 errors; `render_statements --check` every slot covered and every value
  rendered (warp-rosetta/2).
- Derivation from the snapshot (strategies → projects → propositions, `--names`
  over all sets) reproduces all seven committed `*.derived.yaml` exactly when
  parsed. Byte comparison differs only because Python on Windows writes CRLF.
- `python -m pytest -q -p no:cacheprovider test_warp_snapshot.py` → 17 passed.
- Full suite after the step → see the Step 2 entry (unchanged behaviour; the
  existing modules were not edited).

Decisions:

- The OWL DL limitation lives in the config and is copied into the manifest
  (`known_limitations`, `capabilities.owl_export_validated: false`). ROBOT is
  never consulted; loading succeeds with no `robot` (tested with `PATH=""`).
- WARP's `dosdp` requirement is skipped in the compatibility check: only
  `make patterns` uses it.
- The existing web app and CLIs are unchanged; they still fetch CAMO for
  legacy behaviour until Step 9 integrates the adapter.

Unresolved: none for this step.

Next: Step 2 (import-aware adapter, digests, isolated worker).

## Step 2 — adapter, digests and worker (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_adapter.py` (new): `WarpSchema`, `build_digest`, `template_digest`,
  `open_schema` (one compiled schema per verified snapshot), small CLI
  (`groups`, `digest`, `inspect`).
- `warp_worker.py` (new): runs a snapshot's own scripts in a child process.
- `model_support.py` (new): the CAMO-free half of `schema_test_support.py`
  (prompt parsing, output schemas, `ModelCaller`/`OpenAICompatCaller`/mock and
  dry-run callers, usage, `LinkmlChecker`, `normalize`). Moved verbatim.
- `schema_test_support.py`: keeps the CAMO parts (identifier minting,
  `CamoSchema`, Rosetta) and re-exports every `model_support` name, including
  the private ones the CAMO code used, so all existing imports are unchanged.
- `conftest.py` (new): `warp_release` / `warp_schema` fixtures (skip with the
  acquire command when the snapshot is absent).
- `pytest.ini` (new): keeps pytest out of the baseline copy, the snapshot
  (which carries WARP's own tests), saved papers and run directories. Before
  it, pytest collected `_pre_warp_baseline_*/schema_test.py` and failed on a
  duplicate module name.
- `test_warp_adapter.py` (new): 21 tests.

Adapter contract (`warp-adapter/1`, authoring policy `warp-authoring/1`):

- Groups come only from registry annotations (`warp_group`,
  `warp_statements_slot`, `warp_propositions_slot`, `warp_proposition_class`,
  `warp_identity_extras`, `warp_identity_rule`, `warp_derived_by`); the
  predicate enum is the induced range of `predicate`. Seven found.
- Slots are SchemaView induced slots (imports, is_a, mixins, slot_usage,
  any_of resolved by LinkML). Each `SlotView` has a kind (class, reference,
  enum, curie, literal), the reference target for references (proposition,
  statement, document, agent, node, site, strategy, criteria_set),
  `warp_allowed_prefixes`, pattern, and a role:
  - `unused`: WARP's renderer config marks it unused and nothing nearer in
    the is_a chain renders it, for classes the renderer reaches (the same
    rule as `render_statements.reachable`/`check_config`).
  - `derived`: the groups' propositions lists, `assessments`, and every slot
    whose schema description says DERIVED (statement `proposition`, cost
    transfer slots, project fields, strategy identity fields).
  - `tool_filled`: id, type, contributions, recordMetadata, reportedIn,
    dateAuthored, original_text, source_spans, camo_edge_id, profile_version,
    and CAMO's loom-filled node slots.
  - `authored`: everything else.
- `inspect()` reports group counts, unknown fields (closed world, through the
  `type`-aware walk), values in unused slots, derived collections present,
  and LinkML `StatementSet` validation through the existing `LinkmlChecker`.
- Digest `warp-digest/1`: header with the handle contract (references are
  local handles: `@s1`, `node:h1`, `@source`; never a proposition hash),
  then the selected groups' statement classes plus shared evidence, node,
  node-definition, study-result, strategy, site and criteria-set structures,
  with every reachable inlined class and enum, rules in full. A causal-only
  digest is about 39 k characters (CAMO's was 17.6 k): WARP adds evidence
  lines, node definitions, study results and the shared structures.
- Isolation: the adapter only reads files, so two snapshots can be open in
  one process (`open_schema` caches by snapshot path and `files_sha256`).
  Anything that imports WARP's scripts goes through `warp_worker`: a
  persistent child per snapshot with only that snapshot's `scripts/` on
  `sys.path` and its root as working directory; scripts are imported once and
  called through `main(argv)`. First call ~2 s (linkml import + schema),
  later calls ~20 ms. A script's exception or non-zero exit is a result; a
  dead worker is restarted. `persistent=False` gives one process per call.

Commands and results:

- `python manage.py interstitial warp_adapter groups` → seven groups; implementation derived by
  `derive_projects.py`.
- All 17 released example files validate as `StatementSet`, with no unknown
  fields and no values in unused slots.
- Worker: `check_refs`, `check_statements` and `render_statements --check`
  on the released examples exit 0 from the snapshot.
- `python -m pytest -q -p no:cacheprovider` → 203 passed (165 baseline + 17
  Step 1 + 21 Step 2).

Decisions:

- `camo_digest.py` and the CAMO classes are untouched: the CAMO path is the
  existing modules; the WARP path is the new ones.
- Where WARP's renderer config and its schema disagree in spirit (SEPIO's
  `description` is "unused" for statements but used by study results), the
  adapter follows WARP's own reachability rule rather than inventing one.

Unresolved: none for this step.

Next: Step 3 (versioned review state, annotation envelope, freshness).

## Step 3 — review state, envelope, freshness (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `review_state.py` (new): formats, finding fields (documented in the module
  docstring), annotation envelope, the freshness rule, upgrade.
- `web_app.py`: `Store.read` upgrades format-2 papers (idempotent) and returns
  legacy papers untouched; `Store.save` never stores computed freshness;
  `current_annotation` delegates to `review_state.freshness`; every reply that
  returns a paper goes through `reply()`, which attaches `freshness` to each
  finding and a `freshness_summary`.
- `static/review.js`: `current(f)` now reads `f.freshness.exportable`; the
  duplicate JavaScript freshness rule is gone.
- `test_review_state.py` (new): 24 tests.

Contract:

- Formats: legacy CAMO (no `format`; read as saved, never migrated on read)
  and `interstitial-review-state/2` (`format`, `schema` {kind, dependency},
  `assembly` for the paper-level StatementSet, `history`). Unknown formats
  are refused with a message.
- Envelope `interstitial-annotation/1`: `kind`, `finding_revision`, `inputs`
  + `inputs_hash`, `model`, `dependency`, `fragment` + `fragment_hash`,
  `drafts` (raw model output, appended on every fit), `manual_edits` (each with
  the fragment it replaced), `validation`/`grounding`/`rendering` (each
  recording the `fragment_hash` it was computed from), `residue`, `calls`,
  `review` (decision pinned to inputs and fragment hashes), `error`. A refit
  carries drafts forward and keeps superseded manual edits.
- Freshness `interstitial-freshness/1`, one function for web, CLI and export:
  `none`, `failed`, `stale` (refit needed: sentence revision/text, quotation,
  bibliographic source fields, snapshot commit + files hash, prompt/digest/
  grounding/fit versions, model backend/model/endpoint/effort/temperature/
  structured/thinking/max tokens, per-finding group/template choices),
  `unvalidated` (fragment changed: revalidate, no model call), `invalid`,
  `needs_review` (open terminology/routing items, or rejected), `current`
  (valid draft), `accepted` (export-ready). `rendering_stale` is separate, so a
  renderer change never forces a refit. Legacy papers keep their old rule
  (verified, same revision, no error, current grounding version) and report
  `legacy: true`; for them `current` is still exportable, as before.
- Not inputs: Crossref retrieval logs, model labels and timeouts, unconfirmed
  study fields.

Commands and results: `python -m pytest -q -p no:cacheprovider` → 227 passed
(203 + 24). The 72 existing web tests pass unchanged.

Unresolved: the WARP `AnnotationContext` is built in Step 6/9 from the
snapshot and prompts; until then the web app passes none, which only affects
format-2 papers (none exist yet).

Next: Step 4 (extraction broadened to all seven categories).

## Step 4 — broadened extraction (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_mode_prompts.md` (new): prompt version `warp-mode/1`, stage `extract`
  (Step 6 adds `fit`). Schema-agnostic: it names no WARP class or slot.
- `warp_prompts.py` (new): parses `## Stage: <name>` sections (System, User,
  Output schema) and the version line; refuses a file with a missing block.
- `warp_extract.py` (new): the shared extraction contract for web and CLI —
  `run` (one call + checks), `extract`, `postprocess` (idempotent, no model),
  `summarize`, `DEFAULT_SECTIONS`.
- `web_pipeline.py`: `Pipeline.extract_warp` (same conversion cache and
  Crossref lookup as the CAMO path; the reviewer's checked sections are sent
  and nothing is excluded afterwards). The CAMO `extract` is unchanged.
- `test_warp_extract.py` (new): 12 tests on a synthetic dune-restoration
  article covering all seven categories.

Extraction contract (`warp-mode/1#extract`, code `warp-extract/1`):

- Each finding: `finding_id`, `sentence` (standalone, all quantities,
  conditions, comparators, hedges), `original_sentence`, `source_span`
  {section, text verbatim}, `kind` (result, null_result, association,
  mechanism, prediction, general_claim, guidance, method_report, aim, other),
  `topics` (cause_effect, species_interaction, guidance, tolerance,
  cost_or_effort, work_carried_out, criteria_assessment, other — several
  allowed; plain words, not WARP group names, so extraction never decides
  schema fit), `attribution` (authors_data, authors_claim, cited) with
  `cited_source`, `hedging`, `depends_on`, and the review fields.
- Code checks (flags, never deletion): quotation exact/fuzzy/not found against
  the whole article; section read from where the quotation sits; cited
  findings kept and flagged (`attributed_to_cited_source`), a quotation with a
  citation in the authors' voice flagged (`quotation_cites_other_work`);
  hedges lost (`hedge_not_in_sentence:<w>`) and certainty added
  (`certainty_word_not_in_source:<w>`); near-duplicates (>= 0.90) flagged.
- Scope: web — the reviewer's checked sections, references included if left
  checked; nothing excluded afterwards. CLI — `DEFAULT_SECTIONS` = methods,
  results, discussion, conclusion (methods added so work carried out, costs
  and sites reach review; the abstract is still out because it restates the
  results); aims are exempt from the section scope because they become study
  results' stated goals.
- Coverage is stored with the run: sections sent (index, heading, key,
  depth, words), characters sent, counts by kind, topic and section,
  excluded, unverified quotations, cited items, near-duplicates.
- Saved verified sentences are never regenerated: the web app still refuses
  a second extraction (tested).

Commands and results: `python -m pytest -q -p no:cacheprovider` → 239 passed.

Decisions:

- `extract_findings.py` (the CAMO annotation CLI) and the CAMO schema-test
  stage 1 keep their prompts and defaults: they are the legacy path and their
  numbers must stay comparable with earlier runs. The WARP CLI gets the new
  defaults (Step 10's `warp_cli.py extract`).
- The CAMO path's study-level reading (`web_source.study`, which fills CAMO
  SourceDocument study fields) is not run for WARP papers: WARP holds study
  facts as EcoStudyResult/EcoDocument, decided in Step 6.

Unresolved: none for this step.

Next: Step 5 (template-aware terminology grounding).

## Step 5 — template-aware grounding (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_grounding.py` (new): `WarpGrounder`, `PrefixMap`, `Register`,
  `Target`, `eligibility`, `guard`, `proposal`, `signature`,
  `check_identifiers`.
- `warp_mode_prompts.md`: stages `ground` (plan nodes, a node template per
  node or none, one concept per variable, place and unit terms) and
  `reconcile` (match, local, propose, hold over retrieved candidates only).
- `test_warp_grounding.py` (new): 13 tests, fake gateway and mocked model.
  Test identifiers are in a 9000000 range and are not real terms.

Grounding contract (`warp-grounding/1`):

- Targets are qualified: `template:<id>.<var>` (needs an OWL class under the
  variable's `allowed_prefixes`) or `<Class>.<slot>` (`EcoStatement.place`,
  `Quantity.unit`: individuals/concepts under the slot's
  `warp_allowed_prefixes`). Restrictions are never applied by slot name
  across unrelated classes.
- Node templates are the `class_expression` templates only; a plan that picks
  `management_strategy` or `site` is told those have their own structures,
  and an unknown template is reported, never created. Variables the template
  lacks are refused.
- Candidates: TS4NFDI (reusing `web_grounding.Gateway`, its HTTP cache and
  its refusal to cache partial federated answers) plus the snapshot's local
  register (`vocab/local`). IRIs are compacted with the schema + template
  prefix map. Obsolete records are dropped before the model sees them (and
  listed); every remaining candidate carries its `ineligible` reasons for its
  target (prefix, record identifier, SKOS concept for a class variable, local
  class as a slot value, deprecated register entry with its replacement).
- Guard after the model: `match` needs a retrieved, eligible, defined record
  (taxa may lack a definition); `local` needs an eligible register entry;
  `propose` needs a complete lookup, a target that accepts a local term, not
  a taxon, and a retrieved broader if one is given. Anything else holds.
  In this release no template variable lists `term`, so filler proposals are
  always held with that reason; place proposals become `place:` drafts.
- Output: `node_drafts` (CausalNode: `node:hN` handle, name, entity_type,
  entity_term = first grounded filler or the source's words, which the
  `uriorcurie|string` slot allows), `node_definitions` only when every
  template variable is grounded, `slot_values`, `selected_terms`,
  `proposals` (status draft, review pending, upstream `to_request` for
  classes / `not_checked` for places; never published), `unresolved` (label,
  target, why, `lookup_complete`, proposal), the full per-concept audit and
  call records. An incomplete lookup is never treated as absence.
- Caching: model calls are cached under `<paper>/grounding_warp/model_cache`
  keyed by version, stage version, model settings (not label) and exact
  prompt text; HTTP under `http_cache`; an audit per finding under `audits`.
  `signature()` is what a recheck compares before refitting.
- `check_identifiers` (`warp-identifiers/1`) classifies by slot: reference
  slots need handles (`@s1`, `node:h1`, ...) or WARP record IDs (warp:, stmt:,
  orcid:, doi:, ...) and refuse ontology terms; CURIE slots, CURIE-shaped
  values of `uriorcurie|string` slots and template fillers need a selected
  term, a registered local term, or `TODO:`, under the allowed prefixes;
  `X:TODO_y` under a real prefix is refused; record ids are assembly's;
  literal strings (a sentence with "3:1") are not identifiers. The CAMO
  path's `web_grounding.check_identifiers` is unchanged.

Commands and results: `python -m pytest -q -p no:cacheprovider
test_warp_grounding.py` → 13 passed.

Unresolved: the unit target uses WARP's `Quantity.unit`; CAMO's
`QuantityValue.unit` (used by `dose`) has no `warp_allowed_prefixes`, so its
values are checked as retrieved terms only (Step 6 passes them through the
same check). Logged for Step 8's value checks (`check_values.py`).

Next: Step 6 (fitting statements, evidence and provenance).

## Step 6 — fitting statements, evidence, provenance (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_fit.py` (new): `WarpFitter` (route, fit, annotate → envelope),
  `build_fragment`, `strip`, `source_records`, `annotator_agent`,
  `as_statement_set`, `check_fragment`.
- `warp_mode_prompts.md`: stages `route` (WARP's `docs/annotation-tests.md`,
  read from the snapshot, decides the groups; `unresolved` and `no_fit` are
  answers) and `fit` (statements and supporting records under handles, with
  placement rules and the judgements the model must not make).
- `warp_grounding.py`: handles may name another finding's statement
  (`f3/@s1`); an enum value in an any_of class|enum slot (a cost's `object:
  total`) is not a reference.
- `test_warp_fit.py` (new): 20 tests, mocked responses.

Fragment contract (`warp-fragment/1`, code `warp-fit/1`, provenance
`warp-provenance/1`):

- `records` is StatementSet-shaped under handles: `@s1..` statements,
  `@s1-el1..` evidence lines, `@r1..` study results, `@c1..` criteria sets,
  `@agent-1..` agents the source names, `node:hN`/`site:hN` nodes (grounding's
  node drafts and definitions first), sites/strategies keyed by their node.
  Paper-level handles: `@source`, `@author-1..n`, `@cited-1`, `@annotator`.
- Code writes: id, type, `statementText` (the reviewed sentence; for a split
  finding each statement keeps the model's part and the whole finding stays in
  the envelope), `original_text` and `source_spans` (the verbatim quotation,
  section only if it is a DocumentSectionEnum value), `reportedIn: [@source]`,
  `dateAuthored` (publication year), author contributions (`@author-n`, or
  `@cited-1` for a cited finding, none when no authors are known), record
  metadata (creation time, annotator contribution by `@annotator`), evidence
  assessor contributions on proposed evidence lines.
- Removed from model output (listed in `removed`): unknown, unused, derived
  and tool-filled slots at every level; statement direction/strength/score
  except CriteriaStatement's verdict; evidence lines without a stated
  direction (never made neutral); links that are not statement handles
  (a guessed `warp:prop/...` is removed). `evidence_type` defaults to
  `not_stated`. A model-written `strength` (CAMO certainty grade) is kept in
  `preserved` for review, never converted.
- Refused (listed in `refused`, an open item): statements in a group that was
  not routed; nodes without a fresh handle; agents not named in the sentence
  or quotation; criteria sets without version/concept/a named issuer;
  criteria statements without such a set or without a verdict;
  sites/strategies without their node.
- Source metadata: EcoDocument gets title, doi, pmid and the publication
  year (`dateAuthored`); authors become `EcoAgent`s (researcher, person) with
  author contributions; journal, study period and every other lookup field
  stay in `source_records().unmapped` with their provenance (review bundle),
  never as invented EcoDocument fields. Study dates never become publication
  dates.
- Validation (`check_fragment`) runs on the fragment as a StatementSet with
  its context (document, authors, annotator, cited agent): LinkML closed
  world, unknown fields, and `check_identifiers`. Open items: routing not
  resolved, no statement, refusals, unresolved terminology, model-judged
  evidence lines. `valid` is None when LinkML could not run.
- The reviewer may force the groups (`annotate(..., groups=[...])`); that
  choice is a freshness input and only that digest is sent.
- A failed model call becomes an envelope with `error` and the drafts so
  far; it never discards earlier results.

Commands and results: `python -m pytest -q -p no:cacheprovider` → 272 passed.

Decisions:

- The annotation model is an `EcoAgent` with `subtype: software` and no
  `agent_kind`: none of AgentKindEnum's values (researcher, practitioner,
  ..., synthesis_pipeline) describes it, and an unset optional value is more
  honest than a wrong one. Human reviewers are added at assembly from the
  acceptance record (Step 7).
- Cited findings: reported in the current article (`reportedIn @source`),
  authored by the cited work (`@cited-1`, named only as the source cites it),
  with a stub document for the cited work.

Unresolved: none for this step.

Next: Step 7 (assembly and derivation).

## Step 7 — assembly, identities, derivation (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_assemble.py` (new): `Assembler`, `Identities`, `derive`,
  `resolve_links`, `ungrouped`, `build`, `paper_key`.
- `test_warp_assemble.py` (new): 16 tests, running WARP's own derive and
  `check_refs` scripts from the snapshot in the worker.

Identity rule `warp-tool-identity/1` (full table in the module docstring):
paper key = DOI (`doi-10.9999-dune`) or `upload-<paper id>`; document
`warp:doc/<paper>`; authors by position per paper (never merged by name);
the annotation model `warp:agent/tool/<model>`; a configured reviewer
`warp:agent/reviewer/<name>`; agents the source names by normalized name
within the paper; statements `warp:statement/<paper>/<finding>-s<n>` (finding
IDs are stable across sentence edits, so a statement keeps its ID through
edit history); evidence lines/contributions/results by statement and
position; nodes with a definition `node:d-<sha12>` over template, canonical
CURIE fillers, refinements and the node's structural fields (so the same
definition is the same node across findings and papers, as an OWL class
should be); nodes without one `node:<paper>-<sha10>` over the whole
normalized record (merged only when identical); sites per finding and handle
(never by label); strategy local nodes per finding (WARP canonicalizes);
criteria sets `crit:<paper>/<hash>` over concept, issuer, version. Every
minted ID keeps its full inputs; one ID from two different inputs raises
`AssemblyError` (no reliance on short hashes alone).

Derivation: `derive_strategies` → `derive_projects --names self` →
`derive_propositions --names self`, over the complete assembled set, in the
snapshot worker; WARP's identity rule is untouched (dose differences do not
split a proposition; tested). Links: `justified_by`/`explained_by` resolve
to the cited statement's derived proposition, `outcome_reported` to the
statement; a link to an ungrouped statement (scope missing/unclear) is
removed with a reason and the statement is reported in `ungrouped`.
Subsets: statements citing anything outside the assembly are excluded
transitively with the reason; unreferenced supporting records are pruned by
reachability from statements, study results and criteria sets.

Results: every reference in assembled outputs resolves (`check_refs` 0
unresolved), LinkML valid, derivation is a fixed point (re-deriving the
output changes nothing), input order does not matter, two sources share one
proposition while keeping separate statements, scope splits propositions,
IRI and CURIE fillers give one node, canonical strategy and project records
are derived (`about_project: proj:...`). `python -m pytest -q -p no:cacheprovider`
→ 288 passed.

Intentionally changed IDs: none (no IDs existed before this step). The tool
never authors open-question propositions; the fit stage cannot write
propositions at all.

Next: Step 8 (layered validation, WARP rendering, fit metrics).

## Step 8 — validation, readback, fit metrics (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_validate.py` (new): `validate`, `validate_fragment`, `fidelity`,
  `render`, `term_labels`, `classify`, `fit_metrics`, `aggregate`.
- `warp_worker.py`: a `task` call (JSON in, JSON out) for functions that read
  results WARP's scripts only print; `warp_worker_tasks.py` (new) holds them
  and runs only inside a snapshot's worker (`render`: WARP's `Renderer`,
  `check_config`, `render_statement` per statement, proposition texts apart).
- `warp_fit.py`: `WarpFitter(full_validation=True)` records the layered
  validation of the fragment (assembled alone and derived) in the envelope.
- `warp_grounding.py`: the identifier check skips derived records (WARP's
  output, which WARP's own scripts check).
- `test_warp_validate.py` (new): 18 tests.

Validation contract (`warp-validate/1`): one result per check with layer,
check, validator, version (snapshot commit for WARP scripts), `ran`, `ok`
and messages {severity, message, statement_id, finding_id, path}. Layers:
response (stage output schemas, enforced by the callers), LinkML
StatementSet, WARP `check_statements` + `check_refs`, WARP `check_values` +
node definitions through WARP `expand_nodes` + the tool's identifier check,
WARP `check_tolerance` + `check_cost` + `check_sites`, and source fidelity
(quotation verified; `original_text` is the quotation; `statementText` is the
reviewed sentence for single-statement findings; negation stated in the
wording). WARP's scripts run unmodified from the snapshot; their messages are
attributed to statements and findings by the IDs they name. `valid` is False
on any error, None when any check did not run (a missing validator is not a
pass), True only when everything ran clean. Fragments are validated with
their context by assembling them alone (`validate_fragment`), and the whole
paper after derivation.

What this surfaced: WARP's group checks are stricter than LinkML. A cost
total needs `includes_categories` (`[unknown]` allowed) and an amount with a
value needs `price_year`; a `tolerates` object must be a
`quality_of_environmental_material` node; contributions with role annotator
belong on record metadata, not statements; direction or strength on a
statement breaks SEPIO Assertion Mode; `negated` must agree with
`causal_language`. The fit prompt states the last three; the first two
appear in the digest only as WARP's slot descriptions, so a fit that misses
them is now reported invalid instead of passing. (Recorded for Step 13's
evaluation: whether to add those rules to the fit prompt.)

Readback: `render` returns, per statement, WARP's sentence (rule
`warp-rosetta/2`, the snapshot's config), the record line, values shown
beside the sentence with their reason (quoted, elsewhere), unlabelled
references and `missing` (unrendered) values; proposition text separately;
and `terms` — label, definition and source for every identifier shown, from
grounding records, template terms and the local register. No model is used.

Fit metrics (`warp-fit-metrics/1`): structured / wording-provenance / prose
/ omitted / unresolved terminology / invalid values, per predicate group;
provenance (ids, contributions, record metadata, reportedIn) is not counted
and the quotation counts once as wording, never as residue. `computed_fit` is
`full` only with no prose, nothing omitted, no unresolved terminology and a
valid annotation; the model's own grade is kept beside it. `aggregate`
refuses to combine metrics made under different rubric/schema/prompt
versions.

Commands and results: `python -m pytest -q -p no:cacheprovider
test_warp_validate.py` → 18 passed; full suite below in Step 9.

Next: Step 9 (web review workflow).

## Step 9 — web review workflow (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_pipeline.py` (new): `WarpPipeline` shared by web and CLI —
  `annotate_finding` (ground → route/fit → layered validation → WARP readback
  → metrics; the only part that calls a model), `revalidate`, `correct`
  (practical corrections by statement handle and slot path, or a full
  structured replacement, both stripped of what a reviewer may not write and
  revalidated), `review` (accept / reject / clear), `assemble` (draft or
  accepted-only paper StatementSet, derived, validated, rendered).
- `web_app.py`: `create_app(..., warp=, caller_factory=, gateway_factory=,
  reviewer=)`. With `warp`, new papers are format-2 WARP papers; the server
  starts only after verifying the snapshot and fetches nothing for WARP papers
  (`--camo` fetches CAMO/EcoSKOS only to re-annotate legacy papers, which stay
  readable without it). Freshness in every reply is computed with the WARP
  context (snapshot, prompts, model profile, group choices). New: `choices`
  in PATCH (per-finding group choice), `POST .../findings/<id>/review`,
  `POST .../findings/<id>/correct`, job `assemble`. The annotate job fits only
  missing/failed/stale verified sentences, saves each result at once, keeps an
  earlier annotation when a retry fails (`failed_attempts`), never stores a
  result for a sentence edited or unverified meanwhile, then rebuilds the
  paper. Reviews and corrections are refused while a job runs or when the
  version is stale (409).
- `static/review.js`, `static/review.css`, `templates/review.html`: the WARP
  panel per finding (status from the server with reasons, statements with
  WARP's readback, attribution by name, evidence lines, nodes and fillers
  with term labels, unresolved terminology, validation messages by check,
  "not run" checks, residue, computed vs model fit, accept/reject/clear,
  scope correction, group choice, structured editor, raw drafts and edits),
  and the paper panel (validity, exclusions, ungrouped, derived
  propositions, out-of-date notice). Legacy papers render as before.
- `warp_fixtures.py` (new): offline fixtures (fake conversion/extraction,
  mocked model, fake gateway, synthetic dune paper) and `python
  warp_fixtures.py serve PORT` for a manual review with no model or network.
- `warp_fit.py`: a node with no node definition (source wording only) is an
  open item ("needs terminology review"), found during the browser review.
- `WEB_INTERFACE.md`: "WARP papers (the default)" section.
- `test_warp_web.py` (new): 14 end-to-end tests.

Tests: upload → convert → extract → verify → annotate → assemble; accept,
correct, re-accept with no model calls; structured editor protects
provenance and refuses derived slots; model and bibliographic changes stale
annotations (and a model change back un-stales them); a sentence edit refits
only that sentence; group choice is an input; partial failure keeps
successes; a failed retry keeps the earlier annotation; a terminology outage
is visible, not fatal; version conflicts and empty reviews are refused;
restart recovery and refresh; the assemble job makes no call; a legacy CAMO
paper loads with its old rule and refuses re-annotation without `--camo`.
The 72 legacy web tests pass unchanged.

Manual browser review (in-app browser, fixture server, no model or network):
the causal finding (F1) shows WARP's readback with the interval and timing,
attribution, scope, and its two node definitions with grounded fillers; the
mixed finding (F2) shows the causal statement and the recommendation, whose
readback cites the linked causal proposition; accepting F2 shows
"accepted"; changing F3's scope to contingent saved a manual edit,
revalidated without a model call and marked the paper out of date; **Rebuild
paper** derived the new "Sometimes, it is not the case that ..." proposition.
No console errors. Fixes made from the review: attribution shows author names
instead of handles; undefined nodes flag terminology review.

Timing: one annotation spends about 4 s in WARP's checks and derivation
(seven check scripts, three derive scripts and the renderer in the
persistent worker), after removing a duplicate assembly. Acceptable for a
background job; noted for Step 13.

Next: Step 10 (exports and CLI parity).

## Step 10 — exports and CLI parity (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_export.py` (new): `statement_export` (accepted-only assembly,
  derived, validated; refused with every reason unless `valid is True`; the
  written bytes are re-read and compared with what was validated),
  `review_bundle` (`interstitial-warp-review/1`), `filenames`
  (`<stem>.warp.statements.yaml`, `<stem>.warp.review.yaml`).
- `web_app.py`: WARP papers download through `warp_export`
  (`?variant=schema` → StatementSet or 409 with reasons; `?variant=full` →
  bundle, always). Legacy CAMO downloads are unchanged.
- `static/review.js`: WARP button labels; the StatementSet button needs an
  accepted annotation, the bundle button any annotation.
- `warp_cli.py` (new): `extract`, `verify` (`--finding`, `--all-exact`,
  `--ignore`), `fit` (`--groups f2=causal,recommendation`, `--refit`;
  missing/failed/stale only; saves after every finding), `accept`
  (`--reject`, `--reviewer`), `validate` (`--accepted-only`), `report`,
  `export`, `fit-run` (a schema-test run's eligible findings fitted with WARP,
  marked `unreviewed`, with `warp_report.json` per-group metrics). Works on
  the web app's paper directory layout; refuses legacy CAMO papers.
- `warp_mock.py` (new): mechanical offline answers for every WARP stage
  (`--mock`), fixture answers for the fixture sentences.
- `README.md`: "WARP (the default for new work)" section; the CAMO modes are
  labelled legacy. `WEB_INTERFACE.md`: "WARP downloads".
- `test_warp_export.py` (new): 10 tests.

Results: the StatementSet is refused until something is accepted, while the
bundle is always available with every draft; an export of two accepted
findings contains exactly their statements with author, annotator and
reviewer contributions and passes WARP's `check_statements`, `check_refs`,
`check_values`, `check_cost`, `check_tolerance`, `check_sites` and
`render_statements --check` from the snapshot; edited (stale) findings drop
out and the bundle says why; a tampered fragment whose stored validation and
acceptance were forged to look valid is still refused at export, with the
LinkML reason; web and CLI exports of the same saved paper are equal when
parsed (StatementSet exactly; bundle findings and statement set, timestamps
aside); the CLI workflow verify → fit (mock) → no refit of current work →
export refused → accept → validate → export works on a copied web paper.

Decisions:

- The CAMO commands (`extract_findings.py`, `schema_test.py`,
  `schema_test_report.py`, `schema_test_mock.py`) are left as they are, for
  existing runs and as the CAMO side of the comparison. WARP's CLI is
  `warp_cli.py`; `fit-run` is the bridge from a schema-test run (its findings,
  guardrails and paper list) to the WARP pipeline. Option changes: none to
  the CAMO commands.
- The export uses the configured annotation profile for freshness (web: the
  paper's selected model; CLI: the model recorded on the annotations), so an
  annotation made with a different model is stale and not exported.

Next: Step 11 (vocabulary helper and proposals).

## Step 11 — vocabulary proposals (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_vocab.py` (new): `collect` (paper directories, review bundles,
  StatementSets; offline), `write_workspace` (`proposals.yaml`
  `warp-vocab-proposals/1` + `review.tsv`, edits kept for unchanged
  proposals), `lookup` (incomplete searches only, through the cached TS4NFDI
  gateway; injectable/offline), `apply` (dry run by default; `--write` into a
  WARP working copy given as `--destination`).
- `vocab_helper.py`: `vocab_helper.py warp ...` routes to `warp_vocab`; the
  EcoSKOS commands are unchanged (legacy and independent).
- `VOCAB_HELPER.md`: "WARP proposals" section; the EcoSKOS part retitled.
- `test_warp_vocab.py` (new): 7 tests.

Contract: the schema source (snapshot and its register), the terminology
sources (grounding audits; TS4NFDI only on `lookup`) and the proposal
destination (a WARP working copy) are separate and explicit; the old
assumption that the schema directory also holds `causalmosaic.yaml`, the
EcoSKOS TSV and its builder belongs to the EcoSKOS mode only. Items are
`local_class`/`local_concept` drafts (merged across papers with every
occurrence), `reuse`, `lookup_incomplete` (not evidence of absence),
`no_match`, `deprecated_in_use` (with the replacement) and `placeholder`.
`apply` enforces WARP's register rules (register prefixes only, no concept ↔
class promotion by prefix, no duplicate IRI, label and definition, the fields
each upstream status needs), refuses the snapshot as destination, and tells
the curator to commit upstream and pin a new snapshot. Nothing is published
and no annotation is changed.

Commands and results: `python -m pytest -q -p no:cacheprovider
test_warp_vocab.py` → 7 passed.

Next: Step 12 (migrating saved CAMO work).

## Step 12 — migrating saved CAMO work (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `migrate_camo.py` (new): `detect`, `papers` (saved web papers, CAMO
  review/graphs downloads, schema-test run directories), `map_record`
  (`warp-from-camo/1`, WARP README section 5), `fragment_for`,
  `migrate_paper`, `apply` (preview/apply), `refit`, CLI `preview | apply |
  refit` (`--quick` skips WARP's scripts).
- `review_state.py`: an envelope with `origin: migration` is stale only when
  the sentence, quotation, source record or WARP release changes; prompt,
  model and grounding versions do not apply to it, so Annotate never refits it
  automatically.
- `warp_grounding.py`: a WARP record reference (`node:...`) in a CURIE slot
  without allowed prefixes (CAMO's `mediator_node_ids`, `comparator_node_id`)
  is a reference, not an unverified term (found by the migration tests).
- `warp_pipeline.py`: assembly tolerates an annotation without a model
  record (migrated ones carry the CAMO annotation's model instead).
- `test_migrate_camo.py` (new): 9 tests.

Mapping: subject/predicate/object/negated, scope, causal_language,
comparator, ecosystem_context, temporal_extent, dose, dose_level → same
names; the 13 causal features → `predicate_qualifiers`; `direction` →
`predicate_qualifiers.causal_direction`; `strength` →
`predicate_qualifiers.effect_strength`; `context_dependence` → `context`;
edge `id` → `camo_edge_id`; node ids → `node:hN` (old-to-new `node_map`,
`edge_map` in the envelope and report; node references inside mediation,
moderation and comparators remapped); original sentence, source spans and
source document → rewritten from the finding as for any WARP annotation.
Preserved in the report (not invented as slots): `evidential_basis` (an
evidence line needs a direction nobody assessed), `certainty_grade`,
`annotation_confidence`, `annotation_notes`, `fcm_weight(_source)`, CAMO
node workflow fields, `annotator`/`annotation_timestamp` (kept as the
annotation's model and time), seasons outside SeasonEnum (never guessed from
calendar windows). Unresolved (reported, open item): anything else, and
references to undefined nodes. Earlier CAMO: `claim_strength` →
`causal_language`; `token_or_type` → scope by WARP's default (token →
assertional, type → prototypical) with a review item. Every source field is
counted as mapped, preserved or unresolved (tested against the fixture's full
field list).

Review history: reviewed sentence, generated sentence, quotation, sentence
verification and revision are kept on the finding; the CAMO record, its
model, timestamps, fit, residue and grounding (lookup history) are the
envelope's first draft (`migrated_from_camo`). A verified CAMO sentence stays
verified; its WARP annotation is never accepted by migration (open item
"migrated from CAMO: review the converted structure"). Schema-test findings
come in as `pending` (they were never reviewed).

Safety: preview writes nothing; apply writes only under `--out` (default
`migrated_warp/`) with a new paper ID; originals are byte-identical after
apply (tested, and confirmed on the real data below); re-running on an
unchanged source keeps the earlier output; one finding's mapping failure is
recorded and the rest continue; the paper is assembled and its references
checked (`paper_closure` in the report, or why it could not be).

Real-data preview (no writes, no network): the saved web paper
`web_data/567f2b10…` (CAMO 0.10.0) — 25 annotations migrated, 9 findings
without an annotation, 1,505 fields mapped, 35 preserved
(`evidential_basis`), 0 failed. `gemma_goldset` (10 papers, CAMO 0.10.0) —
all fits migrated; unresolved fields are 41 × `state_or_change_qualifier`
written on an edge (a CAMO node slot: the known schema-test fit error) and 14
× an edge subject naming a node the record does not define. Both are defects
in the saved CAMO records that migration now reports instead of carrying.

Follow-up for the user: run `python manage.py interstitial migrate_camo apply web_data/<id>`
when ready; it does not touch `web_data`. Migrated papers can then be copied
into `web_data/` to review them in the interface.

Next: Step 13 (release gate and evaluation preparation).

## Step 13 — integration and evaluation release gate (done 2026-11-24)

Dependency: draft-0.7.0 @ 130d694 (unchanged).

Changed files:

- `warp_eval.py` (new): track A `freeze` (seeded, kind-stratified sample of
  findings the CAMO fit stage fitted), `fit` (the same sentences through the
  WARP pipeline), `compare` (side by side, versions recorded, rubrics not
  conflated); track B `sample-papers`, `extract` (through `warp_cli`),
  `extract-report` (refuses to pool different versions).
- `test_warp_eval.py` (new): 3 tests (mocked mechanics).
- `eval/frozen-a-gemma_goldset.json` (40 sentences, seed 20261124: 18
  associational, 9 causal, 6 null result, 4 mechanism, 2 other, 1 prediction;
  CAMO side gemma4:31b, schema-test/3, CAMO 0.10.0) and
  `eval/papers-b-gold_set.json` (all 9 gold-set PDFs).
- `EVALUATION.md` (new): the two tracks, exact commands, what each result
  can and cannot say, and what is needed from the user.
- `README.md`: review semantics, migration, vocabulary, evaluation and
  limitations in the WARP section. `WARP_COMPLETION_REPORT.md` (new).
- `dev_plan-11-24-2026.md`: checklist marked (Steps 1–13; Step 14 not
  started).

Release gate, required items:

| Requirement | Evidence |
|---|---|
| Schema exports validate | `test_warp_export.py`: export passes LinkML and WARP's six check scripts and `render_statements --check`; an invalid payload is refused even when its stored validation was forged |
| Every exported statement traces to reviewed source material | statements carry `original_text`/`source_spans` (verbatim, checked by the fidelity layer) and only verified, accepted findings are exported |
| References resolve | `check_refs` 0 unresolved on assembled and exported sets |
| IDs and derivation repeatable | `test_warp_assemble.py`: order-independent, idempotent, derivation a fixed point; web and CLI exports equal |
| Invalid and stale records excluded | `test_warp_export.py` (stale edit dropped, bundle explains); freshness tests |
| Manual edits survive retries | `test_warp_web.py`: failed retry keeps the annotation; corrections keep drafts and edits |
| Migration losses explicit | `test_migrate_camo.py`: every field counted; real-data preview |
| Startup without fetching schemas | `web_app.py` loads the verified snapshot; `--camo` alone fetches, for legacy re-annotation |
| OWL not presented as checked | no OWL export; limitation recorded in config, manifest, README |

Commands and results:

- `python -m pytest -q -p no:cacheprovider` → **346 passed** in 1082 s;
  `test_warp_eval.py` (added after that run started) → 3 passed. 349 in all,
  0 failed, 0 skipped. Baseline was 165; none regressed.
- One test (`test_assembly_is_idempotent_and_order_independent`) took 340 s in
  the full run and 3 s alone; not reproduced. Recorded as an open item.

Unresolved (also in `WARP_COMPLETION_REPORT.md`):

- The real-model evaluation (tracks A and B) awaits the user's model,
  endpoint and spending decision.
- The fit prompt does not state WARP's cost and tolerance group rules; such
  fits are reported invalid. Decide after track A whether to add them
  (it would be prompt `warp-mode/2`).
- No template variable accepts `term:` in this release (a WARP question, not
  a tool one).
- Optional Step 14 (RDF; OWL blocked by the DL failure) not started.
- The 340 s worker stall above.

Next: run the evaluation when instructed; optional Step 14.

## Step 15 — the parallel corpus (done 2026-11-28)

Dependency: draft-0.7.0 @ 130d694 (unchanged). No prompt version changed: the
corpus records what the existing prompts already send.

Contract: every annotation is also a reusable extraction example — a passage of
prose with exact character offsets into a hashed canonical text, the
interstitial sentence written from it, the structured representation it was
fitted to, the revision history of both, and the passages that produced
nothing — exportable as JSONL usable without this application. Built as a
by-product of the existing workflow: no additional mandatory manual data entry,
and the existing formats, downloads and freshness rule unchanged.

Changed files:

- `corpus_text.py` (new, `corpus-text/1`): `canonicalize` (line breaks folded,
  nothing else), `text_sha256`, `document_id`, `text_id`, `passage_id`,
  `structure` (sections, paragraphs, sentences with offsets), `locate`,
  `context`, `unit_at`, `units_between`.
- `corpus.py` (new, `interstitial-corpus/1`): the document record, extraction
  runs (`prompt_record`, `generation_record`, `run_from_extraction`,
  `register_extraction`), passages (`passage_record`, `finding_spans`,
  `resolve_passages`), revision history (`log_revision`, `revisions`),
  coverage (`set_coverage`, `coverage`, `coverage_summary`), the export records
  (`sentence_record`, `annotation_record`, `records`) and `backfill`.
- `corpus_export.py` (new, `interstitial-corpus-export/1`): `collect` (shared
  documents and passages across papers), `statistics`, `manifest`, `write`
  (a directory of JSONL + `manifest.json` + `README.md`), `stream`/`dumps`
  (one file, manifest first, `record_type` per line).
- `migrate_corpus.py` (new, `corpus-backfill/1`): `preview | apply | verify`.
- `review_state.py`: `upgrade` defaults `corpus` (None) and each finding's
  `revisions` ([]); docstring table extended with `revisions`, `run_id`,
  `passage_ids`. Legacy papers are still returned untouched on read.
- `web_pipeline.py`: `convert`, `extract` and `extract_warp` write the
  canonical text; the CAMO `extract` records its exact prompt, timestamps and
  characters sent.
- `warp_extract.py`: `extract` records the exact system prompt, user template,
  variables and prompt hashes before the call, plus start and finish times.
- `web_app.py`: `build_corpus` after convert and extract (never inside the
  save, so a corpus failure cannot cost a conversion or a paid extraction);
  revision logging in the PATCH handler; `GET/POST
  /api/documents/<id>/coverage`; `download?variant=corpus`; corpus formats in
  `/api/config`.
- `warp_cli.py`: `corpus` (export; backfills in memory, writes nothing to a
  paper) and `cover` (list coverage, record a confirmed absence); `extract`
  registers the run; `verify` records who verified a sentence.
- `warp_fixtures.py`: a real fixture article (`article_markdown`), written
  where docling would write it, so the offline tests exercise real offsets; the
  fixture extraction carries a prompt record and timestamps.
- `templates/review.html`, `static/review.js`: one **Download parallel
  corpus** button, enabled as soon as the PDF is converted.
- `test_corpus_text.py` (20), `test_corpus.py` (31),
  `test_corpus_export.py` (20), `test_migrate_corpus.py` (12) — all new.
- `test_review_state.py`: its `paper()` fixture now upgrades its hand-built
  findings, as a paper read from disk always is.
- `CORPUS.md` (new); `README.md`, `WEB_INTERFACE.md`, `EVALUATION.md`
  (Track C) point to it.

Decisions:

- **Offsets belong to a text, not a document.** `doc:` is the SHA-256 prefix of
  the PDF; `txt:` is the hash of one canonical text of it. The real `web_data`
  holds the same PDF converted two ways, which under document-scoped ids would
  have given two different texts one set of passage ids. Sections, paragraphs,
  sentences and passages are therefore scoped to `txt:`.
- **The section split reproduces `split_headed_sections` exactly** (tested
  invariant), so `sections_synthesized` indices name the same sections in the
  corpus. Section keys and roles are copied from the paper's saved section
  list, and a length mismatch is reported, not zipped.
- **The fuzzy fallback in `locate` considers the same candidates `verify_span`
  does**, so a quotation the interface told the reviewer was not in the article
  is never quietly given offsets. Verified against all 4 saved papers: 138
  quotations, agreement on every one (107 exact, 22 fuzzy, 9 not found).
- **Nothing is derived that can be recomputed.** Only the document record,
  runs, passages and a reviewer's coverage decisions are stored; structure,
  context, coverage, revision history and annotation links are computed on
  read, so `state.json` holds no second copy of the paper.
- **A model's silence is not a confirmed absence.** `no_findings_reported` is
  what a completed run supports; `confirmed_absent` can only be set by a
  person, and `out_of_scope` is never inferred from a run that did not record
  which sections it was given (that leaves `unreviewed`).
- **The exact prompt is kept, the article is not duplicated.** The system
  prompt and user template are verbatim; a variable over 2,000 characters is
  referenced by hash and length, and `rendered_sha256` keeps the prompt as sent
  verifiable against a re-rendering from the canonical text and `sections_sent`.
- **No annotation run record.** An annotation is fitted and refitted on its
  own, and its envelope already holds the model, prompt/grounding/fit versions,
  dependency and calls; `annotations.jsonl` reports them in a run's shape.
- The corpus reports an annotation's standing against the model it was fitted
  with (`annotation_profile`), not whichever is selected in the interface now.

No fabrication, for historical records: the document identity, canonical text,
every offset, the extraction's model, prompt version, conversion and section
choice, and the annotation's drafts, corrections, failures and acceptances are
all recovered, because they were really saved. The run id is reconstructed
deterministically from the saved extraction record and marked
`reconstructed: true`; the run's timestamps, its exact prompt, and who edited a
sentence before the history existed (and the wording in between) stay absent
and are named in `gaps`, with `provenance_complete: false` on the sentence.

Backward compatibility: `apply` is additive (`corpus` block, plus `run_id`,
`passage_ids` and an empty `revisions` per finding, plus one `run_id` on the
saved `extraction` record), keeps `state.json.pre-corpus`, and is idempotent;
a legacy CAMO paper stays legacy and keeps its CAMO records; freshness,
envelope and the two WARP downloads are untouched; migration is optional
(`warp_cli.py corpus` backfills in memory).

Real-data run (on a copy; `web_data` itself was not touched): 4 papers →
`apply` and `verify` clean, 138 sentences, 126 passages per paper collapsing to
107 shared (one document, two canonical texts), 9 quotations not placed (the
same 9 the span check calls not found), 25 annotations, 4 reconstructed runs,
197 revisions; coverage 56 yielded / 84 reported nothing / 65 out of scope /
57 unreviewed / 0 confirmed absent.

Commands and results (both corpus steps together): `python -m pytest -q -p
no:cacheprovider` -> **514 passed** in 639 s, 0 failed, 0 skipped. The baseline
before Step 15 was 349; the 165 new tests are `test_corpus_text.py` (20),
`test_corpus.py` (31), `test_corpus_export.py` (26, six of them for
alignments), `test_migrate_corpus.py` (12) and `test_corpus_align.py` (35),
plus the fixture and state changes the existing suites exercise. One existing
test changed: `test_review_state.py`'s `paper()` fixture now upgrades its
hand-built findings, as a paper read from disk always is. None regressed.

Follow-up for the user: `python manage.py interstitial migrate_corpus preview web_data` reads only;
`apply` when ready.

Next: optional Step 14 (RDF); run the evaluation when instructed.

## Step 16 — semantic alignments (done 2026-11-28)

Dependency: draft-0.7.0 @ 130d694 (unchanged). **No existing prompt version
changed**, deliberately: `warp_mode_prompts.md`'s file-level version is an
input to `review_state.annotation_inputs` through `warp_fit.WarpFitter.context`,
so adding a stage to it would have marked every saved annotation stale. The
alignment prompt is its own file with its own version.

Contract: for each interstitial sentence, a versioned, schema-validated record
per semantic role saying which exact characters of the article became which
exact characters of the sentence and what was done to them, with offsets
computed from quotations rather than asked of the model, explication kept apart
from inference, implicit components declared rather than invented, and every
record exportable with the parallel corpus.

Changed files:

- `corpus_align.py` (new, `corpus-alignment/1`, records
  `corpus-alignment-record/1`, prompts `corpus-align/1`): `ROLES` (13),
  `OPERATIONS` (13, each with its evidence class and intended use),
  `PROPOSAL_SCHEMA` (what the model is asked for) and `RECORD_SCHEMA` (what is
  stored, validated as written), `locate_in_windows`, `source_span`,
  `locate_in_sentence`, `resolve`, `evidence_class`, `guards`, `coverage`,
  `validate`, `envelope`, `staleness`, `needs_alignment`, `review`,
  `source_text_for`, `items_for`, `align_chunk`, `run`, `display`,
  `records_for`, `summary_for`.
- `corpus_align_prompts.md` (new): stage `align`, one call per handful of
  findings, vocabularies filled in from the code so prompt and constants cannot
  drift.
- `corpus.py`: `passage_at` (a passage record from a location already worked
  out, used by the alignment layer), `alignment_summary` and
  `alignment_passages` on the sentence record, alignment records in `records()`.
- `corpus_export.py`: `alignments.jsonl`, `alignment_statistics`, the
  vocabularies and record format in the manifest, an alignments section in the
  exported README.
- `review_state.py`: `upgrade` defaults each finding's `alignments` to None;
  docstring table extended.
- `web_app.py`: `align_sentences` (saved per chunk, failures reported not
  raised), alignment proposed at the end of the extract job, a new `align`
  step, `GET /findings/<id>/alignments` (highlights) and
  `POST /findings/<id>/alignments/review`, vocabularies in `/api/config`.
- `warp_cli.py`: `align` command (`--finding`, `--refresh`, `--chunk`).
- `warp_fixtures.py`: `ALIGNMENTS` for the three fixture sentences and an
  `align` handler, so the offline tests exercise the real resolver and guards.
- `templates/review.html`, `static/review.js`, `static/review.css`: the
  **Semantic alignments** panel (corresponding highlights, hover linking,
  colour by evidence class), the alignment counts line and **Propose
  alignments again**.
- `test_corpus_align.py` (new): 35 tests. `test_corpus_export.py`: 6 more for
  the job, the highlights, the optional review and the export.
- `ALIGNMENT.md` (new); `CORPUS.md`, `README.md`, `WEB_INTERFACE.md`,
  `EVALUATION.md` (track C) point to it.

Decisions:

- **The model returns quotations; the tool computes offsets.** Nothing in the
  output schema accepts a character position, and the schema is closed, so one
  cannot be smuggled in. A quotation is located in the stretch of article the
  model was actually shown first and only then in the whole document, which
  both stops a short quotation ("increased") resolving to the wrong occurrence
  and makes "quote only from the supplied text" checkable
  (`outside_source_window`).
- **A label is a proposal.** `status` is decided by the checks, not the labels:
  a quotation that is not in the article is `invalid`; a `COPY` whose characters
  differ is `unverified`. The four forbidden moves each have a check
  (`modality_lost`, `certainty_added`, `negation_dropped` /
  `negation_unsourced`, `causal_strengthening`), computed over the whole
  sentence against the union of cited spans, because a hedge may be carried by
  the modality alignment rather than by the span it sat in. `INFER` or
  `GENERALIZE` lowers `certainty_added` and `causal_strengthening` from
  `problem` to `declared` - recorded either way - and never clears a lost hedge
  or a reversed negation.
- **The weakest claim wins.** An alignment that both copies and infers is
  `inferred`, so an inference can never hide inside a mostly-faithful record.
- **One side is enough.** A role the sentence added has no source span
  (`implicit`, with a reason, never an invented span); a hedge the sentence
  dropped has a source span and nothing in the sentence. Only an alignment with
  neither is invalid.
- **Alignments are their own layer.** They depend on the sentence and the
  article text alone, so `corpus_align.staleness` is a four-line rule and an
  edited sentence stales its alignments without touching annotation freshness.
  They are proposed for any sentence that is not ignored, verified or not: an
  alignment is evidence about an extraction that already happened.
- **A new proposal needs a new verdict**: an acceptance never carries over to
  re-proposed alignments. Earlier proposals stay in `drafts`.
- Identifiers are derived from the sentence, the role and the spans, so two
  runs over an unchanged sentence produce the same ids and can be diffed.
- An alignment may cite a sentence the extraction never quoted; that stretch
  becomes a passage of the corpus (`alignment_passage_ids`, kept apart from the
  extraction's own `passage_ids`), so every referenced passage identifier
  resolves.

Offline results (fixtures, no model or network): 17 alignments over the three
fixture sentences, 11 roles, all records valid, 14 copied / 2 explicated / 1
inferred, one cross-sentence alignment, mean sentence coverage 0.95; every
source span slices back out of the canonical text and every sentence span out
of its sentence, in the state and in the export.

Follow-up for the user: alignments cost one call per six sentences and are
proposed automatically with extraction. For papers already saved, run
`python manage.py interstitial migrate_corpus apply web_data` then
`python manage.py interstitial warp_cli align web_data/<id> --model <profile>`.

Next: optional Step 14 (RDF); run the evaluation when instructed.

## Step 17 — linguistic analysis and pattern abstraction (done 2026-11-29)

A non-generative layer under everything above: conventional dependency parsing
of the article and of every interstitial sentence, joined onto the semantic
roles, and abstracted into pattern levels whose shared identifiers are what a
deterministic extractor could be written against.

- `corpus_parse.py` (new): `SpacyParser` with `provenance()` and `analyse()`;
  per token text and offsets, lemma, POS, tag, dependency, head, morphology,
  sentence id and NER; per sentence the dependency tree, root predicate, voice
  with its evidence, subject and object candidates, negation, modals,
  conjunctions and coordinated clauses, conditionals, comparatives, noun
  phrases, and predicate-argument structures with a reliability note per role.
  Analyses are cached by `sha256(text)[:16]` plus a parser key (name, model,
  versions, configuration), so a parser upgrade invalidates exactly what it
  should. `LIMITATIONS` lists ten things the parser gets wrong, in the module.
- `corpus_patterns.py` (new): six abstraction levels (surface lexical,
  lemmatized, POS, dependency, semantic role, ontology-constrained) over the
  same sentence, so "Grazing increased plant diversity" and "Burning enhanced
  forb richness" share a dependency and a semantic-role pattern while keeping
  their own surface and lemma patterns.
- `warp_cli.py`: `parse` (no model, no network, no prompt) and `patterns`.
- `web_app.py`: sentences are parsed after the expensive step is saved;
  failures are reported, not raised.
- `corpus_export.py`: `parses.jsonl` and `patterns.jsonl`, with
  `parse_statistics` and `pattern_statistics` in the manifest.
- `test_corpus_parse.py` (34 tests and 2 xfail), `test_corpus_patterns.py`
  (18); `conftest.py` grew a session-scoped `spacy_parser` fixture that skips
  with the install command rather than failing.
- `PARSING.md` (new).

Decisions:

- **A parse is derived, not stored.** Nothing in `state.json` holds a parse:
  it is recomputed from the text and the parser version, and cached on disk.
  A parse that cannot be recomputed is not evidence.
- **Automatically derived structure is labelled as such.** Every record carries
  `derived_by` and `validated: False`. A dependency arc is not a validated
  semantic annotation and the export says so field by field.
- **The two xfail tests are real parser failures**, left failing on purpose:
  `en_core_web_sm` mis-parses two constructions that matter to this corpus, and
  a test that passed by lowering its expectation would hide that.

Offline results: 218 analyses over four real papers, zero offset mismatches
between a token's characters and the text it came from.

## Step 18 — controlled natural language (done 2026-11-29)

An optional third representation of each finding, between the prose and the
knowledge graph. The original quotation and the human-readable interstitial
sentence are unchanged and still exported: this is a third view, not a
replacement.

- `corpus_cnl_grammar.lark` (new): the grammar as a file, not as code
  (`[SOURCE] MODALITY NOT? PREDICATE [TARGET] CONTEXT* .`), with the registry's
  modalities, predicates and context keys substituted in at load time.
- `corpus_cnl.py` (new): a versioned registry of 12 predicates plus `NOT`,
  nine modalities and nine context keys; Earley parsing with explicit
  ambiguity; four outcomes (`parsed`, `invalid`, `ambiguous`, `empty`) and a
  typed record; a canonical serializer and an equivalence test; entity
  grounding that reuses validated identifiers and returns `unresolved` rather
  than inventing one.
- `corpus_cnl_adapters.py` (new): `CamoAdapter` and `WarpAdapter` behind one
  interface, each reporting every distinction the target schema cannot hold.
  Both were written against the actual schemas, not against a description of
  them.
- `corpus_cnl_generate.py`, `corpus_cnl_prompts.md` (new): a model writes the
  first draft; everything after that is deterministic.
- `warp_cli.py`: `cnl` (parse a sentence, print the record, the registry, the
  grammar, the mapping table, the conversions).
- `test_corpus_cnl.py` (59 tests), `test_corpus_cnl_adapters.py` (30).
- `CNL.md` (new).

Decisions:

- **A separate prompt file.** `warp_fit.WarpFitter` passes the prompt file's
  version into every annotation's freshness inputs, so editing
  `warp_mode_prompts.md` would stale every saved annotation in the repository.
  Each new model stage gets its own prompt file for that reason alone.
- **The registry keeps distinctions the surface collapses.** `INFLUENCES` is
  not `ASSOCIATED_WITH`; `PREVENTS` is not `DECREASES`; a measured null result
  is not a denied claim. Two predicates are never merged because their wording
  is similar.
- **Ambiguity is an outcome, not an error to be resolved.** A sentence the
  grammar can read two ways is reported as `ambiguous` with both readings. It
  abstains rather than silently guessing.
- **The core is schema-independent.** `corpus_cnl.py` imports no knowledge
  graph schema; the adapters do.

Offline results: 11 of 11 fixture conversions pass CAMO's own LinkML
validation; every controlled sentence round-trips through parse, serialize and
re-parse to the same record.

## Step 19 — pattern discovery and the saturation question (done 2026-11-29)

Whether scientific knowledge extraction exhibits semantic extraction
saturation is a hypothesis this tool can now investigate. It is not presented
as a result anywhere in the module, the exports or the documentation.

- `corpus_discover.py` (new): nine views over the same findings (dependency,
  semantic role, predicate family, operation sequence, feature combination,
  POS, lemma, surface, ontology-constrained), each with its abstraction level
  and whether it is structural; per-family statistics (occurrences, documents,
  journals, domains, lexical diversity, semantic-role consistency, operation
  frequencies, validation and correction rates); seeded discovery curves and
  rarefaction over repeated randomized orderings and subsamples; comparison
  across sections, journals and subdisciplines; a labelling store with
  revision history for merge, split and annotate; CSV and JSONL exports with
  the configuration and a manifest.
- `warp_cli.py`: `discover`, which also runs from an exported corpus directory,
  which is the reproducible path.
- `test_corpus_discover.py` (36 tests) over synthetic record sets, so every
  number in the test is exact.
- `DISCOVERY.md` (new).

Decisions:

- **A new wording over a known structure is a lexical variation, not a
  discovery.** Without that distinction a saturation curve can be made to say
  anything, and the hypothesis stops being falsifiable.
- **Several abstraction levels at once.** One view can saturate while another
  does not, and that difference is the finding; a single universal pattern
  representation would hide it. The test that matters most asserts exactly
  this.
- **Every analysis records its own configuration**, seed included, plus five
  caveats, so a curve can be reproduced and argued with.
- **Automation estimates are labelled as estimates** (`estimate: True`,
  `empirically_validated: False`).

Offline results: 126 findings over four real papers, 9 recurring dependency
families at minimum support 2.

## Step 20 — executable extraction rules (done 2026-11-29)

The experimental symbolic extraction subsystem: can parts of this extraction be
formalised into transparent, deterministic procedures, and which parts?

- `corpus_rules.py` (new): the declarative rule schema as data; rule documents
  with full provenance (persistent id and version, pattern families, source and
  positive and negative examples, author and generation method, revision and
  status history, validation results, known failures); a library that keeps
  every version with a digest; the matcher; output built as a controlled
  sentence that `corpus_cnl.parse` has to accept; duplicate collapse and
  conflict abstention; the four-mode hybrid pipeline; coverage that keeps
  `not_covered` and `confirmed_empty` apart; `readable()` so a rule can be
  reviewed as prose.
- `corpus_rules_induce.py` (new): template induction from validated alignments
  and dependency structures, with `candidates()`, `generalise()`, `induce_run()`
  and `from_proposal()` as the documented extension points.
- `warp_cli.py`: `induce`, `rules` (the only command that moves a status, and
  it refuses without `--by` and `--reason`), `apply-rules` (no model in either
  mode it offers).
- `test_corpus_rules.py` (58 tests), including one that greps both modules for
  model-client imports.
- `RULES.md` (new).

Decisions:

- **A rule is data, not generated code.** An induced program nobody can read is
  not inspectable, whatever its F1.
- **A rule's output goes through the grammar.** The rule emits controlled text;
  the grammar decides whether it is well formed; the adapters convert it. A
  rule whose output the grammar refuses has failed at the point of failure.
- **Abstention everywhere.** No match abstains with the failed condition named.
  Two tokens satisfying one arc is an ambiguity, not a choice. Two rules that
  disagree produce nothing. A rule that wants an ontology grounding and finds
  none abstains rather than inventing one.
- **Nothing promotes itself.** `proposed -> experimental -> validated` moves
  only through `set_status`, with an author and a reason; `PROMOTABLE` refuses
  the jumps that would skip evidence. Induction adds nothing to a library and
  `apply-rules` runs `validated` rules only.
- **`programmatic_coverage` counts the rule pathway alone**, over the passage's
  own sentences. A sentence the fallback answered is a sentence the library did
  not cover. (This was a bug in the first draft, found by a test: the coverage
  number counted model findings and sentence ids from other passages.)
- **The inducer refuses rather than approximates**: paths longer than two arcs,
  paths whose final arc is not an argument arc, both roles on one path, a group
  with two predicates, a group whose alignments declare an inference. Every
  refusal is recorded on the proposal and printed by the CLI, including on a
  run that proposes nothing - which is the run whose reasons matter most.

Offline results, and the honest state of it: two hand-written rules over 139
real interstitial sentences extracted 1 (programmatic coverage 0.007). The
uncovered sentences use `causes`, `tends to outcompete`, `resulted in`, `was
effective at` - constructions nobody has written a rule for. Induction over the
same corpus proposed nothing, correctly: its alignments are unreviewed mock
output whose arbitrary spans resolve both roles onto one token, and the
same-path guard refuses that.

Not built, and named as missing in `RULES.md`: the reproducible evaluation
framework (document-level train/validation/test partitions, precision, recall,
F1, semantic component accuracy, directionality, modality and negation
preservation, contextual fidelity, predicate classification accuracy,
per-family performance, regression tests) and the longitudinal research
metrics. `record_validation` and `record_failure` are where their results
attach; `provenance.validation` is empty on every rule in the repository today,
so nothing here is evidence that any rule works.

Next: the evaluation framework (brief 6B section 4), then the longitudinal
metrics (section 6) - both done in Step 21; optional Step 14 (RDF) still open.

## Step 21 — measuring the rule library (done 2026-11-29)

Sections 4 and 6 of the symbolic-extraction brief: a reproducible evaluation
framework and the longitudinal metrics. No model is called to produce any
number in it, and a test asserts that `evaluate` has no parameter a model could
be passed through.

- `corpus_rules_eval.py` (new): document-level partitions with a seed and a
  leakage re-check; leave-one-journal-out folds; the reference drawn from the
  corpus's own accepted controlled sentences; component-by-component comparison
  (source, target, predicate, direction, modality and its hedging, negation,
  contexts) under a strict and a relaxed criterion, both defined in every
  report; precision, recall, F1, the component accuracies, the preservation
  metrics, programmatic coverage, the abstention rate and its reasons, the
  false-positive and false-negative rates, the predicate confusion table, the
  direction reversals, breakdowns by family, journal, domain, section and rule,
  the examples, the calls and tokens avoided, and the specificity over
  confirmed-empty paragraphs; `regression` with guarded metrics; `sweep` over
  corpus sizes and `across_versions` over library versions; JSONL, CSV, a
  README and a manifest.
- `warp_cli.py`: `evaluate`, with `--split`, `--reference-level`, `--folds-by`,
  `--sweep`, `--baseline` (non-zero exit on a regression), `--save-baseline`,
  `--out` and `--record`. The `rules` listing now prints what was actually
  recorded against each rule, and says when the reference was unvalidated.
- `test_corpus_rules_eval.py` (new): 48 tests over corpora built in the test
  from real parses and real controlled sentences.

Decisions:

- **Partition by document, then check the split.** Two findings from one paper
  share its wording, authors and subject. `leakage()` re-checks the partition
  that was just made rather than trusting the function that made it.
- **The reference is the accepted controlled sentence.** It is the only
  representation that is typed and checkable, because the grammar parsed it.
  `reference_level="parsed"` exists for exploring an unreviewed corpus and
  stamps `reference_validated: False` on everything it produces.
- **A wrong answer is both a false positive and a missed finding.** Each item
  carries one reference, so recall is TP/items. Counting only abstentions as
  false negatives would let a library raise its recall by answering wrongly
  instead of declining. (The first draft did exactly that, and the reversal test
  caught it: a library that got all three findings backwards reported a recall
  of `None` rather than 0.)
- **An abstention is not a wrong answer.** Every component is uncompared and the
  item is a false negative, never a false positive.
- **Two criteria, both defined in the report.** One number called "precision"
  with no definition attached is how an evaluation becomes unfalsifiable.
- **Direction is its own metric.** `direction_accuracy` and
  `direction_reversals` exist because a reversed causal direction is the failure
  this subsystem was built to catch, and an average would hide it.
- **An unmeasured metric is `None`, never a default.** Specificity without a
  confirmed-empty paragraph is unknown, and the note says "It is not 1.0; it is
  unknown."
- **Coverage is reported, not guarded.** A library that abstains more may be a
  better library. Precision, recall, F1 and the preservation accuracies are
  guarded; so is losing the ability to measure a metric at all, and so is
  comparing two reports from different corpora.
- **Calls and tokens are an attribution, not a saving.** `llm_calls_avoided`
  counts covered items; `load_token_costs` divides each recorded call's tokens
  across the findings that shared it. Both say so in the report.
- **A recorded evaluation is not a promotion.** `--record` writes the result
  into every evaluated rule's provenance, including a rule that fired zero
  times, because "ran over 117 findings and matched none" is a measurement.
  Moving a status still needs `rules --promote` with an author and a reason.

Offline results: 48 tests pass over corpora built from real parses. On the real
four-paper corpus the framework reports what is actually there: 117 measurable
findings but **one** document (the four papers are one PDF converted twice), so
the validation and test splits come out empty and the partition says so; no
journal metadata, so leave-one-journal-out is impossible and says so; no
`confirmed_absent` paragraph, so specificity is unknown rather than 1.0; and the
two hand-written rules fired on none of the 117, giving coverage 0.0, recall
0.0 and precision `not measured`. The framework is built and honest; the corpus
it has to work on is not yet adequate, and no rule in the repository has an
evaluation worth quoting.

## Step 22 — the committed starter library (done 2026-11-30)

`rule_library.yaml`, four hand-written rules, every one `experimental`:
`rule:core:0001` active transitive directed effect, `0002` the same negated,
`0003` passive with an agent, `0004` passive association. Plus
`rule_library_baseline.json` and `test_rule_library.py` (28 tests), which is the
library's specification: what each rule does as a table of sentences and the
controlled sentences they produce, and a regression guard over an
eight-sentence corpus built in the test.

Decisions:

- **Nothing is `validated`.** `apply-rules` and `evaluate` run validated rules
  by default, so the committed library does nothing until somebody passes
  `--statuses experimental` or promotes a rule on evidence. That is the point.
- **The negated case is its own rule**, so neither it nor `0001` can fire on the
  other's sentences, and so a denied claim is never turned into a measured null.
  `NO_DETECTED_EFFECT_ON` is a different predicate and no rule here produces it.
- **`0003` exists for directionality**: the agent is the source, the grammatical
  subject is the target. Reversing them reverses every claim, and a test asserts
  the arcs rather than the output alone.
- **Association never becomes a cause**: `0004` normalizes to `ASSOCIATED_WITH`
  (non-causal in the registry) and the three directed rules exclude association
  wording.
- **The known weakness is measured, not hidden.** "The revised protocol
  increased the sampling effort." fires on `0001`, because the rule has no notion
  of what a study entity is. It is recorded as a known failure and it is one of
  the three confirmed-empty paragraphs in the test corpus, so the baseline's
  specificity is 0.6667 rather than 1.0.
- **A library edit cannot keep an old baseline.** The digest test fails as soon
  as any rule's version changes; refreshing is deliberate
  (`REFRESH_RULE_BASELINE=1`).

While writing it I had assumed a pronoun subject ("We increased the sampling
effort") would be the false positive to document. It is not: the `NOUN`/`PROPN`
constraint already excludes it. The rule is better than I assumed in that one
respect and no better in general, so the recorded weakness is the noun-subject
case that really does fire.

Baseline over the fixture corpus: 8 findings, 4 documents, coverage 0.75,
precision 1.0, recall 0.75, F1 0.8571, predicate/direction/negation/modality
accuracy 1.0 each, specificity 0.6667. Reversing `0003`'s roles fails eight
tests. These numbers are a regression guard, not a benchmark.

Next: a corpus of genuinely distinct papers with reviewed controlled sentences,
so `reference_level="accepted"` can be used on real work at all; optional
Step 14 (RDF).


## Step 23 — a second model as judge (done 2026-11-30)

`warp_judge.py`, `warp_judge_prompts.md`, `test_warp_judge.py` (65 tests). Two
stages, each with its own model profile: `judge_extraction` reads a handful of a
paper's sentences against the passages they were written from;
`judge_annotation` reads one fit against the sentence a person approved. Eight
criteria each, defined in code and filled into the prompts, so the prompt and
`EXTRACTION_CRITERIA`/`ANNOTATION_CRITERIA` cannot drift (a test fails if the
output schemas' `criterion` enums stop matching).

The decisions worth recording:

- **A judgement decides nothing, and the module is built so it cannot.**
  `warp_judge.py` imports neither `warp_pipeline` nor `web_app`; no function in
  it writes a sentence, a review decision, an acceptance or a fragment. The
  judge is asked for no records at all on the annotation stage and is shown no
  WARP digest — a judge that rewrites a fit is a second fitter, not a check on
  the first. On extraction it may offer a reworded sentence, stored as
  `suggested_sentence` and never applied. Tested directly
  (`test_a_suggestion_is_stored_as_a_suggestion_and_never_applied`,
  `test_judging_an_annotation_changes_neither_the_fit_nor_its_acceptance`).
- **The verdict is computed from the severities, not read off the label.**
  `computed_verdict` is blocking → reject, concern or an unmet criterion →
  revise, otherwise accept; an `unclear` criterion changes nothing, because a
  judge that cannot tell has not found a problem. The judge's own label is kept
  as `model_verdict` and a mismatch is recorded in
  `checks.verdict_disagreement` rather than resolved. The fixture for the NULL
  sentence is exactly this case, so the path runs offline.
- **A quotation given as evidence is checked against what the judge was shown**
  (`support.normalize`, as the extraction's quotation check does), and recorded
  `found: false` rather than dropped. A suggested rewording is run through
  `warp_extract.HEDGES` and `CERTAINTY_WORDS`, so a suggestion that loses a
  hedge or gains a certainty word says so. An unknown criterion name is dropped
  and named, so a concern the prompt never defined cannot reach the verdict.
- **Self-judging is recorded, never refused.** `self_judged` compares backend,
  model and base_url — a different temperature is the same model answering — and
  an unrecorded model on either side is *not* claimed as a match. The judge is
  told which model did the work in its own prompt.
- **Staleness follows the thing judged, not the judge.** A sentence's judgement
  is keyed by `sentence_sha256` and `finding_revision` (as an alignment is); a
  fit's goes through `review_state.record_result`, so it carries the
  `fragment_hash` and stops applying on a correction. The judge model is
  deliberately absent from `review_state.annotation_inputs`
  (`test_the_judge_model_is_not_an_input_a_fit_depends_on`): changing judges must
  make a second opinion worth asking for, not an annotation stale.
- **Judging is always last in its job and reported, never raised.** The
  sentences, their alignments, their parses and the fits are all saved before
  the judge is called, so a judge that fails or has no API key costs its own
  calls and nothing else. Both web helpers return a line for the job message.
- **`defaults.judge` in `web_models.yaml` decides whether it runs at all.**
  `none` (or **No judge** in the interface, or `--judge-model none`) turns it
  off; a value that names no profile stops the server rather than turning it off
  quietly. `warp_fixtures.MODELS_YAML` ships `judge: none`, so every existing
  web test keeps the call sequence it asserts.

One thing I got wrong on the way: the first version put the judge prompt version
into `WarpPipeline.provenance()`, which stamps a paper's schema dependency. That
would have made rewriting a judging prompt a reason to re-fit every annotation in
the tool. It is now a lazily loaded `judge_prompts` property, reported in
`/api/config` and in each judgement's own `prompt` record, and absent from
provenance.

Not done: nothing has been run against a real model, so nothing is known about
how well any model judges this work. The fixture verdicts are fixtures. There is
no panel of judges and no agreement measurement between two judges — one judge
per run, named by profile.

Next: Track D of [EVALUATION.md](../../EVALUATION.md) needs a model and a budget;
optional Step 14 (RDF).
