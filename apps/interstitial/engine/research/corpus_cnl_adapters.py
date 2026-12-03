"""Adapters from a controlled sentence's record into downstream schemas.

`corpus_cnl.py` knows nothing about CAMO, WARP or any other knowledge graph,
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

Both schemas here were read before anything was mapped. Two findings shaped
this module:

1. **CAMO 0.10.0 and the pinned WARP release share one predicate vocabulary**
   (`CausalPredicateEnum`: causes, contributes_to, associated_with, prevents,
   enables, disrupts, regulates, mediates, moderates, precedes,
   correlated_with). So one predicate table serves both; what differs is the
   record shape - CAMO's `CausalEdge` against WARP's `CausalStatement` - and
   what each requires.
2. **Neither schema has a slot for the sign of an influence or an
   association.** CAMO carries direction on a node's
   `state_or_change_qualifier`, and `direction` on the edge is about which way
   the arrow points, not whether the effect was up or down. So `INCREASES` and
   `DECREASES` cannot both be mapped faithfully onto one predicate: the table
   below uses `causes` and `disrupts` where their definitions fit, and reports
   the sign as unmapped where they do not. That is a real limitation of the
   target schemas, and it is reported rather than smoothed over - which is the
   whole reason the controlled language keeps the distinction in the first
   place.

A node needs an `entity_term` in CAMO, and that is the ontology grounding. A
filler whose grounding is unresolved therefore makes the conversion
`incomplete` rather than producing a node with an invented term: the brief's
rule, enforced by the schema's own required slot.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Protocol, Sequence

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


# --- CAMO --------------------------------------------------------------------------------------

class CamoAdapter:
    """A CAMO `CausalEdge` and its nodes, from one controlled sentence.

    Read off the real schema (`causalmosaic.yaml`): `CausalEdge` requires `id`,
    `subject`, `predicate`, `object`, `causal_language` and
    `philosophical_accounts`; `CausalNode` requires `id`, `name` and
    `entity_term`. The controlled language carries the first five and neither of
    the last two, so a conversion is `incomplete` unless the caller supplies
    `philosophical_accounts` and the fillers are grounded. Nothing is invented
    to make it complete.
    """

    name = "camo"
    target = "CAMO CausalGraph"

    def __init__(self, schema_path: Path | str | None = None, version: str = "0.10.0") -> None:
        self.schema_path = Path(schema_path) if schema_path else None
        self.version = version

    def provenance(self) -> dict[str, Any]:
        return {"adapter": self.name, "adapter_version": ADAPTER_VERSION,
                "target": self.target, "schema": "causalmosaic", "schema_version": self.version,
                "predicate_enum": "CausalPredicateEnum",
                "schema_path": str(self.schema_path) if self.schema_path else None,
                "cnl_registry": cnl.REGISTRY_VERSION, "cnl_grammar": cnl.GRAMMAR_VERSION}

    def convert(self, statement: cnl.Statement, *, edge_id: str = "edge_1",
                subject_id: str = "node_0", object_id: str = "node_1",
                philosophical_accounts: Sequence[str] | None = None,
                original_sentence: str | None = None, **_: Any) -> dict[str, Any]:
        mapped = PREDICATE_MAP[statement.predicate]
        predicate, extras, notes = predicate_for(statement)
        language, language_notes = causal_language_for(statement, mapped)
        notes += language_notes
        unmapped = direction_note(statement, mapped)
        missing: list[dict[str, Any]] = []

        nodes, node_missing = self._nodes(statement, subject_id, object_id)
        missing += node_missing
        edge: dict[str, Any] = {"id": edge_id, "subject": subject_id, "object": object_id,
                                "predicate": predicate, "causal_language": language}
        if statement.negated or statement.entry.null_result:
            edge["negated"] = True
        for key, value in extras.items():
            edge[key] = value
        if original_sentence:
            edge["original_sentence"] = original_sentence
        if philosophical_accounts:
            edge["philosophical_accounts"] = list(philosophical_accounts)
        else:
            missing.append({"slot": "philosophical_accounts", "class": "CausalEdge",
                            "reason": "the schema requires at least one account of causation "
                                      "and the controlled language does not carry one; pass "
                                      "philosophical_accounts to supply it"})

        self._contexts(statement, edge, unmapped, notes)
        if statement.modality:
            notes.append(f"the modality {statement.modality} is recorded only through "
                         f"causal_language ({language}); CAMO's edge has no epistemic slot, so "
                         "the distinction between OBSERVED, REPORTED and INFERRED is not kept")
            if not statement.hedged:
                unmapped.append({"part": "modality", "value": statement.modality,
                                 "reason": "no edge slot for an unhedged epistemic status"})
        status = "complete" if not missing else "incomplete"
        return _conversion(self, statement, status=status, records={"edge": edge, "nodes": nodes},
                           missing=missing, unmapped=unmapped,
                           lossy=bool(unmapped), notes=notes,
                           provenance=self.provenance())

    def _nodes(self, statement: cnl.Statement, subject_id: str,
               object_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Two nodes, each needing the grounding the schema calls `entity_term`."""
        nodes, missing = [], []
        for identifier, role, filler in ((subject_id, "source", statement.source),
                                         (object_id, "target", statement.target)):
            node: dict[str, Any] = {"id": identifier, "name": filler.text}
            grounding = filler.grounding
            if grounding.identifier:
                node["entity_term"] = grounding.identifier
            else:
                missing.append({"slot": "entity_term", "class": "CausalNode", "node": identifier,
                                "role": role, "grounding_status": grounding.status,
                                "reason": "the schema requires an ontology term for every node "
                                          "and this filler's grounding is "
                                          f"{grounding.status}; no identifier was invented"})
            nodes.append(node)
        return nodes, missing

    def _contexts(self, statement: cnl.Statement, edge: dict[str, Any],
                  unmapped: list[dict[str, Any]], notes: list[str]) -> None:
        """Every context key onto the slot the schema actually has for it."""
        context: dict[str, Any] = {}
        for filler in statement.context("IF"):
            edge["scope"] = "contingent"
            context.setdefault("scope_conditions", []).append(filler.text)
            notes.append("IF set scope to contingent and was kept in "
                         "context_dependence.scope_conditions")
        for filler in statement.context("UNDER"):
            context.setdefault("scope_conditions", []).append(filler.text)
        for filler in statement.context("WHERE"):
            context["geographic_scope"] = "; ".join(
                [context["geographic_scope"], filler.text] if context.get("geographic_scope")
                else [filler.text])
        if context:
            context.setdefault("status", "explicitly_asserted")
            edge["context_dependence"] = context
        when = statement.context("WHEN")
        if when:
            edge["temporal_extent"] = {"time_since_intervention_text": "; ".join(
                filler.text for filler in when)}
            notes.append("WHEN was written to temporal_extent.time_since_intervention_text, "
                         "which is the schema's free-text temporal slot for an effect window")
        amount = statement.context("AMOUNT")
        if amount:
            edge["strength"] = {"status": "explicitly_asserted",
                                "quantitative_value": "; ".join(filler.text
                                                                for filler in amount)}
            notes.append("AMOUNT was kept verbatim in strength.quantitative_value; it was not "
                         "parsed into numeric_value, interval bounds or a p-value, because "
                         "that would be interpretation rather than conversion")
        versus = statement.context("VERSUS")
        if versus:
            # comparator is multivalued in the schema, so each VERSUS is its
            # own comparator rather than a joined string.
            edge["comparator"] = [{"status": "explicitly_asserted",
                                   "comparator_description": filler.text}
                                  for filler in versus]
            notes.append("each VERSUS became one comparator.comparator_description; the slot "
                         "is multivalued, and comparator_type is an enum that was not guessed")
        notes_text = [filler.text for filler in statement.context("NOTE")]
        if notes_text:
            edge["annotation_notes"] = "; ".join(notes_text)
        for key in ("POPULATION", "ATTRIBUTION"):
            for filler in statement.context(key):
                unmapped.append({
                    "part": key, "value": filler.text,
                    "reason": ("CAMO carries taxa and life stage on the node, not the edge; "
                               "this adapter writes two bare nodes"
                               if key == "POPULATION" else
                               "CAMO's edge has no attribution slot; whose finding it is lives "
                               "on the graph's source_document and annotator")})

    def graph(self, conversion: dict[str, Any], *, graph_id: str = "camo:graph/cnl-1",
              schema_version: str | None = None) -> dict[str, Any]:
        """The conversion wrapped as a `CausalGraph`, for validation.

        Wrapping an `incomplete` conversion is allowed and will fail
        validation, which is the honest result: the graph really is invalid
        until the missing slots are supplied.
        """
        records = conversion["records"]
        # GraphProvenance has no slot for a tool or a method, so what this
        # conversion was made by goes in the slots it does have, and nothing is
        # invented to fill the rest.
        return {"graph_id": graph_id, "schema_version": schema_version or self.version,
                "provenance": {"causal_mosaic_version": schema_version or self.version,
                               "exporter_version": f"{ADAPTER_VERSION} "
                                                   f"({cnl.GRAMMAR_VERSION}, "
                                                   f"{cnl.REGISTRY_VERSION})"},
                "nodes": records["nodes"], "edges": [records["edge"]]}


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
                                         "loaded; run `python manage.py interstitial warp_snapshot acquire`"}],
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

def adapters(*, camo_schema: Path | str | None = None, warp_schema: Any = None) -> dict[str, Any]:
    """Every adapter this build offers, by name."""
    return {"camo": CamoAdapter(camo_schema), "warp": WarpAdapter(warp_schema)}


def convert_all(statement: cnl.Statement, *, camo_schema: Path | str | None = None,
                warp_schema: Any = None, **options: Any) -> dict[str, Any]:
    """Convert one record with every adapter, for inspection and for the export."""
    return {name: adapter.convert(statement, **options)
            for name, adapter in adapters(camo_schema=camo_schema,
                                          warp_schema=warp_schema).items()}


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
