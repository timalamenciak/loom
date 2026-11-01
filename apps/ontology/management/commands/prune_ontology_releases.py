from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ontology.prune import apply_prune, plan_prune


class Command(BaseCommand):
    help = (
        "Delete ontology snapshots and bulk releases that no project or graph "
        "references (see apps/ontology/prune.py). Reports only, unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Delete (default: report only)"
        )
        parser.add_argument(
            "--actor", metavar="USERNAME", help="Admin recorded in the audit log"
        )

    def handle(self, *args, **options):
        plan = plan_prune()
        if not plan:
            self.stdout.write("Nothing to prune.")
            return

        for snapshot in plan.snapshots:
            self.stdout.write(f"  snapshot #{snapshot.pk} {snapshot.name}")
        for release in plan.releases:
            self.stdout.write(
                f"  release #{release.pk} {release.name} "
                f"({release.source_sha256[:12] or release.status}, "
                f"{release.term_count:,} terms)"
            )
        for record in plan.update_checks:
            self.stdout.write(f"  update check for {record.module_name} (now remote)")
        totals = (
            f"{len(plan.snapshots)} snapshot(s), {len(plan.releases)} release(s), "
            f"{plan.term_count:,} term(s), {len(plan.update_checks)} update check(s)"
        )

        if not options["apply"]:
            self.stdout.write(f"\nWould delete {totals}. Re-run with --apply.")
            return
        if not options.get("actor"):
            raise CommandError("--apply needs --actor <username> for the audit log")
        try:
            actor = get_user_model().objects.get(username=options["actor"])
        except get_user_model().DoesNotExist:
            raise CommandError(f"User {options['actor']!r} not found")

        apply_prune(plan, actor)
        self.stdout.write(self.style.SUCCESS(f"\nDeleted {totals}."))
