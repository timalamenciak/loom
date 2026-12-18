"""Assemble a paper's fragments into one StatementSet and derive (Step 7).

`assemble` is a pure function of the fragments, the paper's source record and
the snapshot: no model calls, deterministic, and re-run from scratch after any
edit, so a removed finding's records and references disappear with it.

Identity policy `warp-tool-identity/2` (records the tool creates; every
minted ID keeps its full identity inputs, and two different inputs minting
one ID is an error, never a silent merge). Records made from a finding carry
the annotation they were made in, so two annotators of one paper never mint
the same ID for different claims:

| record | ID | identity inputs |
|---|---|---|
| the article | `warp:doc/<paper>` | paper key |
| an author | `warp:agent/<paper>/author-<n>` | paper key, position (people are never merged by name) |
| the annotation model | `warp:agent/tool/<model>` | model name |
| a reviewer | `warp:agent/reviewer/<name>` | reviewer name as configured |
| an agent the source names | `warp:agent/<paper>/<name hash>` | paper key, normalized name |
| a statement | `warp:statement/<paper>/<annotation>/<finding>-s<n>` | paper, annotation, finding, position in the fragment |
| evidence line, contribution | `warp:el/...`, `warp:contrib/...` | its statement and position |
| study result | `warp:result/<paper>/<annotation>/<finding>-r<n>` | paper, annotation, finding, position |
| a node with a definition | `node:d-<hash>` | template, fillers (CURIEs), refinements, entity type, measured attribute, state qualifier, life stage |
| a node without one | `node:<paper>-<hash>` | paper key and the whole normalized node record |
| a site | `site:<paper>-<annotation>-<finding>-<n>` | paper, annotation, finding, handle (never merged by label) |
| a strategy's local node | `node:<paper>-<annotation>-<finding>-<n>` | paper, annotation, finding, handle (derive_strategies canonicalizes) |
| a criteria set | `crit:<paper>/<hash>` | paper, concept, issuer name, version |

`<paper>` is the DOI (lower-cased, `/` as `-`) when there is one, else
`upload-<first 12 of the paper id>`. `<annotation>` names who annotated it:
`p-<first 12 of the paper id>` for an interstitial paper (one per
assignment), or what the caller passes (the manual workflow's assignment).

Derivation reuses WARP's own scripts from the snapshot, in the order the
release declares (`WarpSchema.derivation_plan`), in the isolated worker: each
over the complete assembled set, with the set itself as the naming context for
a script that takes one. Links written as statement handles are then resolved
(`WarpSchema.link_slots`): a proposition link to the target statement's
derived proposition, a statement link to the target statement. A statement left
ungrouped by WARP (scope missing or unclear) is reported, not forced, and a
link that would need its proposition is removed with a reason.

Subsets: `include` limits the findings; a statement that links to a
statement outside the subset (or to one that does not exist) is excluded with
the reason, transitively. Unreferenced supporting records are then pruned.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from apps.warp.core import policy, warp_adapter, warp_fragment, warp_identifiers
from apps.warp.core.vocab_sources import normalize
from apps.warp.core.worker import warp_worker

ASSEMBLY_FORMAT = "warp-assembly/1"
IDENTITY_RULE = "warp-tool-identity/2"
NODE_STRUCTURE = (
    "entity_type",
    "measured_attribute",
    "state_or_change_qualifier",
    "life_stage",
    "life_stage_term",
)


class AssemblyError(RuntimeError):
    pass


def _hash(value: Any, length: int = 12) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:length]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-")


def annotation_key(state: dict[str, Any]) -> str:
    """The annotation segment of an interstitial paper's IDs: its own id."""
    return f"p-{str(state.get('id', 'paper'))[:12]}"


def paper_key(state: dict[str, Any]) -> str:
    doi = ((state.get("source_document") or {}).get("record") or {}).get("doi")
    return (
        _slug("doi-" + doi) if doi else f"upload-{str(state.get('id', 'paper'))[:12]}"
    )


@dataclass
class Identities:
    """Minted IDs with their full inputs. Same ID, different inputs: refused."""

    inputs: dict[str, Any] = field(default_factory=dict)
    collisions: list[dict[str, Any]] = field(default_factory=list)

    def mint(self, identifier: str, inputs: Any) -> str:
        known = self.inputs.get(identifier)
        if known is not None and known != inputs:
            self.collisions.append({"id": identifier, "first": known, "second": inputs})
            raise AssemblyError(
                f"{identifier} was minted from two different records: {known} / {inputs}"
            )
        self.inputs[identifier] = inputs
        return identifier


def _canonical_filler(value: str, prefixes: Any) -> str:
    return prefixes.compact(value) if prefixes else value


class Assembler:
    def __init__(
        self,
        schema: warp_adapter.WarpSchema,
        state: dict[str, Any],
        reviewer: str | None = None,
        annotation: str | None = None,
    ) -> None:
        self.schema, self.state = schema, state
        self.paper = paper_key(state)
        self.annotation = _slug(annotation) if annotation else annotation_key(state)
        self.prefixes = warp_identifiers.PrefixMap(schema)
        self.ids = Identities()
        self.reviewer = reviewer

    # --- ids ---------------------------------------------------------------------

    def scope(self, finding_id: str) -> dict[str, str]:
        """The identity inputs every record made from one finding shares."""
        return {
            "paper": self.paper,
            "annotation": self.annotation,
            "finding": finding_id,
        }

    def node_id(self, node: dict[str, Any], definition: dict[str, Any] | None) -> str:
        structure = {
            k: node.get(k) for k in NODE_STRUCTURE if node.get(k) not in (None, "")
        }
        if definition:
            inputs = {
                "template": definition["template"],
                "fillers": sorted(
                    [f["var"], _canonical_filler(f["value"], self.prefixes)]
                    for f in definition.get("fillers") or []
                ),
                "depth": definition.get("depth"),
                "season": definition.get("season"),
                **structure,
            }
            return self.ids.mint(f"node:d-{_hash(inputs)}", inputs)
        record = {
            k: (normalize(v) if isinstance(v, str) and k == "name" else v)
            for k, v in node.items()
            if k != "id"
        }
        inputs = {"paper": self.paper, "node": record}
        return self.ids.mint(f"node:{self.paper}-{_hash(inputs, 10)}", inputs)

    # --- assembly ------------------------------------------------------------------

    def assemble(
        self,
        fragments: dict[str, dict[str, Any]],
        *,
        model: str | None = None,
        person: dict[str, str] | None = None,
        accepted: Iterable[str] = (),
        include: Iterable[str] | None = None,
        studies: Iterable[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        """The StatementSet before derivation, plus what was excluded and why.

        The annotator is the model that made the fragments, or `person`
        (`{key, name}`, for a hand annotation)."""
        chosen = sorted(
            include if include is not None else fragments, key=_finding_order
        )
        source = warp_fragment.source_records(self.state)
        out: dict[str, list[dict[str, Any]]] = {}
        handle_map: dict[str, str] = (
            {}
        )  # "f1/@s1" -> statement id, "f1/node:h1" -> node id ...
        statement_finding: dict[str, str] = {}
        excluded: list[dict[str, Any]] = []
        # Paper-level records.
        doc_id = self.ids.mint(f"warp:doc/{self.paper}", {"paper": self.paper})
        document = {**source["document"], "id": doc_id}
        authors = {
            a["id"]: {
                **a,
                "id": self.ids.mint(
                    f"warp:agent/{self.paper}/author-{n}",
                    {"paper": self.paper, "author": n},
                ),
            }
            for n, a in enumerate(source["authors"], 1)
        }
        if person:
            annotator_id = self.ids.mint(
                f"warp:agent/person/{_slug(person['key'])}", {"person": person["key"]}
            )
            annotator = {
                **warp_fragment.person_agent(person["key"], person["name"]),
                "id": annotator_id,
            }
        else:
            annotator_id = self.ids.mint(
                f"warp:agent/tool/{_slug(model or 'unknown-model')}",
                {"model": model or "unknown model"},
            )
            annotator = {
                **warp_fragment.annotator_agent({"model": model}),
                "id": annotator_id,
            }
        paper_handles = {
            "@source": doc_id,
            "@annotator": annotator_id,
            **{h: a["id"] for h, a in authors.items()},
        }
        study_list = list(studies or ())
        out["documents"] = [document]
        out["agents"] = list(authors.values()) + [annotator]
        reviewer_id: str | None = None
        if self.reviewer and (
            set(accepted) or any(s.get("_verified") for s in study_list)
        ):
            # The person who accepted annotations or verified studies; named as configured.
            reviewer_id = self.ids.mint(
                f"warp:agent/reviewer/{_slug(self.reviewer)}",
                {"reviewer": self.reviewer},
            )
            out["agents"].append(
                {
                    "id": reviewer_id,
                    "type": "EcoAgent",
                    "name": self.reviewer,
                    "subtype": "person",
                }
            )
        study_seq = 0
        if study_list and self.schema.is_class(policy.STUDY_CLASS):
            study_handles: dict[str, str] = {}
            for raw_study in study_list:
                study_seq += 1
                handle = str(raw_study.get("id") or f"@study-{study_seq}")
                sid = self.ids.mint(
                    f"warp:study/{self.paper}/s{study_seq}",
                    {"paper": self.paper, "study": handle, "n": study_seq},
                )
                study_handles[handle] = sid
            for raw_study in study_list:
                handle = str(raw_study.get("id") or "")
                sid = study_handles.get(handle) or next(iter(study_handles.values()))
                verified = bool(raw_study.get("_verified"))
                created_at = str(raw_study.get("_created") or warp_fragment.now())
                study_model = raw_study.get("_model")
                clean = {
                    k: v
                    for k, v in raw_study.items()
                    if not k.startswith("_") and k != "id"
                }
                rewritten = _rewrite(clean, {**paper_handles, **study_handles}, "study")
                rewritten["id"] = sid
                rewritten["type"] = policy.STUDY_CLASS
                rewritten["reportedIn"] = [doc_id]
                contribs: list[dict[str, Any]] = []
                base = sid.replace("warp:study/", "study-")
                if study_model:
                    model_agent_id = self.ids.mint(
                        f"warp:agent/tool/{_slug(str(study_model))}",
                        {"model": str(study_model)},
                    )
                    if model_agent_id not in {a["id"] for a in out["agents"]}:
                        out["agents"].append(
                            {
                                **warp_fragment.annotator_agent(
                                    {"model": str(study_model)}
                                ),
                                "id": model_agent_id,
                            }
                        )
                    contribs.append(
                        {
                            "id": f"warp:contrib/{base}-draft",
                            "type": "EcoContribution",
                            "role": "annotator",
                            "contributor": model_agent_id,
                            "date": created_at[:10],
                        }
                    )
                else:
                    contribs.append(
                        {
                            "id": f"warp:contrib/{base}-annotation",
                            "type": "EcoContribution",
                            "role": "annotator",
                            "contributor": annotator_id,
                            "date": created_at[:10],
                        }
                    )
                if verified and reviewer_id:
                    contribs.append(
                        {
                            "id": f"warp:contrib/{base}-review",
                            "type": "EcoContribution",
                            "role": "reviewer",
                            "contributor": reviewer_id,
                            "date": created_at[:10],
                        }
                    )
                rewritten["recordMetadata"] = {
                    "dateRecordCreated": created_at,
                    "contributions": contribs,
                }
                out.setdefault("studies", []).append(rewritten)
        for finding_id in chosen:
            fragment = fragments[finding_id]
            records = fragment["records"]
            local = dict(paper_handles)
            definitions = {d["node"]: d for d in records.get("node_definitions") or []}
            strategy_nodes = {
                s["node"] for s in records.get("strategy_definitions") or []
            }
            for node in records.get("nodes") or []:
                handle = node["id"]
                if handle.startswith("site:"):
                    new = self.ids.mint(
                        f"site:{self.paper}-{self.annotation}-{finding_id}-"
                        f"{handle.split(':h', 1)[-1]}",
                        {**self.scope(finding_id), "handle": handle},
                    )
                elif handle in strategy_nodes:
                    new = self.ids.mint(
                        f"node:{self.paper}-{self.annotation}-{finding_id}-"
                        f"{handle.split(':h', 1)[-1]}",
                        {**self.scope(finding_id), "handle": handle},
                    )
                else:
                    new = self.node_id(node, definitions.get(handle))
                local[handle] = new
                if new not in {n["id"] for n in out.get("nodes", [])}:
                    out.setdefault("nodes", []).append({**node, "id": new})
            for definition in records.get("node_definitions") or []:
                node = local[definition["node"]]
                if node not in {d["node"] for d in out.get("node_definitions", [])}:
                    fillers = [
                        {**f, "value": _canonical_filler(f["value"], self.prefixes)}
                        for f in definition.get("fillers") or []
                    ]
                    out.setdefault("node_definitions", []).append(
                        {**definition, "node": node, "fillers": fillers}
                    )
            for agent in records.get("agents") or []:
                inputs = {"paper": self.paper, "name": normalize(agent.get("name", ""))}
                new = self.ids.mint(
                    f"warp:agent/{self.paper}/{_hash(inputs, 8)}", inputs
                )
                local[agent["id"]] = new
                if new not in {a["id"] for a in out["agents"]}:
                    out["agents"].append({**agent, "id": new})
            if fragment.get("cited"):
                cited = fragment["cited"]
                inputs = {
                    "paper": self.paper,
                    "cited": normalize(cited.get("source") or ""),
                }
                local["@cited-1"] = self.ids.mint(
                    f"warp:agent/{self.paper}/cited-{_hash(inputs, 8)}", inputs
                )
                local["@cited-source"] = self.ids.mint(
                    f"warp:doc/{self.paper}/cited-{_hash(inputs, 8)}", inputs
                )
                if local["@cited-1"] not in {a["id"] for a in out["agents"]}:
                    out["agents"].append(
                        {
                            "id": local["@cited-1"],
                            "type": "EcoAgent",
                            "agent_kind": "researcher",
                            "name": cited.get("source")
                            or "authors cited by the source",
                        }
                    )
            for document_record in records.get("documents") or []:
                minted = local.get(document_record["id"])
                if minted and minted not in {d["id"] for d in out["documents"]}:
                    out["documents"].append({**document_record, "id": minted})
            for criteria in records.get("criteria_sets") or []:
                issuer: dict[str, Any] = next(
                    (
                        a
                        for a in records.get("agents") or []
                        if a["id"] == criteria.get("issued_by")
                    ),
                    {},
                )
                inputs = {
                    "paper": self.paper,
                    "concept": criteria.get("operationalizes"),
                    "issuer": normalize(issuer.get("name", "")),
                    "version": criteria.get("version"),
                }
                local[criteria["id"]] = self.ids.mint(
                    f"crit:{self.paper}/{_hash(inputs, 10)}", inputs
                )
            for n, result in enumerate(records.get("study_results") or [], 1):
                local[result["id"]] = self.ids.mint(
                    f"warp:result/{self.paper}/{self.annotation}/{finding_id}-r{n}",
                    {**self.scope(finding_id), "n": n},
                )
            for study in records.get("studies") or []:
                study_seq += 1
                handle = study["id"]
                local[handle] = self.ids.mint(
                    f"warp:study/{self.paper}/s{study_seq}",
                    {**self.scope(finding_id), "study": handle, "n": study_seq},
                )
            for group in self.schema.groups:
                for statement in records.get(group.statements_slot) or []:
                    handle = statement["id"]
                    new = self.ids.mint(
                        f"warp:statement/{self.paper}/{self.annotation}/"
                        f"{finding_id}-{handle.lstrip('@')}",
                        {**self.scope(finding_id), "handle": handle},
                    )
                    local[handle] = new
                    handle_map[f"{finding_id}/{handle}"] = new
                    statement_finding[new] = finding_id
            # Rewrite this fragment's records with final IDs, then file them.
            for collection in self.schema.supporting:
                if collection.class_name == policy.AGENT_CLASS:
                    continue  # agents were filed above, deduplicated by name
                key = collection.name
                for record in records.get(key) or []:
                    rewritten = _rewrite(record, local, finding_id)
                    # One record per identity: two findings may name one set.
                    if not collection.node_keyed and rewritten.get("id") in {
                        c.get("id") for c in out.get(key, [])
                    }:
                        continue
                    if (
                        collection.class_name == policy.STUDY_CLASS
                        and "recordMetadata" not in rewritten
                    ):
                        base = str(rewritten["id"]).replace("warp:study/", "study-")
                        created_at = warp_fragment.now()
                        rewritten["recordMetadata"] = {
                            "dateRecordCreated": created_at,
                            "contributions": [
                                {
                                    "id": f"warp:contrib/{base}-annotation",
                                    "type": "EcoContribution",
                                    "role": "annotator",
                                    "contributor": annotator_id,
                                    "date": created_at[:10],
                                }
                            ],
                        }
                    out.setdefault(key, []).append(rewritten)
            for group in self.schema.groups:
                for statement in records.get(group.statements_slot) or []:
                    rewritten = _rewrite(statement, local, finding_id)
                    self._finish_statement(
                        rewritten, finding_id, statement["id"], accepted
                    )
                    out.setdefault(group.statements_slot, []).append(rewritten)
        # Links: statement handles to statement IDs, across findings.
        all_statements = [
            s for g in self.schema.groups for s in out.get(g.statements_slot, [])
        ]
        for statement in all_statements:
            for slot in self.schema.link_slots:
                if slot in statement:
                    statement[slot] = [
                        handle_map.get(
                            _qualify(v, statement_finding[statement["id"]]), v
                        )
                        for v in statement[slot]
                    ]
        # Dependency closure: drop statements that cite something not here.
        present = {s["id"] for s in all_statements}
        changed = True
        while changed:
            changed = False
            for group in self.schema.groups:
                kept = []
                for statement in out.get(group.statements_slot, []):
                    missing = [
                        v
                        for slot in self.schema.link_slots
                        for v in statement.get(slot, [])
                        if v not in present
                    ]
                    if missing:
                        excluded.append(
                            {
                                "statement": statement["id"],
                                "finding_id": statement_finding[statement["id"]],
                                "reason": "it cites "
                                + ", ".join(missing)
                                + ", which is not in this assembly (not selected, "
                                "not export-ready, or removed)",
                            }
                        )
                        present.discard(statement["id"])
                        changed = True
                    else:
                        kept.append(statement)
                out[group.statements_slot] = kept
        statement_set = {
            "id": f"warp:statementset/{self.paper}",
            "profile_version": self.schema.version,
            **_prune(out, self.schema),
        }
        return {
            "statement_set": statement_set,
            "excluded": excluded,
            "included": chosen,
            "statement_findings": statement_finding,
            "identities": self.ids.inputs,
        }

    def _finish_statement(
        self,
        statement: dict[str, Any],
        finding_id: str,
        handle: str,
        accepted: Iterable[str],
    ) -> None:
        base = statement["id"].replace("warp:statement/", "")
        for n, contribution in enumerate(statement.get("contributions") or [], 1):
            contribution["id"] = f"warp:contrib/{base}-author-{n}"
        metadata = statement.get("recordMetadata") or {}
        for contribution in metadata.get("contributions") or []:
            contribution["id"] = f"warp:contrib/{base}-annotation"
        if finding_id in set(accepted) and self.reviewer:
            reviewer = self.ids.mint(
                f"warp:agent/reviewer/{_slug(self.reviewer)}",
                {"reviewer": self.reviewer},
            )
            metadata.setdefault("contributions", []).append(
                {
                    "id": f"warp:contrib/{base}-review",
                    "type": "EcoContribution",
                    "role": "reviewer",
                    "contributor": reviewer,
                }
            )
        for k, line in enumerate(statement.get("hasEvidenceLines") or [], 1):
            line["id"] = f"warp:el/{base}-el{k}"
            for contribution in line.get("contributions") or []:
                contribution["id"] = f"warp:contrib/{base}-el{k}-assessment"


def _finding_order(finding_id: str) -> tuple[int, str]:
    digits = re.sub(r"\D", "", finding_id)
    return (int(digits) if digits else 0, finding_id)


def _qualify(value: str, finding_id: str) -> str:
    return (
        value if "/" in value or not value.startswith("@") else f"{finding_id}/{value}"
    )


def _rewrite(value: Any, local: dict[str, str], finding_id: str) -> Any:
    """Replace handles with final IDs; leave other strings alone."""
    if isinstance(value, dict):
        return {k: _rewrite(v, local, finding_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite(v, local, finding_id) for v in value]
    if isinstance(value, str) and value in local:
        return local[value]
    return value


def _references(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for v in value.values():
            found |= _references(v)
    elif isinstance(value, list):
        for v in value:
            found |= _references(v)
    elif isinstance(value, str):
        found.add(value)
    return found


def _prune(
    out: dict[str, list[dict[str, Any]]], schema: warp_adapter.WarpSchema
) -> dict[str, Any]:
    """Drop supporting records nothing refers to (after exclusions).

    Reachability starts at the statements and the supporting records a group
    brings (study results, criteria sets...); nodes, agents and documents are
    kept only while something refers to them. A definition keyed by its node
    (of a node, site or strategy) counts only once its node is reached (a
    definition does not keep its own node alive), and then what the definition
    refers to (a filler naming another node, a strategy's actions) is reached
    too. Collections come out in the schema's StatementSet order.
    """
    statements = [s for g in schema.groups for s in out.get(g.statements_slot, [])]
    roots = [
        c
        for c in schema.collections
        if not c.node_keyed and c.class_name not in policy.KEPT_IF_REFERENCED
    ]
    used = _references(statements)
    for collection in roots:
        used |= _references(out.get(collection.name, []))
    definitions = [
        d for c in schema.collections if c.node_keyed for d in out.get(c.name, [])
    ]
    while True:
        grown = used | {
            ref for d in definitions if d["node"] in used for ref in _references(d)
        }
        if grown == used:
            break
        used = grown
    for collection in schema.collections:
        key = collection.key
        out[collection.name] = [
            r for r in out.get(collection.name, []) if r.get(key) in used
        ]
    order = [
        name
        for name in schema.induced("StatementSet")
        if name in {c.name for c in schema.collections}
        or name in {g.statements_slot for g in schema.groups}
    ]
    return {key: out[key] for key in order if out.get(key)}


# --- derivation --------------------------------------------------------------------------


def derive(
    schema: warp_adapter.WarpSchema,
    statement_set: dict[str, Any],
    workdir: Path | None = None,
) -> dict[str, Any]:
    """WARP's derivation sequence over one assembled set, in the snapshot's worker."""
    worker = warp_worker.worker_for(schema.snapshot)
    with tempfile.TemporaryDirectory(dir=workdir) as temporary:
        source = Path(temporary) / "assembled.yaml"
        target = Path(temporary) / "assembled.derived.yaml"
        source.write_text(
            yaml.safe_dump(statement_set, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        plan = schema.derivation_plan.scripts
        runs: list[warp_worker.ScriptResult] = []
        for script in plan:
            argv: list[str | Path] = [target if runs else source, target]
            if schema.takes_names(script):
                argv += ["--names", target]
            runs.append(worker.run(script, argv))
            if not runs[-1].ok:
                break
        log = [
            {"script": r.script, "exit": r.exit, "stdout": r.stdout, "stderr": r.stderr}
            for r in runs
        ]
        if not all(r.ok for r in runs) or len(runs) < len(plan):
            raise AssemblyError(
                "WARP derivation failed: "
                + "; ".join(
                    f"{r.script} exit {r.exit}: {r.stderr.strip()[-400:]}"
                    for r in runs
                    if not r.ok
                )
            )
        derived = yaml.safe_load(target.read_text(encoding="utf-8"))
    return {"statement_set": derived, "log": log}


def resolve_links(
    schema: warp_adapter.WarpSchema, derived: dict[str, Any]
) -> list[dict[str, Any]]:
    """Statement-ID links to the records WARP derived; in place. Returns removals."""
    statements = {
        s["id"]: s for g in schema.groups for s in derived.get(g.statements_slot) or []
    }
    removed = []
    for statement in statements.values():
        for slot, target_kind in schema.link_slots.items():
            if slot not in statement:
                continue
            resolved = []
            for value in statement[slot]:
                target = statements.get(value)
                if target_kind == "statement" and target:
                    resolved.append(value)
                elif (
                    target_kind == "proposition"
                    and target
                    and target.get("proposition")
                ):
                    resolved.append(target["proposition"])
                else:
                    removed.append(
                        {
                            "statement": statement["id"],
                            "slot": slot,
                            "target": value,
                            "reason": (
                                "the cited statement has no derived proposition "
                                "(its scope is missing or unclear)"
                                if target
                                else "the cited statement is not in the set"
                            ),
                        }
                    )
            if resolved:
                statement[slot] = sorted(dict.fromkeys(resolved))
            else:
                statement.pop(slot)
    return removed


def ungrouped(
    schema: warp_adapter.WarpSchema, derived: dict[str, Any]
) -> list[dict[str, Any]]:
    out = []
    for group in schema.groups:
        if group.derived_by:
            continue
        for statement in derived.get(group.statements_slot) or []:
            if not statement.get("proposition"):
                out.append(
                    {
                        "statement": statement["id"],
                        "group": group.name,
                        "scope": statement.get("scope"),
                        "reason": "scope missing or unclear: WARP leaves it ungrouped",
                    }
                )
    return out


def build(
    schema: warp_adapter.WarpSchema,
    state: dict[str, Any],
    fragments: dict[str, dict[str, Any]],
    *,
    model: str | None = None,
    person: dict[str, str] | None = None,
    accepted: Iterable[str] = (),
    include: Iterable[str] | None = None,
    reviewer: str | None = None,
    workdir: Path | None = None,
    annotation: str | None = None,
    studies: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Assemble, derive and resolve: the paper-level assembly record."""
    study_list = list(studies or ())
    assembled = Assembler(schema, state, reviewer, annotation).assemble(
        fragments,
        model=model,
        person=person,
        accepted=accepted,
        include=include,
        studies=study_list,
    )
    derived = derive(schema, assembled["statement_set"], workdir)
    final = derived["statement_set"]
    removed_links = resolve_links(schema, final)
    inputs = {
        "fragments": {
            f: fragments[f].get("fragment_hash") or _hash(fragments[f], 64)
            for f in assembled["included"]
        },
        **({"studies": _hash(study_list, 64)} if study_list else {}),
        "dependency": schema.snapshot.manifest.get("files_sha256"),
        "rule": IDENTITY_RULE,
        "model": model,
        **({"person": person} if person else {}),
        "accepted": sorted(accepted),
        "reviewer": reviewer,
    }
    return {
        "format": ASSEMBLY_FORMAT,
        "identity_rule": IDENTITY_RULE,
        "rule_versions": schema.snapshot.manifest.get("rule_versions"),
        "inputs_hash": _hash(inputs, 64),
        "included": assembled["included"],
        "excluded": assembled["excluded"],
        "removed_links": removed_links,
        "ungrouped": ungrouped(schema, final),
        "statement_findings": assembled["statement_findings"],
        "identities": assembled["identities"],
        "derivation": derived["log"],
        "statement_set": final,
    }
