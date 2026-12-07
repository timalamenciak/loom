# User guide

This part of the documentation is for the people who use Loom in a browser:
annotators, reviewers and project admins. Installing and running Loom is in
the technical documentation.

Loom turns what a paper says into **WARP statements**: structured claims an
ecologist could check against the paper. Each statement belongs to one
*predicate group* (causal, interaction, recommendation, tolerance, cost,
implementation, criteria, and any group a later WARP release adds), links
*nodes* (the things the claim is about, such as "nitrogen addition" or "grass
biomass"), and is anchored to the passages of the paper it comes from.

## Which guide do I need?

| You are | Read |
|---|---|
| An annotator with a **Manual WARP annotation** assignment | [Manual annotation](#manual-annotation) below |
| An annotator with an **Interstitial sentences** assignment | [The interstitial sentences workflow](interstitial.md) |
| A reviewer | [Review submitted work](reviewing.md) |
| A project admin or owner | [Run a project](project-admin.md) |

Every annotator should also read [Receive an assignment](assignments.md) and
[Find the claims](finding-claims.md).

## Two workflows

Your project's owner chooses one of two workflows for every paper in the
project. **My queue** shows which, in the **Workflow** column.

- **Manual WARP annotation.** You read the paper, select passages, and fill in
  the WARP forms yourself: nodes, statements and supporting records. No model
  is involved.
- **Interstitial sentences.** A model reads the sections you choose and
  writes one short sentence per finding. You verify each sentence, a model
  fits each to a WARP statement, and you accept each statement. The models
  only propose; you decide.

Both end the same way: you submit, and a reviewer reviews your work.

## Manual annotation

1. Open the paper from **My queue** ([Receive an assignment](assignments.md)).
2. Read it and find the claims worth recording
   ([Find the claims](finding-claims.md)).
3. Select a passage, then make the nodes the claim is about
   ([Make nodes](creating-nodes.md)).
4. Start a statement of the right group and fill it in
   ([Make statements](statements.md)), adding any supporting records it needs
   ([Supporting records](records.md)).
5. Save and check each statement until it passes, then mark it complete
   ([Save and resume](saving-and-resuming.md)).
6. Run WARP's checks of the whole annotation and submit it
   ([Complete and submit](completing-and-submitting.md)).

[The annotation page](workspace.md) describes the page you work on, and
[Workbooks](workbooks.md) how to work in a spreadsheet instead.

## Ground rules

- Record only what the paper says. Every statement needs the passage it comes
  from.
- Use terms from the lookup where you can; when no term fits, a `TODO:label`
  placeholder is always accepted and keeps you moving.
- Loom counts only the time you actively work on the page. Pause the timer if
  you step away.

Loom also has short in-app help: **Help** in the top bar.
