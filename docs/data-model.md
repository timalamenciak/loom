# Data model

*Technical documentation, for developers.*

Loom keeps a thin relational layer for what it queries (who, which document,
which group and status, when) and stores WARP content as JSONB exactly as the
form bound it. WARP slots are never columns, so a new WARP release needs no
migration.

## Accounts and projects

**User** (`accounts`): Django's user, plus `orcid`. In exports the annotator
is an `EcoAgent` with their full name (or username); the ORCID is not yet
written there.

**Project** (`projects`): `name`, `description`, `created_by` (the owner,
who alone changes the project's settings),
`warp_commit` (the pinned WARP release), `workflow` (`manual` or
`interstitial`: how every document in the project is annotated; it changes
only until work starts, through `services.set_project_workflow`),
`interstitial_settings` (JSONB: default predicate group, models, judge and
controlled-language switches).

**ProjectMembership**: `project`, `user`, `role` (`annotator`, `reviewer`,
`admin`).

**Document**: `project`, `source` (PDF upload, RIS import, manual), `pdf_file`,
`sha256`, bibliographic fields (`title`, `authors`, `year`, `doi`, `journal`,
`abstract`) and `ris_raw`. These become the statements' `EcoDocument`. For
a PDF upload, the fields Crossref establishes replace the uploaded ones once
the PDF is converted (`apps/documents/bibliography.py`).

**Assignment**: `project`, `document`, `annotator`, `assigned_by`,
`workflow` (copied from the project when assigned: the record of how this
work is done), `status` (`assigned`, `in_progress`, `submitted`, `reviewed`,
`returned`), `has_validation_issues` and `validation_issues` (what the
annotator's submission flagged, for the reviewer).

**WorkSession**: `assignment`, `annotator`, `started_at`, `ended_at`,
`active_seconds`, `idle_seconds`, `open_seconds`, `source`. Only
`active_seconds` (tab visible and the annotator active) counts as labour.

## Text and spans

**DocumentText** (`documents`): one docling conversion of a document:
`conversion` (the heading mode), `status` (pending, running, done, failed),
`canonical_text`, `markdown`, `sha256`, `extractor_version`, `error`, and
timestamps. Both workflows annotate this text.

**TextSpan**: `document`, `document_text`, `start_char`, `end_char`, `text`,
`text_source`, `created_by`. Offsets index `document_text.canonical_text`, so
two annotators' passages of one paper are directly comparable. Spans belong
to the annotator who made them.

## A manual annotation (`annotation`)

**AnnotationSet**: one per manual assignment. `assignment` (one to one),
`document_text`, `warp_commit` (the release it is bound against),
`selected_terms` (JSONB: terms the annotator chose, for WARP's grounding
check), `last_handle`, and the last whole-set check: `check_status`
(pending, running, done, failed), `check_result` (JSONB: messages by
statement and general, what was included and skipped, a hash of what was
checked), `check_requested_at`, `check_finished_at`.

**Node**: `annotation_set`, `handle` (`node:h1` ..., unique in the set),
`name`, `template`, `record` (JSONB: the `CausalNode`), `definition` (JSONB:
the `NodeDefinition`: template, fillers, refinements), `spans`, `created_by`.

**SupportingRecord**: `annotation_set`, `collection` (the `StatementSet` slot
it belongs to, as the release names it), `handle`, `label`, `record` (JSONB).

**Statement**: `annotation_set`, `handle` (`@s1` ...), `group` and
`predicate` (indexed, for listing), `status` (`draft`, `complete`,
`reviewed`, `gold`), `record` (JSONB: the group's statement, with references
kept as handles), `spans`, `validation` (JSONB: the quick check: its
fragment hash, WARP commit, LinkML messages, unknown fields, identifier
problems), `rendering` (JSONB: WARP's sentence for it and what the sentence
leaves out, with the fragment hash it was made from), who created, reviewed
and adjudicated it, and when.

Handles become WARP identifiers only on assembly, under identity rule
`warp-tool-identity/2`: `warp:statement/<paper>/assignment-<pk>/m-s<n>`, so two
annotators of one paper never collide.

## Interstitial (`interstitial`)

**InterstitialPaper**: `identifier`, `assignment` (one to one), `state` (JSONB: the
paper's sentences, verifications, fits and acceptances), `predicate_group`,
`busy`, `warp_commit`. Working files live in
`MEDIA_ROOT/interstitial/papers/<identifier>/`.

**InterstitialJob**: one step of a paper for the worker: `paper`, `step`,
`profile`, `status`, `requested_by`, `error`, timestamps.

**LLMEndpoint**: a model the workflow may call: `key`, `label`, `enabled`,
`backend`, `model`, `base_url`, `api_key` or `api_key_env`, its generation
settings, and whether it is the default for each step (`default_extract`,
`default_annotate`, `default_judge`).

## Audit (`audit`)

**AuditEvent**: `actor`, `ts`, `action` (for example
`annotation.statement.create`, `annotation.statement.status`,
`assignment.submit`, `assignment.review`, `assignment.return`,
`annotation.export`, `annotation.import`, `project.warp.upgrade`,
`interstitial.paper.open`, `interstitial.paper.restart`, `interstitial.job.done`,
`interstitial.export`), `target_type`, `target_id`, and `diff` (JSONB: what
changed; for exports and imports, the file's SHA-256, the WARP commit and the
exporter or format version). Append-only.

A reviewer's note is not copied anywhere else: the annotator's queue and work
pages read it from the latest `assignment.return` event of a returned
assignment (`projects.services.return_notes`).

An interstitial paper started again is detached from its assignment
(`InterstitialPaper.assignment` set to null) rather than deleted; its
`interstitial.paper.restart` event names the paper it replaced.
