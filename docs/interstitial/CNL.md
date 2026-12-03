# The controlled natural language

A third representation of a finding, between the prose and the knowledge graph.
It does not replace either of the first two; the tool keeps all three:

| | representation | written by | read by |
|---|---|---|---|
| 1 | the **original scientific prose** | the article's authors | a reviewer, as a source passage with character offsets ([CORPUS.md](CORPUS.md)) |
| 2 | the **human-readable interstitial sentence** | a language model, corrected by a reviewer | a reviewer; everything downstream is annotated from it |
| 3 | the **controlled sentence** | a language model at first, in a closed grammar | a parser, with no model involved |

The point of the third is that the step from language to structure stops being a
model call. A model may write the controlled sentence — that is what
`corpus_cnl_prompts.md` is for — but parsing it, validating it, serializing it
and converting it into CAMO or WARP are all deterministic.

## Contents

- [The grammar](#the-grammar)
- [The predicate registry](#the-predicate-registry)
- [Modalities and context keys](#modalities-and-context-keys)
- [The semantic record](#the-semantic-record)
- [Abstention](#abstention)
- [Round trips](#round-trips)
- [Grounding](#grounding)
- [Adapters](#adapters)
- [Testing a sentence](#testing-a-sentence)
- [Extending the language](#extending-the-language)
- [Limitations](#limitations)
- [Files](#files)

## The grammar

Grammar version `cnl-grammar/1`, in `corpus_cnl_grammar.lark`, parsed with Lark.
One statement is one relationship:

    [SOURCE] MODALITY? NOT? PREDICATE [TARGET] CONTEXT* .

Role fillers are bracketed. That is what makes the language parseable without
guessing where a slot ends: everything between `[` and `]` is the filler's own
words, and every keyword outside the brackets is reserved. A filler may carry an
ontology identifier after a pipe:

    [mean dune height | PATO:0000119]

Six examples, one per category:

```
[planting of Ammophila breviligulata] OBSERVED INCREASES [mean dune height]
    WHERE [a degraded foredune] WHEN [after two growing seasons]
    AMOUNT [0.4 m; 95% CI 0.2 to 0.6] ATTRIBUTION [AUTHORS_DATA] .

[fencing] MAY PREVENTS [browsing of culms] ATTRIBUTION [AUTHORS_CLAIM] .

[grazing] OBSERVED NOT CAUSES [shrub encroachment] .

[fencing] MEASURED NO_DETECTED_EFFECT_ON [cover of Cakile edentula]
    VERSUS [unfenced plots] .

[thinning] OBSERVED INCREASES [seedling density]
    IF [the canopy closes within five years] .

[mean soil moisture] OBSERVED POSITIVELY_ASSOCIATED_WITH [seedling survival]
    AMOUNT [r = 0.62, P = 0.01] .
```

The keyword terminals in the grammar file are placeholders
(`{{predicates}}`, `{{modalities}}`, `{{context_keys}}`) filled from the
registry in `corpus_cnl.py` at load time, so a predicate cannot exist in the
language without existing in the registry, or the other way round.

## The predicate registry

Registry version `cnl-predicates/1`. Each predicate records what asserting it
commits to — `family`, `direction` and whether it claims causation at all —
which is what keeps two predicates from being merged because their English looks
alike.

| predicate | family | direction | causal | what it commits to |
|---|---|---|---|---|
| `INCREASES` | influence | positive | yes | the source raises the target |
| `DECREASES` | influence | negative | yes | the source lowers the target — not the negation of `INCREASES` |
| `INFLUENCES` | influence | unspecified | yes | an effect whose sign the text does not give |
| `POSITIVELY_ASSOCIATED_WITH` | association | positive | no | they vary together, with no causal commitment |
| `NEGATIVELY_ASSOCIATED_WITH` | association | negative | no | they vary inversely, with no causal commitment |
| `ASSOCIATED_WITH` | association | unspecified | no | associated, with neither sign nor causal commitment |
| `CAUSES` | causation | unspecified | yes | causation as such, with no direction of change |
| `ENABLES` | enablement | positive | yes | makes possible without being sufficient |
| `PREVENTS` | prevention | negative | yes | stops the target occurring — not `DECREASES`, which lowers a quantity |
| `REQUIRES` | necessity | none | yes | the source is necessary for the target |
| `SUFFICIENT_FOR` | sufficiency | none | yes | the source on its own brings the target about |
| `NO_DETECTED_EFFECT_ON` | null | none | no | the relationship was looked for and not found |

**Negated relationships** are the thirteenth distinction, and are a modifier
rather than a predicate: `NOT` before any predicate. `NOT CAUSES` and
`NO_DETECTED_EFFECT_ON` are deliberately different records — a denial is not a
measurement, and `corpus_cnl` keeps them apart even though both downstream
schemas collapse them (see [Adapters](#adapters)).

The three pairs most likely to be collapsed, and why they are not:

- `INCREASES` and `POSITIVELY_ASSOCIATED_WITH` share a direction and differ on
  `causal`. That one bit is the difference between an effect and a correlation.
- `DECREASES` and `PREVENTS` are both negative and differ on `family`: lowering
  a quantity is not stopping an occurrence.
- `CAUSES`, `REQUIRES` and `SUFFICIENT_FOR` are all causal and differ on what
  they claim about necessity and sufficiency, which `CAUSES` leaves open.

## Modalities and context keys

Modality is what the text commits to epistemically. `hedged` is what a
downstream schema usually wants; the token is kept so the difference between
"we observed" and "we infer" survives.

`OBSERVED`, `MEASURED`, `REPORTED` (not hedged) · `INFERRED`, `PREDICTED`,
`MAY`, `LIKELY`, `UNLIKELY`, `UNCERTAIN` (hedged).

Context keys each take one bracketed filler and may repeat — two sites are two
`WHERE` clauses, not one guess about which was meant:

| key | kind | holds |
|---|---|---|
| `IF` | conditional | the condition the claim holds under |
| `WHERE` | spatial | site, region, habitat |
| `WHEN` | temporal | date, season, duration, lag |
| `POPULATION` | population | taxa, cohort, life stage |
| `UNDER` | experimental | treatment, design, ambient conditions |
| `VERSUS` | comparison | what the effect was assessed against |
| `AMOUNT` | measurement | value, unit, interval, statistic, verbatim |
| `ATTRIBUTION` | attribution | `AUTHORS_DATA`, `AUTHORS_CLAIM` or `CITED: …` |
| `NOTE` | note | anything the grammar cannot hold, visibly uninterpreted |

`NOTE` is the pressure valve. Material that lands there is *not* lost and *not*
interpreted, which is better than either silently dropping it or inventing a
slot for it.

## The semantic record

A parse produces a typed `corpus_cnl.Statement` (frozen dataclasses) plus the
abstract syntax tree it came from. `as_dict()` is the JSON form
(`corpus-cnl-record/1`): the source and target with their groundings, the
predicate with its family, direction, causal and null flags, the modality with
its epistemic status and whether it hedges, `negated`, every context with its
kind, and a `record_id` derived from the claim — so two spellings of one claim
share an identifier and two different claims do not.

## Abstention

`corpus_cnl.parse` never raises on bad input and never guesses. It returns a
status:

| status | meaning |
|---|---|
| `parsed` | a typed record |
| `invalid` | it does not conform: the position, the message, and what was expected (including the registry's full keyword lists) |
| `ambiguous` | the grammar offers more than one reading; the readings are reported and none is chosen |
| `empty` | nothing was given |

`invalid` also covers what a context-free grammar cannot check: an empty role
filler, a predicate outside the registry, and an uncontrolled `ATTRIBUTION`
value.

The shipped grammar is designed to be unambiguous, so `ambiguous` is reserved
for an extension that is not — but parsing runs through Lark's Earley parser
with `ambiguity="explicit"` either way, so an ambiguous extension is reported
rather than silently resolved behind the extender's back.

## Round trips

`serialize` writes a record back out canonically: contexts in a fixed order,
one space between tokens, groundings written back. So
`parse(serialize(parse(text)))` is a fixed point, and a sentence written in a
different context order round-trips to the same record and the same
`record_id`. `canonical(text)` answers "is this the canonical spelling?" in one
call; `equivalent(a, b)` compares two records ignoring filler case and
whitespace and nothing else.

## Grounding

A filler that carries an identifier keeps it, and its grounding status is
`validated`. A filler without one starts `unresolved`. `ground()` fills them in
from terms a downstream annotation actually selected, and:

- matches on a single unambiguous label match only;
- marks it `validated` only when the caller says a person accepted the
  annotation those terms came from, otherwise `proposed`;
- returns `conflict` when several terms share a label, and `unresolved` when
  none matches.

**No identifier is ever invented.** The consequence is visible downstream: CAMO
requires an `entity_term` on every node, so a conversion from an ungrounded
sentence is reported `incomplete` rather than producing a node with a
made-up term.

## Adapters

The core language mentions no schema. `corpus_cnl_adapters.py` is the one place
a record meets one, behind a small interface:

```python
adapter.provenance()            # what it is and what it targets
adapter.convert(statement)      # the records, and everything it could not carry
```

Every conversion reports `status` (`complete`, `incomplete`, `unavailable`),
`records`, `missing` (slots the schema requires that the language does not
carry), `unmapped` (parts the schema has no slot for, kept verbatim), `lossy`
and `notes`.

Both schemas were read before anything was mapped, and two findings shaped the
result:

1. **CAMO 0.10.0 and the pinned WARP release share one predicate vocabulary**
   (`CausalPredicateEnum`). So one mapping table serves both; what differs is
   the record shape — CAMO's `CausalEdge` against WARP's `CausalStatement` —
   and what each requires.
2. **Neither has a slot for the sign of an influence or an association.** CAMO
   carries direction of change on a node's `state_or_change_qualifier`, and
   `direction` on the edge is about which way the arrow points. So the sign is
   mapped where a target predicate's own definition expresses it
   (`DECREASES → disrupts`, "degrades, suppresses"; `INFLUENCES → regulates`,
   "direction may be positive or negative") and reported `unmapped` where it is
   not (`INCREASES → causes`). This is a real limitation of the target schemas,
   reported rather than smoothed over.

`python manage.py interstitial warp_cli cnl --mapping` prints the whole table with its reasoning.
Highlights:

| controlled | CAMO predicate | claim strength | notes |
|---|---|---|---|
| `INCREASES` | `causes` | `direct_causal` | the positive sign has no edge slot and is reported unmapped |
| `DECREASES` | `disrupts` | `direct_causal` | `disrupts` is defined as degrading the target |
| `INFLUENCES` | `regulates` | `direct_causal` | `regulates` is defined as a modulation of either sign |
| `ASSOCIATED_WITH` | `associated_with`, or `correlated_with` when `AMOUNT` gives a statistic | `associational` | the schema's own distinction |
| `REQUIRES` | `causes` + `necessity: explicitly_asserted` | `direct_causal` | necessity is its own slot |
| `SUFFICIENT_FOR` | `causes` + `sufficiency: explicitly_asserted` | `direct_causal` | sufficiency is its own slot |
| `NO_DETECTED_EFFECT_ON` | `causes` + `negated: true` | `no_relationship` | the schema's documented encoding of a null |
| `NOT <predicate>` | the predicate + `negated: true` | `no_relationship` | **collapses with the row above**, which the conversion's notes say |

A hedged modality weakens `direct_causal` to `uncertain_causal`; an association
stays associational and a null stays a null, because neither is made more or
less certain by a hedge.

`CamoAdapter.graph()` wraps a conversion as a `CausalGraph`, which is what the
schema validation tests feed to LinkML. An `incomplete` conversion wrapped that
way fails validation, which is the honest result.

## Testing a sentence

```powershell
python manage.py interstitial warp_cli cnl "[fencing] MAY PREVENTS [browsing of culms] ."
```

prints the status, the record id, the canonical spelling, the predicate with
its family and direction, the modality, every role and context with its
grounding status, and one conversion per adapter with everything each could not
carry. `--json` adds the record and the schema objects, `--notes` adds each
adapter's reasoning, `--file` reads one sentence per line, and `--registry`,
`--grammar` and `--mapping` print the language itself.

## Extending the language

The extension points, in the order they are usually needed:

1. **A new predicate.** Add a `Predicate` to `REGISTRY` in `corpus_cnl.py` with
   its family, direction, causal flag and description, and bump
   `REGISTRY_VERSION`. The grammar picks the keyword up automatically. Then add
   a row to `PREDICATE_MAP` in `corpus_cnl_adapters.py` — an assertion fails at
   import if you forget, so a predicate cannot reach the language without a
   documented mapping. If no downstream predicate is faithful, map it to the
   closest and record the loss in `note`; do not reuse an existing predicate to
   avoid the paperwork.
2. **A new modality or context key.** Add it to `MODALITIES` or `CONTEXT_KEYS`,
   and a context key to `CONTEXT_ORDER` (another assertion checks this), then
   handle it in each adapter's context mapping — an unhandled key becomes
   `unmapped`, which is safe but uninformative.
3. **A new grammar shape.** Edit `corpus_cnl_grammar.lark` and bump
   `GRAMMAR_VERSION`. Parsing already runs with explicit ambiguity, so if the
   new shape makes a sentence ambiguous the parser will say so instead of
   picking a reading.
4. **A new downstream schema.** Implement `provenance()` and `convert()`, add
   it to `adapters()`, and read the schema first: both adapters here were
   written after reading the real LinkML, and both found required slots the
   language does not carry.

A version bump is not cosmetic: `GRAMMAR_VERSION` and `REGISTRY_VERSION` are
recorded in every envelope, every record and every export row, so a corpus
assembled across a change says which half came from which.

## Limitations

- **One relationship per statement.** A finding that makes two claims needs two
  controlled sentences. There is no conjunction, no nesting and no reference
  from one statement to another, which is deliberate: those are the features
  that make a controlled language ambiguous.
- **Fillers are free text.** The grammar checks that a role is filled, not what
  it is filled with. `[the thing that happened]` is a valid source. The
  grounding status says whether anything has pinned it down.
- **The sign of an influence survives the record and not the conversion** into
  either schema supported here. That is the schemas' limit, reported per
  conversion.
- **A denied relationship and a measured null collapse downstream.** Both
  schemas encode them identically; the controlled language does not, and the
  conversion notes say where the distinction stops.
- **`AMOUNT` is verbatim.** Nothing parses "34% (P = 0.004)" into a numeric
  value, an interval and a p-value. Doing so would be interpretation, and the
  schemas' numeric slots are left empty rather than filled from a guess.
- **`ATTRIBUTION` and `POPULATION` have no edge-level home** in either schema;
  they are reported unmapped. In CAMO taxa belong on a node and attribution on
  the graph's source document.
- **CAMO conversions need two things the language does not carry**: an
  `entity_term` per node (the grounding) and at least one
  `philosophical_accounts` value. Both are reported as `missing` rather than
  invented, so a conversion is honestly `incomplete` until they are supplied.
- **The grammar is uppercase and bracketed**, which is readable but not
  idiomatic English. It is an intermediate representation, not a style of
  writing; representation two is the one meant for people.
- **Lark is required.** Without it, `corpus_cnl.available()` is false and
  parsing reports itself unavailable with the install command. Everything else
  in the tool is unaffected.

## Files

| File | What it is |
|---|---|
| `corpus_cnl_grammar.lark` | the grammar, with its documented examples, version `cnl-grammar/1` |
| `corpus_cnl.py` | the registry, the parser, the typed record, the serializer, grounding, and a finding's third representation |
| `corpus_cnl_adapters.py` | the adapter interface, the shared predicate mapping table, and the CAMO and WARP adapters |
| `test_corpus_cnl.py` | round trips, semantic preservation, abstention, grounding, and one example per category the brief names |
| `test_corpus_cnl_adapters.py` | the mapping, what it refuses to collapse, and validation against the real CAMO LinkML and the pinned WARP release |
