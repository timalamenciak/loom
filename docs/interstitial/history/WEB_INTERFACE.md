# Local annotation interface

From this folder, install the web dependencies once and start the app:

```powershell
pip install -e ".[web]"
interstitial-web
```

`python web_app.py` does the same thing and takes the same arguments.

Open **http://127.0.0.1:5000**. Use `python web_app.py --port 5001` if port 5000
is already occupied. The server binds to loopback only. There are no accounts
or hosted services for the interface. PDF text goes to the model endpoint
selected in the configuration (Spark by default).

## WARP papers (the default)

New papers are annotated in **WARP**, against the release pinned in
`warp_dependency.yaml` (draft-0.7.0, schema 0.7.0, CAMO 0.10.0). Startup
verifies the local snapshot (`config/warp/snapshots/<commit>/`) and refuses to start,
with the reason, if it is missing, tampered with or the wrong release:

```powershell
python manage.py warp acquire
```

Nothing is fetched from GitHub to start a WARP paper. Options:

| Flag | Meaning |
|---|---|
| `--reviewer "Name"` | recorded as the reviewer on annotations you accept (otherwise "local reviewer") |
| `--camo` | also fetch the latest CAMO and EcoSKOS, only needed to annotate *legacy CAMO papers* again; they stay readable without it |
| `--warp-config PATH` | a different dependency configuration |

The interface follows these six steps:

1. **Upload paper & set predicate group.** Upload a PDF and choose one predicate
   group in the upload panel. Conversion waits until you are ready.
2. **Convert PDF.** Choose the heading detection method and click **Convert PDF**.
   Check the source document once conversion finishes. **Convert again** retries
   conversion or applies another heading method before sentences are generated.
3. **Select sections & generate sentences.** Check the sections to synthesize,
   select the generation model below the section list, and click **Generate
   sentences**. The prompt uses the selected group's definition and relationships
   to extract atomic claims with verbatim quotations and attribution. The group
   is fixed when generation starts, including retries; upload again for another group.
4. **Verify or modify sentences.** Check the source quotations, edit wording as
   needed, and verify or ignore each sentence. Verification confirms wording;
   it does not accept an annotation.
5. **Annotate verified statements.** Choose the annotation model below sentence
   review and click **Annotate verified statements**. The tool grounds terms,
   fits statements to the selected group, validates them and renders them back
   into words. Annotation results appear below this button. Review their status,
   evidence, terminology and validation messages; correct scope or structured
   records as needed. **Accept annotation** confirms a current, valid result.
   Edits retain their history and raw drafts. Only missing, failed or stale
   annotations are sent again.
6. **Download results.** Download the **WARP statement set** of accepted, valid
   annotations or the **review bundle**, which includes drafts and review details.
   The paper is rebuilt automatically after annotation. **Rebuild paper** updates
   the assembly after review without another model call.

Older saved papers retain their original routing. Their predicate groups cannot
be changed during review or fitting; upload again to use a specific group.

Downloads for WARP papers are described in [WARP downloads](#warp-downloads).

## WARP downloads

Two buttons, two different things:

- **Download WARP StatementSet** (`<paper>.warp.statements.yaml`): a plain WARP
  `StatementSet` — no envelope, no tool fields — built from **accepted**
  annotations only, assembled, derived with WARP's own scripts and validated
  exactly as written. If that payload fails any check, the download is
  refused with every reason rather than handing out an invalid file. A
  statement that cites something not in the export is excluded and the
  reason is in the bundle. Each statement keeps its author, annotator and
  reviewer contributions. Released WARP tools (`check_*`, `render_statements`,
  the derive scripts) read it directly.
- **Download review bundle** (`<paper>.warp.review.yaml`, format
  `interstitial-warp-review/2`): always available, even with nothing
  accepted. Per finding: reviewed and generated sentences, the quotation,
  sentence review, the whole annotation envelope (raw drafts, manual edits,
  acceptance, grounding, fit/residue, validation, readback, metrics, calls),
  its freshness and its export decision. Plus the source record (with the
  fields WARP has no slot for), the WARP dependency and snapshot hash, and
  the export assembly with its identities, derivation log and validation.

The command line writes the same two files (`python manage.py interstitial warp_cli export`), and
the tests check the two produce the same records.

## The parallel corpus

A third download, available for WARP and legacy CAMO papers alike and as soon
as the PDF has been converted — it does not wait for an annotation, because the
prose, the sentences and the coverage are a dataset whether or not a graph was
fitted:

```
GET /api/documents/<id>/download?variant=corpus
```

`<paper>.corpus.jsonl`: one JSON object per line, the manifest first, every line
carrying its `record_type` — the source document with its canonical text and
content hash, the extraction run with its exact prompt and generation
parameters, each source passage with exact character offsets, each interstitial
sentence with its passages, surrounding context and full revision history, each
structured annotation, and what became of every paragraph of the article.
`?text=0` omits the canonical text, `?drafts=1` includes the models' raw
annotation output.

Nothing extra is asked of the reviewer: all of it is recorded as a by-product of
converting, generating, verifying, editing and accepting. The one optional human
input is confirming that a paragraph holds no finding, which is a labelled
negative a model's silence cannot supply:

```
GET  /api/documents/<id>/coverage[?status=no_findings_reported]
POST /api/documents/<id>/coverage   {"version": n, "units": [...], "status": "confirmed_absent", "note": "..."}
```

The GET is read-only and derived, and returns each paragraph's status, why it
has it, and its text. `confirmed_absent`, `out_of_scope` and `unreviewed` (which
withdraws an earlier decision) are the only statuses a reviewer can record; the
rest follow from the runs.

`python manage.py interstitial warp_cli corpus web_data/* --out corpus_2026_11` writes the same
records as a directory of JSONL files with a manifest and a README, which is
the form meant for research use. See [CORPUS.md](CORPUS.md) for the record
formats, the identifier scheme and what a historical paper is missing.

## Semantic alignments

Each generated sentence is also aligned to its source, role by role: which
exact characters of the article became which exact characters of the sentence,
and what was done to them. They are proposed in the same job as the sentences
(one model call per six findings, with the sentence-generation model) and
checked against both texts by code, so no alignment is ever built by hand.

Every sentence card carries a **Semantic alignments** panel. Opening it shows:

- the sentence with its aligned stretches marked, and each source passage with
  the matching stretches marked — hover either side to light up its partner;
- colour by what the alignment claims: green where the sentence uses the
  article's own words, blue where it makes explicit something the article's text
  settles (a resolved pronoun, an expanded abbreviation), amber where it asserts
  more than the source states;
- a row per semantic role naming the transformation operations, the evidence
  class, the validation status and any problems;
- warnings for the four things that must not pass silently: a hedge the sentence
  dropped, a certainty the article never expressed, a negation that changed
  sides, and causal wording over an association;
- the stretches of the sentence no alignment accounts for;
- **Accept alignments** / **Reject**, which is optional. The operations are what
  the model says it did, not a verified description of its reasoning.

**Propose alignments again** above the sentence list re-proposes them for every
sentence — after editing `corpus_align_prompts.md`, or for a paper extracted
before this existed. A sentence you edit makes its alignments stale, and the
next run replaces them; an ignored sentence is never aligned.

The highlights come from
`GET /api/documents/<id>/findings/<finding_id>/alignments`, which is read-only
and computed. See [ALIGNMENT.md](ALIGNMENT.md) for the roles, the thirteen
operations and the checks.

The same two jobs also run the dependency parser over the article and the
sentences, which needs no model and no network. Nothing of it appears in the
interface: it is recorded in the corpus and exported as `parses.jsonl` and
`patterns.jsonl`, and `python manage.py interstitial warp_cli parse web_data` runs it on its own
([PARSING.md](PARSING.md)). If spaCy or its model is not installed, the job
says so in one line and everything else is unaffected.

## Workflow (legacy CAMO papers)

Papers saved before the WARP migration keep this workflow and their CAMO
records. They are never rewritten when opened.

1. Drop a PDF or click the upload area (maximum 50 MB). Docling converts it
   straight away, since conversion needs no model and is the slowest step. The
   first conversion may take several minutes. Pick a **Heading levels** mode and
   click **Convert again** to re-read the PDF a different way, or to retry a
   conversion that failed. See [Heading levels](#heading-levels).
2. Check the **Source document** box at the top of the paper. Conversion fills
   it from the article's own DOI and Crossref; extraction adds what the article
   says about its study. See [Source document](#source-document).
3. Tick the sections to synthesize, then choose the sentence generation model
   and click **Generate sentences**. Only the ticked sections reach the model;
   the schema-agnostic extraction prompt is otherwise unchanged. See
   [Choosing sections](#choosing-sections).
4. Edit each sentence and click **Verify** or **Ignore**. Source quotations
   remain visible and unchanged. Edits and decisions save automatically.
   **Reset** returns a sentence to pending. Editing a verified sentence also
   returns it to pending and makes any earlier annotation outdated.
5. Choose the CAMO annotation model and click **Annotate verified statements**.
   Only verified sentences are sent, with your edited wording. Before CAMO
   fitting, the model identifies concepts, TS4NFDI searches for matching terms,
   and the model reconciles the retrieved definitions. Successful
   results are saved individually. Clicking again retries failures and missing
   results; for a result needing ontology review it repeats the terminology
   lookups and refits only when they answer differently, so a lasting no-match
   settles instead of costing a fit on every click, and a failed recheck leaves
   the earlier result in place. Changing the annotation model regenerates
   verified results with that model. Validation warnings remain visible for human review.
6. Read each annotation's **round trip** — the graph said back in CAMO's own
   words — against the sentence you verified. See
   [Reading the fit back](#reading-the-fit-back).
7. Click **Download schema YAML** for the CAMO graphs alone, or **Download full
   record** for everything the run produced. Ignored, pending, failed and
   outdated annotations are excluded from both; the full record lists those
   omitted findings separately.

The schema YAML (`<paper>.camo.schema.yaml`, `format:
interstitial-camo-graphs/1`) is the one to read through by hand. Each entry in
`graphs[]` holds the `finding_id`, the reviewed `sentence`, the `fit` verdict and
the `graph` itself; the header keeps the article, citation and schema/vocabulary
provenance. Nothing else is included, so a whole paper is tens of kilobytes
rather than the megabytes the full record runs to — the terminology lookups
alone are most of that bulk.

The full record (`<paper>.camo.yaml`) is an annotation bundle:
`annotations[].graph` contains an individual
CAMO `CausalGraph`. The surrounding data preserves the reviewed and original
sentences, quotations, model settings, fit/residue information, validation
results, and schema/vocabulary provenance. An annotation with validation
warnings can be downloaded; inspect its `checks` before downstream use. This
is not a single merged graph and the bundle itself is not a CAMO class.

Each sentence gets its own graph, but the identifiers are mosaic-wide, so the
graphs can be combined. The model is asked for local `node_0`/`edge_0` IDs and
the tool mints the real ones, following the convention `CausalNode.id`
documents: `causal_mosaic:{slugified_name}_{4-char-hash}`, hashed over the
node's own content. The same node annotated from two sentences — or two papers
— therefore mints the same ID and merges on combination, while any difference
in a structured field keeps the nodes apart. Edge IDs hash the graph ID too, so
two papers reporting the same relationship stay two claims. Minting is
idempotent, and it runs on download as well as at annotation time, so graphs
annotated before this was added export with mosaic-wide IDs without being
reannotated.

Use **Continue a saved paper** to resume. Progress and results survive browser
refreshes. After a server restart, interrupted jobs can be retried; completed
annotations are retained. Extraction is not repeated over existing reviews:
upload the same PDF again to try a different extraction model.

## Source document

The box at the top of each paper is CAMO's `SourceDocument`: the bibliographic
record and the study-level context that an evidence gap map is built from. It
is filled in two passes, because they need different things and fail
differently.

**At conversion, with no model.** The article's own DOI is read off the page and
Crossref is asked what it is. The DOI is the one the article *repeats* — a
journal prints it in the page furniture on every page, while a DOI the article
cites appears once — and the reference list is excluded, since it is full of
other papers' DOIs. Murphy 2005 is why: its own DOI first appears 11,000
characters in, so looking only at the front matter found nothing. Without a
usable DOI, Crossref is searched on the title instead, and a result is accepted
only on a strong word-for-word agreement, because a bibliographic query always
answers with something.

**At extraction, with the model.** Where and when the fieldwork happened, how it
was designed, and how much was sampled are claims in the text that no
bibliographic service holds. Only the title, abstract, introduction and methods
are sent, since that is where a paper describes itself and the rest would give
the model room to infer what was never stated. `study_design` must be an
`EvidenceTypeEnum` value or it is dropped, and
`is_sampling_effort_reported: false` is kept rather than treated as empty — a
reported absence and a silent gap are different findings.

Every field says where it came from: **Crossref**, **Crossref (differs)** with
the article's own wording beside it, or **from the article**. Crossref wins on
title, authors, year and journal, because a published record of them beats an
OCR of a title page; what the article said is kept anyway, since a disagreement
usually means the DOI is the wrong one rather than that the paper is wrong about
its own name. That case is called out as a warning. Nothing is invented: a field
is read from the article, stated by Crossref, or absent.

Only the DOI or the title goes to Crossref, and no `mailto` — that is Crossref's
"polite pool" and the address it wants is yours. Responses are cached under the
document's `crossref/` directory with their retrieval time and hash, like every
other lookup here. Crossref being unreachable is a warning on the record, never
a failed conversion.

The record is exported as `source_document` in both downloads, with
`source_document_provenance` and `source_document_lookup` in the full record.

## Reading the fit back

Under each annotated sentence, **CAMO reads this back as** renders the fitted
graph as a Rosetta Statement: the subject node, the predicate's own template,
one hedge, and the mediation, context and strength clauses. Read it against the
sentence above it. Where they disagree, the fit is wrong or the sentence says
more than CAMO can hold, and the `residue` in the expanded result says which.

Ontology identifiers render as their labels, with the identifier and the
retrieved definition on hover, so a term can be checked without opening the
grounding. The labels come from this fit's own lookups first and the local
EcoSKOS vocabulary second — what the reconciliation actually selected, not a
general-purpose name for the identifier. A term that resolved is marked; plain
words in the sentence came from free text in the record.

What a Rosetta Statement cannot say is not rendered: comparator, dose, temporal
extent, scope conditions and the philosophical features have no place in one.
A "Rendered with gaps" note lists what was dropped, and most of it is that
expected loss rather than a fault in the fit. `unresolved_curie` is the one to
look at — it means an identifier reached the record that the lookups never
selected a label for.

The round trip is rendered when the document is read, not stored with the
annotation, so papers annotated before it existed get one without being
annotated again, and every annotation is always read with the current renderer.
Reading never rewrites the saved document. The schema and vocabulary are parsed
once per CAMO snapshot and kept, so only the first read of a session pays for
it: a paper with 25 annotations renders in about 50 ms after that. A missing
round trip means the graph has no edges to state, or the paper's CAMO snapshot
is no longer on disk.

The sentence rides along in both downloads: `annotations[].rosetta` in the full
record, and a one-line `rosetta` beside each graph in the schema YAML, which is
what makes that file readable by hand.

## Heading levels

Docling's PDF pipeline detects *that* a line is a heading, not what rank it
holds: `readingorder_model.py` adds every heading without a level, and the
layout post-processor rewrites a detected title to a plain section header. So a
converted paper has no nesting of its own, and "Study Site" looks exactly like
"Methods". The **Heading levels** dropdown decides where nesting is recovered
from. Each mode caches separately, so switching re-reads the PDF rather than
handing back the previous mode's headings.

| Mode | Where levels come from |
| --- | --- |
| `docling+font` (default) | docling's stage, then the font pass if it left everything on one level |
| `docling` | docling's own heading-hierarchy stage: PDF bookmarks, then outline numbering, then font style |
| `font` | the type each heading is set in, read from the PDF with PyMuPDF |
| `flat` | nothing; every heading stays level 1, as before this existed |

`docling` needs docling 2.151 or newer (`PdfPipelineOptions.heading_hierarchy_options`),
which is why `pyproject.toml` floors it. It is off by default upstream, on the
reasoning that a wrong level is worse than a missing one.

The `font` pass ranks headings by size first, because size is what a journal
varies between a section and its subsections — 9.5pt against 8.0pt in Murphy
2005, 11pt against 10pt in a Springer paper. Where two ranks share a size, the
face separates them, and the face carrying more headings is taken to be the
shallower: Stover 2017 sets "Experimental design and treatments" at body size
and only the face (`AdvPSMER-M` against the body's `-R`) marks it as a heading
at all. It only ranks when it finds at least two distinct styles, so a paper it
cannot read is left flat rather than given invented levels, and a heading whose
line it cannot find in the PDF takes the commonest level rather than keeping the
level 1 that would rank it above everything measured. Weight and slant come from
the font *name*, not the PDF span flags, which report the same value for every
face in these articles.

On Murphy 2005 both `docling` and `font` put the four methods subsections a
level below "Methods", which is the nesting that `resolve_sections` otherwise
has to guess at. Levels can skip — docling's stage puts the methods at 3 and
their subsections at 5 — so nesting is read from the ordering of depths, never
from the gap between them, and the section list indents by rank rather than by
hash count.

Levels change how a section key is resolved. With real depths a subsection
inherits from the nearest genuinely shallower heading above it, which is what
nesting means. With a flat conversion there is nothing to read, so position
decides instead: an unmapped heading inherits the last one that did map. Depths
that are all equal count as flat, so a `flat` conversion behaves exactly as it
did before. Front and back matter inherits nothing either way.

## Choosing sections

Conversion lists every heading docling found, with the CAMO `DocumentSectionEnum`
key it maps to and its length in words. Subsections are indented under the
section they belong to when the conversion recovered levels. Only ticked sections are rendered into
the extraction prompt; the rest are never sent. The selection is saved with the
paper and recorded in the full download as `extraction.sections_synthesized`,
so an export says which parts of the article its sentences could have come from,
alongside `extraction.conversion`, the heading-level mode they were read with.

The default is the whole article minus its reference list and its back matter
(acknowledgments, funding, conflicts of interest, data availability, ORCID,
correspondence) — the sections that hold no findings of the authors' own. That
is what used to be sent, less the back matter. **Findings only** narrows to
results, discussion and conclusion; **Select all** adds the references back, and
a reference list you tick really is sent. Context sections stay a judgement
call: the prompt asks for sentences that stand alone, and dropping the methods
or the abstract takes away what the model resolves "the site" and "these plots"
against.

Two labels are worth reading before ticking:

- **inherited** means position supplied the section key, not the heading. Docling
  flattens every PDF heading to one level, so a results subsection like "Effects
  of Cover Materials and Woody Debris on Soil Properties" has nothing marking it
  as part of the results; it inherits from the last heading that did map. A
  subsection you keep still inherits from its parent even when you untick that
  parent.
- **unmapped** means no key could be resolved at all. Such a section is still
  sent when ticked; its findings just carry no section.

Some rows are not sections of the article. Docling's layout model occasionally
labels a table header row as a heading — in Murphy 2005 the row "Initial Density
in 1997 of S. canadensis (Ramets/m 2 )" became a 941-word "section" of mangled
table text inside the discussion under docling 2.88. Converting to docling JSON
instead of markdown would carry the same mislabel, because the mistake is the
layout model's rather than the serializer's, so the fix available is this list:
a phantom section is visible and can be unticked.

The choice settles once sentences exist, because the sentences were made from
it. The panel then shows what was used, greyed out. Upload the PDF again to
synthesize a different selection.

## A second model as judge

Above the sentences there is a **Judge model** selector and a **Judge again**
button. The judge reads each sentence against the passage it was written from,
and each annotation against the sentence you approved, and returns a verdict
with eight criteria and its concerns. Pick a different model from the one doing
the work: naming the same one still runs, and every judgement it makes is
labelled a self-assessment.

It runs by itself at the end of the **Generate sentences** job and at the end of
the **Annotate** job, whenever a judge is selected. Choose **No judge** to turn
it off; nothing else in the workflow changes. **Judge again** re-runs it over
sentences and annotations that already exist.

What you see per sentence, and per annotation under its fit:

- the verdict — *accept* (nothing to act on), *revise* (a concern to fix) or
  *reject* (a blocking problem) — computed by the server from the severities the
  judge gave, not taken from its label. Where the judge's own label disagrees
  with its severities, both are shown and the disagreement is called out;
- each concern with its severity and its verbatim evidence. A quotation the
  judge could not have taken from what it was shown is marked *not found in what
  the judge was shown*, which is the signal that a concern may be invented;
- each criterion met, unmet or unclear, with the judge's note;
- for a sentence, a reworded version if the judge offered one. It is a
  suggestion: nothing applies it, and the sentence box above is where you would
  make that edit yourself;
- for an annotation, the fit grade the judge would have given if it disagrees
  with *full* / *lossy* / *none*.

**A verdict decides nothing.** It does not verify a sentence, accept or reject
an annotation, reword anything or trigger a re-run. Accepting a judgement
records that you read it and nothing more; editing a sentence makes its
judgement stale, and correcting a fit leaves its judgement visible and marked as
no longer applying.

## Models

Edit `web_models.yaml`, then restart the app and refresh the browser. Each key
under `models` becomes an option in every dropdown. The defaults are independent
for `extract`, `annotate` and `judge`; only `judge` may be `none`, because the
other two have no work to do without a model. The supplied profiles are Gemma 4 31B, Qwen 3.6 35B,
and Qwen 3 32B on Spark; Gemma is selected by default. Alternate models must be
available at their configured endpoint.

Supported profile fields:

| Field | Purpose |
| --- | --- |
| `label`, `model` | Dropdown label and actual endpoint model name |
| `backend` | `ollama`, `openai` (OpenAI-compatible), or `anthropic` |
| `base_url` | Endpoint URL for Ollama/OpenAI-compatible profiles |
| `api_key_env` | Environment variable containing the API key; never put a key in this YAML |
| `thinking`, `structured` | Existing pipeline controls; defaults are false and true |
| `timeout` | Request timeout in seconds; default 2700 |
| `extract_max_tokens` | Extraction response ceiling; default 64000 |
| `annotate_max_tokens` | Annotation response ceiling; default 32000 |
| `temperature`, `effort` | Existing backend controls; effort applies to Anthropic |

Use `--models path/to/models.yaml` to load another configuration.

`defaults.judge` is optional. Absent or `none` means nothing judges the work;
anything else has to name a profile, so a typo stops the server rather than
turning judging off quietly.

## CAMO and EcoSKOS

Every startup fetches the latest `main` revision from
https://github.com/timalamenciak/causalmosaic into a separate `.web_cache/camo`
checkout. It does not modify an existing research checkout. Git must be
installed and GitHub reachable at startup; a fetch failure stops startup rather
than silently using an older schema.

New uploads pin a snapshot of all three files at the same commit:

- `causalmosaic.yaml`
- `vocab/ecoskos_terms.tsv` (canonical vocabulary source)
- `docs/ecoskos/ecoskos.ttl` (generated SKOS)

The terminology stage compares the vocabulary's labels, definitions, synonyms
and lifecycle status with records from the
[TS4NFDI API Gateway](https://terminology.services.base4nfdi.de/api-gateway/).
For each reviewed sentence it:

1. Identifies reusable term concepts using the selected annotation model and
   the CAMO digest. Concepts must have evidence in the edited sentence.
2. Searches TS4NFDI with each concept label and up to two synonyms. Search
   responses are deduplicated and ranked with the pipeline's domain ontology
   preferences. Up to eight candidate records per concept are retrieved through
   the gateway's term-detail endpoints, checking the exact IRI and obsolete status.
3. Reconciles all concepts in a single model call, comparing retrieved definitions
   and local EcoSKOS records. Missing definitions cause a hold, except that an
   exact scientific name in an appropriate taxonomy may establish taxon identity.
4. Gives the selected terms and reconciliation decisions to CAMO fitting.
   Any ontology identifier outside the selected, retrieved records causes that
   annotation to fail rather than enter the download. A term the concept's own
   slot cannot accept is held even when it matches the concept: `dose.unit`
   takes QUDT or UO only, so a NERC unit record for "ramets/m2" is refused and
   the fit falls back to `unit_text`, which is what the schema points at for
   units no ontology covers. Slots are read from the schema, and only a slot
   whose every definition carries a pattern is constrained. Unresolved concepts use
   accurate free text where the schema permits it and are flagged for review.

Only concept labels and synonyms are sent to TS4NFDI, and only the DOI or title
to Crossref; the PDF and complete sentences go only to the configured model
endpoint. TS4NFDI federates the queries
to its configured terminology services. No ontology or EcoSKOS records are
created or published by the web interface. Proposed terms already in the TSV
remain available as provisional terms even when generated SKOS omits them.
Deprecated terms are excluded. LinkML validates each generated graph.

Partial service failures and malformed responses never count as evidence of a
missing term. They produce visible warnings and are not cached as successful
lookups. Click **Annotate** again to repeat the lookups for results needing review. Successful
HTTP responses and model calls are cached under each document's `grounding/`
directory. The YAML's `annotations[].grounding` includes concepts, search URLs,
candidate and selected records, reconciliation decisions, backend/source names,
available ontology versions, retrieval timestamps, response hashes, and errors.
No-match results describe a bounded search, not an exhaustive proof of absence.

Annotations created before this integration are marked for regeneration and
excluded from downloads until annotated again. Your verified sentences and
edits are preserved. The export also records the
repository commit and SHA-256 hashes of the schema and both vocabulary files.
Existing documents keep their original snapshot; restart and re-upload to
annotate a paper against a newer revision.

## Running the workflow in another application

The workflow is not tied to this server. `review_service.ReviewService` holds
every step - upload, convert, generate, review, annotate, accept, correct,
judge, coverage, alignments, downloads - and imports no web framework.
`web_app.py` is a thin Flask layer over it, and another host (Loom) can be a
second one. A host supplies:

- a **store** (`paper_store.PaperStore`): where each paper's review state and
  working directory live. `paper_store.FileStore` is this server's
  `web_data/` layout; a host with several processes needs a store whose `lock`
  excludes all of them;
- **`submit(identifier, step, profile)`**: how a queued job is run. This server
  hands it to one background thread; whatever runs it calls
  `service.work(identifier, step, profile)`, which never raises;
- **`by=`** on each request that records a person's decision, so edits,
  verifications and acceptances carry the name of whoever made them (this
  server passes none, and `--reviewer` or "local reviewer" is recorded).

A refused request raises `review_service.ServiceError` with the HTTP status
this server answers with and its message; a download returns the bytes, media
type and file name.

## Local files and checks

`web_data/<document-id>/` holds the uploaded PDF, cached conversion and review
state, plus `corpus/canonical.txt` — the text every character offset in the
parallel corpus is measured against, written at conversion time and hashed.
`.web_cache/` holds downloaded CAMO assets. Keep both directories to
resume existing work. Model calls run serially in one background worker to
avoid loading Spark with simultaneous requests.

Both locations move: `--data-dir`, or `$INTERSTITIAL_DATA_DIR` and
`$INTERSTITIAL_CACHE_DIR` (README, "Paths, and how to move them"). The
server's single-instance lock lives in the cache directory, so two servers
pointed at different cache directories will not see each other -- give them
different data directories too.

```powershell
pytest tests/interstitial/test_web_app.py tests/warp/test_terms_gateway.py -v
```

These offline tests check review gating, edits and stale results, failure-only
retries, model changes, durable state, restart recovery, vocabulary loading,
request protections, YAML downloads, the section choice (what it defaults to,
that only ticked sections are rendered and recorded, that a kept subsection
still inherits a dropped parent, and that an empty or settled choice is
refused), and heading levels (that depths follow the hashes, that a subsection
inherits from the heading enclosing it, that a sibling does not, and that
uniform depths fall back to the positional rule), and the round trip (that an
identifier renders as its label and carries the identifier, that one without a
label is dropped and flagged as the command line still does, and that the
sentence reaches both downloads, that an older annotation is backfilled on
read, that reading never writes, and that a vanished snapshot still reads), and the source document (that the DOI
is the one the article repeats and not one it cites, that Crossref is mapped
onto the CAMO slots, that it wins on the bibliographic fields while keeping
what the article said, that an unreachable Crossref is a warning, and that a
study design outside the enum is dropped).
They make no model calls, and convert no PDFs; the font-pass tests read type metadata from `testpapers/stover2017.pdf`
and skip if it is absent.
