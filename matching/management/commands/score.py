from django.core.management.base import BaseCommand

from matching.tasks import score_jobs


class Command(BaseCommand):
    help = "Score jobs now (rules, embeddings, LLM). --cap limits LLM calls in this run."

    def add_arguments(self, parser):
        parser.add_argument(
            "--cap", type=int, help="Max LLM calls (default: SCORING DAILY_LLM_CAP)"
        )

    def handle(self, *args, **opts):
        counts = score_jobs(cap=opts["cap"])
        self.stdout.write(self.style.SUCCESS(f"score: {counts}"))
