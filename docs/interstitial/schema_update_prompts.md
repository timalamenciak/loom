# Prompts for updating CAMO with the nine-paper recommendations

Five prompts, in dependency order, for a session working in
`C:\Users\Tim Alamenciak\Documents\RacoonLab\repos\causalmosaic`.

Each one is self-contained: it carries its own evidence and its own acceptance
criteria, because the other session will not have this analysis in context.
Run them one at a time and check the result before moving on - prompts 3 and 4
depend on earlier ones landing.

Prompts 1 to 3 are schema changes. Prompt 4 is the housekeeping `AGENTS.md`
requires. Prompt 5 is a review pass.

What is **not** here: the digest and stage-2 prompt fixes, which are already
done in the schema-test tool (prompt version `schema-test/4`), and the gap-label
splits, which are a `gaps` review action in that tool rather than a schema
change.

---

## 1. Widen the unit range on `QuantityValue`

```text
In this repo (the CAMO LinkML schema), QuantityValue.unit has the pattern
'^(unit|UO):\S+$'. A nine-paper schema test against CAMO 0.10.0 produced 19
records that fail validation on it: 14 on 'ramets/m2', 2 on 'deer/km2', and 3
more where the whole QuantityValue failed because the unit could not be set.
That is the second-largest validation failure in the run, and the quantity it
loses is exactly what a dynamic model or an evidence-gap-map cell needs.

The cause is that ecological density units frequently have no UO term, so an
annotator who read the unit correctly has nowhere to put it.

Please fix this. Two options - pick one and say why:
  (a) add a sibling `unit_text` slot for the source's own unit wording, used
      only when no CURIE exists;
  (b) widen the pattern to admit a literal unit string.

I lean to (a), because it keeps `unit` unambiguously an identifier and makes
the fallback visible in the data rather than hidden in a loosened regex, but
make the call yourself and explain it.

Constraints:
- Adding an optional slot or relaxing a pattern is non-breaking, so do NOT bump
  the schema version. Log it under "Unreleased" in BOTH the `## CHANGELOG`
  header inside causalmosaic.yaml and in CHANGELOG.md.
- Every slot needs a description and an explicit range.
- Keep descriptions encodable in cp1252 - no arrows or typographic dashes.
- Run all three checks with linkml==1.11.1 and hand back a green state:
      linkml validate causalmosaic.yaml
      linkml lint causalmosaic.yaml
      python ci.py causalmosaic.yaml
  Baseline before your change is: validate clean, lint clean, ci.py 14 passed
  1 skipped (the skip is C1b, renderers.yaml not present - it is pre-existing
  and should stay skipped, not be "fixed").
```

---

## 2. Add a `composite_variable` entity type

```text
In this repo (the CAMO LinkML schema), EntityTypeEnum has four values:
environmental_variable, environmental_process, management_intervention, taxon.

The two-path model documented under EntityTypeEnum.taxon says that a
multi-taxon aggregate or ecological guild should use
"entity_type: environmental_variable with applied_to listing the relevant
NCBITaxon IDs or free-text guild names". So the schema describes a composite
variable in prose and then tells the annotator to label it with the same value
used for single variables like soil pH. Nothing in the data distinguishes an
assemblage from a scalar.

A nine-paper schema test found assemblage-level claims in 8 of the 9 papers,
and the `taxon list` gap type rose to third by volume (267 words, 50 items,
6 papers).

Please add a `composite_variable` value to EntityTypeEnum for a measurable
aspect of ecosystem state whose entity is an aggregate of several members -
an assemblage, a community, or an ecological guild. Examples from the corpus:
the cladoceran assemblage, the boreal predator assemblage, native forbs,
browse-tolerant field-layer plants. BFO:0000019 (quality) is the right
`meaning`; it is still a state variable, just an aggregated one.

Then repoint path (2) of the two-path model under EntityTypeEnum.taxon from
environmental_variable to composite_variable. That is a one-line change to a
description, and it is the only line in the schema this prompt removes.

Constraints:
- Adding an enum value is non-breaking. Do NOT bump the version. Log under
  "Unreleased" in both CHANGELOG locations.
- Flag one consequence in your reply rather than acting on it: any existing
  annotation that labelled an assemblage `environmental_variable` now disagrees
  with the documentation. Nothing becomes invalid, but the corpus ends up with
  two conventions for one thing. Say whether you would re-type existing data
  and what that would take.
- Run the three checks with linkml==1.11.1 (validate, lint, ci.py) and hand
  back a green state. Note that two permissible values sharing a `meaning`
  (environmental_variable and composite_variable both BFO:0000019) passed all
  three when this was drafted, but verify rather than assume.
```

---

## 3. Add assemblage composition

```text
In this repo (the CAMO LinkML schema), a CausalNode carries one entity_term, so
an observed assemblage of several taxa with a share each has nowhere to go. A
nine-paper schema test found this is the one category where no existing slot
holds the content:

- 28 of 366 findings, in 8 of 9 papers, state the composition of an assemblage,
  across four systems: lake zooplankton, prairie plants, forest understory and
  boreal mammals.
- 4 of the 7 findings CAMO could not represent at all (fit grade `none`), in 4
  different papers, are composition statements - the largest such group.
- Today the members are concatenated into a node label, e.g.
  'Alona affinis/quadrangularis, Alona rustica, Eurycercus spp., Sida
  crystallina, and Polyphemus pediculus' in CausalNode.name, or dropped.
- 16 of the 28 rank members without giving any number ("dominated by Elymus
  trachycaulus"; "detected most frequently, followed by coyotes and lynx"), so
  a design carrying only numeric shares would miss the majority.

A validated draft already exists. Apply it from:
  C:\Users\Tim Alamenciak\Documents\Work\11.00_EcoWeaver\11.01_CausalMosaic\interstitial_sentences_tool\gemma_goldset\composition_draft\composition.patch

It adds, in 156 lines with nothing removed:
- CompositionBasisEnum - what a member share measures: relative_abundance,
  cover, biomass, density, detection_frequency, frequency_of_occurrence, other.
- DominanceEnum - ordinal standing when the source gives no number: dominant,
  codominant, subdominant, minor, rare.
- CompositionMember, is_a AppliedToEntity, adding `share` (QuantityValue),
  `dominance` and `rank`, with an any_of requiring at least one of the three.
- CompositionAnnotation, with a required `basis`, a required `members` list,
  an optional `total_share` and a `verbatim`.
- CausalNode.composition, and a rule restricting it to composite_variable
  nodes (so this prompt depends on composite_variable existing first).

Read the patch before applying it, apply it, then verify. Do not take my word
for any of it.

Verification, all with linkml==1.11.1:
- linkml validate / linkml lint / python ci.py causalmosaic.yaml, all green
  (ci.py: 14 passed, 1 skipped; the C1b skip is pre-existing).
- Validate the five real findings in composition_cases.yaml from the same
  folder:  linkml-validate -s causalmosaic.yaml composition_cases.yaml
- Confirm both negative cases still fail, because an untested constraint is
  not known to work:
    * a CompositionMember with no share, no dominance and no rank must be
      rejected by the any_of;
    * a composition on an entity_type: taxon node must be rejected by the rule
      with "'composite_variable' was expected".

Constraints:
- Purely additive, so do NOT bump the version. Log under "Unreleased" in both
  CHANGELOG locations.
- Three new names enter the published API: CompositionAnnotation,
  CompositionMember, CausalNode.composition. Note them for loom.
- Descriptions must stay cp1252-encodable.

One scope decision is already settled and should NOT be revisited: CausalGraph
.edges stays required. A composition-only finding is therefore not a record,
by design, and the four `none` fits above stay outside the graph. This draft
only lets composition ride along on a node that already participates in an
edge, which covers the other 24 findings.
```

---

## 4. Changelog, docs and the loom note

```text
I have just landed three changes in this repo: a unit-range fix on
QuantityValue, a composite_variable value on EntityTypeEnum, and assemblage
composition (CompositionAnnotation, CompositionMember, CompositionBasisEnum,
DominanceEnum, CausalNode.composition, plus a rule on CausalNode).

AGENTS.md requires that docs/, README.md and CHANGELOG.md be kept in step with
the schema, and that changes be recorded in both the `## CHANGELOG` header
inside causalmosaic.yaml and in CHANGELOG.md. Please finish that.

Specifically:
- Check the "Unreleased" entries are present and accurate in both places, and
  consolidate them into one coherent set rather than three separate notes.
- Update the docs/ pages that describe CausalNode, EntityTypeEnum and the
  annotation classes, so the two-path model and the new composition slot read
  correctly. Do not hand-edit any generated artifact - regenerate if needed.
- Write a short migration note for loom naming the four new public names
  (CompositionAnnotation, CompositionMember, CausalNode.composition,
  EntityTypeEnum.composite_variable), and stating that nothing was renamed or
  removed so no data migration is required.
- Do NOT bump the schema version: all three changes are additive, and the only
  removed line was one sentence of documentation.

Then re-run the three checks with linkml==1.11.1 and confirm green.
```

---

## 5. Review pass

```text
Review the composition and composite_variable changes in this repo against
CAMO's own conventions, as a skeptical reviewer rather than an implementer.
I want the problems, not a confirmation.

Check in particular:
- Does CompositionAnnotation overlap CausalNode.components? components records
  what a management intervention applied (a seed mix and its rates);
  composition records what was observed. If the boundary is not clear from the
  descriptions alone, say so and sharpen them.
- Is `is_a: AppliedToEntity` right for CompositionMember, or does inheriting
  the intervention-target role confuse the scope role?
- Does the rule on CausalNode name the current slot rather than an alias, and
  test an enum rather than a boolean? AGENTS.md warns that LinkML rules
  misfire on booleans and that a rule citing an alias requires a property that
  cannot exist.
- Is `basis` genuinely required? A share without its basis is not comparable
  across studies, which was the reasoning, but check it does not block a
  legitimate record.
- Are there enum values the corpus will need that are missing? The basis enum
  was drafted from nine papers; biomass and detection_frequency came from real
  findings, but frequency_of_occurrence was anticipated rather than observed.

Three things are known gaps in this design and do not need rediscovering -
confirm they are at least documented:
- a group-to-group ratio ("forb-to-grass species ratios 3.5:1 vs 5.4:1") has
  no home; it appeared in 2 findings across 2 papers, below the bar for action;
- nested groups ("dominated by exotic ruderals including A, B, C, as well as
  early-seral natives D, E") flatten to a single member list;
- members are not always taxa - one real case is a fraction of particulate
  organic matter by biomass - and the descriptions lean taxon-centric.
```

---

## Not in this series, and why

- **Digest and stage-2 prompt fixes.** Already applied in the schema-test tool.
  The digest now emits each class's LinkML `rules`, which were previously
  omitted entirely - the cause of 21 records violating CAMO 0.10.0's
  `CausalEdge` invariants, which the model had never been shown. Stage 2 now
  routes to `geographic_scope` / `temporal_scope` / `ecosystem_scope`, to
  `mediation.pathway_description`, and to the interval level and type, and
  states that `state_or_change_qualifier` is a node slot. Prompt version is
  `schema-test/4`.
- **Splitting `statistical detail` and `taxon list`.** Both are over-broad gap
  labels, not schema gaps. `statistical detail` mixes real statistics with
  figure pointers and ordination prose; `taxon list` is 56% genuine lists and
  44% single entities. These are decisions for the `gaps` review workflow.
- **The four gap types the labelling stage proposed.** All rejected: `direction
  of effect` duplicates `StateOrChangeQualifierEnum`, `predicate` and
  `DirectionAnnotation`; `relative magnitude` is a treatment comparison;
  `qualitative value` is an author value judgement; `population dynamics` had
  its one item successfully placed in `edge.predicate` already.
- **Whether the test should extract non-causal claims.** Two of the seven
  `none` fits are methodological judgements ("species richness may not serve as
  meaningful endpoints at the scale of this study") and one is an inventory
  count. `none` is the correct verdict for all three, so this is a question
  about the test's scope, not CAMO's coverage.

## Caveats to carry across

- Everything above rests on one model, `gemma4:31b`. A second arm on
  DeepSeek-V4-Flash reached 507 findings before its endpoint failed, and is not
  pooled, because fits from two models must not be mixed. Where the two
  overlapped, DeepSeek extracted 39% more findings from identical article text.
- `study_design` is empty for all nine papers, so the **Frequent** criterion's
  "across at least two study designs or ecosystems" could not be evaluated for
  any candidate. Composition is the exception only because its four ecosystems
  are evident from the findings themselves.
- No reviewer has graded the fits. `agreement.csv` holds the sample with
  `reviewer_fit` unfilled.
