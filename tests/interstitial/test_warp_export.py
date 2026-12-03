"""Step 10: WARP exports and CLI parity. Offline, mocked services."""
from __future__ import annotations

import json
import shutil

import pytest
import yaml

from apps.interstitial.engine import warp_export, warp_pipeline
from apps.interstitial.engine.research import warp_cli
from tests.interstitial import warp_fixtures as fx
from tests.interstitial.test_warp_web import (
    Client,
    annotate,
    by_id,
    upload_and_extract,
    verify_all,
)


@pytest.fixture(scope="module")
def pipeline(warp_release):
    return warp_pipeline.WarpPipeline(warp_release)


@pytest.fixture()
def annotated(tmp_path, warp_release):
    app = fx.make_app(tmp_path / "web")
    client = Client(app)
    state = annotate(client, verify_all(client, upload_and_extract(client, legacy=True)))
    return client, state


def download(client, identifier, variant):
    return client.http.get(f"/api/documents/{identifier}/download?variant={variant}")


def accept(client, state, finding_id):
    return client.post(f"/api/documents/{state['id']}/findings/{finding_id}/review",
                       {"version": state["version"], "decision": "accepted"}, 200).get_json()


def test_statement_set_needs_accepted_annotations_but_the_bundle_does_not(annotated):
    client, state = annotated
    refused = download(client, state["id"], "schema")
    assert refused.status_code == 409 and "no annotation is accepted" in refused.get_json()["error"]
    bundle = yaml.safe_load(download(client, state["id"], "full").data)
    assert bundle["format"] == warp_export.BUNDLE_FORMAT
    assert bundle["statement_set_export"] is None and "Nothing to export" in bundle["statement_set_refused"]
    assert all(f["annotation"]["drafts"] for f in bundle["findings"])  # drafts are never lost
    assert {f["export_decision"].split(":")[0] for f in bundle["findings"]} == {"not exported"}


def test_exported_statement_set_is_valid_attributed_and_consumable(annotated, pipeline, tmp_path):
    client, state = annotated
    for finding_id in ("f1", "f3"):
        state = accept(client, state, finding_id)
    response = download(client, state["id"], "schema")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].endswith("dune.warp.statements.yaml")
    data = yaml.safe_load(response.data)
    assert data["id"].startswith("warp:statementset/") and "format" not in data  # no envelope
    statements = data["causal_statements"]
    assert {s["id"].rsplit("/", 1)[-1] for s in statements} == {"f1-s1", "f3-s1"}  # f2 not accepted
    for statement in statements:
        roles = {c["role"] for c in statement["recordMetadata"]["contributions"]}
        assert roles == {"annotator", "reviewer"}
        assert {c["role"] for c in statement["contributions"]} == {"author"}
    # Directly consumable by released WARP tools: the snapshot's own scripts.
    path = tmp_path / "export.yaml"
    path.write_bytes(response.data)
    from apps.interstitial.engine import warp_worker
    worker = warp_worker.worker_for(pipeline.snapshot)
    for script in ("check_statements", "check_refs", "check_values", "check_cost", "check_tolerance",
                   "check_sites"):
        assert worker.run(script, [path]).ok, script
    assert pipeline.schema.validate(data)[0] is True
    assert worker.run("render_statements", [path, "--check"]).ok


def test_exclusions_are_explained_in_the_bundle(annotated):
    client, state = annotated
    state = accept(client, state, "f2")
    bundle = yaml.safe_load(download(client, state["id"], "full").data)
    decisions = {f["finding_id"]: f["export_decision"] for f in bundle["findings"]}
    assert decisions["f2"] == "in the StatementSet"
    assert decisions["f1"].startswith("not exported: current")
    export = bundle["statement_set_export"]
    assert export["validation"]["valid"] is True and export["identity_rule"] == "warp-tool-identity/1"
    assert bundle["dependency"]["commit"] == "130d694d9247c6bc7679411303f5933f1572160c"
    assert bundle["source_document"]["fields_without_a_warp_slot"]["journal"]["value"] == "Journal of Fixtures"


def test_stale_and_invalid_annotations_are_excluded(annotated):
    client, state = annotated
    state = accept(client, state, "f1")
    state = accept(client, state, "f3")
    store = client.app.extensions["review_store"]
    saved = store.read(state["id"])
    saved["findings"][2]["sentence"] += " (edited)"
    saved["findings"][2]["revision"] += 1
    store.save(saved)
    data = yaml.safe_load(download(client, state["id"], "schema").data)
    assert [s["id"].rsplit("/", 1)[-1] for s in data["causal_statements"]] == ["f1-s1"]
    bundle = yaml.safe_load(download(client, state["id"], "full").data)
    assert by_id({"findings": bundle["findings"]}, "f3")["freshness"]["status"] == "stale"


def test_an_invalid_payload_is_refused_with_its_reasons(annotated, pipeline):
    client, state = annotated
    state = accept(client, state, "f1")
    saved = client.app.extensions["review_store"].read(state["id"])
    # Damage the accepted fragment and make every stored record claim it is
    # still valid and accepted: the export must not trust stored validation.
    from apps.interstitial.engine import review_state
    envelope = saved["findings"][0]["annotation"]
    envelope["fragment"]["records"]["causal_statements"][0]["predicate"] = "not_a_predicate"
    envelope["fragment_hash"] = review_state.digest(envelope["fragment"])
    for key in ("validation", "grounding", "rendering", "review"):
        envelope[key]["fragment_hash"] = envelope["fragment_hash"]
    profile = yaml.safe_load(fx.MODELS_YAML)["models"]["fixture"]
    assert review_state.freshness(saved, saved["findings"][0], pipeline.context(saved, profile))["status"] == "accepted"
    with pytest.raises(warp_export.ExportError) as info:
        warp_export.statement_export(pipeline, saved, profile=profile)
    assert info.value.reasons and any("not_a_predicate" in r for r in info.value.reasons)


# --- CLI ------------------------------------------------------------------------------

def test_cli_and_web_produce_the_same_statement_set(annotated, tmp_path, capsys):
    client, state = annotated
    state = accept(client, state, "f2")
    state = accept(client, state, "f3")
    web = yaml.safe_load(download(client, state["id"], "schema").data)
    paper = tmp_path / "web" / state["id"]
    assert warp_cli.main(["export", str(paper), "--out", str(tmp_path / "cli"),
                          "--reviewer", "Fixture Reviewer"]) == 0
    cli = yaml.safe_load((tmp_path / "cli" / "dune.warp.statements.yaml").read_text(encoding="utf-8"))
    assert cli == web
    bundle = yaml.safe_load((tmp_path / "cli" / "dune.warp.review.yaml").read_text(encoding="utf-8"))
    web_bundle = yaml.safe_load(download(client, state["id"], "full").data)
    for one in (bundle, web_bundle):
        one.pop("exported_at")
    assert bundle["findings"] == web_bundle["findings"]
    assert bundle["statement_set_export"]["statement_set"] == web_bundle["statement_set_export"]["statement_set"]


def test_cli_workflow_on_a_paper_directory(annotated, tmp_path, capsys):
    client, state = annotated
    paper = tmp_path / "copy" / state["id"]
    shutil.copytree(tmp_path / "web" / state["id"], paper)
    saved = json.loads((paper / "state.json").read_text(encoding="utf-8"))
    for finding in saved["findings"]:
        finding.update(review="pending", annotation=None)
    (paper / "state.json").write_text(json.dumps(saved), encoding="utf-8")
    assert warp_cli.main(["verify", str(paper), "--all-exact"]) == 0
    assert warp_cli.main(["fit", str(paper), "--mock"]) == 0
    out = capsys.readouterr().out
    assert "f1" in out and "verified" in out
    assert warp_cli.main(["fit", str(paper), "--mock"]) == 0
    assert "Nothing to fit" in capsys.readouterr().out  # current annotations are not refitted
    assert warp_cli.main(["export", str(paper), "--out", str(tmp_path / "out")]) == 1  # nothing accepted
    assert (tmp_path / "out" / "dune.warp.review.yaml").is_file()
    assert warp_cli.main(["accept", str(paper), "--finding", "f1", "--mock"]) == 0
    assert warp_cli.main(["validate", str(paper), "--accepted-only"]) == 0
    assert warp_cli.main(["export", str(paper), "--out", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "dune.warp.statements.yaml").is_file()


def test_cli_report_keeps_the_states_apart(annotated, tmp_path, capsys):
    client, state = annotated
    paper = tmp_path / "web" / state["id"]
    warp_cli.main(["report", str(paper)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:6] == ["finding", "sentence", "response", "fit", "valid", "annotation"]
    f1 = lines[1].split()
    assert f1[1] == "verified" and f1[2] == "ok" and f1[5] in ("current", "needs_review")


def test_cli_refuses_a_legacy_paper(tmp_path):
    from tests.interstitial.test_review_state import LEGACY
    paper = tmp_path / LEGACY["id"]
    paper.mkdir()
    (paper / "state.json").write_text(json.dumps(LEGACY), encoding="utf-8")
    with pytest.raises(SystemExit, match="legacy CAMO paper"):
        warp_cli.main(["report", str(paper)])


def test_fit_run_on_a_schema_test_run_directory(tmp_path, warp_release, capsys):
    run = tmp_path / "run"
    (run / "papers").mkdir(parents=True)
    findings = [{"finding_id": "f1", "sentence": fx.NULL, "kind": "null_result",
                 "source_span": {"section": "results", "text": fx.NULL}, "checks": {"excluded": None}},
                {"finding_id": "f2", "sentence": "Out of scope.", "kind": "result",
                 "source_span": {"section": "abstract", "text": "Out of scope."},
                 "checks": {"excluded": "section_not_in_scope (abstract)"}}]
    (run / "papers" / "paper1.findings.json").write_text(json.dumps({"citation": "Fixture", "findings": findings}),
                                                         encoding="utf-8")
    assert warp_cli.main(["fit-run", str(run), "--mock"]) == 0
    fits = json.loads((run / "papers" / "paper1.warp_fits.json").read_text(encoding="utf-8"))
    assert list(fits["fits"]) == ["f1"] and fits["fits"]["f1"]["sentence_status"] == "unreviewed"
    report = json.loads((run / "warp_report.json").read_text(encoding="utf-8"))
    assert report["summary"]["findings"] == 1 and "causal" in report["summary"]["by_group"]
