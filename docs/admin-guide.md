# Site administration

*Technical documentation, for the people who run a Loom instance: staff or
superuser accounts, and whoever runs `manage.py` on the server. Project
admins working in the browser want [Run a project](user-guide/project-admin.md).
Deployment, backups and upgrades are in [Operations](operations.md).*

A site admin:

- approves the WARP releases Loom may run on and installs them on the server;
- keeps the model endpoints the interstitial workflow calls;
- keeps the worker running;
- can do anything in any project: a superuser passes every project's
  membership, admin and owner checks, including each project's settings.

Accounts are created in the Django admin (`/admin/`) or with
`python manage.py createsuperuser`. Set each annotator's full name: exports
name the annotator, as an `EcoAgent`, by it (or by their username). A user's
**ORCID** is kept on the user record but not yet written into exports.

## WARP releases

Loom annotates with [WARP](https://github.com/timalamenciak/warp). It never
reads a WARP checkout while it runs: it reads *snapshots*, exact copies of
one WARP commit in `config/warp/snapshots/<commit>/`, each verified against
its manifest and against the facts recorded when the release was approved.
`config/warp/registry.yaml` lists the approved releases and names the
*default*, which new projects pin.

```bash
python manage.py warp list                    # approved releases, default first
python manage.py warp verify --all            # every snapshot is complete and unaltered
python manage.py warp show [--commit <c>]     # a release's facts
python manage.py warp groups                  # its predicate groups
```

### Acquiring a release on a new server

The registry is in Git; the snapshots are not. On a new server, or after
cloning, copy each approved release from a WARP checkout. Loom finds the
checkout at `$WARP_CHECKOUT` or at the `acquisition.checkout` paths in the
registry (a `warp` clone beside `loom`):

```bash
python manage.py warp acquire                       # the default release
python manage.py warp acquire --revision <commit>   # another approved one
```

`acquire` copies the commit's Git objects, never the working tree, so the
checkout may be on any branch. Acquiring the same commit twice gives the same
bytes. In production the image carries `config/warp/`, so acquire before
building it. A release that is approved but not acquired shows as **not
acquired here** on a project's WARP release page, and Loom's system checks
report any project pinned to a release that is missing.

### Approving a new release

When WARP tags a release (a new predicate group, new node templates, changed
checks):

```bash
python manage.py warp acquire --revision <tag>
python manage.py warp approve <commit>              # add --default to make new projects use it
```

`approve` prints what the release is (WARP and CAMO versions, upstream
commits, predicate groups, rule versions) and how it differs from the
default, and opens it the way Loom will: WARP's derivation and check scripts
resolve in order, the hints match, and every predicate group meets the
*contract* (Loom builds its form, binds a minimal statement through it, and
checks it). A release with any problem is not recorded.
`python manage.py warp contract --commit <c> --scripts` also runs WARP's own
scripts on each group, which takes longer. Commit the updated
`registry.yaml`.

Nothing in Loom's code names a predicate group, so a new group needs no Loom
change: it appears in both workflows as soon as a project moves to the
release. Optional display hints for a group (which fields come first, which
widget a slot uses) go in `config/warp/loom_hints.yaml`; `approve` refuses a
release that a hint names something missing from, so a renamed slot is caught
before any project uses the release.

### Moving projects

Approving a release never moves a project. The project's owner (or a site
admin) does that on the project's **Settings → WARP release** page, after
reading the upgrade report; see
[Run a project](user-guide/project-admin.md#the-warp-release). The move is
audited as `project.warp.upgrade`, with `annotation.release.move` for each
manual annotation that moves.

## Model endpoints (interstitial workflow)

The interstitial workflow calls the models a site admin keeps in the Django
admin under **LLM endpoints**. Each endpoint has:

- a **key** (stored on papers and project defaults; keep it stable) and a
  **label** (shown in the model lists);
- the **backend** (Ollama, another OpenAI-compatible API, or Anthropic), the
  provider's **model** name and, except for Anthropic, the **base URL**;
- an **API key**, stored and never displayed again, or the name of an
  **environment variable** holding one. For Anthropic endpoints,
  `ANTHROPIC_API_KEY` is the fallback;
- generation settings: structured output, thinking, effort, temperature,
  timeout and token limits (blank means the default shown in the form);
- whether it is **enabled**, and whether it is the default for sentence
  generation, annotation or judging. With no default judge, judging is off
  unless a project or annotator chooses a judge.

Changes apply at once, including to jobs already queued, because the key is
read when the call is made. While no endpoint is enabled, Loom reads
`config/interstitial/web_models.yaml` instead. To copy that file into
endpoints:

```bash
python manage.py import_llm_endpoints
```

Each project's owner then chooses the project's default models among the
enabled endpoints. The workflow's models only propose: the annotator verifies
every sentence and accepts every statement, and a reviewer reviews at
submission.

## The worker

Document conversions, every interstitial step and WARP's checks of manual
annotations run in the worker, one job at a time:

```bash
python manage.py process_jobs --watch     # docker: the worker (or interstitial-worker) service
```

Without it, documents stay at "Preparing the paper's text…", interstitial
steps never finish, and WARP's checks stay queued. At start the worker
recovers each queue's jobs that a stopped worker left running (an interstitial
step is marked failed, so the annotator can run it again). Each app registers
its queue in `apps/projects/jobs.py`. (`process_interstitial_jobs` is an old
name for the same command.)

## Projects and documents from the command line

Everything a project admin does in the browser can be done there. These
commands help with bulk work and recovery:

```bash
python manage.py create_project "Grassland Map" --admin <username>
python manage.py import_ris <project_id> refs.ris          # bibliographic records, PDF optional
python manage.py attach_pdf <document_id> paper.pdf
```

Every PDF is converted once with docling, in the worker; the converted text
is what annotators select passages from, in both workflows. To queue
conversions by hand (after an upgrade, or for a document whose conversion
failed):

```bash
python manage.py convert_documents --project <id>
python manage.py convert_documents --document <id> [<id> ...]
```

A converted PDF upload is looked up in Crossref, and the fields Crossref
establishes (title, authors, year, journal, DOI) replace the upload's own;
RIS records are left alone. For uploads converted before the lookup existed:

```bash
python manage.py fill_bibliography [--project <id>] [--document <id>]
```

## Maintenance

```bash
python manage.py interstitial prune_paper_dirs            # list paper directories no paper owns
python manage.py interstitial prune_paper_dirs --delete   # and remove them
```

The Django admin also lists interstitial papers and jobs, for inspecting a
paper's state or a failed job's error. Change annotation data through the
application, not the Django admin, so that every change is audited.

## The audit log

Every write is an `AuditEvent` (actor, time, action, target, and what
changed); exports and imports also record the file's SHA-256, the WARP commit
and the exporter version. The log is append-only. See the
[data model](data-model.md#audit-audit) for the fields.
