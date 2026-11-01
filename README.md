# Loom

[![CI](https://github.com/timalamenciak/loom/actions/workflows/ci.yml/badge.svg)](https://github.com/timalamenciak/loom/actions/workflows/ci.yml)
[![Coverage](https://codecov.io/gh/timalamenciak/loom/graph/badge.svg)](https://codecov.io/gh/timalamenciak/loom)
[![Latest release](https://img.shields.io/github/v/release/timalamenciak/loom)](https://github.com/timalamenciak/loom/releases)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

This is a self-hosted annotation workbench for annotating PDFs with [LinkML](https://linkml.io/) schema. It is currently designed for the [Causal Mosaic (CAMO) schema](https://github.com/timalamenciak/causalmosaic). Annotators open PDFs, highlight evidence, decompose entities into ELMO nodes, and annotate causal edges across CAMO's four layers. Loom exports LinkML-validated CAMO instance graphs for downstream EcoWeaver pipelines.

Current stable version: **1.1.0**

Loom is released under the [MIT License](LICENSE).

## What is implemented

- Project membership, per-document assignment, review, and adjudication
- PDF upload, RIS and RIS/PDF bundle import, canonical-text extraction, and spans
- Schema-derived node and edge forms pinned to each project and graph
- Project-pinned ontology snapshots with local search and queued loading
- Active/idle/open time tracking for annotation sessions
- Audited graph writes and LinkML-validated YAML export with SHA-256 provenance
- Bulk import/export of a graph's nodes and edges as Excel or YAML, with a
  preview-before-apply diff and an optional full-sync (delete-missing) mode
- Deterministic Rosetta statements and fuzzy cognitive map weights

Full graph validation runs on export; final submission always succeeds for
the annotator, and any validation issues are flagged for reviewer/admin
follow-up instead of blocking.

## Requirements

- Python 3.11+
- PostgreSQL 16 (via Docker or native)
- Docker + Docker Compose (recommended for development)

## Quick start (Docker)

```bash
# 1. Clone and enter the repo
git clone <repo-url>
cd loom

# 2. Configure environment
cp .env.example .env
# Edit .env: set SECRET_KEY to a long random string

# 3. Build and start
make build
docker compose up -d

# 4. Run migrations and create the first admin user
make migrate
make superuser

# 5. Load a bundled CAMO schema
docker compose exec web python manage.py load_schema config/schema/camo-0.7.4.yaml --activate

# 6. (Optional) Load local ontologies (ELMO); public ones are served by TS4NFDI
docker compose exec web python manage.py load_ontology --all
```

Open http://localhost:8000 and log in.

Project owners can then open **Project → Settings** to pin a LinkML schema,
review automatically inferred ontology requirements, select additional
configured ontologies, or delete the project. Ontology downloads run in the
`ontology-worker` Compose service so large term sets do not block web requests.

## Environment variables

All variables live in `.env` (copied from `.env.example`). Never commit `.env`.

| Variable | Required | Default | Description |
|---|---|---|---|
| `SECRET_KEY` | Yes | — | Django secret key — generate with `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DEBUG` | No | `True` | Set to `False` in production |
| `DB_NAME` | No | `loom` | Postgres database name |
| `DB_USER` | No | `loom` | Postgres user |
| `DB_PASSWORD` | No | `loom` | Postgres password |
| `DB_HOST` | No | `db` | Postgres host (`db` = Docker service name) |
| `DB_PORT` | No | `5432` | Postgres port |
| `ALLOWED_HOSTS` | Prod | — | Comma-separated hostnames, e.g. `loom.example.com` |
| `CSRF_TRUSTED_ORIGINS` | Prod proxy | — | Comma-separated HTTPS origins |
| `DB_CONN_MAX_AGE` | No | `60` | Persistent database connection lifetime in seconds |
| `LOOM_MAX_PDF_UPLOAD_MB` | No | `2048` | Per-PDF upload limit |
| `LOOM_MAX_RIS_UPLOAD_MB` | No | `10` | RIS upload limit |
| `LOOM_MAX_BUNDLE_UPLOAD_MB` | No | `2048` | Compressed RIS/PDF bundle limit |
| `LOOM_MAX_BUNDLE_UNCOMPRESSED_MB` | No | `2048` | Expanded bundle safety limit |
| `LOOM_MAX_GRAPH_IMPORT_UPLOAD_MB` | No | `25` | Bulk Excel/YAML graph import upload limit |
| `LOOM_IMPORT_PLAN_TTL_MIN` | No | `15` | Minutes a previewed bulk import stays valid before Apply must re-upload |
| `GUNICORN_CMD_ARGS` | No | `--timeout=300` | Gunicorn options; allows large bundle file I/O to finish |

## Running without Docker

```bash
# Install dependencies (pinned versions for reproducibility)
pip install -r requirements.lock
pip install -e ".[dev]"

# Start Postgres separately (must match .env credentials)

# Apply migrations
python manage.py migrate

# Load a schema and (optionally) ontologies
python manage.py load_schema config/schema/camo-0.7.4.yaml --activate
python manage.py load_ontology --all

# Create admin user
python manage.py createsuperuser

# Start development server
python manage.py runserver
```

## Management commands

```bash
# Schema
python manage.py load_schema config/schema/camo-0.7.4.yaml --activate
python manage.py list_schemas

# Projects and documents
python manage.py create_project "My Project" --admin <username>
python manage.py import_ris <project_id> refs.ris
python manage.py attach_pdf <document_id> paper.pdf

# Ontologies (local backend only; TS4NFDI-served ones need no load)
python manage.py load_ontology elmo
python manage.py load_ontology --all
python manage.py process_ontology_loads       # process queued project loads once
python manage.py process_ontology_loads --watch
python manage.py prune_ontology_releases      # report unreferenced cache; --apply --actor <admin>

# Export and validation (export always validates before writing)
python manage.py export_graph <graph_id> -o out.yaml
python manage.py validate_graph <graph_id>

# Bulk import/export of nodes and edges (Excel or YAML; web UI also
# available under each graph's Export page)
python manage.py export_import_template <graph_id> -o template.xlsx
python manage.py import_nodes_edges <graph_id> template.xlsx           # dry-run report only
python manage.py import_nodes_edges <graph_id> template.xlsx --apply   # commit
python manage.py import_nodes_edges <graph_id> template.xlsx --apply --full-sync  # also delete rows missing from the file

# Schema upgrades (see docs/operations.md, "Upgrading the CAMO schema")
python manage.py check_ui_config --schema-version 0.8.0
python manage.py activate_schema 0.8.0                  # new projects only
python manage.py migrate_graph <graph_id> --to-version 0.8.0 --dry-run
python manage.py migrate_graph <graph_id> --to-version 0.8.0 --apply --actor <admin>
```

## Development workflow

```bash
make dev          # docker compose up (attach)
make stop         # docker compose down
make migrate      # run pending migrations
make lint         # ruff + black check
make fmt          # ruff + black auto-fix
make test         # pytest against the configured database
make clean        # remove containers, volumes, caches
```

`make test` uses the configured PostgreSQL database. When PostgreSQL or Docker
is unavailable, run the complete suite with the local SQLite fallback:

```bash
# macOS/Linux
DJANGO_SETTINGS_MODULE=loom.settings.test_sqlite pytest

# PowerShell
$env:DJANGO_SETTINGS_MODULE="loom.settings.test_sqlite"; pytest
```

CI runs Ruff, Black, migration-drift and production-deployment checks before
the PostgreSQL-backed automated test suite.

### Upgrading a development or self-hosted instance

After `git pull` and rebuilding the image, the database still needs to catch
up with any new migrations — rebuilding the container alone does not apply
them:

```bash
make build
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py check_ui_config
docker compose exec web python manage.py makemigrations --check --dry-run
```

`check_ui_config` warns if `config/loom_ui.yaml` has drifted from the active
CAMO schema; the `makemigrations --check` run confirms no model change shipped
without a migration. Loading a newer CAMO schema is a separate, deliberate step
(see `load_schema` under Management commands) and never happens automatically
as part of a code upgrade — the active schema per project only changes when an
admin chooses to activate one.

For a production deployment, follow the full backup-then-upgrade runbook in
[docs/operations.md](docs/operations.md#upgrades-and-rollback) instead, which
also covers the deploy checks and `collectstatic`.

## Production deployment

1. Set `DEBUG=False` and `ALLOWED_HOSTS` in `.env`.
2. Use `loom.settings.prod` as the settings module (`DJANGO_SETTINGS_MODULE`).
3. Serve static files with WhiteNoise (already configured) or an upstream proxy.
4. Run `python manage.py collectstatic --noinput` during deployment.
5. Run with gunicorn: `gunicorn loom.wsgi:application --bind 0.0.0.0:8000`
6. Put Nginx or Caddy in front for TLS termination.

The container uses `/opt/loom` as its application directory. Compose deployments
that keep uploaded PDFs in a volume should mount media at `/opt/loom/media`.
For live code editing on a server, bind-mount `/opt/loom:/opt/loom` and keep
`/opt/loom/media` on a separate named volume.

`prod.py` enforces `SECURE_SSL_REDIRECT`, secure cookies, and HSTS. Ensure your
proxy passes the `X-Forwarded-Proto` header accurately. See the
[operations runbook](docs/operations.md) for health probes, backups, restore
drills, and upgrade guidance.

## Project structure

```
loom/
  manage.py
  pyproject.toml
  loom/settings/        # base.py, dev.py, prod.py
  apps/
    accounts/           # users and roles (annotator, reviewer, admin)
    projects/           # projects, memberships, document assignments
    schemas/            # CAMO LinkML versions, SchemaView wrapper
    documents/          # PDF upload, RIS import, text extraction
    annotation/         # graphs, nodes, edges, annotation UI
    ontology/           # local ontology term index and search
    export/             # YAML/Excel serializer, LinkML validation, Rosetta/FCM
                        # rendering, bulk import/export (preview → apply)
    audit/              # append-only AuditEvent log
  config/
    schema/             # CAMO LinkML files (e.g. camo-0.4.0.yaml)
    loom_ui.yaml        # UI hints sidecar (ontology routing, widget overrides)
    ontologies.yaml     # ontology sources (TS4NFDI or local) and preload list
  static/js/            # pdf-viewer.js, span-select.js, ontology-autocomplete.js
  templates/
  tests/
```

## Roles

| Role | Capabilities |
|---|---|
| `annotator` | Create/edit nodes and edges on assigned documents; submit work |
| `reviewer` | View all annotators' graphs; adjudicate edges (complete→reviewed→gold) |
| `admin` | All reviewer capabilities + manage members, assignments, export CSVs |

Roles are per-project. A user can be an admin in one project and an annotator in another.

## Annotation access and lifecycle

Project membership permits document viewing, but graph and span changes require a
document assignment for the current user. Assignments in `assigned`,
`in_progress`, or `returned` state are editable. Opening assigned or returned
work moves it to `in_progress`; submitting it moves it to `submitted` and makes
the annotation read-only. A reviewer or project admin can return submitted work
from the review screen, after which the annotator can resume it.

Reviewers and administrators use the document review screen to inspect all
assigned graphs and adjudicate completed edges. Their project role does not, by
itself, allow them to modify an annotator's graph through the annotation UI.

Spans are private working records belonging to the annotator who created them.
Reviewers see their effect through the graph and exported edge provenance rather
than sharing a mutable document-wide span list.

## Related software

Several general-purpose annotation platforms exist, but none target the Causal
Mosaic schema or the ELMO node decomposition that CAMO requires:

- **brat** — lightweight span-and-relation annotator; no schema introspection,
  no LinkML export, no multi-layer causal decomposition.
- **INCEpTION** — feature-rich Java platform with ontology linking and custom
  annotation layers, but not designed around a LinkML schema as the single
  source of truth. A schema update requires reconfiguring INCEpTION project
  settings manually.
- **Doccano** — sequence-labelling focus; good for NER but lacks the
  edge-attribute depth CAMO demands (15 causal features, evidential basis,
  philosophical account).
- **Prodigy** — commercial tool with strong active-learning integration; no
  LinkML support; per-seat licensing limits Evidence Jam scale-up.
- **CATMA** — TEI-based; well suited to literary text; not designed for
  structured causal claims or graph export.

Loom's distinguishing features are: (1) forms and validation derived directly
from the active LinkML schema so adding a CAMO slot requires no code change;
(2) JSONB storage that survives schema evolution without migrations; and (3)
SHA-256 provenance and schema pinning on every export for reproducibility.

---

## Limitations

- **Single-user span model.** Spans are private to the annotator who created
  them. Real-time collaborative span editing on the same document is not
  supported.
- **Public ontologies require network access.** ENVO, PATO, GO and other
  public terminologies are searched live on TS4NFDI. In network-restricted
  deployments only locally loaded vocabularies (e.g. ELMO) autocomplete, and
  annotators fall back to free text for the rest.
- **No real-time collaborative editing.** Two annotators can work on the same
  project simultaneously but not on the same document at the same time without
  risking conflicting graph states.
- **PDF display only.** Loom uses PDF.js for document display; span offsets
  are derived from extracted canonical text, not PDF coordinates. Heavily
  scanned or image-only PDFs may have reduced extraction quality.

---

## Versioning

Loom follows semantic versioning:

- Patch releases fix behavior without changing supported workflows.
- Minor releases add or revise application workflows without breaking
  existing ones.
- Major releases may break annotation workflows or management command
  interfaces.
- The CAMO schema has its own independently pinned version on every graph.

Update `loom/__init__.py` for an application release. Do not manually change
the exporter version or duplicate the package version elsewhere.

## Citing Loom

If you use Loom in published research, please cite it using the metadata in
[`CITATION.cff`](CITATION.cff). A formatted citation is:

> Alamenciak, T. (2026). *Loom: A Schema-Driven Annotation Workbench for
> Causal Mosaic Graphs* (v0.3.0).
> https://github.com/timalamenciak/loom

GitHub's "Cite this repository" button (upper right of the repo page) will
generate formatted citations from `CITATION.cff` automatically.
