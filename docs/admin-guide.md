# Administrator guide

This guide covers what a **site admin** (a staff or superuser account, or
whoever runs `manage.py` on the server) and a **project admin** do outside the
annotation page itself: the WARP releases Loom runs on, projects and their
documents, members and workflows, the interstitial models, and review. It
complements [Operations](operations.md) (deployment, backups, health checks)
and the [annotator guide](user-guide/index.md).

- **Site admin**: approves WARP releases and makes them available, manages
  model endpoints, runs the worker.
- **Project admin**: a `ProjectMembership` with role *admin* on one project.
  Adds members, loads and assigns documents, chooses each assignment's
  workflow, moves the project to another WARP release, and reviews.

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
building it.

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
scripts on each group, which takes longer. Commit the
updated `registry.yaml`.

Nothing in Loom's code names a predicate group, so a new group needs no Loom
change: it appears in both workflows as soon as a project moves to the
release. Optional display hints for a group (which fields come first, which
widget a slot uses) go in `config/warp/loom_hints.yaml`; `approve` refuses a
release that a hint names something missing from, so a renamed slot is caught
before any project uses the release.

### Moving a project to another release

**Project → Settings → WARP release** shows the release the project uses and
every approved one. **Review upgrade** on another release shows the upgrade
report before anything changes:

- what differs between the two releases (groups added or removed, rule
  versions);
- the **manual annotations that move**: those still open for editing (assigned,
  in progress or returned) whose nodes, records and statements all fit the new
  release. They move with the project, each statement is checked again, and
  WARP's checks of the whole annotation are queued. Statuses stay; an export
  still refuses a statement that no longer passes its check;
- the **manual annotations that stay**, with the reasons: submitted or reviewed
  work keeps the release it was reviewed on, and an annotation with something
  the new release refuses (say, a statement of a group it removed) stays until
  that is fixed;
- the interstitial papers, which always keep the release they were made on, so
  their model fits stay reproducible, and any that use a group the new release
  lacks.

**Move the project to this release** confirms it; the move is in the audit log
(`project.warp.upgrade`, and `annotation.release.move` for each annotation).

## Projects and documents

A project is made from **Projects → New project**, or:

```bash
python manage.py create_project "Grassland Map" --admin <username>
```

Load references from the project page:

- **Upload PDFs** one at a time;
- **Import RIS** for bibliographic records, with or without PDFs
  (`python manage.py import_ris <project_id> refs.ris`);
- **Import RIS + PDF ZIP** for a bundle of both;
- **Attach PDF** to a record that arrived without one
  (`python manage.py attach_pdf <document_id> paper.pdf`).

Every PDF is converted once with docling, in the worker. The converted text is
what annotators select passages from, in both workflows, so every annotator's
passages index the same text. A document with only an abstract is annotated
on its abstract. To queue conversions by hand (after an upgrade, or for a
document whose conversion failed):

```bash
python manage.py convert_documents --project <id>
python manage.py convert_documents --document <id> [<id> ...]
```

The worker must be running for conversions, interstitial steps and WARP's
checks of manual annotations:

```bash
python manage.py process_jobs --watch     # docker: the worker service
```

## Members, assignments and workflows

**Project → Members** adds a user by username and sets their role:

| Role | Can |
|---|---|
| annotator | annotate the documents assigned to them; mark statements complete; submit |
| reviewer | see every annotation of a document; review statements; mark annotations reviewed or return them |
| admin | everything a reviewer can, plus members, documents, assignments, workflows and the WARP release |

Each member also has a default **workflow**: *manual* (selecting passages and
filling WARP forms) or *interstitial sentences* (verifying model-written
sentences and accepting the statements a model fits to them). The interstitial
choice is offered only when the project enables that workflow.

To assign documents, select them on the project page, choose the annotators
under **Assign to**, and optionally a **Workflow** that overrides the
members' defaults for these documents. One document may be assigned to
several annotators; each makes their own annotation.

## The interstitial workflow

**Project → Settings → Interstitial sentences** turns the workflow on for the
project and sets its defaults for new papers: the default predicate group, the
sentence generation, annotation and judge models, and whether a second model
judges each sentence (*LLM-as-a-judge*) or the extraction also writes a
controlled-language form of each sentence.

Model endpoints are managed by a site admin in the Django admin (**LLM
endpoints**): backend, model, base URL, and an API key or the name of the
environment variable that holds one (for Anthropic endpoints,
`ANTHROPIC_API_KEY` is the fallback). To load the endpoints in
`config/interstitial/web_models.yaml`:

```bash
python manage.py import_llm_endpoints
```

The workflow's models only propose: the annotator verifies every sentence and
accepts every statement, and a reviewer reviews at submission. See
[Interstitial sentences](user-guide/interstitial.md) for the annotator's side.

## Reviewing submitted work

**Review** on a document (from the project page) shows every annotation of
it, one section per annotator:

- what the annotator's submission flagged (statements still drafts, statements
  whose check fails);
- the result of WARP's checks of the whole annotation, which a reviewer can
  run again;
- each statement as WARP renders it in plain language, with what the sentence
  leaves out, its passages and its check. A reviewer moves a complete
  statement to *reviewed* and then *gold*, or sends it back to *draft*;
- **Show graph**, a drawing of the annotation's nodes and statements;
- **Download StatementSet** (complete, reviewed and gold statements) and
  **Gold only**. A download is offered only when exactly what would be written
  passes WARP's checks; otherwise the page lists every reason.

Once an annotation is submitted, **Mark the annotation reviewed** finishes it
and **Return it to the annotator** sends it back for more work, with an
optional note. Every decision is in the audit log.
