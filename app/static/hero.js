/* Homepage steps slideshow: one step at a time, no library.
 * Auto-advance 6 s, pausing on hover and focus. Pause/play, arrows,
 * dots, left/right keys, touch swipe and reduced-motion support.
 */
(function () {
  "use strict";

  var root = document.querySelector("[data-slideshow]");
  if (!root) return;

  var slides = Array.prototype.slice.call(root.querySelectorAll("[data-slide]"));
  var dots = Array.prototype.slice.call(root.querySelectorAll("[data-slide-dot]"));
  var prevBtn = root.querySelector("[data-slide-prev]");
  var nextBtn = root.querySelector("[data-slide-next]");
  var toggleBtn = root.querySelector("[data-slide-toggle]");
  var toggleText = root.querySelector("[data-slide-toggle-text]");
  var statusEl = root.querySelector("[data-slide-status]");
  if (slides.length < 2) return;

  var DELAY = 6000;
  var index = 0;
  var timer = null;
  var held = false;
  var userPaused = false;
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  var labels = {
    pause: root.getAttribute("data-label-pause") || "Pause",
    play: root.getAttribute("data-label-play") || "Play",
    reduced: root.getAttribute("data-label-reduced") || "Auto-play off",
    pauseAria: root.getAttribute("data-label-pause-aria") || "Pause slideshow",
    playAria: root.getAttribute("data-label-play-aria") || "Play slideshow",
    status: root.getAttribute("data-status-format") || "Step {n} of {total}"
  };

  // Stop the auto-advance timer.
  function stop() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  // Show one slide and its dot; announce tells screen readers the step.
  function show(i, announce) {
    index = (i + slides.length) % slides.length;
    for (var n = 0; n < slides.length; n++) {
      var on = n === index;
      slides[n].hidden = !on;
      slides[n].classList.toggle("is-active", on);
    }
    for (var d = 0; d < dots.length; d++) {
      var active = d === index;
      dots[d].classList.toggle("is-active", active);
      if (active) dots[d].setAttribute("aria-current", "true");
      else dots[d].removeAttribute("aria-current");
    }
    if (announce && statusEl) {
      statusEl.textContent = labels.status
        .replace("{n}", String(index + 1))
        .replace("{total}", String(slides.length));
    }
  }

  // Sync the pause/play button text with the current state.
  function updateToggle() {
    if (!toggleBtn) return;
    if (reduced.matches) {
      toggleBtn.disabled = true;
      toggleBtn.setAttribute("aria-pressed", "true");
      toggleBtn.setAttribute("aria-label", labels.reduced);
      if (toggleText) toggleText.textContent = labels.reduced;
      return;
    }
    toggleBtn.disabled = false;
    toggleBtn.setAttribute("aria-pressed", String(userPaused));
    toggleBtn.setAttribute("aria-label", userPaused ? labels.playAria : labels.pauseAria);
    if (toggleText) toggleText.textContent = userPaused ? labels.play : labels.pause;
  }

  // Restart or stop the timer based on pause, hover, focus and page visibility.
  function sync() {
    stop();
    updateToggle();
    if (reduced.matches || document.hidden || userPaused || held) return;
    timer = setInterval(function () {
      show(index + 1, false);
    }, DELAY);
  }

  // Move to a slide and restart the timer.
  function go(i, announce) {
    show(i, announce);
    sync();
  }

  // Hold or release auto-play on hover or focus.
  function setHeld(next) {
    if (held === next) return;
    held = next;
    sync();
  }

  if (prevBtn) {
    prevBtn.addEventListener("click", function () {
      go(index - 1, true);
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", function () {
      go(index + 1, true);
    });
  }
  for (var d = 0; d < dots.length; d++) {
    (function (n) {
      dots[n].addEventListener("click", function () {
        go(n, true);
      });
    })(d);
  }
  if (toggleBtn) {
    toggleBtn.addEventListener("click", function () {
      userPaused = !userPaused;
      /* An explicit Play also clears the hover/focus hold until the
         pointer or focus leaves and comes back. */
      if (!userPaused) held = false;
      sync();
    });
  }

  root.addEventListener("keydown", function (e) {
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      go(index - 1, true);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      go(index + 1, true);
    }
  });

  root.addEventListener("pointerenter", function (e) {
    if (e.pointerType === "touch") return;
    setHeld(true);
  });
  root.addEventListener("pointerleave", function (e) {
    if (e.pointerType === "touch") return;
    setHeld(false);
  });
  root.addEventListener("focusin", function () {
    setHeld(true);
  });
  root.addEventListener("focusout", function () {
    if (!root.contains(document.activeElement)) setHeld(false);
  });

  /* Touch swipe: a short horizontal drag moves one step. Vertical
     scrolling stays with the page because touch-action is pan-y. */
  var startX = 0;
  var startY = 0;
  var tracking = false;
  root.addEventListener("pointerdown", function (e) {
    if (e.pointerType !== "touch") return;
    tracking = true;
    startX = e.clientX;
    startY = e.clientY;
  });
  root.addEventListener("pointerup", function (e) {
    if (!tracking) return;
    tracking = false;
    var dx = e.clientX - startX;
    var dy = e.clientY - startY;
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy)) {
      go(index + (dx < 0 ? 1 : -1), true);
    }
  });
  root.addEventListener("pointercancel", function () {
    tracking = false;
  });

  document.addEventListener("visibilitychange", sync);

  if (reduced.addEventListener) {
    reduced.addEventListener("change", sync);
  } else if (reduced.addListener) {
    reduced.addListener(sync);
  }

  show(0, false);
  sync();
})();
