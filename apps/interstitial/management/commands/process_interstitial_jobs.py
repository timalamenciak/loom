import time

from django.core.management.base import BaseCommand

from apps.interstitial import services


class Command(BaseCommand):
    help = (
        "Run queued interstitial jobs, one at a time (model endpoints are shared). "
        "Use --watch to run continuously."
    )

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=int, default=3)

    def handle(self, *args, **options):
        recovered = services.recover_interrupted()
        if recovered:
            self.stdout.write(f"Marked {recovered} interrupted job(s) as failed.")
        while True:
            job = services.next_job()
            if job:
                self.stdout.write(
                    f"Running {job.step} for paper {job.paper.identifier}"
                )
                job = services.run_job(job)
                self.stdout.write(f"Job #{job.pk}: {job.status}")
            elif not options["watch"]:
                break
            else:
                time.sleep(max(1, options["interval"]))
