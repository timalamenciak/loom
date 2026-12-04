# Semantic alignments

A parallel corpus record says *that* an interstitial sentence was written from a
passage ([CORPUS.md](CORPUS.md)). An alignment says *how*: for each semantic
role the sentence carries, which exact characters of the article became which
exact characters of the sentence, and what was done to them on the way.

This is the training signal for replacing LLM extraction with deterministic
linguistic and semantic methods. A rule induction or program synthesis system
cannot learn much from "this sentence came from this paragraph". It can learn
from "this clause is a COPY of these 31 characters, that noun phrase is a
RESOLVE_COREFERENCE of a pronoun and an antecedent two sentences earlier, and
this adverb is an INFER with no source at all".

## Contents

- [What an alignment is](#what-an-alignment-is)
- [Semantic roles](#semantic-roles)
- [Transformation operations](#transformation-operations)
- [Explication versus inference](#explication-versus-inference)
- [What is checked, and how](#what-is-checked-and-how)
- [Validation status](#validation-status)
- [Running it](#running-it)
- [Inspecting alignments](#inspecting-alignments)
- [Export](#export)
- [Files](#files)

## What an alignment is

One record per semantic role per sentence, versioned `corpus-alignment-record/1`
inside an envelope versioned `corpus-alignment/1`:

```yaml
alignment_id: algn:7b19c4e2f1a0d3c8     # derived from the sentence, role and spans
sentence_id: isent:4c7190ab2f31de55
finding_id: f1
role: source_entity
source_spans:                            # the article's own characters
  - quotation: Planting Ammophila breviligulata      # as the model wrote it
    text: Planting Ammophila breviligulata           # as the article has it
    start: 11224
    end: 11256
    passage_id: txt:4c71af90b2e1d7a3@11224-11256
    text_id: txt:4c71af90b2e1d7a3
    resolution: {mode: exact, ratio: 1.0, verbatim: true, in_source_window: true}
    section_id: txt:4c71af90b2e1d7a3/s6
    section: results
    paragraph_id: txt:4c71af90b2e1d7a3/s6/p2
    sentence_ids: [txt:4c71af90b2e1d7a3/s6/p2/t0]
sentence_spans:                          # the normalized side: the sentence
  - quotation: Planting Ammophila breviligulata
    text: Planting Ammophila breviligulata
    start: 0
    end: 32
    resolution: {mode: exact, ratio: 1.0}
normalized_text: interstitial_sentence
operations: [COPY]
evidence_class: copied
implicit: false
implicit_reason: null
note: null
proposed_by: llm
status: valid
problems: []
```

The **normalized side** is the interstitial sentence itself: `sentence_spans[]`
`start` and `end` are character offsets into that sentence's `sentence` field.
The **source side** is the canonical document text, so `source_spans[]` offsets
and `passage_id` resolve exactly as any other passage of the corpus does.

Three properties hold by construction:

- **Multiple, non-contiguous source spans**, including spans from different
  sentences of the article. A resolved pronoun cites both the pronoun and its
  antecedent; a treatment named in the methods and a result in the results
  section are two spans of one alignment.
- **Implicit components are declared, not invented.** A role the sentence
  carries that the article does not state anywhere gets `implicit: true`, no
  source spans, and a reason. No span is ever fabricated to fill a role.
- **Offsets are computed, never asked for.** The model returns quotations; the
  tool finds them. It is not asked to count characters, because it cannot.

## Semantic roles

Each role is a question about the sentence. A sentence answers some and not
others, and a role it does not carry simply has no alignment — which is itself
information, and is listed in the envelope's `roles_absent`.

| Role | What it covers |
|---|---|
| `source_entity` | the source entity or influencing factor: what acts, is applied, varies or is present |
| `target_entity` | the target entity or affected attribute: what is acted on, measured or changed |
| `predicate` | the relationship itself: the verb or nominalisation joining source and target |
| `direction` | the direction of change: increase, decrease, no change, or a comparative |
| `modality` | modality and uncertainty: hedges, epistemic verbs, confidence or its absence |
| `negation` | negation: what the sentence denies, and the words that deny it |
| `conditionality` | the conditions, qualifications or scope restrictions the claim holds under |
| `spatial_context` | sites, regions, coordinates, habitats, depths |
| `temporal_context` | dates, seasons, durations, lags, study periods |
| `population_context` | taxa, life stages, cohorts, communities |
| `experimental_context` | treatments, designs, controls, comparators, ambient conditions |
| `attribution` | whose finding it is: these authors' data, their claim, or a cited work |
| `quantity` | values, units, intervals, statistics, sample sizes |

## Transformation operations

A controlled vocabulary. Several may apply to one alignment, and the one that
makes the weakest claim about the source decides the alignment's
`evidence_class`.

| Operation | Evidence | Intended use |
|---|---|---|
| `COPY` | copied | The sentence uses the article's own words for this role, unchanged apart from whitespace. The safest label and the most useful one: a COPY is a deterministic rule waiting to be read off. |
| `NORMALIZE` | copied | The same words in a regularised surface form: inflection, capitalisation, number formatting, unit spelling, a symbol written out. Nothing is added and nothing is decided. |
| `REMOVE_DISCOURSE` | copied | Discourse material around the claim is dropped — "Interestingly,", "As shown in Fig. 3,", "In contrast," — with the claim itself untouched. Dropping a hedge is never this; that is a modality change. |
| `REORDER` | copied | The same material in a different order, including a passive turned active or a clause moved. Use it on the roles whose words moved, so a syntactic transformation is visible as one. |
| `RESOLVE_COREFERENCE` | explicated | A pronoun, demonstrative or elliptical reference is replaced by its antecedent **as the article states it**. The antecedent is itself a source span, usually in another sentence; give both spans. |
| `RESOLVE_ABBREVIATION` | explicated | An abbreviation, acronym, code or symbol is replaced by the expansion the article gives. Include the span where the article defines it when there is one. |
| `SPLIT` | copied | One source statement was divided and this sentence carries one part of it. The other parts are other findings. |
| `MERGE` | copied | Material from several source spans was brought together into this role — a treatment named in the methods with a result in the results section. |
| `EXPLICITATE` | explicated | Something the article states elsewhere, or states implicitly in a way the text settles, is made explicit: the units of a bare number, the comparator of "higher", the site of "the plots". It must be recoverable from the source spans given; if it is not, it is `INFER`. |
| `PRESERVE_MODALITY` | copied | The article's hedging or certainty is deliberately carried over unchanged. Used on the modality role so that keeping uncertainty is recorded as a decision rather than looking like an accident. |
| `GENERALIZE` | inferred | The sentence states something broader than the source span: a species becomes a genus, one site becomes a habitat, one season becomes a rule. Always inference, never explication, and always worth a person's look. |
| `INFER` | inferred | The sentence asserts something the source spans do not state, including a causal reading of an association, a direction the text does not give, or a confidence the authors did not express. Declaring it is honest; it does not make it supported. |
| `OTHER` | unclassified | A transformation none of the above describes. Say what it was in `note`; it is a candidate for a new operation rather than a catch-all to hide in. |

## Explication versus inference

The distinction is the point of the layer, so it is carried in the data rather
than left to a reader's judgement:

- **`copied`** — the sentence uses the article's words.
- **`explicated`** — the sentence says something the article's own text settles:
  the antecedent of a pronoun, the expansion of an abbreviation, the unit of a
  number. Supported.
- **`inferred`** — the sentence asserts more than the source spans state. Not
  supported, however reasonable.
- **`unclassified`** — `OTHER`, which needs a person to name what happened.

An alignment that both copies and infers is `inferred`: the inference is the
part that has to be checked, and averaging it away would be exactly the failure
this layer exists to prevent. `inference_used` on the envelope and
`sentences_with_inference` in the export manifest make the inferring records
filterable in one step.

The four moves the brief forbids doing silently each have a deterministic check
of their own, and none of them can be cleared by a label alone — see below.

## What is checked, and how

Labels are proposals about the model's own work. The checks are what the two
texts actually show. They run on every alignment, with no model call.

**Per alignment:**

| Check | What it catches |
|---|---|
| source quotation located | a quotation that is not in the article at all (`source_span_not_in_article`), or matched only fuzzily (`source_span_inexact`) |
| quoted from what was shown | a quotation found elsewhere in the paper than the stretch supplied for that finding (`outside_source_window`) |
| sentence quotation located | a "quotation" of the sentence that is not in it (`sentence_span_not_in_sentence`) |
| one side at least | an alignment that aligns nothing (`no_span`); a source span with nothing in the sentence is kept and marked (`nothing_in_the_sentence`), because a dropped hedge is a real alignment |
| implicit consistency | `implicit` with a source span (`implicit_with_source_span`), or without a reason (`implicit_without_reason`) |
| a COPY really is one | `copy_is_not_verbatim`: the source characters and the sentence characters differ by more than whitespace |
| vocabularies | `unknown_operation:<x>` (replaced by `OTHER`), `unknown_role:<x>` |
| the record's own schema | `schema:<message>` — the stored record is validated against `RECORD_SCHEMA` as written |

**Per sentence**, over the whole sentence and the union of everything its
alignments cite — because a hedge in one span may be carried by the modality
alignment rather than by the alignment whose span it sat in:

| Check | What it catches |
|---|---|
| `modality_lost` | the cited source hedges and the sentence does not: a dropped hedge strengthens the claim |
| `certainty_added` | a certainty word in the sentence that no cited span uses |
| `negation_dropped` | the cited source denies something and the sentence does not: a reversed claim |
| `negation_unsourced` | the sentence denies something no cited span denies — either unsupported, or the negation was never aligned |
| `causal_strengthening` | association wording in the source and causal wording in the sentence |
| `generalization_declared`, `inference_declared` | an alignment that goes beyond its source spans, by its own label |

`certainty_added` and `causal_strengthening` drop from `problem` to `declared`
when an alignment declares `INFER` or `GENERALIZE` — the move is still recorded
and still counted, it is simply no longer a surprise. `modality_lost`,
`negation_dropped` and `negation_unsourced` stay problems whatever the labels
say: nothing in the vocabulary makes a lost hedge or a reversed negation
acceptable.

The envelope also reports **coverage**: how much of the sentence the alignments
account for, with the stretches no alignment claims listed verbatim. A sentence
with half of itself unaligned is a weaker training example, and saying so is
cheaper than discovering it later.

## Validation status

| Status | Meaning |
|---|---|
| `valid` | every check passed: the quotations are there, the spans resolve, and the labels agree with the texts |
| `unverified` | a check disagreed with a label, or a span matched only fuzzily. Usable, with a person's eye |
| `invalid` | a fabricated quotation, a span in neither text, or an unknown role |

The envelope's status is the worst of its records plus the sentence-level
problems. Separately, `corpus_align.staleness` reports `none`, `failed`,
`stale` (the sentence was edited), `accepted` or `rejected` — an alignment
describes one wording, and the only things it depends on are that wording and
the article text.

A person may accept or reject a sentence's alignments; nothing waits for them
to, and no alignment is ever built by hand.

## Running it

Alignments are proposed in the same job as the sentences, by the same model, as
soon as extraction finishes — one model call per handful of findings
(`corpus_align.CHUNK`, six by default). The sentences are saved first, so a
failure in alignment costs the alignment calls and nothing else.

To propose them again — after editing the prompt, or for papers extracted
before this existed:

```bash
python manage.py interstitial warp_cli align papers/<id> --model spark-gemma
```

```bash
python manage.py interstitial warp_cli align papers/<id> --refresh --chunk 4
```

On the interstitial page, **Propose alignments again** above the sentence list. Both run
only on sentences whose alignments are missing, failed or stale unless
`--refresh` is given, and never on an ignored sentence.

A paper needs its corpus first (`python manage.py interstitial migrate_corpus apply media/interstitial/papers`),
because alignments are offsets into the canonical text.

The prompt lives in `corpus_align_prompts.md`, version `corpus-align/1`, and is
read at run time. It is deliberately **not** part of `warp_mode_prompts.md`:
that file's version is an input to every annotation's freshness, so adding a
stage to it would mark every existing annotation stale. Alignments have their
own version, and can be re-derived without touching an annotation.

## Inspecting alignments

```
GET /interstitial/assignments/<assignment>/api/documents/<id>/findings/<finding_id>/alignments
```

returns the sentence, the source windows, and the spans to highlight in each —
offsets relative to the text it hands over, so a client only has to wrap
characters in a mark. In the interface, each sentence has a **Semantic
alignments** panel: the sentence and its source passages with corresponding
highlights, coloured by evidence class (green copied, blue explicated, amber
inferred), and a row per role naming the operations, the evidence class, the
status and any problems. Hovering a highlight or a row lights up its partner on
the other side. Cross-sentence evidence appears as two highlighted windows, one
per paragraph.

```
POST /interstitial/assignments/<assignment>/api/documents/<id>/findings/<finding_id>/alignments/review
     {"version": n, "decision": "accepted" | "rejected" | "pending"}
```

records a person's verdict on the proposals. Optional.

## Export

`alignments.jsonl` in the parallel corpus export, one record per line, with the
document and passage identifiers that join it to the rest:

```bash
python manage.py interstitial warp_cli corpus media/interstitial/papers/* --out corpus_2026_11
```

Each line carries the full record above plus `sentence_id`, `run_id`,
`sentence_revision`, the proposing `model` and `prompt_id`, whether a person
reviewed it, and `alignment_status`. The manifest's
`statistics.alignments` counts them by role, status, evidence class and
operation, with `cross_sentence`, `implicit`, `sentences_with_inference` and
the mean sentence coverage; `vocabularies.alignment_*` carries the controlled
vocabularies, so the dataset explains its own labels.

The check to run before trusting an alignment:

```python
import json
documents = {d["text_id"]: d for d in map(json.loads, open("documents.jsonl", encoding="utf-8"))}
sentences = {s["sentence_id"]: s for s in map(json.loads, open("interstitial_sentences.jsonl", encoding="utf-8"))}
for a in map(json.loads, open("alignments.jsonl", encoding="utf-8")):
    article = documents[a["source_spans"][0]["text_id"]]["text"]["content"] if a["source_spans"] else ""
    for span in a["source_spans"]:
        assert article[span["start"]:span["end"]] == span["text"]
    sentence = sentences[a["sentence_id"]]["sentence"]
    for span in a["sentence_spans"]:
        assert sentence[span["start"]:span["end"]] == span["text"]
```

For rule induction, start from `status == "valid"` and
`evidence_class in ("copied", "explicated")`; keep the `inferred` ones as the
negative set, which is what they are.

## Files

| File | What it is |
|---|---|
| `corpus_align.py` | the vocabularies, the resolver, every check, the envelope, the run and the inspection payload |
| `corpus_align_prompts.md` | the alignment prompt and its output schema, version `corpus-align/1` |
| `test_corpus_align.py` | negation, modality, passive voice, coreference, cross-sentence evidence, multiple findings, and every guard |
