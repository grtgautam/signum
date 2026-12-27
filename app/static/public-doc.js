/* Public document pages: mark the current section in the contents rail, and
 * run the FAQ "Open all" control. Native <details> does the open/close work. */
(function () {
  "use strict";

  var links = Array.prototype.slice.call(
    document.querySelectorAll(".doc-toc-nav a[href^='#']")
  );
  var targets = links
    .map(function (a) {
      return document.getElementById(a.getAttribute("href").slice(1));
    })
    .filter(Boolean);

  // Highlight the contents link for the section now in view.
  function markActive(id) {
    links.forEach(function (a) {
      var on = a.getAttribute("href") === "#" + id;
      a.classList.toggle("is-active", on);
      if (on) a.setAttribute("aria-current", "true");
      else a.removeAttribute("aria-current");
    });
  }

  // Open a FAQ item when the URL points at it.
  function openTarget(id) {
    var el = document.getElementById(id);
    if (el && el.tagName === "DETAILS") el.open = true;
    return el;
  }

  if (targets.length) {
    markActive(targets[0].id);

    var queued = false;
    // Work out the current section from the scroll position.
    var update = function () {
      queued = false;
      var line = window.scrollY + 150;
      var current = targets[0].id;
      targets.forEach(function (el) {
        if (el.getBoundingClientRect().top + window.scrollY <= line) current = el.id;
      });
      var atBottom =
        window.innerHeight + window.scrollY >=
        document.documentElement.scrollHeight - 4;
      if (atBottom) current = targets[targets.length - 1].id;
      markActive(current);
    };

    window.addEventListener(
      "scroll",
      function () {
        if (queued) return;
        queued = true;
        window.requestAnimationFrame(update);
      },
      { passive: true }
    );
    window.addEventListener("resize", update);
    update();

    // Open and scroll to the section named by the URL hash.
    var openHash = function () {
      var id = (window.location.hash || "").slice(1);
      var el = id ? openTarget(id) : null;
      if (el) el.scrollIntoView({ block: "start" });
    };
    window.addEventListener("hashchange", openHash);
    openHash();

    links.forEach(function (a) {
      a.addEventListener("click", function () {
        var id = a.getAttribute("href").slice(1);
        openTarget(id);
        markActive(id);
      });
    });
  }

  var toggle = document.querySelector("[data-faq-toggle]");
  var list = document.querySelector("[data-faq-list]");
  if (!toggle || !list) return;

  var items = Array.prototype.slice.call(list.querySelectorAll("details"));
  var syncToggle = function () {
    var open = items.every(function (d) {
      return d.open;
    });
    toggle.textContent = open ? "Close all" : "Open all";
    toggle.setAttribute("aria-expanded", String(open));
  };

  toggle.addEventListener("click", function () {
    var open = !items.every(function (d) {
      return d.open;
    });
    items.forEach(function (d) {
      d.open = open;
    });
    syncToggle();
  });
  items.forEach(function (d) {
    d.addEventListener("toggle", syncToggle);
  });
  syncToggle();
})();
