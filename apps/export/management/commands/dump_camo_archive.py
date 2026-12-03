"""Archive every piece of CAMO-era data before the upgrade to WARP-only Loom.

    python manage.py dump_camo_archive camo-archive/
    python manage.py dump_camo_archive camo-archive/ --skip-media

Run this on the last CAMO release (tag `camo-final`), *before* migrating to the
WARP-only release: those migrations drop CausalGraph/Node/Edge, the schema
registry and the legacy CAMO interstitial papers. See
docs/operations/upgrade-to-warp.md for the full procedure (pg_dump and dumpdata
come first; this command is the human-readable copy).

Unlike `export_graph`, nothing here validates: a graph that no longer fits its
schema is exactly the kind of data an archive must not lose. A graph that cannot
be serialized at all is recorded in `errors.json` and the run carries on.

Layout of <outdir>:

    graphs/<project_pk>/graph-<pk>.yaml   serialize_graph() output + a `_loom` block
    schemas/camo-<version>-<pk>.yaml      every SchemaVersion's LinkML text
    interstitial-legacy/<identifier>/     legacy CAMO interstitial papers:
        state.json                        the stored review state
        files/                            the paper's working directory (unless --skip-media)
    errors.json                           what could not be archived, and why
    manifest.json                         counts, versions and the SHA-256 of every file
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml
from django.core.management.base import BaseCommand, CommandError

from loom import __version__

MANIFEST_FORMAT = "loom-camo-archive/1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _loom_block(graph) -> dict:
    """What Loom knew about a graph beyond the CAMO payload."""
    document = graph.document
    edges = graph.edges.order_by("edge_id").values_list("edge_id", "status", "origin")
    nodes = graph.nodes.order_by("node_id").values_list("node_id", "origin")
    return {
        "graph_pk": graph.pk,
        "graph_status": graph.status,
        "project_pk": document.project_id,
        "project": document.project.name,
        "document_pk": document.pk,
        "document_title": document.title,
        "document_doi": document.doi,
        "document_sha256": document.sha256,
        "annotator": graph.annotator.username,
        "schema_version": graph.schema_version.version,
        "schema_sha256": graph.schema_version.sha256,
        "ontology_snapshot_pk": graph.ontology_snapshot_id,
        "created_at": graph.created_at.isoformat(),
        "updated_at": graph.updated_at.isoformat(),
        "edge_status": {
            edge_id: {"status": status, "origin": origin}
            for edge_id, status, origin in edges
        },
        "node_origin": {node_id: origin for node_id, origin in nodes},
    }


class Command(BaseCommand):
    help = (
        "Archive CAMO graphs, schema versions and legacy CAMO interstitial papers "
        "(no validation) before upgrading to WARP-only Loom"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "outdir", help="Directory to write (must be empty or absent)"
        )
        parser.add_argument(
            "--skip-media",
            action="store_true",
            help="Do not copy legacy interstitial papers' working files",
        )

    def handle(self, *args, **options):
        out = Path(options["outdir"])
        if out.exists() and any(out.iterdir()):
            raise CommandError(f"{out} is not empty; choose a new directory")
        out.mkdir(parents=True, exist_ok=True)

        errors: list[dict] = []
        counts = {
            "graphs": self._dump_graphs(out, errors),
            "schemas": self._dump_schemas(out),
            "interstitial_legacy_papers": self._dump_legacy_papers(
                out, errors, copy_media=not options["skip_media"]
            ),
        }
        counts["errors"] = len(errors)
        _write_text(out / "errors.json", json.dumps(errors, indent=2) + "\n")

        files = {
            str(path.relative_to(out)): _sha256(path)
            for path in sorted(out.rglob("*"))
            if path.is_file() and path.name != "manifest.json"
        }
        manifest = {
            "format": MANIFEST_FORMAT,
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "loom_version": __version__,
            "counts": counts,
            "files": files,
        }
        _write_text(out / "manifest.json", json.dumps(manifest, indent=2) + "\n")

        style = self.style.WARNING if errors else self.style.SUCCESS
        self.stdout.write(
            style(
                f"Archived {counts['graphs']} graph(s), {counts['schemas']} schema "
                f"version(s), {counts['interstitial_legacy_papers']} legacy "
                f"interstitial paper(s) to {out} ({len(errors)} error(s); "
                "see errors.json)"
            )
        )

    # --- graphs -----------------------------------------------------------------

    def _dump_graphs(self, out: Path, errors: list[dict]) -> int:
        from apps.annotation.models import CausalGraph
        from apps.export.serializer import serialize_graph

        written = 0
        graphs = CausalGraph.objects.select_related(
            "document__project", "annotator", "schema_version"
        ).order_by("pk")
        for graph in graphs.iterator():
            try:
                data = serialize_graph(graph)
                data["_loom"] = _loom_block(graph)
                text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            except Exception as exc:  # archive everything we can; record the rest
                errors.append(
                    {
                        "kind": "graph",
                        "pk": graph.pk,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                continue
            project = graph.document.project_id
            _write_text(out / "graphs" / str(project) / f"graph-{graph.pk}.yaml", text)
            written += 1
        return written

    # --- schemas ----------------------------------------------------------------

    def _dump_schemas(self, out: Path) -> int:
        from apps.schemas.models import SchemaVersion

        written = 0
        for schema in SchemaVersion.objects.order_by("pk"):
            name = f"camo-{schema.version}-{schema.pk}.yaml"
            _write_text(out / "schemas" / name, schema.linkml_yaml)
            written += 1
        return written

    # --- legacy interstitial papers ----------------------------------------------

    def _dump_legacy_papers(
        self, out: Path, errors: list[dict], *, copy_media: bool
    ) -> int:
        from apps.interstitial.engine.review_state import is_legacy
        from apps.interstitial.models import InterstitialPaper
        from apps.interstitial.store import papers_root

        written = 0
        root = papers_root()
        for paper in InterstitialPaper.objects.order_by("pk").iterator():
            if not is_legacy(paper.state or {}):
                continue
            target = out / "interstitial-legacy" / paper.identifier
            record = {
                "identifier": paper.identifier,
                "assignment_pk": paper.assignment_id,
                "predicate_group": paper.predicate_group,
                "created_at": paper.created_at.isoformat(),
                "updated_at": paper.updated_at.isoformat(),
                "state": paper.state,
            }
            _write_text(
                target / "state.json",
                json.dumps(record, indent=2, ensure_ascii=False, default=str) + "\n",
            )
            if copy_media:
                source = root / paper.identifier
                if source.is_dir():
                    shutil.copytree(source, target / "files")
                else:
                    errors.append(
                        {
                            "kind": "interstitial_media",
                            "identifier": paper.identifier,
                            "error": f"working directory {source} not found",
                        }
                    )
            written += 1
        return written
