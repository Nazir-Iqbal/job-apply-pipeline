"""Decide what to type into one form field, from its label.

Order: a few rules that depend on the job (am I based in that city, do I need a visa there), then
answers Nazir gave to the same question on earlier forms, then the answer bank in its saved order.
A question the bank knows but has no answer for returns an empty value, which hands the form to
Nazir.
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


_BASED_IN = re.compile(r"(?:based|located|living|residing|live|reside) in (?:the )?([a-z .,/-]+)$")
_WORKED_HERE = re.compile(
    r"\b(previously|ever|before|formerly|past)\b.*\b(work|employ|consult|intern)"
    r"|\b(work|employ|consult).*\b(before|previously|in the past)\b"
)
_SPONSORSHIP = re.compile(  # "sponorship" is a real form's typo
    r"spons?or|\b(require|need)\b.*\b(work permit|visa|immigration|right to work support)"
)
_AUTHORIZED = re.compile(
    r"authori[sz]ed to (lawfully |legally )?work|work authori[sz]ation|right to work"
    r"|legally (allowed|eligible|permitted|authori[sz]ed) to work"
)
# The question asks about where Nazir lives now, or names a country, whatever the job's location.
_WHERE_I_LIVE = re.compile(
    r"current location|in india\b|(country|location) (where |in which |that )?you "
    r"(currently |presently )?(reside|live|are (based|located))"
)
_ABROAD = re.compile(r"united states|\bthe u\.?s\.?\b|united kingdom|\bthe uk\b|canada|\bthe eu\b")
_MIN_YEARS = re.compile(
    r"(more than|over|at least|minimum(?: of)?) (\d+)\+? years(?! (?:of age|old|or older))(.*)"
)
_ANY_EXPERIENCE = re.compile(r"^( of)?( (professional|relevant|work|working|industry|total))* exp")
# "If located in the US, in what city...": does not apply to someone living elsewhere.
_IF_LOCATED = re.compile(
    r"^if (?:you are |you live |you reside )?(?:currently )?(?:located |based |living )?in "
    r"(?:the )?([a-z .]+?),? (?:in )?(?:what|which|please)\b"
)
_ASKS_DETAIL = re.compile(r"^(what|where|which|who)\b|\bwhat (city|state|country|address)\b")
# The same question at every company, even when it names the company.
_SHARED = re.compile(
    r"\b(hear|find|learn)\b.*\b(about|of)\b|\b(did you|come to) know about\b"
    r"|demographic data survey"
)
# "Notice Period (In Days)", "Expected CTC (In Lakhs)": only the number goes in.
_UNIT_GIVEN = re.compile(r"\bin (days|lakhs?|lpa)\b")
# Depends on the job, not on Nazir, so one answer must not be reused for the next job.
JOB_SPECIFIC = re.compile(r"anticipat\w* working|interested in relocating|which (office|location)")


def question_key(label: str, company: str) -> str:
    """How a learned question is looked up. "How did you hear about Acme?" and the consent to
    store survey answers are the same everywhere; other questions naming the company are not."""
    text = normalize(label)
    if _SHARED.search(text):
        text = text.replace(company.lower(), "{company}")
    return text[:300]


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
        """in_india: the work would be done from India, where no visa is needed."""
        text = normalize(label)
        if not text:
            return None
        if (m := _IF_LOCATED.search(text)) and m.group(1).strip() not in self.home:
            return Resolved("N/A", "rule:not_applicable")
        found = self._rule(text, company, in_india)
        if found is None:
            found = self._learned(label, company) or self._bank(text)
        # A bare Yes/No does not answer "What city do you live in?".
        if found and found.value in ("Yes", "No") and _ASKS_DETAIL.search(text):
            return self._learned(label, company)
        if found and _UNIT_GIVEN.search(text) and (m := re.match(r"\d+(\.\d+)?\b", found.value)):
            return Resolved(m.group(), found.source)
        return found

    def _rule(self, text: str, company: str, in_india: bool) -> Resolved | None:
        india = bool(_WHERE_I_LIVE.search(text)) or (in_india and not _ABROAD.search(text))
        authorized = _AUTHORIZED.search(text)
        if _SPONSORSHIP.search(text) and not (authorized and "without" in text):
            return Resolved("No" if india else "Yes", "rule:sponsorship")
        if authorized:
            return Resolved("Yes" if india else "No", "rule:work_authorization")
        if self.years is not None and (m := _MIN_YEARS.search(text)):
            need = int(m.group(2))
            ok = self.years > need if m.group(1) in ("more than", "over") else self.years >= need
            if not ok:
                return Resolved("No", "rule:min_years")
            # Enough years overall says nothing about years with one technology.
            if not m.group(3) or _ANY_EXPERIENCE.search(m.group(3)):
                return Resolved("Yes", "rule:min_years")
            return None
        if (m := _BASED_IN.search(text)) and "relocat" not in text:
            places = [p.strip() for p in re.split(r"[,/]| or ", m.group(1)) if p.strip()]
            here = any(p in self.home for p in places)
            return Resolved("Yes" if here else "No", "rule:based_in")
        named = company.lower().split()[0] in text and "government" not in text
        if named and _WORKED_HERE.search(text):
            worked = any(e in company.lower() or company.lower() in e for e in self.past_employers)
            return Resolved("Yes" if worked else "No", "rule:worked_here")
        return None

    def _bank(self, text: str) -> Resolved | None:
        for key, patterns, answer in self.entries:
            if any(p.search(text) for p in patterns):
                # An empty answer means "ask Nazir" (never drafted).
                return Resolved(answer, f"bank:{key}")
        return None

    def _learned(self, label: str, company: str) -> Resolved | None:
        known = self.learned.get(question_key(label, company))
        if known and (not known.open_question or known.company.lower() == company.lower()):
            return Resolved(known.answer, "learned")
        return None

    def earlier_answer(self, label: str, company: str) -> str:
        """Nazir's answer to the same free-text question at another company, if any."""
        known = self.learned.get(question_key(label, company))
        return known.answer if known else ""


def looks_like_open_question(label: str) -> bool:
    """A free-text question worth drafting ("Why do you want to join us?"), not a short fact."""
    text = normalize(label)
    if text.startswith("if "):  # a follow-up box ("If other, please specify") has no question
        return False
    return len(text) > 25 or text.startswith(("why", "what", "how", "describe", "tell us"))
