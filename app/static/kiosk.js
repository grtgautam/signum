/* Kiosk browser page (FR-01 to FR-04).
 *
 * The credential lives in sessionStorage for this tab only: the kiosk API takes
 * an Authorization header, not a cookie, so a stray browser session cannot act
 * as a kiosk. The countdown ring is the only repeating animation, and the code
 * leaves the screen when it is paid, declined or expired.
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

  var amountEl = document.getElementById("amount");
  var qrEl = document.getElementById("qr");
  var hintEl = document.getElementById("qr-hint");
  var refEl = document.getElementById("ref");
  var remainingEl = document.getElementById("remaining");
  var ringEl = document.getElementById("ring");
  var statusEl = document.getElementById("status");
  var newCodeBtn = document.getElementById("new-code");
  var setup = document.getElementById("setup");
  var gear = document.getElementById("gear");

  var current = null;
  var ttl = 90;
  var pollTimer = null;

  ringEl.style.strokeDasharray = CIRCUMFERENCE.toFixed(2);

  get("/kiosk/api/me", { Authorization: authHeader() }).then(function (result) {
    if (!result.ok) {
      sessionStorage.removeItem(STORE);
      window.location.replace("/kiosk");
      return;
    }
    document.getElementById("kiosk-org").textContent = result.data.organisation;
    document.getElementById("kiosk-loc").textContent = result.data.location;
    document.getElementById("kiosk-name").textContent = result.data.kiosk;
    var shop = document.getElementById("kiosk-shop");
    if (shop) shop.textContent = result.data.organisation;
  });

  function setState(state, text) {
    screen.setAttribute("data-state", state);
    statusEl.textContent = text;
  }

  function money(minor, currency) {
    return Math.floor(minor / 100) + "." + String(minor % 100).padStart(2, "0") + " " + currency;
  }

  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
  }

  /* A finished code must not stay on the screen: a customer could still scan
     an old symbol and be sent to a page that only refuses it. */
  function clearCode(message) {
    qrEl.hidden = true;
    hintEl.hidden = false;
    hintEl.textContent = message;
    newCodeBtn.hidden = false;
  }

  function showTime(left) {
    left = Math.max(0, left);
    remainingEl.textContent = left;
    ringEl.style.strokeDashoffset = (CIRCUMFERENCE * (1 - left / ttl)).toFixed(2);
  }

  /* A finished code has no time left to show: the ring empties and the number
     goes to zero, so a stopped clock never looks like a running one. */
  function stopClock() {
    remainingEl.textContent = "0";
    ringEl.style.strokeDashoffset = CIRCUMFERENCE.toFixed(2);
  }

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
          clearCode("Payment received. Press “New code” for the next customer.");
          stopClock();
          stopPolling();
        } else if (status === "declined") {
          setState("declined", "Payment declined");
          clearCode("Payment declined. Press “New code” to try again.");
          stopClock();
          stopPolling();
        } else if (status === "expired" || left <= 0) {
          setState("expired", "Code expired");
          clearCode("Code expired. Press “New code” to start again.");
          stopPolling();
        } else if (status === "scanned" || status === "paying") {
          setState("scanned", "Code scanned · waiting for the payment");
        } else {
          setState("waiting", "● Waiting for payment");
        }
      });
  }

  function createCode(amount, description) {
    newCodeBtn.hidden = true;
    post("/kiosk/api/codes", {
      amount_minor: Math.round(parseFloat(amount) * 100),
      currency: "EUR",
      description: description || null
    }, { Authorization: authHeader() }).then(function (result) {
      if (!result.ok) {
        setState("expired", result.data.error || "Could not create a code.");
        newCodeBtn.hidden = false;
        return;
      }
      current = result.data;
      ttl = Math.max(1, result.data.expires_at - Math.floor(Date.now() / 1000));
      amountEl.textContent = money(result.data.amount_minor, result.data.currency);
      qrEl.src = result.data.qr_svg_url;
      qrEl.alt = "Payment code for " + money(result.data.amount_minor, result.data.currency);
      qrEl.hidden = false;
      hintEl.hidden = true;
      refEl.textContent = "Reference " + result.data.ref + " · one use only";
      showTime(ttl);
      setState("waiting", "● Waiting for payment");
      stopPolling();
      pollTimer = setInterval(poll, 1000);
      poll();
    }).catch(function () {
      setState("expired", "Could not reach the server.");
      newCodeBtn.hidden = false;
    });
  }

  gear.addEventListener("click", function () {
    setup.hidden = !setup.hidden;
  });

  setup.addEventListener("submit", function (event) {
    event.preventDefault();
    createCode(setup.amount.value, setup.description.value);
  });

  newCodeBtn.addEventListener("click", function () {
    createCode(setup.amount.value, setup.description.value);
  });

  createCode(setup.amount.value, setup.description.value);
})();
