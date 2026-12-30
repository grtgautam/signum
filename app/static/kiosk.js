/* Kiosk browser page (FR-01 to FR-04, FR-25, FR-26, FR-32, FR-33).
 *
 * The credential lives in sessionStorage for this tab only: the kiosk API takes
 * an Authorization header, not a cookie, so a stray browser session cannot act
 * as a kiosk.
 *
 * One step at a time, never everything at once. Inside "choose" the
 * customer sees exactly one of: Details (plate/order/table, only when
 * this kiosk asks for one; Continue stays disabled until the value is
 * valid, and no amount is visible), Amount (details as a summary with
 * Edit, then presets and/or the amount keypad; no context keyboard),
 * or Confirm (fixed price: summary + the one amount). Then "code"
 * shows one live code (Scan, then Done) and comes back to the first
 * step when the customer is done. Back/Edit keep every typed value.
 * The server checks every amount again; this file only decides what is shown.
 *
 * Staff can change a kiosk while its screen is open, so the screen refetches
 * /kiosk/api/me every time it returns to the amount list, again before a
 * code is asked for (fixed, preset and keypad paths alike), and as an idle
 * heartbeat about every 30 seconds. A failed refetch keeps the last known
 * config; the server still decides on issue, and a context rejection
 * refetches and rerenders before showing its error. The heartbeat also
 * takes a disabled kiosk out of service and brings it back when it is
 * active again, without interrupting a live code or wiping what the
 * customer has typed. Errors on the amount list are shown on the amount
 * list, the buttons lock while a code is being created, and a poll that
 * cannot reach the server says the payment state is unknown instead of
 * calling the code expired.
 *
 * Details first, then amount, then one confirm: a preset tap only
 * selects the amount, the sticky "Show QR code" bar (amount +
 * plate/order/table summary, disabled until an amount is chosen) is
 * the only button that issues, on the fixed, preset and keypad paths
 * alike. "Try again" exists only on a declined/expired code; a lost
 * connection offers Reconnect under the action bar instead. One
 * short never-pay-from-a-photo line plus a Safety & privacy link sit
 * in the card footer; no repeated disclaimer blocks. The plate/order/table is typed on a big touch keyboard (plate
 * ABC|123 with auto-switch after three letters, numeric pad for order
 * and table, A-Z/0-9 for custom), never the OS keyboard. Once scanned
 * the QR and countdown hide ("Finish on your phone"); a decline or
 * expiry offers Try again with the same details kept, while Next
 * customer and the paid Done clear everything. A payment cancelled on
 * the phone, or whose phone session timed out, is terminal too: no Try
 * again, the plate/order clears at once, and the screen resets itself.
 *
 * Privacy on a shared screen: a finished code returns to the amount list
 * by itself, about 13 seconds after a payment and about 20 seconds after
 * a decline, expiry, cancel or session timeout, clearing the plate or
 * order it showed, and a typed value or keypad amount left alone on the
 * amount list is cleared after
 * 60 seconds. The next customer is never prefilled with the last one's
 * plate, amount or reason.
 */
(function () {
  "use strict";

  var STORE = "kiosk-credential";
  var CIRCUMFERENCE = 2 * Math.PI * 54;
  var IDLE_CLEAR_MS = 60000;

  // Read the saved kiosk credential for this tab only.
  function credential() {
    try {
      return JSON.parse(sessionStorage.getItem(STORE) || "null");
    } catch (e) {
      return null;
    }
  }

  // Build the Authorization header value for the kiosk API.
  function authHeader() {
    var c = credential();
    return c ? "Kiosk " + c.id + ":" + c.secret : "";
  }

  // JSON POST helper. Always resolves with {ok, status, data}.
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

  // GET helper with the same {ok, status, data} result shape.
  function get(url, headers) {
    return fetch(url, { headers: headers || {} }).then(function (response) {
      return response.json().then(function (data) {
        return { ok: response.ok, status: response.status, data: data };
      });
    });
  }


  /* Built-in EN/LT strings for the whole customer screen. The language
   * comes from ?lang= on this page (the toggle links); no third-party
   * translator script ever reads the plate, order or amount typed here.
   * Staff-entered labels (presets, fixed label, custom context label)
   * are shown exactly as staff wrote them. */
  var LANG = document.documentElement.lang === "lt" ? "lt" : "en";
  var STR = {
    en: {
      loading: "Loading…", loadingAmounts: "Loading the amounts…",
      creating: "Creating your code…", showQr: "Show QR code",
      headingAmount: "Amount to pay",
      headingChoose: "What would you like to pay for?",
      headingChooseAmount: "Choose amount",
      headingEnterAmount: "Enter amount",
      headingConfirm: "Check the amount",
      continueStep: "Continue", editStep: "Edit", reconnect: "Reconnect",
      stepDetails: "Details", stepAmount: "Amount", stepConfirm: "Confirm",
      stepScan: "Scan", stepDone: "Done",
      hintContextThenAmount: "Then choose the amount.",
      hintContextThenConfirm: "Then check the amount.",
      hintContextThenAmountPrint: "Enter the print job name or code, then choose the amount.",
      hintContextThenConfirmPrint: "Enter the print job name or code, then check the amount.",
      summaryChooseAmount: "Choose an amount",
      summaryEnterAmount: "Enter an amount",
      summaryEnterReason: "Enter what it is for",
      headingParking: "Pay for parking", headingOrder: "Pay for your order",
      headingTable: "Pay for your table", headingPrint: "Pay for printing",
      headingPayHere: "Pay here",
      privacyCar: "Used only to match this payment to your car.",
      privacyOrder: "Used only to match this payment to your order.",
      privacyTable: "Used only to match this payment to your table.",
      privacyPrint: "Used only to match this payment to your print job.",
      privacyGeneric: "Used only to match this payment.",
      plateLookalikes: "Check look-alikes: letter O is not number 0, letter I is not number 1.",
      labelPlate: "Vehicle plate", labelOrder: "Order number",
      labelTable: "Table number", labelReference: "Reference",
      promptPlate: "Enter your vehicle plate",
      promptOrder: "Enter your order number",
      promptTable: "Enter your table number",
      promptPrint: "Enter the short print job name or code",
      promptGeneric: "Enter the reference",
      enterFirst: "{prompt} first.",
      hintFixedContext: "{prompt}, then show your code.",
      hintFixedCheck: "Check the amount, then show your code.",
      hintTapContext: "{prompt} and tap an amount, then show your code.",
      hintTapAmount: "Tap an amount, or choose another amount.",
      hintTapPresetOnly: "Tap an amount, then show your code.",
      hintChooseOther: "Choose another amount to show your code.",
      hintEnterAmount: "Enter the amount, then show the code.",
      hintEdit: "Check the details, then show a new code.",
      anotherAmount: "Another amount", enterYourself: "Enter it yourself",
      orEnterAmount: "Or enter your own amount",
      presetOnly: "This kiosk only accepts the ready-made amounts.",
      clearAll: "Clear all", deleteChar: "Delete the last character",
      deleteDigit: "Delete the last digit",
      plateToggle: "Plate letters or numbers",
      problemPlate: "Enter a full plate with letters and numbers, for example AB 123 CD.",
      problemOrder: "The order number is 1 to 6 digits, for example 0042.",
      problemTable: "The table number is 1 to 3 digits, for example 7.",
      problemCustom: "Use up to 20 letters, numbers or hyphens, for example A-12.",
      problemPrint: "Use the short print job name or code, up to 20 letters, numbers or hyphens, for example P-042.",
      hintPrintJob: "Type the short print job name or code from your print job slip, for example P-042. Up to 20 letters, numbers or hyphens.",
      hintCustom: "Type the reference from your slip or receipt, for example A-12. Up to 20 letters, numbers or hyphens.",
      connectionLost: "Connection lost. This kiosk will keep trying to reconnect.",
      outOfService: "This kiosk is out of service",
      genericProblem: "Something went wrong. Start again.",
      setupIncomplete: "Account setup is not complete",
      setupIncompleteHint: "Finish two-factor authentication setup in the dashboard. This screen will continue on its own.",
      fixedNow: "This kiosk now charges a fixed amount. Confirm it to show your code.",
      chooseAmount: "Choose an amount to show your code.",
      amountsChanged: "The amounts changed. Choose again.",
      maxAmount: "This kiosk takes at most {amount}.",
      checkValue: "Check the value and try again.",
      couldNotCreate: "Could not create a code.",
      couldNotReach: "Could not reach the server. Check the connection and try again.",
      couldNotConnect: "Could not connect.",
      couldNotReachShort: "Could not reach the server.",
      duplicateLive: "A live code for this plate, order or table already exists at this location{ref}. It may already be open on a phone, or someone may be splitting the bill.\n\nIssue another code anyway?",
      duplicateRef: " (reference {ref})",
      duplicateNoNew: "No new code was issued. The existing code is still live.",
      enterAmountFirst: "Enter an amount first.",
      sayWhatFor: "Say what you are paying for.",
      centsHint: "Type cents: 500 = 5.00 EUR.",
      maxHint: "Maximum {amount}.",
      waiting: "● Waiting for payment",
      scannedStatus: "Code scanned · finish on your phone",
      finishPhone: "Finish on your phone. Do not scan again.",
      finishPhoneStaff: "If you cannot finish on your phone, keep reference {ref} and check the kiosk screen.",
      offlineStatus: "Connection lost — do not pay again",
      offlineNote: "Connection lost. We do not know yet if this payment went through. Do not pay again — we are reconnecting to check. If this does not clear, keep reference {ref} and check the kiosk screen.",
      paidStatus: "Payment received",
      paidThanks: "Thank you. This screen clears itself for the next customer.",
      done: "Done",
      declinedStatus: "Payment declined",
      declinedNote: "Payment declined. No money was taken. Try again with the same details, edit the details, or press “Next customer” to clear the screen.",
      expiredStatus: "Code expired",
      expiredNote: "No money was taken. Try again with the same details, edit the details, or press “Next customer” to clear the screen.",
      cancelledStatus: "Payment cancelled",
      cancelledNote: "Payment cancelled on the phone. No money was taken. This screen clears itself for the next customer.",
      timeoutStatus: "Payment session timed out",
      timeoutNote: "The time to pay on the phone ran out. No money was taken. This screen clears itself for the next customer.",
      nextCustomer: "Next customer", tryAgain: "Try again",
      editDetails: "Edit details", backAmounts: "Back to the amounts",
      codeNotShown: "The code could not be shown",
      codeNotShownNote: "The code could not be shown. Press “Back to the amounts” to cancel it and try again.",
      couldNotReachRetry: "Could not reach the server. Check the connection and try again. Retrying cannot issue a second code for this attempt.",
      alreadyStarted: "This payment has already started. Do not pay again — finish on your phone.",
      couldNotCancel: "This code could not be cancelled. It is still live — press Back again.",
      cancelConnectionLost: "Connection lost. This code is still live — do not leave it. Press Back again to cancel it.",
      reference: "Reference", scanLine: "Scan with your phone camera",
      qrAlt: "Payment code for {amount}"
    },
    lt: {
      loading: "Kraunama…", loadingAmounts: "Kraunamos sumos…",
      creating: "Kuriamas jūsų kodas…", showQr: "Rodyti QR kodą",
      headingAmount: "Mokama suma",
      headingChoose: "Už ką norėtumėte sumokėti?",
      headingChooseAmount: "Pasirinkite sumą",
      headingEnterAmount: "Įveskite sumą",
      headingConfirm: "Patikrinkite sumą",
      continueStep: "Tęsti", editStep: "Keisti",
      reconnect: "Prisijungti dar kartą",
      stepDetails: "Duomenys", stepAmount: "Suma", stepConfirm: "Patvirtinkite",
      stepScan: "Skenuoti", stepDone: "Baigta",
      hintContextThenAmount: "Tada pasirinkite sumą.",
      hintContextThenConfirm: "Tada patikrinkite sumą.",
      hintContextThenAmountPrint: "Įveskite spaudos darbo pavadinimą arba kodą, tada pasirinkite sumą.",
      hintContextThenConfirmPrint: "Įveskite spaudos darbo pavadinimą arba kodą, tada patikrinkite sumą.",
      summaryChooseAmount: "Pasirinkite sumą",
      summaryEnterAmount: "Įveskite sumą",
      summaryEnterReason: "Nurodykite, už ką mokate",
      headingParking: "Mokėkite už stovėjimą", headingOrder: "Mokėkite už savo užsakymą",
      headingTable: "Mokėkite už savo staliuką", headingPrint: "Mokėkite už spausdinimą",
      headingPayHere: "Mokėkite čia",
      privacyCar: "Naudojama tik šiam mokėjimui susieti su jūsų automobiliu.",
      privacyOrder: "Naudojama tik šiam mokėjimui susieti su jūsų užsakymu.",
      privacyTable: "Naudojama tik šiam mokėjimui susieti su jūsų staliuku.",
      privacyPrint: "Naudojama tik šiam mokėjimui susieti su jūsų spaudos darbu.",
      privacyGeneric: "Naudojama tik šiam mokėjimui susieti.",
      plateLookalikes: "Patikrinkite panašius ženklus: raidė O nėra skaičius 0, raidė I nėra skaičius 1.",
      labelPlate: "Transporto priemonės numeris", labelOrder: "Užsakymo numeris",
      labelTable: "Staliuko numeris", labelReference: "Nuoroda",
      promptPlate: "Įveskite savo transporto priemonės numerį",
      promptOrder: "Įveskite savo užsakymo numerį",
      promptTable: "Įveskite savo staliuko numerį",
      promptPrint: "Įveskite trumpą spaudos darbo pavadinimą arba kodą",
      promptGeneric: "Įveskite nuorodą",
      enterFirst: "Pirmiausia {prompt}.",
      hintFixedContext: "{prompt}, tada parodykite kodą.",
      hintFixedCheck: "Patikrinkite sumą, tada parodykite kodą.",
      hintTapContext: "{prompt} ir spustelėkite sumą, tada parodykite kodą.",
      hintTapAmount: "Spustelėkite sumą arba pasirinkite kitą sumą.",
      hintTapPresetOnly: "Spustelėkite sumą, tada parodykite kodą.",
      hintChooseOther: "Pasirinkite kitą sumą, kad parodytumėte kodą.",
      hintEnterAmount: "Įveskite sumą, tada parodykite kodą.",
      hintEdit: "Patikrinkite duomenis, tada parodykite naują kodą.",
      anotherAmount: "Kita suma", enterYourself: "Įveskite patys",
      orEnterAmount: "Arba įveskite savo sumą",
      presetOnly: "Šiame kioske galima rinktis tik paruoštas sumas.",
      clearAll: "Išvalyti viską", deleteChar: "Ištrinti paskutinį simbolį",
      deleteDigit: "Ištrinti paskutinį skaitmenį",
      plateToggle: "Numerio raidės ar skaitmenys",
      problemPlate: "Įveskite pilną numerį raidėmis ir skaitmenimis, pavyzdžiui, AB 123 CD.",
      problemOrder: "Užsakymo numeris yra 1–6 skaitmenys, pavyzdžiui, 0042.",
      problemTable: "Staliuko numeris yra 1–3 skaitmenys, pavyzdžiui, 7.",
      problemCustom: "Naudokite iki 20 raidžių, skaitmenų ar brūkšnelių, pavyzdžiui, A-12.",
      problemPrint: "Naudokite trumpą spaudos darbo pavadinimą arba kodą iki 20 raidžių, skaitmenų ar brūkšnelių, pavyzdžiui, P-042.",
      hintPrintJob: "Įveskite trumpą spaudos darbo pavadinimą arba kodą iš spaudos lapelio, pavyzdžiui, P-042. Iki 20 raidžių, skaitmenų ar brūkšnelių.",
      hintCustom: "Įveskite nuorodą iš lapelio ar kvito, pavyzdžiui, A-12. Iki 20 raidžių, skaitmenų ar brūkšnelių.",
      connectionLost: "Ryšys nutrūko. Šis kioskas bandys prisijungti dar kartą.",
      outOfService: "Šis kioskas neveikia",
      genericProblem: "Kažkas nepavyko. Pradėkite iš naujo.",
      setupIncomplete: "Paskyros nustatymas nebaigtas",
      setupIncompleteHint: "Užbaikite dviejų veiksnių autentifikavimo nustatymą valdymo skydelyje. Šis ekranas tęs darbą pats.",
      fixedNow: "Šis kioskas dabar ima fiksuotą sumą. Patvirtinkite ją, kad parodytumėte kodą.",
      chooseAmount: "Pasirinkite sumą, kad parodytumėte kodą.",
      amountsChanged: "Sumos pasikeitė. Pasirinkite dar kartą.",
      maxAmount: "Šis kioskas priima daugiausia {amount}.",
      checkValue: "Patikrinkite reikšmę ir bandykite dar kartą.",
      couldNotCreate: "Kodo sukurti nepavyko.",
      couldNotReach: "Serverio pasiekti nepavyko. Patikrinkite ryšį ir bandykite dar kartą.",
      couldNotConnect: "Prisijungti nepavyko.",
      couldNotReachShort: "Serverio pasiekti nepavyko.",
      duplicateLive: "Šioje vietoje jau yra galiojantis kodas šiam numeriui, užsakymui ar staliukui{ref}. Jis gali būti jau atidarytas telefone arba kas nors dalijasi sąskaitą.\n\nVis tiek sukurti kitą kodą?",
      duplicateRef: " (nuoroda {ref})",
      duplicateNoNew: "Naujas kodas nebuvo sukurtas. Esamas kodas vis dar galioja.",
      enterAmountFirst: "Pirmiausia įveskite sumą.",
      sayWhatFor: "Nurodykite, už ką mokate.",
      centsHint: "Įveskite centus: 500 = 5.00 EUR.",
      maxHint: "Daugiausia {amount}.",
      waiting: "● Laukiama mokėjimo",
      scannedStatus: "Kodas nuskenuotas · baikite telefone",
      finishPhone: "Baikite telefone. Neskenuokite dar kartą.",
      finishPhoneStaff: "Jei telefone baigti negalite, išsaugokite nuorodą {ref} ir patikrinkite kiosko ekraną.",
      offlineStatus: "Ryšys nutrūko — nemokėkite dar kartą",
      offlineNote: "Ryšys nutrūko. Dar nežinome, ar mokėjimas pavyko. Nemokėkite dar kartą — jungiamės iš naujo patikrinti. Jei tai nesibaigia, išsaugokite nuorodą {ref} ir patikrinkite kiosko ekraną.",
      paidStatus: "Mokėjimas gautas",
      paidThanks: "Ačiū. Šis ekranas išsivalys kitam klientui.",
      done: "Baigta",
      declinedStatus: "Mokėjimas atmestas",
      declinedNote: "Mokėjimas atmestas. Pinigai nebuvo paimti. Bandykite dar kartą su tais pačiais duomenimis, keiskite duomenis arba spustelėkite „Kitas klientas“, kad išvalytumėte ekraną.",
      expiredStatus: "Kodo galiojimas baigėsi",
      expiredNote: "Pinigai nebuvo paimti. Bandykite dar kartą su tais pačiais duomenimis, keiskite duomenis arba spustelėkite „Kitas klientas“, kad išvalytumėte ekraną.",
      cancelledStatus: "Mokėjimas atšauktas",
      cancelledNote: "Mokėjimas atšauktas telefone. Pinigai nebuvo paimti. Šis ekranas išsivalys kitam klientui.",
      timeoutStatus: "Mokėjimo sesijos laikas baigėsi",
      timeoutNote: "Laikas mokėti telefone baigėsi. Pinigai nebuvo paimti. Šis ekranas išsivalys kitam klientui.",
      nextCustomer: "Kitas klientas", tryAgain: "Bandyti dar kartą",
      editDetails: "Keisti duomenis", backAmounts: "Grįžti prie sumų",
      codeNotShown: "Kodo parodyti nepavyko",
      codeNotShownNote: "Kodo parodyti nepavyko. Spustelėkite „Grįžti prie sumų“, kad jį atšauktumėte, ir bandykite dar kartą.",
      couldNotReachRetry: "Serverio pasiekti nepavyko. Patikrinkite ryšį ir bandykite dar kartą. Bandant dar kartą antras kodas šiam bandymui nebus sukurtas.",
      alreadyStarted: "Šis mokėjimas jau prasidėjo. Nemokėkite dar kartą — baikite telefone.",
      couldNotCancel: "Šio kodo atšaukti nepavyko. Jis vis dar galioja — spustelėkite „Atgal“ dar kartą.",
      cancelConnectionLost: "Ryšys nutrūko. Šis kodas vis dar galioja — nepalikite jo. Spustelėkite „Atgal“ dar kartą, kad jį atšauktumėte.",
      reference: "Nuoroda", scanLine: "Skenuokite telefono kamera",
      qrAlt: "Mokėjimo kodas: {amount}"
    }
  };
  // Look up a screen string in the page language, with English as fallback.
  function t(key) { return STR[LANG][key] || STR.en[key] || key; }
  // Fill {name} placeholders in a screen string.
  function fmt(key, vars) {
    var text = t(key);
    Object.keys(vars || {}).forEach(function (name) {
      text = text.split("{" + name + "}").join(vars[name]);
    });
    return text;
  }
  /* Server error lines are English; the known ones are shown in the
   * screen language, anything unknown becomes a plain start-again
   * line instead of English the customer may not read. */
  var SERVER_LT = {
    "Enter your vehicle plate first.": "Pirmiausia įveskite savo transporto priemonės numerį.",
    "Enter your order number first.": "Pirmiausia įveskite savo užsakymo numerį.",
    "Enter your table number first.": "Pirmiausia įveskite savo staliuko numerį.",
    "Enter the plate with letters and numbers only, for example ABC 123.": STR.lt.problemPlate,
    "The order number is 1 to 6 digits, for example 0042.": STR.lt.problemOrder,
    "The table number is 1 to 3 digits, for example 7.": STR.lt.problemTable,
    "This kiosk is not set up correctly. It cannot take payments.": "Šis kioskas nustatytas neteisingai. Jis negali priimti mokėjimų.",
    "This kiosk charges a fixed amount.": "Šis kioskas ima fiksuotą sumą.",
    "The amount is above the maximum for this kiosk.": "Suma viršija šio kiosko didžiausią sumą.",
    "Too many codes. Wait a minute.": "Per daug kodų. Palaukite minutę.",
    "This kiosk is not active.": "Šis kioskas neveikia.",
    "This shop is closed.": "Ši parduotuvė uždaryta.",
    "This location is inactive.": "Ši vieta neveikia.",
    "This organisation is suspended.": "Ši organizacija sustabdyta.",
    "Organisation setup is not complete. Sign in to the dashboard and finish two-factor authentication setup first.": "Organizacijos nustatymas nebaigtas. Prisijunkite prie valdymo skydelio ir pirmiausia užbaikite dviejų veiksnių autentifikavimo nustatymą.",
    "The amount must be between 0.01 and 999999.99.": "Suma turi būti nuo 0.01 iki 999999.99."
  };
  // Show a server error in Lithuanian on an LT screen; unknown text gets a plain line.
  function serverText(message) {
    if (!message) return "";
    if (LANG !== "lt") return message;
    if (SERVER_LT[message]) return SERVER_LT[message];
    if (/^That .+ does not look right\./.test(message)) {
      return "Tai atrodo neteisingai. Patikrinkite ir bandykite dar kartą.";
    }
    if (/^Enter your .+ first\.$/.test(message)) {
      return "Pirmiausia įveskite reikiamus duomenis.";
    }
    if (/is up to 20 letters/.test(message)) return STR.lt.problemCustom;
    return "Nepavyko. Pradėkite iš naujo.";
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
        kiosk_id: connectForm.elements.namedItem("kiosk_ref").value.trim(),
        secret: connectForm.elements.namedItem("kiosk_key").value.trim()
      }).then(function (result) {
        if (!result.ok) {
          error.textContent = serverText(result.data.error) || t("couldNotConnect");
          button.disabled = false;
          button.classList.remove("is-loading");
          return;
        }
        sessionStorage.setItem(STORE, JSON.stringify({
          id: connectForm.elements.namedItem("kiosk_ref").value.trim(),
          secret: connectForm.elements.namedItem("kiosk_key").value.trim()
        }));
        window.location.replace("/kiosk/screen");
      }).catch(function () {
        error.textContent = t("couldNotReachShort");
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
  var reasonWrap = document.getElementById("reason-wrap");
  var keypadBack = document.getElementById("keypad-back");
  var showBar = document.getElementById("show-code-bar");
  var showSummary = document.getElementById("show-code-summary");
  var showCodeBtn = document.getElementById("show-code");
  var contextWrap = document.getElementById("context-wrap");
  var contextLabel = document.getElementById("context-label");
  var contextInput = document.getElementById("context-value");
  var contextHint = document.getElementById("context-hint");
  var contextError = document.getElementById("context-error");
  var contextKeys = document.getElementById("context-keys");
  var contextPrivacy = document.getElementById("context-privacy");
  var paidCheck = document.getElementById("paid-check");
  var codeSummary = document.getElementById("code-summary");
  var tryAgainBtn = document.getElementById("try-again");
  var codeContext = document.getElementById("code-context");
  var shopEl = document.getElementById("kiosk-shop");
  var choiceError = document.getElementById("choice-error");
  var editBtn = document.getElementById("edit-details");
  var retryBtn = document.getElementById("kiosk-retry");
  var codeHeading = document.getElementById("code-heading");
  var keypadHint = document.getElementById("keypad-hint");
  var contextSummary = document.getElementById("context-summary");
  var contextSummaryTextEl = document.getElementById("context-summary-text");
  var contextEditBtn = document.getElementById("context-edit");
  var continueBar = document.getElementById("context-continue-bar");
  var continueBtn = document.getElementById("context-continue");
  var stepScroll = document.getElementById("step-scroll");

  var me = null;
  var current = null;
  var ttl = 90;
  var pollTimer = null;
  var resetTimer = null;
  var idleTimer = null;
  var refreshPromise = null;
  var phaseGeneration = 0;
  var finished = false;
  var cents = 0;
  var creating = false;
  var pollFailures = 0;
  var offline = false;
  var outOfService = false;
  var cancelling = false;   /* a Back cancel request is in flight */
  var codeTerminal = false; /* current code already paid/declined/expired/cancelled */
  var selected = null;      /* chosen amount, not yet issued */
  var lastIssue = null;     /* for Try again after decline/expiry only */
  var plateMode = "letters"; /* plate keyboard: "letters" | "digits" */
  var keyboardType = null;  /* context type the touch keyboard was built for */
  /* The one step on screen inside "choose": "context" (details only),
   * "amount" (presets/keypad) or "confirm" (fixed price). contextDone
   * is true once Continue was pressed with a valid value; Edit clears
   * it and returns to the details step with every value kept. */
  var flowStep = "context";
  var contextDone = false;
  var keypadOpen = false;   /* amount step shows the keypad, not presets */

  ringEl.style.strokeDasharray = CIRCUMFERENCE.toFixed(2);

  // Format minor units as "5.00 EUR".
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

  // Set the screen state name and the status line.
  function setState(state, text) {
    screen.setAttribute("data-state", state);
    statusEl.textContent = text || "";
    if (codeHeading && text) {
      codeHeading.textContent = text.replace(/^●\s*/, "");
    }
  }

  /* The step pills are a progress list: exactly one is current, and a
   * screen reader is told which. The pills match the screens this
   * kiosk actually shows: no Details pill (and the rest renumbered)
   * when no plate/order/table is asked for, and the Amount pill reads
   * Confirm on a fixed-price kiosk. Finished pills get a check.
   * Loading and out of service have no current pill. */
  function markStep(name) {
    var order = ["details", "amount", "scan", "done"];
    var currentIndex = order.indexOf(name);
    var visibleIndex = 0;
    screen.querySelectorAll(".kiosk-steps .kiosk-step").forEach(function (chip) {
      var chipName = chip.getAttribute("data-step-name");
      var hidden = chipName === "details" && !contextRequired();
      chip.hidden = hidden;
      var label = chip.querySelector(".kiosk-step-label");
      if (label) {
        label.textContent = chipName === "amount" && me &&
          me.amount_mode === "fixed" ? t("stepConfirm")
          : t(chipName === "details" ? "stepDetails"
            : chipName === "amount" ? "stepAmount"
            : chipName === "scan" ? "stepScan" : "stepDone");
      }
      var chipIndex = order.indexOf(chipName);
      var done = currentIndex > chipIndex;
      chip.classList.toggle("is-current", chipName === name);
      chip.classList.toggle("is-done", done);
      if (chipName === name) chip.setAttribute("aria-current", "step");
      else chip.removeAttribute("aria-current");
      var num = chip.querySelector(".kiosk-step-num");
      if (num && !hidden) {
        visibleIndex += 1;
        num.textContent = done ? "✓" : String(visibleIndex);
      }
    });
  }

  // Show the seconds left on the code and move the ring arc.
  function showTime(left) {
    left = Math.max(0, left);
    remainingEl.textContent = left;
    // keep the arc between empty and full even if a clock disagrees
    var shown = ttl > 0 ? Math.min(1, Math.max(0, 1 - left / ttl)) : 0;
    ringEl.style.strokeDashoffset = (CIRCUMFERENCE * shown).toFixed(2);
  }

  // Freeze the countdown at zero and empty the ring.
  function stopClock() {
    remainingEl.textContent = "0";
    ringEl.style.strokeDashoffset = CIRCUMFERENCE.toFixed(2);
  }

  // Stop the code status poll.
  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
  }

  // Stop the automatic return to the amount list.
  function stopReset() {
    if (resetTimer) clearTimeout(resetTimer);
    resetTimer = null;
  }

  /* While a code is being created every amount button is locked, so a second
     tap cannot issue a second code. The creating flag is the real guard; the
     disabled buttons are what the customer sees. The typed plate/order and
     reason lock too, so they cannot change under the code being issued. */
  function lockCreating(locked) {
    choicePanel.querySelectorAll("button").forEach(function (button) {
      button.disabled = locked;
    });
    reasonEl.disabled = locked;
    contextInput.disabled = locked;
    choicePanel.setAttribute("aria-busy", locked ? "true" : "false");
    if (locked) {
      showCodeBtn.textContent = t("creating");
    } else {
      /* Unlocking must not enable Continue/Show QR past their own
       * validity rules, so both bars re-decide their disabled state. */
      updateContinue();
      updateShowBar();
    }
  }

  /* An error on the choice screen must be visible on the choice screen. It
     used to be written into the hidden code panel, so a failed preset or
     fixed amount looked like a dead button. */
  function showChoiceError(message) {
    if (flowStep === "amount" && keypadOpen) keypadError.textContent = message;
    else choiceError.textContent = message;
  }

  /* A typed plate or order must not sit on a shared screen for the next
   * person to read, and neither must a keypad amount or reason. Any touch,
   * key or typing on the amount list restarts the minute. */
  function scheduleIdleClear() {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(function () {
      idleTimer = null;
      if (choicePanel.hidden) return;
      /* Back to the first step, nothing of the last customer kept. */
      contextInput.value = "";
      contextError.textContent = "";
      choiceError.textContent = "";
      cents = 0;
      reasonEl.value = "";
      keypadError.textContent = "";
      setMoney(keypadAmount, 0);
      selected = null;
      plateMode = "letters";
      contextDone = false;
      keypadOpen = false;
      flowStep = initialFlowStep();
      if (contextRequired()) buildKeyboard();
      if (me && !outOfService) renderChoicePhase("", "");
      else { markSelected(); updateContinue(); updateShowBar(); }
    }, IDLE_CLEAR_MS);
  }

  // Cancel the 60-second idle clear.
  function clearIdleClear() {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = null;
  }

  /* What the payment is for (FR-32). The field sits above the amounts and
   * must be filled before a code is asked for. These checks only give a
   * quick message; the server validates again and its answer wins. */
  function contextRequired() {
    return !!(me && me.context_required && me.context_type !== "none");
  }

  // True when this kiosk may take a typed amount, not only presets.
  function customAmountAllowed() {
    return !!(me && me.allow_custom_amount !== false);
  }

  /* The first step this kiosk shows: details when it asks for a
   * plate/order/table, otherwise straight to amount (or confirm). */
  function initialFlowStep() {
    if (contextRequired()) return "context";
    return me && me.amount_mode === "fixed" ? "confirm" : "amount";
  }

  /* Keep the step honest when staff change the config under an open
   * screen: a newly required (or newly invalid) plate/order sends the
   * customer back to the details step with the value kept; a switch
   * to/from fixed price swaps amount and confirm. */
  function normalizeFlowStep() {
    if (!me) return;
    if (contextRequired() && contextDone &&
        contextProblem((contextInput.value || "").trim())) {
      contextDone = false;
    }
    if (contextRequired() && !contextDone) {
      flowStep = "context";
    } else if (flowStep === "context") {
      flowStep = me.amount_mode === "fixed" ? "confirm" : "amount";
    }
    if (me.amount_mode === "fixed" && flowStep === "amount") {
      flowStep = "confirm";
    }
    if (me.amount_mode !== "fixed" && flowStep === "confirm") {
      flowStep = "amount";
    }
  }

  // The heading for the current flow step, in the screen language.
  function headingFor() {
    if (flowStep === "context" && contextRequired()) {
      if (me.context_type === "parking_plate") return t("headingParking");
      if (me.context_type === "order_number") return t("headingOrder");
      if (me.context_type === "table") return t("headingTable");
      if (isPrintJob()) return t("headingPrint");
      /* A custom label is already the field label below; use the prompt
         here so the customer does not read the same words twice. */
      return localContextPrompt();
    }
    if (flowStep === "confirm" || me.amount_mode === "fixed") {
      return t("headingConfirm");
    }
    return keypadOpen || !(me.presets && me.presets.length)
      ? t("headingEnterAmount") : t("headingChooseAmount");
  }

  /* The known context labels/prompts in the screen language. A label
   * staff typed themselves is kept exactly as written. */
  var DEFAULT_LABELS = {
    parking_plate: "Vehicle plate", order_number: "Order number",
    table: "Table number"
  };
  // True when this is a custom context whose label mentions printing.
  function isPrintJob() {
    return !!(me && me.context_type === "custom" &&
      /print/i.test(me.context_label || ""));
  }
  // Context label in the screen language; a staff-typed label stays as written.
  function localContextLabel(type, label) {
    type = type || (me && me.context_type);
    label = label || (me && me.context_label);
    if (LANG === "lt" && DEFAULT_LABELS[type] &&
        (!label || label === DEFAULT_LABELS[type])) {
      return t(type === "parking_plate" ? "labelPlate"
        : type === "order_number" ? "labelOrder" : "labelTable");
    }
    return label || t("labelReference");
  }
  // The "Enter your ..." prompt for this kiosk, in the screen language.
  function localContextPrompt() {
    if (!me) return t("promptGeneric");
    if (me.context_type === "parking_plate") return t("promptPlate");
    if (me.context_type === "order_number") return t("promptOrder");
    if (me.context_type === "table") return t("promptTable");
    if (isPrintJob()) {
      if (LANG === "lt") return "Įveskite: " + localContextLabel();
      return me.context_prompt || t("promptPrint");
    }
    if (LANG === "lt") return "Įveskite: " + localContextLabel();
    return me.context_prompt || t("promptGeneric");
  }

  // The short privacy line under the context field.
  function privacyFor() {
    if (me.context_type === "parking_plate") return t("privacyCar");
    if (me.context_type === "order_number") return t("privacyOrder");
    if (me.context_type === "table") return t("privacyTable");
    if (isPrintJob()) return t("privacyPrint");
    return t("privacyGeneric");
  }

  /* ABC123 reads as ABC 123; anything else is shown as typed. */
  function formatContextValue(value) {
    var compact = (value || "").toUpperCase().replace(/[\s-]+/g, "");
    if (me && me.context_type === "parking_plate" && /^[A-Z]{3}[0-9]{1,3}$/.test(compact)) {
      return compact.slice(0, 3) + " " + compact.slice(3);
    }
    return value || "";
  }

  // Label plus value for the step-2 summary, or the prompt when empty.
  function contextSummaryText() {
    var value = (contextInput.value || "").trim();
    if (!value) return localContextPrompt();
    return localContextLabel() + " " + formatContextValue(value);
  }

  /* The description stored with the payment stays the canonical
   * English summary, whichever language the screen was in, so the
   * dashboard and receipt do not change language per customer. */
  function canonicalContextSummary() {
    var value = (contextInput.value || "").trim();
    var label = (me && me.context_label) || "Reference";
    return value ? label + " " + formatContextValue(value) : label;
  }

  /* The amount the sticky bar would issue: the keypad amount while the
   * keypad is the amount step, otherwise the selected preset/fixed
   * amount. Nothing is issuable from the details step. */
  function currentSelection() {
    if (flowStep === "context") return null;
    if (flowStep === "amount" && customAmountAllowed() &&
        (keypadOpen || !(me && me.presets && me.presets.length))) {
      return cents > 0 ? { amount_minor: cents, source: "keypad" } : null;
    }
    return selected;
  }

  /* Continue is enabled only with a valid plate/order/table. */
  function updateContinue() {
    if (!continueBar || !continueBtn) return;
    continueBar.hidden = outOfService || !me || flowStep !== "context" ||
      !contextRequired();
    continueBtn.textContent = t("continueStep");
    continueBtn.disabled = creating || !contextRequired() ||
      !!contextProblem((contextInput.value || "").trim());
  }

  /* Step 2 repeats step 1 as a summary with Edit, so the customer can
   * check the plate/order/table without the keyboard taking the screen. */
  function updateContextSummary() {
    if (!contextSummary) return;
    var show = !!me && !outOfService && contextRequired() &&
      flowStep !== "context";
    contextSummary.hidden = !show;
    if (show) contextSummaryTextEl.textContent = contextSummaryText();
    if (contextEditBtn) contextEditBtn.textContent = t("editStep");
  }
  /* The Show QR bar stays in view for the whole amount/confirm step,
   * disabled until there is an amount it may issue, and repeats the
   * amount plus the plate/order/table (or preset/reason) summary. */
  function updateShowBar() {
    if (!me || outOfService || flowStep === "context") {
      showBar.hidden = true;
      return;
    }
    showBar.hidden = false;
    var sel = currentSelection();
    var keypadActive = flowStep === "amount" && customAmountAllowed() &&
      (keypadOpen || !(me && me.presets && me.presets.length));
    var reason = (reasonEl.value || "").trim();
    var summary = "";
    if (contextRequired()) summary = contextSummaryText();
    else if (sel && sel.source === "keypad") summary = reason || t("summaryEnterReason");
    else if (sel) summary = sel.label || "";
    else if (flowStep === "amount" && keypadActive) summary = t("summaryEnterAmount");
    else summary = t("summaryChooseAmount");
    showSummary.textContent = summary;
    showCodeBtn.textContent = sel
      ? t("showQr") + " · " + money(sel.amount_minor) : t("showQr");
    var reasonMissing = !!(sel && sel.source === "keypad" &&
      !contextRequired() && !reason);
    showCodeBtn.disabled = creating || !sel || reasonMissing;
  }

  // Mark the selected preset button with is-selected and aria-pressed.
  function markSelected() {
    choicesEl.querySelectorAll("[data-preset-index]").forEach(function (button) {
      var on = !!(selected && selected.source === "preset" &&
        String(selected.presetIndex) === button.getAttribute("data-preset-index"));
      button.classList.toggle("is-selected", on);
      button.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  /* --- big touch keyboard: no OS keyboard over the amounts --- */
  // Typed context value without spaces or hyphens, in upper case.
  function contextCompact() {
    return (contextInput.value || "").toUpperCase().replace(/[\s-]+/g, "");
  }

  // Write the context value and refresh the buttons, summary and show bar.
  function setContextValue(value) {
    contextInput.value = formatContextValue(value);
    contextError.textContent = "";
    if (!contextProblem((contextInput.value || "").trim())) {
      contextInput.removeAttribute("aria-invalid");
    }
    updateContinue();
    updateContextSummary();
    updateShowBar();
  }

  // Add one typed character, respecting each context type's limit and plate order.
  function appendContext(ch) {
    var type = me.context_type;
    var value = (contextInput.value || "").trim();
    if (type === "parking_plate") {
      if (contextCompact().length >= 12) return;
      value = contextCompact() + ch;
      setContextValue(value);
      /* ABC typed: the numbers are next, switch without being asked. */
      if (/^[A-Z]{3}$/.test(value) && plateMode === "letters") {
        plateMode = "digits";
        buildKeyboard();
      }
    } else if (type === "order_number" || type === "table") {
      if (value.length >= (type === "table" ? 3 : 6)) return;
      setContextValue(value + ch);
    } else {
      if (value.length >= 20) return;
      if (ch === "-" && (!value || value.slice(-1) === "-")) return;
      setContextValue(value + ch);
    }
  }

  // Remove the last typed context character.
  function backspaceContext() {
    var value = (contextInput.value || "").trim();
    if (me.context_type === "parking_plate") value = contextCompact();
    setContextValue(value.slice(0, -1));
  }

  // Build one touch-keyboard key.
  function keyButton(text, className, onTap, ariaLabel) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "kiosk-context-key" + (className ? " " + className : "");
    button.textContent = text;
    if (ariaLabel) button.setAttribute("aria-label", ariaLabel);
    button.addEventListener("click", onTap);
    return button;
  }

  // Draw the on-screen keyboard for the current context type.
  function buildKeyboard() {
    keyboardType = me.context_type;
    contextKeys.textContent = "";
    var type = me.context_type;
    var grid = document.createElement("div");
    grid.className = "kiosk-context-grid";
    // Add one key per character in the given string.
    function chars(list) {
      list.split("").forEach(function (ch) {
        grid.appendChild(keyButton(ch, "", function () { appendContext(ch); }));
      });
    }
    if (type === "parking_plate") {
      var toggle = document.createElement("div");
      toggle.className = "kiosk-plate-toggle";
      toggle.setAttribute("role", "group");
      toggle.setAttribute("aria-label", t("plateToggle"));
      [["letters", "ABC"], ["digits", "123"]].forEach(function (pair) {
        var tab = keyButton(pair[1], "kiosk-plate-tab", function () {
          plateMode = pair[0];
          buildKeyboard();
        });
        tab.setAttribute("aria-pressed", plateMode === pair[0] ? "true" : "false");
        tab.classList.toggle("is-on", plateMode === pair[0]);
        toggle.appendChild(tab);
      });
      contextKeys.appendChild(toggle);
      grid.classList.add(plateMode === "letters" ? "is-letters" : "is-digits");
      chars(plateMode === "letters" ? "ABCDEFGHIJKLMNOPQRSTUVWXYZ" : "123456789");
      if (plateMode === "digits") {
        grid.appendChild(keyButton("0", "", function () { appendContext("0"); }));
      }
      grid.appendChild(keyButton(t("clearAll"), "is-wide", function () {
        plateMode = "letters";
        setContextValue("");
        buildKeyboard();
      }));
      grid.appendChild(keyButton("⌫", "is-wide", backspaceContext, t("deleteChar")));
    } else if (type === "order_number" || type === "table") {
      grid.classList.add("is-digits");
      chars("123456789");
      grid.appendChild(keyButton(t("clearAll"), "is-wide", function () { setContextValue(""); }));
      grid.appendChild(keyButton("0", "", function () { appendContext("0"); }));
      grid.appendChild(keyButton("⌫", "is-wide", backspaceContext, t("deleteDigit")));
    } else {
      /* custom: generic A-Z, 0-9 and hyphen, in a wider grid so the
       * taller keyboard still fits the card */
      grid.classList.add("is-letters");
      grid.classList.add("is-custom");
      chars("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-");
      grid.appendChild(keyButton(t("clearAll"), "is-wide", function () { setContextValue(""); }));
      grid.appendChild(keyButton("⌫", "is-wide", backspaceContext, t("deleteChar")));
    }
    contextKeys.appendChild(grid);
    if (creating) lockCreating(true);
  }

  // Fill the context fields and rebuild the keyboard when the type changed.
  function setupContext() {
    reasonWrap.hidden = contextRequired();
    if (!contextRequired()) {
      contextWrap.hidden = true;
      keyboardType = null;
      return;
    }
    /* Visibility is the step's decision (renderChoicePhase): the
     * keyboard shows only on the details step, never beside amounts. */
    contextLabel.textContent = localContextLabel();
    contextInput.placeholder = me.context_type === "parking_plate"
      ? "AB 123 CD" : (me.context_placeholder || "");
    contextInput.maxLength = me.context_max_length || 23;
    contextPrivacy.textContent = privacyFor();
    contextHint.textContent = me.context_type === "parking_plate"
      ? t("plateLookalikes")
      : isPrintJob() ? t("hintPrintJob")
      : me.context_type === "custom"
        ? (LANG === "lt" ? t("hintCustom") : (me.context_help || t("hintCustom")))
        : "";
    if (keyboardType !== me.context_type) {
      plateMode = "letters";
      buildKeyboard();
    }
  }

  // Return the error text for an invalid context value, or "" when it is valid.
  function contextProblem(value) {
    var type = me.context_type;
    if (!value) {
      var prompt = localContextPrompt();
      if (LANG === "lt") prompt = prompt.charAt(0).toLowerCase() + prompt.slice(1);
      return fmt("enterFirst", { prompt: prompt });
    }
    if (type === "parking_plate") {
      var compact = value.toUpperCase().replace(/[\s-]+/g, "");
      /* Complete plate: letters, digits, optional trailing letters
         (for example AB 123 CD or ABC 123). A partial value such as
         "AB" or "AB 1" keeps Continue disabled. */
      if (!/^[A-Z]{2,3}[0-9]{2,4}[A-Z]{0,3}$/.test(compact) ||
          compact.length > 10) {
        return t("problemPlate");
      }
    } else if (type === "order_number") {
      if (!/^[0-9]{1,6}$/.test(value)) return t("problemOrder");
    } else if (type === "table") {
      if (!/^[0-9]{1,3}$/.test(value)) return t("problemTable");
    } else if (!/^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$/.test(value) || value.length > 20) {
      return isPrintJob() ? t("problemPrint") : t("problemCustom");
    }
    return "";
  }

  /* The value to send, or null when this kiosk does not ask. Returns
   * undefined (and shows the message) when the customer must fix it first,
   * so no code is issued without its context. */
  function contextValue() {
    if (!contextRequired()) return null;
    var value = (contextInput.value || "").trim();
    var problem = contextProblem(value);
    if (problem) {
      /* The fix happens on the details step, value kept, even when the
       * problem was only found from the amount step (config changed
       * under this screen, or the server disagreed). */
      if (flowStep !== "context") {
        contextDone = false;
        flowStep = "context";
        renderChoicePhase(value, problem);
      } else {
        contextError.textContent = problem;
      }
      contextInput.setAttribute("aria-invalid", "true");
      contextInput.focus();
      return undefined;
    }
    contextError.textContent = "";
    contextInput.removeAttribute("aria-invalid");
    return value;
  }

  // Show the plate or order on the code card.
  function showCodeContext(display) {
    codeContext.textContent = display || "";
    codeContext.hidden = !display;
  }

  /* "Vehicle plate: ABC 123" in the screen language, rebuilt from the
   * snapshot fields instead of showing the server's English display. */
  function codeContextText(data) {
    if (!data || !data.context_display_value) return data && data.context_display || "";
    return localContextLabel(data.context_type, data.context_label) +
      ": " + data.context_display_value;
  }

  // Apply the kiosk config from /kiosk/api/me to the screen.
  function applyMe(data) {
    me = data;
    document.getElementById("kiosk-org").textContent = me.organisation;
    document.getElementById("kiosk-loc").textContent = me.location;
    document.getElementById("kiosk-name").textContent = me.kiosk;
    logoEl.closest(".kiosk-brand").classList.toggle("has-logo", !!me.logo_url);
    if (me.logo_url) {
      logoEl.src = me.logo_url;
      logoEl.alt = me.organisation + (LANG === "lt" ? " logotipas" : " logo");
      logoEl.classList.add("kiosk-logo");
    } else {
      logoEl.src = "/static/img/signum-mark.svg";
      logoEl.alt = "";
      logoEl.classList.remove("kiosk-logo");
    }
    bgEl.style.backgroundImage = me.background_url
      ? 'url("' + me.background_url + '")' : "";
    screen.setAttribute("data-mode", me.amount_mode);
    shopEl.textContent = me.amount_mode === "fixed" ? (me.fixed_label || "") : "";
    /* Visibility belongs to the step renderer: the fixed label shows
     * only on the confirm step, never beside the details keyboard. */
  }

  /* Fresh config from the server, and the idle heartbeat. Resolves true
   * when it was applied, false when the fetch failed or was refused, in
   * which case the last known config stays on screen. Concurrent callers
   * share one fetch.
   *
   * Called with no options (first load, then about every 30 seconds) it is
   * the heartbeat: it keeps last_seen fresh for the dashboard, picks up
   * changed amounts or context settings, takes a disabled kiosk out of
   * service, and brings it back when it is active again. A live code is
   * never interrupted: while one is showing, polling its status is the
   * heartbeat. A changed config is redrawn around whatever the customer
   * has typed (plate or order, keypad amount and reason alike), and a
   * code being created is left alone; the next heartbeat reconciles.
   *
   * Called with { quiet: true } (returning to the amount list, opening the
   * keypad, asking for a code) it only refetches: the caller redraws or
   * proceeds with the fresh config itself, and a failed fetch shows no
   * error of its own because the server still decides on issue. Either
   * way a disabled kiosk (403) goes out of service and a refused
   * credential (401) goes back to the connect page. */
  function refreshMe(options) {
    options = options || {};
    if (current) return Promise.resolve(false);
    if (refreshPromise) return refreshPromise;
    var heartbeat = !options.quiet;
    // Note a failed config fetch and show Reconnect on the choice screen.
    function unreachable() {
      if (heartbeat && !current && !choicePanel.hidden && !outOfService) {
        showChoiceError(t("connectionLost"));
        if (retryBtn) retryBtn.hidden = false;
        choicePanel.setAttribute("aria-busy", "false");
      }
      return false;
    }
    var promise = get("/kiosk/api/me", { Authorization: authHeader() })
      .then(function (result) {
        /* A code started while this fetch was out: do not redraw, disable
         * or redirect over it. Its own polling and reset reconcile. */
        if (current) return false;
        if (result.status === 403) {
          if (result.data && result.data.setup_incomplete) {
            showSetupIncomplete(result.data.error);
          } else {
            showDisabled();
          }
          return false;
        }
        if (result.status === 401) {
          sessionStorage.removeItem(STORE);
          window.location.replace("/kiosk");
          return false;
        }
        if (!result.ok) return unreachable();
        var firstLoad = !me;
        if (retryBtn) retryBtn.hidden = true;
        choicePanel.setAttribute("aria-busy", "false");
        var changed = firstLoad || JSON.stringify(result.data) !== JSON.stringify(me);
        var wasOut = outOfService;
        applyMe(result.data);
        if (heartbeat && !creating) {
          if (firstLoad || wasOut) {
            showChoices({ skipRefresh: true });
            if (firstLoad) restoreLangSnapshot();
          } else if (changed && !choicePanel.hidden) {
            choiceError.textContent = "";
            keypadError.textContent = "";
            rerenderChoicesPreserving();
          } else if (!changed &&
              choiceError.textContent === t("connectionLost")) {
            choiceError.textContent = "";
          }
        }
        return true;
      })
      .catch(unreachable);
    refreshPromise = promise;
    promise.then(function () {
      if (refreshPromise === promise) refreshPromise = null;
    });
    return promise;
  }

  /* Switching language reloads the page; what the customer already
   * typed must not be lost with it. The toggle click saves the typed
   * details in sessionStorage (this tab only, cleared on restore and
   * by the idle clear like everything else typed here), and the first
   * load in the new language puts them back. */
  var LANG_SNAPSHOT = "kiosk-lang-snapshot";
  // Save the typed state for the tab before a language reload.
  function saveLangSnapshot() {
    try {
      sessionStorage.setItem(LANG_SNAPSHOT, JSON.stringify({
        context: contextInput.value || "",
        cents: cents, reason: reasonEl.value || "",
        keypadOpen: keypadOpen,
        flowStep: flowStep, contextDone: contextDone,
        presetIndex: selected && selected.source === "preset"
          ? selected.presetIndex : null
      }));
    } catch (e) { /* private mode: the reload just starts clean */ }
  }
  // Put the saved state back after the language reload, once.
  function restoreLangSnapshot() {
    var raw = null;
    try {
      raw = sessionStorage.getItem(LANG_SNAPSHOT);
      sessionStorage.removeItem(LANG_SNAPSHOT);
    } catch (e) { return; }
    if (!raw || !me || outOfService) return;
    var snap;
    try { snap = JSON.parse(raw); } catch (e) { return; }
    if (contextRequired() && snap.context) {
      contextInput.value = String(snap.context).slice(0, 23);
    }
    if (snap.presetIndex !== null && snap.presetIndex !== undefined &&
        me.amount_mode !== "fixed") {
      var preset = (me.presets || [])[snap.presetIndex];
      if (preset) {
        selected = { amount_minor: preset.amount_minor, label: preset.label,
                     source: "preset", presetIndex: snap.presetIndex };
      }
    }
    cents = Math.max(0, Math.min(amountCap(), snap.cents | 0));
    reasonEl.value = String(snap.reason || "").slice(0, 80);
    keypadOpen = !!snap.keypadOpen && me.amount_mode !== "fixed" &&
      customAmountAllowed();
    /* Same step in the new language: a value typed but not continued
     * stays on the details step; a continued one stays on amount. */
    contextDone = !!snap.contextDone;
    flowStep = ["context", "amount", "confirm"].indexOf(snap.flowStep) >= 0
      ? snap.flowStep : initialFlowStep();
    renderChoicePhase(contextInput.value, "");
    scheduleIdleClear();
  }

  /* Draw the one current step from the current config. The typed
   * context value is handed back in, so a rerender after a refetch
   * never wipes what the customer already typed; when the kiosk no
   * longer asks, it is dropped. Exactly one step's controls show:
   * details keyboard, or presets/keypad, or the fixed amount. */
  function renderChoicePhase(preserveValue, preserveError) {
    if (!me) return;
    screen.setAttribute("data-mode", me.amount_mode);
    screen.setAttribute("data-phase", "choose");
    setupContext();
    contextInput.value = contextRequired() ? (preserveValue || "") : "";
    if (!contextRequired()) contextDone = false;
    contextError.textContent = contextRequired() ? (preserveError || "") : "";
    normalizeFlowStep();
    screen.setAttribute("data-flow-step", flowStep);

    var hasPresets = !!(me.presets && me.presets.length);
    var customAllowed = customAmountAllowed();
    if (flowStep === "amount") {
      if (!customAllowed) keypadOpen = false;
      else if (!hasPresets) keypadOpen = true;
    }

    if (me.amount_mode === "fixed") {
      /* The one fixed amount is already selected; the sticky bar issues. */
      selected = { amount_minor: me.fixed_amount_minor, label: me.fixed_label, source: "fixed" };
      setMoney(totalEl, me.fixed_amount_minor);
      shopEl.textContent = me.fixed_label || "";
    } else {
      /* Keep a selection only while that exact preset still exists. */
      if (selected && selected.source === "preset") {
        var preset = (me.presets || [])[selected.presetIndex];
        if (!preset || preset.amount_minor !== selected.amount_minor ||
            preset.label !== selected.label) selected = null;
      } else if (selected && selected.source === "fixed") {
        selected = null;
      }
      renderChoices();
    }

    labelEl.textContent = headingFor();
    contextWrap.hidden = flowStep !== "context";
    totalEl.hidden = flowStep !== "confirm";
    shopEl.hidden = flowStep !== "confirm" || !me.fixed_label;
    choicesEl.hidden = flowStep !== "amount" || keypadOpen;
    keypadWrap.hidden = flowStep !== "amount" || !keypadOpen;
    if (keypadBack) keypadBack.hidden = !hasPresets;
    if (stepScroll) stepScroll.scrollTop = 0;

    if (flowStep === "context") {
      hintEl.textContent = isPrintJob()
        ? t(me.amount_mode === "fixed"
          ? "hintContextThenConfirmPrint" : "hintContextThenAmountPrint")
        : t(me.amount_mode === "fixed"
          ? "hintContextThenConfirm" : "hintContextThenAmount");
    } else if (flowStep === "confirm") {
      hintEl.textContent = t("hintFixedCheck");
    } else if (keypadOpen) {
      hintEl.textContent = t("hintEnterAmount");
    } else if (!customAmountAllowed()) {
      hintEl.textContent = t("hintTapPresetOnly");
    } else {
      hintEl.textContent = t("hintTapAmount");
    }
    drawKeypad();
    updateContextSummary();
    updateContinue();
    updateShowBar();
    markStep(flowStep === "context" ? "details" : "amount");
  }

  /* Redraw the current step from the current config, keeping whatever
   * the customer has typed and chosen (context, step, keypad amount,
   * reason and preset alike), so a refetch never wipes it or moves
   * them to another step unless the config itself demands it. */
  function rerenderChoicesPreserving() {
    renderChoicePhase(contextInput.value, contextError.textContent);
    scheduleIdleClear();
  }

  /* Refetch, then rerender the amount list around what was typed. Never
   * redraws over a code, a newer phase, or the out-of-service screen. */
  function refreshAndRerender() {
    var generation = phaseGeneration;
    return refreshMe({ quiet: true }).then(function () {
      if (generation !== phaseGeneration || outOfService ||
          choicePanel.hidden || !me) return;
      rerenderChoicesPreserving();
    });
  }

  /* Back to the first step, and no trace of the old code: no image, no
     reference, no countdown, no timer still running. The entered plate or
     order is cleared too, so the next customer does not see it, unless the
     caller asks to keep it (Try again / Edit details, same customer, who
     put their own copy back and move to the amount step themselves).
     The step is drawn at once from the last known config, then refetched
     and redrawn, so a setting staff just changed shows up here. Typing
     during that fetch is preserved. */
  function showChoices(options) {
    options = options || {};
    stopReset();
    stopPolling();
    current = null;
    finished = false;
    offline = false;
    pollFailures = 0;
    outOfService = false;
    var generation = ++phaseGeneration;
    screen.setAttribute("data-phase", "choose");
    screen.setAttribute("data-state", "idle");
    codePanel.hidden = true;
    choicePanel.hidden = false;
    qrEl.hidden = true; if (qrEl.parentElement) qrEl.parentElement.hidden = true;
    qrEl.removeAttribute("src");
    refEl.textContent = "";
    codeAmount.textContent = "—";
    codeLabel.textContent = "";
    showCodeContext("");
    codeNote.hidden = true;
    codeNote.textContent = "";
    statusEl.textContent = "";
    stopClock();
    clockEl.hidden = false;
    paidCheck.hidden = true;
    codeSummary.hidden = true;
    codeSummary.textContent = "";
    tryAgainBtn.hidden = true;
    if (editBtn) editBtn.hidden = true;
    if (retryBtn) retryBtn.hidden = true;
    /* Done / Next customer / Back: nothing of the last payment is kept,
     * so the next customer is never prefilled. Try again reads its copy
     * before calling this and puts the details back itself. */
    selected = null;
    lastIssue = null;
    plateMode = "letters";
    contextDone = false;
    keypadOpen = false;
    flowStep = initialFlowStep();
    if (contextRequired()) buildKeyboard();
    keypadWrap.hidden = true;
    keypadError.textContent = "";
    choiceError.textContent = "";
    if (!options.preserveContext) contextInput.value = "";
    contextError.textContent = "";
    /* Never prefill the next customer with the last one's amount or reason. */
    cents = 0;
    reasonEl.value = "";
    setMoney(keypadAmount, 0);
    if (!me) {
      screen.setAttribute("data-flow-step", "loading");
      labelEl.textContent = t("loading");
      hintEl.textContent = t("loadingAmounts");
      markStep(null);
      return;
    }
    renderChoicePhase(contextInput.value, "");
    scheduleIdleClear();
    if (options.focus) labelEl.focus();
    if (options.skipRefresh) return;
    refreshMe({ quiet: true }).then(function () {
      /* The customer may already be looking at a code, or the kiosk may
       * have gone out of service; never redraw the amount list over
       * either. Typing during the fetch is preserved. */
      if (generation !== phaseGeneration || choicePanel.hidden ||
          outOfService || creating) return;
      rerenderChoicesPreserving();
    });
  }

  /* A disabled or revoked kiosk takes itself off the screen: no amounts, no
     code, no plate or order, just out of service. The heartbeat keeps
     running, so if the kiosk becomes active again the choices come back
     on their own. The generation bump stops any refetch, keypad opening
     or code creation still in flight from redrawing over this screen. */
  function showDisabled() {
    phaseGeneration++;
    stopPolling();
    stopReset();
    clearIdleClear();
    current = null;
    finished = false;
    offline = false;
    pollFailures = 0;
    outOfService = true;
    contextDone = false;
    keypadOpen = false;
    flowStep = "context";
    screen.setAttribute("data-phase", "choose");
    screen.setAttribute("data-flow-step", "disabled");
    screen.setAttribute("data-state", "disabled");
    codePanel.hidden = true;
    choicePanel.hidden = false;
    qrEl.hidden = true; if (qrEl.parentElement) qrEl.parentElement.hidden = true;
    qrEl.removeAttribute("src");
    refEl.textContent = "";
    codeAmount.textContent = "—";
    codeLabel.textContent = "";
    showCodeContext("");
    codeNote.hidden = true;
    codeNote.textContent = "";
    statusEl.textContent = "";
    stopClock();
    keypadWrap.hidden = true;
    choicesEl.hidden = true;
    showBar.hidden = true;
    if (continueBar) continueBar.hidden = true;
    if (contextSummary) contextSummary.hidden = true;
    paidCheck.hidden = true;
    codeSummary.hidden = true;
    codeSummary.textContent = "";
    tryAgainBtn.hidden = true;
    if (editBtn) editBtn.hidden = true;
    if (retryBtn) retryBtn.hidden = true;
    markStep(null);
    selected = null;
    lastIssue = null;
    contextWrap.hidden = true;
    totalEl.hidden = true;
    shopEl.hidden = true;
    choicePanel.setAttribute("aria-busy", "false");
    labelEl.textContent = t("outOfService");
    hintEl.textContent = t("genericProblem");
    choiceError.textContent = "";
    keypadError.textContent = "";
    contextInput.value = "";
    contextError.textContent = "";
    cents = 0;
    reasonEl.value = "";
    setMoney(keypadAmount, 0);
  }

  /* Organisation setup is not finished (the owner has not confirmed the
     mandatory authenticator). Show the server's words instead of the
     generic out-of-service line; the heartbeat keeps running and the
     amount list comes back on its own once setup is complete. */
  function showSetupIncomplete(message) {
    showDisabled();
    labelEl.textContent = serverText(message) || t("setupIncomplete");
    hintEl.textContent = t("setupIncompleteHint");
  }

  // Build the preset buttons and, only when typed amounts are allowed,
  // the "Another amount" button.
  function renderChoices() {
    choicesEl.textContent = "";
    var customAllowed = customAmountAllowed();
    var presets = me.presets || [];
    presets.forEach(function (preset, index) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "kiosk-choice";
      var label = document.createElement("strong");
      label.setAttribute("translate", "no");
      label.textContent = preset.label;
      var value = document.createElement("span");
      setMoney(value, preset.amount_minor);
      button.appendChild(label);
      button.appendChild(value);
      button.setAttribute("data-preset-index", index);
      button.setAttribute("aria-pressed", "false");
      /* A tap only selects. The sticky bar below is what issues, so a
       * wrong tap or a wrong plate can still be fixed first. */
      button.addEventListener("click", function () {
        if (creating) return;
        selected = { amount_minor: preset.amount_minor, label: preset.label,
                     source: "preset", presetIndex: index };
        choiceError.textContent = "";
        markSelected();
        updateShowBar();
      });
      choicesEl.appendChild(button);
    });
    if (customAllowed && presets.length) {
      var customSeparator = document.createElement("p");
      customSeparator.className = "kiosk-choices-separator";
      customSeparator.textContent = t("orEnterAmount");
      choicesEl.appendChild(customSeparator);
      var other = document.createElement("button");
      other.type = "button";
      other.className = "kiosk-choice kiosk-choice-other";
      other.innerHTML = '<span class="kiosk-choice-other-text"><strong>' +
        t("anotherAmount") + '</strong><span>' + t("enterYourself") + '</span></span>' +
        '<svg class="kiosk-choice-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h1M12 8h1M16 8h.01M8 12h1M12 12h1M16 12h.01M8 16h1M12 16h4"/></svg>';
      other.addEventListener("click", openKeypad);
      choicesEl.appendChild(other);
    }
    /* Odd preset-only lists take the full last row, with no empty cell. */
    choicesEl.classList.toggle("kiosk-choices-presets-only",
      !customAllowed && presets.length > 0);
    /* When the presets fill whole rows, let "Another amount" take the last row. */
    choicesEl.classList.toggle("kiosk-choices-wide-other",
      customAllowed && presets.length % 2 === 0);
    markSelected();
  }

  // Refetch, then open the amount keypad (or the confirm step after a fixed-price switch).
  function openKeypad() {
    if (creating || outOfService || !customAmountAllowed()) return;
    var generation = phaseGeneration;
    var typed = contextInput.value;
    refreshMe({ quiet: true }).then(function () {
      if (generation !== phaseGeneration || choicePanel.hidden ||
          outOfService || !me) return;
      choiceError.textContent = "";
      if (!contextInput.value && typed) contextInput.value = typed;
      if (me.amount_mode === "fixed") {
        /* Staff switched this kiosk to a fixed price: the confirm step
         * (or the details step first) is where the customer lands. */
        keypadOpen = false;
        renderChoicePhase(contextInput.value, "");
        hintEl.textContent = t("fixedNow");
        scheduleIdleClear();
        return;
      }
      if (!customAmountAllowed()) {
        /* Staff turned typed amounts off while this screen was open. */
        keypadOpen = false;
        renderChoicePhase(contextInput.value, "");
        choiceError.textContent = t("presetOnly");
        scheduleIdleClear();
        return;
      }
      /* Same amount step, keypad instead of presets. The plate/order
       * summary stays on top; cents, reason and any preset selection
       * are kept, so Back to the amounts loses nothing. */
      keypadOpen = true;
      keypadError.textContent = "";
      renderChoicePhase(contextInput.value, "");
      scheduleIdleClear();
    });
  }

  /* Highest amount the keypad accepts. The server always reports the
   * effective ceiling; 1000.00 EUR is the safe fallback if an older
   * config omits it. */
  function amountCap() {
    return me && me.max_amount_minor ? me.max_amount_minor : 100000;
  }

  // Show the typed keypad amount and the helper line.
  function drawKeypad() {
    setMoney(keypadAmount, cents);
    if (keypadHint) {
      keypadHint.textContent = t("centsHint") +
        (me ? " " + fmt("maxHint", { amount: money(amountCap()) }) : "");
    }
  }

  document.querySelectorAll("#keypad [data-key]").forEach(function (button) {
    button.addEventListener("click", function () {
      var key = button.getAttribute("data-key");
      if (key === "clear") {
        cents = 0;
      } else if (key === "back") {
        cents = Math.floor(cents / 10);
      } else {
        var next = parseInt(String(cents) + key, 10);
        if (!isNaN(next) && next <= amountCap()) {
          cents = next;
        } else if (!isNaN(next)) {
          /* At the maximum: say so instead of silently ignoring taps. */
          keypadError.textContent =
            fmt("maxAmount", { amount: money(amountCap()) });
          drawKeypad();
          updateShowBar();
          return;
        }
      }
      keypadError.textContent = "";
      drawKeypad();
      updateShowBar();
    });
  });
  reasonEl.addEventListener("input", function () {
    /* Fixing the missing reference clears the stale error without reload,
     * and keeps the entered amount and the rest of the form. */
    if (keypadError.textContent === t("sayWhatFor")) keypadError.textContent = "";
    updateShowBar();
  });

  /* Polling failed: the payment state is unknown, not expired. The customer
     may already have paid, so the screen says so, hides the code so nobody
     starts a second payment, and keeps polling until the server answers.
     The plate or order stays up, so the customer can see which payment is
     being checked. */
  // Called when one status poll cannot reach the server; after two misses, show the offline state.
  function pollFailed(requestId) {
    if (!current || current.request_id !== requestId || finished) return;
    pollFailures += 1;
    showTime(current.expires_at - Math.floor(Date.now() / 1000));
    if (pollFailures < 2) return;
    offline = true;
    setState("offline", t("offlineStatus"));
    qrEl.hidden = true; if (qrEl.parentElement) qrEl.parentElement.hidden = true;
    scanEl.hidden = true;
    codeNote.hidden = false;
    codeNote.textContent = fmt("offlineNote",
      { ref: current.ref || "" });
    backBtn.hidden = true;
  }

  // Ask the server for the current code status and update the screen.
  function poll() {
    if (!current || finished) return;
    var requestId = current.request_id;
    get("/kiosk/api/codes/" + requestId + "/status", { Authorization: authHeader() })
      .then(function (result) {
        if (!current || current.request_id !== requestId || finished) return;
        if (result.status === 403) {
          if (result.data && result.data.setup_incomplete) {
            showSetupIncomplete(result.data.error);
          } else {
            showDisabled();
          }
          return;
        }
        if (!result.ok) {
          pollFailed(requestId);
          return;
        }
        pollFailures = 0;
        var status = result.data.status;
        var left = result.data.remaining_seconds;
        showTime(left);
        /* Keep the plate/order large on the paid screen too. */
        if (result.data.context_display) showCodeContext(codeContextText(result.data));

        if (status === "paid") {
          setState("paid", t("paidStatus"));
          finish(t("paidThanks"), t("done"), 13, { paid: true });
        } else if (status === "declined") {
          setState("declined", t("declinedStatus"));
          finish(t("declinedNote"), t("nextCustomer"), 20, { tryAgain: true });
        } else if (status === "cancelled") {
          /* Cancelled on the phone ("This is not mine"): the details
             were wrong, so no Try again and no prefill. The plate/order
             clears now, not at the reset, and the screen still resets
             itself for the next customer. */
          setState("cancelled", t("cancelledStatus"));
          finish(t("cancelledNote"), t("nextCustomer"), 20,
            { clearContext: true });
        } else if (status === "session-timeout") {
          /* The phone session ran out unpaid. Terminal, like cancelled:
             no Try again with the old details, plate/order cleared at
             once, then the screen resets itself instead of sitting on
             "Code scanned" forever. */
          setState("session-timeout", t("timeoutStatus"));
          finish(t("timeoutNote"), t("nextCustomer"), 20,
            { clearContext: true });
        } else if (status === "scanned" || status === "paying") {
          /* The payment session outlives the QR window, so a scanned code
             with no seconds left is still waiting, never expired. The QR
             and countdown hide: a second scan must not start a second
             payment, and the amount + plate/order stay up to check. */
          offline = false;
          qrEl.hidden = true; if (qrEl.parentElement) qrEl.parentElement.hidden = true;
          scanEl.hidden = true;
          clockEl.hidden = true;
          codeNote.hidden = false;
          codeNote.textContent = t("finishPhone") + " " +
            fmt("finishPhoneStaff", { ref: current.ref || "" });
          backBtn.hidden = false;
          setState("scanned", t("scannedStatus"));
        } else if (status === "expired" || left <= 0) {
          setState("expired", t("expiredStatus"));
          finish(t("expiredNote"), t("nextCustomer"), 20, { tryAgain: true });
        } else {
          if (offline) {
            offline = false;
            qrEl.hidden = false; if (qrEl.parentElement) qrEl.parentElement.hidden = false;
            scanEl.hidden = false;
            clockEl.hidden = false;
            codeNote.hidden = true;
            codeNote.textContent = "";
            backBtn.hidden = false;
          }
          setState("waiting", t("waiting"));
        }
      }).catch(function () {
        pollFailed(requestId);
      });
  }

  /* A finished code leaves the screen: a customer must not scan a dead symbol.
   * The plate or order it showed leaves with it: the screen resets itself,
   * about 13 seconds after a payment and about 20 after a decline or
   * expiry, clearing the context, so the next customer never meets the
   * last one's amount, plate, reference or result, and nobody has to
   * remember to press "Next customer" for the next person in the queue. */
  // End the code: hide the QR, show the final message and set the auto-reset timer.
  function finish(message, backLabel, resetSeconds, options) {
    if (finished) return;
    options = options || {};
    finished = true;
    codeTerminal = !options.keepLive;
    offline = false;
    stopPolling();
    stopReset();
    clearIdleClear();
    stopClock();
    qrEl.hidden = true; if (qrEl.parentElement) qrEl.parentElement.hidden = true;
    qrEl.removeAttribute("src");
    scanEl.hidden = true;
    clockEl.hidden = true;
    codeNote.hidden = false;
    codeNote.textContent = message;
    screen.setAttribute("data-flow-step", options.paid ? "done" : "scan");
    markStep(options.paid ? "done" : "scan");
    /* Paid: big check, and "Vehicle plate ABC 123 · 5.00 EUR" readable
     * at arm's length. The copy kept for Try again is dropped, so a
     * paid payment can never prefill the next customer. */
    paidCheck.hidden = !options.paid;
    if (options.paid) {
      lastIssue = null;
      var summary = current && current.context_display_value
        ? localContextLabel(current.context_type, current.context_label) +
          " " + current.context_display_value + " · " +
          money(current.amount_minor, current.currency)
        : "";
      codeSummary.textContent = summary;
      codeSummary.hidden = !summary;
    }
    /* Cancelled / session timed out: drop the Try-again copy and clear
     * the plate/order from the screen at once (the reset below clears
     * the rest), so wrong or stale details are never prefilled or left
     * up for the next customer. */
    if (options.clearContext) {
      lastIssue = null;
      showCodeContext("");
      codeSummary.textContent = "";
      codeSummary.hidden = true;
      contextInput.value = "";
      if (current) {
        current.context_display = null;
        current.context_display_value = null;
        current.context_value = null;
      }
    }
    tryAgainBtn.hidden = !(options.tryAgain && lastIssue);
    if (editBtn) editBtn.hidden = !(options.tryAgain && lastIssue);
    backBtn.textContent = backLabel;
    backBtn.hidden = false;
    if (codeHeading) codeHeading.focus();
    /* A live code never auto-clears: only Back (which cancels it on
       the server) or a terminal poll leaves this screen. */
    if (!options.keepLive) {
      resetTimer = setTimeout(showChoices, (resetSeconds || 20) * 1000);
    }
  }

  // Stay on the choice screen and show why the code was not issued.
  function abortToChoices(message) {
    renderChoicePhase(contextInput.value, "");
    choiceError.textContent = "";
    keypadError.textContent = "";
    hintEl.textContent = message;
    scheduleIdleClear();
  }

  // One random key per issue attempt, so a retry cannot create a second code.
  function newIdempotencyKey() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "kiosk-" + Date.now() + "-" +
      Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
  }

  // Refetch config, check the choice and ask the server for a code.
  function createCode(amountMinor, description, opts) {
    opts = opts || {};
    if (creating || outOfService) return;
    /* One key per issue attempt: a double tap, a retry after a lost
       answer, and the duplicate-confirm retry below all reuse it, so
       the server can only ever issue one code for this attempt. */
    if (!opts.idempotencyKey) opts.idempotencyKey = newIdempotencyKey();
    if (contextValue() === undefined) return;
    creating = true;
    lockCreating(true);
    keypadError.textContent = "";
    choiceError.textContent = "";
    var generation = phaseGeneration;
    var typed = contextInput.value;
    /* Every exit unlocks: a stale-config abort, a context the customer
     * must fix, a refusal, a network failure and success alike. */
    function unlockCreating() {
      creating = false;
      lockCreating(false);
    }
    /* Fresh config first, on every path: staff may have changed the fixed
     * amount, the presets, the maximum or what the customer must enter
     * while this screen was open. A failed refetch keeps the cached config
     * and the server still has the last word. The buttons stay locked for
     * the whole attempt, refetch included, so a second tap cannot issue a
     * second code. */
    refreshMe({ quiet: true }).then(function () {
      if (generation !== phaseGeneration || choicePanel.hidden ||
          outOfService) {
        unlockCreating();
        return;
      }
      /* A heartbeat that shared this fetch may have left its connection
       * message here; the attempt below speaks for itself. */
      choiceError.textContent = "";
      if (!me) {
        unlockCreating();
        showChoiceError(t("connectionLost")); if (retryBtn) retryBtn.hidden = false;
        scheduleIdleClear();
        return;
      }
      if (!contextInput.value && typed) contextInput.value = typed;

      if (me.amount_mode === "fixed") {
        if (opts.source !== "fixed") {
          abortToChoices(t("fixedNow"));
          unlockCreating();
          return;
        }
        amountMinor = me.fixed_amount_minor;
        description = me.fixed_label;
      } else {
        if (opts.source === "fixed") {
          abortToChoices(t("chooseAmount"));
          unlockCreating();
          return;
        }
        if (opts.source === "preset") {
          var fresh = (me.presets || [])[opts.presetIndex];
          if (!fresh || fresh.amount_minor !== amountMinor || fresh.label !== description) {
            abortToChoices(t("amountsChanged"));
            unlockCreating();
            return;
          }
        }
        if (opts.source === "keypad" && !customAmountAllowed()) {
          abortToChoices(t("presetOnly"));
          unlockCreating();
          return;
        }
        if (opts.source === "keypad" && amountMinor > amountCap()) {
          keypadError.textContent = fmt("maxAmount", { amount: money(amountCap()) });
          scheduleIdleClear();
          unlockCreating();
          return;
        }
      }

      setupContext();
      if (!contextRequired()) contextInput.value = "";
      var context = contextValue();
      if (context === undefined) {
        scheduleIdleClear();
        unlockCreating();
        return;
      }

      post("/kiosk/api/codes", {
        amount_minor: amountMinor,
        currency: "EUR",
        description: description || null,
        context_value: context,
        idempotency_key: opts.idempotencyKey,
        confirm_duplicate: !!opts.confirmDuplicate
      }, { Authorization: authHeader() }).then(function (result) {
        unlockCreating();
        if (!result.ok) {
          if (result.status === 403) {
            if (result.data && result.data.setup_incomplete) {
              showSetupIncomplete(result.data.error);
            } else {
              showDisabled();
            }
          } else if (result.status === 401) {
            sessionStorage.removeItem(STORE);
            window.location.replace("/kiosk");
          } else if (outOfService) {
            /* The heartbeat took this kiosk out of service while the
             * code was being asked for; that screen already says so. */
          } else if (result.data.field === "context_value") {
            /* The server disagreed, perhaps because the setting changed
             * under this screen: refetch and rerender first, then show the
             * error next to the (possibly new) field, typed value kept. */
            var message = serverText(result.data.error) || t("checkValue");
            var typedBefore = contextInput.value || typed;
            contextDone = false;
            flowStep = "context";
            refreshAndRerender().then(function () {
              if (generation !== phaseGeneration || choicePanel.hidden ||
                  outOfService) return;
              if (contextRequired() && !contextInput.value && typedBefore) {
                contextInput.value = typedBefore;
              }
              if (contextRequired()) {
                contextError.textContent = message;
                contextInput.focus();
              } else {
                showChoiceError(message);
              }
              scheduleIdleClear();
            });
          } else if (result.status === 409 && result.data.duplicate_live) {
            /* A live code for the same plate/order already exists:
               warn before creating a second payable code for what may
               be the same payment. Only an explicit yes retries, with
               the same idempotency key. */
            var proceed = window.confirm(fmt("duplicateLive", {
              ref: result.data.existing_ref
                ? fmt("duplicateRef", { ref: result.data.existing_ref }) : ""
            }));
            if (proceed) {
              opts.confirmDuplicate = true;
              createCode(amountMinor, description, opts);
            } else {
              showChoiceError(t("duplicateNoNew"));
              scheduleIdleClear();
            }
          } else if (result.status === 409) {
            /* A stale amount or maximum: same refetch and rerender, then
             * the error where the customer can see it. */
            var staleMessage = serverText(result.data.error) || t("couldNotCreate");
            var typedBeforeStale = contextInput.value || typed;
            refreshAndRerender().then(function () {
              if (generation !== phaseGeneration || choicePanel.hidden ||
                  outOfService) return;
              if (contextRequired() && !contextInput.value && typedBeforeStale) {
                contextInput.value = typedBeforeStale;
              }
              showChoiceError(staleMessage);
              scheduleIdleClear();
            });
          } else {
            showChoiceError(serverText(result.data.error) || t("couldNotCreate"));
            scheduleIdleClear();
          }
          return;
        }
        phaseGeneration++;
        stopReset();
        clearIdleClear();
        finished = false;
        codeTerminal = false;
        offline = false;
        pollFailures = 0;
        current = result.data;
        ttl = Math.max(1, result.data.expires_at - Math.floor(Date.now() / 1000));

        screen.setAttribute("data-phase", "code");
        choicePanel.hidden = true;
        codePanel.hidden = false;
        /* The value now lives on the code panel only; the typed copy goes,
         * and so do the keypad amount and reason. */
        contextInput.value = "";
        contextError.textContent = "";
        choiceError.textContent = "";
        keypadError.textContent = "";
        reasonEl.value = "";
        cents = 0;
        contextDone = false;
        keypadOpen = false;
        setMoney(keypadAmount, 0);

        /* Kept only so a decline/expiry can offer Try again with the
         * same amount and plate/order. Paid, Done and Next customer
         * all drop it (see finish/showChoices). */
        lastIssue = {
          amount_minor: result.data.amount_minor,
          description: result.data.description,
          source: opts.source,
          presetIndex: opts.presetIndex,
          contextDisplayValue: result.data.context_display_value || ""
        };
        paidCheck.hidden = true;
        codeSummary.hidden = true;
        codeSummary.textContent = "";
        tryAgainBtn.hidden = true;
        if (editBtn) editBtn.hidden = true;
        screen.setAttribute("data-flow-step", "scan");
        markStep("scan");
        setMoney(codeAmount, result.data.amount_minor, result.data.currency);
        codeLabel.textContent = result.data.description || "";
        showCodeContext(codeContextText(result.data));
        codeNote.hidden = true;
        codeNote.textContent = "";
        backBtn.textContent = t("backAmounts");
        backBtn.hidden = false;

        /* The language travels to the phone as an unsigned display
         * hint on the QR address; the signed payload is unchanged. */
        qrEl.src = result.data.qr_svg_url + (LANG === "lt" ? "&lang=lt" : "");
        qrEl.alt = fmt("qrAlt",
          { amount: money(result.data.amount_minor, result.data.currency) });
        qrEl.hidden = false; if (qrEl.parentElement) qrEl.parentElement.hidden = false;
        scanEl.hidden = false;
        scanEl.textContent = t("scanLine");
        refEl.textContent = t("reference") + " " + result.data.ref;

        clockEl.hidden = false;
        showTime(ttl);
        setState("waiting", t("waiting"));
        if (codeHeading) codeHeading.focus();
        stopPolling();
        pollTimer = setInterval(poll, 1000);
        poll();
      }).catch(function () {
        /* A network failure is not an expired code: nothing was shown, so
         * the customer can simply try again once the connection is back.
         * The typed plate or order stays for that retry. */
        unlockCreating();
        if (!outOfService) {
          showChoiceError(t("couldNotReachRetry"));
          if (retryBtn) retryBtn.hidden = false;
          scheduleIdleClear();
        }
      });
    });
  }

  /* The code was created but its picture did not load: say so on the code
     panel instead of leaving a broken image and a live countdown. */
  qrEl.addEventListener("error", function () {
    if (!current || finished || screen.getAttribute("data-phase") !== "code") return;
    setState("error", t("codeNotShown"));
    finish(t("codeNotShownNote"), t("backAmounts"), 20, { keepLive: true });
  });

  refreshMe();
  setInterval(refreshMe, 30000);

  /* The one issuing button, every path. With a plate/order/table the
   * description is that summary; without one the keypad still asks
   * what the payment is for. */
  showCodeBtn.addEventListener("click", function () {
    if (!me || creating) return;
    var sel = currentSelection();
    if (!sel) return;
    if (sel.source === "keypad") {
      if (cents <= 0) {
        keypadError.textContent = t("enterAmountFirst");
        return;
      }
      if (cents > amountCap()) {
        keypadError.textContent = fmt("maxAmount", { amount: money(amountCap()) });
        return;
      }
      var reason = (reasonEl.value || "").trim();
      if (!contextRequired() && !reason) {
        keypadError.textContent = t("sayWhatFor");
        return;
      }
      createCode(cents, contextRequired() ? canonicalContextSummary() : reason,
        { source: "keypad" });
    } else if (sel.source === "fixed") {
      createCode(me.fixed_amount_minor, me.fixed_label, { source: "fixed" });
    } else {
      createCode(sel.amount_minor, sel.label,
        { source: "preset", presetIndex: sel.presetIndex });
    }
  });

  /* Declined/expired: same amount, same plate/order, a fresh code.
   * The details go back to the amount/confirm step first (summary +
   * Edit on top), so if issuing fails the customer sees them and can
   * fix or retry without retyping anything. */
  // Put the last details and amount back for Try again or Edit details.
  function restoreIssue(issue) {
    showChoices({ preserveContext: true });
    contextInput.value = issue.contextDisplayValue;
    contextError.textContent = "";
    contextDone = contextRequired();
    flowStep = me && me.amount_mode === "fixed" ? "confirm" : "amount";
    keypadOpen = false;
    if (issue.source === "preset" && me && me.amount_mode !== "fixed") {
      var preset = (me.presets || [])[issue.presetIndex];
      if (preset) {
        selected = { amount_minor: preset.amount_minor, label: preset.label,
                     source: "preset", presetIndex: issue.presetIndex };
      }
    } else if (issue.source === "keypad" && me && me.amount_mode !== "fixed") {
      cents = issue.amount_minor;
      reasonEl.value = contextRequired() ? "" : (issue.description || "");
      keypadOpen = true;
    }
    renderChoicePhase(contextInput.value, "");
    scheduleIdleClear();
  }

  tryAgainBtn.addEventListener("click", function () {
    if (!lastIssue || creating) return;
    var issue = lastIssue;
    restoreIssue(issue);
    createCode(issue.amount_minor, issue.description,
      { source: issue.source, presetIndex: issue.presetIndex });
  });

  /* Declined/expired, but the details themselves may be wrong: put
   * them back on the choice screen without issuing, so the customer
   * can fix the plate/order or amount first. */
  if (editBtn) {
    editBtn.addEventListener("click", function () {
      if (!lastIssue || creating) return;
      restoreIssue(lastIssue);
      hintEl.textContent = t("hintEdit");
      labelEl.focus();
    });
  }

  contextInput.addEventListener("input", function () {
    contextError.textContent = "";
    updateContinue();
  });

  /* Step 1 -> step 2. Continue is disabled until the value is valid,
   * so this only fires with a plate/order/table the server should
   * accept; contextValue still re-checks and shows any problem. */
  if (continueBtn) {
    continueBtn.addEventListener("click", function () {
      if (!me || creating || outOfService) return;
      if (contextValue() === undefined) return;
      contextDone = true;
      flowStep = me.amount_mode === "fixed" ? "confirm" : "amount";
      choiceError.textContent = "";
      renderChoicePhase(contextInput.value, "");
      labelEl.focus();
      scheduleIdleClear();
    });
  }

  /* Step 2 -> step 1, every value kept: amount selection, keypad
   * cents and reason are still there when Continue is pressed again. */
  if (contextEditBtn) {
    contextEditBtn.addEventListener("click", function () {
      if (!me || creating || outOfService) return;
      contextDone = false;
      flowStep = "context";
      choiceError.textContent = "";
      renderChoicePhase(contextInput.value, "");
      labelEl.focus();
      scheduleIdleClear();
    });
  }
  /* The field is readonly (touch keyboard), but a physical keyboard
   * still types into it, character by character, same rules. */
  contextInput.addEventListener("keydown", function (event) {
    if (!me || creating) return;
    if (event.key === "Enter") {
      event.preventDefault();
      if (flowStep === "context") {
        if (continueBtn && !continueBtn.disabled) continueBtn.click();
      } else if (!showBar.hidden && !showCodeBtn.disabled) {
        showCodeBtn.click();
      }
      return;
    }
    if (event.key === "Backspace") {
      event.preventDefault();
      backspaceContext();
      return;
    }
    if (event.key.length !== 1) return;
    var ch = event.key.toUpperCase();
    var type = me.context_type;
    var ok = type === "order_number" || type === "table"
      ? /[0-9]/.test(ch)
      : type === "custom" ? /[A-Z0-9-]/.test(ch) : /[A-Z0-9]/.test(ch);
    if (!ok) return;
    event.preventDefault();
    appendContext(ch);
  });

  /* Any activity on the amount list keeps the typed value; a minute of
   * none clears it (see scheduleIdleClear). */
  ["input", "click", "keydown"].forEach(function (name) {
    choicePanel.addEventListener(name, function () {
      if (!choicePanel.hidden) scheduleIdleClear();
    });
  });

  /* Back from a live code cancels it on the server first: clearing
     the screen alone would leave the old QR and any scanned phone
     session payable. Only a cancelled (or already terminal) code
     returns to the amounts. If payment already started, or the
     cancel cannot reach the server, the screen stays on this code
     and keeps polling, so nobody starts a second payment. */
  // Back from a live code: cancel it on the server, then return to the amount list.
  function backToAmounts() {
    if (cancelling) return;
    if (!current || codeTerminal) { showChoices({ focus: true }); return; }
    var requestId = current.request_id;
    cancelling = true;
    backBtn.disabled = true;
    post("/kiosk/api/codes/" + requestId + "/cancel", {},
      { Authorization: authHeader() }).then(function (result) {
      cancelling = false;
      backBtn.disabled = false;
      if (!current || current.request_id !== requestId) return;
      if (result.ok) { showChoices({ focus: true }); return; }
      if (result.status === 401) {
        sessionStorage.removeItem(STORE);
        window.location.replace("/kiosk");
        return;
      }
      if (result.status === 403) {
        if (result.data && result.data.setup_incomplete) {
          showSetupIncomplete(result.data.error);
        } else {
          showDisabled();
        }
        return;
      }
      if (result.data.status === "paying") {
        finished = false;
        codeNote.hidden = false;
        codeNote.textContent = t("alreadyStarted");
        backBtn.hidden = true;
        setState("scanned", t("scannedStatus"));
        if (!pollTimer) pollTimer = setInterval(poll, 1000);
        poll();
        return;
      }
      if (result.data.status) {
        /* Paid, declined, expired or timed out in the race: let the
           poll show that final state instead of clearing blindly. */
        finished = false;
        if (!pollTimer) pollTimer = setInterval(poll, 1000);
        poll();
        return;
      }
      codeNote.hidden = false;
      codeNote.textContent = t("couldNotCancel");
    }).catch(function () {
      cancelling = false;
      backBtn.disabled = false;
      if (!current || current.request_id !== requestId) return;
      codeNote.hidden = false;
      codeNote.textContent = t("cancelConnectionLost");
    });
  }
  backBtn.addEventListener("click", backToAmounts);
  keypadBack.addEventListener("click", function () {
    /* Back to the preset amounts inside the same step: the details
     * summary, the typed cents and the reason all stay for a return
     * to the keypad, and a preset selection is still selected. */
    keypadOpen = false;
    keypadError.textContent = "";
    renderChoicePhase(contextInput.value, "");
    labelEl.focus();
    scheduleIdleClear();
  });
  if (retryBtn) {
    retryBtn.addEventListener("click", function () {
      retryBtn.hidden = true;
      choiceError.textContent = "";
      keypadError.textContent = "";
      if (!me) {
        labelEl.textContent = t("loading");
        hintEl.textContent = t("loadingAmounts");
        choicePanel.setAttribute("aria-busy", "true");
      }
      refreshMe();
    });
  }
  /* Language switch: keep what was typed, never interrupt a live code
   * or a code being created. */
  screen.querySelectorAll(".kiosk-lang a").forEach(function (link) {
    link.addEventListener("click", function (event) {
      if (creating || current) { event.preventDefault(); return; }
      saveLangSnapshot();
    });
  });
  /* The footer Safety & privacy link leaves the kiosk screen; keep
   * the typed step for the way back, and never leave mid-issue. */
  screen.querySelectorAll(".kiosk-safety-link").forEach(function (link) {
    link.addEventListener("click", function (event) {
      if (creating || current) { event.preventDefault(); return; }
      saveLangSnapshot();
    });
  });
})();
