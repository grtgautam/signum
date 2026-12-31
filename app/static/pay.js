/* Phone pay surface helpers: the real session countdown, the pay/cancel
 * double-submit lock, receipt save/print + share, copy-reference buttons,
 * and carrying the kiosk language to this phone.
 *
 * Language carry, without touching the signed code or the payment
 * backend: the kiosk QR address carries an unsigned ?lang=lt display
 * hint, which arrives here inside the #u= fragment. If this page opened
 * in English, it reloads itself once as ?lang=lt keeping the fragment.
 * The chosen language is then kept in sessionStorage for this tab only,
 * so the receipt/declined/cancelled pages that follow a submit (whose
 * redirect carries no language) open in the same language. Only the
 * word "lt" is ever carried — never a plate, reference or session value.
 * Without JavaScript the EN/LT toggle in the header still works.
 *
 * No inline event handlers: the CSP allows scripts from this origin only.
 * Every helper fails softly so the plain page still works without it; the
 * server stays the authority on expiry, pay and cancel either way.
 */
(function () {
  "use strict";

  var LANG_STORE = "signum-lang";
  var pageLang = document.documentElement.lang === "lt" ? "lt" : "en";
  var STR = {
    en: {
      lessThan30: "Less than 30 seconds left. Pay now, or go back to the kiosk screen and get a new code.",
      timeUp: "Time is up. This code can no longer be paid — go back to the kiosk screen and get a new code.",
      paying: "Paying…",
      cancelling: "Cancelling…",
      cancelConfirm: "Cancel this payment? No money will be taken, and the kiosk will need a new code.",
      receiptTitle: "Payment receipt",
      shared: "Receipt shared.",
      receiptCopied: "Receipt copied. Paste it where you want to keep it.",
      shareUnavailable: "Sharing is not available here. Use Save / print receipt instead.",
      refCopied: "Payment code copied.",
      copyUnavailable: "Copy is not available here. Keep the payment code on this page."
    },
    lt: {
      lessThan30: "Liko mažiau nei 30 sekundžių. Mokėkite dabar arba grįžkite prie kiosko ekrano ir gaukite naują kodą.",
      timeUp: "Laikas baigėsi. Šio kodo nebegalima apmokėti — grįžkite prie kiosko ekrano ir gaukite naują kodą.",
      paying: "Mokama…",
      cancelling: "Atšaukiama…",
      cancelConfirm: "Atšaukti šį mokėjimą? Pinigai nebus paimti, o kioskui reikės naujo kodo.",
      receiptTitle: "Mokėjimo kvitas",
      shared: "Kvitas bendrintas.",
      receiptCopied: "Kvitas nukopijuotas. Įklijuokite jį ten, kur norite išsaugoti.",
      shareUnavailable: "Dalytis čia negalima. Vietoj to naudokite „Išsaugoti / spausdinti kvitą“.",
      refCopied: "Mokėjimo kodas nukopijuotas.",
      copyUnavailable: "Kopijuoti čia negalima. Išsaugokite mokėjimo kodą šiame puslapyje."
    }
  };
  var t = STR[pageLang];

  /* --- language carry (see header comment) --- */
  // Read the language saved for this tab, or null.
  function storedLang() {
    try { return sessionStorage.getItem(LANG_STORE); } catch (e) { return null; }
  }
  // Save the language for this tab only.
  function rememberLang(lang) {
    try { sessionStorage.setItem(LANG_STORE, lang); } catch (e) { /* private mode */ }
  }
  // Reload this page as Lithuanian, keeping its query string and fragment.
  function reloadAsLt() {
    var url = new URL(window.location.href);
    url.searchParams.set("lang", "lt");
    window.location.replace(url.pathname + url.search + url.hash);
  }
  (function carryLanguage() {
    var params = new URLSearchParams(window.location.search);
    var explicit = params.get("lang");
    if (explicit === "lt" || explicit === "en") {
      rememberLang(explicit);
      return;
    }
    if (pageLang === "lt") { rememberLang("lt"); return; }
    /* From the kiosk: the scanned address in the fragment says lt. */
    var hash = window.location.hash || "";
    if (hash.indexOf("#u=") === 0) {
      try {
        var address = new URL(decodeURIComponent(hash.slice(3)));
        if (address.searchParams.get("lang") === "lt") {
          rememberLang("lt");
          reloadAsLt();
          return;
        }
      } catch (e) { /* not a readable address: fall through */ }
    }
    /* After a submit: this tab already chose lt on the pay form. */
    if (storedLang() === "lt") reloadAsLt();
  })();

  /* Countdown from the server-side session expiry. The page carries the
   * seconds the server said were left when it rendered, so reloading can
   * never restart the clock, and the deadline is measured on the monotonic
   * clock so a wrong phone clock cannot stretch or shrink it. At zero the
   * Pay and cancel controls are disabled: the session they would act on
   * no longer exists, and the server would refuse them anyway. */
  var countdown = document.getElementById("countdown");
  if (countdown) {
    var remaining = parseInt(countdown.getAttribute("data-seconds") || "0", 10);
    if (isNaN(remaining) || remaining < 0) remaining = 0;
    var deadline = performance.now() + remaining * 1000;
    var warning = document.getElementById("countdown-warning");
    var warned = false;
    var timer = null;

    // Disable Pay and Cancel when the session has no time left.
    var lockControls = function () {
      ["paybutton", "cancelbutton"].forEach(function (id) {
        var button = document.getElementById(id);
        if (button) button.disabled = true;
      });
    };

    // Draw the remaining time and show the 30-second warning.
    var render = function () {
      var left = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
      var minutes = Math.floor(left / 60);
      var seconds = String(left % 60).padStart(2, "0");
      countdown.textContent = minutes + ":" + seconds;
      if (left <= 30 && left > 0 && !warned && warning) {
        warned = true;
        warning.textContent = t.lessThan30;
      }
      if (left <= 0) {
        if (timer) clearInterval(timer);
        countdown.textContent = "0:00";
        lockControls();
        if (warning) warning.textContent = t.timeUp;
      }
    };
    render();
    if (remaining > 0) timer = setInterval(render, 250);
  }

  /* One decision, once: submitting pay locks cancel and the other way
   * round, so a double tap cannot race a payment against a cancellation.
   * (The server also lets exactly one of them win; this keeps the phone
   * from asking twice.) Cancelling asks once first, because it kills
   * the code for everyone.
   *
   * If Pay has been tapped and no answer comes back, the outcome is
   * unknown — not failed. After a few seconds the page says so plainly:
   * do not pay again, do not close yet, keep the reference. */
  var payForm = document.querySelector("form[data-payform]");
  var cancelForm = document.querySelector("form[data-cancelform]");
  var decided = false;
  // Disable both buttons and change the text of the one that was pressed.
  var lockBoth = function (text, keepId) {
    ["paybutton", "cancelbutton"].forEach(function (id) {
      var button = document.getElementById(id);
      if (!button) return;
      button.disabled = true;
      if (id === keepId && text) button.textContent = text;
    });
  };
  if (payForm) {
    payForm.addEventListener("submit", function (event) {
      if (decided) { event.preventDefault(); return; }
      decided = true;
      lockBoth(t.paying, "paybutton");
      var unknown = document.getElementById("pay-unknown");
      if (unknown) {
        setTimeout(function () { unknown.hidden = false; }, 6000);
      }
    });
  }
  if (cancelForm) {
    cancelForm.addEventListener("submit", function (event) {
      if (decided) { event.preventDefault(); return; }
      if (!window.confirm(t.cancelConfirm)) {
        event.preventDefault();
        return;
      }
      decided = true;
      lockBoth(t.cancelling, "cancelbutton");
    });
  }

  /* Copy-reference buttons on receipt / declined / cancelled. The value
   * is the reference printed on the page; nothing else is copied. */
  Array.prototype.forEach.call(document.querySelectorAll("[data-copy]"), function (button) {
    button.addEventListener("click", function () {
      var text = button.getAttribute("data-copy") || "";
      var status = document.querySelector("[data-copy-status], [data-share-status]");
      var say = function (message) { if (status) status.textContent = message; };
      if (navigator.clipboard && text) {
        navigator.clipboard.writeText(text).then(
          function () { say(t.refCopied); },
          function () { say(t.copyUnavailable); }
        );
        return;
      }
      say(t.copyUnavailable);
    });
  });

  /* Receipt: save/print is the browser's own print dialog (which is also
   * "save as PDF" on phones). Share sends the receipt text only — never
   * this page's address, which carries the short-lived receipt token. */
  Array.prototype.forEach.call(document.querySelectorAll("[data-print]"), function (button) {
    button.addEventListener("click", function () { window.print(); });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-share]"), function (button) {
    button.addEventListener("click", function () {
      var text = button.getAttribute("data-share-text") || "";
      var title = button.getAttribute("data-share-title") || t.receiptTitle;
      var status = document.querySelector("[data-share-status]");
      var say = function (message) { if (status) status.textContent = message; };
      if (navigator.share) {
        navigator.share({ title: title, text: text }).then(
          function () { say(t.shared); },
          function () { /* the customer closed the share sheet: say nothing */ }
        );
        return;
      }
      if (navigator.clipboard && text) {
        navigator.clipboard.writeText(text).then(
          function () { say(t.receiptCopied); },
          function () { say(t.shareUnavailable); }
        );
        return;
      }
      say(t.shareUnavailable);
    });
  });
})();
