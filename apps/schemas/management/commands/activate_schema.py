"""
python manage.py activate_schema 0.8.0 [--include-existing-projects] [--dry-run]

Make an already-loaded SchemaVersion the system-active schema — the one *new*
projects (and new graphs in projects with no schema of their own) use.

By default existing projects are left where they are: every project that has
no ``active_schema`` of its own (so would silently follow the switch) is first
pinned to the schema that is active now. Existing graphs are unaffected either
way — each stays pinned to its own SchemaVersion until an admin runs
``migrate_graph --apply``. ``--include-existing-projects`` skips the pinning so
those projects move too; that is a decision for a human (see
docs/operations.md, "Upgrading the CAMO schema").
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.projects.models import Project
from apps.schemas.models import SchemaVersion
from apps.schemas.schema_engine import invalidate_cache


class Command(BaseCommand):
    help = (
        "Activate a loaded schema version for new projects (existing ones keep theirs)."
    )

    def add_arguments(self, parser):
        parser.add_argument("version", help="Loaded schema version, e.g. 0.8.0")
        parser.add_argument(
            "--include-existing-projects",
            action="store_true",
            help="Don't pin existing projects first; they follow the new schema too",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Show what would change"
        )

    def handle(self, *args, **options):
        target = (
            SchemaVersion.objects.filter(version=options["version"])
            .order_by("-is_active", "-loaded_at", "-pk")
            .first()
        )
        if target is None:
            raise CommandError(
                f"Schema version {options['version']!r} is not loaded. "
                "Load it first with `manage.py load_schema <path>`."
            )
        current = SchemaVersion.get_active()
        if current is not None and current.pk == target.pk:
            self.stdout.write(f"CAMO {target.version} is already active.")
            return

        followers = Project.objects.filter(active_schema__isnull=True)
        pin = current is not None and not options["include_existing_projects"]
        names = list(followers.values_list("name", flat=True))

        if pin and names:
            self.stdout.write(
                f"Pinning {len(names)} existing project(s) to CAMO {current.version}:"
            )
            for name in names:
                self.stdout.write(f"  - {name}")
        elif names:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(names)} existing project(s) will follow CAMO "
                    f"{target.version} for new graphs."
                )
            )
        if options["dry_run"]:
            self.stdout.write("Dry run: nothing was changed.")
            return

        with transaction.atomic():
            if pin:
                followers.update(active_schema=current)
            SchemaVersion.objects.exclude(pk=target.pk).update(is_active=False)
            target.is_active = True
            target.save(update_fields=["is_active"])
        invalidate_cache()
        self.stdout.write(
            self.style.SUCCESS(f"CAMO {target.version} is now active for new projects.")
        )
