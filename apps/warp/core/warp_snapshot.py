"""The WARP releases Loom runs on, as immutable, verified snapshots.

`config/warp/registry.yaml` lists the releases an admin approved and names the
default one; a project pins one of them. The local WARP checkout is only an
acquisition source, found from $WARP_CHECKOUT or from `acquisition.checkout` --
the first path that exists, so no one workstation's layout has to be committed.
`acquire` copies the Git objects of one commit (never the working tree, which
may be on another branch) into `config/warp/snapshots/<commit>/`, preserving
relative paths so WARP's scripts find their own defaults, and writes
`manifest.json` with a SHA-256 for every file. `approve` records what the
release is (schema and CAMO versions, upstream commits, groups, rule versions)
in the registry; `load` verifies a snapshot against its manifest and against
those approved facts before anything else runs, so a tampered, incomplete or
mixed snapshot fails with a message instead of producing annotations against
the wrong schema. Loading needs no network and no checkout.

    python manage.py warp acquire [--revision <tag>]   # copy a release into a snapshot
    python manage.py warp approve <commit> [--default] # review it and record it
    python manage.py warp list                         # approved releases, default first
    python manage.py warp verify [--commit <c> | --all]
    python manage.py warp show [--commit <c>]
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
REGISTRY_FORMAT = "warp-registry/1"
LOADER_VERSION = "warp-snapshot-loader/1"

# Overrides where `acquire` reads Git objects from, so a second workstation
# needs no edit to a tracked file. Tried before the configured paths, and
# skipped when it names nothing that exists.
CHECKOUT_ENV = "WARP_CHECKOUT"

# What is copied out of the commit. Generated output (project/, patterns/)
# and the long-form proposal/HTML docs are not used at run time.
INCLUDE = (
    "warp.yaml",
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
# The core schema itself is checked via SCHEMA_CANDIDATES (root warp.yaml or
# legacy src/warp/schema/warp.yaml) so older approved releases stay verifiable.
REQUIRED = (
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
SCHEMA = "warp.yaml"
LEGACY_SCHEMA = "src/warp/schema/warp.yaml"
SCHEMA_CANDIDATES = (SCHEMA, LEGACY_SCHEMA)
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


@dataclass
class Registry:
    """config/warp/registry.yaml: the approved releases and the default one."""

    path: Path
    repository: str
    default: str | None
    checkout_candidates: tuple[str, ...]
    snapshot_root: Path
    approved: list[dict[str, Any]]
    required: tuple[str, ...] = REQUIRED

    def entry(self, commit: str) -> dict[str, Any] | None:
        return next((e for e in self.approved if e.get("commit") == commit), None)

    @property
    def commits(self) -> list[str]:
        """Approved commits, the default first."""
        rest = [e["commit"] for e in self.approved if e["commit"] != self.default]
        return ([self.default] if self.default else []) + rest

    def config(
        self, commit: str | None = None, *, approved: bool = True
    ) -> DependencyConfig:
        """One release's configuration: its commit, tag and approved facts.

        `approved=False` gives a release not yet approved (for acquire and
        approve themselves), with nothing to check its facts against."""
        commit = commit or self.default
        if not commit:
            raise SnapshotError(
                f"{self.path} names no default WARP release.",
                [
                    "Acquire one, then run `python manage.py warp approve <commit> --default`."
                ],
            )
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise SnapshotError(
                f"{commit!r} is not a full 40-character Git commit hash; "
                "a branch or tag cannot be pinned"
            )
        entry = self.entry(commit)
        if entry is None and approved:
            raise SnapshotError(
                f"WARP commit {commit} is not approved in {self.path}.",
                [f"Review it, then run `python manage.py warp approve {commit}`."],
            )
        entry = entry or {}
        return DependencyConfig(
            path=self.path,
            repository=self.repository,
            tag=entry.get("tag"),
            commit=commit,
            expect=dict(entry.get("facts") or {}),
            checkout_candidates=self.checkout_candidates,
            snapshot_root=self.snapshot_root,
            known_limitations=list(entry.get("known_limitations") or []),
            required=self.required,
        )

    def for_acquisition(self) -> DependencyConfig:
        """Where to acquire from and to, for a revision not yet approved."""
        return DependencyConfig(
            path=self.path,
            repository=self.repository,
            tag=None,
            commit=self.default or "",
            expect={},
            checkout_candidates=self.checkout_candidates,
            snapshot_root=self.snapshot_root,
            required=self.required,
        )


def load_registry(path: Path | str | None = None) -> Registry:
    path = Path(path or paths.registry()).resolve()
    if not path.is_file():
        raise SnapshotError(f"No WARP registry at {path}.")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    problems = []
    if raw.get("format") != REGISTRY_FORMAT:
        problems.append(
            f"format is {raw.get('format')!r}, expected {REGISTRY_FORMAT!r}"
        )
    approved = list(raw.get("approved") or [])
    for entry in approved:
        if not re.fullmatch(r"[0-9a-f]{40}", str(entry.get("commit") or "")):
            problems.append(
                f"approved commit {entry.get('commit')!r} is not a full "
                "40-character Git commit hash"
            )
    default = raw.get("default") or None
    if default and not any(e.get("commit") == default for e in approved):
        problems.append(f"default {default} is not an approved commit")
    if problems:
        raise SnapshotError(f"Invalid WARP registry {path}:", problems)
    # One path or a list of them, tried in order. A list lets the
    # registry describe more than one workstation's layout without
    # naming any one machine as the only possibility.
    configured = (raw.get("acquisition") or {}).get("checkout")
    if configured is None:
        candidates: tuple[str, ...] = ()
    elif isinstance(configured, (str, Path)):
        candidates = (str(configured),)
    else:
        candidates = tuple(str(item) for item in configured if str(item).strip())
    root = Path(raw.get("snapshot_root") or "snapshots")
    return Registry(
        path=path,
        repository=str(raw.get("repository") or ""),
        default=default,
        checkout_candidates=candidates,
        snapshot_root=root if root.is_absolute() else (path.parent / root),
        approved=approved,
        required=tuple(raw["required"]) if raw.get("required") else REQUIRED,
    )


def load_config(
    path: Path | str | None = None, commit: str | None = None
) -> DependencyConfig:
    """One approved release's configuration; the default one without `commit`."""
    return load_registry(path).config(commit)


REGISTRY_HEADER = """\
# The WARP releases Loom may run on (format warp-registry/1).
#
# The runtime never reads a WARP checkout. It reads immutable snapshots in
# snapshots/<commit>/, copied from the Git objects of a commit and verified
# against their manifest and the facts below on every load. `default` is the
# release new projects pin. Written by `python manage.py warp approve`; edit
# `known_limitations` and `acquisition` by hand.
"""


def write_registry(registry: Registry) -> None:
    data: dict[str, Any] = {
        "format": REGISTRY_FORMAT,
        "repository": registry.repository,
        "default": registry.default,
        "acquisition": {"checkout": list(registry.checkout_candidates)},
        "snapshot_root": _relative(registry.snapshot_root, registry.path.parent),
        "approved": registry.approved,
    }
    if registry.required != REQUIRED:
        data["required"] = list(registry.required)
    text = (
        REGISTRY_HEADER
        + "\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=88)
    )
    staging = registry.path.with_suffix(".yaml.tmp")
    staging.write_text(text, encoding="utf-8")
    os.replace(staging, registry.path)


def _relative(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def approve(
    registry: Registry,
    commit: str,
    *,
    make_default: bool = False,
    when: str | None = None,
) -> dict[str, Any]:
    """Record an acquired release as approved; returns what changed.

    The snapshot is verified against its own manifest, its requirements are
    checked against this environment, and its schema is opened the way Loom
    will use it (derivation and check plans, hints, the contract for every
    predicate group); any problem refuses the approval. The facts recorded are what `load` checks from then on.
    """
    config = registry.config(commit, approved=False)
    directory = config.snapshot_dir
    if not directory.is_dir():
        raise SnapshotError(
            f"No snapshot for {commit} in {registry.snapshot_root}.",
            [f"Run `python manage.py warp acquire --revision {commit}` first."],
        )
    manifest = verify_snapshot(
        directory, config, commit=commit, check_expectations=False
    )
    contents = {path: (directory / path).read_bytes() for path in manifest["files"]}
    problems = requirement_problems(
        contents.get("requirements.txt", b"").decode("utf-8")
    )
    facts = approval_facts(schema_facts(contents))
    snapshot = Snapshot(directory.resolve(), manifest, config)
    problems += schema_problems(snapshot)
    if problems:
        raise SnapshotError(f"WARP {commit} cannot be approved:", problems)
    previous = registry.entry(commit)
    baseline = registry.entry(registry.default) if registry.default else None
    entry = {
        "commit": commit,
        "tag": manifest.get("tag"),
        "approved_at": when or now(),
        "facts": facts,
        "known_limitations": list(
            (previous or {}).get("known_limitations")
            or (baseline or {}).get("known_limitations")
            or manifest.get("known_limitations")
            or []
        ),
    }
    registry.approved = [e for e in registry.approved if e.get("commit") != commit]
    registry.approved.append(entry)
    became_default = make_default or not registry.default
    if became_default:
        registry.default = commit
    write_registry(registry)
    _LOADED.clear()
    return {
        "commit": commit,
        "default": became_default,
        "facts": facts,
        "changes": (
            facts_diff((baseline or {}).get("facts") or {}, facts)
            if baseline and baseline["commit"] != commit
            else []
        ),
    }


def schema_problems(snapshot: Snapshot) -> list[str]:
    """Opening the release as Loom will: the plans resolve, hints name only
    what the schema has, and every predicate group meets the contract
    (contract.py, without WARP's scripts). Imported here: the adapter itself
    loads snapshots."""
    from apps.warp.core import contract, warp_adapter

    try:
        schema = warp_adapter.open_schema(snapshot)
        schema.derivation_plan  # noqa: B018 - computing it validates it
        schema.check_plan  # noqa: B018
    except Exception as exc:  # any failure here is a reason not to approve
        return [f"the schema does not open as Loom uses it: {exc}"]
    problems = warp_adapter.hint_problems(schema)
    for group in contract.check(schema)["groups"]:
        problems += [
            f"contract, {group['group']}: {line}" for line in group["breaches"]
        ]
    return problems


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
        meta, raw_name = entry.split(b"\t", 1)
        mode, kind, blob = meta.decode().split()
        path = raw_name.decode("utf-8")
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


def resolve_schema(paths: Any) -> str | None:
    """The WARP schema path in a commit or snapshot.

    WARP moved its core schema from src/warp/schema/warp.yaml to warp.yaml at
    the repo root; prefer the root path and fall back to the legacy location so
    previously approved snapshots remain verifiable.
    """
    for candidate in SCHEMA_CANDIDATES:
        if candidate in paths:
            return candidate
    return None


def schema_facts(files: dict[str, bytes]) -> dict[str, Any]:
    """What a manifest records about the schema, read with plain YAML.

    Full import resolution is the adapter's job (Step 2); this is enough to
    tell one release from another and to see that its imports are present.
    """
    facts: dict[str, Any] = {}
    schema_rel = resolve_schema(files)
    if schema_rel is not None:
        schema = yaml.safe_load(files[schema_rel]) or {}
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
        text = files[UPSTREAM].decode("utf-8", "replace")
        facts["upstream_provenance"] = re.findall(r"\b[0-9a-f]{40}\b", text)
        # UPSTREAM.md's table: | <file>.yaml | <source> | <commit> |
        facts["upstream"] = {
            name: commit
            for name, commit in re.findall(
                r"(?m)^\|\s*([\w.-]+\.yaml)\s*\|.*\|\s*([0-9a-f]{40})\s*\|\s*$", text
            )
        }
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


def missing_imports(files: dict[str, Any], schema: str | None = None) -> list[str]:
    """Local imports, followed recursively, that the snapshot does not hold."""
    resolved = schema or resolve_schema(files) or SCHEMA
    missing, seen, queue = [], set(), [resolved]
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
            joined = f"{base}/{name}.yaml" if base else f"{name}.yaml"
            target = os.path.normpath(joined).replace("\\", "/")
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
    for name, commit in sorted((expect.get("upstream") or {}).items()):
        found = (facts.get("upstream") or {}).get(name)
        if found != commit:
            problems.append(
                f"UPSTREAM.md records {name} at {found or 'no commit'}, expected {commit}"
            )
    for script, version in sorted((expect.get("rule_versions") or {}).items()):
        compare(
            f"{script} rule", (facts.get("rule_versions") or {}).get(script), version
        )
    if expect.get("groups") is not None:
        found = sorted(group["group"] for group in facts.get("groups") or [])
        if found != sorted(expect["groups"]):
            problems.append(
                f"predicate groups are {found}, expected {sorted(expect['groups'])}"
            )
    return problems


def approval_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """What `approve` records about a release, in the shape `expect` checks."""
    camo = facts.get("camo") or {}
    return {
        "schema_version": facts.get("version"),
        "camo_version": camo.get("version"),
        "camo_schema_sha256": camo.get("sha256"),
        "upstream": dict(facts.get("upstream") or {}),
        "renderer_rule": facts.get("renderer_rule"),
        "groups": [group["group"] for group in facts.get("groups") or []],
        "rule_versions": dict(facts.get("rule_versions") or {}),
    }


def facts_diff(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """How one release's approved facts differ from another's, in words."""
    lines = []
    for key in ("schema_version", "camo_version", "renderer_rule"):
        if old.get(key) != new.get(key):
            lines.append(f"{key}: {old.get(key)} -> {new.get(key)}")
    before, after = set(old.get("groups") or []), set(new.get("groups") or [])
    lines += [f"group added: {name}" for name in sorted(after - before)]
    lines += [f"group removed: {name}" for name in sorted(before - after)]
    for kind in ("upstream", "rule_versions"):
        a, b = old.get(kind) or {}, new.get(kind) or {}
        for name in sorted(set(a) | set(b)):
            if a.get(name) != b.get(name):
                lines.append(
                    f"{name}: {a.get(name) or 'absent'} -> {b.get(name) or 'absent'}"
                )
    return lines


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
                    f"but the registry records {config.commit}.",
                    [
                        "The tag may be stale or moved. Run `git fetch --tags --force origin` "
                        "in the checkout and compare; do not move a published tag to match.",
                        "To use another release, acquire it with --revision and approve it.",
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
    schema_rel = resolve_schema(contents)
    problems = [
        f"required file missing from commit: {pattern}"
        for pattern in missing_required(set(contents), config.required)
    ]
    if schema_rel is None:
        problems.append(f"required file missing from commit: {SCHEMA}")
    else:
        problems += [
            f"schema import not in commit: {path}"
            for path in missing_imports(contents, schema_rel)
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
            f"snapshot is commit {manifest.get('commit')}, expected {wanted}"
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
    schema_rel = resolve_schema(files)
    problems += [
        f"required file missing: {pattern}"
        for pattern in missing_required(set(files), config.required)
    ]
    if schema_rel is None:
        problems.append(f"required file missing: {SCHEMA}")
    else:
        problems += [
            f"schema import not in snapshot: {path}"
            for path in missing_imports(contents, schema_rel)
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
        rel = resolve_schema(self.manifest.get("files") or {})
        if rel is not None and (self.root / rel).is_file():
            return self.path(rel)
        for candidate in SCHEMA_CANDIDATES:
            if (self.root / candidate).is_file():
                return self.path(candidate)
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
        """What the registry says this release cannot do for `capability`."""
        return [
            item
            for item in self.config.known_limitations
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
    config: DependencyConfig | Path | str | None = None,
    *,
    commit: str | None = None,
    cache: bool = True,
) -> Snapshot:
    """An approved release's snapshot, verified; the default without `commit`.
    Offline: never runs git.

    Verification is repeated once per process per snapshot; a long-running
    server that wants to notice tampering after start passes cache=False.
    """
    if not isinstance(config, DependencyConfig):
        config = load_config(config, commit)
    directory = config.snapshot_dir
    key = (str(directory.resolve()), config.commit)
    if cache and key in _LOADED:
        return _LOADED[key]
    if not directory.is_dir():
        raise SnapshotError(
            f"No WARP snapshot for {config.commit} in {config.snapshot_root}. "
            f"Run `python manage.py warp acquire --revision {config.commit}` "
            "(needs the local WARP checkout, not the network)."
        )
    snapshot = Snapshot(directory.resolve(), verify_snapshot(directory, config), config)
    if cache:
        _LOADED[key] = snapshot
    return snapshot


# --- command line ------------------------------------------------------------


def _summary(snapshot: Snapshot) -> dict[str, Any]:
    return {
        **snapshot.provenance(),
        "root": str(snapshot.root),
        "groups": [g["group"] for g in snapshot.manifest.get("groups") or []],
        "known_limitations": [item["id"] for item in snapshot.config.known_limitations],
        "environment_at_acquisition": snapshot.manifest.get("environment"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "command", choices=("acquire", "approve", "list", "verify", "show")
    )
    parser.add_argument("commit", nargs="?", help="approve: the acquired commit")
    parser.add_argument("--registry", type=Path)
    parser.add_argument(
        "--revision", help="acquire: this commit or tag instead of the default release"
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="acquire: re-read the commit even if a snapshot exists; it must be identical",
    )
    parser.add_argument(
        "--default",
        action="store_true",
        help="approve: make it the release new projects pin",
    )
    parser.add_argument("--commit", dest="only", help="verify/show: this release")
    parser.add_argument(
        "--all", action="store_true", help="verify: every approved release"
    )
    args = parser.parse_args(argv)
    try:
        registry = load_registry(args.registry)
        if args.command == "acquire":
            if args.revision and registry.entry(args.revision):
                # An approved commit: acquired as that release, with its tag
                # checked and its limitations recorded in the manifest.
                config, revision = registry.config(args.revision), None
            elif args.revision:
                config, revision = registry.for_acquisition(), args.revision
            else:
                config, revision = registry.config(), None
            directory = acquire(config, revision, args.refresh)
            print(f"Snapshot ready: {directory}")
            if registry.entry(directory.name) is None:
                print(
                    f"Not approved yet. Review it, then run "
                    f"`python manage.py warp approve {directory.name}`."
                )
            return 0
        if args.command == "approve":
            if not args.commit:
                parser.error("approve needs the commit to approve")
            report = approve(registry, args.commit, make_default=args.default)
            print(
                f"Approved WARP {report['facts']['schema_version']} @ "
                f"{report['commit'][:12]}"
                + (" as the default release." if report["default"] else ".")
            )
            print("Groups: " + ", ".join(report["facts"]["groups"]))
            for line in report["changes"]:
                print(f"  {line}")
            return 0
        if args.command == "list":
            for commit in registry.commits:
                entry = registry.entry(commit) or {}
                facts = entry.get("facts") or {}
                present = (registry.snapshot_root / commit).is_dir()
                print(
                    f"{'*' if commit == registry.default else ' '} {commit[:12]} "
                    f"{entry.get('tag') or '-':<16} WARP {facts.get('schema_version')}  "
                    f"{len(facts.get('groups') or [])} groups  "
                    + ("acquired" if present else "NOT ACQUIRED")
                )
            return 0
        # None is the default release, and `config` says if there is none.
        chosen: list[str | None] = (
            list(registry.commits) if args.all else [args.only or registry.default]
        )
        for selected in chosen:
            snapshot = load(registry.config(selected), cache=False)
            if args.command == "verify":
                print(
                    f"OK: WARP {snapshot.schema_version} @ {snapshot.commit[:12]}, "
                    f"{len(snapshot.manifest['files'])} files verified."
                )
            else:
                print(json.dumps(_summary(snapshot), indent=2))
        return 0
    except SnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
