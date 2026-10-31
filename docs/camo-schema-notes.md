# CAMO schema notes

Loom doesn't edit the CAMO schema: `causalmosaic/causalmosaic.yaml` is the
source of truth, and `config/schema/camo-*.yaml` are unedited copies. This
page collects what Loom work has turned up for the schema maintainers:
apparent bugs and gaps, proposed changes, and (historically) temporary
Loom-side patches.

## 2026-10-30: found while upgrading Loom to CAMO 0.8.0

Status: for the causalmosaic maintainers to decide. Nothing here was changed
in the schema.

1. **`GraphProvenance` has no slot for the span text layer.** A
   `TextSpan`'s `start_char`/`end_char` only mean something relative to a
   particular text (Loom's pdfplumber `canonical_text`, or the plain text of
   its markdown rendering). To make offsets reproducible, an export needs to
   say which text, and its SHA-256. Loom currently writes this into
   `GraphProvenance.source_corpus` ("loom text layer canonical_text
   sha256:…"), which stretches that slot's meaning. Suggest a dedicated slot,
   e.g. `text_layer` + `text_layer_sha256` on `GraphProvenance`, or per
   document on `SourceDocument`.
2. **`CausalGraph` has both `source_documents` (multivalued) and a singular
   `source_document`.** `CausalEdge.source_document` is documented as "a
   reference to an entry in `CausalGraph.source_documents`", so the singular
   graph-level slot looks like a leftover. Loom emits only
   `source_documents`. Suggest deprecating the singular slot.
3. **`CausalEdge.annotator` is an unconstrained `string`, while
   `CausalNode.annotator` is a `uriorcurie` with the `orcid:`/`camo_agent:`
   pattern.** Loom writes the same identifier to both, but only the node's
   is validated. Suggest giving the edge slot the same range and pattern.
4. **`taxonomic_scope` (removed in 0.7.7) left no machine-readable pointer
   to `applied_to`.** A rename can be carried by `aliases`, but a merge
   can't, so Loom keeps this one rule in `config/loom_ui.yaml`
   (`migration.slot_merges`). If CAMO wants downstream tools to migrate
   without local rules, consider LinkML's `deprecated` +
   `deprecated_element_has_exact_replacement` / `..._possible_replacement`
   on removed slots, rather than deleting them outright.
5. **`negated` ⇔ `causal_language: no_relationship` is not enforced by the
   generated JSON Schema** (the schema says so itself). Loom's migration
   applies the mechanical direction and reports the other. It would help if
   CAMO's CI shipped a small reference checker for `equals_expression`
   invariants, so every tool enforces the same rule.
6. **CAMO 0.7.4's `GraphProvenance` has no `exporter_version`,
   `export_sha256` or `exported_at`.** Graphs still pinned to 0.7.4 can't carry
   Loom's reproducibility fields in a schema-valid export: closed-world
   output drops them, with a warning. They are back from 0.7.8, so this
   resolves as graphs migrate. Recorded so nobody "fixes" it by emitting
   undeclared keys.
7. **The upstream helper `helpers/migrate_0_7_9_to_0_8_0.py` named in the
   0.8.0 changelog was not in either local causalmosaic checkout** (both were
   at 0.7.7 when this was written). Loom's `migrate_graph --apply` implements
   the 0.8.0 rules from the changelog and the schema itself (aliases,
   `equals_expression`, multivalued `comparator`), not from that script.

## Earlier proposals (from `SCHEMA_CHANGES.md`)
### Tim proposed changes
- [Done] Remove all mention of NCBITaxon because it is server-breakingly huge. Wikidata should be preferred for taxa.
  Implemented in the ontology-routing overhaul: `config/ontologies.yaml` no longer declares ncbitaxon; `entity_term`
  routes to Wikidata live search for `entity_type: taxon` (see architecture-notes.md's "Conditional routing" section).
- Add annotation property loom_note: with values:
    - hidden
    - collapsed



These are review notes only. No CAMO schema file has been changed as part of the excerpt-bin interface work.

### 1. Represent plural evidence explicitly

The current `CausalEdge.evidential_basis` is a single inlined object. A causal claim can be supported by several distinct evidence lines, including both difference-making evidence and production/mechanism evidence.

For a future CAMO release, add an `EvidenceItem` class and a multivalued `evidence_items` slot on `CausalEdge`.

Suggested `EvidenceItem` slots:

- `evidence_id`
- `epistemic_game`
- `study_design`
- `n_observations`
- `statistical_test`
- `p_value`
- `effect_size`
- `effect_unit`
- `confidence_interval_low`
- `confidence_interval_high`
- `mechanism_description`
- `source_spans`
- `evidence_notes`

Suggested `EpistemicGameEnum` values:

- `difference_maker`
- `production_or_mechanism`
- `not_addressed`

Because `evidence_items` would be multivalued, an edge can carry both kinds without a lossy `both` enum value. Keep `philosophical_account` separate: an epistemic game classifies the evidence-seeking activity, not the philosophical theory of causation.

Migration option: retain `evidential_basis` for one compatibility release, migrate it to a one-item `evidence_items` list, then deprecate it.

### 2. Allow source spans on nodes

Loom now lets annotators ground nodes in one or more excerpts, but the current CAMO `CausalNode` class does not declare `source_spans`. Add the existing multivalued, inlined `source_spans` slot to `CausalNode` so node grounding survives schema-valid export.

No change is needed to the stable character-offset model.

### 3. Consider an optional causal-purpose classification

If EcoWeaver needs to capture the purpose pursued by the paper or passage, add an optional, multivalued `causal_purpose` slot with:

- `causal_inference`
- `causal_explanation`
- `prediction`
- `control`

This should record the authors' stated purpose, not the annotator's or a downstream user's intended use. Those uses are contextual and should not become intrinsic properties of a universal causal edge.

### 4. Separate association evidence from causal assertions

An observational association should not automatically become a weak causal edge. `EvidenceItem` would provide a place to retain difference-making or correlational evidence and link it to a candidate or explicit causal claim without asserting that the association is itself causal.

If CAMO needs this distinction explicitly, consider an `evidence_relation` enum such as `supports`, `challenges`, and `contextualizes` on `EvidenceItem`.

### 5. Clarify confidence semantics

`certainty_grade` currently sits beside `philosophical_account`, but its meaning is ambiguous. Decide whether it represents:

- annotator confidence in the philosophical-account classification, or
- the authors' expressed certainty in the causal claim.

The first could be renamed `account_classification_confidence`. The second overlaps with `claim_strength` and should be defined carefully rather than inferred from the current placement.

### 6. Add semantic descriptions to slots and enum values

Add concise `title` and `description` metadata to CAMO slots and permissible values, especially `predicate`, `claim_strength`, `philosophical_account`, and the evidence fields. Semantic definitions belong in the schema; workflow prompts, examples, ordering, and progressive-disclosure rules should remain in `config/loom_ui.yaml`.

### Suggested versioning

These changes are suitable for a CAMO `0.6.0` proposal because they alter class structure and cardinality. The Loom migration assistant should report:

- conversion of `evidential_basis` to `evidence_items[0]`;
- preservation of existing edge `source_spans`;
- newly exportable node `source_spans`; and
- unresolved confidence semantics requiring human review.

## Loom-side schema patch log (from `SCHEMA-CHANGELOG.md`)
Schema changes recorded here are temporary Loom-side patches that need to be
migrated into the canonical Causal Mosaic schema repository. Loom keeps local
copies under `config/schema/` for development and UI testing, but the schema
repository remains the source of truth.

### 2026-06-30 - CAMO 0.4.2 ontology routing annotations

Status: pending upstream migration

Local Loom file patched:

- `config/schema/camo-0.4.2.yaml`

Canonical schema change to apply:

- Class: `CausalNode`
- Slot: `entity_term`
- Add annotation `loom_ontologies: "NCBITaxon, CHEBI, ENVO, GO, PATO"`.
- Slot: `variable_attribute`
- Add annotation `loom_ontologies: "PATO, GO"`.
- Class: `CausalEdge`
- Slot: `conditioned_by`
- Add annotation `loom_ontologies: "ENVO, PATO, GO"`.

Reason:

- Loom now derives ontology autocomplete routing from LinkML slot annotations
  before falling back to `config/loom_ui.yaml`.
- The affected slots already have `range: uriorcurie` and schema descriptions
  that identify preferred ontology families, but that routing was only encoded
  in Loom's UI sidecar.

Expected Loom behavior after migration:

- `uriorcurie` fields render with ontology autocomplete.
- Slots with `loom_ontologies` query those ontology prefixes first.
- Older schemas without this annotation continue to use Loom's sidecar routing
  as a compatibility fallback.

### 2026-06-30 - CAMO 0.4.2 SourceDocument ecosystem enum

Status: pending upstream migration

Local Loom file patched:

- `config/schema/camo-0.4.2.yaml`

Canonical schema change to apply:

- Class: `SourceDocument`
- Slot: `study_ecosystem`
- Change `range` from `string` to `EcosystemFunctionalGroupEnum`.
- Update the slot description so it instructs annotators to submit the enum
  value, for example `temperate_woodlands`, while the UI can display labels such
  as `T4.4 Temperate woodlands`.

Reason:

- `EcosystemFunctionalGroupEnum` already exists in CAMO 0.4.2 with IUCN GET
  display labels.
- `CausalEdge.ecosystem_context` already uses this enum.
- `SourceDocument.study_ecosystem` was still typed as `string`, so Loom's
  schema-driven form engine correctly rendered it as a plain text input instead
  of the large enum autocomplete.

Expected Loom behavior after migration:

- `SourceDocument.study_ecosystem` renders with the `enum_autocomplete` widget.
- The visible field filters labels such as `T4.5 Temperate subhumid grasslands`.
- The submitted hidden value is the enum key, for example
  `temperate_subhumid_grasslands`.
- A display label posted without the hidden enum value is rejected by schema
  validation.

Loom follow-up after upstream schema update:

- Refresh Loom's local copy of `config/schema/camo-0.4.2.yaml` from the schema
  repository.
- Reload or reactivate the patched 0.4.2 schema in any development/project
  database; existing `SchemaVersion` rows do not automatically change when the
  YAML file changes on disk.

Temporary Loom test-server reload:

```bash
python manage.py load_schema config/schema/camo-0.4.2.yaml --schema-version 0.4.2 --activate --replace-version
```

For Docker Compose:

```bash
docker compose exec web python manage.py load_schema config/schema/camo-0.4.2.yaml --schema-version 0.4.2 --activate --replace-version
```

`--replace-version` updates existing `SchemaVersion(version="0.4.2")` rows in
place so existing projects and graphs keep their foreign-key pins but receive
the patched YAML content. Without this, `load_schema --activate` creates a new
row that existing graphs may never use.
