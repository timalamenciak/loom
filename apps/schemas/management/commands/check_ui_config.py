from pathlib import Path

import yaml
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.schemas.bindings import build_bindings, check_bindings
from apps.schemas.models import SchemaVersion
from apps.schemas.schema_engine import get_schema_view
from apps.schemas.ui_config import check_ui_config


class Command(BaseCommand):
    help = (
        "Check config/loom_ui.yaml (layers, ontology_routing, widget_overrides, "
        "hidden slots, help text, bindings) against a schema. Names may be a "
        "slot or an alias of one. Exits non-zero on drift."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--schema-version",
            dest="version",
            help="Check against this loaded version (default: the active schema).",
        )

    def handle(self, *args, **options):
        if options.get("version"):
            schema = (
                SchemaVersion.objects.filter(version=options["version"])
                .order_by("-is_active", "-loaded_at")
                .first()
            )
            if schema is None:
                raise CommandError(
                    f"Schema version {options['version']!r} is not loaded. "
                    "Load it with `manage.py load_schema <path>` first."
                )
        else:
            schema = SchemaVersion.get_active()
            if schema is None:
                raise CommandError(
                    "No active SchemaVersion. Load one with "
                    "`manage.py load_schema <path> --activate` first, or pass "
                    "--schema-version."
                )

        ui_config_path = Path(settings.BASE_DIR) / "config" / "loom_ui.yaml"
        ui_config = yaml.safe_load(ui_config_path.read_text(encoding="utf-8")) or {}

        lsv = get_schema_view(schema)
        drift, notes = check_ui_config(lsv, ui_config)
        binding_errors, binding_notes = check_bindings(
            build_bindings(lsv, ui_config.get("bindings") or {})
        )
        errors = drift + binding_errors

        for note in notes + binding_notes:
            self.stdout.write(f"  · {note}")
        if not errors:
            self.stdout.write(
                self.style.SUCCESS(
                    f"config/loom_ui.yaml matches CAMO {schema.version}."
                )
            )
            return

        self.stdout.write(
            self.style.WARNING(
                f"{len(errors)} loom_ui.yaml drift error(s) against "
                f"CAMO {schema.version}:"
            )
        )
        for error in errors:
            self.stdout.write(f"  - {error}")
        raise CommandError(
            f"config/loom_ui.yaml does not match CAMO {schema.version}; "
            "fix the names above (or list them under version_specific_slots)."
        )
