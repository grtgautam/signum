/* Shown-once secret helpers: copy, download, print, and the "I saved it"
 * tick that unlocks the continue button/link. Progressive enhancement:
 * the secret itself is always readable text on the page, a required tick
 * inside a form still blocks that form without this script, and a gated
 * link simply stays a normal link if the script never runs. Nothing is
 * sent anywhere: copy and download happen in this browser only. */
(function () {
  "use strict";

  // Show a short message on a button, then put its normal label back.
  function feedback(button, text) {
    var original = button.getAttribute("data-label") || button.textContent;
    button.setAttribute("data-label", original);
    button.textContent = text;
    setTimeout(function () { button.textContent = original; }, 1800);
  }

  // Read the text of the page element named by a data attribute.
  function targetText(button, attr) {
    var id = button.getAttribute(attr);
    var node = id && document.getElementById(id);
    return node ? node.innerText.trim() : "";
  }

  // Copy text with the Clipboard API, or with a hidden textarea as fallback.
  function copyText(text, button) {
    // Tell the user the copy worked.
    function done() { feedback(button, "Copied"); }
    // Old-browser copy path using a hidden textarea.
    function fallback() {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try {
        if (document.execCommand("copy")) done();
        else feedback(button, "Select the text and copy it");
      } catch (err) {
        feedback(button, "Select the text and copy it");
      }
      document.body.removeChild(area);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, fallback);
    } else {
      fallback();
    }
  }

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-copy-text], [data-copy-target]"),
    function (button) {
      button.addEventListener("click", function () {
        var text = button.getAttribute("data-copy-text") ||
          targetText(button, "data-copy-target");
        if (text) copyText(text, button);
      });
    }
  );

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-download-target]"),
    function (button) {
      button.addEventListener("click", function () {
        var heading = button.getAttribute("data-download-heading") || "";
        var body = targetText(button, "data-download-target");
        if (!body) return;
        var text = (heading ? heading + "\n\n" : "") + body + "\n";
        var blob = new Blob([text], { type: "text/plain;charset=utf-8" });
        var url = URL.createObjectURL(blob);
        var link = document.createElement("a");
        link.href = url;
        link.download = button.getAttribute("data-download-name") ||
          "signum-kiosk-signin-code.txt";
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
        feedback(button, "Downloaded");
      });
    }
  );

  Array.prototype.forEach.call(
    document.querySelectorAll("[data-print-page]"),
    function (button) {
      button.addEventListener("click", function () { window.print(); });
    }
  );

  /* Save tick gate: elements with data-gated-by="<tick id>" stay locked
   * until that tick is ticked. Buttons get disabled; links get
   * aria-disabled and their click is stopped. */
  Array.prototype.forEach.call(
    document.querySelectorAll("[data-save-gate]"),
    function (tick) {
      var gateId = tick.getAttribute("data-save-gate");
      var gated = Array.prototype.slice.call(
        document.querySelectorAll('[data-gated-by="' + gateId + '"]')
      );
      // Lock or unlock the gated controls from the tick state.
      function apply() {
        gated.forEach(function (node) {
          if (node.tagName === "BUTTON" || node.tagName === "INPUT") {
            node.disabled = !tick.checked;
          } else {
            node.setAttribute("aria-disabled", tick.checked ? "false" : "true");
            node.classList.toggle("is-gated", !tick.checked);
          }
        });
      }
      gated.forEach(function (node) {
        node.addEventListener("click", function (event) {
          if (!tick.checked) {
            event.preventDefault();
            tick.focus();
          }
        });
      });
      tick.addEventListener("change", apply);
      apply();
    }
  );

  /* "Done" buttons that only hide the secret card on this screen. The
   * secret is not stored or re-shown; hiding is a screen tidy-up after
   * the save tick, for shared screens. */
  Array.prototype.forEach.call(
    document.querySelectorAll("[data-hide-target]"),
    function (button) {
      button.addEventListener("click", function () {
        var node = document.getElementById(
          button.getAttribute("data-hide-target")
        );
        if (node) node.hidden = true;
      });
    }
  );
})();
