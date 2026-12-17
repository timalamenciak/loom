"""Step 11: WARP vocabulary proposals. Offline: synthetic papers, no services."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml

from apps.interstitial.engine import warp_vocab as wv


def envelope(proposals=(), unresolved=(), obsolete=()):
    return {"format": "interstitial-annotation/1", "grounding": {
        "proposals": list(proposals), "unresolved": list(unresolved),
        "concepts": [{"concept": {"label": "dune height"}, "search": {"obsolete_dropped": list(obsolete)}}]}}


def proposal(identifier, label, target="EcoStatement.place", definition="A region of the coast."):
    return {"status": "draft", "review": "pending", "id": identifier, "kind": "concept", "label": label,
            "definition": definition, "broader": None, "target": target,
            "upstream": {"status": "not_checked"},
            "occurrences": [{"finding_id": "f1", "evidence_text": label}]}


def paper(directory: Path, name: str, findings, statement_set=None) -> Path:
    directory.mkdir(parents=True)
    state = {"format": "interstitial-review-state/2", "filename": name, "findings": [
        {"finding_id": f"f{i}", "annotation": annotation} for i, annotation in enumerate(findings, 1)],
        "assembly": {"statement_set": statement_set} if statement_set else None}
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return directory


@pytest.fixture()
def sources(tmp_path):
    one = paper(tmp_path / "a", "a.pdf", [
        envelope([proposal("wplace:outer-banks", "Outer Banks"),
                  proposal("wplace:northern-great-plains-2", "northern Great Plains")],
                 unresolved=[{"label": "hand pulling", "target": "template:intervention.action",
                              "why": "no record", "lookup_complete": True, "proposal": None},
                             {"label": "sand burial", "target": "template:x.process",
                              "why": "TS4NFDI down", "lookup_complete": False, "proposal": None}],
                 obsolete=["PATO:9000099"])],
        statement_set={"id": "warp:statementset/a", "causal_statements": [{
            "id": "warp:statement/a/f1-s1", "type": "CausalStatement", "subject": "node:x", "predicate": "causes",
            "object": "node:y", "place": ["TODO:place_dune_coast", "wplace:not-registered", "wplace:milk-river-drainage"]}]})
    two = paper(tmp_path / "b", "b.pdf", [envelope([proposal("wplace:outer-banks", "Outer Banks")])])
    return [one, two]


def items(entries, action):
    return [e for e in entries if e["action"] == action]


def test_collect_sorts_everything_into_what_it_needs(warp_schema, sources):
    entries = wv.collect(warp_schema, sources)
    local = items(entries, "local_concept")
    outer = next(e for e in local if e["id"] == "wplace:outer-banks")
    assert len(outer["occurrences"]) == 2  # one proposal, two papers
    assert any(e["id"] == "wplace:not-registered" for e in local)
    reuse = items(entries, "reuse")
    assert reuse[0]["id"] == "wplace:northern-great-plains"  # already in the register
    assert items(entries, "no_match")[0]["label"] == "hand pulling"
    assert items(entries, "lookup_incomplete")[0]["label"] == "sand burial"
    assert items(entries, "placeholder")[0]["id"] == "TODO:place_dune_coast"
    assert items(entries, "deprecated_in_use")[0]["id"] == "PATO:9000099"
    assert not any(e.get("id") == "wplace:milk-river-drainage" for e in entries)  # registered and active


def test_workspace_keeps_review_edits_for_unchanged_proposals(warp_schema, sources, tmp_path):
    workspace = tmp_path / "ws"
    wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    rows = list(csv.DictReader((workspace / "review.tsv").open(encoding="utf-8"), delimiter="\t"))
    outer = next(r for r in rows if r["id"] == "wplace:outer-banks")
    outer.update(decision="approve", definition="The barrier islands of North Carolina.")
    with (workspace / "review.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=wv.REVIEW_FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    result = wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    assert result["kept_edits"] >= 1
    again = {r["id"]: r for r in csv.DictReader((workspace / "review.tsv").open(encoding="utf-8"), delimiter="\t")}
    assert again["wplace:outer-banks"]["decision"] == "approve"
    assert again["wplace:outer-banks"]["definition"] == "The barrier islands of North Carolina."
    saved = yaml.safe_load((workspace / "proposals.yaml").read_text(encoding="utf-8"))
    assert saved["format"] == wv.FORMAT and saved["schema_source"]["commit"].startswith("e0c99fe")


def approve(workspace, identifier, **changes):
    rows = list(csv.DictReader((workspace / "review.tsv").open(encoding="utf-8"), delimiter="\t"))
    for row in rows:
        if row["id"] == identifier:
            row.update(decision="approve", **changes)
    with (workspace / "review.tsv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=wv.REVIEW_FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def test_apply_is_a_dry_run_unless_asked_and_follows_warps_register_rules(warp_schema, sources, tmp_path):
    workspace = tmp_path / "ws"
    wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    approve(workspace, "wplace:outer-banks", upstream_status="to_request")
    plan = wv.apply(warp_schema, workspace, tmp_path / "curation")
    assert plan["problems"] == ["wplace:outer-banks: upstream status to_request needs target"]
    approve(workspace, "wplace:outer-banks", upstream_status="to_request", upstream_target="Wikidata")
    plan = wv.apply(warp_schema, workspace, tmp_path / "curation")
    assert plan["approved"] == ["wplace:outer-banks"] and plan["written"] == []
    assert not (tmp_path / "curation").exists()  # dry run
    plan = wv.apply(warp_schema, workspace, tmp_path / "curation", write=True)
    written = yaml.safe_load((tmp_path / "curation" / "vocab" / "local" / "local-places.yaml").read_text(
        encoding="utf-8"))
    assert written["scheme"]["prefix"] == "wplace" and written["terms"][0] == {
        "id": "outer-banks", "label": "Outer Banks", "definition": "A region of the coast.",
        "upstream": {"status": "to_request", "target": "Wikidata"}}
    assert "acquire --revision" in plan["next"]


def test_apply_refuses_the_snapshot_promotion_and_duplicates(warp_schema, sources, tmp_path):
    workspace = tmp_path / "ws"
    wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    with pytest.raises(ValueError, match="immutable"):
        wv.apply(warp_schema, workspace, warp_schema.snapshot.root / "vocab")
    approve(workspace, "wplace:outer-banks", id="term:outer_banks")
    problems = wv.apply(warp_schema, workspace, tmp_path / "c")["problems"]
    assert any("never promoted to a class" in p for p in problems)
    approve(workspace, "term:outer_banks", id="wplace:milk-river-drainage")
    problems = wv.apply(warp_schema, workspace, tmp_path / "c")["problems"]
    assert any("duplicate IRI" in p for p in problems)


def test_nothing_but_drafts_can_be_applied(warp_schema, sources, tmp_path):
    workspace = tmp_path / "ws"
    wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    approve(workspace, "TODO:place_dune_coast")
    problems = wv.apply(warp_schema, workspace, tmp_path / "c")["problems"]
    assert any("placeholder item adds nothing" in p for p in problems)


class OfflineGateway:
    def __init__(self):
        self.queries = []

    def search(self, concept):
        self.queries.append(concept["label"])
        return {"candidates": [{"id": "ENVO:9000010", "label": "sand burial", "definition": "Burial by sand."}],
                "errors": []}


def test_lookup_completes_incomplete_searches_only(warp_schema, sources, tmp_path):
    workspace = tmp_path / "ws"
    wv.write_workspace(workspace, wv.collect(warp_schema, sources), warp_schema, sources)
    gateway = OfflineGateway()
    assert wv.lookup(warp_schema, workspace, gateway=gateway) == 1
    assert gateway.queries == ["sand burial"]
    saved = yaml.safe_load((workspace / "proposals.yaml").read_text(encoding="utf-8"))
    burial = next(p for p in saved["proposals"] if p.get("label") == "sand burial")
    assert burial["action"] == "lookup_complete" and burial["lookup"]["candidates"][0]["id"] == "ENVO:9000010"
