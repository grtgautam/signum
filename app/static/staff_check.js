/* Staff check: switch the field label, placeholder, example and help to
 * match the chosen context type without a round trip; bring the result
 * into view on a phone, then clear the result and the typed value after
 * 60 seconds so a checked value does not stay on a shared screen.
 * Progressive enhancement only: the page and result are server-rendered
 * and correct without this script. */
(function () {
  "use strict";
  var typeSelect = document.querySelector("[data-check-type]");
  var labelEl = document.querySelector("[data-check-label]");
  var input = document.querySelector("[data-check-value]");
  var helpEl = document.querySelector("[data-check-help]");

  if (typeSelect) {
    typeSelect.addEventListener("change", function () {
      var option = typeSelect.options[typeSelect.selectedIndex];
      if (!option) return;
      var label = option.getAttribute("data-label") || option.textContent;
      if (labelEl) labelEl.textContent = label + " (exact)";
      if (input) {
        var placeholder = option.getAttribute("data-placeholder");
        if (placeholder) input.placeholder = placeholder;
        var inputmode = option.getAttribute("data-inputmode");
        if (inputmode) input.setAttribute("inputmode", inputmode);
        input.value = "";
        input.focus();
      }
      if (helpEl) {
        var help = option.getAttribute("data-help");
        if (help) helpEl.textContent = help;
      }
    });
  }

  var result = document.querySelector("[data-staff-check-result]");
  if (!result) return;
  var seconds = parseInt(result.getAttribute("data-auto-clear") || "60", 10);
  if (isNaN(seconds) || seconds <= 0) seconds = 60;
  var countdown = result.querySelector("[data-clear-countdown]");
  var cleared = document.querySelector("[data-staff-check-cleared]");

  // Hide the result, clear the typed value, and optionally reset the form.
  function clear(resetForm) {
    result.hidden = true;
    result.textContent = "";
    if (input) input.value = "";
    if (resetForm) {
      var checkForm = document.querySelector(".staff-check-form");
      if (checkForm && checkForm.reset) {
        checkForm.reset();
        if (input) input.value = "";
      }
    }
    if (cleared) cleared.hidden = false;
  }

  /* The form is tall on a phone, so the result starts below the
   * fold. Scroll it to the top of the viewport and move focus to it
   * (tabindex="-1") so keyboard/screen-reader users land on it too.
   * Instant, not smooth: staff are glancing, not browsing. */
  result.scrollIntoView({ block: "start", behavior: "auto" });
  result.focus({ preventScroll: true });

  var again = result.querySelector("[data-staff-check-again]");
  if (again) {
    again.addEventListener("click", function () {
      clear(true);
      var form = document.querySelector(".staff-check-form");
      if (form) form.scrollIntoView({ block: "start", behavior: "auto" });
      if (input) input.focus();
    });
  }

  if (countdown) countdown.textContent = String(seconds);
  var timer = setInterval(function () {
    seconds -= 1;
    if (countdown) countdown.textContent = String(Math.max(seconds, 0));
    if (seconds <= 0) {
      clearInterval(timer);
      clear(false);
    }
  }, 1000);
})();
