from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ecoskos import legacy


class Command(BaseCommand):
    help = (
        "Turn values stored before gap flags existed (TODO: placeholders, a "
        "node's entity_term in the source's words, unresolved interstitial "
        "terms) into gap flags with origin 'legacy', keeping the original "
        "text. Dry run unless --apply; --revert undoes it."
    )

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help="Write the changes")
        mode.add_argument(
            "--revert",
            action="store_true",
            help="Put the original text back and remove open legacy flags",
        )
        parser.add_argument(
            "--user",
            metavar="USERNAME",
            help="Who is converting, for the audit log (required with --apply or --revert)",
        )

    def handle(self, *args, **options):
        writes = options["apply"] or options["revert"]
        user = None
        if writes:
            if not options["user"]:
                raise CommandError("--user is required to write (for the audit log).")
            try:
                user = get_user_model().objects.get(username=options["user"])
            except get_user_model().DoesNotExist:
                raise CommandError(f"No user with username '{options['user']}'.")
        if options["revert"]:
            count = legacy.revert(user)
            self.stdout.write(f"Reverted {count} legacy flag(s).")
            return
        counts = legacy.convert(user, dry_run=not options["apply"])
        head = (
            "Converted"
            if options["apply"]
            else "Dry run: nothing written. Would convert"
        )
        self.stdout.write(f"{head} {sum(counts.values())} value(s).")
        for kind, count in sorted(counts.items()):
            self.stdout.write(f"  {kind}: {count}")
