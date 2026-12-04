# Architecture

*Technical documentation, for developers.*

Loom is a Django application on PostgreSQL that annotates papers with WARP.
This page describes how its parts fit; `CLAUDE.md` gives the rules they keep,
and [Development](development.md) how to work on them.

## The frame and the groups

WARP is a SEPIO profile: every claim is an `EcoStatement` (subject,
predicate, object, scope, the passages it comes from) of one *predicate group*
(causal, interaction, recommendation, tolerance, cost, implementation,
criteria ...), gathered in a `StatementSet` with the nodes (`CausalNode`,
defined from WARP's node templates as a `NodeDefinition`), source document
(`EcoDocument`), agents (`EcoAgent`) and supporting records the statements
use.

Loom builds around that *frame* and names its classes and slots in one place,
`apps/warp/core/policy.py`, asserted against the schema by tests. It never
names a group. Everything about a group (its statement class, predicates,
slots, the collections it uses, its scripts) is read from the project's
pinned WARP release, so a group added to WARP gets a form, a workbook sheet,
an extraction topic, checks and export in both workflows with no Loom code.

```
            ┌───────────────────────── apps/warp/core (no Django) ─────────────────────────┐
WARP repo ─►│ snapshot ─► WarpSchema ─► formspec / binding ─► fragment ─► assemble ─► worker │
 (acquire)  │ registry     groups,      forms and posted      one unit's   StatementSet  runs │
            │ manifest     collections, data checked          statements   with IDs     WARP's│
            │              plans, hints against the release                             scripts│
            └──────────────────────────────────────────────────────────────────────────────┘
                     ▲                         ▲                          ▲
         apps/warp (pins, upgrade)   apps/annotation (manual)   apps/interstitial (models)
                                              ▲                          ▲
                              apps/documents (docling text, spans) · apps/projects · apps/audit
```

## Apps

| App | What it holds |
|---|---|
| `apps/warp/core` | Framework-free WARP core. `warp_snapshot` (registry, acquire, approve, verify, load), `warp_adapter` (`WarpSchema`: groups, collections, reference targets, derivation and check plans), `hints`, `policy`, `formspec` and `binding` (forms from slots; posted data bound against the release), `synth` and `contract`, `warp_fragment` (one unit's statements, checked), `warp_assemble` (a `StatementSet` under identity rule `warp-tool-identity/2`), `warp_validate` and `worker/` (WARP's scripts in a persistent process per release), `warp_identifiers` and `warp_terms` (WARP's register, an HTTP-cached OLS/Wikidata/ELMO gateway, `TODO:` placeholders), `excel` (workbooks). Imports the standard library, `yaml`, `linkml_runtime` and `openpyxl` only. |
| `apps/warp` | Per-project pins (`pins.py`): the release a project uses, the upgrade report, moving a project; system checks that every pin is approved and acquired; `manage.py warp`. |
| `apps/documents` | `DocumentText`: one docling conversion per document, made in the worker; its canonical text is what every span indexes. `TextSpan`, the reader, passage search. `bibliography.py`: after a PDF upload is converted, the fields Crossref establishes replace its title, authors, year, journal and DOI. |
| `apps/projects` | Projects, membership and roles (the creator is the *owner*, who alone changes settings), documents (PDF upload, RIS, bundles), assignments and their workflow, the admin dashboard and bulk assignment, work sessions (active time) and the time-on-task report, access policies (`policies.py`), and the job queues the worker runs (`jobs.py`). |
| `apps/annotation` | The manual workflow: models, services, fragments, the annotate and review pages, term lookup, whole-set checks (`checking.py`), export, workbooks and the graph preview. |
| `apps/interstitial` | The interstitial sentences workflow. `engine/` is framework-free (it imports `apps.warp.core` and nothing else of Loom): extraction, verification, fitting and grounding with models, behind `ReviewService`. The app adds storage, views and the page's JSON API, the job steps, model endpoints and audit. See the [interstitial overview](interstitial/README.md). |
| `apps/audit` | `AuditEvent` and `emit()`; every write goes through it. |
| `apps/accounts` | Users (with ORCID). |

The manual and interstitial apps never import each other;
`tests/warp/test_boundaries.py` enforces the boundaries above.

## WARP releases

`config/warp/registry.yaml` (format `warp-registry/1`) lists the approved
releases with the facts recorded at approval (WARP and CAMO versions, upstream
commits, groups, rule versions) and names the default. A snapshot,
`config/warp/snapshots/<commit>/`, is a copy of one commit's Git objects with a
`manifest.json` of SHA-256s; every load verifies it against the manifest and
the facts, so a tampered or mixed snapshot fails instead of producing
annotations against the wrong schema. The runtime never reads a WARP
checkout.

A project pins one release (`Project.warp_commit`). Each manual annotation
(`AnnotationSet.warp_commit`) and interstitial paper records the release it
was made on. Moving a project moves its open manual annotations that bind
against the new release; submitted work and interstitial papers stay.

`config/warp/loom_hints.yaml` (format `loom-warp-hints/1`) holds optional UI
hints (widget overrides, slots shown first) and the script order for
releases that do not declare `warp_derivation` / `warp_checks` themselves.

## A manual annotation, end to end

1. **Text.** On upload, a `DocumentText` conversion is queued; the worker
   runs docling and stores the canonical text. The annotate page waits for it.
2. **Forms.** `formspec` turns the statement class of the chosen group (or the
   node, document, agent or collection class) into fields, widgets by slot
   kind: enums, numbers, dates, terms (with lookup), references to nodes,
   statements and records, nested inlined classes, repeatable rows. Hints only
   reorder and restyle.
3. **Binding.** `binding.bind` turns posted `slot__idx__child` keys into a
   record, refusing what the release does not allow and any reference to a
   handle the annotation lacks. The services store the record as JSONB, with
   its passages as spans.
4. **Quick check.** On every save, the statement with what it reaches becomes
   a fragment, checked in process: LinkML, unknown fields, identifiers.
   `draft → complete` is allowed only while that check is current and passes.
5. **Whole-set check.** In the worker (`checking.py`), the passing statements
   are assembled into one `StatementSet`, derived, checked and rendered by
   WARP's own scripts from the snapshot. Each statement keeps its plain-language
   rendering; the set keeps the messages.
6. **Review and export.** Reviewers move statements to reviewed and gold. An
   export assembles the finished statements, runs WARP's checks, and is offered
   only if exactly what is written passes; the audit event records its SHA-256,
   the WARP commit and schema version, the identity rule and the exporter.

## An interstitial paper, end to end

1. **Paper.** On first open, `apps/interstitial/services.open_paper` makes an
   `InterstitialPaper` from the document's PDF, pinned to the project's
   release, with the project's default group and models.
2. **Steps.** The page (`static/interstitial/review.js`) calls the JSON API;
   each step (`convert`, `extract`, `annotate`, `assemble`, `align`, `judge`)
   is queued as an `InterstitialJob` and run by the worker through the
   engine's `ReviewService`. `convert` and `extract` share the document's
   `DocumentText` conversion.
3. **Decisions.** Verifying sentences, accepting annotations and corrections
   are engine calls made through `services.perform`, which audits each one.
4. **Checks and export.** Model-fitted statements are fragments of the same
   format as manual ones, checked, rendered and assembled by the same core
   (steps 4 to 6 above). Only accepted, current, valid annotations are
   exported, and submission is refused until every verified sentence has one.

The [interstitial overview](interstitial/README.md) has the detail.

## The worker

`python manage.py process_jobs --watch` (the `interstitial-worker` service in
development, `worker` in production) runs the registered queues one job at a
time: docling conversions, interstitial steps, and whole-set checks of manual
annotations. WARP's scripts run in a persistent subprocess per release,
at most `WARP_MAX_WORKERS` (default 2) at once, least recently used closed
first.

## Front end

Django templates with HTMX and Alpine.js, no build step. Plain modules in
`static/js/`: `span-select.js` (passages in the canonical text),
`warp-form.js` (repeatable rows, span choice), `term-lookup.js`,
`graph-preview.js` (vis-network, vendored), `session-timer.js` (active time:
heartbeat and idle pause), `upload-progress.js` (upload feedback); the
interstitial page is `static/interstitial/review.js`. The project dashboard's
filters and bulk-assign bar are a small Alpine.js component in
`templates/projects/project_detail.html`. The in-app help pages are templates
in `templates/docs/`.
PDF.js displays the PDF; offsets never come from it.
