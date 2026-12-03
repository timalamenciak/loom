"""The WARP release this tool runs on, as an immutable, verified snapshot.

The local WARP checkout is only an acquisition source, found from
$WARP_CHECKOUT or from `acquisition.checkout` in the configuration -- the
first path that exists, so no one workstation's layout has to be committed.
`acquire` copies the Git objects of one commit (never the working tree, which
may be on another branch) into `config/warp/snapshots/<commit>/`, preserving relative
paths so WARP's scripts find their own defaults, and writes `manifest.json`
with a SHA-256 for every file. `load` verifies a snapshot against its manifest and against the
expectations in `warp_dependency.yaml` before anything else runs, so a
tampered, incomplete or mixed snapshot fails with a message instead of
producing annotations against the wrong schema. Loading needs no network and
no checkout.

    python manage.py warp acquire              # the configured commit
    python manage.py warp acquire --revision <rev> [--pin]
    python manage.py warp verify
    python manage.py warp show
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any

import yaml

from apps.warp.core import paths

FORMAT = "warp-snapshot/1"
CONFIG_FORMAT = "warp-dependency/1"
LOADER_VERSION = "warp-snapshot-loader/1"
DEFAULT_CONFIG = paths.warp_dependency()

# Overrides where `acquire` reads Git objects from, so a second workstation
# needs no edit to a tracked file. Tried before the configured paths, and
# skipped when it names nothing that exists.
CHECKOUT_ENV = "WARP_CHECKOUT"

# What is copied out of the commit. Generated output (project/, patterns/)
# and the long-form proposal/HTML docs are not used at run time.
INCLUDE = (
    "src/warp/schema/",
    "src/warp/owl/",
    "templates/",
    "config/",
    "vocab/",
    "scripts/",
    "docs/",
    "examples/",
    "tests/",
    "README.md",
    "CLAUDE.md",
    "TODOS.md",
    "CHANGELOG.md",
    "requirements.txt",
    "Makefile",
)
EXCLUDE = ("docs/proposals/", "docs/html/")

# What the tool actually uses. A commit without one of these is not a
# release this tool can run on. Patterns must each match at least one file.
REQUIRED = (
    "src/warp/schema/warp.yaml",
    "src/warp/schema/warp_templates.yaml",
    "src/warp/schema/upstream/causalmosaic.yaml",
    "src/warp/schema/upstream/sepio_classes.yaml",
    "src/warp/schema/upstream/UPSTREAM.md",
    "src/warp/owl/warp-relations.ttl",
    "templates/node_templates.yaml",
    "config/rosetta.yaml",
    "config/profiles.yaml",
    "vocab/scales.yaml",
    "vocab/local/*.yaml",
    "requirements.txt",
    "scripts/warp_schema.py",
    "scripts/warp_time.py",
    "scripts/templates_lib.py",
    "scripts/gen_vocab.py",
    "scripts/derive_strategies.py",
    "scripts/derive_projects.py",
    "scripts/derive_propositions.py",
    "scripts/transfer_costs.py",
    "scripts/render_statements.py",
    "scripts/check_statements.py",
    "scripts/check_refs.py",
    "scripts/check_values.py",
    "scripts/check_tolerance.py",
    "scripts/check_cost.py",
    "scripts/check_sites.py",
    "scripts/expand_nodes.py",
    "scripts/export_rdf.py",
    "docs/annotation-tests.md",
    "docs/terminology.md",
    "docs/node-templates.md",
    "docs/predicate-groups.md",
    "docs/rdf-owl.md",
)
SCHEMA = "src/warp/schema/warp.yaml"
CAMO = "src/warp/schema/upstream/causalmosaic.yaml"
UPSTREAM = "src/warp/schema/upstream/UPSTREAM.md"
RENDERER = "scripts/render_statements.py"
# Packages the snapshot's scripts import, recorded and checked on load.
PACKAGES = ("linkml", "linkml-runtime", "PyYAML", "rdflib", "jsonschema")


class SnapshotError(RuntimeError):
    """The snapshot cannot be used. The message lists every problem found."""

    def __init__(self, summary: str, problems: list[str] | None = None) -> None:
        self.problems = list(problems or [])
        text = summary
        if self.problems:
            text += "\n" + "\n".join("  - " + problem for problem in self.problems)
        super().__init__(text)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- configuration -----------------------------------------------------------


@dataclass
class DependencyConfig:
    path: Path
    repository: str
    tag: str | None
    commit: str
    expect: dict[str, Any]
    checkout_candidates: tuple[str, ...]
    snapshot_root: Path
    known_limitations: list[dict[str, Any]] = field(default_factory=list)
    required: tuple[str, ...] = REQUIRED

    @property
    def snapshot_dir(self) -> Path:
        return self.snapshot_root / self.commit

    def resolve_checkout(
        self, env: dict[str, str] | None = None
    ) -> tuple[Path | None, list[tuple[Path, str]]]:
        """The first acquisition source that exists, and every path tried.

        `$WARP_CHECKOUT` is tried first so this workstation's layout never has
        to be committed; a value naming nothing falls through rather than
        failing, because the configured path may still be there. A relative
        path is read against the directory holding the configuration and `~`
        is expanded, so the configuration can describe a layout instead of one
        machine. The paths tried are returned either way: without them, a
        failure cannot say where it looked.
        """
        environ = os.environ if env is None else env
        ordered: list[tuple[str, str]] = []
        override = (environ.get(CHECKOUT_ENV) or "").strip()
        if override:
            ordered.append((override, f"${CHECKOUT_ENV}"))
        ordered += [
            (candidate, "configuration") for candidate in self.checkout_candidates
        ]
        tried: list[tuple[Path, str]] = []
        for raw, source in ordered:
            path = Path(raw)
            try:
                path = path.expanduser()
            except RuntimeError:  # no home in the environment; `~` stays as
                pass  # written, so the path simply does not exist
            if not path.is_absolute():
                path = self.path.parent / path
            tried.append((path, source))
            if path.is_dir():
                return path, tried
        return None, tried

    @property
    def checkout(self) -> Path | None:
        """The acquisition source, or None where none of them is present."""
        return self.resolve_checkout()[0]


def load_config(path: Path | str | None = None) -> DependencyConfig:
    path = Path(path or DEFAULT_CONFIG).resolve()
    if not path.is_file():
        raise SnapshotError(f"No WARP dependency configuration at {path}.")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    problems = []
    if raw.get("format") != CONFIG_FORMAT:
        problems.append(f"format is {raw.get('format')!r}, expected {CONFIG_FORMAT!r}")
    commit = str(raw.get("commit") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        problems.append(
            "commit must be a full 40-character Git commit hash, not a branch or tag"
        )
    if problems:
        raise SnapshotError(f"Invalid WARP dependency configuration {path}:", problems)
    # One path or a list of them, tried in order. A list lets the
    # configuration describe more than one workstation's layout without
    # naming any one machine as the only possibility.
    configured = (raw.get("acquisition") or {}).get("checkout")
    if configured is None:
        candidates: tuple[str, ...] = ()
    elif isinstance(configured, (str, Path)):
        candidates = (str(configured),)
    else:
        candidates = tuple(str(item) for item in configured if str(item).strip())
    root = Path(raw.get("snapshot_root") or "snapshots")
    required = tuple(raw["required"]) if raw.get("required") else REQUIRED
    return DependencyConfig(
        path=path,
        repository=str(raw.get("repository") or ""),
        tag=raw.get("tag"),
        commit=commit,
        expect=dict(raw.get("expect") or {}),
        checkout_candidates=candidates,
        snapshot_root=root if root.is_absolute() else (path.parent / root),
        known_limitations=list(raw.get("known_limitations") or []),
        required=required,
    )


# --- reading a commit --------------------------------------------------------


def _git(checkout: Path, *args: str, data: bytes | None = None) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), *args],
            input=data,
            capture_output=True,
            timeout=300,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SnapshotError(
            "git is not on PATH; it is needed to acquire a snapshot."
        ) from exc
    if result.returncode:
        raise SnapshotError(
            f"git {' '.join(args)} failed in {checkout}: "
            + result.stderr.decode("utf-8", "replace").strip()
        )
    return result.stdout


def resolve_commit(checkout: Path, revision: str) -> str:
    """The full commit a revision names in the checkout, or "" if it names none."""
    try:
        return (
            _git(checkout, "rev-parse", "--verify", "--quiet", revision + "^{commit}")
            .decode()
            .strip()
        )
    except SnapshotError:
        return ""


def included(path: str) -> bool:
    return path.startswith(INCLUDE) and not path.startswith(EXCLUDE)


def read_commit(
    checkout: Path, commit: str
) -> tuple[str, dict[str, tuple[str, bytes]]]:
    """The tree hash and {path: (blob hash, bytes)} of the included files."""
    tree = _git(checkout, "rev-parse", commit + "^{tree}").decode().strip()
    listing = _git(checkout, "ls-tree", "-r", "-z", "--full-tree", commit)
    blobs = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, blob = meta.decode().split()
        path = name.decode("utf-8")
        if kind == "blob" and mode != "120000" and included(path):
            blobs.append((path, blob))
    output = _git(
        checkout,
        "cat-file",
        "--batch",
        data="".join(blob + "\n" for _, blob in blobs).encode(),
    )
    files, offset = {}, 0
    for path, blob in blobs:
        header_end = output.index(b"\n", offset)
        name, kind, size = output[offset:header_end].decode().split()
        if name != blob or kind != "blob":
            raise SnapshotError(f"Unexpected git object for {path}: {name} {kind}")
        start = header_end + 1
        files[path] = (blob, output[start : start + int(size)])
        offset = start + int(size) + 1
    return tree, files


# --- facts about a release ---------------------------------------------------


def _annotation(value: Any) -> Any:
    return value.get("value") if isinstance(value, dict) else value


def schema_facts(files: dict[str, bytes]) -> dict[str, Any]:
    """What a manifest records about the schema, read with plain YAML.

    Full import resolution is the adapter's job (Step 2); this is enough to
    tell one release from another and to see that its imports are present.
    """
    facts: dict[str, Any] = {}
    if SCHEMA in files:
        schema = yaml.safe_load(files[SCHEMA]) or {}
        facts.update(
            id=schema.get("id"),
            version=str(schema.get("version")),
            imports=list(schema.get("imports") or []),
        )
        groups = []
        for name, definition in (schema.get("classes") or {}).items():
            annotations = (definition or {}).get("annotations") or {}
            if "warp_group" in annotations:
                groups.append(
                    {
                        "group": str(_annotation(annotations["warp_group"])),
                        "class": name,
                        **{
                            key: str(_annotation(annotations[key]))
                            for key in (
                                "warp_statements_slot",
                                "warp_propositions_slot",
                                "warp_proposition_class",
                                "warp_identity_rule",
                                "warp_derived_by",
                                "warp_identity_extras",
                            )
                            if key in annotations
                        },
                    }
                )
        facts["groups"] = groups
    if CAMO in files:
        camo = yaml.safe_load(files[CAMO]) or {}
        facts["camo"] = {
            "id": camo.get("id"),
            "version": str(camo.get("version")),
            "sha256": sha256(files[CAMO]),
        }
    if UPSTREAM in files:
        facts["upstream_provenance"] = re.findall(
            r"\b[0-9a-f]{40}\b", files[UPSTREAM].decode("utf-8", "replace")
        )
    rules = {}
    for path, data in sorted(files.items()):
        if path.startswith("scripts/") and path.endswith(".py"):
            found = re.search(
                r'^RULE_VERSION\s*=\s*"([^"]+)"',
                data.decode("utf-8", "replace"),
                re.MULTILINE,
            )
            if found:
                rules[path] = found.group(1)
    facts["rule_versions"] = rules
    facts["renderer_rule"] = rules.get(RENDERER)
    return facts


def missing_imports(files: dict[str, Any], schema: str = SCHEMA) -> list[str]:
    """Local imports, followed recursively, that the snapshot does not hold."""
    missing, seen, queue = [], set(), [schema]
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        if path not in files:
            missing.append(path)
            continue
        data = files[path]
        if not isinstance(data, (bytes, str)):
            continue
        raw = yaml.safe_load(data) or {}
        base = path.rsplit("/", 1)[0] if "/" in path else ""
        for name in raw.get("imports") or []:
            if ":" in str(name):  # linkml:types and other registered imports
                continue
            target = os.path.normpath(f"{base}/{name}.yaml").replace("\\", "/")
            queue.append(target)
    return sorted(set(missing))


def missing_required(paths: set[str], required: tuple[str, ...]) -> list[str]:
    return [
        pattern
        for pattern in required
        if not any(fnmatch.fnmatchcase(path, pattern) for path in paths)
    ]


def _version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def environment() -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "packages": {name: _version(name) for name in PACKAGES},
    }


def requirement_problems(requirements: str) -> list[str]:
    """WARP's own requirements.txt against what this interpreter has."""
    try:
        from packaging.requirements import Requirement
    except ImportError:  # pragma: no cover - packaging ships with pip
        return []
    problems = []
    for line in requirements.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        requirement = Requirement(line)
        if requirement.name.lower() == "dosdp":
            continue  # only `make patterns` uses it; the tool never does
        installed = _version(requirement.name)
        if installed is None:
            problems.append(f"{requirement.name} is not installed (WARP needs {line})")
        elif requirement.specifier and not requirement.specifier.contains(
            installed, prereleases=True
        ):
            problems.append(
                f"{requirement.name} {installed} does not satisfy WARP's {line}"
            )
    return problems


def expectation_problems(facts: dict[str, Any], expect: dict[str, Any]) -> list[str]:
    problems = []

    def compare(label, found, wanted):
        if wanted is not None and str(found) != str(wanted):
            problems.append(f"{label} is {found!r}, expected {wanted!r}")

    compare("schema version", facts.get("version"), expect.get("schema_version"))
    camo = facts.get("camo") or {}
    compare("CAMO version", camo.get("version"), expect.get("camo_version"))
    compare("CAMO schema SHA-256", camo.get("sha256"), expect.get("camo_schema_sha256"))
    compare("renderer rule", facts.get("renderer_rule"), expect.get("renderer_rule"))
    provenance = facts.get("upstream_provenance") or []
    for key, label in (("camo_commit", "CAMO"), ("sepio_commit", "SEPIO")):
        if expect.get(key) and expect[key] not in provenance:
            problems.append(
                f"UPSTREAM.md does not record the expected {label} commit {expect[key]}"
            )
    if expect.get("groups") is not None:
        found = sorted(group["group"] for group in facts.get("groups") or [])
        if found != sorted(expect["groups"]):
            problems.append(
                f"predicate groups are {found}, expected {sorted(expect['groups'])}"
            )
    return problems


# --- acquisition -------------------------------------------------------------


def acquire(
    config: DependencyConfig, revision: str | None = None, refresh: bool = False
) -> Path:
    """Copy one commit's files into an immutable snapshot and return its path.

    With no revision this is the configured commit, and when the config names a
    tag the tag must resolve to that commit: a moved or stale tag is reported,
    never followed. An existing verified snapshot is reused without touching
    Git unless `refresh` is set, in which case the commit is read again and
    must produce identical files.
    """
    target_commit = config.commit if revision is None else None
    if (
        target_commit
        and not refresh
        and (config.snapshot_root / target_commit).is_dir()
    ):
        verify_snapshot(
            config.snapshot_root / target_commit, config, commit=target_commit
        )
        return config.snapshot_root / target_commit
    checkout, tried = config.resolve_checkout()
    if checkout is None:
        raise SnapshotError(
            "No WARP checkout to acquire from, and no verified snapshot to reuse.",
            [f"tried {path} (from {source})" for path, source in tried]
            + [
                f"Point {CHECKOUT_ENV} at a WARP checkout, or add a path under "
                f"`acquisition.checkout` in {config.path.name}.",
                f"To make one: git clone {config.repository or '<repository>'} <path> "
                "&& git -C <path> fetch --tags origin",
            ],
        )
    if revision is None:
        commit = resolve_commit(checkout, config.commit)
        if not commit:
            raise SnapshotError(
                f"Commit {config.commit} is not in {checkout}. "
                "Fetch it there first (git fetch --tags origin)."
            )
        if config.tag:
            tagged = resolve_commit(checkout, "refs/tags/" + config.tag)
            if tagged != config.commit:
                raise SnapshotError(
                    f"Tag {config.tag} in {checkout} resolves to {tagged or 'nothing'}, "
                    f"but the configuration pins {config.commit}.",
                    [
                        "The tag may be stale or moved. Run `git fetch --tags --force origin` "
                        "in the checkout and compare; do not move a published tag to match.",
                        "To change the dependency on purpose, acquire the new revision with --pin.",
                    ],
                )
    else:
        commit = resolve_commit(checkout, revision)
        if not commit:
            raise SnapshotError(
                f"Revision {revision!r} does not resolve to a commit in {checkout}."
            )
    tree, blobs = read_commit(checkout, commit)
    contents = {path: data for path, (_, data) in blobs.items()}
    problems = [
        f"required file missing from commit: {pattern}"
        for pattern in missing_required(set(contents), config.required)
    ]
    problems += [
        f"schema import not in commit: {path}" for path in missing_imports(contents)
    ]
    if problems:
        raise SnapshotError(f"Commit {commit} is not a usable WARP release:", problems)
    facts = schema_facts(contents)
    final = config.snapshot_root / commit
    if final.is_dir():
        manifest = verify_snapshot(
            final, config, commit=commit, check_expectations=False
        )
        fresh = {path: sha256(data) for path, data in contents.items()}
        if fresh != {
            path: entry["sha256"] for path, entry in manifest["files"].items()
        }:
            raise SnapshotError(
                f"The existing snapshot {final} does not match commit {commit}. "
                "Move it aside and acquire again."
            )
        return final
    manifest = {
        "format": FORMAT,
        "loader_version": LOADER_VERSION,
        "repository": config.repository,
        "commit": commit,
        "tree": tree,
        "tag": config.tag if revision is None else None,
        "requested_revision": revision or config.commit,
        "acquired_at": now(),
        "acquired_from": str(checkout),
        "schema": {key: facts.get(key) for key in ("id", "version", "imports")},
        "camo": facts.get("camo"),
        "upstream_provenance": facts.get("upstream_provenance"),
        "groups": facts.get("groups"),
        "rule_versions": facts.get("rule_versions"),
        "renderer_rule": facts.get("renderer_rule"),
        "requirements": contents.get("requirements.txt", b"").decode("utf-8"),
        "environment": environment(),
        "known_limitations": config.known_limitations,
        "capabilities": {
            "statement_set_yaml": True,
            "owl_export_validated": not any(
                "owl_export" in (item.get("affects") or [])
                for item in config.known_limitations
            ),
        },
        "files": {
            path: {
                "sha256": sha256(data),
                "git_blob": blobs[path][0],
                "size": len(data),
            }
            for path, data in sorted(contents.items())
        },
    }
    manifest["files_sha256"] = files_digest(manifest["files"])
    config.snapshot_root.mkdir(parents=True, exist_ok=True)
    staging = config.snapshot_root / f".staging-{commit[:12]}-{uuid.uuid4().hex[:8]}"
    try:
        for path, data in contents.items():
            destination = staging / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        os.replace(staging, final)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return final


def files_digest(files: dict[str, dict[str, Any]]) -> str:
    return sha256(
        "".join(
            f"{path}\0{entry['sha256']}\n" for path, entry in sorted(files.items())
        ).encode()
    )


def pin(config: DependencyConfig, snapshot: Path) -> None:
    """Point the configuration at an acquired snapshot, keeping its comments."""
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    text = config.path.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^commit:.*$", "commit: " + manifest["commit"], text)
    text = re.sub(r"(?m)^tag:.*$", "tag: " + (manifest.get("tag") or "null"), text)
    config.path.write_text(text, encoding="utf-8")


# --- loading -----------------------------------------------------------------


def verify_snapshot(
    directory: Path,
    config: DependencyConfig,
    commit: str | None = None,
    check_expectations: bool = True,
) -> dict[str, Any]:
    """Every check a snapshot must pass before it is used; returns the manifest."""
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise SnapshotError(
            f"{directory} has no manifest.json; it is not a WARP snapshot. "
            "Run `python manage.py warp acquire`."
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SnapshotError(f"{manifest_path} is not valid JSON: {exc}") from exc
    problems = []
    if manifest.get("format") != FORMAT:
        problems.append(
            f"manifest format is {manifest.get('format')!r}, expected {FORMAT!r}"
        )
    wanted = commit or config.commit
    if manifest.get("commit") != wanted:
        problems.append(
            f"snapshot is commit {manifest.get('commit')}, configuration pins {wanted}"
        )
    if directory.name != manifest.get("commit"):
        problems.append(f"directory name {directory.name} is not the manifest commit")
    files = manifest.get("files") or {}
    if manifest.get("files_sha256") != files_digest(files):
        problems.append(
            "the manifest's file list has been altered (files_sha256 differs)"
        )
    contents: dict[str, bytes] = {}
    for path, entry in sorted(files.items()):
        location = directory / path
        if not location.is_file():
            problems.append(f"missing file: {path}")
            continue
        data = location.read_bytes()
        if sha256(data) != entry.get("sha256"):
            problems.append(f"content differs from the manifest: {path}")
        contents[path] = data
    present = {
        path.relative_to(directory).as_posix()
        for path in directory.rglob("*")
        if path.is_file()
    } - {"manifest.json"}
    for extra in sorted(present - set(files)):
        problems.append(f"file not in the manifest (mixed or edited snapshot): {extra}")
    problems += [
        f"required file missing: {pattern}"
        for pattern in missing_required(set(files), config.required)
    ]
    problems += [
        f"schema import not in snapshot: {path}" for path in missing_imports(contents)
    ]
    if check_expectations and not problems:
        facts = schema_facts(contents)
        problems += expectation_problems(facts, config.expect)
        problems += requirement_problems(
            contents.get("requirements.txt", b"").decode("utf-8")
        )
    if problems:
        raise SnapshotError(f"WARP snapshot {directory} failed verification:", problems)
    return manifest


@dataclass
class Snapshot:
    root: Path
    manifest: dict[str, Any]
    config: DependencyConfig

    @property
    def commit(self) -> str:
        return self.manifest["commit"]

    @property
    def schema_version(self) -> str:
        return self.manifest["schema"]["version"]

    def path(self, relative: str) -> Path:
        return self.root / relative

    @property
    def schema_path(self) -> Path:
        return self.path(SCHEMA)

    @property
    def templates_path(self) -> Path:
        return self.path("templates/node_templates.yaml")

    @property
    def rosetta_path(self) -> Path:
        return self.path("config/rosetta.yaml")

    @property
    def scripts(self) -> Path:
        return self.path("scripts")

    def limitation(self, capability: str) -> list[dict[str, Any]]:
        return [
            item
            for item in self.manifest.get("known_limitations") or []
            if capability in (item.get("affects") or [])
        ]

    def provenance(self) -> dict[str, Any]:
        """What a record made against this snapshot cites as its dependency."""
        return {
            "repository": self.manifest.get("repository"),
            "tag": self.manifest.get("tag"),
            "commit": self.commit,
            "tree": self.manifest.get("tree"),
            "schema_version": self.schema_version,
            "camo_version": (self.manifest.get("camo") or {}).get("version"),
            "files_sha256": self.manifest.get("files_sha256"),
            "renderer_rule": self.manifest.get("renderer_rule"),
            "rule_versions": self.manifest.get("rule_versions"),
        }


_LOADED: dict[tuple[str, str], Snapshot] = {}


def load(
    config: DependencyConfig | Path | str | None = None, *, cache: bool = True
) -> Snapshot:
    """The configured snapshot, verified. Offline: never runs git.

    Verification is repeated once per process per snapshot; a long-running
    server that wants to notice tampering after start passes cache=False.
    """
    if not isinstance(config, DependencyConfig):
        config = load_config(config)
    directory = config.snapshot_dir
    key = (str(directory.resolve()), config.commit)
    if cache and key in _LOADED:
        return _LOADED[key]
    if not directory.is_dir():
        raise SnapshotError(
            f"No WARP snapshot for {config.commit} in {config.snapshot_root}. "
            "Run `python manage.py warp acquire` (needs the local WARP "
            "checkout, not the network)."
        )
    snapshot = Snapshot(directory.resolve(), verify_snapshot(directory, config), config)
    if cache:
        _LOADED[key] = snapshot
    return snapshot


# --- command line ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=("acquire", "verify", "show"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--revision", help="acquire this commit or tag instead of the pinned one"
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="re-read the commit even if a snapshot exists; it must be identical",
    )
    parser.add_argument(
        "--pin",
        action="store_true",
        help="after acquiring --revision, point the configuration at it",
    )
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "acquire":
            directory = acquire(config, args.revision, args.refresh)
            print(f"Snapshot ready: {directory}")
            if args.pin:
                pin(config, directory)
                print(
                    f"Pinned {config.path} to {directory.name}. Review its `expect` values: "
                    "`verify` fails until they describe the new release."
                )
            return 0
        snapshot = load(config, cache=False)
        if args.command == "verify":
            print(
                f"OK: WARP {snapshot.schema_version} @ {snapshot.commit[:12]}, "
                f"{len(snapshot.manifest['files'])} files verified."
            )
        else:
            print(
                json.dumps(
                    {
                        **snapshot.provenance(),
                        "root": str(snapshot.root),
                        "groups": [
                            g["group"] for g in snapshot.manifest.get("groups") or []
                        ],
                        "known_limitations": [
                            item["id"]
                            for item in snapshot.manifest.get("known_limitations") or []
                        ],
                        "environment_at_acquisition": snapshot.manifest.get(
                            "environment"
                        ),
                    },
                    indent=2,
                )
            )
        return 0
    except SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
