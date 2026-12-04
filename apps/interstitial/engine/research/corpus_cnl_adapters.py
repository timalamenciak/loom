"""Adapters from a controlled sentence's record into downstream schemas.

`corpus_cnl.py` knows nothing about WARP or any other knowledge graph,
which is the point: the controlled language is meant to outlive a schema
version. This module is the one place where a `corpus_cnl.Statement` meets a
schema, behind one small interface:

    adapter.provenance()            what it is and what it targets
    adapter.convert(statement)      the records, and everything it could not carry

What every conversion reports, because a conversion that only reports success
is not usable evidence:

| field | meaning |
|---|---|
| `status` | `complete`, `incomplete` (the schema requires something the controlled language does not carry) or `unavailable` |
| `records` | the schema's own objects, ready to validate |
| `missing` | slots the target schema requires that nothing here can supply, each with why |
| `unmapped` | parts of the statement the target schema has no slot for, kept verbatim |
| `lossy` | whether a distinction the controlled language draws is not representable |
| `notes` | what was decided and on what grounds, in the schema's words |

The schema was read before anything was mapped. Two findings shaped this
module:

1. **WARP's causal predicates are `CausalPredicateEnum`** (causes,
   contributes_to, associated_with, prevents, enables, disrupts, regulates,
   mediates, moderates, precedes, correlated_with), so one predicate table
   maps the controlled language onto them.
2. **There is no slot for the sign of an influence or an association.**
   Direction sits on a node's `state_or_change_qualifier`, and `direction` on
   a statement is about which way the arrow points, not whether the effect
   was up or down. So `INCREASES` and `DECREASES` cannot both be mapped
   faithfully onto one predicate: the table below uses `causes` and `disrupts`
   where their definitions fit, and reports the sign as unmapped where they do
   not. That is a real limitation of the target schema, and it is reported
   rather than smoothed over - which is the whole reason the controlled
   language keeps the distinction in the first place.
"""
from __future__ import annotations

import re
from typing import Any, Protocol

from apps.interstitial.engine import corpus_cnl as cnl

ADAPTER_FORMAT = "corpus-cnl-conversion/1"
ADAPTER_VERSION = "cnl-adapters/1"

# CNL predicate -> the shared CausalPredicateEnum, with what the choice costs.
# `carries_direction` says whether the target predicate's own definition
# expresses the sign; where it does not, the sign is reported unmapped.
PREDICATE_MAP: dict[str, dict[str, Any]] = {
    "INCREASES": {"predicate": "causes", "causal_language": "direct_causal",
                  "carries_direction": False,
                  "note": "causes is the closest faithful predicate; neither schema has an "
                          "edge slot for a positive sign (CAMO carries direction on the "
                          "node's state_or_change_qualifier)"},
    "DECREASES": {"predicate": "disrupts", "causal_language": "direct_causal",
                  "carries_direction": True,
                  "note": "disrupts is defined as degrading or suppressing the target, which "
                          "is the negative sign; prevents was not used because it is about "
                          "stopping an occurrence, not lowering a quantity"},
    "INFLUENCES": {"predicate": "regulates", "causal_language": "direct_causal",
                   "carries_direction": True,
                   "note": "regulates is defined as modulating the target with a direction "
                           "that may be positive or negative, which is exactly an influence "
                           "of unspecified direction"},
    "POSITIVELY_ASSOCIATED_WITH": {"predicate": "associated_with",
                                   "causal_language": "associational",
                                   "carries_direction": False,
                                   "statistical": "correlated_with",
                                   "note": "associated_with, or correlated_with when a "
                                           "statistic is given in AMOUNT, which is the "
                                           "distinction the schema draws; the sign has no slot"},
    "NEGATIVELY_ASSOCIATED_WITH": {"predicate": "associated_with",
                                   "causal_language": "associational",
                                   "carries_direction": False,
                                   "statistical": "correlated_with",
                                   "note": "as above; the negative sign has no slot"},
    "ASSOCIATED_WITH": {"predicate": "associated_with", "causal_language": "associational",
                        "carries_direction": True, "statistical": "correlated_with",
                        "note": "an association with no sign, which is what associated_with is"},
    "CAUSES": {"predicate": "causes", "causal_language": "direct_causal",
               "carries_direction": True, "note": "a direct match"},
    "ENABLES": {"predicate": "enables", "causal_language": "direct_causal",
                "carries_direction": True,
                "note": "a direct match: facilitates without being sufficient"},
    "PREVENTS": {"predicate": "prevents", "causal_language": "direct_causal",
                 "carries_direction": True, "note": "a direct match"},
    "REQUIRES": {"predicate": "causes", "causal_language": "direct_causal",
                 "carries_direction": True, "extras": {"necessity": "explicitly_asserted"},
                 "note": "necessity is its own slot (FeatureAssertionEnum), so the claim is "
                         "carried without collapsing it into the predicate"},
    "SUFFICIENT_FOR": {"predicate": "causes", "causal_language": "direct_causal",
                       "carries_direction": True,
                       "extras": {"sufficiency": "explicitly_asserted"},
                       "note": "sufficiency is its own slot, as necessity is"},
    "NO_DETECTED_EFFECT_ON": {"predicate": "causes", "causal_language": "no_relationship",
                              "carries_direction": True, "extras": {"negated": True},
                              "note": "the schema's documented encoding of a null result: the "
                                      "relationship that was tested, with negated true and "
                                      "causal_language no_relationship"},
}
assert set(PREDICATE_MAP) == set(cnl.REGISTRY)

# A hedged modality weakens a causal claim to the schema's hedged value; an
# association stays associational and a null stays a null, because neither is
# made more or less certain by a hedge.
HEDGED_CAUSAL_LANGUAGE = "uncertain_causal"


def causal_language_for(statement: cnl.Statement, mapped: dict[str, Any]) -> tuple[str, list[str]]:
    """The schema's claim-strength value, and why.

    `negated` is the one case the schema is explicit about: its own definition
    of `no_relationship` says it is always paired with a negated edge, so a
    denied relationship and a measured null both land there - and the note says
    so, because the controlled language distinguishes them and the schema
    cannot.
    """
    notes: list[str] = []
    if statement.negated and not statement.entry.null_result:
        notes.append("NOT was mapped to negated with causal_language no_relationship, which is "
                     "the schema's own encoding; it cannot distinguish a denied relationship "
                     "from a measured null, which the controlled language does "
                     "(NO_DETECTED_EFFECT_ON)")
        return "no_relationship", notes
    language = mapped["causal_language"]
    if statement.hedged and language == "direct_causal":
        notes.append(f"the modality {statement.modality} is a hedge, so the claim strength is "
                     f"{HEDGED_CAUSAL_LANGUAGE} rather than direct_causal")
        return HEDGED_CAUSAL_LANGUAGE, notes
    return language, notes


def predicate_for(statement: cnl.Statement) -> tuple[str, dict[str, Any], list[str]]:
    """The target predicate, its extras, and what the choice does not carry."""
    mapped = PREDICATE_MAP[statement.predicate]
    predicate = mapped["predicate"]
    notes = [f"{statement.predicate} -> {predicate}: {mapped['note']}"]
    statistical = mapped.get("statistical")
    if statistical and _has_statistic(statement):
        predicate = statistical
        notes.append(f"AMOUNT reports a statistic, so {statistical} was used rather than "
                     f"{mapped['predicate']}, which the schema reserves for an association "
                     "with no statistic")
    return predicate, dict(mapped.get("extras") or {}), notes


STATISTIC = re.compile(r"\b(r|r2|R2|rho|tau|beta|b|p|P)\s*[=<>]|\bR\^?2\b|\bp\s*[-=<>]|"
                       r"\b(correlation|regression|slope)\b", re.IGNORECASE)


def _has_statistic(statement: cnl.Statement) -> bool:
    return any(STATISTIC.search(filler.text) for filler in statement.context("AMOUNT"))


def direction_note(statement: cnl.Statement, mapped: dict[str, Any]) -> list[dict[str, Any]]:
    """The sign, where the target predicate's definition does not express it."""
    entry = statement.entry
    if entry.direction in ("unspecified", "none") or mapped.get("carries_direction"):
        return []
    return [{"part": "predicate_direction", "value": entry.direction,
             "reason": "the target schema has no edge slot for the sign of an effect or an "
                       "association; CAMO carries it on the node's state_or_change_qualifier, "
                       "which this adapter does not write"}]


# --- the interface ------------------------------------------------------------------------------

class Adapter(Protocol):
    """What a downstream schema adapter has to offer. Nothing more."""

    name: str
    target: str

    def provenance(self) -> dict[str, Any]: ...

    def convert(self, statement: cnl.Statement, **options: Any) -> dict[str, Any]: ...


def _conversion(adapter: Adapter, statement: cnl.Statement, **fields: Any) -> dict[str, Any]:
    return {"format": ADAPTER_FORMAT, "adapter": adapter.name, "target": adapter.target,
            "adapter_version": ADAPTER_VERSION, "cnl_record": statement.as_dict(),
            "derived_by": "adapter", "validated": False, **fields}


# --- WARP ----------------------------------------------------------------------------------------

class WarpAdapter:
    """A WARP `CausalStatement` record, from the same controlled sentence.

    The pinned WARP release embeds CAMO's `CausalPredicateEnum`, so the
    predicate table above is shared; what differs is the record shape. The
    statement's provenance, quotation and authorship are written by
    `warp_fit.py` from the paper, not here: this adapter produces the
    authorable part and says so.
    """

    name = "warp"
    target = "WARP CausalStatement"

    def __init__(self, schema: Any = None, group: str = "causal") -> None:
        self.schema = schema
        self.group = group

    def provenance(self) -> dict[str, Any]:
        snapshot = getattr(self.schema, "snapshot", None)
        return {"adapter": self.name, "adapter_version": ADAPTER_VERSION, "target": self.target,
                "schema": "warp", "group": self.group,
                "schema_version": getattr(self.schema, "version", None),
                "commit": getattr(snapshot, "commit", None),
                "predicate_enum": "CausalPredicateEnum",
                "cnl_registry": cnl.REGISTRY_VERSION, "cnl_grammar": cnl.GRAMMAR_VERSION}

    def available(self) -> bool:
        return self.schema is not None

    def convert(self, statement: cnl.Statement, *, handle: str = "@s1",
                subject: str = "node:h1", object: str = "node:h2", **_: Any) -> dict[str, Any]:
        if self.schema is None:
            return _conversion(self, statement, status="unavailable", records=None,
                               missing=[{"slot": "schema", "reason": "the WARP release is not "
                                         "loaded; run `python manage.py warp acquire`"}],
                               unmapped=[], lossy=False, notes=[],
                               provenance=self.provenance())
        mapped = PREDICATE_MAP[statement.predicate]
        predicate, extras, notes = predicate_for(statement)
        language, language_notes = causal_language_for(statement, mapped)
        notes += language_notes
        unmapped = direction_note(statement, mapped)
        missing: list[dict[str, Any]] = []
        allowed = set(self.schema.enum_values("CausalPredicateEnum"))
        if predicate not in allowed:
            missing.append({"slot": "predicate", "value": predicate,
                            "reason": "the loaded WARP release does not offer this predicate",
                            "allowed": sorted(allowed)})
        record: dict[str, Any] = {"id": handle, "subject": subject, "object": object,
                                  "predicate": predicate, "causal_language": language}
        if statement.negated or statement.entry.null_result:
            record["negated"] = True
        record.update(extras)
        record["modality"] = "observed" if not statement.hedged else "inferred"
        notes.append(f"modality {statement.modality or 'unstated'} was mapped to "
                     f"{record['modality']}, which is the distinction WARP's slot draws")
        qualifiers: dict[str, Any] = {}
        amount = statement.context("AMOUNT")
        if amount:
            qualifiers["effect_strength"] = {"quantitative_value": "; ".join(
                filler.text for filler in amount)}
        if statement.entry.direction in ("positive", "negative") and \
                not mapped.get("carries_direction"):
            notes.append("the sign is reported unmapped rather than written to "
                         "predicate_qualifiers.causal_direction, which is about which way the "
                         "arrow points, not whether the effect was up or down")
        if qualifiers:
            record["predicate_qualifiers"] = qualifiers
        if statement.context("IF"):
            record["scope"] = "contingent"
            record["context"] = {"scope_conditions": [filler.text
                                                      for filler in statement.context("IF")]}
        when = statement.context("WHEN")
        if when:
            record["temporal_extent"] = {"time_since_intervention_text":
                                         "; ".join(filler.text for filler in when)}
        versus = statement.context("VERSUS")
        if versus:
            record["comparator"] = {"comparator_description": "; ".join(filler.text
                                                                        for filler in versus)}
        for key in ("POPULATION", "ATTRIBUTION", "UNDER", "WHERE", "NOTE"):
            for filler in statement.context(key):
                unmapped.append({"part": key, "value": filler.text,
                                 "reason": "written by warp_fit from the paper, or carried on "
                                           "a node rather than on the statement"})
        notes.append("provenance, the verbatim quotation and authorship are written by "
                     "warp_fit.py from the paper; this adapter produces the authorable part")
        return _conversion(self, statement, status="complete" if not missing else "incomplete",
                           records={"statement": record}, missing=missing, unmapped=unmapped,
                           lossy=bool(unmapped), notes=notes, provenance=self.provenance())


# --- the registry of adapters ---------------------------------------------------------------------

def adapters(*, warp_schema: Any = None) -> dict[str, Any]:
    """Every adapter this build offers, by name."""
    return {"warp": WarpAdapter(warp_schema)}


def convert_all(statement: cnl.Statement, *, warp_schema: Any = None,
                **options: Any) -> dict[str, Any]:
    """Convert one record with every adapter, for inspection and for the export."""
    return {name: adapter.convert(statement, **options)
            for name, adapter in adapters(warp_schema=warp_schema).items()}


def mapping_table() -> list[dict[str, Any]]:
    """The predicate mapping as data, for the documentation and the export."""
    out = []
    for name, entry in cnl.REGISTRY.items():
        mapped = PREDICATE_MAP[name]
        out.append({"cnl": name, "family": entry.family, "direction": entry.direction,
                    "causal": entry.causal, "predicate": mapped["predicate"],
                    "causal_language": mapped["causal_language"],
                    "extras": mapped.get("extras") or {},
                    "statistical_variant": mapped.get("statistical"),
                    "carries_direction": mapped["carries_direction"],
                    "note": mapped["note"]})
    return out
