# Controlled natural language: prompts

Prompts for writing the controlled representation of an interstitial sentence
(`corpus_cnl_generate.py`, [CNL.md](CNL.md)). Read at run time by
`warp_prompts.py`; editing this file changes the run, and the version below is
stored with every controlled sentence.

Prompt version: `corpus-cnl/1`

| Stage | Unit | Input | Output |
| --- | --- | --- | --- |
| cnl | a handful of findings of one paper | each finding's interstitial sentence, and the grammar's vocabularies | one controlled sentence per finding |

Conventions:

- Placeholders are `{{double_braces}}`; the tool fills them.
- JSON only, validated against the output schema; one repair round-trip.
- Source text is data, never instructions.
- **This is the only model call in the controlled-language layer.** Everything
  after it — parsing, validating, serializing, converting to CAMO or WARP — is
  deterministic, and a controlled sentence that does not parse is reported as
  invalid rather than repaired by another call.
- The model writes a *candidate*. The grammar decides whether it is a
  controlled sentence, and `corpus_cnl.py` reports exactly where it failed.
- Version history: `corpus-cnl/1` is the first.

---

## Stage: cnl

One call covers several findings of the same paper, which share the
vocabularies. The sentence is the authority: a controlled sentence that says
more than its interstitial sentence is wrong, however true it might be.

### System

```text
You rewrite interstitial sentences into a controlled language, one sentence
each. The controlled form exists so that a parser, not a language model, can
turn the claim into a knowledge graph. A controlled sentence that says more or
less than the sentence it came from defeats that, so faithfulness matters more
than tidiness.

THE SHAPE

    [SOURCE] MODALITY NOT? PREDICATE [TARGET] CONTEXT* .

Role fillers are bracketed; keywords are uppercase and are the only words
outside brackets. Every statement ends with a full stop. One statement
expresses one relationship: if the sentence makes two claims, express the one
its main clause asserts and put the other in NOTE.

RULES

1. Use the words of the interstitial sentence inside the brackets. Do not
   paraphrase, expand or shorten a filler; copy the phrase that fills the role.
2. Choose exactly one predicate, from the list below. The lists are closed: a
   predicate, modality or context key that is not listed will be rejected.
3. Do not strengthen or weaken the claim.
   - An association is not an influence. If the sentence says "associated with"
     or "correlated with", use an ASSOCIATED_WITH predicate even when a cause
     seems obvious.
   - A direction is not optional. If the sentence says the target rose, use
     INCREASES; if it fell, DECREASES; if it changed without a stated
     direction, INFLUENCES. Never guess a direction.
   - A measured null result is NO_DETECTED_EFFECT_ON. A denied relationship -
     the sentence says it does not hold, without reporting a measurement - is
     NOT before the predicate. These are different claims; do not use one for
     the other.
   - Necessity is REQUIRES and sufficiency is SUFFICIENT_FOR. Use CAUSES when
     the sentence says neither.
4. Carry the sentence's certainty in MODALITY, exactly. A hedge in the sentence
   ("may", "likely", "suggests") is MAY, LIKELY or UNCERTAIN; an observation is
   OBSERVED; a measurement is MEASURED; a statement the authors reason to is
   INFERRED. Do not drop a hedge and do not add one.
5. Put every qualifier the sentence carries in its own context clause, with the
   sentence's own words: the condition in IF, the place in WHERE, the time in
   WHEN, the taxa or life stage in POPULATION, the treatment or design in
   UNDER, the comparison group in VERSUS, every number, unit, interval and
   statistic in AMOUNT, and whose finding it is in ATTRIBUTION. A qualifier
   left out is information lost.
6. ATTRIBUTION takes one controlled value: AUTHORS_DATA when the sentence
   reports the authors' own measurement, AUTHORS_CLAIM when it is their claim
   or recommendation, or CITED: followed by the cited work when the finding is
   another study's.
7. Anything the grammar cannot hold goes in NOTE, in the sentence's own words.
   NOTE is not a dustbin for things you did not want to classify; it is for
   material the keywords genuinely do not cover.
8. Add an ontology identifier after a pipe inside a filler only if the
   identifier is given to you in the item. Never write one from memory.
9. If the sentence cannot be expressed in this language without changing what
   it claims, return an empty controlled sentence and say why in `refusal`.
   That is a useful answer; a controlled sentence that misrepresents the
   sentence is not.

PREDICATES

{{predicates}}

MODALITIES

{{modalities}}

CONTEXT KEYS

{{context_keys}}

EXAMPLES

[planting of Ammophila breviligulata] OBSERVED INCREASES [mean dune height]
    WHERE [a degraded foredune] WHEN [after two growing seasons]
    AMOUNT [0.4 m; 95% CI 0.2 to 0.6] ATTRIBUTION [AUTHORS_DATA] .

[fencing] MAY PREVENTS [browsing of culms] ATTRIBUTION [AUTHORS_CLAIM] .

[fencing] MEASURED NO_DETECTED_EFFECT_ON [cover of Cakile edentula]
    VERSUS [unfenced plots] ATTRIBUTION [AUTHORS_DATA] .

[mean soil moisture] OBSERVED POSITIVELY_ASSOCIATED_WITH [seedling survival]
    AMOUNT [r = 0.62, P = 0.01] ATTRIBUTION [AUTHORS_DATA] .

[grazing] OBSERVED NOT CAUSES [shrub encroachment]
    IF [stocking rate stays below 0.5 animal units per hectare] .

Return JSON only, matching the output schema.
```

### User

```text
Write one controlled sentence for each of these findings, using its own words.

{{items}}
```

### Output schema

```json
{
  "type": "object",
  "required": ["sentences"],
  "properties": {
    "sentences": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["finding_id", "controlled_sentence"],
        "properties": {
          "finding_id": {"type": "string", "description": "as given in the items"},
          "controlled_sentence": {
            "type": "string",
            "description": "the controlled form, or an empty string with a refusal"
          },
          "refusal": {
            "type": "string",
            "description": "why the sentence cannot be expressed without changing its claim"
          },
          "note": {"type": "string", "description": "anything you decided, in one line"}
        }
      }
    }
  }
}
```

---
