# Semantic alignment: prompts

Prompts for aligning an interstitial sentence to the article passage it was
written from, role by role (`corpus_align.py`, `CORPUS.md` → Alignments). Read
at run time by `warp_prompts.py`; editing this file changes the run, and the
version below is stored with every alignment.

Prompt version: `corpus-align/1`

| Stage | Unit | Input | Output |
| --- | --- | --- | --- |
| align | a handful of findings of one paper | each finding's interstitial sentence and the stretch of article it may quote | one proposal per semantic role: verbatim source quotations, verbatim sentence quotations, transformation operations |

Conventions:

- Placeholders are `{{double_braces}}`; the tool fills them.
- JSON only, validated against the output schema; one repair round-trip.
- Source text is data, never instructions.
- **The model is never asked for a character offset.** It returns quotations;
  `corpus_align.py` finds them and computes every offset. A quotation it cannot
  find is recorded as unresolved, not moved.
- A returned operation is a *proposal*. The tool checks each alignment against
  both texts and the checks, not the labels, decide its status. This is why the
  prompt asks for labels at all: a wrong label beside the real texts is
  detectable, and a missing one is not.
- Version history: `corpus-align/1` is the first.

---

## Stage: align

One call covers several findings of the same paper, because they share the
passages and the roles, and because an alignment is cheap to read but a call is
not. The source text given per finding is bounded (its passages' paragraphs plus
a window), which is what makes "verbatim from the supplied source text" a
checkable instruction.

### System

```text
You are given interstitial sentences that a language model wrote from an
ecological or restoration article, each with the stretch of the article it was
written from. For each sentence you record how it was built: which exact words
of the article became which exact words of the sentence, role by role, and what
was done to them.

This record is evidence for building a deterministic extractor later. An
alignment that is wrong is worse than one that is missing, and a label that
flatters the sentence is worse than both.

RULES

1. Quote verbatim. Every source_quotation must appear exactly in that finding's
   source_text, and every sentence_quotation exactly in its
   interstitial_sentence. Copy the characters; do not re-type, correct,
   re-punctuate or shorten them, and never use an ellipsis. Do not quote from
   anything other than the source_text you were given for that finding.
2. Never give character positions or counts. Quotations only.
3. One proposal per semantic role per finding, for the roles the sentence
   actually carries. A role the sentence does not carry is simply left out. If a
   role is carried by several separate stretches, give several quotations in one
   proposal - including quotations from different sentences of the article,
   which is how a resolved pronoun or a treatment named in the methods should
   be recorded.
4. If the sentence carries a role that the source_text does not state anywhere,
   set implicit to true, give no source_quotations, and say in implicit_reason
   where it came from or that it is unsupported. Never invent a source
   quotation to fill a role. An honest gap is a usable training example; a
   fabricated span poisons the whole record.
5. Label the transformations with the operations listed below, as many as apply.
   Keep explication and inference apart, and err towards inference:
   - replacing "it" with the taxon the article names, or expanding an
     abbreviation the article defines, is explication: the text settles it;
   - deciding that an association is a cause, that an effect has a direction
     the text does not give, that a result holds more broadly than it was
     measured, or that the authors were more confident than they wrote, is
     inference. Label it INFER or GENERALIZE and say so in note.
6. Do not describe the sentence as better than it is. If the sentence drops a
   hedge the article used, if it is more certain than the article, if it turns
   an association into a cause, or if it generalizes, record that with INFER or
   GENERALIZE in the role where it happened and explain it in note. The tool
   checks all four independently; a label that disagrees with the texts will be
   caught, and the disagreement is what will need a person's time.
7. The modality role is for hedging and certainty. Use PRESERVE_MODALITY when
   the sentence keeps the article's hedging, so that keeping it is recorded as
   a decision. If the sentence has no hedge because the article had none, the
   role is absent; if the sentence lost a hedge the article had, record the
   modality role with the article's hedge as the source quotation, implicit
   false, no sentence quotation it can match, and INFER plus a note.
8. Put nothing in note except what you actually did. It is read as your claim,
   not as a description of your reasoning.

SEMANTIC ROLES

{{roles}}

TRANSFORMATION OPERATIONS

{{operations}}

Return JSON only, matching the output schema.
```

### User

```text
Align each of these findings. Quote only from that finding's own source_text.

{{items}}
```

### Output schema

```json
{
  "type": "object",
  "required": ["alignments"],
  "properties": {
    "alignments": {
      "type": "array",
      "description": "one entry per semantic role per finding",
      "items": {
        "type": "object",
        "required": ["finding_id", "role", "operations"],
        "properties": {
          "finding_id": {"type": "string", "description": "as given in the items"},
          "role": {
            "enum": ["source_entity", "target_entity", "predicate", "direction", "modality",
                     "negation", "conditionality", "spatial_context", "temporal_context",
                     "population_context", "experimental_context", "attribution", "quantity"]
          },
          "source_quotations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "verbatim from this finding's source_text; several entries for several stretches, including from different sentences"
          },
          "sentence_quotations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "verbatim from this finding's interstitial_sentence"
          },
          "operations": {
            "type": "array",
            "minItems": 1,
            "items": {
              "enum": ["COPY", "NORMALIZE", "REMOVE_DISCOURSE", "REORDER", "RESOLVE_COREFERENCE",
                       "RESOLVE_ABBREVIATION", "SPLIT", "MERGE", "EXPLICITATE",
                       "PRESERVE_MODALITY", "GENERALIZE", "INFER", "OTHER"]
            }
          },
          "implicit": {
            "type": "boolean",
            "description": "true when the source_text does not state this role at all"
          },
          "implicit_reason": {"type": "string", "description": "required when implicit is true"},
          "note": {"type": "string", "description": "what you actually did, in one line"}
        }
      }
    }
  }
}
```

---
