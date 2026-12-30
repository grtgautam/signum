/* Small page helpers: countdown, confirmations, copy, print, auto-submit and
 * the transaction drawer. No inline event handlers: the CSP allows scripts from
 * this origin only. Every helper fails softly so the plain page still works.
 */
(function () {
  "use strict";

  /* Password show/hide on the sign-in form. Moved out of an inline
   * script because the CSP allows scripts from this origin only. */
  Array.prototype.forEach.call(document.querySelectorAll("[data-toggle-password]"), function (btn) {
    var input = document.getElementById(btn.getAttribute("aria-controls"));
    if (!input) return;
    btn.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-pressed", show ? "true" : "false");
      input.focus();
    });
  });

  /* Operator console sidebar: highlight the section in view and on click. */
  var opsLinks = Array.prototype.slice.call(document.querySelectorAll("[data-ops-link]"));
  if (opsLinks.length) {
    // Mark one operator sidebar link as the active section.
    var activateOps = function (id) {
      opsLinks.forEach(function (link) {
        var on = link.getAttribute("data-ops-link") === id;
        link.classList.toggle("active", on);
        if (on) link.setAttribute("aria-current", "true");
        else link.removeAttribute("aria-current");
      });
    };
    opsLinks.forEach(function (link) {
      link.addEventListener("click", function () {
        activateOps(link.getAttribute("data-ops-link"));
      });
    });
    if ("IntersectionObserver" in window) {
      var opsIds = opsLinks.map(function (link) { return link.getAttribute("data-ops-link"); });
      // Update the active link as each section scrolls into view.
      var opsObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) activateOps(entry.target.id);
        });
      }, { rootMargin: "-35% 0px -55% 0px", threshold: 0 });
      opsIds.forEach(function (id) {
        var section = document.getElementById(id);
        if (section) opsObserver.observe(section);
      });
    }
  }

  /* Countdown for a payment session. It stops at zero; it never goes negative. */
  var countdown = document.getElementById("countdown");
  if (countdown) {
    var left = parseInt(countdown.getAttribute("data-seconds") || "300", 10);
    var render = function () {
      var minutes = Math.floor(left / 60);
      var seconds = String(left % 60).padStart(2, "0");
      countdown.textContent = minutes + ":" + seconds;
      if (left <= 0) {
        clearInterval(timer);
        countdown.textContent = "0:00";
        return;
      }
      left -= 1;
    };
    render();
    var timer = setInterval(render, 1000);
  }

  /* Double submit guard. The wallet button and the card form post to the same
     endpoint, so one send locks both of them. */
  var payforms = document.querySelectorAll("form[data-payform]");
  if (payforms.length) {
    var paySent = false;
    // Disable every submit button of the pay form and show a loading text.
    var lockPayButtons = function (text) {
      Array.prototype.forEach.call(
        document.querySelectorAll("form[data-payform] button[type=submit]"),
        function (button) {
          button.disabled = true;
          if (text) {
            button.classList.add("is-loading");
            button.textContent = text;
          }
        }
      );
    };
    Array.prototype.forEach.call(payforms, function (form) {
      form.addEventListener("submit", function (event) {
        if (paySent) {
          event.preventDefault();
          return;
        }
        paySent = true;
        lockPayButtons("Paying…");
      });
    });
  }

  /* Copy buttons carry the text in data-copy, or in data-link for an invitation. */
  Array.prototype.forEach.call(document.querySelectorAll("[data-copy], [data-link]"), function (button) {
    button.addEventListener("click", function () {
      var text = button.getAttribute("data-copy") || button.getAttribute("data-link");
      if (!navigator.clipboard || !text) return;
      navigator.clipboard.writeText(text).then(function () {
        var original = button.textContent;
        button.textContent = document.documentElement.lang === "lt" ? "Nukopijuota" : "Copied";
        setTimeout(function () { button.textContent = original; }, 1500);
      });
    });
  });

  /* Give every dashboard table cell a data-label from its column heading,
     so narrow screens can stack rows cleanly without cutting columns. */
  Array.prototype.forEach.call(document.querySelectorAll(".page-app .table"), function (table) {
    var heads = Array.prototype.map.call(table.querySelectorAll("thead th"), function (th) {
      return (th.textContent || "").trim();
    });
    if (!heads.length) return;
    Array.prototype.forEach.call(table.querySelectorAll("tbody td"), function (cell) {
      if (cell.hasAttribute("data-label")) return;
      var index = 0;
      var node = cell;
      while ((node = node.previousElementSibling)) index += 1;
      if (heads[index]) cell.setAttribute("data-label", heads[index]);
    });
  });

  /* Forms that change state ask once in a real dialog with Cancel and
     Confirm. Falls back to window.confirm only when <dialog> is absent. */
  var confirmDialog = null;
  // Build the shared confirm dialog once and reuse it.
  function ensureConfirmDialog() {
    if (confirmDialog) return confirmDialog;
    confirmDialog = document.createElement("dialog");
    confirmDialog.className = "confirm-dialog";
    confirmDialog.id = "confirm-dialog";
    confirmDialog.setAttribute("aria-labelledby", "confirm-dialog-title");
    var body = document.createElement("div");
    body.className = "confirm-dialog-body";
    var title = document.createElement("h2");
    title.className = "confirm-dialog-title";
    title.id = "confirm-dialog-title";
    title.textContent = "Confirm action";
    var message = document.createElement("p");
    message.className = "confirm-dialog-message";
    var actions = document.createElement("div");
    actions.className = "confirm-dialog-actions";
    var cancel = document.createElement("button");
    cancel.className = "btn btn-secondary";
    cancel.type = "button";
    cancel.setAttribute("data-confirm-cancel", "");
    cancel.textContent = "Cancel";
    var ok = document.createElement("button");
    ok.className = "btn btn-primary";
    ok.type = "button";
    ok.setAttribute("data-confirm-ok", "");
    ok.textContent = "Confirm";
    actions.appendChild(cancel);
    actions.appendChild(ok);
    body.appendChild(title);
    body.appendChild(message);
    body.appendChild(actions);
    confirmDialog.appendChild(body);
    document.body.appendChild(confirmDialog);
    return confirmDialog;
  }
  Array.prototype.forEach.call(document.querySelectorAll("form[data-confirm]"), function (form) {
    form.addEventListener("submit", function (event) {
      if (form.getAttribute("data-confirmed") === "1") return;
      var text = form.getAttribute("data-confirm") || "Are you sure?";
      if (typeof HTMLDialogElement !== "function" || !("showModal" in HTMLDialogElement.prototype)) {
        if (!window.confirm(text)) event.preventDefault();
        return;
      }
      event.preventDefault();
      var dialog = ensureConfirmDialog();
      dialog.querySelector(".confirm-dialog-message").textContent = text;
      var cancelButton = dialog.querySelector("[data-confirm-cancel]");
      var okButton = dialog.querySelector("[data-confirm-ok]");
      // Close the dialog and remove its one-time listeners.
      function close() {
        cancelButton.removeEventListener("click", onCancel);
        okButton.removeEventListener("click", onOk);
        if (dialog.open) dialog.close();
      }
      // Cancel: close the dialog and submit nothing.
      function onCancel() { close(); }
      // Confirm: mark the form as confirmed, then submit it.
      function onOk() {
        close();
        form.setAttribute("data-confirmed", "1");
        if (typeof form.requestSubmit === "function") {
          form.requestSubmit();
        } else {
          HTMLFormElement.prototype.submit.call(form);
        }
      }
      cancelButton.addEventListener("click", onCancel);
      okButton.addEventListener("click", onOk);
      dialog.addEventListener("close", function () {
        cancelButton.removeEventListener("click", onCancel);
        okButton.removeEventListener("click", onOk);
      }, { once: true });
      dialog.showModal();
    });
  });

  Array.prototype.forEach.call(document.querySelectorAll("[data-print]"), function (button) {
    button.addEventListener("click", function () { window.print(); });
  });

  /* Dashboard filter dropdowns: replace the native select popup with an
     in-page listbox that opens on click, touch and keyboard. The real
     <select> stays in the form, so submission and the no-JS fallback
     keep working. */
  var selectCount = 0;
  var openSelectClose = null;
  function enhanceFilterSelect(select) {
    if (!select || select.getAttribute("data-enhanced-select") === "1") return;
    select.setAttribute("data-enhanced-select", "1");
    var wrap = document.createElement("div");
    wrap.className = "select-wrap";
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    select.classList.add("select-native");
    select.setAttribute("tabindex", "-1");
    select.setAttribute("aria-hidden", "true");

    selectCount += 1;
    var uid = "filter-select-" + selectCount;
    var label = select.id
      ? document.querySelector('label[for="' + select.id + '"]') : null;
    if (!label) label = select.closest("label");
    var toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "select-toggle";
    toggle.id = uid + "-toggle";
    toggle.setAttribute("aria-haspopup", "listbox");
    toggle.setAttribute("aria-expanded", "false");
    var valueSpan = document.createElement("span");
    valueSpan.className = "select-toggle-value";
    valueSpan.id = uid + "-value";
    var caret = document.createElement("span");
    caret.className = "select-caret";
    caret.setAttribute("aria-hidden", "true");
    toggle.appendChild(valueSpan);
    toggle.appendChild(caret);

    var menu = document.createElement("ul");
    menu.className = "select-menu";
    menu.id = uid + "-menu";
    menu.setAttribute("role", "listbox");
    menu.hidden = true;

    var options = Array.prototype.slice.call(select.options);
    var activeIndex = Math.max(0, select.selectedIndex);
    options.forEach(function (option, index) {
      var item = document.createElement("li");
      item.className = "select-option";
      item.id = uid + "-option-" + index;
      item.setAttribute("role", "option");
      item.setAttribute("data-value", option.value);
      item.textContent = option.textContent;
      item.addEventListener("click", function (event) {
        event.preventDefault();
        choose(index, true);
      });
      item.addEventListener("mousemove", function () {
        if (activeIndex !== index) setActive(index);
      });
      menu.appendChild(item);
    });

    if (label) {
      if (!label.id) label.id = uid + "-label";
      label.htmlFor = toggle.id;
      toggle.setAttribute("aria-labelledby", label.id + " " + valueSpan.id);
    } else {
      toggle.setAttribute("aria-label",
        select.getAttribute("aria-label") || select.name || "Filter");
    }
    wrap.appendChild(toggle);
    wrap.appendChild(menu);

    function optionNodes() {
      return Array.prototype.slice.call(menu.querySelectorAll('[role="option"]'));
    }
    function sync() {
      var current = select.options[select.selectedIndex];
      valueSpan.textContent = current ? current.textContent : "";
      optionNodes().forEach(function (item, index) {
        item.setAttribute("aria-selected",
          index === select.selectedIndex ? "true" : "false");
      });
    }
    function setActive(index) {
      var nodes = optionNodes();
      if (!nodes.length) return;
      if (index < 0) index = nodes.length - 1;
      if (index >= nodes.length) index = 0;
      activeIndex = index;
      nodes.forEach(function (item, i) {
        item.classList.toggle("is-active", i === activeIndex);
      });
      toggle.setAttribute("aria-activedescendant", nodes[activeIndex].id);
      if (nodes[activeIndex].scrollIntoView) {
        nodes[activeIndex].scrollIntoView({ block: "nearest" });
      }
    }
    function close(restoreFocus) {
      if (menu.hidden) return;
      menu.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      wrap.classList.remove("is-open");
      toggle.removeAttribute("aria-activedescendant");
      if (openSelectClose === close) openSelectClose = null;
      if (restoreFocus) toggle.focus();
    }
    function open() {
      if (openSelectClose && openSelectClose !== close) openSelectClose(false);
      openSelectClose = close;
      menu.hidden = false;
      toggle.setAttribute("aria-expanded", "true");
      wrap.classList.add("is-open");
      setActive(Math.max(0, select.selectedIndex));
    }
    function choose(index, dispatchChange) {
      if (index < 0 || index >= select.options.length) return;
      select.selectedIndex = index;
      sync();
      close(true);
      if (dispatchChange) {
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
    function typeahead(key) {
      var nodes = optionNodes();
      var start = select.selectedIndex + 1;
      for (var offset = 0; offset < nodes.length; offset += 1) {
        var i = (start + offset) % nodes.length;
        if (nodes[i].textContent.trim().toLowerCase().indexOf(key) === 0) {
          if (menu.hidden) open();
          setActive(i);
          return true;
        }
      }
      return false;
    }

    toggle.addEventListener("click", function (event) {
      event.preventDefault();
      if (menu.hidden) open(); else close(true);
    });
    toggle.addEventListener("keydown", function (event) {
      var key = event.key;
      if (key === "ArrowDown" || key === "ArrowUp") {
        event.preventDefault();
        if (menu.hidden) open();
        else setActive(activeIndex + (key === "ArrowDown" ? 1 : -1));
      } else if (key === "Home" || key === "End") {
        if (!menu.hidden) {
          event.preventDefault();
          setActive(key === "Home" ? 0 : select.options.length - 1);
        }
      } else if (key === "Enter" || key === " ") {
        event.preventDefault();
        if (menu.hidden) open();
        else choose(activeIndex, true);
      } else if (key === "Escape") {
        if (!menu.hidden) {
          event.preventDefault();
          close(true);
        }
      } else if (key === "Tab") {
        close(false);
      } else if (key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
        if (typeahead(key.toLowerCase())) event.preventDefault();
      }
    });
    select.addEventListener("change", function () {
      if (!menu.hidden) close(false);
      sync();
    });
    sync();
  }

  Array.prototype.forEach.call(
    document.querySelectorAll("form.filters select, form.location-switch select"),
    enhanceFilterSelect
  );
  document.addEventListener("click", function (event) {
    if (openSelectClose && event.target && event.target.closest &&
        !event.target.closest(".select-wrap")) {
      openSelectClose(false);
    }
  });

  /* A location switcher sends the form when the select changes. Without this
     script the form still has a "Show" button inside <noscript>. */
  Array.prototype.forEach.call(document.querySelectorAll("select[data-autosubmit]"), function (select) {
    select.addEventListener("change", function () {
      if (select.form) select.form.submit();
    });
  });

  /* Whole-row links: a click anywhere on the row opens the same address as the
     link in it, except on a link, button, form or field inside the row. */
  Array.prototype.forEach.call(document.querySelectorAll("tr[data-row-href]"), function (row) {
    row.addEventListener("click", function (event) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (event.target.closest("a, button, input, select, textarea, label, form")) return;
      window.location.href = row.getAttribute("data-row-href");
    });
  });

  /* Transaction drawer. The link still works as a normal page if the fetch or
     the dialog API is unavailable, or if scripting is off. */
  var dialog = document.getElementById("drawer");
  var body = document.getElementById("drawer-body");
  if (dialog && body && typeof dialog.showModal === "function") {
    Array.prototype.forEach.call(document.querySelectorAll("a[data-drawer]"), function (link) {
      link.addEventListener("click", function (event) {
        event.preventDefault();
        fetch(link.getAttribute("href"), { headers: { "X-Requested-With": "drawer" } })
          .then(function (response) {
            if (!response.ok) throw new Error("not found");
            return response.text();
          })
          .then(function (html) {
            var page = new DOMParser().parseFromString(html, "text/html");
            var content = page.querySelector(".card.wide") || page.querySelector(".content");
            body.innerHTML = content ? content.innerHTML : "<p>Nothing to show.</p>";
            dialog.showModal();
          })
          .catch(function () { window.location.href = link.getAttribute("href"); });
      });
    });

    Array.prototype.forEach.call(document.querySelectorAll("[data-drawer-close]"), function (button) {
      button.addEventListener("click", function () { dialog.close(); });
    });

    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) dialog.close();
    });
  }

  /* Timed redirect on the 404 page. */
  var redirectNote = document.getElementById("redirect-note");
  if (redirectNote) {
    var target = redirectNote.getAttribute("data-redirect") || "/";
    var secs = parseInt(redirectNote.getAttribute("data-seconds") || "10", 10) || 10;
    // Update the countdown text, then go to the target at zero.
    var updateNote = function () {
      redirectNote.textContent = "Redirecting to the home page in " + secs + " s\u2026";
      if (secs <= 0) {
        clearInterval(redirectTimer);
        window.location.replace(target);
        return;
      }
      secs -= 1;
    };
    updateNote();
    var redirectTimer = setInterval(updateNote, 1000);
  }

  /* Organisation logo upload: no file chosen yet means Save logo is off. */
  Array.prototype.forEach.call(document.querySelectorAll("form[data-logo-form]"), function (form) {
    var input = form.querySelector('input[type="file"]');
    var button = form.querySelector("[data-logo-submit]");
    if (!input || !button) return;
    var sync = function () { button.disabled = !(input.files && input.files.length); };
    input.addEventListener("change", sync);
    sync();
  });

  /* Close organisation: enable the button only when the name matches exactly. */
  Array.prototype.forEach.call(document.querySelectorAll("form[data-close-form]"), function (form) {
    var input = form.querySelector("[data-close-input]");
    var button = form.querySelector("[data-close-submit]");
    var wanted = form.getAttribute("data-org-name") || "";
    if (!input || !button) return;
    var sync = function () { button.disabled = input.value !== wanted; };
    input.addEventListener("input", sync);
    input.addEventListener("change", sync);
    sync();
  });

  /* Change password: enable only when the fields are valid and the new pair matches. */
  Array.prototype.forEach.call(document.querySelectorAll("form[data-password-form]"), function (form) {
    var current = form.querySelector("[data-password-current]");
    var next = form.querySelector("[data-password-new]");
    var again = form.querySelector("[data-password-again]");
    var button = form.querySelector("[data-password-submit]");
    if (!current || !next || !again || !button) return;
    var strong = function (value) {
      return value.length >= 12 && /\p{Lu}/u.test(value) && /\p{Ll}/u.test(value) &&
        /\p{Nd}/u.test(value) && /[^\p{L}\p{N}\s]/u.test(value);
    };
    var sync = function () {
      button.disabled = !(current.value && strong(next.value) &&
        again.value === next.value && strong(again.value));
    };
    [current, next, again].forEach(function (input) {
      input.addEventListener("input", sync);
      input.addEventListener("change", sync);
    });
    sync();
  });
})();
