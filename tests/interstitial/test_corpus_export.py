"""The JSONL corpus: usable on its own, and honest about what it is missing.

Two halves. The first exports hand-built papers and reads the result back with
nothing but `json`, which is the whole point of the format. The second drives
the real interface on offline fixtures, so the corpus a reviewer would actually
produce is the one being checked.
"""
from __future__ import annotations

import copy
import hashlib
import json

import pytest

from apps.interstitial.engine import corpus, corpus_align, corpus_export
from apps.interstitial.engine import corpus_text as ct
from apps.interstitial.engine import review_state as rs
from tests.interstitial.test_corpus import (
    ARTICLE,
    CAUSAL,
    live_extraction,
    state_for,
    write_paper,
)
from tests.interstitial.test_warp_web import by_id


@pytest.fixture()
def papers(tmp_path):
    first = write_paper(tmp_path / "one")
    state = state_for(first, extraction=live_extraction())
    corpus.register_extraction(state, first)
    state["findings"][0]["review"] = "verified"
    corpus.log_revision(state["findings"][0], action="verified", agent="human", by="T. Reviewer",
                        status="accepted", at="2026-11-20T12:00:00+00:00")
    return [(state, first)]


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --- the dataset ---------------------------------------------------------------------------

def test_the_export_is_one_file_per_record_type_plus_a_manifest(papers, tmp_path):
    out = tmp_path / "corpus"
    manifest = corpus_export.write(papers, out)
    assert sorted(path.name for path in out.iterdir()) == sorted(
        ["README.md", "manifest.json"] + [name for _, name in corpus_export.FILES])
    assert manifest["format"] == corpus_export.MANIFEST_FORMAT
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8")) == manifest
    for entry in manifest["files"]:
        path = out / entry["file"]
        assert len(read_jsonl(path)) == entry["lines"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"]
        assert path.stat().st_size == entry["bytes"]


def test_the_manifest_names_every_version_and_vocabulary(papers, tmp_path):
    manifest = corpus_export.write(papers, tmp_path / "corpus")
    versions = manifest["versions"]
    assert versions["corpus"] == corpus.CORPUS_FORMAT
    assert versions["text"] == ct.TEXT_VERSION
    assert versions["review_state"] == rs.STATE_FORMAT
    assert versions["annotation_envelope"] == rs.ANNOTATION_FORMAT
    assert versions["freshness_rule"] == rs.FRESHNESS_RULE
    assert versions["records"]["interstitial_sentence"] == corpus.SENTENCE_FORMAT
    assert manifest["vocabularies"]["coverage_status"] == list(corpus.COVERAGE_STATUSES)
    assert manifest["vocabularies"]["revision_agents"] == list(corpus.AGENTS) + [None]
    assert manifest["options"]["include_text"] is True


def test_offsets_resolve_against_the_export_alone(papers, tmp_path):
    """The test a researcher would run before trusting the corpus."""
    out = tmp_path / "corpus"
    corpus_export.write(papers, out)
    documents = {d["text_id"]: d for d in read_jsonl(out / "documents.jsonl")}
    for document in documents.values():
        content = document["text"]["content"]
        assert hashlib.sha256(content.encode("utf-8")).hexdigest() == document["text"]["sha256"]
        assert len(content) == document["text"]["characters"]
    for passage in read_jsonl(out / "passages.jsonl"):
        content = documents[passage["text_id"]]["text"]["content"]
        assert content[passage["start"]:passage["end"]] == passage["text"]
        assert ct.text_sha256(passage["text"]) == passage["text_sha256"]
    for row in read_jsonl(out / "coverage.jsonl"):
        content = documents[row["text_id"]]["text"]["content"]
        assert ct.text_sha256(content[row["start"]:row["end"]]) == row["text_sha256"]


def test_a_sentence_joins_to_its_passages_and_its_annotation_by_id(papers, tmp_path):
    out = tmp_path / "corpus"
    corpus_export.write(papers, out)
    passages = {p["passage_id"] for p in read_jsonl(out / "passages.jsonl")}
    runs = {r["run_id"] for r in read_jsonl(out / "extraction_runs.jsonl")}
    sentences = read_jsonl(out / "interstitial_sentences.jsonl")
    assert sentences
    for sentence in sentences:
        assert set(sentence["passage_ids"]) <= passages
        assert sentence["run_id"] in runs
        assert sentence["sentence_id"].startswith("isent:")
    coverage = read_jsonl(out / "coverage.jsonl")
    yielded = [row for row in coverage if row["status"] == "yielded"]
    known = {sentence["sentence_id"] for sentence in sentences}
    for row in yielded:
        assert set(row["sentence_ids"]) <= known


def test_the_text_can_be_left_out_and_the_manifest_says_so(papers, tmp_path):
    manifest = corpus_export.write(papers, tmp_path / "corpus", include_text=False)
    assert manifest["options"]["include_text"] is False
    document = read_jsonl(tmp_path / "corpus" / "documents.jsonl")[0]
    assert "content" not in document["text"] and document["text"]["sha256"]


def test_statistics_count_the_many_to_many_and_the_coverage(tmp_path):
    directory = write_paper(tmp_path / "shared")
    state = state_for(directory, extraction=live_extraction())
    # Both sentences quote the same passage, and one of them quotes two.
    state["findings"][1]["source_span"] = {"section": "results", "text": CAUSAL}
    state["findings"][1]["source_spans"] = [
        {"section": "methods", "text": "Six of the twelve plots were fenced to exclude deer."}]
    corpus.register_extraction(state, directory)
    manifest = corpus_export.write([(state, directory)], tmp_path / "corpus")
    statistics = manifest["statistics"]
    assert statistics["many_to_many"]["passages_cited_by_more_than_one_sentence"] == 1
    assert statistics["many_to_many"]["sentences_citing_more_than_one_passage"] == 1
    assert statistics["documents"] == 1 and statistics["canonical_texts"] == 1
    assert statistics["interstitial_sentences"] == 2
    assert statistics["passages_verbatim"] == statistics["passages"]
    assert statistics["coverage"]["by_status"]["confirmed_absent"] == 0
    assert statistics["by_revision_agent"]["llm"] == 2


def test_the_same_pdf_converted_two_ways_is_one_document_and_two_texts(tmp_path):
    """Offsets belong to a text, so two conversions cannot share one record."""
    other = ARTICLE.replace("## Methods", "### Methods")
    first = write_paper(tmp_path / "a")
    second = write_paper(tmp_path / "b", markdown=other)
    one = state_for(first, extraction=live_extraction())
    two = state_for(second, extraction=live_extraction())
    two["sections"] = None          # its section list no longer matches, which is reported
    corpus.register_extraction(one, first)
    corpus.register_extraction(two, second)
    manifest = corpus_export.write([(one, first), (two, second)], tmp_path / "corpus")
    documents = read_jsonl(tmp_path / "corpus" / "documents.jsonl")
    assert len({d["doc_id"] for d in documents}) == 1
    assert len({d["text_id"] for d in documents}) == 2
    assert manifest["statistics"]["documents"] == 1
    assert manifest["statistics"]["canonical_texts"] == 2
    assert any("section list" in gap for document in documents for gap in document["gaps"])


def test_a_historical_paper_is_exported_with_its_gaps_not_with_invented_provenance(tmp_path):
    directory = write_paper(tmp_path / "old")
    state = state_for(directory, extraction={"prompt_version": "warp-mode/2#extract",
                                             "model": {"model": "gemma4:31b"}})
    state["findings"][0].update(sentence="Edited long ago.", revision=3, review="verified")
    corpus.backfill(state, directory)
    manifest = corpus_export.write([(state, directory)], tmp_path / "corpus")
    assert manifest["statistics"]["extraction_runs_reconstructed"] == 1
    assert manifest["statistics"]["sentences_with_complete_provenance"] == 0
    run = read_jsonl(tmp_path / "corpus" / "extraction_runs.jsonl")[0]
    assert run["reconstructed"] and run["started_at"] is None and run["prompt"]["system"] is None
    sentence = read_jsonl(tmp_path / "corpus" / "interstitial_sentences.jsonl")[0]
    assert sentence["provenance_complete"] is False and sentence["gaps"]
    assert sentence["run_reconstructed"] is True
    undated = [entry for entry in sentence["revisions"] if entry["agent"] is None]
    assert undated and all(entry["at"] is None for entry in undated)


def test_the_stream_is_the_same_records_with_a_manifest_first(papers, tmp_path):
    lines = [json.loads(line) for line in corpus_export.dumps(papers).decode("utf-8").splitlines()]
    assert lines[0]["record_type"] == "manifest"
    assert lines[0]["format"] == corpus_export.MANIFEST_FORMAT
    assert all("record_type" in line for line in lines)
    kinds = [line["record_type"] for line in lines[1:]]
    assert kinds[0] == "documents" and "interstitial_sentences" in kinds
    corpus_export.write(papers, tmp_path / "corpus")
    written = {name: len(read_jsonl(tmp_path / "corpus" / filename))
               for name, filename in corpus_export.FILES}
    for name, count in written.items():
        assert kinds.count(name) == count


def test_exporting_never_changes_the_papers(papers, tmp_path):
    state, directory = papers[0]
    before = copy.deepcopy(state)
    corpus_export.write(papers, tmp_path / "corpus")
    corpus_export.dumps(papers)
    assert state == before


# --- from the command line ---------------------------------------------------------------------

def test_the_cli_exports_a_paper_it_has_not_migrated(papers, tmp_path, capsys):
    """`corpus` backfills in memory, so exporting never writes to a paper."""
    from apps.interstitial.engine.research import warp_cli
    state, directory = papers[0]
    saved = (directory / "state.json")
    saved.write_text(json.dumps({k: v for k, v in state.items() if k != "corpus"}, indent=2),
                     encoding="utf-8")
    before = saved.read_bytes()
    out = tmp_path / "cli-corpus"
    args = warp_cli.parse_args(["corpus", str(directory), "--out", str(out), "--note", "for a paper"])
    assert warp_cli.cmd_corpus(args, None) == 0
    assert saved.read_bytes() == before
    printed = capsys.readouterr().out
    assert "interstitial sentence(s)" in printed and "coverage:" in printed
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["note"] == "for a paper"
    assert manifest["statistics"]["interstitial_sentences"] == len(state["findings"])
    assert read_jsonl(out / "interstitial_sentences.jsonl")


def test_the_cli_lists_coverage_and_records_a_confirmed_absence(papers, tmp_path, capsys):
    from apps.interstitial.engine.research import warp_cli
    state, directory = papers[0]
    (directory / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    args = warp_cli.parse_args(["cover", str(directory), "--list", "no_findings_reported"])
    assert warp_cli.cmd_cover(args, None) == 0
    listed = capsys.readouterr().out
    assert "no_findings_reported" in listed and "paragraph(s)" in listed
    unit = next(line.split()[0] for line in listed.splitlines()
                if "no_findings_reported" in line)
    args = warp_cli.parse_args(["cover", str(directory), "--status", "confirmed_absent",
                                "--unit", unit, "--reviewer", "T. Reviewer"])
    assert warp_cli.cmd_cover(args, None) == 0
    assert "recorded as confirmed_absent" in capsys.readouterr().out
    reloaded = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    assert reloaded["corpus"]["coverage"][unit]["by"] == "T. Reviewer"
    # A status the reviewer may not assert is refused by the parser itself.
    with pytest.raises(SystemExit):
        warp_cli.parse_args(["cover", str(directory), "--status", "yielded", "--unit", unit])


# --- through the interface -------------------------------------------------------------------

@pytest.fixture()
def reviewed(tmp_path, warp_release):
    from tests.interstitial import warp_fixtures as fx
    from tests.interstitial.test_warp_web import Client, upload_and_extract, verify_all
    client = Client(fx.make_app(tmp_path / "web"))
    return client, verify_all(client, upload_and_extract(client))


def test_a_converted_paper_has_a_corpus_identity_before_any_model_call(tmp_path, warp_release):
    import io

    from tests.interstitial import warp_fixtures as fx
    from tests.interstitial.test_warp_web import Client
    client = Client(fx.make_app(tmp_path / "web"))
    state = client.http.post("/api/documents", headers=client.headers,
                             data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    client.wait()
    state = client.get(state["id"])
    state = client.patch(state["id"], {"version": state["version"], "predicate_group": "causal"})
    client.post(f"/api/documents/{state['id']}/convert", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    document = state["corpus"]["document"]
    assert document["doc_id"].startswith("doc:") and document["text"]["sha256"]
    assert document["doi"] == "10.9999/fixture.dune"
    assert document["structure"]["sections"] == 4
    assert state["corpus"]["runs"] == [] and state["corpus"]["passages"] == {}


def test_extraction_records_a_run_and_locates_every_quotation(reviewed):
    client, state = reviewed
    run = state["corpus"]["runs"][0]
    assert run["kind"] == "extraction" and not run["reconstructed"]
    assert run["gaps"] == [] and run["prompt"]["system"]
    assert run["generation"]["model"] == "fixture-model"
    assert run["produced"] == [f["finding_id"] for f in state["findings"]]
    passages = state["corpus"]["passages"]
    # One quoted passage per finding, plus the ones the alignment pass cites:
    # an alignment may quote a sentence the extraction never did.
    quoted = {pid for finding in state["findings"] for pid in finding["passage_ids"]}
    assert len(quoted) == len(state["findings"]) <= len(passages)
    for finding in state["findings"]:
        assert len(finding["passage_ids"]) == 1
        assert finding["run_id"] == run["run_id"]
        assert passages[finding["passage_ids"][0]]["resolution"]["verbatim"] is True


def test_the_interface_records_who_edited_a_sentence_and_who_verified_it(reviewed):
    client, state = reviewed
    finding = state["findings"][0]
    assert [entry["action"] for entry in finding["revisions"]] == ["verified"]
    assert finding["revisions"][0]["agent"] == "human"
    assert finding["revisions"][0]["by"] == "Fixture Reviewer"
    state = client.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": finding["finding_id"], "sentence": "A reviewer's wording."}]})
    edited = next(f for f in state["findings"] if f["finding_id"] == finding["finding_id"])
    assert [entry["action"] for entry in edited["revisions"]] == ["verified", "corrected"]
    correction = edited["revisions"][-1]
    assert correction["before"] == finding["sentence"]
    assert correction["after"] == "A reviewer's wording."
    assert correction["agent"] == "human" and correction["status"] == "corrected"
    assert edited["original_sentence"] == finding["original_sentence"]


def test_the_corpus_downloads_as_jsonl_with_its_manifest(reviewed):
    client, state = reviewed
    response = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"].endswith("dune.corpus.jsonl")
    lines = [json.loads(line) for line in response.data.decode("utf-8").splitlines()]
    manifest = lines[0]
    assert manifest["record_type"] == "manifest"
    assert manifest["statistics"]["interstitial_sentences"] == len(state["findings"])
    assert manifest["statistics"]["sentences_with_complete_provenance"] == len(state["findings"])
    document = next(line for line in lines if line["record_type"] == "documents")
    content = document["text"]["content"]
    for passage in (line for line in lines if line["record_type"] == "passages"):
        assert content[passage["start"]:passage["end"]] == passage["text"]


def test_the_corpus_download_is_refused_before_conversion(tmp_path, warp_release):
    import io

    from tests.interstitial import warp_fixtures as fx
    from tests.interstitial.test_warp_web import Client
    client = Client(fx.make_app(tmp_path / "web"))
    state = client.http.post("/api/documents", headers=client.headers,
                             data={"pdf": (io.BytesIO(b"%PDF-1.4\nfixture"), "dune.pdf")}).get_json()
    client.wait()
    refused = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    assert refused.status_code == 409 and "Convert the PDF first" in refused.get_json()["error"]


def test_coverage_is_readable_and_an_absence_can_be_confirmed(reviewed):
    client, state = reviewed
    reply = client.http.get(f"/api/documents/{state['id']}/coverage").get_json()
    assert reply["summary"]["by_status"]["yielded"] >= 1
    assert reply["statuses"] == list(corpus.COVERAGE_STATUSES)
    assert reply["settable"] == list(corpus.SETTABLE_COVERAGE)
    silent = [row for row in reply["coverage"] if row["status"] == "no_findings_reported"]
    assert silent and all(row["text"] for row in silent)
    narrowed = client.http.get(
        f"/api/documents/{state['id']}/coverage?status=no_findings_reported").get_json()
    assert len(narrowed["coverage"]) == len(silent)
    answer = client.post(f"/api/documents/{state['id']}/coverage",
                         {"version": state["version"], "units": [silent[0]["unit_id"]],
                          "status": "confirmed_absent", "note": "nothing claimed here"},
                         200).get_json()
    assert answer["summary"]["by_status"]["confirmed_absent"] == 1
    saved = client.get(state["id"])["corpus"]["coverage"][silent[0]["unit_id"]]
    assert saved["by"] == "Fixture Reviewer" and saved["agent"] == "human"
    assert saved["note"] == "nothing claimed here"
    # And it reaches the export as a labelled negative.
    response = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    rows = [json.loads(line) for line in response.data.decode("utf-8").splitlines()]
    confirmed = [row for row in rows if row.get("record_type") == "coverage"
                 and row["status"] == "confirmed_absent"]
    assert len(confirmed) == 1 and confirmed[0]["reviewer"]["agent"] == "human"


def test_coverage_refuses_a_status_only_a_run_can_establish(reviewed):
    client, state = reviewed
    reply = client.http.get(f"/api/documents/{state['id']}/coverage").get_json()
    unit = reply["coverage"][0]["unit_id"]
    refused = client.post(f"/api/documents/{state['id']}/coverage",
                          {"version": state["version"], "units": [unit],
                           "status": "no_findings_reported"}, 400)
    assert "can record" in refused.get_json()["error"]
    client.post(f"/api/documents/{state['id']}/coverage",
                {"version": state["version"], "units": ["not/a/paragraph"],
                 "status": "confirmed_absent"}, 400)
    client.post(f"/api/documents/{state['id']}/coverage",
                {"version": state["version"] + 99, "units": [unit],
                 "status": "confirmed_absent"}, 409)


def test_extraction_proposes_alignments_in_the_same_job(reviewed):
    """"Alongside the sentences" means the same job, with the same model."""
    client, state = reviewed
    assert "Aligned 3 sentence(s)" in state["message"]
    for finding in state["findings"]:
        found = finding["alignments"]
        assert found["format"] == "corpus-alignment/1"
        assert found["prompt"]["id"] == "corpus-align/1#align"
        assert found["model"]["model"] == "fixture-model"
        assert found["sentence_sha256"] and found["run_id"] == finding["run_id"]
        assert found["validation"]["alignments"] >= 4
        assert found["review"] is None          # a proposal, not a verified description


def test_alignments_are_inspectable_as_highlights(reviewed):
    client, state = reviewed
    view = client.http.get(f"/api/documents/{state['id']}/findings/f1/alignments").get_json()
    assert view["status"]["status"] == "valid"
    assert view["sentence"] == by_id(state, "f1")["sentence"]
    # Every highlight the browser is given slices back out of the text it was
    # given, which is all a highlight needs to be correct.
    for span in view["sentence_spans"]:
        assert view["sentence"][span["start"]:span["end"]]
    for window in view["windows"]:
        for span in window["spans"]:
            assert window["text"][span["start"]:span["end"]]
    # A cross-section alignment gives two windows to highlight, not one.
    assert len(view["windows"]) == 2
    roles = {found["role"] for found in view["alignments"]}
    assert {"source_entity", "target_entity", "predicate"} <= roles
    assert view["roles"] and view["operations"]


def test_alignments_can_be_accepted_and_go_stale_with_the_sentence(reviewed):
    client, state = reviewed
    state = client.post(f"/api/documents/{state['id']}/findings/f1/alignments/review",
                        {"version": state["version"], "decision": "accepted"}, 200).get_json()
    assert by_id(state, "f1")["alignments"]["review"]["decision"] == "accepted"
    assert by_id(state, "f1")["alignments"]["review"]["by"] == "Fixture Reviewer"
    # Editing the sentence leaves the alignments describing a wording that is gone.
    state = client.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": "f1", "sentence": "A reviewer's own wording of the dune result."}]})
    assert corpus_align.staleness(by_id(state, "f1"))["status"] == "stale"
    refused = client.post(f"/api/documents/{state['id']}/findings/f1/alignments/review",
                          {"version": state["version"], "decision": "accepted"}, 409)
    assert "stale" in refused.get_json()["error"]


def test_the_align_step_re_proposes_them_and_keeps_the_earlier_proposals(reviewed):
    client, state = reviewed
    before = by_id(state, "f1")["alignments"]
    identifiers = {found["alignment_id"] for found in before["alignments"]}
    client.post(f"/api/documents/{state['id']}/align", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    assert "Aligned 3 sentence(s)" in state["message"]
    after = by_id(state, "f1")["alignments"]
    # Identifiers are derived from the sentence, the role and the spans, so an
    # unchanged sentence aligned again gives the same ids - and two runs can be
    # compared. The earlier proposals stay as history.
    assert {found["alignment_id"] for found in after["alignments"]} == identifiers
    assert len(after["drafts"]) == len(before["drafts"]) + 1
    assert corpus_align.staleness(by_id(state, "f1"))["status"] == "valid"


def test_an_edited_sentence_is_aligned_again_rather_than_described_by_the_old_record(reviewed):
    client, state = reviewed
    state = client.patch(state["id"], {"version": state["version"], "findings": [
        {"finding_id": "f1", "sentence": "Planting Ammophila breviligulata raised the mean "
                                         "height of the dune by 0.4 m over two seasons."}]})
    assert corpus_align.staleness(by_id(state, "f1"))["status"] == "stale"
    client.post(f"/api/documents/{state['id']}/align", {"version": state["version"]}, 202)
    client.wait()
    state = client.get(state["id"])
    found = by_id(state, "f1")["alignments"]
    # Whatever the model answers, the record now describes the current wording:
    # it is never left claiming to describe a sentence that no longer exists.
    assert found["sentence_sha256"] == ct.text_sha256(by_id(state, "f1")["sentence"])
    assert corpus_align.staleness(by_id(state, "f1"))["status"] != "stale"
    # The fixture has no answer for a wording a person invented, which is what
    # a run that proposes nothing looks like: recorded, and retried next time.
    assert found["error"] and corpus_align.needs_alignment(by_id(state, "f1")) is True
    assert corpus_align.staleness(by_id(state, "f2"))["status"] == "valid"


def test_alignments_reach_the_exported_corpus_and_resolve(reviewed):
    client, state = reviewed
    response = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    rows = [json.loads(line) for line in response.data.decode("utf-8").splitlines()]
    manifest = rows[0]
    statistics = manifest["statistics"]["alignments"]
    assert statistics["alignments"] >= 12 and statistics["sentences_aligned"] == 3
    assert statistics["prompts"] == ["corpus-align/1#align"]
    assert statistics["by_evidence_class"]["copied"] >= 1
    assert statistics["cross_sentence"] >= 1
    assert manifest["vocabularies"]["alignment_roles"] == corpus_align.ROLES
    assert set(manifest["vocabularies"]["alignment_operations"]) == set(corpus_align.OPERATIONS)
    document = next(row for row in rows if row["record_type"] == "documents")
    content = document["text"]["content"]
    sentences = {row["sentence_id"]: row for row in rows
                 if row["record_type"] == "interstitial_sentences"}
    passages = {row["passage_id"] for row in rows if row["record_type"] == "passages"}
    alignments = [row for row in rows if row["record_type"] == "alignments"]
    assert alignments
    for alignment in alignments:
        assert alignment["sentence_id"] in sentences
        for span in alignment["source_spans"]:
            assert content[span["start"]:span["end"]] == span["text"]
            assert span["passage_id"] in passages     # every referenced passage resolves
        sentence = sentences[alignment["sentence_id"]]["sentence"]
        for span in alignment["sentence_spans"]:
            assert sentence[span["start"]:span["end"]] == span["text"]
    # The sentence record summarises them, and names the passages they add.
    first = sentences[alignments[0]["sentence_id"]]
    assert first["alignment"]["status"] in corpus_align.STATUSES
    assert set(first["alignment_passage_ids"]) <= passages


def test_an_annotated_paper_exports_its_structured_representation(tmp_path, warp_release):
    from tests.interstitial import warp_fixtures as fx
    from tests.interstitial.test_warp_web import (
        Client,
        annotate,
        upload_and_extract,
        verify_all,
    )
    client = Client(fx.make_app(tmp_path / "web"))
    state = annotate(client, verify_all(client, upload_and_extract(client)))
    client.post(f"/api/documents/{state['id']}/findings/f1/review",
                {"version": state["version"], "decision": "accepted"}, 200)
    state = client.get(state["id"])
    response = client.http.get(f"/api/documents/{state['id']}/download?variant=corpus")
    rows = [json.loads(line) for line in response.data.decode("utf-8").splitlines()]
    annotations = {row["finding_id"]: row for row in rows
                   if row.get("record_type") == "annotations"}
    assert annotations and annotations["f1"]["kind"] == "warp"
    fragment = annotations["f1"]["representation"]["fragment"]
    assert fragment["records"]["causal_statements"]
    assert annotations["f1"]["validation"]["valid"] is True
    assert annotations["f1"]["review"]["decision"] == "accepted"
    assert annotations["f1"]["exportable"] is True
    assert annotations["f1"]["statement_ids"]
    history = next(row for row in rows if row.get("record_type") == "interstitial_sentences"
                   and row["finding_id"] == "f1")["revisions"]
    assert [entry["action"] for entry in history][-1] == "accepted"
    assert {entry["agent"] for entry in history} == {"llm", "human"}
