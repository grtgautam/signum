/* Independent device-side check on the payment page.
 *
 * Advisory only. The server verified the signature before this form opened,
 * and that server check decides whether payment can proceed. This panel is a
 * second, local check with the published public key: it makes no network call.
 * It checks the signature over the signed fields (organisation, kiosk, amount,
 * currency, expiry and nonce); the description shown on the page is a stored
 * field, not part of the signed payload, so the customer still checks it
 * against the kiosk.
 */
(function () {
  "use strict";

  var panel = document.getElementById("pay-check");
  if (!panel) return;

  /* Built-in EN/LT strings, chosen by the page language. No translator
   * script ever reads the plate, reference or session on this page. */
  var lt = document.documentElement.lang === "lt";
  var T = lt ? {
    couldNotRun: "Patikra naršyklėje negalėjo veikti (patariamoji)",
    notCarried: "Kodo adresas nebuvo perkeltas į šį puslapį. Serveris jau patikrino parašą prieš atidarant šį puslapį.",
    notReadable: "Kodo perskaityti negalima",
    doNotPay: "Nemokėkite. Skenuokite tik gyvą kodą kiosko ekrane.",
    notComplete: "Kodas nėra pilnas",
    wrongFormat: "Kodas nėra laukiamo formato",
    noCrypto: "Ši naršyklė negali atlikti patikros čia; atidarykite puslapį per https ir bandykite dar kartą. Serveris jau patikrino parašą prieš atidarant šį puslapį.",
    noKey: "Viešasis raktas nėra įterptas šiame puslapyje. Serveris jau patikrino parašą prieš atidarant šį puslapį.",
    valid: "Patikra naršyklėje: parašas galioja (patariamoji)",
    validNote: "Patikrinta šiame įrenginyje be užklausos serveriui. Serveris patikrino parašą pirmas; vis tiek patikrinkite, ar organizacija, suma ir aprašymas atitinka kioską.",
    mismatch: "Parašas neatitinka",
    couldNotCheck: "Parašo patikrinti nepavyko"
  } : {
    couldNotRun: "Browser check could not run (advisory)",
    notCarried: "The code address was not carried into this page. The server already verified the signature before this page opened.",
    notReadable: "The code is not readable",
    doNotPay: "Do not pay. Only scan a live code shown on the kiosk screen.",
    notComplete: "The code is not complete",
    wrongFormat: "The code is not in the expected format",
    noCrypto: "This browser cannot run the check here; open the page over https to try it. The server already verified the signature before this page opened.",
    noKey: "The public key is not embedded on this page. The server already verified the signature before this page opened.",
    valid: "Browser check: signature valid (advisory)",
    validNote: "Checked on this device with no server request. The server verified the signature first; still check the organisation, amount and description above match the kiosk.",
    mismatch: "The signature does not match",
    couldNotCheck: "The signature could not be checked"
  };

  var keysEl = document.getElementById("keys");
  var configEl = document.getElementById("config");
  var icon = document.getElementById("pay-check-icon");
  var title = document.getElementById("pay-check-title");
  var sub = document.getElementById("pay-check-sub");

  var keys = JSON.parse((keysEl && keysEl.textContent) || "{}");
  var config = JSON.parse((configEl && configEl.textContent) || "{}");

  // Show the check state, and block Pay when the check fails.
  function setState(state, heading, note) {
    panel.setAttribute("data-state", state);
    icon.textContent = state === "ok" ? "\u2713" : state === "bad" ? "!" : "·";
    title.textContent = heading;
    sub.textContent = note;
    /* A failed check must not sit next to a live Pay button saying the
     * opposite: block Pay on this device. "This is not mine" stays
     * available, because cancelling is the safe way out. A check that
     * merely could not run ("warn") stays advisory and blocks nothing. */
    if (state === "bad") {
      var payButton = document.getElementById("paybutton");
      if (payButton) {
        payButton.disabled = true;
        payButton.setAttribute("data-browser-blocked", "1");
      }
    }
  }

  // Decode a base64url string into bytes.
  function b64urlToBytes(text) {
    var pad = "=".repeat((4 - (text.length % 4)) % 4);
    var raw = atob((text + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // Read the payment address from the #u= part of the URL.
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
    setState("warn", T.couldNotRun, T.notCarried);
    return;
  }

  var token = "";
  try {
    token = new URL(address).pathname.replace(/^\/pay\//, "");
  } catch (e) {
    setState("bad", T.notReadable, T.doNotPay);
    return;
  }
  var dot = token.lastIndexOf(".");
  if (dot < 1) {
    setState("bad", T.notComplete, T.doNotPay);
    return;
  }

  var payloadBytes, signature, payload, parts;
  try {
    payloadBytes = b64urlToBytes(token.slice(0, dot));
    signature = b64urlToBytes(token.slice(dot + 1));
    payload = new TextDecoder("utf-8").decode(payloadBytes);
    parts = payload.split("|");
  } catch (e) {
    setState("bad", T.notReadable, T.doNotPay);
    return;
  }
  if (signature.length !== 64 || parts.length !== 9 || parts[0] !== "v1") {
    setState("bad", T.wrongFormat, T.doNotPay);
    return;
  }

  if (!window.crypto || !window.crypto.subtle) {
    setState("warn", T.couldNotRun, T.noCrypto);
    return;
  }

  var jwk = keys[parts[8]];
  if (!jwk) {
    setState("warn", T.couldNotRun, T.noKey);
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
        setState("ok", T.valid, T.validNote);
      } else {
        setState("bad", T.mismatch, T.doNotPay);
      }
    })
    .catch(function () {
      setState("bad", T.couldNotCheck, T.doNotPay);
    });
})();
