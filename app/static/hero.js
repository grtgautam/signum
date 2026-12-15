/* Home-page hero slideshow: three photos, fade every 6 s, no library. */
(function () {
  var root = document.querySelector('[data-hero-slideshow]');
  if (!root) return;

  var slides = root.querySelectorAll('.lp-slide');
  var imgs = root.querySelectorAll('.lp-slide img');
  var dots = root.querySelectorAll('.lp-dot');
  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  var index = 0;
  var timer = null;
  var held = false;

  function load(i) {
    var img = imgs[i];
    if (img && img.dataset.src) {
      img.src = img.dataset.src;
      img.removeAttribute('data-src');
    }
  }

  function show(i) {
    index = i;
    for (var n = 0; n < slides.length; n++) {
      var on = n === i;
      slides[n].classList.toggle('is-active', on);
      slides[n].setAttribute('aria-hidden', on ? 'false' : 'true');
    }
    for (var d = 0; d < dots.length; d++) {
      if (d === i) {
        dots[d].setAttribute('aria-current', 'true');
      } else {
        dots[d].removeAttribute('aria-current');
      }
    }
  }

  function stop() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function start() {
    stop();
    if (reduced.matches || document.hidden || held) return;
    timer = setInterval(function () {
      var next = (index + 1) % slides.length;
      load(next);
      show(next);
    }, 6000);
  }

  for (var d = 0; d < dots.length; d++) {
    dots[d].addEventListener('click', function (i) {
      load(i);
      show(i);
      start();
    }.bind(null, d));
  }

  root.addEventListener('pointerenter', function () { held = true; stop(); });
  root.addEventListener('pointerleave', function () { held = false; start(); });
  root.addEventListener('focusin', function () { held = true; stop(); });
  root.addEventListener('focusout', function () {
    if (!root.contains(document.activeElement)) { held = false; start(); }
  });

  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { stop(); } else { start(); }
  });

  if (reduced.addEventListener) {
    reduced.addEventListener('change', function () {
      if (reduced.matches) { stop(); show(0); } else { start(); }
    });
  }

  /* the second photo waits for the page load, then loads while the page is idle */
  function warm() {
    if (document.hidden) return;
    load(1);
  }
  if ('requestIdleCallback' in window) {
    requestIdleCallback(warm, { timeout: 3000 });
  } else {
    setTimeout(warm, 1500);
  }

  start();
})();

/* Three-step interactive walkthrough in #how. */
(function () {
  var root = document.querySelector('[data-stepper]');
  if (!root) return;

  var slides = root.querySelectorAll('.lp-band-slide');
  var tabs = document.querySelectorAll('[data-step-tab]');
  var badge = root.querySelector('[data-step-badge]');
  var titleEl = root.querySelector('[data-step-title]');
  var descEl = root.querySelector('[data-step-desc]');
  var prevBtn = root.querySelector('[data-step-prev]');
  var nextBtn = root.querySelector('[data-step-next]');

  var steps = [
    {
      badge: 'Step 01 of 03',
      title: 'The shop makes the code',
      desc: 'The kiosk asks Signum for a code for this amount.'
    },
    {
      badge: 'Step 02 of 03',
      title: 'The phone checks it',
      desc: "The phone reads the code and confirms the shop's signature before it shows the amount."
    },
    {
      badge: 'Step 03 of 03',
      title: 'The payment is recorded',
      desc: 'The console keeps the payment with its reference and its time.'
    }
  ];

  var current = 0;
  var timer = null;
  var held = false;
  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');

  function stop() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function start() {
    stop();
    if (reduced.matches || document.hidden || held) return;
    timer = setInterval(function () {
      render((current + 1) % steps.length);
    }, 6000);
  }

  function render(idx) {
    current = Math.max(0, Math.min(steps.length - 1, idx));
    for (var i = 0; i < slides.length; i++) {
      var on = i === current;
      slides[i].classList.toggle('is-active', on);
      slides[i].setAttribute('aria-hidden', on ? 'false' : 'true');
    }
    for (var j = 0; j < tabs.length; j++) {
      var active = j === current;
      tabs[j].classList.toggle('is-active', active);
      if (active) tabs[j].setAttribute('aria-current', 'step');
      else tabs[j].removeAttribute('aria-current');
    }
    var item = steps[current];
    if (badge) badge.textContent = item.badge;
    if (titleEl) titleEl.textContent = item.title;
    if (descEl) descEl.textContent = item.desc;
    if (prevBtn) prevBtn.disabled = current === 0;
    if (nextBtn) {
      nextBtn.textContent = current === steps.length - 1 ? 'Back to step 01' : 'Next step \u2192';
    }
  }

  if (prevBtn) {
    prevBtn.addEventListener('click', function () {
      if (current > 0) render(current - 1);
      start();
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener('click', function () {
      render(current === steps.length - 1 ? 0 : current + 1);
      start();
    });
  }
  for (var k = 0; k < tabs.length; k++) {
    (function (idx) {
      tabs[idx].addEventListener('click', function () { render(idx); start(); });
      tabs[idx].addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          render(idx);
          start();
        }
      });
    })(k);
  }

  root.addEventListener('pointerenter', function () { held = true; stop(); });
  root.addEventListener('pointerleave', function () { held = false; start(); });
  root.addEventListener('focusin', function () { held = true; stop(); });
  root.addEventListener('focusout', function () {
    if (!root.contains(document.activeElement)) { held = false; start(); }
  });
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stop(); else start();
  });

  render(0);
  start();
})();
