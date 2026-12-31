/* Homepage steps slideshow: one step at a time, no library.
 * Auto-advance 3 s, on by default. The Auto-play on/off button stops or
 * starts it; arrows, dots, left/right keys and touch swipe also work.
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

  var DELAY = 3000;
  var index = 0;
  var timer = null;
  var autoOn = true;
  var labels = {
    pause: root.getAttribute("data-label-pause") || "Pause",
    play: root.getAttribute("data-label-play") || "Play",
    reduced: root.getAttribute("data-label-reduced") || "Auto-play off",
    autoOn: root.getAttribute("data-label-auto-on") || "Auto-play on",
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

  // Show one slide and its dot. The aria label, visible step caption and
  // screen-reader status always move together, including auto-advance.
  function show(i, announce) {
    index = (i + slides.length) % slides.length;
    for (var n = 0; n < slides.length; n++) {
      var on = n === index;
      var stepLabel = labels.status
        .replace("{n}", String(n + 1))
        .replace("{total}", String(slides.length));
      slides[n].hidden = !on;
      slides[n].classList.toggle("is-active", on);
      slides[n].setAttribute("aria-label", stepLabel);
      var caption = slides[n].querySelector(".lp-step-index");
      if (caption) caption.textContent = stepLabel;
    }
    for (var d = 0; d < dots.length; d++) {
      var active = d === index;
      dots[d].classList.toggle("is-active", active);
      if (active) dots[d].setAttribute("aria-current", "true");
      else dots[d].removeAttribute("aria-current");
    }
    if (statusEl) {
      statusEl.textContent = labels.status
        .replace("{n}", String(index + 1))
        .replace("{total}", String(slides.length));
    }
  }

  // Sync the pause/play button text with the current state.
  function updateToggle() {
    if (!toggleBtn) return;
    toggleBtn.setAttribute("aria-pressed", String(autoOn));
    toggleBtn.setAttribute("aria-label", autoOn ? labels.pauseAria : labels.playAria);
    if (toggleText) toggleText.textContent = autoOn ? labels.autoOn : labels.reduced;
  }

  // Restart or stop the timer based on auto-play and page visibility.
  function sync() {
    stop();
    updateToggle();
    if (document.hidden || !autoOn) return;
    timer = setInterval(function () {
      show(index + 1, true);
    }, DELAY);
  }

  // Move to a slide and restart the timer.
  function go(i, announce) {
    show(i, announce);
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
      autoOn = !autoOn;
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

  show(0, false);
  sync();
})();
