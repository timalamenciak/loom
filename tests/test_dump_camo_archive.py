"""dump_camo_archive: the pre-upgrade archive of CAMO-era data."""

import hashlib
import json

import pytest
import yaml
from django.core.management import call_command
from django.core.management.base import CommandError


@pytest.fixture
def camo_graph(db, frozen_schema_040):
    from django.contrib.auth import get_user_model

    from apps.annotation.models import CausalGraph, Edge, Node
    from apps.projects.models import Document, Project

    user = get_user_model().objects.create_user("archivist", password="pw")
    project = Project.objects.create(name="Archive", created_by=user)
    doc = Document.objects.create(
        project=project, source="manual", title="Buckthorn and nitrogen", year=2023
    )
    graph = CausalGraph.objects.create(
        document=doc, annotator=user, schema_version=frozen_schema_040
    )
    a = Node.objects.create(
        graph=graph,
        node_id="node-a",
        name="Buckthorn",
        data={"entity_type": "biotic"},
        schema_version=frozen_schema_040,
    )
    b = Node.objects.create(
        graph=graph,
        node_id="node-b",
        name="Soil nitrogen",
        # Not a valid CAMO enum value: the archive must keep it anyway.
        data={"entity_type": "not-an-entity-type"},
        schema_version=frozen_schema_040,
    )
    Edge.objects.create(
        graph=graph,
        edge_id="edge-1",
        subject=a,
        object=b,
        predicate="positively_regulates",
        status="complete",
        schema_version=frozen_schema_040,
    )
    return graph


def _paper(identifier, state, assignment=None):
    from apps.interstitial.models import InterstitialPaper

    return InterstitialPaper.objects.create(
        identifier=identifier, state=state, assignment=assignment
    )


def test_archives_graphs_without_validation(camo_graph, tmp_path):
    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out), "--skip-media")

    path = (
        out
        / "graphs"
        / str(camo_graph.document.project_id)
        / f"graph-{camo_graph.pk}.yaml"
    )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert {n["node_id"] for n in data["nodes"]} == {"node-a", "node-b"}
    assert data["edges"][0]["predicate"] == "positively_regulates"
    loom = data["_loom"]
    assert loom["graph_pk"] == camo_graph.pk
    assert loom["annotator"] == "archivist"
    assert loom["schema_version"] == "0.4.0"
    assert loom["edge_status"] == {"edge-1": {"status": "complete", "origin": "human"}}


def test_archives_schema_versions(camo_graph, tmp_path):
    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out), "--skip-media")

    schema = camo_graph.schema_version
    text = (out / "schemas" / f"camo-0.4.0-{schema.pk}.yaml").read_text(
        encoding="utf-8"
    )
    assert text == schema.linkml_yaml


def test_manifest_hashes_every_file(camo_graph, tmp_path):
    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out), "--skip-media")

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "loom-camo-archive/1"
    assert manifest["counts"]["graphs"] == 1
    assert manifest["counts"]["errors"] == 0
    on_disk = {
        str(p.relative_to(out))
        for p in out.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }
    assert set(manifest["files"]) == on_disk
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


def test_unserializable_graph_is_recorded_and_run_continues(
    camo_graph, tmp_path, monkeypatch
):
    import apps.export.serializer as serializer

    def boom(graph):
        raise ValueError("cannot serialize")

    monkeypatch.setattr(serializer, "serialize_graph", boom)
    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out), "--skip-media")

    errors = json.loads((out / "errors.json").read_text(encoding="utf-8"))
    assert errors == [
        {"kind": "graph", "pk": camo_graph.pk, "error": "ValueError: cannot serialize"}
    ]
    assert json.loads((out / "manifest.json").read_text())["counts"]["schemas"] == 1


def test_only_legacy_interstitial_papers_are_archived(db, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    legacy_id = "a" * 32
    warp_id = "b" * 32
    _paper(legacy_id, {"id": legacy_id, "findings": [{"finding_id": "f1"}]})
    _paper(warp_id, {"id": warp_id, "format": "interstitial-review-state/2"})
    work = tmp_path / "media" / "interstitial" / "papers" / legacy_id
    work.mkdir(parents=True)
    (work / "article.md").write_text("text", encoding="utf-8")

    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out))

    legacy = out / "interstitial-legacy" / legacy_id
    record = json.loads((legacy / "state.json").read_text(encoding="utf-8"))
    assert record["state"]["findings"] == [{"finding_id": "f1"}]
    assert (legacy / "files" / "article.md").read_text(encoding="utf-8") == "text"
    assert not (out / "interstitial-legacy" / warp_id).exists()


def test_missing_media_is_an_error_not_a_failure(db, tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    legacy_id = "c" * 32
    _paper(legacy_id, {"id": legacy_id})

    out = tmp_path / "archive"
    call_command("dump_camo_archive", str(out))

    errors = json.loads((out / "errors.json").read_text(encoding="utf-8"))
    assert [e["kind"] for e in errors] == ["interstitial_media"]
    assert (out / "interstitial-legacy" / legacy_id / "state.json").exists()


def test_refuses_non_empty_directory(db, tmp_path):
    out = tmp_path / "archive"
    out.mkdir()
    (out / "existing").write_text("x")
    with pytest.raises(CommandError, match="not empty"):
        call_command("dump_camo_archive", str(out))
