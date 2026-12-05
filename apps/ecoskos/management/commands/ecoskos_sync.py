"""After importing an ecoskos release: ground requested clusters whose term
was minted, report prototype terms the release accepted, deprecated or
rejected, and apply their replacements. With --curies instead: write
TODO:ecoskos-NNNNNNN placeholders as ecoskos:NNNNNNN CURIEs where the
annotation's WARP release declares the prefix and the slot takes it. A dry
run unless --apply; --revert undoes either kind of run."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.ecoskos import curation, sync
from apps.ecoskos.models import ReplacementRun
from apps.projects.models import Project


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--project", type=int, help="one project (default: all)")
        parser.add_argument(
            "--minted", action="store_true", help="only minted requests"
        )
        parser.add_argument(
            "--replacements", action="store_true", help="only the replacements"
        )
        parser.add_argument(
            "--curies",
            action="store_true",
            help="only: placeholders written as ecoskos: CURIEs where they fit",
        )
        parser.add_argument(
            "--apply", action="store_true", help="write (default: dry run)"
        )
        parser.add_argument(
            "--revert", type=int, metavar="RUN", help="undo a run (either kind)"
        )
        parser.add_argument("--user", help="who is recorded (required to write)")

    def handle(self, *args, **options):
        user = None
        if options["apply"] or options["revert"]:
            if not options["user"]:
                raise CommandError("--user is required to write (for the audit log).")
            try:
                user = get_user_model().objects.get(username=options["user"])
            except get_user_model().DoesNotExist:
                raise CommandError(f"No user with username '{options['user']}'.")
        if options["revert"]:
            try:
                sync.revert(ReplacementRun.objects.get(pk=options["revert"]), user)
            except (ReplacementRun.DoesNotExist, curation.Refused) as exc:
                raise CommandError(str(exc))
            self.stdout.write(f"Undid run {options['revert']}.")
            return
        projects = Project.objects.all()
        if options["project"]:
            projects = projects.filter(pk=options["project"])
        both = not (options["minted"] or options["replacements"] or options["curies"])
        dry = not options["apply"]
        if dry:
            self.stdout.write("Dry run: nothing written.")
        for project in projects:
            if options["curies"]:
                self.curies(project, user, dry)
            if both or options["minted"]:
                self.minted(project, user, dry)
            if both or options["replacements"]:
                self.replacements(project, user, dry)

    def minted(self, project, user, dry):
        for item in sync.resolve_minted(user, project, dry_run=dry):
            term = item["term"]
            verb = "would ground" if dry else "grounded"
            what = (
                f"{verb} with {term['id']}" if term else "not choosable: left requested"
            )
            self.stdout.write(
                f"[{project.name}] {item['request'].label} -> {item['concept'].curie}: {what}"
            )

    def replacements(self, project, user, dry):
        groups = sync.report(project)
        for group in groups:
            to = (group["replacement"] or {}).get("id") or "a gap flag"
            self.stdout.write(
                f"[{project.name}] {group['curie']} {group['label']} ({group['status']}): "
                f"{len(group['uses'])} slot(s) -> {to}"
            )
            for use in group["uses"]:
                self.stdout.write(f"    {use.document[:50]} {use.handle} {use.slot}")
        if groups and not dry:
            run = sync.apply_replacements(project, user, dry_run=False)["run"]
            self.stdout.write(f"[{project.name}] Applied: replacement run {run.pk}.")

    def curies(self, project, user, dry):
        found = sync.rewrite_curies(project, user, dry_run=dry)
        for change in found["changes"]:
            if change["action"] == "rewrite":
                verb = "would write" if dry else "wrote"
                what = f"{verb} {change['curie']}"
            else:
                what = f"kept: {change['reason']}"
            self.stdout.write(
                f"[{project.name}] {change['document'][:50]} {change['handle']} "
                f"{change['slot']} {change['value']}: {what}"
            )
        if found["run"] is not None:
            self.stdout.write(f"[{project.name}] Applied: CURIE run {found['run'].pk}.")
