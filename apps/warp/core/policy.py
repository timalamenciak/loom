"""WARP's frame, as Loom relies on it.

Loom may name the frame (the classes and slots every predicate group shares)
and nothing group-specific: groups, their statement classes and their
supporting records are read from the snapshot. Each name below is asserted to
exist in every installed snapshot (tests/warp/test_derived_facts.py), so a
WARP release that renames one fails loudly rather than silently.
"""

from __future__ import annotations

# Filled by application code from facts it holds, never by an annotator or a model.
TOOL_FILLED = frozenset(
    {
        "id",
        "type",
        "contributions",
        "recordMetadata",
        "reportedIn",
        "dateAuthored",
        "original_text",
        "source_spans",
        "camo_edge_id",
        "profile_version",
    }
)
# Assessment-level judgements on an EcoStatement. A source statement carries them
# only where its class requires them (a group whose statements are verdicts).
JUDGEMENT_SLOTS = ("direction", "strength", "score")
VERDICT_SLOT = "direction"
# StatementSet collections whose records come from grounding or the source
# document rather than from the annotation of a statement.
NODE_CLASS = "CausalNode"
NODE_DEFINITION_CLASS = "NodeDefinition"
# NodeDefinition slots a form posts as such; the rest are refinements.
NODE_DEFINITION_OWN = ("node", "template", "fillers")
DOCUMENT_CLASS = "EcoDocument"
AGENT_CLASS = "EcoAgent"
STUDY_CLASS = "EcoStudy"
FRAME_SUPPLIED = frozenset({NODE_CLASS, NODE_DEFINITION_CLASS, DOCUMENT_CLASS})
# Referenced records: kept in an assembled set only while something refers to them.
KEPT_IF_REFERENCED = frozenset({NODE_CLASS, AGENT_CLASS, DOCUMENT_CLASS})
# The records a statement's links can point at.
STATEMENT_CLASS = "EcoStatement"
PROPOSITION_CLASS = "EcoProposition"
# The derivation that turns statements into propositions; it runs last, after
# any script that adds statements' supporting records.
PROPOSITION_DERIVATION = "derive_propositions"
STUDY_DERIVATION = "derive_studies"
# Terms a fit may ground outside any node template: a named region on a
# statement and a unit of measure. Both are frame slots that declare their
# allowed prefixes in WARP; the grounding prompt offers exactly these targets.
SLOT_TARGETS = {
    "place": (STATEMENT_CLASS, "place"),
    "unit": ("QuantityRange", "unit"),
}
