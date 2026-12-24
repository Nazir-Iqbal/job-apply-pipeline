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


LOCATION = """
<div class="_fieldEntry_1" data-field-path="_systemfield_location">
  <label class="_required_f7cvd_91" for="_systemfield_location">Location</label>
  <div class="_inputContainer_"><input role="combobox" placeholder="Start typing..."></div>
  <div id="list"></div>
</div>
<script>
  const box = document.querySelector("input"), list = document.getElementById("list");
  box.oninput = () => setTimeout(() => {
    const all = ["Punerot, Vosges, France", "Pune, Maharashtra, India"];
    list.innerHTML = box.value === "Pune" ? all.map(o => `<div role="option">${o}</div>`).join("")
      : `<div role="option">Puno, Puno, Peru</div>`;
    for (const o of list.children) {
      o.onclick = () => { box.value = o.innerText; list.innerHTML = ""; };
    }
  }, 300);
</script>
"""


def test_location_box_without_id_or_name():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(LOCATION)
        (field,) = forms.read_fields(page)
        assert (field.kind, field.label, field.required) == ("combobox", "Location", True)
        assert forms.unfilled_required(page, set()) == ["Location"]
        assert forms.fill(page, field, "Pune, India")
        (field,) = forms.read_fields(page)
        assert field.value == "Pune, Maharashtra, India"
        browser.close()


LEVER = """
<li class="application-question"><label><div class="application-label">Full name<span>✱</span></div>
  <div class="application-field"><input type="text" name="name" required></div></label></li>
<li class="application-question"><div class="application-label">Notice period</div>
  <div class="application-field"><input type="number" name="cards[1][field0]"></div></li>
"""


def test_lever_titles_and_number_boxes():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(LEVER)
        name, notice = forms.read_fields(page)
        assert (name.label, notice.label) == ("Full name*", "Notice period")
        assert forms.fill(page, notice, "30 days")
        assert forms.read_fields(page)[1].value == "30"
        browser.close()
