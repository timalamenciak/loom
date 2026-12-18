"""The review workflow without Flask: what a second host (Loom) relies on."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from apps.interstitial.engine import paper_store, review_service
from tests.interstitial import warp_fixtures as fx

LOOM_ROOT = Path(__file__).resolve().parents[2]


def test_the_service_imports_no_web_framework():
    # Nor Django: the engine stays framework-free, so Loom's views, its worker
    # and the management command all drive one definition of the workflow.
    code = ("import sys; "
            "import apps.interstitial.engine.review_service, apps.interstitial.engine.paper_store; "
            "found = sorted(m for m in sys.modules if m.split('.')[0] in "
            "('flask', 'werkzeug', 'django')); assert not found, found")
    subprocess.run([sys.executable, "-c", code], cwd=LOOM_ROOT, check=True)


def test_file_store_refuses_identifiers_that_cannot_be_papers(tmp_path):
    store = paper_store.FileStore(tmp_path)
    for bad in ("../etc", "ABC", "0" * 31, None):
        with pytest.raises(paper_store.PaperNotFound):
            store.directory(bad)
    with pytest.raises(paper_store.PaperNotFound):
        store.read("0" * 32)


def make_service(tmp_path, warp_release):
    """A host with no web layer: jobs run inline, as soon as they are submitted."""
    from apps.interstitial.engine import warp_pipeline
    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML, encoding="utf-8")
    holder = {}
    service = review_service.ReviewService(
        config=review_service.load_models(models), store=paper_store.FileStore(tmp_path / "papers"),
        engine=fx.FakeWebPipeline(), warp=warp_pipeline.WarpPipeline(warp_release),
        submit=lambda identifier, step, profile: holder["service"].work(identifier, step, profile),
        caller_factory=lambda profile, step: fx.mock_caller(set(), []),
        gateway_factory=lambda directory: fx.FakeGateway(False),
        parser_factory=fx.FixtureParser, reviewer="Default Reviewer")
    holder["service"] = service
    return service


def test_requests_and_jobs_run_without_flask_and_record_who_acted(tmp_path, warp_release):
    service = make_service(tmp_path, warp_release)
    with pytest.raises(review_service.ServiceError) as refused:
        service.upload("x.pdf", b"not a pdf")
    assert refused.value.status == 400

    state = service.upload("dune.pdf", b"%PDF-1.4\nfixture")
    identifier = state["id"]
    state = service.update(identifier, {"version": state["version"], "predicate_group": "causal"})
    state = service.start(identifier, "convert", {"version": state["version"]})
    state = service.document(identifier)
    assert state["sections"] and not state["busy"]
    service.start(identifier, "extract", {"version": state["version"]})
    state = service.document(identifier)
    assert state["findings"] and not state["busy"]

    first = state["findings"][0]["finding_id"]
    state = service.update(identifier, {"version": state["version"], "findings": [
        {"finding_id": first, "review": "verified"}]}, by="A. Annotator")
    finding = next(f for f in state["findings"] if f["finding_id"] == first)
    assert finding["review"] == "verified"
    assert finding["revisions"][-1]["by"] == "A. Annotator"

    with pytest.raises(review_service.ServiceError) as stale:
        service.update(identifier, {"version": state["version"] - 1, "findings": []})
    assert stale.value.status == 409
    with pytest.raises(review_service.ServiceError) as missing:
        service.document("f" * 32)
    assert (missing.value.status, missing.value.message) == (404, None)

    download = service.download(identifier, "full")
    assert download.filename.endswith(".warp.review.yaml") and download.data


class _Release:
    """A stand-in WARP release: only its commit and groups matter here."""

    def __init__(self, commit, groups):
        from types import SimpleNamespace

        self.commit = commit
        self.judge_prompts = SimpleNamespace(version="judge-prompts/test")
        self.schema = SimpleNamespace(
            groups=[SimpleNamespace(name=g, statements_slot=f"{g}_list") for g in groups],
            enum_values=lambda name: [])

    def provenance(self):
        return {"commit": self.commit}

    def context(self, state, profile):
        return None


def test_each_paper_uses_the_release_it_was_made_against(tmp_path):
    old, new = _Release("a" * 40, ["causal"]), _Release("b" * 40, ["causal", "pollination"])
    asked = []

    def warp_for(commit):
        asked.append(commit)
        return {old.commit: old, new.commit: new}.get(commit)

    models = tmp_path / "models.yaml"
    models.write_text(fx.MODELS_YAML, encoding="utf-8")
    service = review_service.ReviewService(
        config=review_service.load_models(models), store=paper_store.FileStore(tmp_path / "p"),
        engine=fx.FakeWebPipeline(), warp=old, warp_for=warp_for, submit=lambda *a: None)

    on_new = service.upload("a.pdf", b"%PDF-1.4\n", commit=new.commit)
    on_default = service.upload("b.pdf", b"%PDF-1.4\n")
    assert on_new["schema"]["dependency"]["commit"] == new.commit
    assert on_default["schema"]["dependency"]["commit"] == old.commit
    # A group only the newer release has is open to its paper alone.
    service.update(on_new["id"], {"version": on_new["version"], "predicate_group": "pollination"})
    with pytest.raises(review_service.ServiceError, match="valid predicate group"):
        service.update(on_default["id"], {"version": on_default["version"],
                                          "predicate_group": "pollination"})
    assert service.settings(new.commit)["groups"] == ["causal", "pollination"]
    assert asked and set(asked) == {new.commit}  # the default never goes through warp_for

    # A release that can no longer be loaded refuses work on its papers.
    gone = service.upload("c.pdf", b"%PDF-1.4\n", commit=new.commit)
    service.warp_for = lambda commit: None
    with pytest.raises(review_service.ServiceError) as refused:
        service.start(gone["id"], "convert", {"version": gone["version"]})
    assert refused.value.status == 400
