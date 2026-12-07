"""The workflow becomes one setting per project.

It used to be chosen per member (ProjectMembership.workflow) and per
assignment, behind a project switch (Project.interstitial_enabled). Each
project now takes the workflow most of its assignments use: interstitial only
if its switch was on and more of its assignments were interstitial than
manual, otherwise manual. Its untouched assignments (still `assigned`, with
no manual annotation set or interstitial paper) move to that workflow; those
with work keep the workflow it was done in, so nothing is stranded. One
AuditEvent per project records the choice, attributed to its owner.
"""

from django.db import migrations, models

MANUAL, INTERSTITIAL = "manual", "interstitial"
ASSIGNED = "assigned"


def choose_workflow(apps, schema_editor):
    project_model = apps.get_model("projects", "Project")
    event = apps.get_model("audit", "AuditEvent")
    for project in project_model.objects.all():
        counts = {
            workflow: project.assignments.filter(workflow=workflow).count()
            for workflow in (MANUAL, INTERSTITIAL)
        }
        workflow = (
            INTERSTITIAL
            if project.interstitial_enabled and counts[INTERSTITIAL] > counts[MANUAL]
            else MANUAL
        )
        untouched = project.assignments.filter(
            status=ASSIGNED,
            annotation_set__isnull=True,
            interstitial_paper__isnull=True,
        ).exclude(workflow=workflow)
        moved = untouched.update(workflow=workflow)
        kept = project.assignments.exclude(workflow=workflow).count()
        project.workflow = workflow
        project.save(update_fields=["workflow"])
        event.objects.create(
            actor_id=project.created_by_id,
            action="project.workflow.migrate",
            target_type="Project",
            target_id=str(project.pk),
            diff={
                "before": {
                    "interstitial_enabled": project.interstitial_enabled,
                    "assignments": counts,
                },
                "after": {"workflow": workflow},
                "assignments_moved": moved,
                "assignments_kept_in_other_workflow": kept,
            },
        )


def restore_switch(apps, schema_editor):
    project_model = apps.get_model("projects", "Project")
    project_model.objects.filter(workflow=INTERSTITIAL).update(
        interstitial_enabled=True
    )


class Migration(migrations.Migration):

    dependencies = [
        ("projects", "0005_document_text_moves"),
        ("annotation", "0003_set_check"),
        ("interstitial", "0003_share_conversions"),
        ("audit", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="workflow",
            field=models.CharField(
                choices=[
                    ("manual", "Manual WARP annotation"),
                    ("interstitial", "Interstitial sentences"),
                ],
                default="manual",
                max_length=20,
            ),
        ),
        migrations.RunPython(choose_workflow, restore_switch),
        migrations.RemoveField(model_name="project", name="interstitial_enabled"),
        migrations.RemoveField(model_name="projectmembership", name="workflow"),
    ]
