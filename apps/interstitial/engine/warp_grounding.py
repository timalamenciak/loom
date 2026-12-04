"""Template-aware terminology grounding for WARP annotations (Step 5).

Every lookup is made for a known **target**: a node template variable
(`template:<id>.<var>`, which needs an OWL class under the variable's allowed
prefixes) or a schema slot (`CausalStatement.place`, `Quantity.unit`, which
takes the prefixes its `warp_allowed_prefixes` lists, as individuals or
concepts). A record that is right in meaning but wrong in kind or prefix is
refused for that target and stays in the audit.

The flow for one reviewed finding:

1. `ground` stage (model): plan the nodes, each with a candidate node template
   (or none) and one concept per template variable, plus place and unit terms.
   The code drops a template that does not exist or is not a node shape
   (strategies and sites have their own structures), and variables the
   template does not have. It never invents a template.
2. Lookups (targeted OLS, ELMO and Wikidata, plus WARP's local term
   register in the snapshot). Obsolete records are dropped; candidates outside
   the target's prefixes, of the wrong kind, or without a definition (taxa
   excepted) are marked ineligible.
3. `reconcile` stage (model), then `guard` (code): match, local, propose or
   hold, with the target's rules enforced after the model.
4. Drafts: a `CausalNode` per planned node (entity_term from a grounded filler
   or the source's words where the slot allows text), a `NodeDefinition` only
   when every variable of its template is grounded, local-term proposals
   (never published), and the unresolved concepts with why.

Targets, prefixes, eligibility and `check_identifiers` live in
`apps.warp.core.warp_identifiers`; the lookups in `apps.warp.core.warp_terms`.

Model calls and HTTP lookups are cached on disk under the paper's directory,
keyed by everything that shaped them; a retry reuses them. The grounding
result records GROUNDING_VERSION, and its `signature` changes only when a
decision does, so a recheck refits only when the terminology actually moved.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import warp_prompts
from apps.warp.core.policy import SLOT_TARGETS
from apps.warp.core.vocab_sources import (
    digest,
    normalize,
    write_json,
)
from apps.warp.core.warp_identifiers import (
    LOCAL_PREFIXES,
    PrefixMap,
    Register,
    Target,
    eligibility,
    node_templates,
    slot_target,
    template_target,
)
from apps.warp.core.warp_terms import TargetedGateway

GROUNDING_VERSION = "warp-grounding/3"


def guard(concept: dict[str, Any], decision: dict[str, Any], search: dict[str, Any],
          target: Target, prefixes: PrefixMap) -> tuple[dict[str, Any], list[str]]:
    """The target's rules, enforced after the model. Anything doubtful holds."""
    decision = dict(decision)
    candidates = {c["id"]: c for c in search["candidates"]}
    action, problems = decision.get("action"), []
    chosen = candidates.get(decision.get("target_id") or "")
    if action in ("match", "local"):
        if not chosen:
            problems.append("target is not among the retrieved candidates")
        else:
            problems += eligibility(target, chosen, prefixes)
            if action == "match" and chosen.get("provider") == "warp-register":
                problems.append("a register entry is chosen with 'local', not 'match'")
            if action == "local" and chosen.get("provider") != "warp-register":
                problems.append("'local' must choose a WARP register entry")
            if not chosen.get("definition") and concept.get("kind") != "taxon":
                problems.append("no retrieved definition to establish the same meaning")
    elif action == "propose":
        if search["errors"]:
            problems.append("the lookup was incomplete; that is not evidence no term exists")
        if concept.get("kind") == "taxon":
            problems.append("a taxon is never a local term")
        local_ok = (target.needs == "class" and "term" in target.allowed_prefixes) or \
            (target.needs == "individual" and set(target.allowed_prefixes) & {"place", "concept"})
        if not local_ok:
            problems.append(f"{target.path} accepts no local term ({' '.join(target.allowed_prefixes)})")
        broader = decision.get("broader")
        if broader and broader not in candidates:
            problems.append("broader is not a retrieved record")
    elif action != "hold":
        problems.append(f"unknown action {action!r}")
    if problems:
        decision["action"] = "hold"
        decision["reason"] = (decision.get("reason") or "") + "; " + "; ".join(problems)
    return decision, problems


def proposal(concept: dict[str, Any], decision: dict[str, Any], target: Target,
             finding_id: str) -> dict[str, Any]:
    """A draft local term, per WARP's register format. Never published here."""
    prefix = "term" if target.needs == "class" else ("place" if "place" in target.allowed_prefixes else "concept")
    slug = re.sub(r"[^a-z0-9]+", "_" if prefix == "term" else "-", concept["label"].lower()).strip("_-")
    return {"status": "draft", "review": "pending", "id": f"{prefix}:{slug}",
            "kind": LOCAL_PREFIXES[prefix], "label": concept["label"],
            "definition": decision.get("definition") or concept.get("definition", ""),
            "broader": decision.get("broader") or None, "target": target.path,
            "upstream": {"status": "to_request" if prefix == "term" else "not_checked"},
            "occurrences": [{"finding_id": finding_id, "evidence_text": concept.get("evidence_text")}]}


# --- the grounder -----------------------------------------------------------------------

class WarpGrounder:
    def __init__(self, directory: Path | str, caller: Any, profile: dict[str, Any], schema: Any,
                 gateway: Any = None, prompts: warp_prompts.WarpPrompts | None = None,
                 progress: Callable[[str], None] = lambda _: None) -> None:
        self.directory = Path(directory) / "grounding_warp"
        self.caller, self.profile, self.schema = caller, profile, schema
        self.prompts = prompts or warp_prompts.load()
        self.prefixes = PrefixMap(schema)
        self.register = Register.load(schema.snapshot)
        self.progress = progress
        if gateway is None:
            gateway = TargetedGateway(self.directory / "http_cache", self.prefixes.map)
        self.gateway = gateway

    # A model call, cached on everything that shaped it.
    def call(self, stage_name: str, values: dict[str, Any], label: str) -> dict[str, Any]:
        stage = self.prompts.stage(stage_name)
        system = support.with_output_schema(stage.system, stage.schema)
        user = support.fill(stage.user, values, where=f"warp {stage_name}")
        key = digest({"version": GROUNDING_VERSION, "stage": stage.stage_version,
                      "model": {k: v for k, v in (self.profile or {}).items() if k != "label"},
                      "system": system, "user": user})
        path = self.directory / "model_cache" / (key + ".json")
        if path.exists():
            cached = json.loads(path.read_text(encoding="utf-8"))
            return {**cached, "cached": True}
        payload, info = self.caller.call(stage_name, system, user, stage.schema, label)
        result = {"payload": payload, "call": info, "stage": stage.stage_version}
        write_json(path, result)
        return {**result, "cached": False}

    def template_menu(self) -> str:
        lines = []
        for key, template in node_templates(self.schema).items():
            variables = ", ".join(f"{v['name']} ({' '.join(v.get('allowed_prefixes') or [])})"
                                  for v in template.get("vars") or [])
            lines.append(f"- {key} [{template.get('camo_entity_type', '-')}]: "
                         f"{' '.join(str(template.get('description', '')).split())[:220]} "
                         f"Variables: {variables}.")
        return "\n".join(lines)

    def search(self, concept: dict[str, Any], target: Target | None = None) -> dict[str, Any]:
        found = self.gateway.search({"label": concept["label"], "synonyms": concept.get("synonyms") or [],
                                     "kind": concept.get("kind", "other")}, target)
        local = self.register.search([concept["label"], *(concept.get("synonyms") or [])])
        candidates = [c for c in found.get("candidates") or [] if not c.get("obsolete")]
        dropped = [c["id"] for c in found.get("candidates") or [] if c.get("obsolete")]
        for candidate in candidates:
            candidate["id"] = self.prefixes.compact(candidate.get("id") or candidate.get("iri"))
        return {"candidates": candidates + local, "errors": list(found.get("errors") or []),
                "searched": found.get("searched") or [], "obsolete_dropped": dropped}

    def ground(self, finding: dict[str, Any], plan: dict[str, Any] | None = None) -> dict[str, Any]:
        finding_id = finding["finding_id"]
        sentence = finding["sentence"]
        if getattr(self.gateway, "http", None) is not None:
            self.gateway.http.log = []
        calls = []
        if plan is None:
            self.progress(f"Planning nodes and terms for {finding_id}.")
            entity_types = ", ".join(self.schema.enum_values("EntityTypeEnum"))
            planned = self.call("ground", {"sentence": sentence,
                                           "span_text": (finding.get("source_span") or {}).get("text", ""),
                                           "entity_types": entity_types,
                                           "templates": self.template_menu()}, finding_id)
            plan, calls = planned["payload"], [planned["call"]]
        templates = node_templates(self.schema)
        nodes, warnings = [], []
        # (the node entry a filler belongs to, or None for a plain term; concept; target)
        items: list[tuple[dict[str, Any] | None, dict[str, Any], Target]] = []
        for position, node in enumerate(plan.get("nodes") or [], 1):
            template_id = node.get("template") or ""
            # Handles are positional, so a re-plan that keeps the same nodes
            # keeps the same handles whatever the model called them.
            entry = {"handle": f"node:h{position}", "planned_handle": node.get("handle"),
                     "label": node["label"], "entity_type": node.get("entity_type"),
                     "template": None, "fillers": [], "problems": []}
            if template_id and template_id not in templates:
                entry["problems"].append(
                    f"template {template_id!r} is not a node template in WARP "
                    f"{self.schema.version}" + (" (strategies and sites have their own structures)"
                                                if template_id in self.schema.templates else ""))
            elif template_id:
                entry["template"] = template_id
                names = [v["name"] for v in templates[template_id].get("vars") or []]
                for filler in node.get("fillers") or []:
                    if filler.get("var") not in names:
                        entry["problems"].append(f"{template_id} has no variable {filler.get('var')!r}")
                        continue
                    items.append((entry, filler, template_target(self.schema, template_id, filler["var"])))
            nodes.append(entry)
        for term in plan.get("terms") or []:
            cls, slot = SLOT_TARGETS[term["target"]]
            items.append((None, {**term, "kind": "other", "var": term["target"]},
                          slot_target(self.schema, cls, slot)))
        pending: list[tuple[dict[str, Any], Target | None]] = []
        for owner, concept, target in items:
            evidence = normalize(concept.get("evidence_text", ""))
            if not evidence or evidence not in normalize(sentence):
                record: dict[str, Any] = {"concept": concept, "target": target.as_dict(),
                                          "decision": {"action": "hold"},
                          "problems": ["evidence is not in the reviewed sentence"], "owner": owner}
                pending.append((record, None))
                continue
            self.progress(f"Looking up {concept['label']}.")
            search = self.search(concept, target)
            for candidate in search["candidates"]:
                candidate["ineligible"] = eligibility(target, candidate, self.prefixes)
            pending.append(({"concept": concept, "target": target.as_dict(), "search": search,
                             "owner": owner}, target))
        to_decide = [(i, record) for i, (record, target) in enumerate(pending) if target is not None]
        decisions: dict[str, dict[str, Any]] = {}
        if to_decide:
            self.progress(f"Reconciling terms for {finding_id}.")
            payload = [{"item_id": str(i), "concept": {k: record["concept"].get(k) for k in
                                                       ("label", "definition", "synonyms", "kind")},
                        "for": record["target"],
                        "lookup_complete": not record["search"]["errors"],
                        "candidates": [{k: c.get(k) for k in ("id", "label", "definition", "synonyms",
                                                              "provider", "ontology", "kind", "ineligible")}
                                       for c in record["search"]["candidates"]]}
                       for i, record in to_decide]
            reconciled = self.call("reconcile", {"items": json.dumps(payload, ensure_ascii=False, indent=1)},
                                   finding_id)
            calls.append(reconciled["call"])
            rows = reconciled["payload"]["decisions"]
            decisions = {row["item_id"]: row for row in rows}
            if len(rows) != len(to_decide) or set(decisions) != {str(i) for i, _ in to_decide}:
                raise ValueError("Term reconciliation returned missing, duplicate or unknown item IDs")
        selected, proposals, unresolved = {}, [], []
        for i, (record, decided) in enumerate(pending):
            concept = record["concept"]
            if decided is not None:
                decision, problems = guard(concept, decisions[str(i)], record["search"], decided, self.prefixes)
                record.update(decision=decision, problems=problems)
            decision = record["decision"]
            record["lookup_complete"] = bool(record.get("search")) and not record["search"]["errors"]
            if decision["action"] in ("match", "local"):
                chosen = next(c for c in record["search"]["candidates"] if c["id"] == decision["target_id"])
                selected[chosen["id"]] = {k: chosen.get(k) for k in ("id", "iri", "label", "definition",
                                                                     "provider", "ontology", "kind",
                                                                     "source_url", "retrieval_url")}
                record["value"] = chosen["id"]
            elif decision["action"] == "propose" and decided is not None:  # held items have no target
                proposals.append(proposal(concept, decision, decided, finding_id))
                record["proposal"] = proposals[-1]["id"]
            if "value" not in record:
                unresolved.append({"label": concept["label"], "target": record["target"]["path"],
                                   "why": "; ".join(record.get("problems") or []) or decision.get("reason", "held"),
                                   "lookup_complete": record["lookup_complete"],
                                   "proposal": record.get("proposal")})
                warnings.append(f"Unresolved: {concept['label']} ({record['target']['path']})")
            warnings += [f"Lookup error for {concept['label']}: {e}" for e in (record.get("search") or {}).get("errors", [])]
            owner = record.get("owner")
            if owner is not None:
                owner["fillers"].append({"var": concept["var"], "label": concept["label"],
                                         "value": record.get("value"), "target": record["target"]["path"]})
        node_drafts, definitions = [], []
        for entry in nodes:
            warnings += [f"{entry['label']}: {p}" for p in entry["problems"]]
            draft = {"id": entry["handle"], "name": entry["label"]}
            if entry["entity_type"] in self.schema.enum_values("EntityTypeEnum"):
                draft["entity_type"] = entry["entity_type"]
            grounded = [f for f in entry["fillers"] if f["value"]]
            # entity_term takes a CURIE or the source's own words (any_of
            # uriorcurie|string): the first grounded filler, else the label.
            draft["entity_term"] = grounded[0]["value"] if grounded else entry["label"]
            node_drafts.append(draft)
            if entry["template"]:
                names = [v["name"] for v in self.schema.templates[entry["template"]].get("vars") or []]
                filled = {f["var"]: f for f in entry["fillers"] if f["value"]}
                if set(names) <= set(filled):
                    definitions.append({"node": entry["handle"], "template": entry["template"],
                                        "fillers": [{"var": n, "value": filled[n]["value"],
                                                     "label": filled[n]["label"]} for n in names]})
                else:
                    entry["problems"].append("template variables not all grounded: " +
                                             ", ".join(n for n in names if n not in filled))
        slot_values = [{"target": r["target"]["path"], "label": r["concept"]["label"], "value": r["value"]}
                       for r, _ in pending if r.get("owner") is None and r.get("value")]
        for record, _ in pending:
            record.pop("owner", None)
        result = {"version": GROUNDING_VERSION, "status": "needs_review" if warnings else "complete",
                  "warnings": warnings, "plan": plan, "nodes": nodes, "node_drafts": node_drafts,
                  "node_definitions": definitions, "slot_values": slot_values,
                  "selected_terms": list(selected.values()), "proposals": proposals,
                  "unresolved": unresolved, "concepts": [r for r, _ in pending], "calls": calls,
                  "retrievals": list(getattr(getattr(self.gateway, "http", None), "log", []) or [])}
        write_json(self.directory / "audits" / (digest({"finding_id": finding_id, "sentence": sentence}) + ".json"),
                   result)
        return result


def signature(grounding: dict[str, Any]) -> dict[str, Any]:
    """What a repeated grounding must change before refitting is worth a call."""
    return {"version": grounding.get("version"), "status": grounding.get("status"),
            "selected": sorted(t["id"] for t in grounding.get("selected_terms") or []),
            "definitions": grounding.get("node_definitions"),
            "decisions": [((c.get("concept") or {}).get("label"), c.get("target", {}).get("path"),
                           (c.get("decision") or {}).get("action"), c.get("value"))
                          for c in grounding.get("concepts") or []]}
