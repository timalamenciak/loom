# Deploying Loom to a server for production use

A step-by-step runbook for putting Loom on a server for a real annotator.
The full background is in [`docs/operations.md`](docs/operations.md) and
[`docs/admin-guide.md`](docs/admin-guide.md).

## 1. Release from `main`

Deploy from a tagged commit on `main`, never from a feature branch. The tag
gives you a fixed version to roll back to and something to point the
annotators' data at.

1. Commit all outstanding changes on the branch.
2. Run `./validate.sh` and get it green, or check that the GitHub Actions run
   on the PR passes.
3. Open a PR into `main`, merge it, and tag the release:

   ```bash
   git checkout main && git pull
   git tag v0.4.0 && git push --tags
   ```

The WARP-only release drops CAMO-era data. The last CAMO version is tagged
`camo-final`.

## 2. If the server already runs an older Loom with data

Follow [`docs/upgrade-to-warp.md`](docs/upgrade-to-warp.md) **before**
deploying the new version. Its order is: run `migrate`, take backups, dump
the data, and run `dump_camo_archive` on `camo-final`, then deploy with
`LOOM_CAMO_DATA_ARCHIVED=1`. On a fresh server, skip this section.

## 3. Deploy

**Prerequisites:** Docker with the Compose plugin, a DNS name pointing at the
server, and enough disk and RAM for the worker image. The worker includes
docling, PyMuPDF and spaCy, which take several GB.

### 3.1 Get the code

```bash
git clone https://github.com/timalamenciak/loom.git && cd loom
git checkout v0.4.0
```

### 3.2 Copy over the WARP snapshot

The snapshots in `config/warp/snapshots/` are gitignored, but the Docker
image needs them. The simplest route is to copy them from a machine that
already has them:

```bash
rsync -a <local-loom-checkout>/config/warp/snapshots/ server:~/loom/config/warp/snapshots/
```

Loom checks each snapshot against its manifest and
`config/warp/registry.yaml` on every load, so a damaged copy fails loudly.
The alternative is to clone `warp` next to `loom` on the server and run
`python manage.py warp acquire` there, but that needs Loom's Python
dependencies installed outside Docker.

### 3.3 Create `.env`

Start from `.env.example`:

```ini
SECRET_KEY=<python -c "import secrets; print(secrets.token_urlsafe(50))">
DEBUG=False
DB_NAME=loom
DB_USER=loom
DB_PASSWORD=<long random>
DB_HOST=db
ALLOWED_HOSTS=loom.yourdomain.org,127.0.0.1,localhost
CSRF_TRUSTED_ORIGINS=https://loom.yourdomain.org
```

Keep `127.0.0.1` in `ALLOWED_HOSTS`. The container's health check requests
`http://127.0.0.1:8000/health/ready/`, and without that entry Django answers
400, so the container shows as unhealthy.

Never commit `.env`.

### 3.4 Keep port 8000 off the public internet

`docker-compose.prod.yml` publishes `8000:8000` on all interfaces, and Docker
bypasses `ufw`. Create `docker-compose.server.yml` on the server (don't
commit it):

```yaml
services:
  web:
    ports: !override
      - "127.0.0.1:8000:8000"
```

### 3.5 Put an HTTPS proxy in front

This is required: production settings redirect every request to HTTPS and
trust `X-Forwarded-Proto`. Caddy is the least work, because it gets the
certificate and sets that header itself. In the `Caddyfile`:

```
loom.yourdomain.org {
    reverse_proxy 127.0.0.1:8000
}
```

### 3.6 Build and start

```bash
docker compose -f docker-compose.prod.yml -f docker-compose.server.yml --env-file .env up -d --build
```

This starts `db`, `cache`, a one-off `migrate`, `web` and `worker`.

### 3.7 Check it and set up accounts

```bash
alias dc='docker compose -f docker-compose.prod.yml -f docker-compose.server.yml'
dc exec web python manage.py check --deploy --fail-level WARNING
dc exec web python manage.py warp verify --all
dc exec web python manage.py createsuperuser
dc exec web python manage.py create_project "Student project" --admin <your-username>
curl https://loom.yourdomain.org/health/ready/
```

Then, in the web UI:

- Create the annotator's account and set their full name. Exports use it.
- Add them to the project as `annotator`.
- Upload PDFs or import RIS records, then assign them documents.

The worker has to finish converting each document with docling before it can
be annotated. On first use docling may download its models, so the server
needs outbound internet access.

### 3.8 Choose the workflow

The **manual** workflow needs no model. The **interstitial** workflow needs a
model endpoint the server can reach; configure it in
`config/interstitial/web_models.yaml` and load it with
`python manage.py import_llm_endpoints`. A model running on a laptop won't be
reachable from the server unless you set that up separately. For a first
production run, manual alone is the safer choice.

## 4. Before the annotator starts

- **Nightly backups:** a `pg_dump` of the database plus the `loom_media`
  volume, with a copy kept off the server. The commands are in
  [`docs/operations.md`](docs/operations.md#backup-set).
- **One restore drill** into a throwaway deployment
  ([`docs/operations.md`](docs/operations.md#restore-drill)).
- **A full test pass as a test annotator:** upload a PDF, wait for
  conversion, make a statement, run the check, submit, review and export.
- **Know which WARP release is pinned.** New projects pin the registry's
  default (currently tagged `draft-0.7.0`), and every annotation records the
  release it was made on. You can move a project to a newer release later
  from its WARP settings page, which shows what will change.

## 5. Upgrading later

```bash
git fetch --tags && git checkout <new-tag>
# copy or acquire any newly approved WARP snapshots into config/warp/snapshots/
dc up -d --build
dc exec web python manage.py warp verify --all
```

Back up the database and media first, and read `CHANGELOG.md` for migrations
and configuration changes. See
[`docs/operations.md`](docs/operations.md#upgrades-and-rollback).
