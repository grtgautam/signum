/* Registration wizard: one step at a time, business-type templates,
 * full review summary. Progressive enhancement only: without this script
 * every step is visible in one form and the server validates the same
 * fields. A server error reopens the step the error belongs to
 * (data-initial-step) with typed answers kept; changing the business
 * type after editing kiosk fields asks before overwriting those edits.
 * Every type-specific text, option, placeholder and preset comes from
 * the chosen business-type template only. The email is checked on step 1
 * by a small POST endpoint before the organisation steps open. */
(function () {
  "use strict";
  var form = document.getElementById("register-wizard");
  if (!form) return;

  // Default kiosk values for each business type; only names and text, no server rule.
  var TEMPLATES = {
    parking: { kiosk: "Parking kiosk 1", location: "Parking, Kaunas",
      context: "parking_plate", label: "Vehicle plate", max: "20.00",
      options: [["parking_plate", "Vehicle plate"]],
      note: "Minutes is optional. Use it for timed parking prices (30, 60, 120 minutes).",
      presets: [["Parking 30 minutes", "2.50", "30"], ["Parking 1 hour", "5.00", "60"],
                ["Parking 2 hours", "7.00", "120"]] },
    cafe: { kiosk: "Cafe kiosk 1", location: "Cafe, Kaunas",
      context: "order_number", label: "Order number", max: "20.00",
      options: [["order_number", "Order number"]],
      note: "Minutes is optional. Leave it empty for cafe prices.",
      presets: [["Espresso", "2.50", ""], ["Coffee and cake", "4.50", ""],
                ["Lunch menu", "8.90", ""]] },
    library: { kiosk: "Library kiosk 1", location: "Library, Vilnius",
      context: "custom", label: "Print job code", max: "20.00",
      options: [["custom", "Job code"]],
      note: "Minutes is optional. Leave it empty for printing jobs.",
      presets: [["Printing", "3.00", ""], ["Printing and binding", "6.00", ""], ["", "", ""]] },
    shop: { kiosk: "Shop kiosk 1", location: "Shop, Klaipeda",
      context: "none", label: "", max: "",
      options: [["none", "Nothing extra"], ["custom", "Reference"]],
      note: "Minutes is optional. Leave it empty unless the price is for a set time.",
      presets: [["Item", "5.00", ""], ["", "", ""], ["", "", ""]] },
    other: { kiosk: "Kiosk 1", location: "Main location",
      context: "none", label: "", max: "",
      options: [["none", "Nothing extra"], ["custom", "Reference"]],
      note: "Minutes is optional. Leave it empty unless the price is for a set time.",
      presets: [["", "", ""], ["", "", ""], ["", "", ""]] }
  };
  // Human labels for the context type list in the review step.
  var CONTEXT_LABELS = {
    none: "Nothing extra", parking_plate: "Vehicle plate",
    order_number: "Order number", table: "Table number",
    custom: "Custom reference"
  };
  var TEMPLATE_FIELDS = ["kiosk_name", "context_type", "context_label", "max_amount"];
  var STEP_NAMES = ["Account", "Organisation", "First location", "First kiosk", "Review"];

  var steps = Array.prototype.slice.call(form.querySelectorAll(".wizard-step"));
  var progress = document.getElementById("wizard-progress");
  var back = document.getElementById("wizard-back");
  var next = document.getElementById("wizard-next");
  var current = 0;
  var kioskEdited = false;
  var lastBusinessType = null;
  form.classList.add("wizard-on");

  // Find a form field by its name attribute.
  function field(name) { return form.elements[name]; }

  // Mirror the server password rule so a weak password is caught before POST.
  var passwordInput = field("password");
  function passwordProblem(value) {
    if (!value) return "";
    if (value.length < 12) return "Use at least 12 characters.";
    var hasLower = /[a-z]/.test(value);
    var hasUpper = /[A-Z]/.test(value);
    var hasNumber = /[0-9]/.test(value);
    var hasSymbol = /[^A-Za-z0-9\s]/.test(value);
    if (!(hasLower && hasUpper && hasNumber && hasSymbol)) {
      return "Use at least 12 characters, with an uppercase letter, a lowercase letter, a number and a symbol.";
    }
    return "";
  }
  // Set or clear the inline password message as the user types.
  function validatePassword() {
    if (!passwordInput) return;
    passwordInput.setCustomValidity(passwordProblem(passwordInput.value || ""));
  }
  if (passwordInput) passwordInput.addEventListener("input", validatePassword);

  // Fill the kiosk fields and preset rows from the chosen business type.
  function applyTemplate() {
    var template = TEMPLATES[field("business_type").value] || TEMPLATES.other;
    if (!field("kiosk_name").value) field("kiosk_name").value = template.kiosk;
    field("kiosk_name").placeholder = template.kiosk;
    /* Only the customer-entry options that belong to this business type
     * are shown; parking wording never appears for cafe, library or shop. */
    var select = field("context_type");
    select.textContent = "";
    template.options.forEach(function (option) {
      var item = document.createElement("option");
      item.value = option[0];
      item.textContent = option[1];
      select.appendChild(item);
    });
    select.value = template.context;
    field("context_label").value = template.label;
    field("max_amount").value = template.max;
    field("location_name").placeholder = template.location;
    var note = form.querySelector("[data-preset-note]");
    if (note) note.textContent = template.note;
    var labels = form.querySelectorAll(".preset-label");
    var amounts = form.querySelectorAll(".preset-amount");
    var durations = form.querySelectorAll(".preset-duration");
    template.presets.forEach(function (preset, index) {
      if (labels[index]) labels[index].value = preset[0];
      if (amounts[index]) amounts[index].value = preset[1];
      if (durations[index]) durations[index].value = preset[2] || "";
    });
    lastBusinessType = field("business_type").value;
    validateKioskLabels();
  }

  // Mirror the server rules for the context and preset labels, so a
  // boundary mistake shows at the field before the form is posted.
  function validateContextLabel() {
    var input = field("context_label");
    var kindField = field("context_type");
    if (!input || !kindField) return;
    var template = TEMPLATES[field("business_type").value] || TEMPLATES.other;
    var value = input.value.trim();
    var problem = "";
    if (kindField.value === "custom" && !value && !template.label) {
      problem = "Enter a label for what the customer enters, for example Locker number.";
    } else if (value.length > 40) {
      problem = "The context label must be at most 40 characters.";
    }
    input.setCustomValidity(problem);
  }
  function validatePresetLabels() {
    var labels = form.querySelectorAll(".preset-label");
    var amounts = form.querySelectorAll(".preset-amount");
    var durations = form.querySelectorAll(".preset-duration");
    Array.prototype.forEach.call(labels, function (label, index) {
      var amount = amounts[index] ? amounts[index].value.trim() : "";
      var duration = durations[index] ? durations[index].value.trim() : "";
      var name = label.value.trim();
      var problem = "";
      if (!name && (amount || duration)) {
        problem = "Preset " + (index + 1) + " needs a label.";
      } else if (name && !amount) {
        problem = "Preset " + (index + 1) + " needs an amount.";
      }
      label.setCustomValidity(problem);
    });
  }
  function validateKioskLabels() {
    validateContextLabel();
    validatePresetLabels();
  }

  // Build the step-5 review list from the current form values.
  function review() {
    var box = document.getElementById("wizard-review");
    if (!box) return;
    var createKiosk = document.getElementById("create-kiosk").checked;
    var typeSelect = field("business_type");
    var typeLabel = typeSelect.options[typeSelect.selectedIndex]
      ? typeSelect.options[typeSelect.selectedIndex].text : typeSelect.value;
    var logo = field("logo");
    var presets = [];
    var labels = form.querySelectorAll(".preset-label");
    var amounts = form.querySelectorAll(".preset-amount");
    var durations = form.querySelectorAll(".preset-duration");
    Array.prototype.forEach.call(labels, function (input, index) {
      var amount = amounts[index] ? amounts[index].value.trim() : "";
      var duration = durations[index] ? durations[index].value.trim() : "";
      if (input.value.trim() || amount || duration) {
        presets.push(input.value.trim() + " €" + (amount || "—") +
          (duration ? " · valid " + duration + " min" : ""));
      }
    });
    var contextType = field("context_type").value;
    var rows = [
      ["Account email", field("email").value || "—"],
      ["Password", field("password").value
        ? "Typed (at least 12 characters, with uppercase, lowercase, number and symbol)"
        : "Not typed yet — go back to step 1 and type it"],
      ["Organisation", (field("org_name").value || "—") + " (" + typeLabel + ")"],
      ["Logo", logo && logo.files && logo.files.length
        ? logo.files[0].name : "None — add one later in Organisation settings"],
      ["First location", (field("location_name").value || "—") +
        (field("location_address").value
          ? ", " + field("location_address").value : " (no address)")],
      ["First kiosk", createKiosk
        ? (field("kiosk_name").value || "Named from the template")
        : "Skipped — add one later in the dashboard"]
    ];
    if (createKiosk) {
      rows.push(["Customer enters first",
        CONTEXT_LABELS[contextType] +
        (contextType !== "none" && field("context_label").value
          ? " (“" + field("context_label").value + "”)" : "")]);
      rows.push(["Price buttons",
        presets.length ? presets.join("; ") : "None — the customer types an amount"]);
      rows.push(["Maximum amount",
        field("max_amount").value ? "€" + field("max_amount").value : "No extra limit"]);
    }
    rows.push(["Plan", "Free plan label (pricing is a proposal only, no billing connected)."]);
    rows.push(["Next",
      (createKiosk ? "Save the kiosk secret (shown once), then " : "") +
      "mandatory two-factor setup and recovery codes."]);

    box.textContent = "";
    var list = document.createElement("dl");
    list.className = "wizard-review-list";
    rows.forEach(function (row) {
      var wrap = document.createElement("div");
      var term = document.createElement("dt");
      term.textContent = row[0];
      var detail = document.createElement("dd");
      detail.textContent = row[1];
      wrap.appendChild(term);
      wrap.appendChild(detail);
      list.appendChild(wrap);
    });
    box.appendChild(list);
  }

  // Show one wizard step, update the progress bar and move focus.
  function show(index, focus) {
    current = Math.max(0, Math.min(index, steps.length - 1));
    steps.forEach(function (step, i) { step.hidden = i !== current; });
    progress.textContent = "";
    var label = document.createElement("span");
    label.className = "wizard-progress-label";
    label.textContent = "Step " + (current + 1) + " of " + steps.length + " · " + (STEP_NAMES[current] || "");
    var bar = document.createElement("span");
    bar.className = "wizard-bar";
    bar.setAttribute("aria-hidden", "true");
    for (var s = 0; s < steps.length; s++) {
      var seg = document.createElement("span");
      if (s <= current) seg.className = "is-done";
      bar.appendChild(seg);
    }
    progress.appendChild(label);
    progress.appendChild(bar);
    back.hidden = current === 0;
    next.hidden = current === steps.length - 1;
    if (current === steps.length - 1) review();
    if (focus !== false) {
      var first = steps[current].querySelector("input, select, button");
      if (first) first.focus();
    }
  }

  // Check the browser validity rules of all fields on one step.
  function stepValid(index) {
    if (index === 0) validatePassword();
    if (index === 3) validateKioskLabels();
    var inputs = steps[index].querySelectorAll("input, select");
    for (var i = 0; i < inputs.length; i++) {
      if (!inputs[i].checkValidity()) {
        show(index);
        inputs[i].reportValidity();
        return false;
      }
    }
    return true;
  }

  /* ------------------------------------------- email check on step 1 */
  var emailInput = field("email");
  var emailError = form.querySelector("[data-email-error]");
  var emailChecked = "";
  var emailBusy = false;

  // Show or clear the step-1 email error line.
  function showEmailError(message) {
    if (!emailError) return;
    emailError.textContent = message || "";
    emailError.hidden = !message;
    if (emailInput) emailInput.setAttribute("aria-invalid", message ? "true" : "false");
  }

  // Ask the server whether the email can be registered; a network error lets the form go on.
  function checkEmail() {
    var value = emailInput ? emailInput.value.trim() : "";
    if (!value) { showEmailError(""); return Promise.resolve(true); }
    if (!emailInput.checkValidity()) {
      showEmailError("Enter a valid email address.");
      return Promise.resolve(false);
    }
    if (value.toLowerCase() === emailChecked) return Promise.resolve(true);
    if (emailBusy) return Promise.resolve(false);
    emailBusy = true;
    var csrfInput = form.querySelector('input[name="csrf"]');
    return fetch("/register/check-email", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: value, csrf: csrfInput ? csrfInput.value : "" })
    }).then(function (response) { return response.json(); })
      .then(function (data) {
        emailBusy = false;
        if (data && data.ok === false) {
          showEmailError(data.error || "This email is already registered. Sign in instead.");
          emailChecked = "";
          return false;
        }
        showEmailError("");
        emailChecked = value.toLowerCase();
        return true;
      })
      .catch(function () {
        /* Network trouble must not trap the form; the final submit still checks. */
        emailBusy = false;
        return true;
      });
  }

  if (emailInput) {
    emailInput.addEventListener("blur", function () {
      if (emailInput.value.trim()) checkEmail();
    });
    emailInput.addEventListener("input", function () {
      emailChecked = "";
      showEmailError("");
    });
  }

  back.addEventListener("click", function () { show(current - 1); });
  next.addEventListener("click", function () {
    if (!stepValid(current)) return;
    if (current === 0) {
      checkEmail().then(function (ok) {
        if (ok) show(current + 1);
      });
      return;
    }
    show(current + 1);
  });
  /* A missing password on a hidden first step must open that step,
   * not fail silently behind the review step. */
  form.addEventListener("submit", function (event) {
    for (var i = 0; i < steps.length; i++) {
      if (!stepValid(i)) { event.preventDefault(); return; }
    }
  });

  TEMPLATE_FIELDS.forEach(function (name) {
    var input = field(name);
    if (!input) return;
    input.addEventListener("input", function () {
      kioskEdited = true;
      validateKioskLabels();
    });
    input.addEventListener("change", function () {
      kioskEdited = true;
      validateKioskLabels();
    });
  });
  Array.prototype.forEach.call(
    form.querySelectorAll(".preset-label, .preset-amount, .preset-duration"),
    function (input) {
      input.addEventListener("input", function () {
        kioskEdited = true;
        validateKioskLabels();
      });
    }
  );

  field("business_type").addEventListener("change", function () {
    if (kioskEdited && !window.confirm(
      "Change the business type? The new template replaces the kiosk " +
      "fields you edited: what the customer enters, its label, the price " +
      "buttons and the maximum amount. Choose Cancel to keep your edits " +
      "and the previous business type."
    )) {
      field("business_type").value = lastBusinessType;
      return;
    }
    kioskEdited = false;
    applyTemplate();
  });
  document.getElementById("create-kiosk").addEventListener("change", function (event) {
    document.getElementById("kiosk-fields").hidden = !event.target.checked;
  });

  /* Fresh page: pre-fill from the template. After a server error the
   * typed answers come back and must not be overwritten; reopen on the
   * step the error belongs to. */
  var hasError = form.getAttribute("data-has-error") === "1";
  var hasValues = ["email", "org_name", "location_name", "kiosk_name",
    "context_label", "max_amount"].some(function (name) {
      return field(name) && field(name).value;
    }) || Array.prototype.some.call(form.querySelectorAll(".preset-label"),
      function (input) { return input.value; });
  if (!hasError && !hasValues) {
    applyTemplate();
  } else {
    lastBusinessType = field("business_type").value;
    if (hasError) kioskEdited = true;
  }
  document.getElementById("kiosk-fields").hidden =
    !document.getElementById("create-kiosk").checked;
  /* A server error message clears as soon as the user changes an answer,
     so a fixed field never leaves a stale error on screen. */
  var errorBox = document.querySelector("[data-register-error-box]");
  if (errorBox) {
    form.addEventListener("input", function () { errorBox.hidden = true; });
    form.addEventListener("change", function () { errorBox.hidden = true; });
  }
  validatePassword();
  validateKioskLabels();
  var initial = parseInt(form.getAttribute("data-initial-step") || "1", 10);
  show(isNaN(initial) ? 0 : initial - 1, hasError);
})();
