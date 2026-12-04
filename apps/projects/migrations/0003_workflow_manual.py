"""Graph assignments become manual WARP assignments, reset to the start.

The CAMO graph they held is gone (projects.0002), so a former graph assignment
starts again as `assigned`, with no validation issues. Its work sessions are
kept: the time was spent. One AuditEvent per changed assignment records the
status it had, attributed to whoever assigned it.
"""

from django.db import migrations

OLD, NEW = "graph", "manual"
ASSIGNED = "assigned"


def to_manual(apps, schema_editor):
    membership = apps.get_model("projects", "ProjectMembership")
    assignment = apps.get_model("projects", "Assignment")
    event = apps.get_model("audit", "AuditEvent")
    membership.objects.filter(workflow=OLD).update(workflow=NEW)
    for row in assignment.objects.filter(workflow=OLD):
        before = {
            "workflow": OLD,
            "status": row.status,
            "has_validation_issues": row.has_validation_issues,
        }
        row.workflow = NEW
        row.status = ASSIGNED
        row.has_validation_issues = False
        row.validation_issues = []
        row.save(
            update_fields=[
                "workflow",
                "status",
                "has_validation_issues",
                "validation_issues",
            ]
        )
        event.objects.create(
            actor_id=row.assigned_by_id,
            action="assignment.reset_for_warp",
            target_type="Assignment",
            target_id=str(row.pk),
            diff={
                "before": before,
                "after": {"workflow": NEW, "status": ASSIGNED},
                "reason": "the CAMO graph was removed; manual work restarts on WARP",
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0002_drop_camo_data"),
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(to_manual, migrations.RunPython.noop),
    ]
