/* Independent device-side check on the payment page.
 *
 * The server already checked this code before the form opened. This panel is a
 * second, local check with the published public key: it makes no network call,
 * so the customer can see that the signature is valid without trusting the
 * page that is asking for money.
 */
(function () {
  "use strict";

  var panel = document.getElementById("pay-check");
  if (!panel) return;

  var keysEl = document.getElementById("keys");
  var configEl = document.getElementById("config");
  var icon = document.getElementById("pay-check-icon");
  var title = document.getElementById("pay-check-title");
  var sub = document.getElementById("pay-check-sub");

  var keys = JSON.parse((keysEl && keysEl.textContent) || "{}");
  var config = JSON.parse((configEl && configEl.textContent) || "{}");

  function setState(state, heading, note) {
    panel.setAttribute("data-state", state);
    icon.textContent = state === "ok" ? "\u2713" : state === "bad" ? "!" : "·";
    title.textContent = heading;
    sub.textContent = note;
  }

  function b64urlToBytes(text) {
    var pad = "=".repeat((4 - (text.length % 4)) % 4);
    var raw = atob((text + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  function addressFromFragment() {
    var hash = window.location.hash || "";
    if (hash.indexOf("#u=") !== 0) return "";
    try {
      return decodeURIComponent(hash.slice(3));
    } catch (e) {
      return "";
    }
  }

  var address = addressFromFragment();
  if (!address) {
    setState("warn", "No code to check", "The address was not carried into this page.");
    return;
  }

  var token = "";
  try {
    token = new URL(address).pathname.replace(/^\/pay\//, "");
  } catch (e) {
    setState("bad", "The code is not readable", "Do not pay. Tell the staff.");
    return;
  }
  var dot = token.lastIndexOf(".");
  if (dot < 1) {
    setState("bad", "The code is not complete", "Do not pay. Tell the staff.");
    return;
  }

  var payloadBytes, signature, payload, parts;
  try {
    payloadBytes = b64urlToBytes(token.slice(0, dot));
    signature = b64urlToBytes(token.slice(dot + 1));
    payload = new TextDecoder("utf-8").decode(payloadBytes);
    parts = payload.split("|");
  } catch (e) {
    setState("bad", "The code is not readable", "Do not pay. Tell the staff.");
    return;
  }
  if (signature.length !== 64 || parts.length !== 9 || parts[0] !== "v1") {
    setState("bad", "The code is not in the expected format", "Do not pay. Tell the staff.");
    return;
  }

  if (!window.crypto || !window.crypto.subtle) {
    setState("warn", "This browser cannot check the signature here", "Open the page over https to run the check on this device.");
    return;
  }

  var jwk = keys[parts[8]];
  if (!jwk) {
    setState("warn", "The public key is not embedded on this page", "The server check still ran before this form opened.");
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
      if (ok) {
        setState("ok", "Signature valid on this device", "The amount and the payee are inside the signed code. No request was sent to the server for this check.");
      } else {
        setState("bad", "The signature does not match", "Do not pay. Tell the staff.");
      }
    })
    .catch(function () {
      setState("bad", "The signature could not be checked", "Do not pay. Tell the staff.");
    });
})();
