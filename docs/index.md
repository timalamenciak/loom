# Loom documentation

Loom is a workbench for recording what scientific papers say as
[WARP](https://github.com/timalamenciak/warp) statements: structured claims
about ecological evidence, each anchored to the passages it comes from, which
EcoWeaver's pipelines consume.

The documentation is in two parts.

## User documentation

For the people who use Loom in a browser. No commands, no code.

| You are | Start with |
|---|---|
| New to Loom | [User guide](user-guide/index.md): the two workflows and which guide you need |
| An annotator, manual workflow | [Receive an assignment](user-guide/assignments.md), then [The annotation page](user-guide/workspace.md) |
| An annotator, interstitial sentences | [The interstitial sentences workflow](user-guide/interstitial.md) |
| A reviewer | [Review submitted work](user-guide/reviewing.md) |
| A project admin or owner | [Run a project](user-guide/project-admin.md) |

Loom has two ways to annotate a paper, chosen by the project admin for each
assignment:

- **Manual WARP annotation**: the annotator selects passages and fills in
  WARP's forms.
- **Interstitial sentences**: a model writes one sentence per finding and
  fits each to a WARP statement; the annotator verifies every sentence and
  accepts every statement.

## Technical documentation

For the people who run a Loom server or change its code.

| Page | What it covers |
|---|---|
| [Operations](operations.md) | Deployment, configuration, network access, backups, restores and upgrades |
| [Site administration](admin-guide.md) | WARP releases, model endpoints, the worker, command-line tools |
| [Upgrading to WARP-only Loom](upgrade-to-warp.md) | Moving an instance off the CAMO era |
| [Development](development.md) | Setting up, the quality gate, where to make a change, writing documentation |
| [Architecture](architecture.md) and [Data model](data-model.md) | How Loom is built around WARP |
| [Interstitial workflow](interstitial/README.md) | How the model-assisted workflow works, and its research tools |

`CLAUDE.md` in the repository gives the rules the code keeps. Documents from
Loom's CAMO era are kept in `docs/history/`.
