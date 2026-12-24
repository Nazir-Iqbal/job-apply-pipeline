"""Read and fill application forms in a Playwright page. Platform-neutral: fields are found by
their visible labels, so Greenhouse, Ashby and Lever forms go through the same code."""

import re
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Page

# Collects every fillable field with the text a person would read as its label.
FIELDS_JS = r"""
() => {
  const labelEl = (el) => {
    for (const ref of [el.id, el.name]) {
      if (!ref) continue;
      const l = document.querySelector(`label[for="${CSS.escape(ref)}"]`);
      if (l) return l;
    }
    const wrap = el.closest(
      'label, fieldset, .field, [class*=field], [class*=Field], [class*=question]');
    return wrap ? (wrap.querySelector('label, legend') || wrap) : null;
  };
  const labelFor = (el, lab) => {
    const by = el.getAttribute('aria-labelledby');
    if (by && !(el.id && lab && lab.htmlFor === el.id)) {
      return by.split(' ').map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
    }
    if (lab) return lab.tagName === 'LABEL' || lab.tagName === 'LEGEND'
      ? lab.innerText : lab.innerText.slice(0, 200);
    return el.getAttribute('aria-label') || el.placeholder || '';
  };
  const out = [];
  for (const el of document.querySelectorAll('input, textarea, select')) {
    // Ashby's Yes/No questions: two buttons with aria-pressed and a hidden checkbox.
    const group = el.type === 'checkbox' && el.closest('[role=group]');
    const pressed = group && group.querySelector('button[aria-pressed="true"]');
    const yesno = group && group.querySelector('button[aria-pressed]');
    const kind = yesno ? 'yesno'
      : el.tagName === 'SELECT' ? 'select'
      : el.getAttribute('role') === 'combobox' ? 'combobox'
      : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text');
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(kind)) continue;
    const key = el.id ? `#${CSS.escape(el.id)}` : (el.name ? `[name="${el.name}"]` : null);
    if (!key || /recaptcha|hcaptcha|iti-\d|search-input/i.test(key)) continue;
    const lab = labelEl(el);
    const label = (labelFor(el, lab) || '').replace(/\s+/g, ' ').trim();
    // Required: the attribute, a trailing *, or (Ashby) a "required" class on the label.
    const required = el.required || el.getAttribute('aria-required') === 'true'
      || /\*\s*$/.test(label) || !!(lab && /required/i.test(lab.className));
    // What a person sees: the chosen option for dropdowns, the text for everything else.
    const box = el.closest('[class*=control], [class*=container]');
    const picked = box && box.querySelector('[class*=singleValue], [class*=single-value]');
    const shown = kind === 'yesno' ? (pressed ? pressed.innerText : '')
      : kind === 'select' ? (el.value ? el.selectedOptions[0].text : '')
      : kind === 'combobox' ? (picked ? picked.innerText : el.value)
      : el.value;
    out.push({key, kind, label: label.slice(0, 300), required, name: el.name || '', id: el.id || '',
              empty: kind === 'yesno' ? !pressed : !el.value,
              value: (shown || '').trim().slice(0, 4000)});
  }
  return out;
}
"""

SUCCESS = re.compile(
    r"thank(s| you) for (applying|your (application|interest|submission))"
    r"|application (has been |was )?(submitted|received|sent)"
    r"|we('ve| have) received your application"
    r"|your application (is|has been) (in|submitted|received)",
    re.I,
)
# The site refused the submission as spam (Ashby: "We couldn't submit your application ...
# flagged as possible spam").
FLAGGED = re.compile(r"flagged as (possible )?spam|couldn.t submit your application", re.I)
TEXT_KINDS = {"text", "email", "tel", "url", "number", "textarea", "search"}


@dataclass
class Field:
    key: str
    kind: str
    label: str
    required: bool
    name: str
    id: str
    empty: bool
    value: str = ""

    @property
    def is_resume(self) -> bool:
        hint = f"{self.name} {self.id} {self.label}".lower()
        return self.kind == "file" and ("resume" in hint or "cv" in hint.split())


def read_fields(page: Page) -> list[Field]:
    seen, fields = set(), []
    for raw in page.evaluate(FIELDS_JS):
        if raw["key"] in seen:
            continue
        seen.add(raw["key"])
        fields.append(Field(**raw))
    return fields


def fill(page: Page, field: Field, value: str) -> bool:
    """Put a value into one field. Returns False when the field would not take it."""
    loc = page.locator(field.key).first
    try:
        if field.kind in TEXT_KINDS:
            loc.fill(value)
        elif field.kind == "file":  # sent as bytes, so it also works for the Windows Chrome
            pdf = Path(value)
            loc.set_input_files(
                {"name": pdf.name, "mimeType": "application/pdf", "buffer": pdf.read_bytes()}
            )
        elif field.kind == "yesno":  # click the button that matches the answer
            buttons = loc.locator("xpath=..").locator("button")
            texts = [t.strip() for t in buttons.all_inner_texts()]
            pick = _best_option(texts, value)
            if pick is None:
                return False
            buttons.nth(texts.index(pick)).click()
        elif field.kind == "checkbox":  # e.g. "I acknowledge the privacy notice"
            if value.lower() == "yes":
                loc.check()
        elif field.kind == "select":
            options = loc.locator("option").all_inner_texts()
            match = _best_option(options, value)
            if match is None:
                return False
            loc.select_option(label=match)
        elif field.kind == "combobox":
            options = page.get_by_role("option")
            loc.click()
            try:
                options.first.wait_for(timeout=1500)
            except Exception:
                pass
            pick = _best_option(options.all_inner_texts(), value)
            if pick is None:
                # Long lists (cities, schools) only show matches while keys are being typed.
                loc.press_sequentially(value.split(",")[0], delay=80)
                options.first.wait_for(timeout=6000)
                pick = _best_option(options.all_inner_texts(), value)
            if pick is None:
                page.keyboard.press("Escape")
                return False
            options.filter(has_text=re.compile(rf"^\s*{re.escape(pick)}\s*$")).first.click()
        else:
            return False
    except Exception:
        return False
    return True


# Ways forms phrase a plain answer as a longer option ("I have never been employed by ...").
_SYNONYMS = {
    "no": ("never", "not "),
    "prefer not to say": ("decline", "not wish", "don't wish", "do not wish", "prefer not"),
}


def _best_option(options: list[str], value: str) -> str | None:
    clean = [o.strip() for o in options if o.strip()]
    want = value.lower()
    loose = len(want) > 3  # "No" must not match inside "I do not know"
    for test in (
        lambda o: o == want,
        lambda o: o in ("yes", "no") and want.startswith((o + " ", o + ",")),  # "Yes, open to.."
        lambda o: o.startswith(want + " ") or o.startswith(want + ",") or o.startswith(want + "-"),
        lambda o: loose and want in o,
        lambda o: loose and o.startswith(want.split(",")[0] + ","),  # "Pune, India" -> "Pune, MH.."
        lambda o: loose and o.startswith(want.split(",")[0]),
        lambda o: any(s in o for s in _SYNONYMS.get(want, ())),
    ):
        for o in clean:
            if test(o.lower()):
                return o
    return None


def unfilled_required(page: Page, filled: set[str]) -> list[str]:
    """Labels of required fields still empty after filling. Dropdowns built as comboboxes clear
    their text box once an option is picked, so those count as filled when we filled them."""
    return [
        f.label or f.key
        for f in read_fields(page)
        if f.required
        and f.kind not in ("checkbox", "radio")
        and not (f.kind == "combobox" and f.key in filled)
        and f.empty
    ]


def _body(page: Page) -> str:
    try:
        return page.inner_text("body", timeout=2000)
    except Exception:
        return ""


def submitted(page: Page) -> bool:
    body = _body(page)
    return bool(SUCCESS.search(body)) and not FLAGGED.search(body)


def flagged(page: Page) -> bool:
    return bool(FLAGGED.search(_body(page)))


# The box a site shows after Submit for the code it emailed ("security code", "verification code").
CODE_JS = r"""
() => [...document.querySelectorAll('input')].filter(el => {
  if (el.type === 'hidden' || el.disabled || el.offsetParent === null) return false;
  const label = el.labels && el.labels[0] ? el.labels[0].innerText : '';
  const hint = [el.id, el.name, el.getAttribute('aria-label'), el.placeholder,
                el.autocomplete, label].join(' ');
  return /security|verification|one[- ]?time|\botp\b/i.test(hint);
}).map(el => ({key: el.id ? '#' + CSS.escape(el.id) : `[name="${el.name}"]`,
               one: el.maxLength === 1, html: el.outerHTML.slice(0, 300)}))
"""


def code_boxes(page: Page) -> list[dict]:
    """The inputs asking for an emailed code, if the page shows them."""
    try:
        return [b for b in page.evaluate(CODE_JS) if b["key"] not in ("#", '[name=""]')]
    except Exception:
        return []


def enter_code(page: Page, code: str) -> bool:
    """Type the code (one box, or one character per box) and press Submit again."""
    boxes = code_boxes(page)
    if not boxes:
        return False
    try:
        if len(boxes) > 1 and all(b["one"] for b in boxes):
            for box, char in zip(boxes, code, strict=False):
                page.locator(box["key"]).first.fill(char)
        else:
            page.locator(boxes[0]["key"]).first.fill(code)
        submit_button(page).click()
    except Exception:
        return False
    return True


def submit_button(page: Page):
    return page.get_by_role("button", name=re.compile(r"submit", re.I)).last
