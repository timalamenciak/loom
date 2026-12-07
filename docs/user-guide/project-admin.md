# Run a project

*For project **admins**, and for the project's **owner** (the person who
created it). Site-wide setup (WARP releases, model endpoints, the worker) is
in the technical [site administration](../admin-guide.md) guide.*

## Who can do what

| Role | Can |
|---|---|
| **Annotator** | Annotate the documents assigned to them, mark their statements complete, and submit |
| **Reviewer** | Everything an annotator can, plus see every annotation in the project, move statements to reviewed and gold or back to draft, and mark assignments reviewed or return them |
| **Admin** | Everything a reviewer can, plus add documents and members, assign work and download the time-on-task report |
| **Owner** | The admin who created the project. Only the owner (or a site admin) can change the project's settings: its name, its workflow, the interstitial workflow's options, its WARP release, and deleting it |

Roles belong to one project: someone can be an admin in one project and an
annotator in another. Anyone with an account can create a project
(**Projects → + New project**) and becomes its owner. A new project uses the
default WARP release, and the workflow you choose when you create it.

## The project's workflow

Every document in a project is annotated in one **workflow**: **Manual WARP
annotation** (select passages and fill in WARP forms) or **Interstitial
sentences** (check sentences and statements a model proposes). New projects
use manual annotation unless the owner chooses otherwise. The owner can change
it under **Settings → Workflow** until work starts: the change moves every
assignment to the new workflow. Once anyone has opened an assignment, the
workflow is locked, so no work is left in a workflow it cannot be opened in.

## The project page

As an admin, the project page is your dashboard.

**Stages.** The bar at the top shows every document by stage, and the buttons
beneath it filter the list:

| Stage | Meaning |
|---|---|
| **Needs review** | At least one annotator has submitted |
| **In progress** | Assigned, and nobody's work is waiting for review |
| **Unassigned** | Nobody is assigned yet |
| **Reviewed** | Every assignment has been reviewed |

**Search and filter.** Search by title, author or annotator, or choose one
annotator under **Everyone**. The page address keeps your filters, so you can
bookmark or share a filtered view. **Clear filters** shows everything again.

**The list.** For each document: its title, authors and year; the text
available (**PDF**, **Abstract**, or **Attach PDF** when there is none); each
annotator with their status (a **sentences** tag marks the interstitial
workflow, **⚠ flagged** a submission with unfinished work); total active time;
and the last activity. Each annotator's name links to their work for review.
**Review** opens the manual review page and **Assign** the assignment page.

The buttons at the top right are **Add documents**, **Members**, **Download**
and, for the owner, **Settings**.

## Add documents

Under **Add documents**:

- **RIS with PDFs**: a ZIP of one RIS file and its PDFs. The quickest way to
  load a reference manager's export with full text.
- **RIS records only**: the bibliographic records; attach PDFs later. RIS
  files from Zotero, Mendeley, PubMed, Web of Science and similar work.
- **Single PDF**: one paper. Leave the title blank to use the file name.

Every PDF is converted for annotation in the background; annotators see
"Preparing the paper's text…" until it is ready. After a **Single PDF** is
converted, Loom looks the article up in Crossref and, if Crossref recognises
it, replaces the title, authors, year, journal and DOI with Crossref's record.
Documents imported from RIS keep their records.

A document without a PDF can be annotated only on its abstract, in the manual
workflow. Use **Attach PDF**, on the list or on the document's page, to add
the full text.

## Members

**Members** lists everyone in the project with their role.

- **Add a member** by username, with a role.
- To change someone's role, choose the new value and select **Save** on their
  row.
- **Remove** takes someone out of the project. You cannot remove yourself or
  the owner, who is always an admin.

## Assign documents

**Several documents at once.** Tick documents in the list (the box in the
header ticks every document shown). A bar appears at the bottom: tick the
people under **Assign to**, and select **Assign**. Every assignment uses the
project's workflow. Loom reports how
many assignments it created, leaves existing ones unchanged, and lists any it
refused, for example an interstitial assignment of a document without a PDF.

**One document.** **Assign** on a document's row opens a page listing who is
already assigned. Tick the people to add and select **Assign**.

Assign two or more people to one document to compare their annotations on
the review page. Each makes their own annotation of the same text.

An assignment can be removed (**Remove**, on the document's page or the
assignment page) only while it is still **Assigned**, before the annotator has
opened it. After that, the work is kept.

## The interstitial workflow

A project uses it when the owner chooses **Interstitial sentences** under
**Settings → Workflow**. Its options are under **Settings → Interstitial
sentences**:

- **Pipeline**: two optional parts. **LLM-as-a-judge** has a second model
  read each sentence against its passage, and each annotation against its
  sentence, and give advice the annotator may accept or set aside.
  **Controlled natural language** has the model also write each sentence in a
  controlled grammar, for research. Neither changes what an annotator verifies
  or accepts. A change applies to the next step run on every paper, including
  papers already open.
- **Defaults for new papers**: the **Default predicate group**, the
  **Sentence generation model**, the **Annotation model** and the **Judge
  model**. They are applied when an annotator first opens a paper, and the
  annotator can change them before generating sentences.

The models offered are the ones a site admin has set up. See
[The interstitial sentences workflow](interstitial.md) for the annotator's
side.

## The WARP release

Each project annotates against one approved WARP release. **Settings → WARP
release** (owner only) shows the release in use, its predicate groups, and
every approved release. **Review upgrade** on another release shows what
moving would do before anything changes:

- what differs between the two releases (predicate groups added or removed,
  rule versions);
- the manual annotations that move: those still open for editing whose
  contents all fit the new release. They move with the project and are
  checked again; their statuses stay;
- the manual annotations that stay, with the reasons: submitted and reviewed
  work keeps the release it was reviewed on, and an annotation with something
  the new release refuses stays until that is fixed;
- the interstitial papers, which always keep the release they were made on,
  and a warning if any use a group the new release lacks or the project's
  default predicate group disappears.

**Move the project to this release** confirms it. A release marked **not
acquired here** must first be installed by a site admin.

## Review

See [Review submitted work](reviewing.md).

## Time on task

**Download → Time on task (CSV)** gives, for each document and annotator, the
number of work sessions, the active seconds and minutes, the seconds the page
was open, and the workflow. Only active time counts as labour: the timer runs
while the annotator's tab is visible and they are working, and pauses when
they are idle or press **Pause timer**.

## Rename or delete the project

**Settings → Project** (owner only) changes the name and description. Its
**Danger zone** deletes the project with all its documents, assignments,
annotations and work sessions, after you type the project's name. This cannot
be undone.
