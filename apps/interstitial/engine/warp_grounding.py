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

`check_identifiers` replaces the CAMO path's blanket string scanner for WARP
fragments: it classifies every identifier by the slot it sits in.

Model calls and HTTP lookups are cached on disk under the paper's directory,
keyed by everything that shaped them; a retry reuses them. The grounding
result records GROUNDING_VERSION, and its `signature` changes only when a
decision does, so a recheck refits only when the terminology actually moved.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from apps.interstitial.engine import model_support as support
from apps.interstitial.engine import warp_prompts
from apps.interstitial.engine.vocab_sources import (
    LookupError,
    digest,
    normalize,
    write_json,
)

GROUNDING_VERSION = "warp-grounding/3"
CHECKER_VERSION = "warp-identifiers/1"
CURIE = re.compile(r"^([A-Za-z][A-Za-z0-9_.-]*):(\S+)$")
HANDLE = re.compile(r"^((?:f[0-9]+/)?@[A-Za-z0-9_.-]+|node:h[0-9A-Za-z_-]+|site:h[0-9A-Za-z_-]+|"
                    r"strategy:h[0-9A-Za-z_-]+|agent:h[0-9A-Za-z_-]+|doc:h[0-9A-Za-z_-]+)$")
# Prefixes that name WARP's own records, never ontology terms.
RECORD_PREFIXES = frozenset({"warp", "stmt", "prop", "doc", "org", "person", "site", "proj", "comp",
                             "crit", "node", "causal_mosaic", "orcid", "doi"})
LOCAL_PREFIXES = {"term": "class", "concept": "concept", "place": "concept"}
SLOT_TARGETS = {"place": ("EcoStatement", "place"), "unit": ("Quantity", "unit")}


# --- prefixes and identifiers ----------------------------------------------------

class PrefixMap:
    """Every prefix the schema (with imports) and the templates declare."""

    def __init__(self, schema: Any) -> None:
        self.map: dict[str, str] = {}
        schema.sv.imports_closure()
        for view in schema.sv.schema_map.values():
            for prefix, declaration in (view.prefixes or {}).items():
                self.map.setdefault(prefix, declaration.prefix_reference)
        for prefix, declaration in (schema.sv.schema.prefixes or {}).items():
            self.map[prefix] = declaration.prefix_reference
        raw = yaml.safe_load(schema.snapshot.templates_path.read_text(encoding="utf-8")) or {}
        for entry in raw.get("prefixes") or []:
            self.map.setdefault(entry["prefix"], entry["expansion"])

    def compact(self, value: str) -> str:
        """An IRI as its CURIE under a declared prefix; a CURIE as itself."""
        if not isinstance(value, str) or "://" not in value:
            return value
        best = None
        for prefix, base in self.map.items():
            if value.startswith(base) and (best is None or len(base) > len(self.map[best])):
                best = prefix
        return f"{best}:{value[len(self.map[best]):]}" if best else value

    def prefix(self, value: str) -> str | None:
        found = CURIE.match(self.compact(value) or "")
        return found.group(1) if found else None


@dataclass
class Register:
    """WARP's local term register (vocab/local/*.yaml) in the snapshot."""
    terms: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, snapshot: Any) -> "Register":
        terms = {}
        for path in sorted((snapshot.root / "vocab" / "local").glob("*.yaml")):
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            scheme = raw.get("scheme") or {}
            for term in raw.get("terms") or []:
                identifier = f"{scheme.get('prefix')}:{term['id']}"
                terms[identifier] = {"id": identifier, "label": term.get("label", ""),
                                     "definition": " ".join(str(term.get("definition", "")).split()),
                                     "kind": scheme.get("kind", "concept"),
                                     "scheme": scheme.get("id"), "provider": "warp-register",
                                     "status": (term.get("upstream") or {}).get("status"),
                                     "replaced_by": (term.get("upstream") or {}).get("replaced_by"),
                                     "synonyms": [], "obsolete": (term.get("upstream") or {}).get("status") == "accepted"}
        return cls(terms)

    def search(self, labels: list[str]) -> list[dict[str, Any]]:
        wanted = {normalize(label) for label in labels if label}
        return [dict(term) for term in self.terms.values()
                if normalize(term["label"]) in wanted or any(w and w in normalize(term["label"]) for w in wanted)]


@dataclass(frozen=True)
class Target:
    """Where a grounded value will go, and what it must therefore be."""
    path: str                     # template:<id>.<var> or <Class>.<slot>
    allowed_prefixes: tuple[str, ...]
    needs: str                    # class | individual
    range: str | None = None
    allows_text: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "allowed_prefixes": list(self.allowed_prefixes),
                "needs": self.needs, "range": self.range, "allows_text": self.allows_text}


def template_target(schema: Any, template_id: str, var: str) -> Target:
    template = schema.templates[template_id]
    spec = next(v for v in template.get("vars") or [] if v["name"] == var)
    return Target(f"template:{template_id}.{var}", tuple(spec.get("allowed_prefixes") or ()),
                  "class", spec.get("range"))


def slot_target(schema: Any, class_name: str, slot_name: str) -> Target:
    view = schema.slot(class_name, slot_name)
    prefixes = view.allowed_prefixes
    return Target(f"{class_name}.{slot_name}", prefixes, "individual", view.range,
                  allows_text="string" in view.ranges)


def node_templates(schema: Any) -> dict[str, dict[str, Any]]:
    """Templates a node definition may use: class expressions, not composite
    strategies or particular sites, which have their own structures."""
    return {key: t for key, t in schema.templates.items()
            if t.get("kind", "class_expression") == "class_expression"}


# --- eligibility and the decision guard -----------------------------------------------

def eligibility(target: Target, candidate: dict[str, Any], prefixes: PrefixMap) -> list[str]:
    """Why a retrieved record cannot fill this target (empty when it can)."""
    problems = []
    identifier = prefixes.compact(candidate.get("id") or candidate.get("iri") or "")
    prefix = prefixes.prefix(identifier)
    if candidate.get("obsolete") or candidate.get("status") in ("deprecated", "accepted"):
        problems.append("obsolete or deprecated" + (f"; replaced by {candidate['replaced_by']}"
                                                    if candidate.get("replaced_by") else ""))
    if not prefix or prefix not in target.allowed_prefixes:
        problems.append(f"prefix {prefix or '?'} not allowed for {target.path} "
                        f"({' '.join(target.allowed_prefixes) or 'none'})")
    if prefix in RECORD_PREFIXES:
        problems.append("a WARP record identifier, not a term")
    if candidate.get("provider") == "warp-register":
        kind = candidate.get("kind")
        if target.needs == "class" and kind != "class":
            problems.append("a SKOS concept cannot fill a template variable (one IRI, one kind)")
        if target.needs == "individual" and kind == "class":
            problems.append("a local class cannot be a slot value")
    return problems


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


# --- targeted retrieval -------------------------------------------------------------------

# Prefixes searched in OLS, by OLS ontology id. A target is searched only in the
# ontologies its allowed prefixes name, so "soil" for an ENVO-only variable
# reaches ENVO's soil instead of whatever the federation ranks first.
OLS_ONTOLOGIES = {prefix: prefix.lower() for prefix in (
    "ENVO", "PATO", "NCBITaxon", "PCO", "GO", "CHEBI", "PO", "UBERON", "OBA", "TO", "FLOPO",
    "ECOCORE", "UO", "OBI", "BFO", "RO")}
# Searched elsewhere or not searchable as terms: ELMO (its own OBO graph),
# Wikidata for places, and WARP's own or placeholder prefixes, which the
# register or a person supplies.
NOT_SEARCHED = frozenset({"TODO", "scale", "place", "concept", "term", "node", "unit", "ISO3166-2",
                          "geonames", "tgn"})
ELMO_FLOOR = 0.5
ELMO_LIMIT = 8


class TargetedGateway:
    """Terminology search restricted to what a target can take.

    Reuses vocab_sources.Sources: OLS per ontology, with every candidate opened
    as its full term record (definition, synonyms, obsolete flag); the
    Wikidata-to-NCBITaxon bridge for vernacular taxon names; Wikidata entities
    for places; ELMO from its OBO graph (timalamenciak/elmo, fetched once and
    cached, each record carrying the graph's SHA-256). Every HTTP response is
    cached on disk. Only a failed request is an error, so an empty OLS answer is
    a complete search that found nothing.
    """

    def __init__(self, directory: Path | str, prefixes: dict[str, str], *, elmo_path: Path | str | None = None,
                 sources: Any = None) -> None:
        from apps.interstitial.engine.vocab_sources import HttpCache, Sources
        if sources is None:
            sources = Sources(HttpCache(directory), prefixes, [], elmo=elmo_path)
        self.sources = sources
        self.http = getattr(sources, "http", None)

    def search(self, concept: dict[str, Any], target: "Target | None" = None) -> dict[str, Any]:
        from apps.interstitial.engine.vocab_sources import (
            TAXON_IDENTITY_FLOOR,
            rank,
            taxon_queries,
        )
        names = [n for n in dict.fromkeys([concept["label"], *(concept.get("synonyms") or [])]) if n][:3]
        identity_names = names[:]
        if concept.get("kind") in ("taxon", "guild"):
            names = taxon_queries(names)[:4]
        found: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        searched: list[dict[str, Any]] = []
        allowed = list(target.allowed_prefixes) if target is not None else list(OLS_ONTOLOGIES)
        for prefix in allowed:
            if prefix in OLS_ONTOLOGIES:
                for query in names:
                    searched.append({"provider": "ols", "ontology": OLS_ONTOLOGIES[prefix], "query": query})
                    try:
                        self.sources.ols_candidates(query, OLS_ONTOLOGIES[prefix], found, errors)
                    except LookupError as exc:
                        errors.append(str(exc))
                if prefix == "NCBITaxon" and concept.get("kind") in ("taxon", "guild") and \
                        not any(c.startswith("NCBITaxon:") and max(
                            rank(q, t["label"], t.get("synonyms") or ()) for q in identity_names
                        ) >= TAXON_IDENTITY_FLOOR for c, t in found.items()):
                    searched.append({"provider": "wikidata-ncbi-bridge", "queries": identity_names})
                    try:
                        bridge = self.sources.ncbi_from_wikidata(identity_names)
                        found.update(bridge["candidates"])
                        errors += bridge["errors"]
                        for query in bridge.get("names", [])[:3]:
                            searched.append({"provider": "ols", "ontology": "ncbitaxon", "query": query,
                                             "via": "wikidata scientific name"})
                            self.sources.ols_candidates(query, "ncbitaxon", found, errors,
                                                        via="wikidata scientific name", alias=query)
                    except LookupError as exc:
                        errors.append(str(exc))
            elif prefix == "ELMO":
                searched.append({"provider": "elmo", "queries": names})
                try:
                    terms = [t for t in self.sources.elmo().values() if t["id"].startswith("ELMO:")]
                except (LookupError, OSError, ValueError) as exc:
                    errors.append(str(exc))
                    continue
                def score(term):
                    labels = [term["label"], term["label"].replace(" process", "")]
                    return max(rank(q, label, term.get("synonyms") or ()) for q in names for label in labels)
                for term in sorted(terms, key=score, reverse=True)[:ELMO_LIMIT]:
                    if score(term) >= ELMO_FLOOR:
                        found.setdefault(term["id"], dict(term))
            elif prefix == "wd":
                for query in names[:2]:
                    searched.append({"provider": "wikidata", "query": query})
                    try:
                        for hit in self.sources.wikidata_search(query)[:4]:
                            curie = "wd:" + hit
                            if curie not in found:
                                found[curie] = self.sources.verify(curie)
                    except (LookupError, AttributeError) as exc:
                        errors.append(str(exc))
            elif prefix in NOT_SEARCHED:
                searched.append({"provider": None, "prefix": prefix, "note": "not searchable as a term"})
            else:
                errors.append(f"No terminology provider configured for prefix {prefix}")
                searched.append({"provider": None, "prefix": prefix, "note": "unsupported prefix"})
        candidates = []
        for identifier, record in found.items():
            candidates.append({**record, "id": record.get("id") or identifier,
                               "provider": record.get("provider") or "ols"})
        return {"candidates": candidates, "errors": errors, "searched": searched}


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
        nodes, items, warnings = [], [], []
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
        pending = []
        for owner, concept, target in items:
            evidence = normalize(concept.get("evidence_text", ""))
            if not evidence or evidence not in normalize(sentence):
                record = {"concept": concept, "target": target.as_dict(), "decision": {"action": "hold"},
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
        for i, (record, target) in enumerate(pending):
            concept = record["concept"]
            if target is not None:
                decision, problems = guard(concept, decisions[str(i)], record["search"], target, self.prefixes)
                record.update(decision=decision, problems=problems)
            decision = record["decision"]
            record["lookup_complete"] = bool(record.get("search")) and not record["search"]["errors"]
            if decision["action"] in ("match", "local"):
                chosen = next(c for c in record["search"]["candidates"] if c["id"] == decision["target_id"])
                selected[chosen["id"]] = {k: chosen.get(k) for k in ("id", "iri", "label", "definition",
                                                                     "provider", "ontology", "kind",
                                                                     "source_url", "retrieval_url")}
                record["value"] = chosen["id"]
            elif decision["action"] == "propose":
                proposals.append(proposal(concept, decision, target, finding_id))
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


# --- identifier checking ------------------------------------------------------------------

@dataclass
class IdentifierProblem:
    path: str
    value: str
    category: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "value": self.value, "category": self.category,
                "message": self.message}


def check_identifiers(fragment: dict[str, Any], schema: Any, grounding: dict[str, Any] | None,
                      register: Register | None = None, prefixes: PrefixMap | None = None,
                      root_class: str = "StatementSet") -> list[IdentifierProblem]:
    """Every identifier in a fragment, checked as what its slot says it is.

    - reference slots (subject, object, reportedIn, justified_by, ...) hold
      record handles or WARP record IDs, never ontology terms;
    - CURIE slots and CURIE values in uriorcurie|string slots hold a term
      selected from a retrieved record, a registered local term, or a TODO:
      placeholder, under the slot's allowed prefixes;
    - template fillers hold the same, or a node handle where the variable
      accepts `node`;
    - enum and literal slots are LinkML's to check; their strings are not
      identifiers here, so a sentence that happens to contain a colon passes.
    """
    prefixes = prefixes or PrefixMap(schema)
    register = register or Register.load(schema.snapshot)
    selected = {prefixes.compact(term.get(key)) for term in (grounding or {}).get("selected_terms") or []
                for key in ("id", "iri") if term.get(key)}
    problems: list[IdentifierProblem] = []

    def term_problem(path: str, value: str, allowed: tuple[str, ...]) -> None:
        compact = prefixes.compact(value)
        prefix = prefixes.prefix(compact)
        if prefix is None:
            problems.append(IdentifierProblem(path, value, "not_an_identifier", "not a CURIE or IRI"))
        elif prefix == "TODO":
            return  # "lookup not done yet": allowed in every term slot and filler (D20)
        elif prefix not in prefixes.map:
            problems.append(IdentifierProblem(path, value, "undeclared_prefix",
                                              f"prefix {prefix} is not declared by WARP"))
        elif allowed and prefix not in allowed:
            problems.append(IdentifierProblem(path, value, "prefix_not_allowed",
                                              f"{prefix} is not one of {' '.join(allowed)}"))
        elif prefix in RECORD_PREFIXES and not allowed:
            return  # a record reference in a CURIE slot (CAMO's mediator_node_ids, comparator_node_id)
        elif prefix in LOCAL_PREFIXES:
            if compact not in register.terms:
                problems.append(IdentifierProblem(path, value, "unregistered_local_term",
                                                  "not in WARP's local term register"))
        elif "TODO" in compact.split(":", 1)[1].upper():
            problems.append(IdentifierProblem(path, value, "placeholder_under_real_prefix",
                                              "placeholders go under TODO:, never a real prefix"))
        elif compact not in selected:
            problems.append(IdentifierProblem(path, value, "unverified_term",
                                              "not selected from a retrieved record"))

    derived_lists = {v.name for v in schema.slots(root_class) if v.role == "derived"}         if schema.is_class(root_class) else set()
    for path, owner, view, value in schema.walk(fragment, root_class):
        if view is None or view.role == "derived" or path.split("[", 1)[0] in derived_lists:
            continue  # derived records are WARP's output, checked by WARP's own scripts
        values = value if isinstance(value, list) else [value]
        base = path
        for index, item in enumerate(values):
            if not isinstance(item, str):
                continue
            path = f"{base}[{index}]" if isinstance(value, list) else base
            if owner == "TemplateFiller" and view.name == "value":
                definition_path = path.rsplit(".fillers", 1)[0]
                allowed = _filler_prefixes(schema, fragment, definition_path, path)
                if HANDLE.match(item) or (item.startswith("node:") and "node" in allowed):
                    continue
                term_problem(path, item, allowed)
            elif view.kind == "reference":
                # any_of a class and an enum (a cost's object is a node or a
                # CostCategoryEnum value): an enum value is not a reference.
                if any(schema.is_enum(r) and item in schema.enum_values(r) for r in view.ranges):
                    continue
                if not (HANDLE.match(item) or prefixes.prefix(item) in RECORD_PREFIXES):
                    problems.append(IdentifierProblem(path, item, "reference_not_a_record",
                                                      f"{view.name} refers to a {view.reference_target}; "
                                                      "use a handle, not an ontology term"))
            elif view.identifier:
                continue  # a record's own id: assembly's to mint and check
            elif view.kind == "curie":
                term_problem(path, item, view.allowed_prefixes)
            elif view.kind == "literal" and set(view.ranges) & {"uriorcurie", "uri"} and \
                    (CURIE.match(item) and " " not in item):
                term_problem(path, item, view.allowed_prefixes)
    return problems


def _filler_prefixes(schema: Any, fragment: dict[str, Any], definition_path: str, path: str) -> tuple[str, ...]:
    """The allowed prefixes of the variable a filler fills."""
    definition = _resolve(fragment, definition_path)
    filler = _resolve(fragment, path.rsplit(".", 1)[0])
    template = schema.templates.get((definition or {}).get("template"))
    if not template or not isinstance(filler, dict):
        return ()
    for var in template.get("vars") or []:
        if var["name"] == filler.get("var"):
            return tuple(var.get("allowed_prefixes") or ())
    return ()


def _resolve(data: Any, path: str) -> Any:
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if part.startswith("["):
            index = int(part[1:-1])
            data = data[index] if isinstance(data, list) and index < len(data) else None
        else:
            data = data.get(part) if isinstance(data, dict) else None
    return data
