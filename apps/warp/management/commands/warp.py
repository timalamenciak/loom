"""WARP, Loom's schema: the approved releases and what Loom reads from them.

    python manage.py warp acquire [--revision <tag>]           # copy a release into a snapshot
    python manage.py warp approve <commit> [--default]         # review it, record it in the registry
    python manage.py warp list                                 # approved releases, default first
    python manage.py warp verify [--commit <c> | --all]        # check snapshots against the registry
    python manage.py warp show [--commit <c>]                  # provenance, groups, limitations
    python manage.py warp groups                               # the predicate groups Loom found
    python manage.py warp digest [--group <name>]              # the schema as a model is shown it
    python manage.py warp inspect <statements.yaml> ...        # check StatementSet files
    python manage.py warp contract [--commit <c>] [--scripts]  # can Loom annotate every group?

Each command keeps its own argument parser: `--help` after its name is its help.
"""

import sys

from django.core.management.base import BaseCommand, CommandError

SNAPSHOT_COMMANDS = ("acquire", "approve", "list", "verify", "show")
SCHEMA_COMMANDS = ("groups", "digest", "inspect")
CONTRACT_COMMANDS = ("contract",)
DJANGO_OPTIONS = ("--settings", "--pythonpath")


def without_django_options(args):
    """Drop --settings/--pythonpath: Django has already applied them."""
    kept, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in DJANGO_OPTIONS:
            skip = True
        elif not arg.startswith(tuple(f"{option}=" for option in DJANGO_OPTIONS)):
            kept.append(arg)
    return kept


class Command(BaseCommand):
    help = (
        "WARP snapshot and schema tools: warp <command> [its arguments]. Commands: "
        + (", ".join(SNAPSHOT_COMMANDS + SCHEMA_COMMANDS + CONTRACT_COMMANDS))
    )

    def run_from_argv(self, argv):
        # argv is [manage.py, "warp", command, *args]; the command parses its own.
        if len(argv) < 3 or argv[2] in ("-h", "--help"):
            self.stdout.write(self.help)
            return
        name, args = argv[2], without_django_options(argv[3:])
        if name in SNAPSHOT_COMMANDS:
            from apps.warp.core import warp_snapshot as tool
        elif name in SCHEMA_COMMANDS:
            from apps.warp.core import warp_adapter as tool
        elif name in CONTRACT_COMMANDS:
            from apps.warp.core import contract as tool
        else:
            self.stderr.write(
                f"no command {name!r}; choose one of: "
                + ", ".join(SNAPSHOT_COMMANDS + SCHEMA_COMMANDS + CONTRACT_COMMANDS)
            )
            sys.exit(2)
        returned = tool.main([name, *args])
        sys.exit(returned if isinstance(returned, int) else 0)

    def handle(self, *args, **options):  # pragma: no cover - run_from_argv is the entry
        raise CommandError("run as: python manage.py warp <command> [arguments]")
