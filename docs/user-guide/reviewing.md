# Review submitted work

*For project members with the **reviewer** or **admin** role.*

When an annotator submits, their assignment shows as **submitted** and the
document moves to **Needs review** on the project page. You review each
annotator's work, move statements on or send them back, and then mark the
assignment reviewed or return it.

## Find work to review

- On the project page, select **Needs review** in the row of stages above the
  document list to show only the documents waiting for you.
- In a document's **Annotators** column, each annotator's name links to their
  work once they have started. A **⚠ flagged** mark means their submission
  listed unfinished work (drafts, statements that do not pass their check).
- From a document's page, **Review annotations** opens the manual review page.

Manual and interstitial work are reviewed on different pages. A **sentences**
tag beside a name marks interstitial work.

## Manual annotations

The review page shows every manual annotation of the document, one section
per annotator, so you can compare them. They all index the same text of the
paper. For each annotation:

- **At submission** lists what the annotator's submission flagged.
- **Whole annotation** shows the result of WARP's checks over everything
  together. Run them again if they are out of date.
- Each statement shows its status, whether it passes its own check (✓ or ✗),
  WARP's sentence for it (marked *rendered before the last edit* when it is
  stale), anything **Not in WARP's sentence**, its passages, and any problems.
- **Show graph** draws the annotation's nodes and statements at the top of
  the page.

### Move statements on

Statements move one step at a time:

| Status | Button | Result |
|---|---|---|
| Complete | **Mark reviewed** | You have checked it |
| Reviewed | **Adjudicate as gold** | You accept it as final |
| Complete, reviewed or gold | **Back to draft** | The annotator must fix it and mark it complete again |

You can review statements while the annotation is submitted, and after it is
marked reviewed. Draft statements are the annotator's: you can only read
them.

### Download

**Download StatementSet** gives the complete, reviewed and gold statements;
**Gold only** gives the gold ones. A download is offered only when exactly
what would be written passes WARP's checks; otherwise Loom lists every
reason.

## Interstitial sentences

The reviewer page for interstitial work lists every sentence the model wrote,
with:

- the sentence as the annotator left it, and the quotation it came from;
- its review: **verified**, **ignored** or **pending**;
- its annotation's status (for example *accepted*, *stale*, *invalid*) with
  the reasons.

The header shows the annotator, their active time, the WARP release and the
predicate group. A warning lists anything unfinished.

The downloads let you look closer:

- **WARP statement set**: the accepted statements, as WARP checked them;
- **Review bundle**: everything, including each annotation's drafts, the
  model's grounding and any judge's advice. Read it when a sentence or
  statement looks doubtful;
- **Parallel corpus**: the paper's text, passages and sentences.

Statements in this workflow do not have individual review statuses; your
decision applies to the whole assignment.

## Decide

Both pages end with the same decision while the assignment is submitted:

- **Mark reviewed** (**Mark the annotation reviewed** on the manual page)
  finishes it.
- **Return for editing** (**Return it to the annotator**) sends it back. It
  shows as **Returned** in the annotator's queue and they can edit it again.

The optional **Note to the annotator** is kept in the project's audit log
with your decision. When you return work, the annotator sees the note, with
your name, in **My queue** and at the top of the paper until they submit it
again. Say what to change.

Every decision, and every statement you move, is recorded in the audit log
with your name.
