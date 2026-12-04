import time

from django.core.management.base import BaseCommand

from apps.projects import jobs


class Command(BaseCommand):
    help = (
        "Run queued jobs (document conversions, interstitial steps, ...), one at "
        "a time, taking the queues in turn. Use --watch to run continuously."
    )

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--interval", type=int, default=3)

    def handle(self, *args, **options):
        for name, count in jobs.recover().items():
            if count:
                self.stdout.write(
                    f"Marked {count} interrupted {name} job(s) as failed."
                )
        last = None
        while True:
            ran = jobs.run_next(after=last)
            if ran:
                last, item = ran
                self.stdout.write(f"{last}: {jobs.QUEUES[last].describe(item)}")
            elif not options["watch"]:
                break
            else:
                time.sleep(max(1, options["interval"]))
