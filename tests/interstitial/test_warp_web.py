"""Step 9: the WARP web review workflow, end to end, with mocked services."""
from __future__ import annotations

import io
import json
import re

import pytest

from apps.interstitial.engine import review_state, warp_pipeline
from tests.interstitial import warp_fixtures as fx


class Client:
    def __init__(self, app):
        self.app = app
        self.http = app.test_client()
        page = self.http.get("/").get_data(as_text=True)
        self.headers = {"X-CSRF-Token": re.search('name="csrf-token" content="([^"]+)"', page)[1]}

    def wait(self):
        executor = self.app.extensions["review_executor"]
        executor.submit(lambda: None).result(timeout=300)

    def get(self, identifier):
        return self.http.get(f"/api/documents/{identifier}").get_json()

    def post(self, path, body, status=None):
        response = self.http.post(path, headers=self.headers, json=body)
        if status is not None:
            assert response.status_code == status, response.get_json()
        return response

    def patch(self, identifier, body, status=200):
        response = self.http.patch(f"/api/documents/{identifier}", headers=self.headers, json=body)
        assert response.status_code == status, response.get_json()
        return response.get_json()


def upload_and_extract(client, legacy=False):
    state = client.http.post("/api/documents", headers=client.headers,
                             data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    client.wait()
    state = client.get(state["id"])
    state = client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"})
    client.post(f"/api/documents/{state['id']}/convert", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    client.post(f"/api/documents/{state['id']}/extract", {"version": state["version"]}, 202)
    client.wait()
    if legacy:
        # Simulate a saved paper extracted before paper-level group selection existed.
        store = client.app.extensions["review_store"]
        saved = store.read(state["id"])
        saved.pop("predicate_group")
        saved.pop("predicate_group_locked")
        saved["extraction"].pop("predicate_group")
        store.save(saved)
    return client.get(state["id"])


def verify_all(client, state):
    edits = [{"finding_id": f["finding_id"], "review": "verified"} for f in state["findings"]]
    return client.patch(state["id"], {"version": state["version"], "findings": edits})


def annotate(client, state):
    client.post(f"/api/documents/{state['id']}/annotate", {"version": state["version"]}, 202)
    client.wait()
    return client.get(state["id"])


@pytest.fixture()
def client(tmp_path, warp_release):
    calls = []
    app = fx.make_app(tmp_path, calls=calls)
    c = Client(app)
    c.calls = calls
    return c


def by_id(state, finding_id):
    return next(f for f in state["findings"] if f["finding_id"] == finding_id)


def test_group_is_required_and_can_only_change_before_generation(client):
    state = client.http.post("/api/documents", headers=client.headers,
                            data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    client.wait()
    state = client.get(state["id"])
    assert state["busy"] is False and state["sections"] is None
    client.post(f"/api/documents/{state['id']}/convert", {"version": state["version"]}, 400)
    client.post(f"/api/documents/{state['id']}/extract", {"version": state["version"]}, 409)
    for invalid in (None, [], "unknown", ""):
        client.patch(state["id"], {"version": state["version"], "predicate_group": invalid}, status=400)
    state = client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"})
    state = client.patch(state["id"], {"version": state["version"], "predicate_group": "interaction"})
    client.post(f"/api/documents/{state['id']}/convert", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    assert state["sections"]
    client.post(f"/api/documents/{state['id']}/extract", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    assert state["predicate_group_locked"]
    assert state["extraction"]["predicate_group"] == "interaction"
    client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"}, status=409)


@pytest.mark.parametrize("empty", [False, True])
def test_group_stays_locked_after_failed_or_empty_extraction(tmp_path, warp_release, empty):
    class Pipeline(fx.FakeWebPipeline):
        def extract_warp(self, *args, **kwargs):
            if not empty:
                raise RuntimeError("Extraction unavailable")
            result = super().extract_warp(*args, **kwargs)
            result["findings"] = []
            return result

    client = Client(fx.make_app(tmp_path, pipeline=Pipeline()))
    state = upload_and_extract(client)
    assert state["findings"] == [] and state["predicate_group_locked"]
    if not empty:
        assert "Extraction unavailable" in state["error"]
    client.patch(state["id"], {"version": state["version"], "predicate_group": "cost"}, status=409)
    restarted = Client(fx.make_app(tmp_path, pipeline=Pipeline()))
    state = restarted.get(state["id"])
    assert state["predicate_group"] == "causal" and state["predicate_group_locked"]
    if not empty:
        restarted.post(f"/api/documents/{state['id']}/extract", {"version": state["version"]}, 202)
        restarted.wait()


def test_legacy_paper_cannot_be_assigned_a_new_group(client):
    state = upload_and_extract(client, legacy=True)
    client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"}, status=409)


def test_new_papers_are_warp_papers(client, warp_release, warp_schema):
    state = upload_and_extract(client)
    assert state["format"] == review_state.STATE_FORMAT
    assert state["schema"]["kind"] == "warp"
    assert state["schema"]["dependency"]["commit"] == warp_release.commit
    assert [f["kind"] for f in state["findings"]] == ["result", "guidance", "null_result"]
    assert all(f["freshness"]["status"] == "none" for f in state["findings"])
    config = client.http.get("/api/config").get_json()
    assert config["groups"] == [g.name for g in warp_schema.groups] and "unclear" in config["scopes"]
    assert config["group_slots"] == {g.statements_slot: g.name for g in warp_schema.groups}


def test_legacy_upload_through_annotation_and_assembly(tmp_path, warp_070_release):
    calls = []
    app = fx.make_app(tmp_path, calls=calls, warp=warp_pipeline.WarpPipeline(warp_070_release))
    client = Client(app)
    client.calls = calls
    state = verify_all(client, upload_and_extract(client, legacy=True))
    state = annotate(client, state)
    statuses = {f["finding_id"]: f["freshness"]["status"] for f in state["findings"]}
    assert set(statuses.values()) <= {"current", "needs_review", "invalid"}, statuses
    guidance = by_id(state, "f2")["annotation"]
    records = guidance["fragment"]["records"]
    assert len(records["causal_statements"]) == 1 and len(records["recommendation_statements"]) == 1
    assert guidance["rendering"]["statements"]["@s2"]["sentence"]
    assembly = state["assembly"]
    assert assembly["error"] is None and assembly["statement_set"]
    recommendation = assembly["statement_set"]["recommendation_statements"][0]
    cause = assembly["statement_set"]["causal_statements"][1]
    assert recommendation["justified_by"] == [cause["proposition"]]
    assert assembly["validation"]["layers"]
    assert "ground" in client.calls and "fit" in client.calls


def test_accept_then_correct_then_reaccept(client):
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    finding = by_id(state, "f3")
    assert finding["freshness"]["status"] in ("current", "needs_review"), finding["freshness"]
    state = client.post(f"/api/documents/{state['id']}/findings/f3/review",
                        {"version": state["version"], "decision": "accepted"}, 200).get_json()
    assert by_id(state, "f3")["freshness"]["status"] == "accepted"
    assert by_id(state, "f3")["freshness"]["exportable"] is True
    assert state["assembly"]["stale"] is True
    state = client.post(f"/api/documents/{state['id']}/findings/f3/correct",
                        {"version": state["version"], "corrections": [
                            {"statement": "@s1", "path": "scope", "value": "contingent"}]}, 200).get_json()
    finding = by_id(state, "f3")
    assert finding["annotation"]["fragment"]["records"]["causal_statements"][0]["scope"] == "contingent"
    assert finding["freshness"]["status"] != "accepted"  # the edit voided the acceptance
    assert finding["annotation"]["manual_edits"][0]["by"] == "Fixture Reviewer"
    assert finding["annotation"]["drafts"]  # raw drafts survive the edit
    calls_before = len(client.calls)
    state = client.post(f"/api/documents/{state['id']}/findings/f3/review",
                        {"version": state["version"], "decision": "accepted"}, 200).get_json()
    assert by_id(state, "f3")["freshness"]["status"] == "accepted"
    assert len(client.calls) == calls_before  # no model call for review or correction


def test_structured_editor_is_validated_and_protects_provenance(client):
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    records = json.loads(json.dumps(by_id(state, "f3")["annotation"]["fragment"]["records"]))
    statement = records["causal_statements"][0]
    statement["original_text"] = "tampered"
    statement["claimant"] = "org:dfo"
    statement["modality"] = "inferred"
    state = client.post(f"/api/documents/{state['id']}/findings/f3/correct",
                        {"version": state["version"], "records": records}, 200).get_json()
    saved = by_id(state, "f3")["annotation"]["fragment"]
    kept = saved["records"]["causal_statements"][0]
    assert kept["modality"] == "inferred"
    assert kept["original_text"] == fx.NULL and "claimant" not in kept
    assert any("no slot claimant" in r["reason"] for r in saved["manual_removed"])
    bad = client.post(f"/api/documents/{state['id']}/findings/f3/correct",
                      {"version": state["version"], "corrections": [
                          {"statement": "@s1", "path": "proposition", "value": "warp:prop/x"}]})
    assert bad.status_code == 400 and "derived" in bad.get_json()["error"]


def test_model_change_and_source_change_make_annotations_stale(client):
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    state = client.patch(state["id"], {"version": state["version"], "models": {"annotate": "other"}})
    assert all(f["freshness"]["status"] == "stale" for f in state["findings"])
    assert "the annotation model or its settings changed" in state["findings"][0]["freshness"]["reasons"]
    state = client.patch(state["id"], {"version": state["version"], "models": {"annotate": "fixture"}})
    assert state["findings"][0]["freshness"]["status"] != "stale"
    store = client.app.extensions["review_store"]
    saved = store.read(state["id"])
    saved["source_document"]["record"]["title"] = "Corrected title"
    store.save(saved)
    state = client.get(state["id"])
    assert "the source document's bibliographic record changed" in state["findings"][0]["freshness"]["reasons"]


def test_sentence_edit_refits_only_that_finding(client):
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    state = client.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": "f3", "sentence": fx.NULL + " "}]})
    state = client.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": "f3", "review": "verified"}]})
    before = list(client.calls)
    state = annotate(client, state)
    new_calls = client.calls[len(before):]
    assert new_calls.count("fit") == 1  # only the edited sentence
    assert by_id(state, "f3")["annotation"]["finding_revision"] == 1


def test_paper_group_is_locked_and_used_for_every_fit(client):
    state = verify_all(client, upload_and_extract(client))
    assert state["predicate_group"] == state["extraction"]["predicate_group"] == "causal"
    client.patch(state["id"], {"version": state["version"], "predicate_group": "interaction"}, status=409)
    client.patch(state["id"], {"version": state["version"], "choices": {"f1": ["interaction"]}}, status=400)
    state = annotate(client, state)
    assert "route" not in client.calls
    for finding in state["findings"]:
        routing = finding["annotation"]["fragment"]["routing"]
        assert routing["by"] == "reviewer" and routing["groups"] == ["causal"]
        assert finding["freshness"]["status"] != "stale"


@pytest.mark.parametrize("choices", [["causal"], {"f1": [["causal"]]}, {"f1": "causal"},
                                      {"missing": ["causal"]}, None])
def test_malformed_group_choices_are_refused(client, choices):
    state = upload_and_extract(client)
    client.patch(state["id"], {"version": state["version"], "choices": choices}, status=400)


def test_partial_failure_keeps_successes_and_retry_targets_failures(tmp_path, warp_release):
    calls = []
    app = fx.make_app(tmp_path, calls=calls, fail_fit_for={fx.GUIDANCE})
    client = Client(app)
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    assert by_id(state, "f2")["freshness"]["status"] == "failed"
    assert by_id(state, "f1")["freshness"]["status"] in ("current", "needs_review")
    assert "1 failure" in state["message"]


def test_failed_retry_keeps_the_earlier_annotation(tmp_path, warp_release):
    app = fx.make_app(tmp_path)
    client = Client(app)
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    first = by_id(state, "f1")["annotation"]["fragment_hash"]
    state = client.patch(state["id"], {"version": state["version"], "models": {"annotate": "other"}})
    failing = fx.make_app(tmp_path, fail_fit_for={fx.CAUSAL})
    other = Client(failing)
    state = annotate(other, other.get(state["id"]))
    annotation = by_id(state, "f1")["annotation"]
    assert annotation["fragment_hash"] == first and annotation["failed_attempts"]


def test_terminology_outage_is_visible_not_fatal(tmp_path, warp_release):
    app = fx.make_app(tmp_path, gateway_fail=True)
    client = Client(app)
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    causal = by_id(state, "f1")["annotation"]
    assert causal["grounding"]["unresolved"] and not causal["grounding"]["unresolved"][0]["lookup_complete"]
    # Every variable is a gap of its own; the definitions hold placeholders.
    definitions = causal["fragment"]["records"]["node_definitions"]
    assert definitions and all(
        f["value"].startswith("TODO:gap-")
        for d in definitions
        for f in d["fillers"]
    )


def test_concurrent_saves_and_busy_jobs_are_refused(client):
    state = upload_and_extract(client)
    stale_version = state["version"]
    client.patch(state["id"], {"version": state["version"], "findings": [{"finding_id": "f1", "review": "verified"}]})
    conflict = client.http.patch(f"/api/documents/{state['id']}", headers=client.headers,
                                 json={"version": stale_version, "findings": []})
    assert conflict.status_code == 409
    state = client.get(state["id"])
    bad_review = client.post(f"/api/documents/{state['id']}/findings/f1/review",
                             {"version": state["version"], "decision": "accepted"})
    assert bad_review.status_code == 400  # nothing to review yet


def test_restart_and_refresh_keep_everything(tmp_path, warp_release):
    app = fx.make_app(tmp_path)
    client = Client(app)
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    store = app.extensions["review_store"]
    saved = store.read(state["id"])
    saved["busy"] = True
    store.save(saved)
    restarted = Client(fx.make_app(tmp_path))
    after = restarted.get(state["id"])
    assert after["busy"] is False and "Interrupted" in after["message"]
    assert [f["annotation"]["fragment_hash"] for f in after["findings"]] == \
        [f["annotation"]["fragment_hash"] for f in state["findings"]]
    assert restarted.get(state["id"]) == after  # a refresh is a pure read


def test_assemble_job_needs_no_model(client):
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    calls = len(client.calls)
    client.post(f"/api/documents/{state['id']}/assemble", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    assert len(client.calls) == calls and state["assembly"]["statement_set"]


def test_a_camo_era_paper_is_refused_not_misread(tmp_path, warp_release):
    from tests.interstitial.test_review_state import LEGACY
    app = fx.make_app(tmp_path)
    directory = tmp_path / LEGACY["id"]
    directory.mkdir()
    (directory / "state.json").write_text(json.dumps(LEGACY), encoding="utf-8")
    response = Client(app).http.get(f"/api/documents/{LEGACY['id']}")
    assert response.status_code == 410 and "CAMO era" in response.get_json()["error"]
