"""Refuse a database that stopped partway through the CAMO-era migrations.

The WARP-only release replaces each app's CAMO-era migrations with one squashed
migration. Django counts that as applied only when every migration it replaces
was applied; a database that applied some of them would be migrated from a
history the release no longer has. Upgrade such a database to camo-final first
(docs/upgrade-to-warp.md, step 0).
"""

from django.core.checks import Error, Tags, register
from django.db import DatabaseError, connections
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

SQUASHED = "0001_squashed_warp"
APPS = ("projects", "documents", "annotation", "interstitial")


def partially_migrated(connection):
    """{app: [replaced migrations not applied]} for apps applied only in part."""
    recorder = MigrationRecorder(connection)
    if not recorder.has_table():
        return {}
    applied = recorder.applied_migrations()
    loader = MigrationLoader(None, ignore_no_migrations=True, load=False)
    loader.load_disk()
    found = {}
    for app in APPS:
        migration = loader.disk_migrations.get((app, SQUASHED))
        if migration is None or (app, SQUASHED) in applied:
            continue
        done = [key for key in migration.replaces if key in applied]
        if done and len(done) < len(migration.replaces):
            found[app] = sorted(name for _, name in set(migration.replaces) - set(done))
    return found


@register(Tags.database)
def check_camo_era_migrations(app_configs=None, databases=None, **kwargs):
    errors = []
    for alias in databases or ():
        try:
            missing = partially_migrated(connections[alias])
        except DatabaseError:
            continue  # no database yet, or no migration table: nothing to check
        for app, names in missing.items():
            errors.append(
                Error(
                    f"The {app} app is partially migrated from the CAMO era "
                    f"(not applied: {', '.join(names)}).",
                    hint="Migrate this database on the camo-final release first; "
                    "see docs/upgrade-to-warp.md.",
                    id="projects.E001",
                )
            )
    return errors
