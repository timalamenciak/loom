# The parallel corpus

Every annotation this tool makes is also a training and evaluation example:
a passage of scientific prose, the normalized interstitial sentence an LLM wrote
from it, and the structured knowledge representation that sentence was fitted
to. The corpus is where those examples are kept in a form that outlives the
application, so the long-term work — replacing LLM extraction with
deterministic linguistic and semantic methods — can be measured against real
evidence rather than against a re-run of the same prompt.

It is built from work the reviewer was already doing. Converting a PDF gives
the document its identity and canonical text; generating sentences records the
run and locates every quotation; verifying, editing and accepting write their
own history. **Nothing extra is asked of the reviewer**, with one optional
exception: confirming that a passage holds no finding, which is a labelled
negative no model can supply (see [Coverage](#coverage)).

Three rules hold everywhere:

1. **An offset means what it says.** Every character range is measured against
   one canonical text, which is written to disk, hashed, and carried in the
   export beside the ranges that point into it.
2. **Nothing is fabricated.** A paper annotated before the corpus existed keeps
   its real text, offsets and review history, and carries `gaps` naming every
   piece of provenance that was never recorded. A reconstructed run id says so.
3. **Many-to-many.** A sentence cites a list of passages; a passage is stored
   once and shared by every sentence that resolves to the same characters.

## Contents

- [What is recorded](#what-is-recorded)
- [Identifiers](#identifiers)
- [The canonical text](#the-canonical-text)
- [Source passages](#source-passages)
- [Extraction provenance](#extraction-provenance)
- [Revision history](#revision-history)
- [Coverage](#coverage)
- [Alignments](#alignments)
- [Linguistic analysis](#linguistic-analysis)
- [The controlled language](#the-controlled-language)
- [Export](#export)
- [Migrating saved papers](#migrating-saved-papers)
- [Backward compatibility](#backward-compatibility)
- [Files](#files)

## What is recorded

A paper's corpus lives under `corpus` in its `state.json`, beside the findings,
and holds only what cannot be recomputed:

| key | what it is |
|---|---|
| `document` | the document's persistent identity and its canonical text: ids, DOI, content hashes, the text extraction version, structure counts, and every section's offsets |
| `runs` | one record per extraction run: run id, model and generation parameters, the exact prompt, timestamps, pipeline and schema versions, what it was given and what it produced |
| `passages` | the source passages the runs quoted, by passage id: offsets, the article's own characters, how the quotation was located, and which section, paragraph and sentences it covers |
| `coverage` | the passage-level decisions a person made: a confirmed absence of findings, or a passage declared out of scope |

Each finding gains three fields: `run_id` (the run that generated it),
`passage_ids` (the passages it quotes) and `revisions` (its own history,
appended, never overwritten).

Everything else is derived on demand from the canonical text and the records
above: the section, paragraph and sentence structure, each passage's surrounding
context, the coverage of every paragraph, a sentence's full revision history,
and the links from a sentence to its structured annotation. Deriving rather
than storing means a corpus record is always read with the current rules,
nothing can go stale against the text, and `state.json` does not grow a second
copy of the paper.

## Identifiers

Derived from content, so the same document read on another machine gets the same
ids, and two uploads of one PDF are one document:

| id | what it names |
|---|---|
| `doc:9f2a…` | one document — the SHA-256 prefix of the PDF's bytes |
| `txt:4c71…` | one canonical text of it — the SHA-256 prefix of that text |
| `txt:4c71…/s3` | its fourth section |
| `txt:4c71…/s3/p2` | the third paragraph of that section |
| `txt:4c71…/s3/p2/t1` | the second sentence of that paragraph |
| `txt:4c71…@10422-10610` | a passage: a half-open character range |
| `isent:7b19…` | one interstitial sentence |
| `run:20261120T100200Z-ab12cd34` | one extraction run |

A document is the paper; a text is one extraction of it. Offsets belong to a
**text**, not to a document, because converting the same PDF with a different
heading mode moves every character — which is why sections, paragraphs,
sentences and passages are identified under `txt:`.

A sentence's identifier is derived from the document, the run and the finding
id, so it **survives every later edit of the wording**: a correction shows up in
the revision history, not in a new identifier.

A document whose PDF this installation no longer has falls back to
`doc:text:…`, and one with neither PDF nor text to `doc:local:…` — which is
persistent but only here, and says so in its prefix.

## The canonical text

The canonical text is the converted markdown of the conversion the paper was
actually read with (`converted_with`), with its line breaks folded to `\n` and
a final newline ensured. Nothing else is touched: no case folding, no whitespace
collapsing, no punctuation rewriting. It is written once to
`<paper>/corpus/canonical.txt` and hashed.

Its structure reproduces `extract_findings.split_headed_sections` **exactly** —
same order, same headings, same bodies, same depths, including the synthetic
"Front matter" section — so a section index recorded by the extraction pipeline
(`sections_synthesized`) names the same section in the corpus. Sections carry
the WARP `DocumentSectionEnum` key and the role the interface showed the
reviewer, copied rather than recomputed, with a mismatch reported instead of
zipped over.

Paragraphs are blank-line-separated blocks of a section's body; sentences are
split within a paragraph on the same boundary `extract_findings.split_sentences`
uses. Every unit is a contiguous slice of the canonical text, and carries the
SHA-256 of its own characters.

The text extraction version is recorded per document: `corpus-extractor/1`, the
installed docling version, and the heading mode.

## Source passages

A passage is where a quotation sits in the canonical text. Resolution is
reported, not assumed:

| `resolution.mode` | what it means |
|---|---|
| `exact` | the characters are there, verbatim |
| `whitespace` | the same words in the same order, differing only in the whitespace and case between them — the article's own line wrapping |
| `fuzzy` | the closest sentence, above the same 0.85 threshold the extraction span check uses; `start` and `end` are what was matched, with the ratio |
| `not_found` | no offsets at all |
| `empty` | there was no quotation |

Only `exact` and `whitespace` set `resolution.verbatim`. A quotation that cannot
be placed gets a record with no offsets and the finding keeps it under
`unresolved_spans` — a fact about the extraction worth keeping, not an error to
paper over.

The fuzzy fallback deliberately considers the **same candidates the extraction
span check does**, so the corpus and the span status a reviewer saw always
agree: a quotation the interface called "not in the article" is never quietly
given offsets.

A sentence's source side is a list. One `source_span`, a `source_spans` list and
the spans inside an annotation's fitted statements are all read, so a sentence
synthesized from two places in a paper is recorded with two source passages
without any schema change.

## Extraction provenance

One run record per extraction, with everything needed to repeat it:

```yaml
run_id: run:20261120T100200Z-ab12cd34
kind: extraction
started_at: '2026-11-20T10:00:00+00:00'
completed_at: '2026-11-20T10:02:00+00:00'
status: completed
text_sha256: 4c71…                    # which canonical text was read
pipeline:
  tool: interstitial-sentences-tool
  module: warp-extract/2
  state_format: interstitial-review-state/2
  corpus_format: interstitial-corpus/1
  text_version: corpus-text/1
schema:
  kind: warp
  dependency: {commit: 130d694d…, files_sha256: …}
prompt:
  id: warp-mode/3#extract
  version: warp-mode/3
  stage: extract
  system: "…"                         # exact, verbatim
  user_template: "…"                  # exact, unfilled
  variables:
    citation: "Example (2019). …"
    full_text: {elided: true, characters: 61117, sha256: 9a3f…}
  system_sha256: …
  user_sha256: …
  rendered_sha256: …                  # the whole prompt as sent
generation: {backend: anthropic, model: claude-opus-5-5, temperature: 0, max_tokens: 48000, effort: high}
call: {stop_reason: end_turn, attempts: 1, input_tokens: 9000, output_tokens: 7400}
scope:
  conversion: docling+font
  sections_sent: [{index: 0, heading: …}, …]
  characters_sent: 61117
  predicate_group: causal
produced: [f1, f2, f3]
reconstructed: false
gaps: []
```

The system prompt and user template are kept verbatim. A filled variable longer
than 2000 characters — the article text — is referenced by hash and length
rather than copied, because the article is already in the corpus once as the
canonical text; `rendered_sha256` is the hash of the whole prompt as sent, so
the exact bytes stay verifiable against a re-rendering from the canonical text
and `sections_sent`. An API key's environment-variable name is not recorded.

The **annotation** side has no run record of its own, because it does not need
one: an annotation is fitted, corrected and refitted on its own, and its
envelope already keeps the model it was fitted with, the prompt, grounding and
fit versions, the WARP release it was checked against, every call it cost and
its whole draft history — per annotation, which a per-paper run record could
not express. `annotations.jsonl` reports that provenance under `generation`,
`versions`, `calls`, `dependency` and `created`, in the same shape an extraction
run reports it.

## Revision history

The original LLM output is never overwritten, and nothing that replaced it is
either. A sentence's history is assembled from what was actually kept:

| source | what it contributes |
|---|---|
| `original_sentence` and the run | the generated wording, `agent: llm` |
| the finding's `revisions` log | every sentence edit and review decision, `agent: human`, with the wording before and after |
| the envelope's `drafts` | the model's own annotation output, unaltered |
| its `manual_edits` | a reviewer's correction, with the fragment hash before it |
| its `failed_attempts` and `error` | a failed fit or retry, `agent: program` |
| its `review` | acceptance or rejection, `agent: human` |

Each entry carries `at`, `target` (`sentence` or `annotation`), `action`,
`agent` (`human`, `llm`, `program`, or `null`), `by`, and `status` — one of
`unreviewed`, `accepted`, `rejected`, `corrected`. The sentence review maps on
as `verified → accepted`, `ignored → rejected`, `pending → unreviewed`.

An `agent` of `null` is not a fourth kind: it is a record written before this
history existed, and its `note` says exactly what was not kept. Revisions whose
time was never recorded keep their place in the order rather than being pushed
to one end, which would read as a false claim about when they happened.

## Coverage

A corpus of positives alone cannot train or evaluate an extractor. Coverage
records what became of **every paragraph** a run could have drawn a sentence
from, and keeps the statuses deliberately unequal in strength:

| status | what it means |
|---|---|
| `yielded` | a generated sentence quotes this paragraph |
| `confirmed_absent` | a person read it and there is no relevant finding in it |
| `no_findings_reported` | a completed run read this section and said nothing about this paragraph — a model's silence, which is evidence but not a labelled negative |
| `extraction_failed` | the run over this section failed |
| `out_of_scope` | no run was given this section |
| `unreviewed` | nothing has read it, or what a run read was never recorded |

Only `confirmed_absent` and `out_of_scope` can be set by a person
(`unreviewed` withdraws an earlier decision); every other status follows from
the runs and is derived, so it cannot be asserted. A run that did not record
which sections it was given leaves its paragraphs `unreviewed`, never
`out_of_scope`: silence about scope is not evidence of exclusion.

Through the page's API (Loom has no button for it yet):

```
GET  /interstitial/assignments/<assignment>/api/documents/<id>/coverage[?status=no_findings_reported]
POST /interstitial/assignments/<assignment>/api/documents/<id>/coverage   {"version": n, "units": [...], "status": "confirmed_absent", "note": "..."}
```

From the command line:

```bash
python manage.py interstitial warp_cli cover papers/<id> --list no_findings_reported
```

```bash
python manage.py interstitial warp_cli cover papers/<id> --status confirmed_absent --unit "txt:4c71…/s9/p3" --reviewer "A. Reviewer"
```

## Alignments

A corpus record says that a sentence was written from a passage. A **semantic
alignment** says how: for each semantic role the sentence carries - the
influencing factor, the affected attribute, the relationship, the direction, the
hedging, the negation, the conditions, the place, the time, the taxa, the
treatment, the attribution, the numbers - which exact characters of the article
became which exact characters of the sentence, and what was done to them
(COPY, RESOLVE_COREFERENCE, EXPLICITATE, INFER and the rest).

Alignments are proposed by the model in the same job as the sentences, checked
deterministically against both texts, stored on the finding as `alignments`
(`corpus-alignment/1`), exported as `alignments.jsonl`, and inspectable as
corresponding highlights in the interface. Offsets are always computed from
quotations, never asked of the model, and a role the article does not state is
declared implicit rather than given an invented span.

[ALIGNMENT.md](ALIGNMENT.md) has the semantic roles, every transformation
operation and its intended use, the checks that keep explication and inference
apart, and how to run and read them.

## Linguistic analysis

Beside the semantic layer there is a conventional one. A dependency parser
reads the article's cited passages and the interstitial sentences and records
their grammar: every token's lemma, part of speech, tag, dependency, head,
morphology and entity label, and every sentence's tree, root predicate, voice,
subjects and objects, negation, modals, coordination, conditionals,
comparatives, noun phrases and predicate-argument structures. Each finding is
then represented at six levels of abstraction, from the words it used to the
structure it shares with other findings.

It needs no model and no network, is cached by content hash and parser version,
and is kept strictly apart from the semantic layer: a parse carries
`derived_by: "parser"` and `validated: false`, and a pattern record lists which
layers it rests on. Exported as `parses.jsonl` and `patterns.jsonl`.

[PARSING.md](PARSING.md) has the fields, the six levels, the caching and the
parser's documented limitations.

## The controlled language

Each finding may also carry a third representation: the same claim in a closed
grammar, which a parser turns into a typed record with no model involved. The
prose and the interstitial sentence are untouched by it - the corpus keeps all
three, and `controlled_sentences.jsonl` carries them side by side.

A model writes the first controlled sentence; everything after that is
deterministic, including conversion into WARP through a separate
adapter interface that reports every distinction the target schema cannot hold.

[CNL.md](CNL.md) has the grammar, the predicate registry, the adapters, the
extension mechanism and the limitations.

## Export

One JSON object per line, UTF-8, nothing application-specific needed to read it.

**A directory**, for research use:

```bash
python manage.py interstitial warp_cli corpus media/interstitial/papers/* --out corpus_2026_11
```

| file | one line is |
|---|---|
| `manifest.json` | what produced this corpus, every schema and pipeline version, the vocabularies, and the dataset statistics |
| `documents.jsonl` | one source document: ids, DOI, content hashes, the text extraction version, and the canonical text itself |
| `extraction_runs.jsonl` | one run (above) |
| `passages.jsonl` | one source passage |
| `interstitial_sentences.jsonl` | one normalized sentence, its source passages with surrounding context, its review state and its full revision history |
| `annotations.jsonl` | one structured knowledge representation (a WARP `fragment`) with its validation, terminology and review state |
| `alignments.jsonl` | one semantic role of one sentence: the source characters, the sentence characters, the transformation operations and their verdict ([ALIGNMENT.md](ALIGNMENT.md)) |
| `parses.jsonl` | one analysed text - a sentence or a cited passage - with its tokens and its sentence analyses ([PARSING.md](PARSING.md)) |
| `patterns.jsonl` | one representation of one sentence at one of six levels of abstraction, with its pattern id |
| `controlled_sentences.jsonl` | one finding's controlled sentence, its canonical spelling and its typed semantic record ([CNL.md](CNL.md)) |
| `coverage.jsonl` | one paragraph of one document, and what became of it |

A `README.md` is written beside them describing the format, so the dataset
explains itself without this repository. The manifest is written last and
carries each file's line count, byte size and SHA-256, so a truncated export is
detectable rather than merely smaller.

`--no-text` omits the canonical text (offsets then need the papers to resolve);
`--drafts` includes the models' raw annotation output; `--context N` sets the
characters of surrounding context per passage (default 600); `--note` records a
line in the manifest saying what the export is for.

**One file**, from the interstitial page: **Download parallel corpus** (or **Parallel corpus** on the reviewer page), or

```
GET /interstitial/assignments/<assignment>/api/documents/<id>/download?variant=corpus
```

which is the same records as a single `.corpus.jsonl` whose first line is the
manifest and where every line carries `record_type`. `?text=0` omits the
canonical text and `?drafts=1` includes the raw output.

The check a consumer should run before trusting an offset:

```python
import hashlib, json
documents = {d["text_id"]: d for d in map(json.loads, open("documents.jsonl", encoding="utf-8"))}
for document in documents.values():
    content = document["text"]["content"]
    assert hashlib.sha256(content.encode()).hexdigest() == document["text"]["sha256"]
for passage in map(json.loads, open("passages.jsonl", encoding="utf-8")):
    content = documents[passage["text_id"]]["text"]["content"]
    assert content[passage["start"]:passage["end"]] == passage["text"]
```

Filter on `provenance_complete` when an experiment needs runs it can reproduce,
and treat only `confirmed_absent` as a labelled negative.

Exporting reads papers and never writes to them, so it cannot disturb a review
in progress.

## Migrating saved papers

```bash
python manage.py interstitial migrate_corpus preview media/interstitial/papers
```

```bash
python manage.py interstitial migrate_corpus apply media/interstitial/papers --report corpus_migration.yaml
```

```bash
python manage.py interstitial migrate_corpus verify media/interstitial/papers
```

`apply` is additive: it adds the `corpus` block, a `run_id`, `passage_ids` and
an empty `revisions` list to each finding, and writes the canonical text. It
keeps one copy of the paper as it was in `state.json.pre-corpus`, and is
idempotent. `verify` re-checks every verbatim passage against the canonical
text and the text against its recorded hash.

Recovered, because the PDF and the quotations are still there: the document's
identity, its DOI where one was established, its canonical text and structure,
every character offset, the extraction's model, prompt version, conversion and
section choice, and the annotation's drafts, corrections, failures and
acceptances.

Not recovered, and therefore absent and listed in `gaps`: the run's identifier
(reconstructed deterministically from the saved extraction record and marked
`reconstructed: true`), its start and finish times, the exact prompt text, and
who edited a sentence before this history existed, when, and the wording in
between. A completed run's silence stays `no_findings_reported`; it is never
promoted to `confirmed_absent`.

Migration is optional. `warp_cli.py corpus` backfills a paper in memory to
export it, without writing anything.

## Backward compatibility

- A paper saved before the corpus existed reads exactly as before: the `corpus`
  key is `None` until it is converted or migrated, and `revisions` is an empty
  list, which the history reports as a gap rather than as "no changes".
- The existing downloads are unchanged: `variant=full`, `variant=schema`, the
  WARP StatementSet and the review bundle all behave as they did. `corpus` is a
  third variant beside them.
- The freshness rule, the annotation envelope and the review workflow are
  untouched. The corpus reports an annotation's standing against the model it
  was fitted with, not whichever one the interface is configured for today.

## Files

| File | What it is |
|---|---|
| `corpus_text.py` | the canonical text, its structure with offsets, and locating a quotation in it |
| `corpus.py` | the corpus model: document provenance, extraction runs, passages, revision history, coverage, and the records the export writes |
| `corpus_align.py` | the semantic alignments: roles, transformation operations, the checks and the inspection payload ([ALIGNMENT.md](ALIGNMENT.md)) |
| `corpus_align_prompts.md` | the alignment prompt and output schema, version `corpus-align/1` |
| `corpus_parse.py` | the dependency analysis, its cache and its join onto the semantic roles ([PARSING.md](PARSING.md)) |
| `corpus_patterns.py` | the six pattern levels and the recurrence report |
| `corpus_cnl.py` | the controlled language: grammar, registry, parser, record, serializer ([CNL.md](CNL.md)) |
| `corpus_rules.py`, `corpus_rules_induce.py` | executable extraction rules: the declarative language, the executor, the library, template induction, the hybrid pipeline ([RULES.md](RULES.md)) |
| `corpus_rules_eval.py` | measuring a rule library: document-level partitions, component-by-component comparison, precision and recall, regression checks, longitudinal experiments ([RULES.md](RULES.md#evaluation)) |
| `research/corpus_cnl_adapters.py` | conversion into WARP, behind an adapter interface |
| `corpus_export.py` | the JSONL export, its manifest and its README |
| `migrate_corpus.py` | backfilling, and verifying, saved papers |
| `test_corpus_text.py` | canonicalization, the section invariant, offsets, location |
| `test_corpus.py` | provenance, passages, revisions, coverage, the records |
| `test_corpus_export.py` | the dataset read back with nothing but `json`, and the interface end to end |
| `test_corpus_align.py` | negation, modality, passive voice, coreference, cross-sentence evidence and every guard |
| `test_corpus_parse.py` | tokens, sentences, caching, the role join, and the real parser on ecological prose |
| `test_corpus_patterns.py` | the six levels, the shared abstract pattern and recurrence |
| `test_corpus_cnl.py` | round trips, semantic preservation, abstention and grounding |
| `test_corpus_cnl_adapters.py` | the mapping, and validation against the pinned WARP release |
| `test_migrate_corpus.py` | the backfill: additive, idempotent, honest |
