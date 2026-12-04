# Loom documentation

Loom is a workbench for recording what scientific papers say as
[WARP](https://github.com/timalamenciak/warp) statements: structured claims
about ecological evidence, each anchored to the passages it comes from, which
EcoWeaver's pipelines consume.

## Annotators

The [annotator guide](user-guide/index.md) follows a manual assignment from
the queue to submission:

1. Open a paper from **My queue**.
2. Read it and find the claims worth recording.
3. Select a passage and make the nodes the claim is about.
4. Start a statement of the claim's predicate group and fill it in.
5. Save and check it until it passes, then mark it complete.
6. Run WARP's checks of the whole annotation and select **Submit for review**.

Assignments in the interstitial sentences workflow, where a model proposes
sentences and statements for you to verify and accept, are described in
[Interstitial sentences](user-guide/interstitial.md).

## Administrators and developers

- [Admin guide](admin-guide.md): WARP releases and moving projects between
  them, projects and documents, members and workflows, the interstitial
  models, review and export.
- [Operations](operations.md): deployment, the worker, backups, restores and
  upgrades. [Upgrading to WARP-only Loom](upgrade-to-warp.md) covers moving an
  instance off the CAMO era.
- [Architecture](architecture.md) and [Data model](data-model.md): how Loom is
  built around WARP. `CLAUDE.md` in the repository gives the rules the code
  keeps.

Documents from Loom's CAMO era are kept in `docs/history/`.
