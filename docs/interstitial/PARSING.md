# Linguistic analysis and pattern abstraction

A conventional dependency parser reads the article's own passages and the
interstitial sentences written from them, and records what it finds. No model,
no network, no prompt: `python manage.py interstitial warp_cli parse media/interstitial/papers` is the one command in
this tool that needs nothing but the text.

The purpose is recurring structure. "The grazing treatment increased plant
diversity." and "The fire treatment reduced shrub cover." are different claims
about different systems; they are one grammatical shape, and a shape that
recurs is a candidate for an executable extraction rule. The pattern layer makes
the shape an identifier, so counting recurrences is counting ids.

**Derived, not asserted.** Every record here carries `derived_by: "parser"` and
`validated: false`. A dependency label is a general-purpose model's guess about
ecological prose. The semantic layer ([ALIGNMENT.md](ALIGNMENT.md)) is where
claims live, and the two are joined, never merged: each pattern record lists its
`inputs` (`parser`, `alignment`, `ontology`) and is `validated` only where a
person accepted the semantic input it rests on.

## What is captured

**Per token** (`corpus-token/1`): text and character offsets, lemma, part of
speech, detailed tag, dependency relation, head, morphological features,
sentence identifier, and the named-entity type and IOB where the model gives
one. Offsets are absolute in the text analysed — document offsets for a
passage, sentence offsets for an interstitial sentence — so a token joins to a
passage, an alignment span and a coverage row by the same arithmetic.

**Per sentence** (`corpus-parse-sentence/1`): the dependency tree, the root
predicate, active or passive voice with the arcs that decided it, subject and
object candidates, negation markers with their scope, modal verbs,
conjunctions and coordinated clauses, conditional constructions, comparative
constructions, noun phrases, and predicate-argument structures where the arcs
reliably give them — each argument carrying the arc it came from and how far
that arc can be trusted (`high` for a subject or object, `low` for an oblique).

## The six pattern levels

| level | inputs | abstracts away | keeps |
|---|---|---|---|
| `surface` | parser, alignment | the role fillers | every word |
| `lemma` | parser, alignment | inflection | the lexical choice (`increase` vs `reduce`) |
| `pos` | parser | the words | the part-of-speech sequence |
| `dependency` | parser | the words and their order | the root's voice and its argument arcs |
| `semantic_role` | alignment | the grammar | which roles are present and how they relate |
| `ontology_constrained` | alignment, ontology | the language | the terms the annotation selected |

The two sentences above share their `pos`, `dependency` and `semantic_role`
patterns and differ at `surface` and `lemma`: the shared abstract pattern with
the lexical and semantic distinctions intact. A pattern id is a hash of its
level and its text, so `warp_cli.py patterns` only has to count:

```bash
python manage.py interstitial warp_cli patterns media/interstitial/papers --level dependency
```

An `ontology_constrained` pattern is only produced where a term the annotation
actually selected has a label matching a role's wording. That match is a
documented heuristic, not a mapping anyone asserted; a role with no match keeps
its role name, and a pattern with no match at all is reported unavailable rather
than built out of nothing.

## Provenance and caching

Every analysis carries the parser name, library version, model, model version,
pipeline, disabled components, dependency label scheme and analysis version.
Analyses are cached under `<paper>/corpus/parse/` with a key of
`sha256(text)[:16]-sha256(parser provenance)[:16]`, so the same text and the
same parser is never reparsed, and a new parser version is a new key rather
than an invalidation. `state.json` keeps only the summary — what was analysed,
with which parser, and the cache keys — because a parse is a pure function of
the text and the parser.

## Running it

```bash
python manage.py interstitial warp_cli parse media/interstitial/papers --verbose
```

```bash
python manage.py interstitial warp_cli parse media/interstitial/papers --model en_core_web_lg --refresh
```

It also runs automatically at the end of extraction and of the **Propose
alignments again** step, where it costs nothing and needs no model. Install the
parser with:

```bash
pip install -e ".[nlp]"
```

The `nlp` extra installs spaCy and `en_core_web_sm` together, pinned to
spaCy 3.7 and model 3.7.1: the parser tests and the rule-library baseline
were recorded with that model, and model 3.8 parses some terse sentences
differently. The `interstitial` extra includes the same pins.

Without it, everything else in the tool works unchanged and the layer reports
itself unavailable with the command that fixes it.

## Exports

`parses.jsonl` — one line per analysed text: each interstitial sentence, and
each source passage an extraction or an alignment cites, with its tokens and
sentence analyses. The whole 11,000-token article analysis is not exported;
every passage actually cited is.

`patterns.jsonl` — one line per sentence per level, with its pattern id,
`inputs`, `derived_by` and `validated`.

The manifest carries `versions.linguistic_analysis`,
`versions.pattern_abstraction`, `vocabularies.pattern_levels`,
`vocabularies.argument_roles`, `statistics.linguistic`, `statistics.patterns`
and the full `parser_limitations` list, so an exported corpus states its own
limits.

## Parser limitations

These are properties of this layer, recorded rather than discovered later. The
list below is also in `corpus_parse.LIMITATIONS` and in every export manifest.

- The model is a **general-purpose English pipeline**, not a biomedical or
  ecological one. Binomial nomenclature is routinely mis-parsed: in
  `en_core_web_sm`, *Quercus rubra* parses as a proper noun followed by a finite
  verb, and taxon and habitat names are often labelled `ORG` or `PERSON`.
- **Named entities are unreliable** on this prose and are recorded as the parser
  gave them — for filtering, not as classifications to trust.
- **Terse scientific sentences are the weakest case.** With a gerund subject and
  no determiner, `en_core_web_sm` attaches the main verb as a modifier, so
  "Grazing increased plant diversity." parses with *Grazing* as the root and
  *increased* as an adjectival modifier. A determiner or a nominal modifier is
  usually enough to recover the right analysis; a larger model
  (`en_core_web_md`, `_lg`, `_trf`) is the real fix, and the model is a
  parameter everywhere in this layer for that reason.
- An **out-of-vocabulary term** is often tagged as a verb ("forb"), which
  changes the part-of-speech pattern without changing the sentence.
- The article text is **converted markdown**, so headings, tables and figure
  captions are parsed as running text and sentence segmentation across them is
  unreliable. A passage view is bounded by the passage's own offsets, which
  limits but does not remove this.
- **Dependency label sets differ between models** (`en_core_web_sm` emits
  ClearNLP labels such as `dobj`, `nsubjpass`, `neg`; a Universal Dependencies
  model emits `obj`, `nsubj:pass`, `advmod`). Every rule here accepts both, and
  the scheme is recorded in the provenance — but a pattern id from one scheme is
  not comparable with one from the other, which is why the parser provenance is
  part of the cache key and of the manifest.
- **Voice, conditionality and comparison are heuristics** over the parse, not
  trained classifiers.
- **Predicate-argument structures are read off dependency arcs**, not from a
  semantic role labeller. Obliques are marked `low`.
- **No coreference resolution.** A pronoun is a pronoun here; resolving it is
  the semantic layer's claim.

## Files

| File | What it is |
|---|---|
| `corpus_parse.py` | the parser protocol, the spaCy adapter, token and sentence analysis, the cache, and the join onto semantic roles |
| `corpus_patterns.py` | the six levels, pattern ids and the recurrence report |
| `warp_fixtures.py` | `FixtureParser`, the offline stand-in that implements the same protocol (mechanics only, never linguistics) |
