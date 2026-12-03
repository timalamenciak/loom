# Vocabulary helper

## WARP proposals

For WARP annotations the helper works from what annotation already found;
it does not extract or call a model. Three things are named separately: the
**schema source** (the pinned WARP snapshot, read-only, whose local term
register `vocab/local/` proposals are checked against), the **terminology
sources** (each annotation's grounding audit; TS4NFDI again only through
`lookup`, with its cache), and the **proposal destination** (a WARP working
copy, given only when applying).

```powershell
python manage.py interstitial vocab_helper warp collect web_data/<paper id> papers/<paper id> exports/x.warp.review.yaml --workspace vocab_review
```

```powershell
python manage.py interstitial vocab_helper warp lookup --workspace vocab_review
```

```powershell
python manage.py interstitial vocab_helper warp apply --workspace vocab_review --destination C:/path/to/warp-working-copy
```

`collect` sources are web or CLI paper directories, review bundles and
StatementSets. It writes `vocab_review/proposals.yaml`
(`warp-vocab-proposals/1`) and `vocab_review/review.tsv`, where each row is
one of: `local_class` / `local_concept` (a draft WARP register entry with
label, definition, broader record, kind, upstream status and every
occurrence; proposals for the same term from several papers are merged),
`reuse` (WARP's register already has it), `lookup_incomplete` (the search
failed or was partial — not evidence of absence), `no_match` (a complete
search found nothing and the target takes no local term), `deprecated_in_use`
(a retired or obsolete term, with its replacement) and `placeholder` (a
`TODO:` term whose lookup was never done). Running `collect` again keeps your
edits on every proposal whose content did not change.

Set `decision` to `approve` (and edit the id, label, definition, broader and
upstream columns as needed). `apply` is a dry run that lists what would be
written and every problem; `--write` appends approved entries to
`<destination>/vocab/local/<scheme>.yaml`. It refuses what WARP's register
refuses: a prefix that is not `term:`, `concept:` or `place:`; a concept
written as a class or the reverse (a SKOS concept is never promoted by
changing its prefix); a duplicate IRI; a missing label or definition; an
upstream status without what it needs (`to_request` needs a target,
`not_appropriate` a reason, ...). It never writes into the snapshot. After a
real apply, review and commit the change in the WARP working copy, run its
`make vocab` and checks, then pin the new commit here with
`python manage.py interstitial warp_snapshot acquire --revision <commit> --pin`; annotation keeps
using the old snapshot until then.

## EcoSKOS terms (legacy and independent)

`vocab_helper.py` adds a vocabulary-curation workflow to the sentence tool:

```text
PDF folder / saved findings -> concepts -> EcoSKOS + ontology reconciliation
                           -> review.tsv -> apply -> TSV + generated SKOS/HTML
```

It reuses Docling conversion, source-span verification, the schema-test stage 1
extraction prompt, CAMO's schema digest, and the existing model transports.
It does not change schema-test prompts, fit grades, residue or existing runs.
Schema-test residue is not automatically treated as missing terminology.

## Low-cost article-to-SKOS mode

Use `--terms-only` for vocabulary growth without the four schema-test stages:

```powershell
python manage.py interstitial vocab_helper run "../gold_set/pdf" --terms-only -o skos_terms --base-url http://spark-1267:11434/v1 --backend ollama --model gemma4:31b
# Cheapest route: reuse the source-checked interstitial sentences already extracted.
python manage.py interstitial vocab_helper run gemma_goldset --terms-only -o skos_from_findings --base-url http://spark-1267:11434/v1 --backend ollama --model gemma4:31b
```

The path is **articles -> interstitial sentences -> terms -> reviewed merge**.
PDF input uses one cached extraction request per article. Saved findings skip
that cost. Term extraction batches eight sentences per request, without the
CAMO digest or fitted records; reconciliation batches eight unique candidate
concepts per request. Change `--term-batch-size` for model/context limits.
No fitting, residue classification, round-trip evaluation or schema report runs.
External terminology searches remain code-driven and cached.

For P PDFs, F eligible sentences and C grouped concepts, the nominal model-call
count is P + ceil(F/8) + ceil(C/8), versus P + F + C in the standard helper
(excluding transport repairs/retries). Saved findings make P zero; unchanged
requests on resume are cached. Token savings depend on the articles and search
results; this is a call-count reduction, not a measured cost guarantee.
`--max-tokens` still limits each batch response; reduce the batch size if it
truncates. Use a separate output directory from a standard helper run.

Every candidate is searched against the current canonical TSV, including
synonyms and retired terms, and against external terminology. Definitions are
compared by the model. Earlier batches' proposed terms are searchable drafts.
Within a batch the model also sees peer concepts, and code holds any new term
whose label or synonym collides with the entire current local index, including
earlier peers. Different-worded semantic duplicates still require curator
review; fuzzy similarity cannot prove identity.

To combine the results with existing EcoSKOS:

1. Review `skos_terms/review.tsv`: approve genuine gaps as `new`, use an existing
   `target_id` with `reuse`/`synonym` for equivalent concepts, and resolve or
   reject `hold` rows. Check definitions and nearby terms in `proposals/`.
   Set `reusable=yes` for an approved single-occurrence concept.
2. Preview: `python manage.py interstitial vocab_helper apply skos_terms --proposed-by "Tim Alamenciak"`.
3. Inspect `preview/changes.json` and the combined generated vocabulary, then
   apply: `python manage.py interstitial vocab_helper apply skos_terms --proposed-by "Tim Alamenciak" --write`.
4. Commit `vocab/ecoskos_terms.tsv`, `docs/ecoskos/ecoskos.ttl` and
   `docs/ecoskos/index.html` together in causalmosaic.

The merge appends new IDs and enriches existing terms; do not concatenate Turtle
files or replace the TSV with candidates. Apply re-reads the TSV, blocks name
collisions, and refuses new terms if the vocabulary changed since reconciliation.
Rerun the same command against the latest checkout in that case. Multiple article
runs should be applied sequentially, reconciling each against preceding merges.
`--repo` selects the checkout to search and merge. No canonical file changes
until `apply --write`; preview uses the same builder validation as publication.

Current checkout note (2026-11-02): the builder reports missing `broader`
values for `ecoskos:0000002` through `ecoskos:0000005` (resource availability,
re-establishment, native species and shade-tolerant species). Discovery can run,
but preview/publication requires repairing those existing rows first. Use the
existing `--audit-existing` workflow below to propose verified parents, review
its repair decisions, and apply the repairs before merging new article terms.
Do not bypass the builder or invent parent IDs to clear validation.

## Install and run

If a run is interrupted, rerun the same command with the same output directory
and model settings. Completed model calls and terminology lookups are cached;
the progress counter replays earlier items without repeating cached requests.
Review decisions are preserved when their proposals are unchanged. Keep
`review.tsv` closed in Excel while the run writes checkpoints. Brief file locks
are retried; a persistent lock stops the run with recovery instructions while
leaving the previous checkpoint and caches intact.

For the full extraction/schema-test pipeline, add `--with-vocab` to
`schema_test.py run`. It runs this helper after round-trip evaluation, using
the saved findings and fits and the same model connection. Results go under
`RUN/vocab/`; publishing remains a separate reviewed `apply` operation.
See the full Spark/Gemma command at the top of README.md.

From this directory, install `pip install -e ".[camo]"`.
That extra carries the repository's required LinkML 1.11.1 and RDFLib for the builder.
The default repository is `~/Documents/RacoonLab/repos/causalmosaic`;
use `--repo PATH` for another checkout.

For the existing Anthropic configuration (`ANTHROPIC_API_KEY`):

```powershell
python manage.py interstitial vocab_helper run "C:\papers" --recursive -o vocab_run
```

For the OpenAI-compatible endpoint already used by this project (`BRINE_API_KEY`):

```powershell
python manage.py interstitial vocab_helper run "C:\papers" --recursive -o vocab_run --base-url https://brine.sharcnet.ca/v1 --model Qwen3.8-27B
```

For Spark's Ollama endpoint, no API-key environment variable is required:

```powershell
python manage.py interstitial vocab_helper run "C:\papers" --recursive -o vocab_run --base-url http://spark-1267:11434/v1 --backend ollama --model gemma4:31b
```

Ollama thinking is disabled by default through `reasoning_effort=none`.
`--thinking` enables it; `--temperature` defaults to zero. Transport, thinking
and temperature settings are included in model-cache keys.

Reuse paid-for findings instead of extracting PDFs again:

```powershell
python manage.py interstitial vocab_helper run goldset_0100 -o vocab_run --limit 5 --base-url https://brine.sharcnet.ca/v1 --model Qwen3.8-27B
python manage.py interstitial vocab_helper run out\paper.claims.json -o vocab_run
```

`--limit` limits eligible findings after extraction, not PDF conversion or the
number of PDF extraction calls. Use a small folder or an individual PDF to
limit extraction cost. JSON input must contain `findings` or `claims` with
successful span checks; excluded findings and claims with validation errors
are held back. Existing `.fits.json` records are hints for decomposition, not
trusted ontology groundings. Scanned-PDF quality depends on Docling/OCR.

The PDF route uses content hashes for filenames and cache keys: two PDFs named
`paper.pdf` cannot overwrite each other. Model calls are cached by inputs,
schema, prompt and model configuration. HTTP results are cached with URL,
retrieval time and content hash. `--max-tokens` applies to each model stage;
increase it for long articles if extraction is truncated.

## EcoSKOS is searched too

The source TSV, including labels, synonyms, definitions, parents and lifecycle
fields, is read on every run. Lexical retrieval supplies local candidates for
semantic comparison alongside external records. Similar words are not enough
to establish equivalence. Existing IDs are reused; equivalent observed wording
can be added as a synonym without changing the preferred label or definition.

New concepts proposed earlier in the same run are also searchable. References
to those concepts use temporary `draft:<candidate_id>` handles. Approve the
referenced new concept before applying a dependent reuse/synonym or child term.
Permanent IDs are allocated only during apply. Rejected drafts cannot silently
become published terms.

Mapped and deprecated records remain searchable. Their external mappings or
replacements are fetched for comparison. A broad, narrow or close match is
not treated as exact identity. Synonyms are added only to active, unmapped
EcoSKOS concepts; there is no automatic resurrection of retired concepts.

External searches cover OLS (scoped by concept kind), Wikidata, and a cached
ELMO OBO Graph JSON snapshot. Supply `--elmo PATH\elmo.json` to pin a local
snapshot. The default downloads and caches ELMO's `elmo.json`; `elmo-base.json`
does not contain the useful intervention vocabulary. Candidate IDs are opened
and checked before the model may select them. Unknown prefixes, obsolete
records and lookup failures cannot justify a new term.

Search is bounded: up to five labels/synonyms plus a parent query, thirty OLS
hits per ontology/query of which the six best-matching are opened as
candidates, and three Wikidata hits per query. A missing match means
none found in these recorded searches, not proof of absence from all ontologies.
Review related and ambiguous concepts before publishing. Definitions, search
logs and rejected alternatives are retained to support that review.

## Ontologies first, Wikidata last

Ontologies are the preferred source, then Wikidata, then a new EcoSKOS term.
Every candidate carries a `source_tier` (0 EcoSKOS, 1 OBO/ELMO, 3 Wikidata) and
a `name_similarity`, and the candidate list is ordered by tier and then by
similarity, with each tier capped, so the record that should be chosen is near
the top rather than buried. Earlier runs leaned on Wikidata for three
reproducible reasons, all of them retrieval problems rather than model whim:

- One ontology per concept kind left whole families of terms unreachable.
  `ROUTES` in `vocab_sources.py` now sends each kind to every ontology that
  plausibly defines it (a quality reaches PATO, ECOCORE, ENVO and OBA).
- Eight OLS hits per query was too narrow. "phosphorus" returned six
  phosphorus-containing enzyme inhibitors and no element; `CHEBI:28659`
  (`phosphorus atom`, synonym `Phosphorus`) sat outside the window, so
  `wd:Q674` looked like the only candidate. Thirty hits, re-ranked locally on
  the names OLS returns, puts it first; only the six best are opened, so every
  candidate is still a checked record and the call volume is unchanged.
- Local look-alikes were listed first and unbounded, which pushed real
  ontology records past position twenty.

Precedence is then enforced in code, not left to the prompt. A `wd:` target is
held for review when a retrieved ontology record matches the concept's own name
and the reason does not say why that record was rejected, and a `wd:` id is
never accepted as a `broader` parent.

Guards apply to the fields an action actually writes. An external match records
only the target ID, so a stray `broader` or an unsupported synonym on a `match`
is cleared rather than held: holding those was discarding correct ontology
matches, such as `PCO:0000010` for "richness" over an invented "species
richness". Both still block a `new`, `reuse`, `synonym` or audit decision, where
they do reach the vocabulary, and the model's original suggestion stays in
`proposals/` either way.

## Species resolve to NCBITaxon

A taxon is always an external match and never a new EcoSKOS term, but "never a
new term" is not a reason to hold it. Three changes make the taxonomy record
reachable:

- Taxon queries are normalised to names NCBITaxon indexes. The authority
  citation and the open-nomenclature tail are stripped and the genus is kept as
  a fallback, so "Festuca campestris Rydb." and "Daphnia longispina complex"
  resolve instead of missing entirely.
- Where nothing matches the organism's own name, Wikidata is used as a bridge
  into the taxonomy rather than as a match target: its taxon item supplies the
  NCBI Taxonomy ID (P685) and the scientific name (P225), the resulting
  NCBITaxon CURIE is verified before use, and `via` records the route. This is
  what resolves vernacular names such as "Ruby-crowned Kinglet", which
  NCBITaxon does not index, to `NCBITaxon:73321` (`Regulus calendula`).
- Local draft look-alikes are no longer prefilled for a taxon, which can never
  become an EcoSKOS term.

A taxon held while NCBITaxon records for the organism were retrieved is flagged
in the `blocked` column with those IDs, so the row is findable in review.

## Composite nodes are held, not published

A measured attribute and the organism it was measured on are two nodes. The
extraction prompt requires the attribute's label to name the attribute alone,
with the organism in `applied_to.entity_term`: "bird total abundance" is "total
abundance" (quality) applied to "birds" (guild), not one concept. `vocab_helper`
also checks for it: a quality or process label that ends in a measured-attribute
head noun qualified by an organism group is held, with the suggested split
named in `blocked` and recorded on the concept in `concepts.json`. Measurement
qualifiers stay with the attribute, so "relative abundance" and "species
richness" are not splits. The pipeline never rewrites the label itself; a split
is a decomposition a person checks.

## Review and apply

Open `vocab_run/review.tsv` in a text editor or spreadsheet. Change `decision`
from `pending` to `approve` or `reject`. Rows can be edited before approval.
Do not edit `candidate_id`; it links to provenance and the recorded searches.

| Action | Result |
| --- | --- |
| `reuse` / `synonym` | Reuse `target_id`, union equivalent labels into synonyms, retain ID/definition and append provenance notes. |
| `match` | Record the verified external ID; no new EcoSKOS row. |
| `new` | Append a proposed concept with a verified `broader`, required metadata, search rationale and examples. |
| `hold` | Unresolved. Cannot be approved as-is; resolve the issue and choose another action or reject. |
| `repair` | Existing-term audit only: fill/update the existing term's parent and rationale. |
| `map` | Existing-term audit only: retain the local row and map it upstream. Check `mapping_type`; it defaults to `exact`, but can be `close`, `broad` or `narrow`. |
| `merge` | Existing-term audit only: enrich the surviving term and deprecate the duplicate with `replaced_by`; neither ID is deleted. |

New terms with only one source occurrence require `reusable=yes`: the reviewer
is affirming expected reuse in other annotations, papers or projects. Repeat
runs and duplicate source occurrences do not inflate the counts. Taxa cannot
be minted, regardless of edits to the review worksheet. Qualifiers, statistics,
dates and whole causal claims should not be vocabulary entries.

`synonyms` uses `|`. Keep source wording only where it has the same meaning;
do not add taxon-qualified, broader or narrower expressions as synonyms.
Names that already belong to another local concept block publication.

```powershell
# Writes a validated preview, not the repository:
python manage.py interstitial vocab_helper apply vocab_run --proposed-by "Tim Alamenciak"

# Applies reviewed rows, then regenerates Turtle and HTML with build_vocab.py:
python manage.py interstitial vocab_helper apply vocab_run --proposed-by "Tim Alamenciak" --write
```

`preview/changes.json` records proposed updates. The builder validates the
whole combined vocabulary and parses the generated Turtle before publication.
Existing invalid rows must be repaired first; they are never silently removed.
Apply re-reads the latest TSV, checks collisions, preserves published IDs and
uses a lock to prevent concurrent helper writers. New-term decisions require
rerunning reconciliation if the vocabulary
has changed since the run (or its last successful apply), so newly added local
concepts are considered before minting another ID. Backups are kept under
`backups/`; normal write errors roll back all three files. A process/power loss
can still interrupt the three-file update; restore the backup or rerun the
builder in that case. `applied.json` records permanent IDs and makes a repeat
apply of identical decisions a no-op. A changed approved row requires review
again; an already-minted concept should subsequently use reuse/synonym.

Commit the TSV and both generated outputs together. The helper does not commit,
publish, file upstream requests or rewrite existing annotation node IDs.

## Audit the existing vocabulary

```powershell
python manage.py interstitial vocab_helper run --audit-existing -o vocab_audit --base-url https://brine.sharcnet.ca/v1 --model Qwen3.8-27B
```

This checks active existing terms against external sources and other EcoSKOS
terms, proposing parent repairs, mappings or duplicate merges. For a mapping
or merge of a draft lacking a parent, also fill `broader` with a verified
parent: the builder requires it even for mapped/deprecated rows. A mapping
does not automatically change historical annotation IDs.

## Outputs and resuming

- `findings.json`: eligible source-grounded findings (PDF/saved-finding route).
- `concepts.json` / `concepts.jsonl`: decomposition and all source occurrences.
- `ungrounded_concepts.json`: concepts whose `evidence_text` is not in the
  finding. They are held, never proposed, and the stage keeps going.
- `proposals/*.json`: candidates, search failures and the original suggestion.
- `review.tsv`: editable decisions; extra review columns never enter the canonical TSV.
- `matches.tsv`: suggested reusable/external matches, prior to human review.
- `http_cache/`, `model_cache/`, `search_log.jsonl`: auditable retrieval/model evidence.
- `run.json`: input schema/vocabulary hashes, completion flag and baseline errors.
- `preview/`, `backups/`, `applied.json`: export, rollback and applied-ID records.

Rerun the same command after an interruption. Unchanged calls reuse caches;
unchanged proposals retain worksheet edits. If lookup content changes, affected
decisions return to pending. `--refresh-lookups` refreshes external responses;
`--offline` requires both retrieval and model results already cached. Failed
HTTP requests are not cached as empty search results. Full source documents
are sent only to the configured extraction model; ontology services receive
concept queries and identifiers.

To reuse decomposition: `python manage.py interstitial vocab_helper run --concepts vocab_run/concepts.json -o another_run`.
This is also an advanced input format for curated concepts. Each concept needs
the fields documented in `vocab_prompts.CONCEPT` plus nonempty `occurrences`
containing paper, source, finding_id, sentence and source_span. Imported
concepts are curator-supplied; source-span verification is the importer's responsibility.

## Concept evidence is graded, not assumed

Every concept carries an `evidence_text`, and the helper checks it against the
finding it came from. The grade is kept on the concept as `evidence_status`:

| grade | meaning |
|---|---|
| `exact` | a substring of the sentence or source span, after case and whitespace normalization |
| `distributed` | every word is present but not contiguous |
| held | the words are not in the finding; recorded in `ungrounded_concepts.json` and never proposed |

`distributed` exists because a correct decomposition often cannot be a
contiguous quotation. "Bosmina antennule and carapace lengths" yields *antennule
length* and *carapace length*, and only the second is a substring - so a strict
test would reject the first for the accident of word order. The weaker grade
accepts it and records that it was weaker, so a reviewer can sort on it. It does
not distinguish a real un-distribution from words recombined into a pairing the
paper never made; it catches invented vocabulary, not invented pairings.

A held concept does not stop the stage. Decomposition is a long pass over a
corpus, and one unverifiable concept is not worth discarding every paper already
decomposed.

## Checks

```powershell
python -m unittest test_vocab_helper -v
python "C:\Users\Tim Alamenciak\Documents\RacoonLab\repos\causalmosaic\vocab\build_vocab.py" --check
```

Also run the three checks in CAMO's AGENTS.md with LinkML 1.11.1 whenever
changing repository data/schema. No schema version bump is needed for vocabulary
curation. The helper does not register the EcoSKOS w3id namespace or add the
missing schema prefix; those remain separate repository tasks.
