# Hard cases: decision guide

Use this quick reference whenever a paper is ambiguous about node granularity,
controls, correlations inside experiments, time/site variation, or null results.
It applies to both manual WARP annotation and verifying interstitial sentences.

## 1. Split variables with distinct or opposing effects

- **Never lump variables that behave differently.** If a paper tests $\text{NH}_4^+$,
  $\text{NO}_3^-$, $\text{K}$, pH, and electrical conductivity separately and they
  show opposing responses, make separate neutral variable nodes (never one generic
  "soil nutrients" node).
- **Separate measured traits when analyzed separately** (shoot biomass, root
  biomass, leaf length, percent cover).
- **Use composite variables for multi-species mixes and assemblages** instead of
  creating dozens of repetitive species-by-treatment edges.
- **Keep nodes neutral:** encode direction in the predicate (`increases`,
  `decreases`, `inhibits`), not in the node name.

## 2. What gets a causal statement (and what does not)

- **Include:** tested hypotheses, treatment vs. comparator contrasts, reported
  statistical relationships (including non-significant and null results), and
  explicitly stated mechanisms.
- **Do not turn controls into subject nodes.** Untreated controls, no-amendment
  plots, and undisturbed reference sites belong in **comparator**, never as a
  causal subject.
- **Do not turn descriptive species inventories into dangling nodes.** Species
  presence/absence tables with no tested contrast belong in supporting study
  results, not as isolated nodes.
- **Do not create nodes for uniform preconditions** applied identically to every
  plot (including the control), because they explain no between-arm difference.

## 3. Contrasts vs. correlations inside an experiment

A randomized field experiment often contains both experimental treatment tests
and observational covariate regressions:

| Finding | Predicate | Causal language | Evidence type | Causal direction |
|---|---|---|---|---|
| Randomized treatment vs. comparator | `increases` / `decreases` / `contributes_to` | `direct_causal` or `uncertain_causal` | `randomized_experiment` | `asserted` (`experimental`) |
| Regression against an unmanipulated covariate (ambient pH, EC, soil K, water) | `correlated_with` (or `associated_with`) | `associational` | `observational_cross_sectional` (or `observational_longitudinal` if lagged) | `uncertain` or `not_addressed` (never `experimental`) |

Always check the Discussion for **reverse causality** (e.g., plant growth
depleting soil $\text{NO}_3^-$ rather than $\text{NO}_3^-$ reducing growth), and
trust **Results tables and figures** over an Abstract summary if they disagree.

## 4. Dose vs. time vs. site vs. moderation

Never put ontology quality terms (such as PATO *mass*, *duration*, *time*, or
*age*) into **moderation**. Route each factor to its own WARP field:

| Factor | Where it belongs |
|---|---|
| Multiple levels of the subject treatment (e.g., `0.5 kg/m²` vs. `1 kg/m²`) | `dose` / `dose_level`, comparator `comparator_dose`, and `effect_strength.dose_response` |
| Time since treatment, restoration age, fading effect, or season | `temporal_extent` (`time_since_intervention_months`, `observation_seasons`) + `stability: explicitly_denied` if an effect disappears |
| Different directions across sites (e.g., increase at Site 1, decrease at Site 3) | Separate `assertional` statements with `place`/`context`, or one `contingent` statement |
| True third-variable interaction (treatment A × treatment B, or treatment × soil type) | `moderation` referencing an **existing node** in the annotation |

## 5. Null findings vs. non-significant tests

- **Tested, not significant ($p > 0.05$):** keep the relationship tested and set
  `effect_strength.significance: not_significant` with the `p_value`.
- **Explicitly asserted null ("no effect" / "little response"):** set
  `negated: true` and `causal_language: no_relationship`, record
  `significance: not_significant`, and leave `qualitative_descriptor` empty
  (never mark a null result as `weak` or `strong`).

## 6. Keep optional philosophical qualifiers empty unless stated

Leave `stability`, `reversibility`, `temporal_ordering`, and
`philosophical_accounts` blank unless the paper explicitly discusses them. Read
WARP's plain-language readback sentence before marking a statement complete or
accepting an interstitial annotation.
