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
      note: "How long the payment covers is optional. Use it for timed parking prices (30, 60, 120 minutes).",
      presets: [["Parking 30 minutes", "2.50", "30"], ["Parking 1 hour", "5.00", "60"],
                ["Parking 2 hours", "7.00", "120"]] },
    cafe: { kiosk: "Cafe kiosk 1", location: "Cafe, Kaunas",
      context: "order_number", label: "Order number", max: "20.00",
      options: [["order_number", "Order number"]],
      note: "How long the payment covers is optional. Leave it empty for cafe prices.",
      presets: [["Espresso", "2.50", ""], ["Coffee and cake", "4.50", ""],
                ["Lunch menu", "8.90", ""]] },
    library: { kiosk: "Library kiosk 1", location: "Library, Vilnius",
      context: "custom", label: "Print job code", max: "20.00",
      options: [["custom", "Job code"]],
      note: "How long the payment covers is optional. Leave it empty for printing jobs.",
      presets: [["Printing", "3.00", ""], ["Printing and binding", "6.00", ""], ["", "", ""]] },
    shop: { kiosk: "Shop kiosk 1", location: "Shop, Klaipeda",
      context: "none", label: "", max: "",
      options: [["none", "Nothing extra"], ["custom", "Custom label"]],
      note: "How long the payment covers is optional. Leave it empty unless the price is for a set time.",
      presets: [["Item", "5.00", ""], ["", "", ""], ["", "", ""]] },
    other: { kiosk: "Kiosk 1", location: "Main location",
      context: "none", label: "", max: "",
      options: [["none", "Nothing extra"], ["custom", "Custom label"]],
      note: "How long the payment covers is optional. Leave it empty unless the price is for a set time.",
      presets: [["", "", ""], ["", "", ""], ["", "", ""]] }
  };
  // Human labels for the context type list in the review step.
  var CONTEXT_LABELS = {
    none: "Nothing extra", parking_plate: "Vehicle plate",
    order_number: "Order number", table: "Table number",
    custom: "Custom label"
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

  /* Show / Hide toggles for the password and its confirmation. The same
   * button pattern runs on the sign-in form in ui.js; the register page
   * does not load ui.js, so the helper lives here too. */
  Array.prototype.forEach.call(form.querySelectorAll("[data-toggle-password]"), function (btn) {
    var input = document.getElementById(btn.getAttribute("aria-controls"));
    if (!input) return;
    btn.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
      input.focus();
    });
  });

  // Mirror the server password rule so a weak password is caught before POST.
  var passwordInput = field("password");
  var confirmPasswordInput = field("confirm_password");
  var passwordError = form.querySelector("[data-password-strength-error]");
  var confirmPasswordError = form.querySelector("[data-password-confirm-error]");
  var emailConfirmInput = field("email_confirm");
  var emailConfirmError = form.querySelector("[data-email-confirm-error]");

  // Show or clear the inline password strength error.
  function showPasswordError(message) {
    if (!passwordError) return;
    passwordError.textContent = message || "";
    passwordError.hidden = !message;
  }

  function passwordProblem(value) {
    if (!value) return "";
    if (value.length < 12) return "Use at least 12 characters.";
    var hasLower = /\p{Ll}/u.test(value);
    var hasUpper = /\p{Lu}/u.test(value);
    var hasNumber = /\p{Nd}/u.test(value);
    var hasSymbol = /[^\p{L}\p{N}\s]/u.test(value);
    if (!(hasLower && hasUpper && hasNumber && hasSymbol)) {
      return "Use at least 12 characters, with an uppercase letter, a lowercase letter, a number and a symbol.";
    }
    return "";
  }
  // Set or clear the inline password message as the user types.
  function validatePassword() {
    if (!passwordInput) return;
    var problem = passwordProblem(passwordInput.value || "");
    passwordInput.setCustomValidity(problem);
    showPasswordError(problem);
  }

  // Show or clear the confirm-password error line.
  function showConfirmPasswordError(message) {
    if (!confirmPasswordError) return;
    confirmPasswordError.textContent = message || "";
    confirmPasswordError.hidden = !message;
    if (confirmPasswordInput) {
      confirmPasswordInput.setAttribute("aria-invalid", message ? "true" : "false");
    }
  }

  // Compare the two passwords; the message clears as soon as they match.
  function validateConfirmPassword() {
    if (!confirmPasswordInput) return true;
    var value = confirmPasswordInput.value || "";
    var original = passwordInput ? (passwordInput.value || "") : "";
    var problem = "";
    if (value && value !== original) problem = "The two passwords do not match.";
    confirmPasswordInput.setCustomValidity(problem);
    showConfirmPasswordError(problem);
    return !problem;
  }

  // Show or clear the confirm-email error line.
  function showEmailConfirmError(message) {
    if (!emailConfirmError) return;
    emailConfirmError.textContent = message || "";
    emailConfirmError.hidden = !message;
    if (emailConfirmInput) {
      emailConfirmInput.setAttribute("aria-invalid", message ? "true" : "false");
    }
  }

  // Compare the two emails; a fixed typo clears the error without reload.
  function validateEmailConfirm() {
    if (!emailConfirmInput) return true;
    var value = (emailConfirmInput.value || "").trim().toLowerCase();
    var original = (field("email") ? field("email").value || "" : "").trim().toLowerCase();
    var problem = "";
    if (value && original && value !== original) {
      problem = "The two email addresses do not match.";
    }
    emailConfirmInput.setCustomValidity(problem);
    showEmailConfirmError(problem);
    return !problem;
  }

  if (passwordInput) {
    passwordInput.addEventListener("input", function () {
      validatePassword();
      validateConfirmPassword();
    });
  }
  if (confirmPasswordInput) {
    confirmPasswordInput.addEventListener("input", validateConfirmPassword);
  }
  if (emailConfirmInput) {
    emailConfirmInput.addEventListener("input", validateEmailConfirm);
  }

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

  // Show or clear an inline error paragraph next to a named field.
  function showFieldError(name, message) {
    var node = form.querySelector('[data-error-for="' + name + '"]');
    if (!node) return;
    node.textContent = message || "";
    node.hidden = !message;
    var input = field(name);
    if (input) input.setAttribute("aria-invalid", message ? "true" : "false");
  }

  var MAX_AMOUNT_MINOR = 99999999;
  var MAX_PRESET_DURATION = 43200;

  // Parse an amount like the server: more than 0, max 2 decimals, sane maximum.
  function parseAmountMinor(raw) {
    var value = String(raw == null ? "" : raw).trim().replace(",", ".");
    if (!value) return null;
    if (!/^\d{1,6}(\.\d{1,2})?$/.test(value)) return NaN;
    var parts = value.split(".");
    var minor = parseInt(parts[0], 10) * 100 +
      parseInt(((parts[1] || "") + "00").slice(0, 2), 10);
    if (!(minor >= 1 && minor <= MAX_AMOUNT_MINOR)) return NaN;
    return minor;
  }
  function formatMinor(minor) { return (minor / 100).toFixed(2); }

  // Required names are trimmed and must not be empty or whitespace-only.
  function validateNameField(name, emptyMessage, shortMessage, showEmpty) {
    var input = field(name);
    if (!input) return "";
    var raw = input.value || "";
    var value = raw.trim();
    var problem = "";
    if (!value) {
      if (showEmpty || raw.length) problem = emptyMessage;
    } else if (shortMessage && value.length < 2) {
      problem = shortMessage;
    } else if (value.length > 120) {
      problem = "Use at most 120 characters.";
    }
    input.setCustomValidity(problem);
    showFieldError(name, problem);
    return problem;
  }
  function validateOrgName(showEmpty) {
    return validateNameField(
      "org_name", "Enter the organisation name.",
      "The organisation name must be at least 2 characters.", showEmpty
    );
  }
  function validateLocationName(showEmpty) {
    return validateNameField(
      "location_name", "Enter the first location.", "", showEmpty
    );
  }
  function createKioskChecked() {
    var box = document.getElementById("create-kiosk");
    return !box || box.checked;
  }
  function validateKioskName(showEmpty) {
    var input = field("kiosk_name");
    if (!input) return "";
    if (!createKioskChecked()) {
      input.setCustomValidity("");
      showFieldError("kiosk_name", "");
      return "";
    }
    return validateNameField("kiosk_name", "Enter the kiosk name.", "", showEmpty);
  }

  // Mirror the server rules for the context and preset labels, so a
  // boundary mistake shows at the field before the form is posted.
  function validateContextLabel() {
    var input = field("context_label");
    var kindField = field("context_type");
    if (!input || !kindField) return "";
    var template = TEMPLATES[field("business_type").value] || TEMPLATES.other;
    var value = input.value.trim();
    var problem = "";
    if (kindField.value === "custom" && !value && !template.label) {
      problem = "Enter a label for what the customer types, for example Locker number.";
    } else if (value.length > 40) {
      problem = "The context label must be at most 40 characters.";
    }
    input.setCustomValidity(problem);
    input.setAttribute("aria-invalid", problem ? "true" : "false");
    return problem;
  }
  function validateMaximumAmount() {
    var input = field("max_amount");
    if (!input) return { problem: "", minor: null };
    var raw = input.value.trim();
    var problem = "";
    var minor = null;
    if (raw) {
      minor = parseAmountMinor(raw);
      if (minor === null || isNaN(minor)) {
        minor = null;
        problem = "Maximum amount must be more than 0, with at most 2 decimals (for example €20.00).";
      }
    }
    input.setCustomValidity(problem);
    input.setAttribute("aria-invalid", problem ? "true" : "false");
    return { problem: problem, minor: minor };
  }
  function presetRows() {
    var labels = form.querySelectorAll(".preset-label");
    var amounts = form.querySelectorAll(".preset-amount");
    var durations = form.querySelectorAll(".preset-duration");
    return Array.prototype.map.call(labels, function (label, index) {
      return {
        label: label,
        amount: amounts[index] || null,
        duration: durations[index] || null,
        index: index,
      };
    });
  }
  function validatePresetLabels() {
    var rows = presetRows();
    var maxCheck = validateMaximumAmount();
    var maxMinor = maxCheck.minor;
    var seen = {};
    var firstProblem = "";
    rows.forEach(function (row) {
      var name = row.label.value.trim();
      var rawAmount = row.amount ? row.amount.value.trim() : "";
      var rawDuration = row.duration ? row.duration.value.trim() : "";
      var problem = "";
      if (!name && !rawAmount && !rawDuration) {
        problem = "";
      } else if (!name) {
        problem = "Enter text for price button " + (row.index + 1) + ".";
      } else if (!rawAmount) {
        problem = "Enter a price for price button " + (row.index + 1) + ".";
      } else {
        var minor = parseAmountMinor(rawAmount);
        if (minor === null || isNaN(minor)) {
          problem = "The price for price button " + (row.index + 1) +
            " must be more than 0, with at most 2 decimals (for example 3.50).";
        } else if (maxMinor !== null && minor > maxMinor) {
          problem = "The price for price button " + (row.index + 1) + " is above the maximum amount.";
        }
      }
      if (!problem && rawDuration) {
        if (!/^\d+$/.test(rawDuration) ||
            parseInt(rawDuration, 10) < 1 ||
            parseInt(rawDuration, 10) > MAX_PRESET_DURATION) {
          problem = "How long price button " + (row.index + 1) +
            " covers the payment must be whole minutes, 1 to " +
            MAX_PRESET_DURATION + ", or empty.";
        }
      }
      if (!problem && name) {
        var key = name.toLowerCase();
        if (Object.prototype.hasOwnProperty.call(seen, key)) {
          problem = "Price button " + (row.index + 1) + " has the same text as price button " +
            seen[key] + ". Use different text for each price button.";
        } else {
          seen[key] = row.index + 1;
        }
      }
      row.label.setCustomValidity(problem);
      row.label.setAttribute("aria-invalid", problem ? "true" : "false");
      if (row.amount) {
        var badAmount = rawAmount && isNaN(parseAmountMinor(rawAmount));
        row.amount.setAttribute("aria-invalid", badAmount ? "true" : "false");
      }
      if (!firstProblem && problem) firstProblem = problem;
    });
    if (!firstProblem && maxCheck.problem) firstProblem = maxCheck.problem;
    var kioskError = form.querySelector("[data-kiosk-error]");
    if (kioskError) {
      kioskError.textContent = firstProblem;
      kioskError.hidden = !firstProblem;
    }
    return firstProblem;
  }
  function validateKioskLabels(showEmpty) {
    var kioskError = form.querySelector("[data-kiosk-error]");
    if (!createKioskChecked()) {
      presetRows().forEach(function (row) { row.label.setCustomValidity(""); });
      ["kiosk_name", "context_label", "max_amount"].forEach(function (name) {
        var input = field(name);
        if (input) input.setCustomValidity("");
      });
      showFieldError("kiosk_name", "");
      if (kioskError) { kioskError.textContent = ""; kioskError.hidden = true; }
      return "";
    }
    var nameProblem = validateKioskName(showEmpty);
    var contextProblem = validateContextLabel();
    var presetProblem = validatePresetLabels();
    var first = nameProblem || contextProblem || presetProblem || "";
    if (kioskError) {
      // The kiosk name error is shown under its own field; keep this
      // shared line for the context and price-button errors only.
      var shown = contextProblem || presetProblem || "";
      kioskError.textContent = shown;
      kioskError.hidden = !shown;
    }
    return first;
  }

  // Build the step-5 review list from the current, trimmed form values.
  function review() {
    var box = document.getElementById("wizard-review");
    if (!box) return;
    var createKiosk = document.getElementById("create-kiosk").checked;
    var typeSelect = field("business_type");
    var typeLabel = typeSelect.options[typeSelect.selectedIndex]
      ? typeSelect.options[typeSelect.selectedIndex].text : typeSelect.value;
    var logo = field("logo");
    var orgName = field("org_name").value.trim();
    var locationName = field("location_name").value.trim();
    var locationAddress = field("location_address").value.trim();
    var kioskName = field("kiosk_name").value.trim();
    var problems = [];
    if (!orgName) problems.push("organisation name is missing");
    else if (orgName.length < 2) problems.push("organisation name is too short");
    if (!locationName) problems.push("first location is missing");
    if (createKiosk && !kioskName) problems.push("kiosk name is missing");

    var maxText = "No limit set — default €1000.00 limit";
    var maxMinor = null;
    if (createKiosk) {
      var rawMax = field("max_amount").value.trim();
      if (rawMax) {
        maxMinor = parseAmountMinor(rawMax);
        if (maxMinor === null || isNaN(maxMinor)) {
          maxMinor = null;
          problems.push("maximum amount is invalid");
          maxText = "Not ready — fix the maximum amount";
        } else {
          maxText = "€" + formatMinor(maxMinor);
        }
      }
    }

    var presets = [];
    if (createKiosk) {
      var seenLabels = {};
      var labels = form.querySelectorAll(".preset-label");
      var amounts = form.querySelectorAll(".preset-amount");
      var durations = form.querySelectorAll(".preset-duration");
      Array.prototype.forEach.call(labels, function (input, index) {
        var name = input.value.trim();
        var rawAmount = amounts[index] ? amounts[index].value.trim() : "";
        var duration = durations[index] ? durations[index].value.trim() : "";
        if (!name && !rawAmount && !duration) return;
        var rowLabel = name || ("Price button " + (index + 1));
        if (!name) {
          problems.push("price button " + (index + 1) + " has no text");
          presets.push(rowLabel + ": not ready");
          return;
        }
        if (!rawAmount) {
          problems.push("price button " + (index + 1) + " has no price");
          presets.push(rowLabel + ": not ready");
          return;
        }
        var minor = parseAmountMinor(rawAmount);
        if (minor === null || isNaN(minor)) {
          problems.push("price button " + (index + 1) + " price is invalid");
          presets.push(rowLabel + ": price needs fixing (not ready)");
          return;
        }
        if (maxMinor !== null && minor > maxMinor) {
          problems.push("price button " + (index + 1) + " is above the maximum amount");
          presets.push(rowLabel + ": above maximum (not ready)");
          return;
        }
        var key = name.toLowerCase();
        if (Object.prototype.hasOwnProperty.call(seenLabels, key)) {
          problems.push("price button " + (index + 1) + " repeats the text");
          presets.push(rowLabel + ": duplicate text (not ready)");
          return;
        }
        seenLabels[key] = index + 1;
        presets.push(rowLabel + " €" + formatMinor(minor) +
          (duration ? " · covers " + duration + " min" : ""));
      });
    }
    var contextType = field("context_type").value;
    var rows = [
      ["Account email", field("email").value.trim() || "Not entered — go back to step 1"],
      ["Password", field("password").value
        ? "Typed (at least 12 characters, with uppercase, lowercase, number and symbol)"
        : "Not typed yet — go back to step 1 and type it"],
      ["Organisation", (orgName || "Not entered — go back and enter the organisation name") +
        " (" + typeLabel + ")"],
      ["Logo", logo && logo.files && logo.files.length
        ? logo.files[0].name : "None — add one later in Organisation settings"],
      ["First location", (locationName || "Not entered — go back and enter the first location") +
        (locationAddress ? ", " + locationAddress : (locationName ? " (no address)" : ""))],
      ["First kiosk", createKiosk
        ? (kioskName || "Not entered — go back and enter the kiosk name")
        : "Skipped — add one later in the dashboard"]
    ];
    if (problems.length) {
      rows.unshift(["Ready to create?", "Not yet — fix these first: " + problems.join("; ")]);
    }
    if (createKiosk) {
      rows.push(["What the customer types",
        (CONTEXT_LABELS[contextType] || "Details") +
        (contextType !== "none" && field("context_label").value.trim()
          ? " (“" + field("context_label").value.trim() + "”)" : "")]);
      rows.push(["Price buttons",
        presets.length ? presets.join("; ") : "None — the customer types an amount"]);
      rows.push(["Maximum amount", maxText]);
    }
    rows.push(["Plan", "Free plan label (pricing is a proposal only, no billing connected)."]);
    rows.push(["Next",
      (createKiosk ? "Save the kiosk sign-in code (shown once), then " : "") +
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
    if (index === 0) {
      validatePassword();
      validateEmailConfirm();
      validateConfirmPassword();
    }
    if (index === 1) validateOrgName(true);
    if (index === 2) validateLocationName(true);
    if (index === 3) validateKioskLabels(true);
    var inputs = steps[index].querySelectorAll("input, select");
    var skipKiosk = index === 3 && !createKioskChecked();
    var kioskBox = document.getElementById("kiosk-fields");
    for (var i = 0; i < inputs.length; i++) {
      if (skipKiosk && kioskBox && kioskBox.contains(inputs[i])) continue;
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
      validateEmailConfirm();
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
      input.addEventListener("blur", function () {
        input.value = input.value.trim();
        kioskEdited = true;
        validateKioskLabels();
      });
    }
  );
  ["org_name", "location_name"].forEach(function (name) {
    var input = field(name);
    if (!input) return;
    input.addEventListener("input", function () {
      if (name === "org_name") validateOrgName(false);
      else validateLocationName(false);
    });
  });
  ["org_name", "location_name", "kiosk_name"].forEach(function (name) {
    var input = field(name);
    if (!input) return;
    input.addEventListener("blur", function () {
      input.value = input.value.trim();
      if (name === "org_name") validateOrgName(false);
      else if (name === "location_name") validateLocationName(false);
      else validateKioskLabels();
    });
  });

  field("business_type").addEventListener("change", function () {
    if (kioskEdited && !window.confirm(
      "Change the organisation type? The new template replaces the kiosk " +
      "fields you edited: what the customer types, its label, the price " +
      "buttons and the maximum amount. Choose Cancel to keep your edits " +
      "and the previous organisation type."
    )) {
      field("business_type").value = lastBusinessType;
      return;
    }
    kioskEdited = false;
    applyTemplate();
  });
  document.getElementById("create-kiosk").addEventListener("change", function (event) {
    document.getElementById("kiosk-fields").hidden = !event.target.checked;
    validateKioskLabels(false);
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
  validateConfirmPassword();
  validateEmailConfirm();
  validateOrgName(false);
  validateLocationName(false);
  validateKioskLabels(false);
  var initial = parseInt(form.getAttribute("data-initial-step") || "1", 10);
  show(isNaN(initial) ? 0 : initial - 1, hasError);
})();
