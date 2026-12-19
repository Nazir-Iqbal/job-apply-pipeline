import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.models import Company

DEFAULT_PATH = Path(settings.BASE_DIR) / "data" / "companies_seed.csv"


class Command(BaseCommand):
    help = (
        "Create or update target companies from a CSV (name,platform,board_token,priority,notes)."
    )

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?", default=str(DEFAULT_PATH))

    def handle(self, *args, **opts):
        path = Path(opts["path"])
        if not path.exists():
            raise CommandError(f"{path} not found")
        platforms = set(Company.Platform.values)
        created = updated = 0
        with path.open(newline="") as f:
            for line, row in enumerate(csv.DictReader(f), start=2):
                platform = row["platform"].strip().lower()
                if platform not in platforms:
                    raise CommandError(f"line {line}: unknown platform {platform!r}")
                _, is_new = Company.objects.update_or_create(
                    platform=platform,
                    board_token=row["board_token"].strip(),
                    defaults={
                        "name": row["name"].strip(),
                        "priority": int(row.get("priority") or 2),
                        "notes": (row.get("notes") or "").strip(),
                    },
                )
                created += is_new
                updated += not is_new
        self.stdout.write(self.style.SUCCESS(f"{created} created, {updated} updated"))
