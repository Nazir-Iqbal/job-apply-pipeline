from django.core.management.base import BaseCommand, CommandError

from collectors.platforms import make_client
from collectors.tasks import collect_all, collect_company, collectable_companies


class Command(BaseCommand):
    help = "Collect jobs now: all target companies, or one with --company."

    def add_arguments(self, parser):
        parser.add_argument("--company", help="Company name (case-insensitive) to collect alone")

    def handle(self, *args, **opts):
        if not opts["company"]:
            counts = collect_all()
            self.stdout.write(self.style.SUCCESS(f"collect: {counts}"))
            return
        company = collectable_companies().filter(name__iexact=opts["company"]).first()
        if company is None:
            raise CommandError(f"No collectable company named {opts['company']!r}")
        with make_client() as client:
            counts = collect_company(company, client)
        self.stdout.write(self.style.SUCCESS(f"{company.name}: {counts}"))
