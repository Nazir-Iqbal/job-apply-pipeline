"""Decide what to type into one form field, from its label.

Order: a few rules that depend on the job (am I based in that city, have I worked there),
then the answer bank in its saved order, then answers Nazir gave on earlier forms. A question
the bank knows but has no answer for returns an empty value, which hands the form to Nazir.
"""

import re
from dataclasses import dataclass

from matching.models import Answer, LearnedAnswer


@dataclass
class Resolved:
    value: str
    source: str  # "rule:...", "bank:<key>" or "draft"


def normalize(label: str) -> str:
    text = label.replace("*", " ").replace("(required)", " ").replace("?", " ").lower()
    return re.sub(r"\s+", " ", text).strip()


_BASED_IN = re.compile(r"(?:currently )?(?:based|located|living|residing) in ([a-z .,/-]+)$")
_WORKED_HERE = re.compile(
    r"(previously|ever|before|formerly).*(work|employ|consult|intern)"
    r"|(work|employ|consult).*(before|previously|in the past)"
)
_SPONSORSHIP = re.compile(r"sponsor")
_MIN_YEARS = re.compile(r"(more than|over|at least|minimum(?: of)?) (\d+)\+? years")
_AUTHORIZED = re.compile(
    r"authori[sz]ed to work|work authori[sz]ation|right to work"
    r"|legally (allowed|eligible|permitted|authori[sz]ed) to work"
)


class AnswerBook:
    def __init__(self, answers=None, home="pune, india", learned=None):
        rows = list(answers if answers is not None else Answer.objects.all())
        if learned is None:
            learned = [] if answers is not None else LearnedAnswer.objects.all()
        self.learned = {a.question: a for a in learned}
        self.entries = [
            (a.key, [re.compile(p, re.I) for p in a.patterns], a.answer)
            for a in rows
            if a.key != "past_employers"
        ]
        past = next((a.answer for a in rows if a.key == "past_employers"), "")
        self.past_employers = [p.strip().lower() for p in past.split(";") if p.strip()]
        self.home = home.lower()
        years = next((a.answer for a in rows if a.key == "years_experience"), "")
        self.years = int(years) if years.isdigit() else None

    def resolve(self, label: str, company: str, in_india: bool) -> Resolved | None:
        """in_india: the job is in India, where no visa is needed."""
        text = normalize(label)
        if not text:
            return None
        # "...to remain in your current location" asks about where Nazir is now (India).
        india = in_india or "current location" in text
        if _SPONSORSHIP.search(text):
            return Resolved("No" if india else "Yes", "rule:sponsorship")
        if _AUTHORIZED.search(text):
            return Resolved("Yes" if india else "No", "rule:work_authorization")
        if self.years is not None and (m := _MIN_YEARS.search(text)):
            need = int(m.group(2))
            ok = self.years > need if m.group(1) in ("more than", "over") else self.years >= need
            return Resolved("Yes" if ok else "No", "rule:min_years")
        if m := _BASED_IN.search(text):
            places = [p.strip() for p in re.split(r"[,/]| or ", m.group(1)) if p.strip()]
            here = any(p in self.home for p in places)
            return Resolved("Yes" if here else "No", "rule:based_in")
        if _WORKED_HERE.search(text):
            worked = any(e in company.lower() or company.lower() in e for e in self.past_employers)
            return Resolved("Yes" if worked else "No", "rule:worked_here")
        for key, patterns, answer in self.entries:
            if any(p.search(text) for p in patterns):
                # An empty bank answer means "ask Nazir" (never drafted): use what he answered
                # before, if anything.
                return (not answer and self._learned(text, company)) or Resolved(
                    answer, f"bank:{key}"
                )
        return self._learned(text, company)

    def _learned(self, text: str, company: str) -> Resolved | None:
        known = self.learned.get(text)
        if known and (not known.open_question or known.company.lower() == company.lower()):
            return Resolved(known.answer, "learned")
        return None

    def earlier_answer(self, label: str) -> str:
        """Nazir's answer to the same free-text question at another company, if any."""
        known = self.learned.get(normalize(label))
        return known.answer if known else ""


def looks_like_open_question(label: str) -> bool:
    """A free-text question worth drafting ("Why do you want to join us?"), not a short fact."""
    text = normalize(label)
    if text.startswith("if "):  # a follow-up box ("If other, please specify") has no question
        return False
    return len(text) > 25 or text.startswith(("why", "what", "how", "describe", "tell us"))
