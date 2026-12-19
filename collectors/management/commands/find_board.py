import re

import httpx
from django.core.management.base import BaseCommand

from collectors.normalize import is_relevant_title
from collectors.platforms import PLATFORMS, make_client

_INDIA = re.compile(
    r"\b(india|bengaluru|bangalore|pune|mumbai|hyderabad|chennai|gurgaon|gurugram|noida|delhi)\b",
    re.I,
)


class Command(BaseCommand):
    help = (
        "Check which hiring platform a company uses, by trying a board token on Greenhouse, "
        "Lever and Ashby. With --csv, prints seed rows for the boards found."
    )

    def add_arguments(self, parser):
        parser.add_argument("tokens", nargs="+", help="Likely board tokens, e.g. postman razorpay")
        parser.add_argument("--csv", action="store_true", help="Print companies_seed.csv rows")

    def handle(self, *args, **opts):
        with make_client() as client:
            for token in opts["tokens"]:
                found = False
                for platform, fetch in PLATFORMS.items():
                    try:
                        jobs = fetch(token, client)
                    except (httpx.HTTPError, ValueError, KeyError):
                        continue
                    if not jobs:
                        continue
                    found = True
                    relevant = [j for j in jobs if is_relevant_title(j.title)]
                    india = [j for j in relevant if _INDIA.search(j.location)]
                    if opts["csv"]:
                        self.stdout.write(f"{token},{platform},{token},2,")
                    else:
                        self.stdout.write(
                            f"{token:<20} {platform:<11} {len(jobs):>4} jobs, "
                            f"{len(relevant):>4} engineering, {len(india):>3} in India"
                        )
                if not found and not opts["csv"]:
                    self.stdout.write(f"{token:<20} not found on any platform")
