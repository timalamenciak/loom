from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ecoskos import contract, services


class Command(BaseCommand):
    help = (
        "Import an ecoskos release (loom.json) from a path or URL. Concepts are "
        "upserted by IRI and never deleted; the import is audited."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source", required=True, help="Path or http(s) URL of loom.json"
        )
        parser.add_argument(
            "--activate",
            action="store_true",
            help="Make this the active release (unless ECOSKOS_VERSION pins another)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Check the file and print what would change; write nothing",
        )
        parser.add_argument(
            "--user",
            metavar="USERNAME",
            help="Who is importing, for the audit log (required unless --dry-run)",
        )

    def handle(self, *args, **options):
        user = None
        if not options["dry_run"]:
            if not options["user"]:
                raise CommandError("--user is required to import (for the audit log).")
            try:
                user = get_user_model().objects.get(username=options["user"])
            except get_user_model().DoesNotExist:
                raise CommandError(f"No user with username '{options['user']}'.")
        try:
            plan = services.plan_import(options["source"])
            if options["dry_run"]:
                if options["activate"]:
                    services.check_activation(plan.release.version)
            else:
                services.import_release(plan, by=user, activate=options["activate"])
        except (contract.ContractError, services.ReleaseError) as exc:
            raise CommandError(str(exc))
        self.report(plan.summary(), options)
        if user is not None and options["activate"]:
            from apps.ecoskos import sync

            for item in sync.resolve_minted(user):
                if item["applied"]:
                    self.stdout.write(
                        f"  Minted: {item['request'].label} -> {item['concept'].curie}"
                        f" (grounded with {item['term']['id']})"
                    )
            self.stdout.write(
                "  Next: `manage.py ecoskos_sync` reports terms this release "
                "accepted, deprecated or rejected (add --apply to replace them)."
            )

    def report(self, summary, options):
        out = self.stdout
        head = "Dry run: nothing written. " if options["dry_run"] else ""
        verb = "would import" if options["dry_run"] else "imported"
        again = " (already imported: same file)" if summary["reimport"] else ""
        out.write(
            f"{head}ecoskos {summary['version']}{again}: {verb} "
            f"{summary['concepts']} concept(s), SHA-256 {summary['sha256']}."
        )
        out.write(f"  New: {len(summary['new'])}")
        for curie, status in summary["new"]:
            out.write(f"    {curie} ({status})")
        out.write(f"  Status changed: {len(summary['status_changed'])}")
        for curie, old, new in summary["status_changed"]:
            out.write(f"    {curie}: {old} -> {new}")
        out.write(f"  Newly deprecated: {len(summary['newly_deprecated'])}")
        for curie in summary["newly_deprecated"]:
            out.write(f"    {curie}")
        out.write(f"  Newly accepted: {len(summary['newly_accepted'])}")
        for curie in summary["newly_accepted"]:
            out.write(f"    {curie}")
        out.write(
            f"  Updated (any field): {len(summary['updated'])}; "
            f"unchanged: {summary['unchanged']}"
        )
        if options["activate"]:
            out.write(
                f"  {'Would make' if options['dry_run'] else 'Made'} "
                f"{summary['version']} the active release."
            )
        active = services.active_release()
        if not options["dry_run"]:
            out.write(
                self.style.SUCCESS(
                    "Active release: "
                    + (active.version if active else "none (use --activate)")
                )
            )
