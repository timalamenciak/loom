# Operating Loom

This runbook covers the minimum production checks, backups, restores, and
upgrades expected for a self-hosted Loom deployment. Test every command against
a non-production copy before relying on it.

## Production configuration

Run Loom with `DJANGO_SETTINGS_MODULE=loom.settings.prod`. Production startup
requires `SECRET_KEY` and `ALLOWED_HOSTS`; set `CSRF_TRUSTED_ORIGINS` when Loom
is served from an HTTPS origin behind a reverse proxy. Use unique database
credentials and keep PostgreSQL and uploaded media on persistent storage.
`loom.settings.prod` also requires a reachable Redis instance
(`REDIS_URL`, default `redis://cache:6379/1`) — it's the cache backend for
the schema/ontology update-check debounce, and without it that check would
run independently per gunicorn worker instead of once per instance. See
`.env.example` for every production-only variable.

`docker-compose.prod.yml` is the reference deployment: `db` (Postgres 16,
matching dev — not 15, so migrations and query behavior are never tested
against one version and run against another), `cache` (Redis), `migrate`
(runs once, gates `web`/`ontology-worker` via `depends_on:
condition: service_completed_successfully`), `web` (gunicorn, from the
Dockerfile's default `CMD` — unlike the dev compose it does not bind-mount
the repo or override the command with the dev server), and
`ontology-worker`. Bring it up with:

```bash
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
```

Before starting a release:

```bash
python manage.py check --deploy --fail-level WARNING --settings=loom.settings.prod
python manage.py migrate --check
python manage.py collectstatic --noinput
```

The reverse proxy must set `X-Forwarded-Proto` accurately and terminate TLS.
Do not expose the Django development server or PostgreSQL port publicly.
Enable `SECURE_HSTS_PRELOAD` only after every subdomain is permanently HTTPS
and the organization has reviewed the browser preload-list requirements.

## Health probes

- `GET /health/live/` confirms the Django process is responding.
- `GET /health/ready/` confirms Django can query PostgreSQL.

Both endpoints return a small JSON response and disable caching. Readiness
returns HTTP 503 when the database is unavailable. They intentionally do not
expose version, configuration, or database details.

## Backup set

A recoverable backup contains all of the following from the same deployment:

1. A PostgreSQL custom-format dump.
2. The complete media directory containing uploaded PDFs.
3. The deployed Git revision and environment/configuration manifest, excluding
   secret values.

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
an uploaded PDF opens, a pinned schema loads, and a representative graph
validates and exports. Perform and document a restore drill before the first
Evidence Jam and at least quarterly thereafter.

## Upgrades and rollback

1. Back up PostgreSQL and media.
2. Record the current image tag or Git revision.
3. Review `CHANGELOG.md`, especially data migrations and configuration changes.
4. Deploy the new revision and run migrations once.
5. Verify readiness, login, document access, annotation save, and validated
   export.

Application rollback is safe only when the previous release understands the
new database schema. Prefer a forward fix after irreversible migrations; if a
database rollback is required, restore the matching database and media backup
as a pair.

## Upgrading the CAMO schema

Every graph exports against the `SchemaVersion` it is pinned to, so loading a
new CAMO release never changes an existing graph. Moving to a new release
(for example 0.7.4 → 0.8.0) is three separate steps, each a deliberate
decision.

1. **Load and check** (no effect on anyone yet):

   ```bash
   python manage.py load_schema config/schema/camo-0.8.0.yaml      # no --activate
   python manage.py check_ui_config --schema-version 0.8.0
   ```

   `check_ui_config` exits non-zero if `config/loom_ui.yaml` names a slot the
   schema doesn't define, either directly or as an alias. Names that exist in
   only some versions belong under `version_specific_slots`. The command also
   checks the `bindings:` block the exporter uses.

2. **Activate for new projects only:**

   ```bash
   python manage.py activate_schema 0.8.0 --dry-run    # lists the projects it pins
   python manage.py activate_schema 0.8.0
   ```

   Projects with no schema of their own would otherwise follow the switch, so
   they are first pinned to the schema that is active now. Only projects
   created afterwards (or given 0.8.0 explicitly in project settings) start
   new graphs on 0.8.0. `--include-existing-projects` skips that pinning.
   Decide that with the project owners: their annotators' new graphs would
   change schema mid-project.

3. **Migrate existing graphs**, one graph at a time, when an admin decides to:

   ```bash
   python manage.py migrate_graph <graph_id> --to-version 0.8.0 --dry-run
   python manage.py migrate_graph <graph_id> --to-version 0.8.0 --apply --actor <admin>
   ```

   `--dry-run` prints the schema diff, the mechanical changes, the review
   items and what the 0.8.0 validator says about the migrated graph. Nothing
   is written. `--apply` writes the mechanical changes, with one `AuditEvent`
   per record, and flags the graph's assignment with the review items. It
   re-pins the graph to 0.8.0 **only** when the migrated graph validates and
   nothing is left to review. Re-run after the review items are resolved;
   re-running is always safe (an already-migrated graph is a no-op).

   - Applied automatically:
     - alias renames (`claim_strength` → `causal_language`)
     - single values wrapped in a list where a slot became multivalued
       (`comparator`)
     - enum labels → keys
     - `negated: true` set where `causal_language` is `no_relationship`
     - `orcid:` / `camo_agent:` annotator spellings
     - `unspecified` removed
     - `taxonomic_scope` folded into `applied_to`

     Rules a schema can't express live under `migration:` in
     `config/loom_ui.yaml`.
   - Never applied, always reported:
     - data in removed slots (e.g. free-text `study_sample_size`; move it to
       `sampling_effort_protocol` or the structured fields by hand)
     - values the new schema doesn't permit (e.g. `positively_regulates`)
     - `negated: true` with any other causal language
     - edges whose object node is `unchanged`
     - duplicate node ids
   - Duplicate node ids get proposed replacements. They are written only with
     `--approve-id-rewrites`, after a human has checked the proposals. Edges
     follow automatically because they link nodes by database key.

Rollback: a graph's previous state is in its `node.migrate` / `edge.migrate`
audit events (`before`). Re-pinning back is a deliberate, manual step.
