"""Which job locations count as India."""

import re

from django.db.models import Q

_CITIES = (
    "bengaluru|bangalore|pune|mumbai|hyderabad|chennai|gurgaon|gurugram|noida|delhi|kolkata|"
    "ahmedabad"
)
_INDIA = re.compile(rf"\b(india|ind|{_CITIES})\b", re.I)
_REMOTE_FROM_INDIA = re.compile(r"remote.*\b(apac|asia|worldwide|global|anywhere)\b", re.I)
# The same test inside the database ("india" but not "Indiana").
IN_INDIA = Q(job__location__iregex=rf"india([^n]|$)|{_CITIES}") | Q(
    job__location__iregex=r"remote.*(apac|asia|worldwide|global|anywhere)"
)


def works_from_india(location: str) -> bool:
    """In India, or remote from a region that includes it: no visa needed."""
    return bool(_INDIA.search(location) or _REMOTE_FROM_INDIA.search(location))
