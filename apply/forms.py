"""Read and fill application forms in a Playwright page. Platform-neutral: fields are found by
their visible labels, so Greenhouse, Ashby and Lever forms go through the same code."""

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from playwright.sync_api import Page

log = logging.getLogger(__name__)

# Collects every fillable field with the text a person would read as its label.
FIELDS_JS = r"""
() => {
  const labelEl = (el) => {
    const lever = el.closest('.application-question');  // Lever: the title sits beside the field
    if (lever && lever.querySelector('.application-label')) {
      return lever.querySelector('.application-label');
    }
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
  const clean = (t) => (t || '').replace(/✱/g, '*').replace(/\s+/g, ' ').trim();
  const keyOf = (el) => {
    if (el.id) return `#${CSS.escape(el.id)}`;
    if (el.name) return `[name="${el.name}"]`;
    // Ashby's Location box has neither, only a marker on the element around it.
    const entry = el.closest('[data-field-path]');
    return entry ? `[data-field-path="${entry.dataset.fieldPath}"] ${el.tagName.toLowerCase()}`
      : null;
  };
  const optionLabel = (el) => {
    const l = (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`))
      || el.closest('label');
    return clean(l ? l.innerText : (el.getAttribute('aria-label') || el.value));
  };
  // The question above a set of radio buttons or checkboxes: a title that is not an option.
  const groupTitle = (inputs) => {
    const ids = new Set(inputs.map(i => i.id).filter(Boolean));
    let box = inputs[0].parentElement;
    for (let depth = 0; box && depth < 7; depth++, box = box.parentElement) {
      if (box.tagName === 'FORM' || box.tagName === 'BODY') break;
      const title = [...box.querySelectorAll('legend, label, .application-label')]
        .find(t => !ids.has(t.htmlFor) && !t.querySelector('input') && clean(t.innerText));
      if (title) return {title, box};
    }
    return null;
  };
  const out = [];
  const grouped = new Set();
  for (const el of document.querySelectorAll('input, textarea, select')) {
    if (grouped.has(el)) continue;
    // Ashby's Yes/No questions: two buttons with aria-pressed and a hidden checkbox.
    const group = el.type === 'checkbox' && el.closest('[role=group]');
    const pressed = group && group.querySelector('button[aria-pressed="true"]');
    const yesno = group && group.querySelector('button[aria-pressed]');
    if (!yesno && (el.type === 'radio' || el.type === 'checkbox')) {
      const set = el.closest('fieldset');
      const inputs = el.type === 'radio'
        ? [...document.querySelectorAll('input[type=radio]')].filter(i => i.name === el.name)
        : (set ? [...set.querySelectorAll('input[type=checkbox]')] : [el]);
      const found = keyOf(el) && (el.type === 'radio' || set) && groupTitle(inputs);
      if (found) {
        inputs.forEach(i => grouped.add(i));
        const {title, box} = found;
        const label = clean(title.innerText);
        out.push({
          key: keyOf(el), kind: el.type === 'radio' ? 'radio' : 'checkboxes',
          label: label.slice(0, 300), name: el.name || '', id: el.id || '',
          required: inputs.some(i => i.required) || /\*\s*$/.test(label)
            || /required/i.test(title.className) || box.getAttribute('aria-required') === 'true',
          options: inputs.map(i => ({label: optionLabel(i), id: i.id, key: keyOf(i)})),
          empty: !inputs.some(i => i.checked),
          value: inputs.filter(i => i.checked).map(optionLabel).join(' | '),
        });
        continue;
      }
    }
    const kind = yesno ? 'yesno'
      : el.tagName === 'SELECT' ? 'select'
      : el.getAttribute('role') === 'combobox' ? 'combobox'
      : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text');
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(kind)) continue;
    const key = keyOf(el);
    if (!key || /recaptcha|hcaptcha|iti-\d|search-input/i.test(key)) continue;
    const lab = labelEl(el);
    const label = clean(labelFor(el, lab));
    // Required: the attribute, a trailing *, or (Ashby) a "required" class on the label.
    const required = el.required || el.getAttribute('aria-required') === 'true'
      || /\*\s*$/.test(label) || !!(lab && /required/i.test(lab.className));
    // What a person sees. In a react-select the text box only holds the search text ("indi"),
    // so the chosen option is read from beside it.
    const control = kind === 'combobox' && el.closest('[class*=control]');
    const picked = control && [...control.querySelectorAll(
      '[class*=singleValue], [class*=single-value], [class*=multi-value__label]')];
    const shown = kind === 'yesno' ? (pressed ? pressed.innerText : '')
      : kind === 'select' ? (el.value ? el.selectedOptions[0].text : '')
      : kind === 'checkbox' || kind === 'radio' ? (el.checked ? 'Yes' : '')
      : control ? picked.map(x => x.innerText).join(' | ')
      : el.value;
    out.push({key, kind, label: label.slice(0, 300), required, name: el.name || '', id: el.id || '',
              options: [], empty: !clean(shown), value: (shown || '').trim().slice(0, 4000)});
  }
  return out;
}
"""

SUCCESS = (
    r"thank(s| you) for (applying|your (application|interest|submission))"
    r"|application (has been |was )?(successfully )?(submitted|received|sent)"
    r"|we('ve| have) received your application"
    r"|your application (is|has been) (in|submitted|received)"
)
# The site refused the submission as spam (Ashby: "We couldn't submit your application ...
# flagged as possible spam").
FLAGGED = re.compile(r"flagged as (possible )?spam|couldn.t submit your application", re.I)
# The confirmation page. A form can say "thanks for your interest" too, so while its resume box is
# still there nothing was sent; Ashby keeps the page and marks its confirmation.
SENT_JS = (
    "() => { if (document.querySelector('.ashby-application-form-success-container')) return true;"
    "  if (/\\/(confirmation|thanks)\\b/.test(location.pathname)) return true;"  # Greenhouse, Lever
    "  if (!document.body || document.querySelector('input[type=file]')) return false;"
    "  const text = document.body.innerText;"
    f"  return new RegExp({json.dumps(SUCCESS)}, 'i').test(text)"
    f"    && !new RegExp({json.dumps(FLAGGED.pattern)}, 'i').test(text); }}"
)
# Report the confirmation as soon as it shows, also on a page the form leads to, so it counts even
# if the tab is closed right after or the helper is busy with another form.
WATCH_SENT_JS = (
    "(() => { if (window !== window.top) return; const sent = "
    + SENT_JS
    + """;
  let timer;
  const look = () => { clearTimeout(timer); timer = setTimeout(() => {
    if (sent()) window.pipelineSent(); }, 100); };
  new MutationObserver(look).observe(document, {childList: true, subtree: true});
  document.addEventListener('DOMContentLoaded', look);
  look();
})()"""
)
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
    options: list = field(default_factory=list)  # radio, checkboxes: [{label, id, key}]

    @property
    def is_resume(self) -> bool:
        hint = f"{self.name} {self.id} {self.label}".lower()
        return self.kind == "file" and ("resume" in hint or "cv" in hint.split())


# Reports every change to the form as it happens, so nothing typed or clicked is missed while the
# helper is busy with another tab, or when Submit replaces the form right after.
WATCH_JS = (
    "() => { const read = "
    + FIELDS_JS.strip()
    + """;
  const send = () => { try { window.pipelineNote(read()); } catch (e) {} };
  let timer;
  document.addEventListener('input', () => {
    clearTimeout(timer); timer = setTimeout(send, 200);
  }, true);
  for (const event of ['change', 'click']) {
    document.addEventListener(event, () => { send(); setTimeout(send, 150); }, true);
  }
}"""
)


def watch(page: Page, on_change, on_sent):
    """Call on_change(fields) with the form's current values whenever they change, and on_sent()
    when the confirmation shows."""
    page.expose_binding("pipelineNote", lambda _, raw: on_change([Field(**r) for r in raw]))
    page.evaluate(WATCH_JS)
    page.expose_binding("pipelineSent", lambda _: on_sent())
    page.add_init_script(WATCH_SENT_JS)
    page.evaluate(WATCH_SENT_JS)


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
            if field.kind == "number" and (m := re.search(r"\d+(\.\d+)?", value)):
                value = m.group()  # "30 days" -> "30"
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
        elif field.kind in ("radio", "checkboxes"):
            labels = [o["label"] for o in field.options]
            if len(labels) == 1 and value.lower() == "yes":  # a lone "I acknowledge"
                picks = labels
            elif field.kind == "radio" or value.lower() == "prefer not to say":
                picks = [_best_option(labels, value)]
            else:  # several can apply: only options that match word for word
                picks = [v if v in labels else None for v in value.split(" | ")]
            if None in picks:
                return False
            for pick in picks:
                _tick(page, field.options[labels.index(pick)])
        elif field.kind == "checkbox":  # e.g. "I acknowledge the privacy notice"
            if value.lower() != "yes":
                return False
            _tick(page, {"label": field.label, "id": field.id, "key": field.key})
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
                for _ in range(8):  # suggestions for the first letters can show before the rest
                    page.wait_for_timeout(500)
                    pick = _best_option(options.all_inner_texts(), value)
                    if pick is not None:
                        break
            if pick is None:
                page.keyboard.press("Escape")
                return False
            options.filter(has_text=re.compile(rf"^\s*{re.escape(pick)}\s*$")).first.click()
        else:
            return False
    except Exception as exc:
        log.warning("could not fill %r: %s", field.label[:80], str(exc)[:200])
        return False
    return True


def _tick(page: Page, option: dict):
    """Select a radio button or checkbox, and make sure it stays selected."""
    box = page.locator(option["key"]).first
    label = page.locator(f'label[for="{option["id"]}"]').first
    for attempt in (
        lambda: box.check(force=True, timeout=1500),
        # Hidden behind a styled label: click its corner, away from any link in it.
        lambda: label.click(position={"x": 3, "y": 3}, timeout=1500),
        lambda: box.evaluate("el => el.click()"),
    ):
        if box.is_checked():
            return
        try:
            attempt()
        except Exception as exc:
            log.info("ticking %r: %s", option["label"][:60], str(exc)[:150])
        page.wait_for_timeout(150)
    if not box.is_checked():  # the site undid it: leave it for Nazir
        raise ValueError("the box did not stay ticked")


# Ways forms phrase a plain answer as a longer option ("I have never been employed by ...").
_SYNONYMS = {
    "no": ("never", "not "),
    "company careers page": ("careers", "company website", "job board"),
    "prefer not to say": ("decline", "not wish", "don't wish", "do not wish", "prefer not"),
}


_LIVES_THERE = re.compile(
    r"\bI (am|currently|live|reside)\b(?! not).*\b(based|located|live|reside)", re.I
)


def _best_option(options: list[str], value: str) -> str | None:
    clean = [o.strip() for o in options if o.strip()]
    want = value.lower()
    if want == "yes":  # willing to work there is not the same as living there
        clean = [o for o in clean if not _LIVES_THERE.search(o)]
    if want == "company careers page":  # not "College Careers Page / Event"
        clean = [o for o in clean if not re.search(r"college|university|campus", o, re.I)]
    if want.isdigit() and any(re.search(r"\d\s*\+?\s*(years|yrs)", o, re.I) for o in clean):
        return _years_option(clean, int(want))
    loose = len(want) > 3  # "No" must not match inside "I do not know"
    for test in (
        lambda o: o == want or (want, o) == ("male", "man"),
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


def _years_option(options: list[str], years: int) -> str | None:
    """The choice that holds this many years: "2 Years", "1-3 Years", or the highest "N+ Years"."""
    best, best_from = None, -1
    for o in options:
        m = re.search(r"(\d+)(?:\s*(?:-|–|to)\s*(\d+)|\s*(\+))?", o)
        if not m or re.search(r"less|under|below|fewer", o, re.I):
            continue
        low = int(m.group(1))
        high = int(m.group(2)) if m.group(2) else (99 if m.group(3) else low)
        if low == years and high in (low, 99):
            return o
        if low <= years <= high and best_from < 0 or (m.group(3) and best_from < low <= years):
            best, best_from = o, low
    return best


def unfilled_required(page: Page, filled: set[str]) -> list[str]:
    """Labels of required fields still empty after filling. Dropdowns built as comboboxes clear
    their text box once an option is picked, so those count as filled when we filled them."""
    return [
        f.label or f.key
        for f in read_fields(page)
        if f.required and not (f.kind == "combobox" and f.key in filled) and f.empty
    ]


def _body(page: Page) -> str:
    try:
        return page.inner_text("body", timeout=2000)
    except Exception:
        return ""


def submitted(page: Page) -> bool:
    try:
        return page.evaluate(SENT_JS)
    except Exception:  # the page is loading or closed
        return False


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
