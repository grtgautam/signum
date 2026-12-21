/* Kiosk settings wizard (FR-25, FR-32): show only the fields that belong to
 * the chosen option, keep the customer preview and the step-5 review in step
 * with the form, and say plainly whether there are unsaved changes.
 * The server validates everything again; field names never change here. */
(function () {
  "use strict";
  var form = document.querySelector("[data-kiosk-settings-form]");
  if (!form) return;

  function one(selector) { return form.querySelector(selector); }
  function all(selector) { return Array.prototype.slice.call(form.querySelectorAll(selector)); }
  function checked(name) {
    var input = one('input[name="' + name + '"]:checked');
    return input ? input.value : "";
  }
  function text(selector) {
    var input = one(selector);
    return input ? input.value.trim() : "";
  }

  var CONTEXT = {
    none: { label: "", example: "", review: "Nothing extra — they just pay" },
    parking_plate: { label: "Vehicle plate", example: "ABC 123" },
    order_number: { label: "Order number", example: "0042" },
    table: { label: "Table number", example: "7" },
    custom: { label: "Locker number", example: "A-12" }
  };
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
  var dirty = false;

  function actionWord() {
    return saveButton && /create/i.test(saveButton.textContent) ? "Create" : "Save";
  }
  function markDirty() {
    if (dirty) return;
    dirty = true;
    if (saveState) {
      saveState.textContent = "Unsaved changes — press " + actionWord() + " to apply them.";
      saveState.classList.add("is-unsaved");
    }
  }
  form.addEventListener("input", markDirty);
  form.addEventListener("change", markDirty);
  form.addEventListener("submit", function (event) {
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

  /* --------------------------------- clearing fields that no longer apply
   * A hidden field must not be saved behind the user's back (stale presets
   * after switching to one fixed price, a stale maximum, and so on). Values
   * are kept in memory so switching back before saving restores them. */
  var stash = {};
  function clearGroup(key, inputs) {
    if (!stash[key]) {
      stash[key] = inputs.map(function (input) { return input.value; });
    }
    inputs.forEach(function (input) { input.value = ""; });
  }
  function restoreGroup(key, inputs) {
    if (!stash[key]) return;
    inputs.forEach(function (input, index) {
      if (!input.value) input.value = stash[key][index] || "";
    });
    delete stash[key];
  }
  function presetInputs() {
    return all("[data-preset-label], [data-preset-amount], [data-preset-duration]");
  }

  /* ---------------------------------------------------- step 2: context */
  var labelWrap = one("[data-context-label-wrap]");
  var labelInput = one("[data-context-label]");
  var lastContextType = null;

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
      /* A custom reference has no standard label, so staff must write one. */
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
    var fixedAmount = one("[data-fixed-amount]");
    var fixedLabel = one("[data-fixed-label]");
    if (fixedAmount) fixedAmount.required = mode === "fixed";
    if (fixedLabel) fixedLabel.required = mode === "fixed";
  }
  all("[data-amount-mode]").forEach(function (radio) {
    radio.addEventListener("change", function () { updateAmount(true); refresh(); });
  });
  if (presetToggle) {
    presetToggle.addEventListener("change", function () { updateAmount(true); refresh(); });
  }

  /* ---------------------------------------------------- preview + review */
  function money(value) {
    var clean = value.replace(",", ".");
    return clean ? "€" + clean : "€—";
  }
  function setReview(key, value) {
    var node = one('[data-review="' + key + '"]');
    if (node) node.textContent = value;
  }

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
            buttons.push(input.value.trim() + " · " +
              money(amount ? amount.value.trim() : "") +
              (duration && duration.value.trim()
                ? " · valid " + duration.value.trim() + " min" : ""));
          }
        });
      }
      var max = text("[data-max-amount]");
      buttons.push("Type your own amount" + (max ? " (up to " + money(max) + ")" : ""));
      setReview("amount", buttons.join("; "));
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
        previewQuestion.textContent = "Enter " + label + " first";
      } else {
        previewQuestion.textContent = mode === "fixed"
          ? "Check the amount"
          : (presetToggle && presetToggle.checked && buttons.length > 1
              ? "Choose amount" : "Enter amount");
      }
    }

    /* One-line summary for the sticky save bar (the only summary a
     * phone keeps on screen while scrolling this long form). */
    var summaryNode = one("[data-save-summary]");
    if (summaryNode) {
      var contextText = type === "none" ? "no extra entry" : label;
      var priceText = mode === "fixed"
        ? buttons[0]
        : buttons.join("; ");
      summaryNode.textContent =
        (previewName ? previewName.textContent.trim() : "Kiosk") +
        " · customer enters: " + contextText + " · " + priceText;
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
