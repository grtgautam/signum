/* Device-side check of a payment address (FR-22, SEC-09).
 *
 * The public keys are embedded in the page, so this file never contacts the
 * server. It reads the address, checks that it belongs to this service, and
 * verifies the ECDSA P-256 signature with the browser's own implementation.
 */
(function () {
  "use strict";

  var keys = JSON.parse(document.getElementById("keys").textContent || "{}");
  var config = JSON.parse(document.getElementById("config").textContent || "{}");
  var base = (config.base || "").replace(/\/$/, "");

  var box = document.getElementById("check");
  var icon = document.getElementById("icon");
  var title = document.getElementById("title");
  var subtitle = document.getElementById("subtitle");
  var details = document.getElementById("details");
  var orgEl = document.getElementById("org");
  var amountEl = document.getElementById("amount");
  var validEl = document.getElementById("valid");
  var keyEl = document.getElementById("key");
  var footnote = document.getElementById("footnote");
  var continueBtn = document.getElementById("continue");

  var timer = null;

  /* A short fade when the panel changes state, so the change is noticed. */
  function fade() {
    box.classList.remove("fade-in");
    void box.offsetWidth;
    box.classList.add("fade-in");
  }

  // Decode a base64url string into bytes.
  function b64urlToBytes(text) {
    var pad = "=".repeat((4 - (text.length % 4)) % 4);
    var raw = atob((text + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // Format minor units as "€5.00" (or "5.00 USD" for another currency).
  function money(minor, currency) {
    var whole = Math.floor(minor / 100);
    var cents = String(minor % 100).padStart(2, "0");
    var code = String(currency || "EUR").toUpperCase();
    return code === "EUR" ? "€" + whole + "." + cents : whole + "." + cents + " " + code;
  }

  // Show the "not genuine" result with the given reason.
  function fail(reason) {
    fade();
    box.setAttribute("data-state", "bad");
    icon.textContent = "!";
    title.textContent = "This code is not genuine.";
    subtitle.textContent = reason;
    details.hidden = true;
    continueBtn.hidden = true;
    footnote.textContent = "Do not pay. Only scan a live code shown on the kiosk screen.";
    footnote.hidden = false;
  }

  /* Browsers expose crypto.subtle only on a secure origin: https, or localhost.
   * On a plain http address the check cannot run here; say so instead of
   * leaving the panel idle, and point at the server-side check that guards pay. */
  function insecure(address) {
    fade();
    box.setAttribute("data-state", "warn");
    icon.textContent = "!";
    title.textContent = "Open this page over https to check the code here.";
    subtitle.textContent = "The browser's signature check needs a secure page.";
    details.hidden = true;
    continueBtn.hidden = false;
    continueBtn.setAttribute("href", address);
    footnote.textContent = "The server still checks the signature before any payment page opens.";
    footnote.hidden = false;
  }

  // Show that the address does not belong to this service.
  function foreign() {
    fade();
    box.setAttribute("data-state", "bad");
    icon.textContent = "!";
    title.textContent = "This address does not belong to the payment service.";
    subtitle.textContent = "Nothing was checked.";
    details.hidden = true;
    continueBtn.hidden = true;
    footnote.textContent = "Do not pay. Only scan a live code shown on the kiosk screen.";
    footnote.hidden = false;
  }

  // Count down to the code expiry time and stop at zero.
  function startCountdown(exp) {
    if (timer) clearInterval(timer);
    // Update the seconds left once a second; stop at zero.
    function tick() {
      var left = exp - Math.floor(Date.now() / 1000);
      if (left <= 0) {
        validEl.textContent = "0 seconds";
        clearInterval(timer);
        return;
      }
      validEl.textContent = left + (left === 1 ? " second" : " seconds");
    }
    tick();
    timer = setInterval(tick, 1000);
  }

  // Show the valid result with organisation, amount, key and a link to pay.
  function show(payload, address) {
    var parts = payload.split("|");
    fade();
    box.setAttribute("data-state", "ok");
    icon.textContent = "\u2713";
    title.textContent = "This code is genuine";
    subtitle.textContent = "Checked on this device";
    orgEl.textContent = parts[1];
    amountEl.textContent = money(parseInt(parts[3], 10), parts[4]);
    if (keyEl) keyEl.textContent = parts[8];
    details.hidden = false;
    continueBtn.hidden = false;
    continueBtn.setAttribute("href", address);
    footnote.textContent = "No request was sent to the server. The address belongs to the payment service.";
    footnote.hidden = false;
    startCountdown(parseInt(parts[6], 10));
  }

  // Read the address, check its format and verify the ECDSA signature in the browser.
  function check(address) {
    if (!address) {
      title.textContent = "Paste a payment address to check it.";
      subtitle.textContent = "Checked on this device";
      return;
    }

    var url;
    try {
      url = new URL(address, base || undefined);
    } catch (e) {
      foreign();
      return;
    }
    if (base && url.origin !== new URL(base).origin) {
      foreign();
      return;
    }
    var prefix = url.pathname.indexOf("/pay/") === 0 ? "/pay/" : "/p/";
    if (url.pathname.indexOf(prefix) !== 0) {
      foreign();
      return;
    }

    var token = url.pathname.slice(prefix.length);
    var dot = token.lastIndexOf(".");
    if (dot < 1) {
      fail("The address is not complete.");
      return;
    }

    var payloadBytes, signature;
    try {
      payloadBytes = b64urlToBytes(token.slice(0, dot));
      signature = b64urlToBytes(token.slice(dot + 1));
    } catch (e) {
      fail("The address is not readable.");
      return;
    }
    if (signature.length !== 64) {
      fail("The signature has the wrong length.");
      return;
    }

    var payload = new TextDecoder("utf-8").decode(payloadBytes);
    var parts = payload.split("|");
    if (parts.length !== 9 || parts[0] !== "v1") {
      fail("The code is not in the expected format.");
      return;
    }

    if (!window.crypto || !window.crypto.subtle) {
      insecure(url.href);
      return;
    }

    var jwk = keys[parts[8]];
    if (!jwk) {
      fail("The signing key of this organisation is not published.");
      return;
    }

    window.crypto.subtle
      .importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"])
      .then(function (key) {
        return window.crypto.subtle.verify(
          { name: "ECDSA", hash: { name: "SHA-256" } }, key, signature, payloadBytes
        );
      })
      .then(function (ok) {
        if (ok) show(payload, url.href);
        else fail("The signature does not match the code.");
      })
      .catch(function () {
        fail("The code could not be checked.");
      });
  }

  /* The check is local only. A fragment (#u=...) is never sent to the server;
   * a query string is never read, and any old ?u=... is scrubbed from the
   * address bar so the pasted value does not stay in the URL or history. */
  if (window.location.search && window.history && window.history.replaceState) {
    window.history.replaceState(null, "", window.location.pathname + window.location.hash);
  }
  var addressField = document.getElementById("address");
  var pasteForm = document.getElementById("paste");
  function checkFromForm() {
    var value = addressField ? (addressField.value || "").trim() : "";
    if (!value) {
      fail("Paste a payment address first.");
      return;
    }
    check(value);
  }
  if (pasteForm) {
    pasteForm.addEventListener("submit", function (event) {
      event.preventDefault();
      checkFromForm();
    });
  }
  if (addressField) {
    addressField.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        checkFromForm();
      }
    });
  }
  var fromHash = "";
  if (window.location.hash.indexOf("#u=") === 0) {
    try {
      fromHash = decodeURIComponent(window.location.hash.slice(3));
    } catch (e) {
      fromHash = window.location.hash.slice(3);
    }
  }
  if (fromHash) {
    if (addressField) addressField.value = fromHash;
    check(fromHash);
  } else {
    check("");
  }

  /* Page countdown: 90 seconds to zero, then a grey expired state. It runs
     beside the signature check and does not change its result. */
  var timerBox = document.getElementById("verify-timer");
  if (timerBox) {
    var timerValue = document.getElementById("code-timer");
    var timerFill = document.getElementById("timer-fill");
    var timerState = document.getElementById("timer-state");
    var total = parseInt(timerBox.getAttribute("data-seconds") || "90", 10) || 90;
    var left = total;
    var tick = function () {
      timerValue.textContent = left + " s";
      timerFill.style.width = ((left / total) * 100).toFixed(1) + "%";
      if (left <= 0) {
        timerBox.classList.add("is-expired");
        timerBox.classList.add("fade-in");
        timerState.textContent = "Expired";
        timerValue.textContent = "0 s";
        clearInterval(timerTick);
        return;
      }
      left -= 1;
    };
    tick();
    var timerTick = setInterval(tick, 1000);
  }
})();
