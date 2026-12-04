## High
- The manual annotation forms should save as the annotator types (the interstitial page already does), and show when the entry was last saved.

## Medium
- Implement lookup of province and country based on StudyCoordinates
- Implement GeoNames lookup for nearest named location based on StudyCoordinates
- Implement auto-calculation for study_duration_month if possible.
- Write the annotator's ORCID (`User.orcid`) into exports: today the annotator's
  `EcoAgent` (`apps/annotation/fragments.annotator`, `warp_fragment.person_agent`)
  carries only their name. Needs the WARP slot an agent's ORCID belongs in.
- Replace the typed ELMO lookup in node-template term fields whose target is
  ELMO (management interventions) with an "Insert ELMO term" button that opens
  a class-tree browser (navigate the hierarchy, click "insert" on the class
  that fits). Removes a class of autocomplete fragility (debounce timing,
  dropdown click races) in favour of an explicit, visible pick. Also: flag a
  node whose terms are `TODO:` placeholders for reviewer attention on the
  review page, rather than letting it pass unnoticed.

## Non-urgent
 - Remove credit for icon from every single page (it should just appear once)
