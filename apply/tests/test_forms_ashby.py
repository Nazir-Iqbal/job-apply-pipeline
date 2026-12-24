"""Ashby's Yes/No questions (buttons with aria-pressed) and required questions (marked by a
class on the label, not a *), using a copy of Ashby's markup."""

from playwright.sync_api import sync_playwright

from apply import forms

ASHBY = """
<div class="_fieldEntry_1 ashby-application-form-field-entry">
  <label class="_heading_ _required_f7cvd_91 ashby-application-form-question-title" for="q-uuid">
    Are you willing to relocate to Poland for this role?</label>
  <div role="group" class="ashby-application-form-input-yesno">
    <button type="button" aria-pressed="false">Yes</button>
    <button type="button" aria-pressed="false">No</button>
    <input type="checkbox" tabindex="-1" name="q-uuid">
  </div>
</div>
<script>
  for (const b of document.querySelectorAll("button[aria-pressed]")) {
    b.onclick = () => {
      const all = b.parentElement.querySelectorAll("button");
      for (const o of all) o.setAttribute("aria-pressed", "false");
      b.setAttribute("aria-pressed", "true");
      b.parentElement.querySelector("input").checked = b.innerText === "Yes";
    };
  }
</script>
"""


def test_yes_no_question_is_read_filled_and_required():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(ASHBY)
        (field,) = forms.read_fields(page)
        assert field.kind == "yesno" and field.required and field.empty
        assert field.label == "Are you willing to relocate to Poland for this role?"
        assert forms.unfilled_required(page, set()) == [field.label]

        assert forms.fill(page, field, "Yes, open to relocation")
        (field,) = forms.read_fields(page)
        assert (field.value, field.empty) == ("Yes", False)  # what a person sees, so it is learned
        assert forms.unfilled_required(page, set()) == []
        browser.close()
