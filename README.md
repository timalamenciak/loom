# Loom

[![CI](https://github.com/timalamenciak/loom/actions/workflows/ci.yml/badge.svg)](https://github.com/timalamenciak/loom/actions/workflows/ci.yml)
[![Coverage](https://codecov.io/gh/timalamenciak/loom/graph/badge.svg)](https://codecov.io/gh/timalamenciak/loom)
[![Latest release](https://img.shields.io/github/v/release/timalamenciak/loom)](https://github.com/timalamenciak/loom/releases)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Loom is a self-hosted workbench for annotating scientific papers with
[WARP](https://github.com/timalamenciak/warp), the SEPIO profile for ecological
evidence that EcoWeaver uses. Annotators turn what a paper says into WARP
statements: a claim of one of WARP's predicate groups (causal, interaction,
recommendation, tolerance, cost, implementation, criteria ...) about nodes
defined from WARP's node templates, anchored to the passages it comes from.
Loom checks every statement against WARP, runs WARP's own derivation, check and
rendering scripts, and exports a WARP `StatementSet` for downstream EcoWeaver
pipelines.

Loom is released under the [MIT License](LICENSE).

## Documentation

The documentation in [`docs/`](docs/index.md) is in two parts:

- **User documentation** ([`docs/user-guide/`](docs/user-guide/index.md)) for
  annotators, reviewers and project admins working in the browser. Loom's
  **Help** page carries short walkthroughs of both workflows.
- **Technical documentation** for whoever runs a server or changes the code:
  [operations](docs/operations.md), [site administration](docs/admin-guide.md),
  [development](docs/development.md), [architecture](docs/architecture.md),
  [data model](docs/data-model.md) and the
  [interstitial workflow](docs/interstitial/README.md).

To read it as a site: `pip install -e ".[docs]"`, then `mkdocs serve`.

## What is implemented

- Projects, membership and roles, per-document assignment, review and
  adjudication
- A project dashboard: documents by stage (needs review, in progress,
  unassigned, reviewed), search and filters, and bulk assignment
- PDF upload, RIS and RIS/PDF bundle import, and one docling conversion per
  document whose text every annotator's passages index; uploaded PDFs take
  their bibliographic record from Crossref
- Two workflows, chosen per annotator and document:
  - **manual**: select passages and fill WARP forms (statements, nodes from
    node templates, supporting records), with term lookup in WARP's register
    and online vocabularies;
  - **interstitial sentences**: a model writes one sentence per finding, the
    annotator verifies each one, a model fits it to a WARP statement and the
    annotator accepts each statement; optionally a second model judges the
    work, and every paper adds to a parallel corpus for research on
    extraction
- Forms, checks, workbooks and export derived from the project's pinned WARP
  release, so a predicate group added to WARP needs no Loom code
- WARP's own checks and plain-language rendering of every statement
- Excel workbooks of a manual annotation, imported with a preview before
  anything is written; a graph preview of statements and nodes
- Active/idle/open time tracking with a per-project time-on-task report, and
  an audit trail of every write, with SHA-256 and the WARP commit on every
  export and import

## Requirements

- Python 3.12+
- PostgreSQL 16 (via Docker or native)
- Docker + Docker Compose (recommended for development)
- A clone of the [WARP repository](https://github.com/timalamenciak/warp), to
  acquire the release Loom runs on (not needed at run time)

## Quick start (Docker)

```bash
# 1. Clone and enter the repo, with WARP beside it
git clone <repo-url> loom
git clone https://github.com/timalamenciak/warp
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

# 5. Copy the default approved WARP release into a verified snapshot. This
#    reads the WARP checkout at ../warp (or $WARP_CHECKOUT), so run it on the
#    host; it needs Python and PyYAML, not Django. The containers see the
#    snapshot through the bind mount.
python -m apps.warp.core.warp_snapshot acquire
docker compose exec web python manage.py warp verify --all
```

Open http://localhost:8000 and log in. Create a project, load references, and
assign documents; the `interstitial-worker` service converts each PDF with
docling, after which it can be annotated.

Snapshots live in `config/warp/snapshots/` and are not committed; the registry
(`config/warp/registry.yaml`) records which releases are approved and what each
one is, and every load verifies the snapshot against it. See
[site administration](docs/admin-guide.md) for approving a new WARP release,
and [Run a project](docs/user-guide/project-admin.md#the-warp-release) for
moving a project to it.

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
| `LOOM_MAX_BUNDLE_FILES` | No | `1000` | Most files in one RIS/PDF bundle |
| `LOOM_MAX_ZIP_COMPRESSION_RATIO` | No | `200` | Largest compression ratio a bundle may have |
| `LOOM_MAX_WORKBOOK_UPLOAD_MB` | No | `20` | WARP workbook import upload limit |
| `ECOSKOS_VERSION` | No | — | Pin the active ecoskos release (default: the one imported with `--activate`) |
| `ECOSKOS_MINT_THRESHOLD` | No | `2` | Source documents that make a term-gap cluster ready |
| `ECOSKOS_REPO` | No | — | `owner/name` of the ecoskos repository term requests open issues in |
| `ECOSKOS_GITHUB_TOKEN` | No | — | Token that may open those issues; without it curators export the batch |
| `WARP_CHECKOUT` | No | `../warp` | WARP checkout that `warp acquire` copies releases from |
| `WARP_CONFIG_DIR` | No | `config/warp` | Where the registry, hints and snapshots live |
| `WARP_MAX_WORKERS` | No | `2` | WARP script processes kept running, one per pinned release |
| `ANTHROPIC_API_KEY` | No | — | Default key for Anthropic model endpoints (interstitial workflow) |
| `INTERSTITIAL_CONFIG_DIR` | No | `config/interstitial` | Model profiles file location |
| `INTERSTITIAL_DATA_DIR` | No | `media/interstitial/papers` | Interstitial papers' working files |
| `INTERSTITIAL_CACHE_DIR` | No | `media/interstitial/cache` | Term and bibliographic lookup caches |
| `REDIS_URL` | Prod | `redis://cache:6379/1` | Shared cache for `loom.settings.prod` |
| `SECURE_HSTS_SECONDS` | No | `31536000` | HSTS max-age in production |
| `SECURE_HSTS_PRELOAD` | No | off | Opt in to HSTS preload; see the operations runbook |
| `GUNICORN_CMD_ARGS` | No | `--timeout=300` | Gunicorn options; allows large bundle file I/O to finish |

## Running without Docker

```bash
# Install dependencies (pinned versions for reproducibility)
pip install -r requirements.lock
pip install -e ".[dev,nlp,docs]"    # tests, spaCy model, MkDocs (what CI installs)
pip install -e ".[interstitial]"    # docling and model clients, for the worker

# Start Postgres separately (must match .env credentials)
python manage.py migrate
python manage.py createsuperuser
python manage.py warp acquire          # the default approved release

python manage.py runserver           # the web app
python manage.py process_jobs --watch  # the worker, in another shell
```

## Management commands

```bash
# Projects and documents
python manage.py create_project "My Project" --admin <username>
python manage.py import_ris <project_id> refs.ris
python manage.py attach_pdf <document_id> paper.pdf
python manage.py convert_documents --project <id>    # queue docling conversions
python manage.py fill_bibliography [--project <id>]  # Crossref records for earlier PDF uploads

# WARP releases
python manage.py warp acquire --revision <tag>       # copy a release into a snapshot
python manage.py warp approve <commit> [--default]   # review its facts, run the contract, record it
python manage.py warp list|verify|show|groups
python manage.py warp contract [--scripts]           # every group gets a form, binds, checks, round-trips

# The worker: docling conversion, interstitial steps, WARP checks of manual annotations
python manage.py process_jobs --watch

# Interstitial
python manage.py import_llm_endpoints                # copy config/interstitial/web_models.yaml
python manage.py interstitial warp_cli --help        # the engine's command-line tools
python manage.py interstitial prune_paper_dirs       # list orphaned paper directories
```

Exports, workbooks and imports are in the web interface: each annotation's
page has **Download StatementSet** and **Workbook**, and an export is offered only when
exactly what would be written passes WARP's checks.

## Development workflow

```bash
make dev          # docker compose up (attach)
make stop         # docker compose down
make migrate      # run pending migrations
make lint         # ruff + black check
make fmt          # ruff + black auto-fix
make test         # pytest against the configured database
make clean        # remove containers, volumes, caches
./validate.sh     # the quality gate CI runs
```

`make test` uses the configured PostgreSQL database. When PostgreSQL or Docker
is unavailable, run the suite with the local SQLite fallback:

```bash
# macOS/Linux
DJANGO_SETTINGS_MODULE=loom.settings.test_sqlite pytest

# PowerShell
$env:DJANGO_SETTINGS_MODULE="loom.settings.test_sqlite"; pytest
```

Tests that need a WARP snapshot skip without one; `pytest -m slow` runs the
ones that call WARP's scripts for real.

### Upgrading a development or self-hosted instance

After `git pull` and rebuilding the image, apply new migrations; rebuilding the
container alone does not:

```bash
make build
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py warp verify --all
```

A code upgrade never changes the WARP release a project uses: moving a project
to another approved release is a deliberate step on its settings page, after
reading the upgrade report. An instance that still holds CAMO-era data must
follow [Upgrading to WARP-only Loom](docs/upgrade-to-warp.md) first.

For a production deployment, follow the backup-then-upgrade runbook in
[docs/operations.md](docs/operations.md#upgrades-and-rollback), which also
covers the deploy checks and `collectstatic`.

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
    warp/               # per-project pins, upgrade report, `manage.py warp`
      core/             #   framework-free WARP core: snapshots, schema, forms,
                        #   binding, assembly, checks, rendering, workbooks
    annotation/         # the manual workflow
    interstitial/       # the interstitial sentences workflow (engine/ is framework-free)
    documents/          # PDF upload, RIS import, docling text, spans, reader
    projects/           # projects, memberships, assignments, work sessions, jobs
    audit/              # append-only AuditEvent log
    accounts/           # users
  config/
    warp/               # registry.yaml, loom_hints.yaml, snapshots/<commit>/
    interstitial/       # model endpoints and profiles
  static/js/            # span-select.js, warp-form.js, term-lookup.js, graph-preview.js ...
  templates/
  tests/
  docs/
```

## Roles

| Role | Capabilities |
|---|---|
| `annotator` | Annotate assigned documents; mark statements complete; submit work |
| `reviewer` | See every annotation in the project; review statements (complete → reviewed → gold, or back to draft); mark work reviewed or return it |
| `admin` | All reviewer capabilities, plus documents, members, assignments, workflows and the time-on-task report |

Roles are per-project. A user can be an admin in one project and an annotator
in another. The project's creator is its *owner*: only the owner (or a
superuser) changes its settings, including the interstitial workflow and the
WARP release, and deletes it.

## Annotation access and lifecycle

Project membership permits document viewing, but annotation requires a
document assignment for the current user. Assignments in `assigned`,
`in_progress`, or `returned` state are editable. Opening assigned work moves
it to `in_progress`; submitting it moves it to `submitted` and makes the
annotation read-only. A reviewer or project admin can return submitted work
from the review screen, after which the annotator can resume it. A manual
annotation can always be submitted, with anything unfinished listed for the
reviewer; an interstitial paper is submitted only when every sentence is
verified or ignored and every verified sentence has an accepted annotation.

A statement is a draft until its annotator marks it complete, which Loom allows
only while its current check passes; editing it, or a node it uses, makes it a
draft again. Reviewers move complete statements to reviewed and gold, or send
them back. Nothing but a person moves a statement on.

Spans are private working records belonging to the annotator who created them,
but all of them index the same docling text of the document, so two
annotators' passages can be compared directly.

## Related software

General-purpose annotation platforms exist, but none target WARP:

- **brat**: lightweight span-and-relation annotator; no schema-driven forms or
  LinkML export.
- **INCEpTION**: feature-rich Java platform with ontology linking and custom
  layers, but not driven by a LinkML schema; a schema change means
  reconfiguring the project by hand.
- **Doccano**: sequence labelling; lacks the statement depth WARP needs
  (qualifiers, evidence lines, node templates).
- **Prodigy**: commercial, strong active learning; no LinkML support;
  per-seat licensing limits Evidence Jam scale-up.
- **CATMA**: TEI-based, suited to literary text, not structured claims.

Loom's distinguishing features are: (1) forms, checks and export derived from
a pinned WARP release, so a new predicate group needs no code; (2) WARP's own
scripts as the judge of validity and the source of each statement's
plain-language rendering; and (3) SHA-256 provenance, the WARP commit and the
identity rule on every export.

---

## Limitations

- **Single-user span model.** Spans are private to the annotator who created
  them. Real-time collaborative span editing on the same document is not
  supported.
- **Online term sources need network access.** Term lookup searches WARP's
  register offline first; OLS, Wikidata and ELMO are a cached convenience. A
  `TODO:label` placeholder is always accepted, so work never blocks.
- **No real-time collaborative editing.** Each annotator works on their own
  annotation of a document; two people cannot edit one annotation at once.
- **Text comes from docling.** Passages index the docling text of the PDF,
  not PDF coordinates; heavily scanned or image-only PDFs convert less well.
- **The interstitial models are not yet evaluated.** The workflow's
  mechanics are tested, but how well any model extracts, fits or judges has
  not been measured at scale; every sentence and statement is checked by a
  person for that reason.

---

## Versioning

Loom follows semantic versioning:

- Patch releases fix behavior without changing supported workflows.
- Minor releases add or revise application workflows without breaking
  existing ones.
- Major releases may break annotation workflows or management command
  interfaces.
- WARP releases are pinned separately: per project, and recorded on every
  annotation and export.

Update `loom/__init__.py` for an application release. Do not manually change
the exporter version or duplicate the package version elsewhere.

## Citing Loom

If you use Loom in published research, please cite it using the metadata in
[`CITATION.cff`](CITATION.cff). A formatted citation is:

> Alamenciak, T. (2026). *Loom: An Annotation Workbench for WARP Ecological
> Evidence Statements*.
> https://github.com/timalamenciak/loom

GitHub's "Cite this repository" button (upper right of the repo page) will
generate formatted citations from `CITATION.cff` automatically.
