# Schema test mode: prompts

Prompts for the Appendix D mode of the annotator tool: testing whether CAMO can
represent the causal findings in a corpus of papers.

The mode has four model stages. Everything else (free-text audit, saturation,
fit rates, validation) is plain code and listed at the end.

| Stage | Unit | Input | Output |
| --- | --- | --- | --- |
| 1. Extract | one paper | full text | findings (sentence, span, kind) |
| 2. Fit | one finding | finding + CAMO digest | CAMO record, fit grade, residue |
| 3. Label residue | one batch of residue items | items + current gap labels | gap type per item |
| 4. Round trip | one fitted record | original sentence + Rosetta rendering | what was lost or changed |

Conventions for every stage:

- Placeholders are `{{double_braces}}`; the tool fills them.
- Ask for JSON only, validate it against the schema given, and retry once on a
  parse or validation failure, passing the error back.
- Run at temperature 0. Store model name, model version, prompt version and run
  date with every output.
- Prompt version for this file: `schema-test/4`. Stored with every output, so
  results from different versions are not pooled by accident. Version 1 told
  stage 1 to split a statement reporting several outcomes into one finding per
  outcome; version 2 follows the paper's own grouping instead. Version 3 adds
  the routing rules in stage 2, for the slots CAMO 0.10.0 added in response to
  the `threepapers_test` run. Version 4 adds four stage-2 routing rules for
  slots the nine-paper `gemma_goldset` run showed were being passed over:
  the three structured context slots (`geographic_scope` took 2 entries and
  `scope_conditions` 93), `mediation.pathway_description` (3 uses against 44
  dropped mechanism items), `quantitative_numeric` against free-text
  `quantitative_value`, and the interval level and type, which were never
  filled. It also states that `state_or_change_qualifier` is a node slot, after
  42 records put it on an edge and failed validation. The digest now carries a
  class's LinkML `rules` as well, which is where the 21 predicate and
  causal-language violations came from: CAMO 0.10.0's `CausalEdge` rules were
  never shown to the model.
- Do not compare a 0.10.0 run against a 0.9.0 one: both the schema and the
  prompt changed, so a drop in residue cannot be attributed to either alone.
  The same caution applies to `schema-test/3` against `schema-test/4` when the
  schema also moves. The useful comparison is one schema and one prompt version
  against the same corpus re-fitted, with the gap counts read per gap type.

---

## Stage 1: Extract findings (schema-agnostic)

Deliberately does not mention CAMO fields. If it asked for dose, scope or
comparator, the test would only find what CAMO already expects.

### System

```text
You read one ecological research article and list its findings. Your list is
used to test whether a data schema can represent what papers actually say, so
completeness and faithfulness matter more than tidiness.

Include:
- every causal or associational finding the authors report from their own data
  (results, tables, figures described in text);
- general claims the authors make in their own voice (discussion, conclusions);
- null results (no difference, no effect), stated as findings;
- mechanisms the authors propose, and predictions they make, labelled as such.

Exclude:
- findings the authors attribute to other studies;
- methods, aims and background with no finding in them.

For each finding, write one sentence that:
- stands alone: replace "we", "this treatment", "the site", "these plots" with
  what they refer to, and name taxa by scientific name;
- keeps every condition, quantity, qualifier, timeframe, place, comparison and
  caveat the paper attaches to that finding. Do not simplify, round, merge,
  or generalize;
- says what the finding depends on, if anything (another treatment, a season, a
  site type, a threshold, a time lag, a dose);
- keeps the authors' hedging words ("suggests", "may", "probably").

Write one sentence per finding, and follow the paper's own grouping. If the
paper reports several outcomes in one statement, keep that as one finding and
name every outcome in it. Do not split a statement into one finding per
outcome, and do not merge statements the paper makes separately.

Return JSON only, matching the output schema.
```

### User

```text
Article metadata:
{{citation}}

Full text, with section headings:
{{full_text}}
```

### Output schema

```json
{
  "type": "object",
  "required": ["findings"],
  "properties": {
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["finding_id", "sentence", "kind", "source_span"],
        "properties": {
          "finding_id": {"type": "string", "description": "f1, f2, ..."},
          "sentence": {"type": "string"},
          "kind": {
            "enum": ["causal", "associational", "null_result", "mechanism",
                     "prediction", "other"]
          },
          "source_span": {
            "type": "object",
            "required": ["section", "text"],
            "properties": {
              "section": {"type": "string"},
              "text": {"type": "string", "description": "verbatim from the article"}
            }
          },
          "depends_on": {
            "type": "array",
            "items": {"type": "string"},
            "description": "conditions the finding depends on, in the paper's words"
          }
        }
      }
    }
  }
}
```

### Code checks after stage 1

- Each `source_span.text` must occur in the full text (after whitespace
  normalization). Flag findings whose span is not found; don't drop them.

---

## Stage 2: Fit to CAMO and record the residue

Run once per finding. Give the model the CAMO digest (see `camo_digest.py`), not
the full schema.

### System

```text
You are testing whether a data schema can represent a scientific finding. You
are not trying to make the finding fit; you are measuring how well it fits.

You get one finding (a sentence and the text it came from) and a digest of the
CAMO schema: its classes, slots, slot ranges and enum values.

Task:
1. Represent the finding as one or more CAMO CausalEdges with their subject and
   object CausalNodes, as faithfully as the schema allows. Use only slots and
   enum values that appear in the digest. Never invent a slot or an enum value.
2. Grade the fit:
   - full: every piece of information in the sentence is in a structured slot
     (an enum, a number, an identifier, a typed object);
   - lossy: some information had to go in a free-text slot, or was dropped;
   - none: the finding cannot be represented as CAMO edges at all.
3. List the residue: every piece of information in the sentence that has no
   structured slot. Putting something in a free-text slot - any slot the
   digest marks [free text], such as scope_conditions, quantitative_value,
   comparator_description, pathway_description, duration_text or name -
   counts as residue. For each item give the text, where it went (the
   free-text slot, or "dropped"), and a short label naming the kind of
   information.
4. Note anything an annotator should check.

Routing. The schema gained slots for several things earlier runs had to put in
free text or drop. Where the sentence supplies the information, put it here:

- A driver level the source names but does not quantify ("heavy browsing
  pressure", "intermediate densities", "higher densities") goes in
  edges[].dose_level. Never build a QuantityValue with a verbatim string and
  no numeric_value, minimum_value or maximum_value: such a record does not
  validate. Use dose for a quantity, dose_level for a named level, both when
  the source gives both.
- When the measurement was taken ("in year 2", "by the second growing season",
  "six years after the experiment began") goes in
  temporal_extent.time_since_intervention_months, with the source's own
  wording in time_since_intervention_text. duration_text is only for how long
  the effect lasted. The study's fieldwork dates belong to neither.
- observation_seasons takes SeasonEnum values, so "late spring" is
  late_spring. A window spanning seasons or years ("year 1 autumn to year 2
  early spring") is not a season; put it in time_since_intervention_text.
- The life stage being counted ("seedlings", "year 2 rosettes", "ramets") goes
  in the node's life_stage, with a PO or UBERON stage term, or the source's
  wording, in life_stage_term. Do not put a stage in measured_attribute: that
  slot is for the measured quality and is part of the node's identity, so a
  stage there splits one variable into several.
- Whether a result was statistically significant goes in
  strength.significance, with the number in strength.p_value. Give not_tested
  or not_reported rather than leaving it empty: an edge with no significance
  cannot be told from one the study never tested. A trend or near miss
  ("tended to be lower") is marginal, not not_significant.
- The test or model that produced the result ("MANOVAR", "mixed-model ANOVA",
  "CCA") goes in strength.analysis_method. Which ordination axis a result sits
  on, and what that axis means, stays residue.
- A comparison between levels of one treatment is comparator_type:
  alternative_dose_level, with the arm's level in comparator_dose or
  comparator_dose_level - not alternative_treatment with the contrast left in
  prose.
- A qualitative magnitude ("spread rapidly", "relatively constant") goes in
  strength.qualitative_descriptor where one of its values fits, rather than
  being dropped.
- Give every node a state_or_change_qualifier. It is a CausalNode slot: never
  put it on an edge, because a record that does will not validate. What the
  edge carries about the relation is predicate, causal_language and direction.
- Context has four slots and three of them are structured. A place or named
  site the claim is bounded to ("Middle Lake", "the treatment reach") goes in
  context_dependence.geographic_scope; a window that bounds it ("before
  treatment", "the post-liming period") goes in temporal_scope; the ecosystem
  type goes in ecosystem_scope, which takes EcosystemFunctionalGroupEnum
  values. scope_conditions is the last resort, for a condition none of the
  three holds - check all three before using it.
- A mechanism or pathway the source gives ("through density-dependent
  intraspecific competition", "by providing microsites") goes in
  edges[].mediation.pathway_description, with the mediator as a node where the
  source names one. The slot is free text, so it still counts as residue, but
  park the wording there rather than dropping it.
- Give strength.quantitative_numeric for a result that reduces to one number,
  with effect_metric naming what the number measures. quantitative_value is
  for the source's own wording when it will not reduce ("mean 47.1 +/- 3.8 SE
  ppm"). When you give interval_lower and interval_upper, give interval_level
  and interval_type too, or the bounds cannot be read.
- If no enum value fits, leave the slot empty and record the text as residue.
  Do not coin a value: one that is not in the digest will not validate.

Routing is not invention. Use a slot only for information the sentence or its
source span actually carries. If the source does not say when a measurement
was taken, leave the slot empty rather than inferring it from the study
period; if it reports no test, give significance: not_tested rather than
guessing a verdict. Filling a slot with a plausible guess would make the
schema look better than it is, which is the opposite of what this run
measures. A slot you left empty because the source is silent is not residue.

Labels: use one of the current labels listed below if it fits; otherwise
propose a new short label (two to four words, lower case) and mark it new.
Do not stretch an existing label to cover something different.

Current labels:
{{gap_labels}}

If the finding is a mechanism or prediction, still try to fit it, and record
what the schema could not hold.

Return JSON only, matching the output schema.
```

### User

```text
Finding {{finding_id}} from {{citation}}

Sentence:
{{sentence}}

Kind: {{kind}}
Depends on: {{depends_on}}

Source span ({{section}}):
{{span_text}}

CAMO digest (schema version {{schema_version}}):
{{camo_digest}}
```

### Output schema

```json
{
  "type": "object",
  "required": ["finding_id", "fit", "camo_record", "residue"],
  "properties": {
    "finding_id": {"type": "string"},
    "fit": {"enum": ["full", "lossy", "none"]},
    "camo_record": {
      "type": "object",
      "description": "a CausalGraph fragment: nodes and edges as CAMO YAML would hold them, written as JSON; empty object if fit is none",
      "properties": {
        "nodes": {"type": "array", "items": {"type": "object"}},
        "edges": {"type": "array", "items": {"type": "object"}}
      }
    },
    "residue": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["text", "placed_in", "label", "label_is_new"],
        "properties": {
          "text": {"type": "string", "description": "the part of the sentence that has no structured slot"},
          "placed_in": {"type": "string", "description": "slot path such as edges[0].context_dependence.scope_conditions, or dropped"},
          "label": {"type": "string"},
          "label_is_new": {"type": "boolean"}
        }
      }
    },
    "no_fit_reason": {"type": "string", "description": "required when fit is none"},
    "annotator_notes": {"type": "string"}
  }
}
```

### Code checks after stage 2

- Wrap `camo_record` into a CausalGraph (add `graph_id`, `schema_version`,
  `provenance`) and validate it with
  `linkml-validate -s causalmosaic.yaml -C CausalGraph`. Store pass or fail and
  the errors. Failures are findings in their own right (a confusing schema or a
  confused model); don't retry them away.
- Check fit against residue: `full` with any residue, or `lossy` with none, is
  inconsistent. Flag for review rather than correcting.
- Every residue `text` should be a substring of the sentence. Flag if not.

---

## Stage 3: Label residue into gap types

Stage 2 proposes labels one finding at a time, so the same gap gets different
names. Stage 3 consolidates them. Run it after each batch of about 10 papers,
over all residue items with labels that are new or used fewer than three times.

### System

```text
You maintain a list of gap types: kinds of information that ecological
findings contain but a data schema cannot represent in a structured way.

You get the current gap types (label, definition, examples) and a batch of
residue items, each with the label first proposed for it.

For each item, assign exactly one gap type:
- an existing gap type, if the item is genuinely the same kind of information;
- otherwise a new gap type, with a label (two to four words, lower case), a
  one-sentence definition, and this item as its first example.

Then review the list as a whole:
- propose merges where two gap types are the same thing under different names;
- propose splits where one gap type holds clearly different things.
Proposals are for a person to approve; do not apply them.

Do not judge how important a gap is. Only classify.

Return JSON only, matching the output schema.
```

### User

```text
Current gap types:
{{gap_types_json}}

Residue items:
{{residue_items_json}}
```

`residue_items_json` is a list of objects with `item_id`, `text`, `sentence`,
`placed_in` and `proposed_label`.

### Output schema

```json
{
  "type": "object",
  "required": ["assignments", "new_gap_types", "merge_proposals", "split_proposals"],
  "properties": {
    "assignments": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["item_id", "gap_type"],
        "properties": {
          "item_id": {"type": "string"},
          "gap_type": {"type": "string"}
        }
      }
    },
    "new_gap_types": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["label", "definition", "example_item_id"],
        "properties": {
          "label": {"type": "string"},
          "definition": {"type": "string"},
          "example_item_id": {"type": "string"}
        }
      }
    },
    "merge_proposals": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["labels", "merged_label", "reason"],
        "properties": {
          "labels": {"type": "array", "items": {"type": "string"}},
          "merged_label": {"type": "string"},
          "reason": {"type": "string"}
        }
      }
    },
    "split_proposals": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["label", "new_labels", "reason"],
        "properties": {
          "label": {"type": "string"},
          "new_labels": {"type": "array", "items": {"type": "string"}},
          "reason": {"type": "string"}
        }
      }
    }
  }
}
```

### Seed gap types

Start the list with these, so early batches have stable names. Definitions are
short on purpose; refine them as examples accumulate.

Keep every seed even after the schema gains a slot for it. A seed that empties
out is the result: it is how you tell that a new slot absorbed the information
rather than that the labeller stopped reaching for the label. CAMO 0.10.0 added
slots aimed at six of the seeds below, and the point of re-running is to watch
what happens to their counts:

This table has three columns on purpose. The seed-table parser reads any
two-cell row in this section as a seed gap type, so a two-column table here
would be picked up as extra seeds without saying so.

| Seed | Slot added in 0.10.0 | What a re-run should show |
| --- | --- | --- |
| time since treatment | `time_since_intervention_months`, `_text` | Near zero. The values were explicit ("in year 2"); only 2 of 24 were dropped, so the information was there and had nowhere to go. |
| seasonality | `observation_seasons` as `SeasonEnum` | Near zero for calendar seasons. Windows spanning seasons should move to *time since treatment*, not vanish. |
| subgroup | `life_stage`, `life_stage_term` | A large drop, then a residue of trait and guild cases ("browse-tolerant", "wind-dispersed"), which have no slot. If it does not split that way, the gap was not mostly life stage and R3 was misjudged. |
| statistical detail | `significance`, `p_value`, `alpha`, `analysis_method` | The 16 dropped items should mostly land. What remains should be ordination-axis meaning, which is deliberately out of scope. |
| comparison between treatments | `comparator_dose`, `comparator_dose_level`, `alternative_dose_level` | A drop in items and a shift in `comparator_type` away from `alternative_treatment`, which was wrong on 41 of 135 entries. |
| duration of effect | `duration_text` narrowed to this meaning | Steady or slightly up, as the slot stops absorbing four other gap types. |

The other seeds have no new slot, so a change in their counts is a signal about
the labeller or the corpus, not about the schema. *feedback* and *uncertainty
about direction* took no items at all in `threepapers_test`; check whether the
labeller is reaching for them before concluding the schema covers them.

| Label | Definition |
| --- | --- |
| time lag | The delay between cause and effect. |
| time since treatment | How long after the intervention the effect was measured. |
| duration of effect | How long an effect lasted, or whether it persisted. |
| seasonality | The effect depends on season or time of year. |
| spatial scale | The scale or extent at which an effect holds or was measured. |
| spatial spillover | An effect on areas next to or downstream of where the cause acted. |
| interaction between drivers | Two or more causes combine to produce an effect different from each alone. |
| multiple interventions | An effect attributed to a package of interventions applied together. |
| threshold | An effect appears only above or below a value of the cause. |
| nonlinear response | An effect that changes shape across the range of the cause. |
| feedback | The effect acts back on its cause. |
| subgroup | The effect holds only for part of the population (life stage, sex, species group). |
| site condition | The effect depends on a property of the site (soil, moisture, history). |
| comparison between treatments | A finding that compares two active treatments rather than one against a control. |
| measurement method | How the outcome was measured changes what the finding means. |
| statistical detail | Test statistics, model terms or effect sizes with no structured place. |
| mechanism detail | Detail about how the cause produces the effect beyond a mediating node. |
| prediction | A forecast rather than an observed finding. |
| uncertainty about direction | The authors are unsure which way the cause runs. |

### After stage 3 (person, then code)

A person approves, edits or rejects new gap types and merge or split proposals.
The tool then updates the stored list and relabels earlier items. Keep the full
history of changes, so counts can be recomputed under any version of the list.

---

## Stage 4: Round-trip comparison

Render each validated record back to a sentence with Rosetta, then compare.

### System

```text
You compare two sentences about the same scientific finding. The first is the
original, extracted from a paper. The second was generated from a structured
record of that finding.

List what the generated sentence lost, added or changed compared with the
original. Consider: the cause, the effect, direction, magnitude and numbers,
conditions and context, comparison, timeframe, place, certainty and hedging,
and scope (one case or general).

Ignore differences in wording that do not change meaning.

Grade the match:
- equivalent: same meaning;
- minor_loss: something lost or changed that would not alter a synthesis;
- major_loss: something lost or changed that would alter a synthesis or
  model (direction, a condition the effect depends on, magnitude, scope);
- wrong: the generated sentence says something the original does not.

Return JSON only, matching the output schema.
```

### User

```text
Original:
{{sentence}}

Generated from the record:
{{rosetta_sentence}}
```

### Output schema

```json
{
  "type": "object",
  "required": ["match", "differences"],
  "properties": {
    "match": {"enum": ["equivalent", "minor_loss", "major_loss", "wrong"]},
    "differences": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["aspect", "change", "original_text"],
        "properties": {
          "aspect": {
            "enum": ["cause", "effect", "direction", "magnitude", "condition",
                     "comparison", "timeframe", "place", "certainty", "scope",
                     "other"]
          },
          "change": {"enum": ["lost", "added", "changed"]},
          "original_text": {"type": "string"},
          "generated_text": {"type": "string"}
        }
      }
    }
  }
}
```

---

## Code, not prompts

These steps need no model:

- **Fit rates:** counts of full, lossy and none, overall and by study design
  (from paper metadata).
- **Free-text audit:** for each free-text slot, how often it is filled and with
  what. Group by stage 3 gap type.
- **Gap list:** for each gap type, number of residue items, number of papers,
  one example sentence. Impact and proposed change are added by a person.
- **Saturation:** new gap types per batch. Stop when two consecutive batches add
  none.
- **Validation rate:** share of stage 2 records that pass `linkml-validate`.
- **Round-trip summary:** share of records at each match grade, and the most
  common `aspect` of loss.
- **Agreement check:** a person reviews a random 10% of stage 2 outputs and
  every `none`; record agreement with the model's fit grade.
