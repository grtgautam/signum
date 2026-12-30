/* Kiosk settings wizard (FR-25, FR-32): show only the fields that belong to
 * the chosen option, keep the customer preview and the step-5 review in step
 * with the form, and say plainly whether there are unsaved changes.
 * The server validates everything again; field names never change here. */
(function () {
  "use strict";
  var form = document.querySelector("[data-kiosk-settings-form]");
  if (!form) return;
  var DEFAULT_MAX = "1000.00";

  // Small form helpers: first match, all matches as a list, checked radio value, trimmed text.
  function one(selector) { return form.querySelector(selector); }
  // All matches as a real list.
  function all(selector) { return Array.prototype.slice.call(form.querySelectorAll(selector)); }
  // Value of the checked radio in a group, or "".
  function checked(name) {
    var input = one('input[name="' + name + '"]:checked');
    return input ? input.value : "";
  }
  // Trimmed value of the first matched field.
  function text(selector) {
    var input = one(selector);
    return input ? input.value.trim() : "";
  }

  var CONTEXT = {
    none: { label: "", example: "", review: "Nothing extra — they just pay" },
    parking_plate: { label: "Vehicle plate", example: "ABC 123" },
    order_number: { label: "Order number", example: "0042" },
    table: { label: "Table number", example: "7" },
    custom: { label: "Custom label", example: "A-12" }
  };
  // Sample value for the preview; print jobs get a print-like example.
  function contextExample(type, label) {
    if (type === "custom") {
      return /print/i.test(label || "") ? "P-042" : "A-12";
    }
    return CONTEXT[type] ? CONTEXT[type].example : "";
  }
  var SCENES = {
    "": "Plain default background",
    cafe: "Cafe",
    parking: "Parking",
    library: "Library"
  };

  /* ---------------------------------------------------- save state */
  var saveState = one("[data-save-state]");
  var saveButton = one("[data-save-button]");
  var initialState = saveState ? saveState.textContent.trim() : "";
  var wizard = one("[data-kiosk-wizard]");
  var startDirty = !!(wizard && wizard.getAttribute("data-form-dirty") === "1");
  var dirty = startDirty;
  var formError = one("[data-form-error]");

  // Show the error banner at the top of the form.
  function showFormError(message) {
    if (!formError || !message) return;
    formError.textContent = message;
    formError.hidden = false;
    formError.scrollIntoView({ block: "nearest", behavior: "auto" });
  }
  // Hide the form error banner.
  function clearFormError() {
    if (!formError) return;
    formError.hidden = true;
    formError.textContent = "";
  }
  // Readable name of a form field for the error banner.
  function labelFor(field) {
    if (!field) return "the highlighted field";
    var wrap = field.closest ? field.closest("label") : null;
    if (wrap) {
      var span = wrap.querySelector("span");
      if (span && span.textContent.trim()) return span.textContent.trim();
    }
    var id = field.id;
    if (id) {
      var label = document.querySelector('label[for="' + id + '"]');
      if (label && label.textContent.trim()) return label.textContent.trim();
    }
    return field.getAttribute("name") || "the highlighted field";
  }

  // Say "Create" on the create form and "Save" on the edit form.
  function actionWord() {
    return saveButton && /create/i.test(saveButton.textContent) ? "Create" : "Save";
  }
  // Save is for changes only: keep it disabled on the edit form until one is made.
  var isEditForm = saveButton && !/create/i.test(saveButton.textContent);
  if (saveButton && isEditForm && !startDirty) saveButton.disabled = true;
  // Flag unsaved changes once, on the first edit.
  function markDirty() {
    if (dirty) return;
    dirty = true;
    if (saveButton) saveButton.disabled = false;
    if (saveState) {
      saveState.textContent = "Unsaved changes — press " + actionWord() + " to apply them.";
      saveState.classList.add("is-unsaved");
    }
  }
  form.addEventListener("input", function (event) {
    markDirty();
    if (event.target && event.target.getAttribute && event.target.getAttribute("aria-invalid") === "true") {
      event.target.removeAttribute("aria-invalid");
    }
    if (formError && !formError.hidden) clearFormError();
  });
  form.addEventListener("change", markDirty);
  form.addEventListener("submit", function (event) {
    /* Validate first and never fail silently: a missing or malformed field
       shows a readable banner at the top of the form and focuses the field. */
    var invalid = null;
    if (form.checkValidity && !form.checkValidity()) {
      var candidates = form.querySelectorAll(":invalid");
      for (var i = 0; i < candidates.length; i += 1) {
        var candidate = candidates[i];
        if (!candidate.closest("[hidden]")) { invalid = candidate; break; }
      }
      if (!invalid && candidates.length) invalid = candidates[0];
    }
    if (invalid) {
      event.preventDefault();
      Array.prototype.forEach.call(form.querySelectorAll("[aria-invalid]"), function (field) {
        field.removeAttribute("aria-invalid");
      });
      invalid.setAttribute("aria-invalid", "true");
      var detail = invalid.validationMessage || "Check the value and try again.";
      showFormError("Please check “" + labelFor(invalid) + "”. " + detail);
      if (invalid.focus) invalid.focus();
      return;
    }
    if (navigator.onLine === false) {
      event.preventDefault();
      showFormError("No internet connection. Check your connection and try again — nothing was saved yet.");
      return;
    }
    clearFormError();
    /* Confirm with the same summary the sticky bar shows, so a price or
     * context change is never saved by a stray tap. Creating always
     * confirms; editing confirms only when something actually changed. */
    var summaryNode = one("[data-save-summary]");
    var summary = summaryNode ? summaryNode.textContent.trim() : "";
    var isCreate = saveButton && /create/i.test(saveButton.textContent);
    if ((isCreate || dirty) && summary && !window.confirm(
      (isCreate ? "Create this kiosk with these settings?\n\n"
                : "Save these kiosk settings?\n\n") + summary
    )) {
      event.preventDefault();
      return;
    }
    dirty = false;
    if (saveState) saveState.textContent = "Saving…";
    if (saveButton) saveButton.disabled = true;
  });
  window.addEventListener("beforeunload", function (event) {
    if (!dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });

  /* Unsaved-changes guard with a working Discard button. Links inside the
     dashboard are caught while the form is dirty, the dialog offers Stay
     or Discard and leave, and Discard goes straight to the chosen page. */
  var unsavedDialog = document.getElementById("unsaved-dialog");
  var unsavedStay = document.getElementById("unsaved-stay");
  var unsavedDiscard = document.getElementById("unsaved-discard");
  var pendingHref = null;
  if (unsavedStay) {
    unsavedStay.addEventListener("click", function () {
      pendingHref = null;
      if (unsavedDialog && unsavedDialog.open) unsavedDialog.close();
    });
  }
  if (unsavedDiscard) {
    unsavedDiscard.addEventListener("click", function () {
      var href = pendingHref;
      pendingHref = null;
      dirty = false;
      if (unsavedDialog && unsavedDialog.open) unsavedDialog.close();
      if (href) window.location.href = href;
    });
  }
  if (unsavedDialog) {
    unsavedDialog.addEventListener("cancel", function () { pendingHref = null; });
  }
  document.addEventListener("click", function (event) {
    if (!dirty || event.defaultPrevented || event.button !== 0 ||
        event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (!(event.target instanceof Element)) return;
    var link = event.target.closest("a[href]");
    if (!link) return;
    var href = link.getAttribute("href");
    if (!href || href.charAt(0) === "#" || link.hasAttribute("download") || link.target === "_blank") return;
    event.preventDefault();
    pendingHref = link.href;
    if (unsavedDialog && typeof unsavedDialog.showModal === "function") {
      if (!unsavedDialog.open) unsavedDialog.showModal();
    } else if (window.confirm("Discard unsaved changes and leave this page?")) {
      dirty = false;
      window.location.href = pendingHref;
    }
  });

  /* --------------------------------- clearing fields that no longer apply
   * A hidden field must not be saved behind the user's back (old price buttons
   * after switching to one fixed price, a stale maximum, and so on). Values
   * are kept in memory so switching back before saving restores them. */
  var stash = {};
  // Remember and empty the fields of an option that no longer applies.
  function clearGroup(key, inputs) {
    if (!stash[key]) {
      stash[key] = inputs.map(function (input) { return input.value; });
    }
    inputs.forEach(function (input) { input.value = ""; });
  }
  // Put back the remembered values when the option is chosen again.
  function restoreGroup(key, inputs) {
    if (!stash[key]) return;
    inputs.forEach(function (input, index) {
      if (!input.value) input.value = stash[key][index] || "";
    });
    delete stash[key];
  }
  // All inputs of the preset rows, in page order (label, amount, duration).
  function presetInputs() {
    return all("[data-preset-label], [data-preset-amount], [data-preset-duration]");
  }

  /* ---------------------------------------------------- step 2: context */
  var labelWrap = one("[data-context-label-wrap]");
  var labelInput = one("[data-context-label]");
  var lastContextType = null;

  // Show only the context fields that belong to the chosen type.
  function updateContext(changed) {
    var type = checked("context_type") || "none";
    if (labelWrap) labelWrap.hidden = type === "none";
    all("[data-context-note]").forEach(function (note) {
      var kind = note.getAttribute("data-context-note");
      note.hidden = !(
        (kind === "standard" && type !== "none" && type !== "custom") ||
        kind === type
      );
    });
    if (labelInput) {
      /* Words written for one context type do not belong to another:
       * clear the box when the type changes so a locker label cannot
       * stay as the field label on a table kiosk. The empty box then
       * uses the new type's standard words (or waits for a custom label). */
      if (changed && lastContextType !== null && type !== lastContextType) {
        labelInput.value = "";
      }
      labelInput.placeholder = CONTEXT[type].label;
      /* A custom label has no standard text, so staff must write one. */
      labelInput.required = type === "custom";
    }
    lastContextType = type;
  }
  all("[data-context-type]").forEach(function (radio) {
    radio.addEventListener("change", function () { updateContext(true); refresh(); });
  });

  /* ---------------------------------------------------- step 3: amount */
  var presetToggle = one("[data-preset-toggle]");
  var presetBlock = one("[data-preset-block]");
  var customToggle = one("[data-custom-toggle]");
  var customAmountBlock = one("[data-custom-amount-block]");

  // Show only the amount fields that belong to fixed or customer mode.
  function updateAmount(changed) {
    var mode = checked("amount_mode") || "customer";
    all("[data-mode-block]").forEach(function (block) {
      block.hidden = block.getAttribute("data-mode-block") !== mode;
    });
    var fixedInputs = all("[data-fixed-amount], [data-fixed-label]");
    var customerInputs = presetInputs().concat(all("[data-max-amount]"));
    if (changed && mode === "fixed") {
      clearGroup("customer", customerInputs);
      restoreGroup("fixed", fixedInputs);
    } else if (changed) {
      clearGroup("fixed", fixedInputs);
      restoreGroup("customer", customerInputs);
    }
    if (presetBlock && presetToggle) {
      presetBlock.hidden = !presetToggle.checked;
      if (changed && mode === "customer") {
        if (presetToggle.checked) restoreGroup("presets", presetInputs());
        else clearGroup("presets", presetInputs());
      }
    }
    if (customAmountBlock && customToggle) {
      customAmountBlock.hidden = !customToggle.checked;
    }
    var fixedAmount = one("[data-fixed-amount]");
    var fixedLabel = one("[data-fixed-label]");
    if (fixedAmount) fixedAmount.required = mode === "fixed";
    if (fixedLabel) fixedLabel.required = mode === "fixed";
    /* Customer mode always needs at least one way to pay: presets or typed. */
    if (presetToggle) {
      presetToggle.required = mode === "customer" && customToggle && !customToggle.checked;
    }
    if (customToggle) {
      customToggle.required = mode === "customer" && presetToggle && !presetToggle.checked;
    }
  }
  all("[data-amount-mode]").forEach(function (radio) {
    radio.addEventListener("change", function () { updateAmount(true); refresh(); });
  });
  if (presetToggle) {
    presetToggle.addEventListener("change", function () { updateAmount(true); refresh(); });
  }
  if (customToggle) {
    customToggle.addEventListener("change", function () { updateAmount(true); refresh(); });
  }

  /* ---------------------------------------------------- preview + review */
  // Show a typed amount as €2.00; accept a comma as decimal mark.
  function money(value) {
    var clean = String(value || "").trim().replace(",", ".");
    if (!/^\d{1,6}(\.\d{1,2})?$/.test(clean)) return "€—";
    var parts = clean.split(".");
    var whole = parts[0].replace(/^0+(?=\d)/, "");
    var cents = ((parts[1] || "") + "00").slice(0, 2);
    return "€" + whole + "." + cents;
  }
  // Write one value into the step-5 review list.
  function setReview(key, value) {
    var node = one('[data-review="' + key + '"]');
    if (node) node.textContent = value;
  }

  // Update the live customer preview, the review list and the sticky save summary.
  function refresh() {
    var name = text("[data-kiosk-name]");
    var previewName = one("[data-preview-name]");
    if (previewName && name) previewName.textContent = name;
    var place = one("[data-preview-place]");
    setReview("name", (name || (previewName ? previewName.textContent : "Not named yet")) +
      (place ? " · " + place.textContent.trim() : ""));

    var type = checked("context_type") || "none";
    var label = text("[data-context-label]") || CONTEXT[type].label;
    var contextBox = one("[data-preview-context]");
    if (contextBox) contextBox.hidden = type === "none";
    var contextLabel = one("[data-preview-context-label]");
    if (contextLabel) contextLabel.textContent = label;
    var contextExampleNode = one("[data-preview-context-example]");
    if (contextExampleNode) contextExampleNode.textContent = contextExample(type, label);
    setReview("context", type === "none" ? CONTEXT.none.review : label);

    var mode = checked("amount_mode") || "customer";
    var amountBox = one("[data-preview-amount]");
    var buttons = [];
    var presetButtons = 0;
    var typedAllowed = !customToggle || customToggle.checked;
    if (mode === "fixed") {
      buttons.push((text("[data-fixed-label]") || "Fixed price") + " · " +
        money(text("[data-fixed-amount]")));
      setReview("amount", buttons[0]);
    } else {
      if (presetToggle && presetToggle.checked) {
        all("[data-preset-label]").forEach(function (input, index) {
          var amount = all("[data-preset-amount]")[index];
          var duration = all("[data-preset-duration]")[index];
          if (input.value.trim()) {
            presetButtons += 1;
            buttons.push(input.value.trim() + " · " +
              money(amount ? amount.value.trim() : "") +
              (duration && duration.value.trim()
                ? " · covers " + duration.value.trim() + " min" : ""));
          }
        });
      }
      if (typedAllowed) {
        var max = text("[data-max-amount]");
        buttons.push(max
          ? "Type your own amount (up to " + money(max) + ")"
          : "Type your own amount (No limit set — default " + money(DEFAULT_MAX) + " limit)");
      }
      setReview("amount", buttons.length ? buttons.join("; ") : "No prices set yet");
    }
    if (amountBox) {
      amountBox.textContent = "";
      buttons.forEach(function (buttonText) {
        var item = document.createElement("p");
        item.className = "kiosk-preview-button";
        item.textContent = buttonText;
        amountBox.appendChild(item);
      });
    }

    /* The preview mirrors the real screen wording: details only when the
       customer must type one, and Confirm instead of Amount on a fixed price. */
    var previewSteps = one("[data-preview-steps]");
    if (previewSteps) {
      var amountStep = mode === "fixed" ? "Confirm" : "Amount";
      previewSteps.textContent = type === "none"
        ? "1 " + amountStep + " · 2 Scan · 3 Done"
        : "1 Details · 2 " + amountStep + " · 3 Scan · 4 Done";
    }
    var previewQuestion = one("[data-preview-question]");
    if (previewQuestion) {
      if (type !== "none") {
        /* Details come first on plate/order/table kiosks. */
        previewQuestion.textContent = "Enter your " + label.toLowerCase();
      } else {
        previewQuestion.textContent = mode === "fixed"
          ? "Check the amount"
          : (presetButtons > 0 ? "Choose amount" : "Enter amount");
      }
    }

    /* One-line summary for the sticky save bar (the only summary a
     * phone keeps on screen while scrolling this long form). */
    var summaryNode = one("[data-save-summary]");
    if (summaryNode) {
      var contextText = type === "none" ? "nothing extra" : label;
      var priceText = mode === "fixed"
        ? buttons[0]
        : buttons.join("; ");
      summaryNode.textContent =
        (previewName ? previewName.textContent.trim() : "Kiosk") +
        " · What the customer types: " + contextText + " · " + priceText;
    }

    var file = one("[data-background-file]");
    var scene = checked("background_scene");
    var sceneText = file && file.files && file.files.length
      ? "Your uploaded picture: " + file.files[0].name
      : (one("[data-preview-scene]") && one("[data-preview-scene]").dataset.uploaded
          ? "Your uploaded picture"
          : SCENES[scene] || SCENES[""]);
    var preview = one("[data-preview]");
    if (preview) preview.setAttribute("data-scene-preview", scene || "default");
    var sceneNode = one("[data-preview-scene]");
    if (sceneNode) sceneNode.textContent = sceneText;
    setReview("scene", sceneText);
  }

  form.addEventListener("input", refresh);
  form.addEventListener("change", refresh);

  updateContext(false);
  updateAmount(false);
  refresh();
  if (saveState && !dirty) saveState.textContent = initialState;
})();
