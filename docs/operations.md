# Operating Loom

*Technical documentation, for whoever deploys and maintains a Loom server.*

This runbook covers the minimum production checks, backups, restores, and
upgrades expected for a self-hosted Loom deployment. Test every command against
a non-production copy before relying on it.

## Production configuration

Run Loom with `DJANGO_SETTINGS_MODULE=loom.settings.prod`. Production startup
requires `SECRET_KEY` and `ALLOWED_HOSTS`; set `CSRF_TRUSTED_ORIGINS` when Loom
is served from an HTTPS origin behind a reverse proxy. Use unique database
credentials and keep PostgreSQL and uploaded media on persistent storage.
`loom.settings.prod` also requires a reachable Redis instance
(`REDIS_URL`, default `redis://cache:6379/1`), the cache shared by all
gunicorn workers. See `.env.example` for every production-only variable.

`docker-compose.prod.yml` is the reference deployment: `db` (Postgres 16,
matching dev — not 15, so migrations and query behavior are never tested
against one version and run against another), `cache` (Redis), `migrate`
(runs once, gates `web`/`worker` via `depends_on:
condition: service_completed_successfully`), `web` (gunicorn, from the
Dockerfile's default `CMD`; unlike the dev compose it does not bind-mount
the repo or override the command with the dev server), and `worker`
(`process_jobs --watch`: docling conversions, interstitial steps and WARP's
checks of manual annotations, one job at a time; the development compose file
calls it `interstitial-worker`). Bring it up with:

```bash
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
```

The image carries `config/warp/`, so acquire the WARP releases the
deployment runs on before building it (`python manage.py warp acquire
--revision <tag>` on a machine with a WARP checkout; see the
[site administration guide](admin-guide.md#warp-releases)). Every load verifies a snapshot
against its manifest and the registry, so a missing or altered snapshot fails
with the command that fixes it.

Before starting a release:

```bash
python manage.py check --deploy --fail-level WARNING --settings=loom.settings.prod
python manage.py migrate --check
python manage.py collectstatic --noinput
python manage.py warp verify --all
```

The README lists every environment variable. Three more move the interstitial
workflow's files: `INTERSTITIAL_CONFIG_DIR` (model profiles, default
`config/interstitial/`), `INTERSTITIAL_DATA_DIR` (paper working files, default
`media/interstitial/papers/`) and `INTERSTITIAL_CACHE_DIR` (lookup caches,
default `media/interstitial/cache/`).

The reverse proxy must set `X-Forwarded-Proto` accurately and terminate TLS.
Do not expose the Django development server or PostgreSQL port publicly.
Enable `SECURE_HSTS_PRELOAD` only after every subdomain is permanently HTTPS
and the organization has reviewed the browser preload-list requirements.

## Outbound network access

Loom works without the internet: term lookup always searches WARP's own
register, and a `TODO:label` placeholder is always accepted. With outbound
HTTPS, the server also uses:

| Host | For |
|---|---|
| `www.ebi.ac.uk` (OLS) and `terminology.services.base4nfdi.de` (TS4NFDI) | Ontology term lookup |
| `www.wikidata.org` | Places and taxa in term lookup |
| `raw.githubusercontent.com` | Downloading the ELMO vocabulary |
| `api.crossref.org` | Bibliographic records of uploaded PDFs |
| The model endpoints a site admin configures | The interstitial workflow |

Lookups are cached on disk under the media directory. Only short labels and
synonyms are sent to term services; the paper's text goes only to the model
endpoints, so choose them with the papers' licences and your data policy in
mind.

## Health probes

- `GET /health/live/` confirms the Django process is responding.
- `GET /health/ready/` confirms Django can query PostgreSQL.

Both endpoints return a small JSON response and disable caching. Readiness
returns HTTP 503 when the database is unavailable. They intentionally do not
expose version, configuration, or database details.

## Backup set

A recoverable backup contains all of the following from the same deployment:

1. A PostgreSQL custom-format dump.
2. The complete media directory: uploaded PDFs, docling's conversions,
   interstitial working files and the term lookup cache.
3. The deployed Git revision and environment/configuration manifest, excluding
   secret values. The WARP snapshots need no backup: `warp acquire` rebuilds
   each one, byte for byte, from the commit `config/warp/registry.yaml`
   records.

Example database backup from the Compose deployment:

```bash
docker compose exec -T db sh -c \
  'pg_dump --format=custom --no-owner --file=/tmp/loom.dump \
  --username="$POSTGRES_USER" "$POSTGRES_DB"'
docker compose cp db:/tmp/loom.dump ./loom.dump
```

Archive the media volume or bind-mounted media directory separately, then
record SHA-256 checksums for both artifacts. Encrypt backups at rest, restrict
access, retain more than one generation, and copy at least one generation off
the application host. A scheduler outside Loom should perform this nightly and
alert on failure.

## Restore drill

Restore into a fresh, isolated deployment—not over a running production
database:

```bash
docker compose cp ./loom.dump db:/tmp/loom.dump
docker compose exec -T db sh -c \
  'pg_restore --clean --if-exists --no-owner \
  --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" /tmp/loom.dump'
python manage.py migrate
python manage.py check --deploy --settings=loom.settings.prod
```

Restore the matching media archive, then verify that `/health/ready/` succeeds,
an uploaded PDF opens, `warp verify --all` passes, and a representative
annotation's check runs and its StatementSet exports. Perform and document a restore drill before the first
Evidence Jam and at least quarterly thereafter.

## Upgrades and rollback

Upgrading from a CAMO release to WARP-only Loom drops CAMO-era data and has
its own procedure: follow [Upgrading to WARP-only Loom](upgrade-to-warp.md).

1. Back up PostgreSQL and media.
2. Record the current image tag or Git revision.
3. Review `CHANGELOG.md`, especially data migrations and configuration changes.
4. Deploy the new revision and run migrations once.
5. Run `python manage.py warp verify --all`, and restart the worker so it
   runs the new code.
6. Verify readiness, login, document access, annotation save, a check in the
   worker, and export.

A code upgrade never moves a project to another WARP release; approving a
release ([site administration](admin-guide.md#approving-a-new-release)) and
moving a project to it
([Run a project](user-guide/project-admin.md#the-warp-release)) are separate
steps.

Application rollback is safe only when the previous release understands the
new database schema. Prefer a forward fix after irreversible migrations; if a
database rollback is required, restore the matching database and media backup
as a pair.
