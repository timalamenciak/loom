# Development

*Technical documentation, for people changing Loom's code or documentation.*

Read `CLAUDE.md` at the top of the repository first (`AGENTS.md` carries the
same text). It states the rules the code keeps; the most important is that
**Loom may name WARP's frame, never a predicate group**. Everything about a
group comes from the project's pinned WARP release. `CONTRIBUTING.md` lists
what a pull request must include.

## Set up

Follow the README's quick start (Docker) or *Running without Docker*. In
short: a PostgreSQL 16 database, Python 3.12+,
`pip install -e ".[dev,nlp,docs]"`, a WARP checkout beside `loom` and
`python manage.py warp acquire` for the default release. `nlp` (spaCy and its
pinned English model) and `docs` (MkDocs) are what CI installs beside `dev`;
`./validate.sh` stops early, naming the install, if the spaCy model is
missing. Install the `interstitial` extra (`pip install -e
".[interstitial]"`) to run the worker's docling conversion and the
interstitial models locally; the web process and most tests run without it.

The `docker compose` setup runs the web app at `http://localhost:8000` and
the worker as the `interstitial-worker` service. Create an account with
`make superuser`.

## The quality gate

```bash
ruff check --fix . && black .     # fix formatting first
./validate.sh                     # what CI runs
```

`validate.sh` mirrors `.github/workflows/ci.yml`. Blocking: the spaCy model
check, `ruff`, `black --check`, the migration-drift check, Django's
`--deploy` check, the strict docs build, `mypy apps/ loom/`, and `pytest`
with an 85% coverage floor. Advisory: `pip-audit`. mypy is pinned in the
`dev` extra, and its settings (including the excluded migrations) are in
`pyproject.toml`. It needs a
reachable PostgreSQL; the script prints the `docker run` line that starts
one.

Tests:

```bash
pytest tests/warp                   # one area
pytest -m slow                      # the tests that run WARP's scripts for real
DJANGO_SETTINGS_MODULE=loom.settings.test_sqlite pytest   # without PostgreSQL; not authoritative
```

Tests that need a WARP snapshot skip without one, and tests that need the
`interstitial` extra skip without it. `tests/warp/test_boundaries.py` enforces
the import boundaries between apps, and `tests/warp/test_contract.py` (also
`manage.py warp contract`) proves every predicate group of every approved
release gets a working form, binding, check and round trip.

## Where to make a change

| You want to | Change |
|---|---|
| Support a new predicate group, slot or node template | WARP, then approve the release (see [Site administration](admin-guide.md#approving-a-new-release)). No Loom code. |
| Change how a WARP slot is drawn or ordered | A hint in `config/warp/loom_hints.yaml` |
| Change how every form, binding, check or export works | The generic code in `apps/warp/core` |
| Change the manual workflow's pages | `apps/annotation`, `templates/annotation/`, `static/js/` |
| Change the interstitial workflow | `apps/interstitial/engine` (the workflow) or `apps/interstitial` (Loom's side); see the [interstitial overview](interstitial/README.md) |
| Change projects, assignment or the dashboard | `apps/projects`, `templates/projects/` |
| Add a write | A service function that emits an `AuditEvent`, never a direct ORM write from a view |

Ask before changing the storage model (JSONB, not per-slot columns), the span
offset model (the docling `DocumentText`), the identity rule, the registry or
hints formats, or the frame list in `apps/warp/core/policy.py`.

## Documentation

The documentation has two audiences, kept apart:

- **User documentation** (`docs/user-guide/`): for annotators, reviewers and
  project admins working in the browser. It names what they see on screen,
  using the exact labels of buttons and fields, and never asks them to run a
  command. Short versions of it are the in-app **Help** pages, templates in
  `templates/docs/` routed in `loom/urls.py`.
- **Technical documentation** (everything else in `docs/`): for the people
  who run a Loom server or change its code. Each technical page says so in
  its first line.

When a change alters what someone sees or does, update the user guide (and
the in-app help, if it covers it) in the same pull request; when it alters
setup, commands, configuration or architecture, update the technical pages
and the README. `CHANGELOG.md` records every user-visible change.

`docs/history/` and `docs/interstitial/history/` keep documents from earlier
eras for the record. They describe nothing current; don't update them, and
move a page there rather than deleting it when what it describes is removed.

Build the site to check links and navigation. MkDocs is the `docs` extra;
`./validate.sh` and CI run the strict build:

```bash
pip install -e ".[docs]"
mkdocs serve            # preview at http://127.0.0.1:8000
mkdocs build --strict   # what a publish would run; fails on a broken link
```

`mkdocs.yml` holds the navigation: add a new page there under the right
audience.
