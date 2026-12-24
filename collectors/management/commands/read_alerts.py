from django.core.management.base import BaseCommand, CommandError

from collectors.alerts import read_alerts
from core.inbox import InboxError


class Command(BaseCommand):
    help = "Read new job-alert emails now and add their jobs. Run `score` afterwards."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=3, help="How many days back to look")

    def handle(self, *args, **opts):
        try:
            counts = read_alerts(days=opts["days"])
        except InboxError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"alerts: {counts}"))
