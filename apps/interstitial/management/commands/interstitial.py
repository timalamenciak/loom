"""Run one of the interstitial engine's command-line tools.

    python manage.py interstitial warp_snapshot acquire
    python manage.py interstitial warp_cli validate papers/<id>
    python manage.py interstitial extract_findings paper.pdf --dry-run

Each tool keeps its own argument parser, so everything after the tool's name
is passed to it untouched and `--help` after the name is that tool's help.
"""

import importlib
import sys

from django.core.management.base import BaseCommand, CommandError

ENGINE = "apps.interstitial.engine"
TOOLS = {
    "warp_snapshot": f"{ENGINE}.warp_snapshot",
    "warp_adapter": f"{ENGINE}.warp_adapter",
    "warp_vocab": f"{ENGINE}.warp_vocab",
    "extract_findings": f"{ENGINE}.extract_findings",
    "vocab_helper": f"{ENGINE}.vocab_helper",
    "schema_test": f"{ENGINE}.schema_test",
    "camo_digest": f"{ENGINE}.camo_digest",
    "warp_cli": f"{ENGINE}.research.warp_cli",
    "warp_eval": f"{ENGINE}.research.warp_eval",
    "warp_retrieval_smoke": f"{ENGINE}.research.warp_retrieval_smoke",
    "migrate_camo": f"{ENGINE}.research.migrate_camo",
    "migrate_corpus": f"{ENGINE}.research.migrate_corpus",
}


DJANGO_OPTIONS = ("--settings", "--pythonpath")


def without_django_options(args):
    """Drop --settings/--pythonpath: Django has already applied them, and the
    tool's parser would refuse them."""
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
    help = "Run an interstitial engine tool: interstitial <tool> [its arguments]. " + (
        "Tools: " + ", ".join(sorted(TOOLS))
    )

    def run_from_argv(self, argv):
        # argv is [manage.py, "interstitial", tool, *args]; Django's own parser
        # would reject the tool's options, so the tool parses them itself.
        if len(argv) < 3 or argv[2] in ("-h", "--help"):
            self.stdout.write(self.help)
            return
        name, args = argv[2], without_django_options(argv[3:])
        if name not in TOOLS:
            raise CommandError(
                f"no tool {name!r}; choose one of: {', '.join(sorted(TOOLS))}"
            )
        module = importlib.import_module(TOOLS[name])
        if name == "camo_digest":  # takes one path, not an argv list
            if len(args) != 1:
                raise CommandError("camo_digest takes one path to a CAMO schema")
            returned = module.main(args[0])
        else:
            returned = module.main(args)
        sys.exit(returned if isinstance(returned, int) else 0)

    def handle(self, *args, **options):  # pragma: no cover - run_from_argv is the entry
        raise CommandError("run as: python manage.py interstitial <tool> [arguments]")
