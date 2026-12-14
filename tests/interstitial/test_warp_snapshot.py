"""Step 1: the WARP dependency snapshot. Offline: a synthetic Git repository."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess

import pytest
import yaml

from apps.warp.core import warp_snapshot as ws

GROUPS = ["causal", "interaction", "recommendation", "tolerance", "cost",
          "implementation", "criteria"]
CAMO_TEXT = "id: https://w3id.org/causal-mosaic\nname: causal-mosaic\nversion: 0.10.0\n"
CAMO_COMMIT = "9" * 40
SEPIO_COMMIT = "4" * 40


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def schema_text(
    version="0.7.0",
    imports=("src/warp/schema/upstream/sepio_classes", "src/warp/schema/upstream/causalmosaic"),
):
    classes = {f"{g.title()}Statement": {"annotations": {
        "warp_group": g, "warp_statements_slot": f"{g}_statements",
        "warp_propositions_slot": f"{g}_propositions",
        "warp_proposition_class": f"{g.title()}Proposition"}} for g in GROUPS}
    return yaml.safe_dump({"id": "https://w3id.org/ecoweaver/warp", "name": "warp",
                           "version": version, "imports": ["linkml:types", *imports],
                           "classes": classes}, sort_keys=False)


def release_files(version="0.7.0", schema_path=ws.SCHEMA):
    files = {path: f"# {path}\n" for path in ws.REQUIRED if "*" not in path}
    files["vocab/local/places.yaml"] = "places: []\n"
    imports = (
        ("upstream/sepio_classes", "upstream/causalmosaic")
        if schema_path == ws.LEGACY_SCHEMA
        else ("src/warp/schema/upstream/sepio_classes", "src/warp/schema/upstream/causalmosaic")
    )
    files[schema_path] = schema_text(version, imports=imports)
    files["src/warp/schema/upstream/sepio_classes.yaml"] = "id: https://w3id.org/sepio-model\nimports: [linkml:types]\n"
    files[ws.CAMO] = CAMO_TEXT
    files[ws.UPSTREAM] = ("| File | Source | Commit |\n|---|---|---|\n"
                          f"| sepio_classes.yaml | sepio | {SEPIO_COMMIT} |\n"
                          f"| causalmosaic.yaml | camo | {CAMO_COMMIT} |\n")
    files[ws.RENDERER] = 'RULE_VERSION = "warp-rosetta/2"\n'
    files["scripts/derive_propositions.py"] = 'RULE_VERSION = "warp-prop-identity/4"\n'
    files["requirements.txt"] = "PyYAML>=6\ndosdp>=0.1.9\n"
    files["project/generated.ttl"] = "# generated, excluded\n"
    files["docs/proposals/long.html"] = "<p>excluded</p>\n"
    return files


def commit_files(repo, files, message):
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def release(tmp_path):
    repo = tmp_path / "warp"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    commit = commit_files(repo, release_files(), "release")
    git(repo, "tag", "draft-0.7.0")
    # The working tree moves on, as the real checkout's branch does.
    commit_files(repo, {"README.md": "working tree, not the release\n",
                        ws.SCHEMA: schema_text("9.9.9")}, "later")
    return repo, commit


def make_config(tmp_path, repo, commit, **overrides):
    """A registry approving `commit` (as the default), and that release's config."""
    expect = {"schema_version": "0.7.0", "camo_version": "0.10.0",
              "camo_schema_sha256": hashlib.sha256(CAMO_TEXT.encode()).hexdigest(),
              "upstream": {"causalmosaic.yaml": CAMO_COMMIT,
                           "sepio_classes.yaml": SEPIO_COMMIT},
              "renderer_rule": "warp-rosetta/2", "groups": GROUPS,
              "rule_versions": {"scripts/derive_propositions.py": "warp-prop-identity/4",
                                "scripts/render_statements.py": "warp-rosetta/2"}}
    expect.update(overrides.pop("expect", {}))
    entry = {"commit": commit, "tag": overrides.pop("tag", "draft-0.7.0"), "facts": expect,
             "known_limitations": [{"id": "owl-dl-schema", "summary": "fails DL",
                                    "affects": ["owl_export"]}]}
    raw = {"format": ws.REGISTRY_FORMAT, "repository": "https://example.invalid/warp",
           "default": commit, "acquisition": {"checkout": str(repo)},
           "snapshot_root": "snapshots", "approved": [entry], **overrides}
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return ws.load_config(path)


def test_complete_snapshot_loads_from_git_objects_not_working_tree(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    directory = ws.acquire(config)
    assert directory == config.snapshot_root / commit
    snapshot = ws.load(config, cache=False)
    assert snapshot.schema_version == "0.7.0"  # not the 9.9.9 on the branch
    assert snapshot.commit == commit
    assert "project/generated.ttl" not in snapshot.manifest["files"]
    assert "docs/proposals/long.html" not in snapshot.manifest["files"]
    assert [g["group"] for g in snapshot.manifest["groups"]] == GROUPS
    assert snapshot.manifest["rule_versions"]["scripts/derive_propositions.py"] == "warp-prop-identity/4"
    environment = snapshot.manifest["environment"]
    assert environment["python"] and "linkml-runtime" in environment["packages"]
    assert snapshot.schema_path == snapshot.root / ws.SCHEMA
    blob = git(repo, "rev-parse", f"{commit}:{ws.SCHEMA}")
    assert snapshot.manifest["files"][ws.SCHEMA]["git_blob"] == blob
    provenance = snapshot.provenance()
    assert provenance["commit"] == commit and provenance["files_sha256"]


def test_acquire_is_reproducible(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    first = json.loads((ws.acquire(config) / "manifest.json").read_text(encoding="utf-8"))
    ws.acquire(config, refresh=True)  # re-read; identical content is accepted
    (tmp_path / "b").mkdir()
    other = make_config(tmp_path / "b", repo, commit)
    second = json.loads((ws.acquire(other) / "manifest.json").read_text(encoding="utf-8"))
    assert first["files_sha256"] == second["files_sha256"]
    assert first["files"] == second["files"]


def test_acquiring_an_approved_commit_by_revision_records_its_release(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    assert ws.main(["acquire", "--registry", str(config.path), "--revision", commit]) == 0
    manifest = json.loads(
        (config.snapshot_root / commit / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["tag"] == "draft-0.7.0"
    assert [item["id"] for item in manifest["known_limitations"]] == ["owl-dl-schema"]


def test_offline_reuse_without_checkout(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    ws.acquire(config)
    shutil.rmtree(repo, ignore_errors=True)
    if repo.exists():  # Windows may hold .git pack files briefly
        repo.rename(tmp_path / "gone")
    snapshot = ws.load(config, cache=False)
    assert snapshot.schema_version == "0.7.0"
    assert ws.acquire(config) == snapshot.root  # reuse, no git needed


def test_owl_limitation_recorded_without_requiring_robot(tmp_path, release, monkeypatch):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    ws.acquire(config)
    monkeypatch.setenv("PATH", "")  # no robot, no git
    snapshot = ws.load(config, cache=False)
    assert snapshot.manifest["capabilities"] == {"statement_set_yaml": True,
                                                 "owl_export_validated": False}
    assert [item["id"] for item in snapshot.limitation("owl_export")] == ["owl-dl-schema"]


def test_incorrect_revision_is_reported_not_followed(tmp_path, release):
    repo, commit = release
    git(repo, "tag", "-f", "draft-0.7.0", "HEAD")  # the tag moves
    config = make_config(tmp_path, repo, commit)
    with pytest.raises(ws.SnapshotError, match="resolves to .* but the registry records"):
        ws.acquire(config)
    assert not config.snapshot_dir.exists()


def test_unknown_commit_fails(tmp_path, release):
    repo, _ = release
    config = make_config(tmp_path, repo, "a" * 40)
    with pytest.raises(ws.SnapshotError, match="is not in"):
        ws.acquire(config)


def test_config_rejects_branch_names(tmp_path, release):
    repo, _ = release
    with pytest.raises(ws.SnapshotError, match="40-character"):
        make_config(tmp_path, repo, "main")


def test_missing_asset_fails_at_acquisition(tmp_path, release):
    repo, _ = release
    git(repo, "rm", "-q", "config/rosetta.yaml")
    commit = commit_files(repo, {}, "drop renderer config")
    config = make_config(tmp_path, repo, commit, tag=None)
    with pytest.raises(ws.SnapshotError, match="required file missing from commit: config/rosetta.yaml"):
        ws.acquire(config, revision=commit)


def test_missing_import_fails(tmp_path, release):
    repo, _ = release
    commit = commit_files(repo, {ws.SCHEMA: schema_text(imports=(
        "src/warp/schema/upstream/sepio_classes",
        "src/warp/schema/upstream/causalmosaic",
        "src/warp/schema/upstream/absent"))}, "bad import")
    config = make_config(tmp_path, repo, commit, tag=None)
    with pytest.raises(ws.SnapshotError, match="schema import not in commit: src/warp/schema/upstream/absent.yaml"):
        ws.acquire(config, revision=commit)


def test_legacy_schema_path_still_acquires_and_loads(tmp_path):
    """Previously approved WARP releases keep warp.yaml under src/warp/schema/."""
    repo = tmp_path / "warp-legacy"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.autocrlf", "false")
    commit = commit_files(repo, release_files(schema_path=ws.LEGACY_SCHEMA), "legacy release")
    git(repo, "tag", "draft-0.7.0")
    config = make_config(tmp_path, repo, commit)
    ws.acquire(config)
    snapshot = ws.load(config, cache=False)
    assert snapshot.schema_version == "0.7.0"
    assert snapshot.schema_path == snapshot.root / ws.LEGACY_SCHEMA
    assert ws.LEGACY_SCHEMA in snapshot.manifest["files"]


def test_missing_schema_fails_at_acquisition(tmp_path, release):
    repo, _ = release
    git(repo, "rm", "-q", ws.SCHEMA)
    commit = commit_files(repo, {}, "drop schema")
    config = make_config(tmp_path, repo, commit, tag=None)
    with pytest.raises(ws.SnapshotError, match="required file missing from commit: warp.yaml"):
        ws.acquire(config, revision=commit)


def test_tampered_content_fails(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    directory = ws.acquire(config)
    (directory / "scripts/derive_propositions.py").write_text('RULE_VERSION = "edited"\n')
    with pytest.raises(ws.SnapshotError, match="content differs from the manifest: scripts/derive_propositions.py"):
        ws.load(config, cache=False)


def test_mixed_snapshot_fails(tmp_path, release):
    """A current script copied beside the release schema is caught."""
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    directory = ws.acquire(config)
    (directory / "scripts/new_rule.py").write_text("# from main\n")
    with pytest.raises(ws.SnapshotError, match="not in the manifest .*scripts/new_rule.py"):
        ws.load(config, cache=False)


def test_edited_manifest_fails(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    directory = ws.acquire(config)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"].pop("scripts/check_cost.py")
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ws.SnapshotError, match="files_sha256"):
        ws.load(config, cache=False)


def test_expectation_mismatch_names_the_difference(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit, expect={"schema_version": "0.5.0",
                                                         "camo_version": "0.8.0"})
    ws.acquire(config)
    with pytest.raises(ws.SnapshotError) as info:
        ws.load(config, cache=False)
    assert "schema version is '0.7.0', expected '0.5.0'" in str(info.value)
    assert "CAMO version is '0.10.0', expected '0.8.0'" in str(info.value)


def test_unacquired_snapshot_says_how_to_fix(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit)
    with pytest.raises(ws.SnapshotError, match="warp acquire"):
        ws.load(config, cache=False)


def test_approving_another_release_records_its_facts(tmp_path, release, monkeypatch):
    repo, commit = release
    newer = commit_files(repo, {ws.SCHEMA: schema_text("0.7.1")}, "0.7.1")
    config = make_config(tmp_path, repo, commit)
    ws.acquire(config)
    registry = ws.load_registry(config.path)
    with pytest.raises(ws.SnapshotError, match="not approved"):
        registry.config(newer)
    directory = ws.acquire(registry.for_acquisition(), revision=newer)
    assert directory.name == newer
    monkeypatch.setattr(ws, "schema_problems", lambda snapshot: [])  # synthetic schema

    report = ws.approve(registry, newer, when="2026-12-01T00:00:00Z")
    assert report["changes"] == ["schema_version: 0.7.0 -> 0.7.1"]
    assert not report["default"]
    reloaded = ws.load_registry(registry.path)
    assert reloaded.default == commit and reloaded.commits == [commit, newer]
    # It carries the default release's known limitations until edited.
    assert reloaded.entry(newer)["known_limitations"][0]["id"] == "owl-dl-schema"
    assert ws.load(reloaded.config(newer), cache=False).schema_version == "0.7.1"
    assert ws.load(reloaded.config(), cache=False).schema_version == "0.7.0"

    ws.approve(reloaded, newer, make_default=True)
    assert ws.load_registry(registry.path).default == newer


def test_approval_refused_on_a_schema_problem_writes_nothing(tmp_path, release, monkeypatch):
    repo, commit = release
    newer = commit_files(repo, {ws.SCHEMA: schema_text("0.7.1")}, "0.7.1")
    registry = ws.load_registry(make_config(tmp_path, repo, commit).path)
    ws.acquire(registry.for_acquisition(), revision=newer)
    before = registry.path.read_text(encoding="utf-8")
    monkeypatch.setattr(ws, "schema_problems", lambda snapshot: ["plans do not resolve"])
    with pytest.raises(ws.SnapshotError, match="plans do not resolve"):
        ws.approve(registry, newer)
    assert registry.path.read_text(encoding="utf-8") == before


def test_registry_default_must_be_approved(tmp_path, release):
    repo, commit = release
    with pytest.raises(ws.SnapshotError, match="default .* is not an approved commit"):
        make_config(tmp_path, repo, commit, default="b" * 40)


def test_upstream_mismatch_names_the_file(tmp_path, release):
    repo, commit = release
    config = make_config(tmp_path, repo, commit,
                         expect={"upstream": {"causalmosaic.yaml": "1" * 40}})
    ws.acquire(config)
    with pytest.raises(ws.SnapshotError, match="causalmosaic.yaml at 9{40}, expected 1{40}"):
        ws.load(config, cache=False)


def test_requirement_problems():
    assert ws.requirement_problems("PyYAML>=6\ndosdp>=0.1.9\n") == []
    assert ws.requirement_problems("PyYAML>=999") == [
        f"PyYAML {ws._version('PyYAML')} does not satisfy WARP's PyYAML>=999"]
    assert "not installed" in ws.requirement_problems("surely-not-a-package-xyz>=1")[0]


def test_configured_release_if_acquired():
    """The real pinned snapshot, when this workstation has acquired it."""
    config = ws.load_config()
    if not config.snapshot_dir.is_dir():
        pytest.skip("run `python manage.py warp acquire` to check the real snapshot")
    snapshot = ws.load(config, cache=False)
    assert snapshot.commit == "3b2d0153adc67906b59876bc7fa9cd8ce6e89c22"
    assert snapshot.schema_version == "0.8.1"
    assert snapshot.manifest["camo"]["version"] == "0.10.0"
    assert snapshot.manifest["renderer_rule"] == "warp-rosetta/3"
