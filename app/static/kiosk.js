/* Kiosk browser page (FR-01 to FR-04, FR-25, FR-26).
 *
 * The credential lives in sessionStorage for this tab only: the kiosk API takes
 * an Authorization header, not a cookie, so a stray browser session cannot act
 * as a kiosk.
 *
 * Two phases. "choose" shows what to pay for and no code. "code" shows one live
 * code, big and centred, and comes back to "choose" when the customer is done.
 * The server checks every amount again; this file only decides what is shown.
 */
(function () {
  "use strict";

  var STORE = "kiosk-credential";
  var CIRCUMFERENCE = 2 * Math.PI * 54;

  function credential() {
    try {
      return JSON.parse(sessionStorage.getItem(STORE) || "null");
    } catch (e) {
      return null;
    }
  }

  function authHeader() {
    var c = credential();
    return c ? "Kiosk " + c.id + ":" + c.secret : "";
  }

  function post(url, body, headers) {
    return fetch(url, {
      method: "POST",
      headers: Object.assign({ "Content-Type": "application/json" }, headers || {}),
      body: JSON.stringify(body || {})
    }).then(function (response) {
      return response.json().then(function (data) {
        return { ok: response.ok, status: response.status, data: data };
      });
    });
  }

  function get(url, headers) {
    return fetch(url, { headers: headers || {} }).then(function (response) {
      return response.json().then(function (data) {
        return { ok: response.ok, status: response.status, data: data };
      });
    });
  }

  /* ------------------------------------------------------------ connect page */
  var connectForm = document.getElementById("connect-form");
  if (connectForm) {
    connectForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var error = document.getElementById("connect-error");
      var button = connectForm.querySelector("button[type=submit]");
      error.textContent = "";
      button.disabled = true;
      button.classList.add("is-loading");
      post("/kiosk/connect", {
        kiosk_id: connectForm.kiosk_id.value.trim(),
        secret: connectForm.secret.value.trim()
      }).then(function (result) {
        if (!result.ok) {
          error.textContent = result.data.error || "Could not connect.";
          button.disabled = false;
          button.classList.remove("is-loading");
          return;
        }
        sessionStorage.setItem(STORE, JSON.stringify({
          id: connectForm.kiosk_id.value.trim(),
          secret: connectForm.secret.value.trim()
        }));
        window.location.replace("/kiosk/screen");
      }).catch(function () {
        error.textContent = "Could not reach the server.";
        button.disabled = false;
        button.classList.remove("is-loading");
      });
    });
    return;
  }

  /* ------------------------------------------------------------- screen page */
  var screen = document.getElementById("kiosk");
  if (!screen) return;
  if (!credential()) {
    window.location.replace("/kiosk");
    return;
  }

  var bgEl = document.getElementById("kiosk-bg");
  var logoEl = document.getElementById("kiosk-logo");
  var choicePanel = document.getElementById("choice-panel");
  var codePanel = document.getElementById("code-panel");
  var labelEl = document.getElementById("mode-label");
  var totalEl = document.getElementById("amount");
  var hintEl = document.getElementById("hint");
  var codeAmount = document.getElementById("code-amount");
  var codeLabel = document.getElementById("code-label");
  var codeNote = document.getElementById("code-note");
  var qrEl = document.getElementById("qr");
  var refEl = document.getElementById("ref");
  var scanEl = document.getElementById("scan-line");
  var remainingEl = document.getElementById("remaining");
  var ringEl = document.getElementById("ring");
  var statusEl = document.getElementById("status");
  var clockEl = document.getElementById("clock");
  var backBtn = document.getElementById("new-code");
  var choicesEl = document.getElementById("choices");
  var keypadWrap = document.getElementById("keypad-wrap");
  var keypadAmount = document.getElementById("keypad-amount");
  var keypadError = document.getElementById("keypad-error");
  var reasonEl = document.getElementById("reason");
  var keypadGo = document.getElementById("keypad-go");
  var keypadBack = document.getElementById("keypad-back");
  var confirmFixed = document.getElementById("confirm-fixed");

  var me = null;
  var current = null;
  var ttl = 90;
  var pollTimer = null;
  var cents = 0;

  ringEl.style.strokeDasharray = CIRCUMFERENCE.toFixed(2);

  function money(minor, currency) {
    minor = Math.max(0, minor | 0);
    return Math.floor(minor / 100) + "." + String(minor % 100).padStart(2, "0") +
      " " + (currency || "EUR");
  }

  /* The amount in big ink, the currency smaller in emerald. */
  function setMoney(el, minor, currency) {
    var parts = money(minor, currency).split(" ");
    el.textContent = parts[0] + " ";
    var cur = document.createElement("span");
    cur.className = "kiosk-currency";
    cur.textContent = parts.slice(1).join(" ");
    el.appendChild(cur);
  }

  function setState(state, text) {
    screen.setAttribute("data-state", state);
    statusEl.textContent = text || "";
  }

  function showTime(left) {
    left = Math.max(0, left);
    remainingEl.textContent = left;
    // keep the arc between empty and full even if a clock disagrees
    var shown = ttl > 0 ? Math.min(1, Math.max(0, 1 - left / ttl)) : 0;
    ringEl.style.strokeDashoffset = (CIRCUMFERENCE * shown).toFixed(2);
  }

  function stopClock() {
    remainingEl.textContent = "0";
    ringEl.style.strokeDashoffset = CIRCUMFERENCE.toFixed(2);
  }

  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
  }

  /* Back to the amount list, and no trace of the old code: no image, no
     reference, no countdown, no timer still running. */
  function showChoices() {
    stopPolling();
    current = null;
    screen.setAttribute("data-phase", "choose");
    screen.setAttribute("data-state", "idle");
    codePanel.hidden = true;
    choicePanel.hidden = false;
    qrEl.hidden = true;
    qrEl.removeAttribute("src");
    refEl.textContent = "";
    codeAmount.textContent = "—";
    codeLabel.textContent = "";
    codeNote.hidden = true;
    codeNote.textContent = "";
    statusEl.textContent = "";
    stopClock();
    keypadWrap.hidden = true;
    keypadError.textContent = "";
    if (!me) return;
    totalEl.hidden = me.amount_mode !== "fixed";
    if (me.amount_mode === "fixed") {
      setMoney(totalEl, me.fixed_amount_minor);
      labelEl.textContent = "Amount to pay";
      document.getElementById("kiosk-shop").textContent = me.fixed_label || "";
      document.getElementById("kiosk-shop").hidden = !me.fixed_label;
      confirmFixed.hidden = false;
      choicesEl.hidden = true;
      hintEl.textContent = "Confirm the amount to show your code.";
    } else {
      totalEl.textContent = "";
      labelEl.textContent = "What would you like to pay for?";
      confirmFixed.hidden = true;
      choicesEl.hidden = false;
      hintEl.textContent = me.presets && me.presets.length
        ? "Tap a preset, or choose another amount."
        : "Choose another amount to show your code.";
    }
  }

  function renderChoices() {
    choicesEl.textContent = "";
    (me.presets || []).forEach(function (preset) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "kiosk-choice";
      var label = document.createElement("strong");
      label.textContent = preset.label;
      var value = document.createElement("span");
      setMoney(value, preset.amount_minor);
      button.appendChild(label);
      button.appendChild(value);
      button.addEventListener("click", function () {
        createCode(preset.amount_minor, preset.label);
      });
      choicesEl.appendChild(button);
    });
    var other = document.createElement("button");
    other.type = "button";
    other.className = "kiosk-choice kiosk-choice-other";
    other.innerHTML = '<span class="kiosk-choice-other-text"><strong>Another amount</strong><span>Enter it yourself</span></span>' +
      '<svg class="kiosk-choice-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h1M12 8h1M16 8h.01M8 12h1M12 12h1M16 12h.01M8 16h1M12 16h4"/></svg>';
    other.addEventListener("click", openKeypad);
    choicesEl.appendChild(other);
    /* When the presets fill whole rows, let "Another amount" take the last row. */
    choicesEl.classList.toggle("kiosk-choices-wide-other", (me.presets || []).length % 2 === 0);
  }

  function openKeypad() {
    cents = 0;
    reasonEl.value = "";
    keypadError.textContent = "";
    setMoney(keypadAmount, 0);
    choicesEl.hidden = true;
    confirmFixed.hidden = true;
    keypadWrap.hidden = false;
    hintEl.textContent = "Enter the amount, then show the code.";
    reasonEl.focus();
  }

  function drawKeypad() {
    setMoney(keypadAmount, cents);
  }

  document.querySelectorAll("#keypad [data-key]").forEach(function (button) {
    button.addEventListener("click", function () {
      var key = button.getAttribute("data-key");
      if (key === "back") {
        cents = Math.floor(cents / 10);
      } else {
        var next = parseInt(String(cents) + key, 10);
        if (!isNaN(next) && next <= 99999999) cents = next;
      }
      keypadError.textContent = "";
      drawKeypad();
    });
  });

  function poll() {
    if (!current) return;
    get("/kiosk/api/codes/" + current.request_id + "/status", { Authorization: authHeader() })
      .then(function (result) {
        if (!result.ok) return;
        var status = result.data.status;
        var left = result.data.remaining_seconds;
        showTime(left);

        if (status === "paid") {
          setState("paid", "✓ Payment received");
          finish("Payment received. Press “Next customer” for the next one.", "Next customer");
        } else if (status === "declined") {
          setState("declined", "Payment declined");
          finish("Payment declined. Press “Next customer” to try again.", "Next customer");
        } else if (status === "expired" || left <= 0) {
          setState("expired", "Code expired");
          finish("Code expired. Press “Next customer” to start again.", "Next customer");
        } else if (status === "scanned" || status === "paying") {
          setState("scanned", "Code scanned · waiting for the payment");
        } else {
          setState("waiting", "● Waiting for payment");
        }
      });
  }

  /* A finished code leaves the screen: a customer must not scan a dead symbol. */
  function finish(message, backLabel) {
    stopPolling();
    stopClock();
    qrEl.hidden = true;
    qrEl.removeAttribute("src");
    scanEl.hidden = true;
    codeNote.hidden = false;
    codeNote.textContent = message;
    backBtn.textContent = backLabel;
    backBtn.hidden = false;
  }

  function createCode(amountMinor, description) {
    if (keypadError) keypadError.textContent = "";
    post("/kiosk/api/codes", {
      amount_minor: amountMinor,
      currency: "EUR",
      description: description || null
    }, { Authorization: authHeader() }).then(function (result) {
      if (!result.ok) {
        if (!keypadWrap.hidden) keypadError.textContent =
          result.data.error || "Could not create a code.";
        else setState("expired", result.data.error || "Could not create a code.");
        return;
      }
      current = result.data;
      ttl = Math.max(1, result.data.expires_at - Math.floor(Date.now() / 1000));

      screen.setAttribute("data-phase", "code");
      choicePanel.hidden = true;
      codePanel.hidden = false;

      setMoney(codeAmount, result.data.amount_minor, result.data.currency);
      codeLabel.textContent = result.data.description || "";
      codeNote.hidden = true;
      codeNote.textContent = "";
      backBtn.textContent = "Back to the amounts";
      backBtn.hidden = false;

      qrEl.src = result.data.qr_svg_url;
      qrEl.alt = "Payment code for " + money(result.data.amount_minor, result.data.currency);
      qrEl.hidden = false;
      scanEl.hidden = false;
      refEl.textContent = "Reference " + result.data.ref + " · one use only";

      clockEl.hidden = false;
      showTime(ttl);
      setState("waiting", "● Waiting for payment");
      stopPolling();
      pollTimer = setInterval(poll, 1000);
      poll();
    }).catch(function () {
      setState("expired", "Could not reach the server.");
    });
  }

  get("/kiosk/api/me", { Authorization: authHeader() }).then(function (result) {
    if (!result.ok) {
      sessionStorage.removeItem(STORE);
      window.location.replace("/kiosk");
      return;
    }
    me = result.data;
    document.getElementById("kiosk-org").textContent = me.organisation;
    document.getElementById("kiosk-loc").textContent = me.location;
    document.getElementById("kiosk-name").textContent = me.kiosk;
    if (me.logo_url) {
      logoEl.src = me.logo_url;
      logoEl.alt = me.organisation + " logo";
      logoEl.classList.add("kiosk-logo");
    }
    var shop = document.getElementById("kiosk-shop");
    shop.textContent = me.fixed_label || "";
    shop.hidden = !me.fixed_label;
    if (me.background_url) {
      bgEl.style.backgroundImage = 'url("' + me.background_url + '")';
    }
    screen.setAttribute("data-mode", me.amount_mode);
    if (me.amount_mode === "customer") renderChoices();
    showChoices();
  });

  confirmFixed.addEventListener("click", function () {
    createCode(me.fixed_amount_minor, me.fixed_label);
  });

  keypadGo.addEventListener("click", function () {
    var reason = (reasonEl.value || "").trim();
    if (cents <= 0) {
      keypadError.textContent = "Enter an amount first.";
      return;
    }
    if (me.max_amount_minor && cents > me.max_amount_minor) {
      keypadError.textContent = "This kiosk takes at most " + money(me.max_amount_minor) + ".";
      return;
    }
    if (!reason) {
      keypadError.textContent = "Say what you are paying for.";
      return;
    }
    createCode(cents, reason);
  });

  backBtn.addEventListener("click", showChoices);
  keypadBack.addEventListener("click", showChoices);
})();
