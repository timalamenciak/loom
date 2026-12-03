"""TS4NFDI retrieval and evidence-grounded reconciliation for web annotation."""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from apps.interstitial.engine import schema_test_support as support
from apps.interstitial.engine import vocab_prompts
from apps.interstitial.engine.vocab_helper import guard_decision
from apps.interstitial.engine.vocab_sources import (
    ROUTES,
    HttpCache,
    LookupError,
    digest,
    normalize,
    rank,
    write_json,
)

VERSION = "camo-ts4nfdi/1"
GATEWAY = "https://terminology.services.base4nfdi.de/api-gateway"


def strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return strings(value.get("value", []))
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return []


class Gateway:
    def __init__(self, directory, prefixes, terms):
        self.http = HttpCache(directory)
        self.prefixes = prefixes
        self.local = [{"id": identifier, **term, "provider": "ecoskos",
                       "synonyms": term.get("synonyms", "").split("|")}
                      for identifier, term in terms.items()]

    def get(self, url):
        payload = self.http.get(url)
        try:
            if isinstance(payload, list) and not payload:
                # The gateway answers 200 with [] when a backend holds nothing for
                # the request. It carries no backend status either, so it is still
                # not evidence of absence, but it is not a malformed payload.
                raise LookupError("TS4NFDI returned no records and no backend status: " + url)
            if not isinstance(payload, dict) or not isinstance(payload.get("collection"), list):
                raise LookupError("Unexpected TS4NFDI response format")
            databases = payload.get("responseConfig", {}).get("databases")
            if not databases or any(str(db.get("statusCode")) != "200" for db in databases):
                raise LookupError("TS4NFDI reported incomplete backend responses: " +
                                  json.dumps([db for db in databases or [] if str(db.get("statusCode")) != "200"]
                                             or "missing backend response metadata", ensure_ascii=False))
        except LookupError:
            # A partial federated response must not become a permanent cached success.
            (self.http.directory / (digest(url) + ".json")).unlink(missing_ok=True)
            raise
        return payload["collection"]

    def normalize_term(self, term):
        iri = term.get("iri") or term.get("@id")
        if not isinstance(iri, str) or not iri.startswith(("http://", "https://")):
            return None
        identifier = iri
        for prefix, namespace in sorted(self.prefixes.items(), key=lambda pair: -len(str(pair[1]))):
            if isinstance(namespace, str) and iri.startswith(namespace):
                identifier = prefix + ":" + iri[len(namespace):]
                break
        label = " ".join(strings(term.get("label")))
        if not label:
            return None
        return {"id": identifier, "iri": iri, "label": label,
                "definition": " ".join(strings(term.get("descriptions"))),
                "synonyms": strings(term.get("synonyms")),
                "obsolete": term.get("obsolete") in (True, "true", "True", 1),
                "provider": "ts4nfdi", "source_name": term.get("source_name"),
                "source": term.get("source"), "ontology": term.get("ontology"),
                "version": term.get("version"), "source_url": term.get("source_url")}

    def search(self, concept):
        candidates, errors, searched = {}, [], []
        queries = list(dict.fromkeys([concept["label"], *concept.get("synonyms", [])]))[:3]
        for term in self.local:
            if max(rank(q, term["label"], term["synonyms"]) for q in queries) >= .3:
                candidates[term["id"]] = term
        external = {}
        for query in queries:
            url = GATEWAY + "/search?" + urlencode({"query": query, "showResponseConfiguration": "true"})
            searched.append({"provider": "ts4nfdi", "query": query, "url": url})
            try:
                for raw in self.get(url):
                    term = self.normalize_term(raw)
                    if term and not term["obsolete"]:
                        previous = external.get(term["id"])
                        if previous is None or (not previous["definition"] and term["definition"]):
                            external[term["id"]] = term
            except LookupError as exc:
                errors.append(str(exc))
        routes = ROUTES.get(concept["kind"], [])
        ranked = sorted(external.values(), key=lambda term: (
            str(term.get("ontology", "")).lower() in routes,
            max(rank(q, term["label"], term["synonyms"]) for q in queries)), reverse=True)
        # Fetch the actual records, not just ranked search snippets, before reconciliation.
        for term in ranked[:8]:
            if not term["ontology"] or not term["source_name"]:
                continue
            url = (GATEWAY + "/artefacts/" + quote(term["ontology"], safe="") +
                   "/resources/classes/" + quote(term["iri"], safe="") + "?" +
                   urlencode({"database": term["source_name"], "showResponseConfiguration": "true"}))
            try:
                records = [self.normalize_term(raw) for raw in self.get(url)]
                record = next((r for r in records if r and r["iri"] == term["iri"]), None)
                if not record or record["obsolete"]:
                    raise LookupError("No active TS4NFDI detail record for " + term["iri"])
                record["retrieval_url"] = url
                candidates[record["id"]] = record
            except LookupError as exc:
                errors.append(str(exc))
        return {"candidates": list(candidates.values()), "errors": errors, "searched": searched,
                "candidate_limit": 8, "external_hits": len(external)}


def patterned_slots(raw):
    """Slot name -> the patterns its schema definitions allow.

    A semantically correct term can still be one the slot will not accept:
    `dose.unit` is restricted to QUDT and UO, so NERC's "Number per square
    metre" matches the concept and fails validation. The concept already names
    its slot, so the constraint is checkable before the term is ever offered to
    the fit stage.

    Only slots whose every definition carries a pattern are constrained. `id`
    is patterned on ParameterOption alone, and a slot that is free elsewhere
    must not be narrowed by one class that happens to share its name.
    """
    definitions = {}
    for class_definition in (raw.get("classes") or {}).values():
        for name, slot in ((class_definition or {}).get("attributes") or {}).items():
            if isinstance(slot, dict):
                definitions.setdefault(name, []).append(slot.get("pattern"))
    return {name: sorted(set(patterns)) for name, patterns in definitions.items()
            if all(patterns)}


class Grounder:
    def __init__(self, directory, caller, profile, camo, vocab, schema_digest, progress=lambda _: None):
        self.directory = Path(directory) / "grounding"
        self.caller, self.profile = caller, profile
        self.digest, self.progress = schema_digest, progress
        self.gateway = Gateway(self.directory / "http_cache", camo.raw.get("prefixes", {}), vocab.terms)
        self.slot_patterns = patterned_slots(camo.raw)

    def slot_refuses(self, concept, term):
        """Whether the concept's own slot would reject this identifier.

        normalize_term has already turned every IRI with a declared prefix into
        its CURIE, so the stored id is the form the fit stage would write.
        """
        patterns = self.slot_patterns.get(str(concept.get("slot", "")).split(".")[-1])
        return bool(patterns) and not any(re.fullmatch(p, term["id"]) for p in patterns)

    def call(self, step, system, data, schema):
        system = support.with_output_schema(system, schema)
        user = json.dumps(data, ensure_ascii=False)
        key = digest({"version": VERSION, "model": self.profile, "system": system, "user": user})
        path = self.directory / "model_cache" / (key + ".json")
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        payload, info = self.caller.call(step, system, user, schema, "ontology grounding")
        result = {"payload": payload, "call": info}
        write_json(path, result)
        return result

    def ground(self, finding):
        self.gateway.http.log = []
        self.progress("Identifying ontology concepts in " + finding["finding_id"] + ".")
        extraction = self.call("vocab_concepts", vocab_prompts.DECOMPOSE +
            "\nExtract concepts from the reviewed sentence only; do not restore removed concepts. "
            "Also include ontology-valued unit and context terms when present.\n" + self.digest,
            {"sentence": finding["sentence"]}, vocab_prompts.DECOMPOSE_SCHEMA)
        entries, selected, warnings, pending = [], {}, [], []
        for concept in extraction["payload"]["concepts"]:
            evidence = normalize(concept["evidence_text"])
            if not evidence or evidence not in normalize(finding["sentence"]):
                warnings.append("Ungrounded concept held: " + concept["label"])
                entries.append({"concept": concept, "decision": {"action": "hold"},
                                "problems": ["Evidence is not in the reviewed sentence"]})
                continue
            self.progress("Searching TS4NFDI for " + concept["label"] + ".")
            search = self.gateway.search(concept)
            pending.append({"concept": concept, "search": search})
        decisions, reconciliation_call = {}, {}
        if pending:
            self.progress("Reconciling retrieved ontology terms for " + finding["finding_id"] + ".")
            decision_schema = vocab_prompts.obj({"decisions": {"type": "array", "items":
                vocab_prompts.obj({"item_id": vocab_prompts.TEXT, "decision": vocab_prompts.DECISION_SCHEMA})}})
            response = self.call("vocab_reconcile", vocab_prompts.RECONCILE +
                "\nThis is annotation, not vocabulary publication. Use hold instead of new. "
                "A missing definition is not proof of equivalence. For taxa, an exact scientific "
                "name in an appropriate taxonomy may establish identity. Taxa MAY and SHOULD "
                "match retrieved taxonomy records (prefer NCBITaxon when appropriate); only "
                "creating new EcoSKOS taxa is forbidden. Do not hold a taxon merely because it "
                "is a taxon. Prefer appropriate "
                "domain ontologies. Do not select an unrelated concept on label similarity alone. "
                "Return exactly one decision per item_id, using only that item's candidates.",
                {"items": [{"item_id": str(i), **item} for i, item in enumerate(pending)]}, decision_schema)
            rows = response["payload"]["decisions"]
            decisions = {row["item_id"]: row["decision"] for row in rows}
            if len(rows) != len(pending) or set(decisions) != {str(i) for i in range(len(pending))}:
                raise ValueError("Ontology reconciliation returned missing, duplicate or unknown item IDs")
            reconciliation_call = response["call"]
        for i, item in enumerate(pending):
            concept, search = item["concept"], item["search"]
            decision, problems = guard_decision(concept, decisions[str(i)], search)
            if decision["action"] == "new":
                decision["action"] = "hold"
                problems.append("New vocabulary terms require separate review")
            if decision["action"] in ("match", "reuse", "synonym"):
                target = next(t for t in search["candidates"] if t["id"] == decision["target_id"])
                if not target.get("definition") and concept["kind"] != "taxon":
                    decision["action"] = "hold"
                    problems.append("No retrieved definition to establish semantic equivalence")
                elif self.slot_refuses(concept, target):
                    # Holding keeps the identifier out of selected_terms, so the
                    # fit stage cannot use it and falls back to the free-text
                    # slot the schema points at for exactly this case.
                    decision["action"] = "hold"
                    problems.append(f"{target['id']} is not a form {concept['slot']} accepts: " +
                                    ", ".join(self.slot_patterns[concept["slot"].split(".")[-1]]))
                else:
                    selected[target["id"]] = target
            if decision["action"] == "hold":
                warnings.append("Unresolved concept: " + concept["label"])
            warnings.extend(search["errors"])
            entries.append({"concept": concept, "search": search, "decision": decision,
                            "problems": problems})
        if not entries:
            warnings.append("No ontology concepts were identified; review terminology manually.")
        result = {"version": VERSION, "gateway": GATEWAY,
                "status": "needs_review" if warnings else "complete",
                "warnings": warnings, "concepts": entries, "selected_terms": list(selected.values()),
                "retrievals": list(self.gateway.http.log), "extraction_call": extraction["call"],
                "reconciliation_call": reconciliation_call}
        write_json(self.directory / "audits" / (digest({"finding_id": finding["finding_id"],
                   "sentence": finding["sentence"]}) + ".json"), result)
        return result


def check_identifiers(record, grounding):
    """Reject ontology identifiers not selected from retrieved active records."""
    allowed = {value for term in grounding["selected_terms"]
               for value in (term["id"], term.get("iri")) if value}
    problems = []

    def visit(value, path="", key=""):
        if isinstance(value, dict):
            for name, item in value.items():
                visit(item, path + "." + name, name)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                visit(item, f"{path}[{i}]", key)
        elif isinstance(value, str) and key not in {"id", "subject", "object"}:
            if re.fullmatch(r"(?:https?://\S+|[A-Za-z][A-Za-z0-9_.-]*:[^\s]+)", value) and value not in allowed:
                problems.append(path + " = " + value)
    visit(record)
    return problems
