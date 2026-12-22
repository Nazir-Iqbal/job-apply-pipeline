from django.core.management.base import BaseCommand

from apply.runner import run, serve
from core.models import Application


class Command(BaseCommand):
    help = (
        "Fill application forms for approved jobs. review: you check and press Submit; "
        "auto: submits by itself (needs APPLY_AUTO_SUBMIT=true); "
        "dry-run: fill and screenshot only; "
        "serve: keep a browser open for the Apply page's Open & autofill buttons."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--mode", choices=["serve", "review", "auto", "dry-run"], default="review"
        )
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--id", type=int, action="append", help="Only these application ids")
        parser.add_argument("--headless", action="store_true", help="No visible browser window")

    def handle(self, *args, **opts):
        if opts["mode"] == "serve":
            serve()
            return
        apps = Application.objects.select_related("job__company").order_by("created_at")
        if opts["id"]:
            apps = apps.filter(pk__in=opts["id"])
        else:
            apps = apps.filter(status=Application.Status.APPROVED)
        apps = list(apps[: opts["limit"]])
        if not apps:
            self.stdout.write("Nothing approved to apply to.")
            return
        headless = opts["headless"] or opts["mode"] == "dry-run"
        results = run(apps, opts["mode"], headless=headless)
        sent = sum(1 for _, outcome in results if outcome.startswith("submitted"))
        self.stdout.write(self.style.SUCCESS(f"Done: {sent} submitted of {len(results)}"))
