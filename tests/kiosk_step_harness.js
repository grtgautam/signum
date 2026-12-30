/* Drives app/static/kiosk.js through the step flow with a tiny DOM
 * stub (no jsdom in this repo). Run by test_kiosk_step_flow.py; prints
 * one JSON object of named checks. Not a browser: layout is covered
 * by the CSS assertions in the Python test. */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const JS = fs.readFileSync(
  path.join(__dirname, "..", "app", "static", "kiosk.js"), "utf8");

class El {
  constructor(tag) {
    this.tagName = (tag || "div").toUpperCase();
    this.children = [];
    this.parent = null;
    this.attributes = {};
    this.listeners = {};
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this._text = "";
    this._classes = new Set();
    const self = this;
    this.classList = {
      add: (...names) => names.forEach((n) => self._classes.add(n)),
      remove: (...names) => names.forEach((n) => self._classes.delete(n)),
      contains: (n) => self._classes.has(n),
      toggle: (n, force) => {
        const on = force === undefined ? !self._classes.has(n) : !!force;
        if (on) self._classes.add(n); else self._classes.delete(n);
        return on;
      },
    };
  }
  get className() { return [...this._classes].join(" "); }
  set className(v) {
    this._classes = new Set(String(v).split(/\s+/).filter(Boolean));
  }
  get textContent() {
    return this._text + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  set innerHTML(v) { this._text = String(v); this.children = []; }
  get innerHTML() { return this._text; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) {
    return name in this.attributes ? this.attributes[name] : null;
  }
  removeAttribute(name) { delete this.attributes[name]; }
  appendChild(child) { child.parent = this; this.children.push(child); return child; }
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
  dispatch(type, event) {
    const ev = Object.assign(
      { preventDefault() {}, target: this }, event || {});
    (this.listeners[type] || []).slice().forEach((fn) => fn(ev));
  }
  click() { if (!this.disabled) this.dispatch("click"); }
  focus() { this.focused = true; }
  descendants(out) {
    out = out || [];
    this.children.forEach((c) => { out.push(c); c.descendants(out); });
    return out;
  }
  matchesSimple(part) {
    if (part.startsWith(".")) return this._classes.has(part.slice(1));
    if (part.startsWith("#")) return this.id === part.slice(1);
    if (part.startsWith("[")) {
      return this.getAttribute(part.slice(1, -1)) !== null;
    }
    return this.tagName === part.toUpperCase();
  }
  querySelectorAll(selector) {
    const parts = selector.trim().split(/\s+/);
    return this.descendants().filter((el) => {
      if (!el.matchesSimple(parts[parts.length - 1])) return false;
      let node = el.parent;
      for (let i = parts.length - 2; i >= 0; i--) {
        while (node && !node.matchesSimple(parts[i])) node = node.parent;
        if (!node) return false;
        node = node.parent;
      }
      return true;
    });
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    let node = this;
    while (node) {
      if (node.matchesSimple && node.matchesSimple(selector)) return node;
      node = node.parent;
    }
    return null;
  }
}

function el(tag, id, className, parent, text) {
  const node = new El(tag);
  if (id) node.id = id;
  if (className) node.className = className;
  if (text !== undefined) node._text = text;
  if (parent) parent.appendChild(node);
  return node;
}

function buildDom(lang) {
  const root = new El("main");
  root.id = "kiosk";
  const byId = { kiosk: root };
  const reg = (node) => { if (node.id) byId[node.id] = node; return node; };

  reg(el("div", "kiosk-bg", "", root));
  const brand = el("div", "", "kiosk-brand", root);
  reg(el("img", "kiosk-logo", "", brand));
  reg(el("p", "kiosk-org", "", brand));
  reg(el("p", "kiosk-loc", "", brand));
  reg(el("p", "kiosk-name", "", root));
  const nav = el("nav", "", "lang-toggle kiosk-lang", root);
  const langLinks = ["en", "lt"].map((code) => {
    const label = code === "lt" ? "Lietuvių" : "EN";
    const a = el("a", "", code === lang ? "is-active" : "", nav,
      (code === lang ? "✓ " : "") + label);
    a.setAttribute("href", "?lang=" + code);
    if (code === lang) a.setAttribute("aria-current", "true");
    return a;
  });

  const steps = el("ol", "", "kiosk-steps", root);
  const stepNames = ["details", "amount", "scan", "done"];
  const stepLabels = lang === "lt"
    ? ["Duomenys", "Suma", "Skenuoti", "Baigta"]
    : ["Details", "Amount", "Scan", "Done"];
  stepNames.forEach((name, i) => {
    const li = el("li", "", "kiosk-step", steps);
    li.setAttribute("data-step-name", name);
    el("span", "", "kiosk-step-num", li, String(i + 1));
    el("span", "", "kiosk-step-label", li, stepLabels[i]);
  });

  const panel = reg(el("div", "choice-panel", "kiosk-panel", root));
  reg(el("h1", "mode-label", "kiosk-label", panel));
  reg(el("p", "hint", "kiosk-hint", panel));
  const scroll = reg(el("div", "step-scroll", "kiosk-step-scroll", panel));
  const summary = reg(el("div", "context-summary", "kiosk-context-summary", scroll));
  summary.hidden = true;
  reg(el("p", "context-summary-text", "", summary));
  reg(el("button", "context-edit", "btn", summary,
    lang === "lt" ? "Keisti" : "Edit"));
  const contextWrap = reg(el("div", "context-wrap", "kiosk-context", scroll));
  contextWrap.hidden = true;
  reg(el("span", "context-label", "", contextWrap));
  reg(el("input", "context-value", "", contextWrap));
  reg(el("div", "context-keys", "", contextWrap));
  reg(el("p", "context-privacy", "", contextWrap));
  reg(el("p", "context-hint", "", contextWrap));
  reg(el("p", "context-error", "", contextWrap));
  reg(el("p", "amount", "kiosk-total", scroll)).hidden = true;
  reg(el("p", "kiosk-shop", "", scroll)).hidden = true;
  reg(el("div", "choices", "kiosk-choices", scroll)).hidden = true;
  const keypadWrap = reg(el("div", "keypad-wrap", "", scroll));
  keypadWrap.hidden = true;
  const keypad = el("div", "keypad", "kiosk-keypad", keypadWrap);
  reg(keypad);
  reg(el("button", "keypad-back", "", keypad));
  reg(el("p", "keypad-amount", "", keypad));
  reg(el("p", "keypad-hint", "", keypad));
  const keys = el("div", "", "kiosk-keys", keypad);
  ["1", "2", "3", "4", "5", "6", "7", "8", "9", "00", "0", "back", "clear"]
    .forEach((key) => {
      const b = el("button", "", "", keys, key);
      b.setAttribute("data-key", key);
    });
  const reasonWrap = reg(el("label", "reason-wrap", "field", keypad));
  reg(el("input", "reason", "", reasonWrap));
  reg(el("p", "keypad-error", "", keypad));
  reg(el("p", "choice-error", "", scroll));

  const continueBar = reg(el("div", "context-continue-bar", "", panel));
  continueBar.hidden = true;
  const continueBtn = reg(el("button", "context-continue", "btn", continueBar,
    lang === "lt" ? "Tęsti" : "Continue"));
  continueBtn.disabled = true;
  const showBar = reg(el("div", "show-code-bar", "kiosk-show-bar", panel));
  showBar.hidden = true;
  reg(el("p", "show-code-summary", "", showBar));
  const showBtn = reg(el("button", "show-code", "btn", showBar, "Show QR code"));
  showBtn.disabled = true;
  const retry = reg(el("button", "kiosk-retry", "btn", panel,
    lang === "lt" ? "Prisijungti dar kartą" : "Reconnect"));
  retry.hidden = true;

  const code = reg(el("div", "code-panel", "kiosk-code", root));
  code.hidden = true;
  ["code-heading", "paid-check", "code-amount", "code-summary", "code-label",
   "code-context", "qr", "scan-line", "ref", "clock", "ring", "remaining",
   "code-note", "status", "try-again", "edit-details", "new-code"].forEach((id) => reg(el("div", id, "", code)));
  byId["try-again"].hidden = true;
  byId["edit-details"].hidden = true;

  return { root, byId, langLinks };
}

function meData(overrides) {
  return Object.assign({
    kiosk: "Kiosk 1", organisation: "Org", location: "Loc", status: "active",
    amount_mode: "customer", fixed_amount_minor: null, fixed_label: null,
    max_amount_minor: null, allow_custom_amount: true,
    presets: [{ label: "Parking 1h", amount_minor: 200 },
              { label: "Parking day", amount_minor: 500 }],
    background_scene: null, background_url: null, logo_url: null,
    context_type: "parking_plate", context_label: "Vehicle plate",
    context_required: true, context_prompt: "Enter your vehicle plate",
    context_placeholder: "ABC 123", context_input_mode: "text",
    context_max_length: 23,
  }, overrides || {});
}

async function flush() {
  for (let i = 0; i < 12; i++) await new Promise((r) => setImmediate(r));
}

function load(options) {
  const lang = options.lang || "en";
  const dom = buildDom(lang);
  const storage = options.storage || new Map();
  if (!storage.has("kiosk-credential")) {
    storage.set("kiosk-credential", JSON.stringify({ id: "K1", secret: "s" }));
  }
  const timers = [];
  let timerId = 0;
  const calls = [];
  const fetchStub = (url, init) => {
    calls.push(url);
    const reply = (ok, status, data) =>
      Promise.resolve({ ok, status, json: () => Promise.resolve(data) });
    if (url === "/kiosk/api/me") {
      if (options.meFails) return Promise.reject(new Error("offline"));
      return reply(true, 200, options.me);
    }
    if (url === "/kiosk/api/codes") {
      const body = JSON.parse(init.body);
      return reply(true, 200, {
        request_id: "REQ1", ref: "REF-1", address: "https://x.test/pay",
        amount_minor: body.amount_minor, currency: "EUR",
        description: body.description,
        expires_at: Math.floor(Date.now() / 1000) + 90,
        qr_svg_url: "/kiosk/qr/REQ1.svg?t=tok",
        context_type: options.me.context_type,
        context_label: options.me.context_label,
        context_value: body.context_value,
        context_display_value: body.context_value,
        context_display: body.context_value,
      });
    }
    if (url.endsWith("/status")) {
      return reply(true, 200, {
        status: options.codeStatus || "issued", remaining_seconds: 80,
        ref: "REF-1", context_display: null, context_display_value: null,
        context_type: null, context_label: null,
      });
    }
    if (url.endsWith("/cancel")) return reply(true, 200, { ok: true });
    return reply(false, 404, { error: "nope" });
  };
  const sandbox = {
    console,
    document: {
      documentElement: { lang },
      getElementById: (id) => dom.byId[id] || null,
      createElement: (tag) => new El(tag),
      querySelectorAll: (sel) => dom.root.querySelectorAll(sel),
    },
    sessionStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    fetch: fetchStub,
    setInterval: () => ++timerId,
    clearInterval: () => {},
    setTimeout: (fn, delay) => {
      const id = ++timerId;
      timers.push({ id, fn, delay });
      return id;
    },
    clearTimeout: (id) => {
      const i = timers.findIndex((t) => t.id === id);
      if (i >= 0) timers.splice(i, 1);
    },
  };
  sandbox.window = sandbox;
  sandbox.window.location = { replace() {} };
  sandbox.window.confirm = () => true;
  sandbox.crypto = require("crypto").webcrypto;
  vm.createContext(sandbox);
  vm.runInContext(JS, sandbox);
  return { dom, byId: dom.byId, root: dom.root, storage, timers, calls,
           langLinks: dom.langLinks };
}

function keyByText(root, text) {
  return root.descendants().find(
    (n) => n.tagName === "BUTTON" && n.textContent === text &&
      n._classes.has("kiosk-context-key"));
}
function typeContext(env, text) {
  text.split("").forEach((ch) => {
    const key = keyByText(env.root, ch);
    if (!key) throw new Error("no context key " + ch);
    key.click();
  });
}
function presetButton(env, index) {
  return env.byId.choices.querySelectorAll("[data-preset-index]")
    .find((b) => b.getAttribute("data-preset-index") === String(index));
}
function otherButton(env) {
  return env.byId.choices.children
    .find((b) => b._classes.has("kiosk-choice-other"));
}
function amountKey(env, key) {
  return env.root.querySelectorAll("#keypad [data-key]")
    .find((b) => b.getAttribute("data-key") === key);
}
function stepChip(env, name) {
  return env.root.querySelectorAll(".kiosk-steps .kiosk-step")
    .find((c) => c.getAttribute("data-step-name") === name);
}
function flow(env) { return env.root.getAttribute("data-flow-step"); }

const checks = {};
function check(name, value) { checks[name] = !!value; }

async function main() {
  /* 1: parking + presets, the full step walk */
  let env = load({ me: meData() });
  await flush();
  check("parking_starts_on_details", flow(env) === "context");
  check("details_only_no_amounts",
    !env.byId["context-wrap"].hidden && env.byId.choices.hidden &&
    env.byId["keypad-wrap"].hidden && env.byId["show-code-bar"].hidden &&
    env.byId.amount.hidden);
  check("continue_disabled_until_valid",
    !env.byId["context-continue-bar"].hidden &&
    env.byId["context-continue"].disabled);
  typeContext(env, "AB");
  check("continue_disabled_incomplete_plate",
    env.byId["context-value"].value === "AB" &&
    env.byId["context-continue"].disabled);
  env.byId["context-value"].value = "AB 1";
  env.byId["context-value"].dispatch("input");
  check("continue_disabled_partial_plate",
    env.byId["context-continue"].disabled);
  check("details_pill_current",
    stepChip(env, "details").getAttribute("aria-current") === "step" &&
    stepChip(env, "amount").querySelector(".kiosk-step-label")
      .textContent === "Amount");
  env.byId["context-value"].value = "ABC 123";
  env.byId["context-value"].dispatch("input");
  check("plate_formatted", env.byId["context-value"].value === "ABC 123");
  check("continue_enabled_when_valid", !env.byId["context-continue"].disabled);
  env.byId["context-continue"].click();
  check("amount_step_after_continue", flow(env) === "amount");
  check("amount_step_no_keyboard_summary_shown",
    env.byId["context-wrap"].hidden &&
    !env.byId["context-summary"].hidden &&
    env.byId["context-summary-text"].textContent ===
      "Vehicle plate ABC 123" &&
    !env.byId.choices.hidden && env.byId["keypad-wrap"].hidden);
  check("show_bar_visible_disabled_until_amount",
    !env.byId["show-code-bar"].hidden && env.byId["show-code"].disabled &&
    env.byId["show-code-summary"].textContent ===
      "Vehicle plate ABC 123");
  check("amount_pill_current_details_done",
    stepChip(env, "amount").getAttribute("aria-current") === "step" &&
    stepChip(env, "details").querySelector(".kiosk-step-num")
      .textContent === "✓");
  presetButton(env, 1).click();
  check("preset_selects_show_enabled",
    !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("5.00"));
  env.byId["context-edit"].click();
  check("edit_back_to_details_values_kept",
    flow(env) === "context" &&
    env.byId["context-value"].value === "ABC 123" &&
    env.byId.choices.hidden && env.byId["show-code-bar"].hidden);
  env.byId["context-continue"].click();
  check("preset_kept_after_edit",
    flow(env) === "amount" && !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("5.00"));
  otherButton(env).click();
  await flush();
  check("keypad_inside_amount_step",
    flow(env) === "amount" && !env.byId["keypad-wrap"].hidden &&
    env.byId.choices.hidden && !env.byId["context-summary"].hidden &&
    env.byId["context-wrap"].hidden);
  amountKey(env, "7").click();
  amountKey(env, "5").click();
  amountKey(env, "0").click();
  check("keypad_amount_in_show_bar",
    !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("7.50"));
  env.byId["keypad-back"].click();
  check("keypad_back_to_presets_keeps_selection",
    !env.byId.choices.hidden && env.byId["keypad-wrap"].hidden &&
    env.byId["show-code"].textContent.includes("5.00"));
  otherButton(env).click();
  await flush();
  check("keypad_cents_kept_on_return",
    env.byId["keypad-amount"].textContent.includes("7.50") &&
    env.byId["show-code"].textContent.includes("7.50"));
  /* idle clear returns to step 1 with nothing kept */
  const idle = env.timers.filter((t) => t.delay === 60000).pop();
  idle.fn();
  check("idle_clear_back_to_details_empty",
    flow(env) === "context" && env.byId["context-value"].value === "" &&
    env.byId["context-continue"].disabled);

  /* 2: no context + fixed goes straight to confirm */
  env = load({ me: meData({
    amount_mode: "fixed", fixed_amount_minor: 300, fixed_label: "Entry",
    context_type: "none", context_label: null, context_required: false,
    context_prompt: null, context_placeholder: null,
  }) });
  await flush();
  check("none_fixed_straight_to_confirm",
    flow(env) === "confirm" && !env.byId.amount.hidden &&
    env.byId["context-wrap"].hidden && env.byId.choices.hidden &&
    env.byId["keypad-wrap"].hidden &&
    !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("3.00"));
  check("none_details_pill_hidden_renumbered_confirm",
    stepChip(env, "details").hidden &&
    stepChip(env, "amount").querySelector(".kiosk-step-label")
      .textContent === "Confirm" &&
    stepChip(env, "amount").querySelector(".kiosk-step-num")
      .textContent === "1" &&
    stepChip(env, "scan").querySelector(".kiosk-step-num")
      .textContent === "2");
  check("fixed_no_custom_button",
    env.byId.choices.children.length === 0 &&
    env.byId.choices.querySelectorAll(".kiosk-choice-other").length === 0);

  /* 3: context + fixed: details, then confirm (no amount choice) */
  env = load({ me: meData({
    amount_mode: "fixed", fixed_amount_minor: 300, fixed_label: "Entry",
  }) });
  await flush();
  check("context_fixed_details_first_no_total",
    flow(env) === "context" && env.byId.amount.hidden &&
    env.byId["show-code-bar"].hidden);
  typeContext(env, "XYZ789");
  env.byId["context-continue"].click();
  check("context_fixed_confirm_after_continue",
    flow(env) === "confirm" && !env.byId.amount.hidden &&
    env.byId.choices.hidden && env.byId["keypad-wrap"].hidden &&
    !env.byId["context-summary"].hidden &&
    !env.byId["show-code"].disabled);

  /* 4: no context, no presets: keypad is the amount step */
  env = load({ me: meData({
    presets: [], context_type: "none", context_label: null,
    context_required: false, context_prompt: null,
    context_placeholder: null,
  }) });
  await flush();
  check("none_no_presets_keypad_directly",
    flow(env) === "amount" && !env.byId["keypad-wrap"].hidden &&
    env.byId.choices.hidden && env.byId["keypad-back"].hidden &&
    stepChip(env, "details").hidden);
  amountKey(env, "2").click();
  amountKey(env, "5").click();
  amountKey(env, "0").click();
  check("keypad_show_disabled_until_reason",
    env.byId["show-code"].disabled &&
    env.byId["show-code-summary"].textContent === "Enter what it is for");
  env.byId.reason.value = "Coffee";
  env.byId.reason.dispatch("input");
  check("keypad_show_enabled_with_reason",
    !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("2.50") &&
    env.byId["show-code-summary"].textContent === "Coffee");
  /* Keypad mashing stops at the default 1000.00 EUR cap, not 999999.99. */
  amountKey(env, "9").click();
  amountKey(env, "9").click();
  amountKey(env, "9").click();
  check("keypad_default_max_blocks_mashing",
    env.byId["keypad-amount"].textContent.includes("250.99") &&
    env.byId["keypad-error"].textContent.includes("1000.00 EUR"));

  /* Explicit kiosk ceiling (20.00 EUR) is respected by the keypad. */
  env = load({ me: meData({
    presets: [], context_type: "none", context_label: null,
    context_required: false, context_prompt: null,
    context_placeholder: null, max_amount_minor: 2000,
  }) });
  await flush();
  amountKey(env, "2").click();
  amountKey(env, "0").click();
  amountKey(env, "0").click();
  amountKey(env, "0").click();
  amountKey(env, "0").click();
  check("keypad_explicit_max_respected",
    env.byId["keypad-amount"].textContent.includes("20.00") &&
    env.byId["keypad-error"].textContent.includes("20.00 EUR"));

  /* 4b: preset-only kiosk: presets only, no Another amount button */
  env = load({ me: meData({
    allow_custom_amount: false,
    presets: [{ label: "Parking 1h", amount_minor: 500 },
              { label: "Parking day", amount_minor: 900 }],
    context_type: "none", context_label: null,
    context_required: false, context_prompt: null, context_placeholder: null,
  }) });
  await flush();
  check("preset_only_has_no_custom_button",
    flow(env) === "amount" && !env.byId.choices.hidden &&
    env.byId["keypad-wrap"].hidden &&
    env.byId.choices.querySelectorAll("[data-preset-index]").length === 2 &&
    env.byId.choices.querySelectorAll(".kiosk-choice-other").length === 0 &&
    env.byId.choices.querySelectorAll(".kiosk-choices-separator").length === 0 &&
    env.byId.choices.classList.contains("kiosk-choices-presets-only") &&
    !env.byId.choices.classList.contains("kiosk-choices-wide-other") &&
    env.byId.hint.textContent === "Tap an amount, then show your code." &&
    !env.byId.hint.textContent.includes("another amount"));
  env.byId.choices.querySelectorAll("[data-preset-index]")[0].click();
  check("preset_only_preset_selects",
    !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("5.00"));
  env.byId["show-code"].click();
  await flush();
  check("preset_only_issues_qr",
    flow(env) === "scan" && !env.byId["code-panel"].hidden &&
    env.byId["code-amount"].textContent.includes("5.00"));

  /* 4c: presets + custom: Another amount button present and opens keypad */
  env = load({ me: meData({
    allow_custom_amount: true,
    context_type: "none", context_label: null,
    context_required: false, context_prompt: null, context_placeholder: null,
  }) });
  await flush();
  check("presets_plus_custom_button_present",
    flow(env) === "amount" && !env.byId.choices.hidden &&
    env.byId.choices.querySelectorAll(".kiosk-choice-other").length === 1 &&
    env.byId.choices.querySelectorAll(".kiosk-choices-separator").length === 1 &&
    !env.byId.choices.classList.contains("kiosk-choices-presets-only"));
  otherButton(env).click();
  await flush();
  check("presets_plus_custom_opens_keypad",
    !env.byId["keypad-wrap"].hidden && env.byId.choices.hidden);

  /* 4d: custom only: keypad directly, no preset or Another amount button */
  env = load({ me: meData({
    allow_custom_amount: true, presets: [],
    context_type: "none", context_label: null,
    context_required: false, context_prompt: null, context_placeholder: null,
  }) });
  await flush();
  check("custom_only_keypad_no_custom_button",
    flow(env) === "amount" && !env.byId["keypad-wrap"].hidden &&
    env.byId.choices.hidden &&
    env.byId.choices.querySelectorAll(".kiosk-choice-other").length === 0);

  /* 5: order number in Lithuanian */
  env = load({ lang: "lt", me: meData({
    context_type: "order_number", context_label: "Order number",
    context_prompt: "Enter your order number",
    context_placeholder: "0042", context_max_length: 6,
  }) });
  await flush();
  check("lt_pills_and_continue",
    stepChip(env, "details").querySelector(".kiosk-step-label")
      .textContent === "Duomenys" &&
    stepChip(env, "scan").querySelector(".kiosk-step-label")
      .textContent === "Skenuoti" &&
    env.byId["context-continue"].textContent === "Tęsti" &&
    env.byId["context-continue"].disabled);
  typeContext(env, "42");
  env.byId["context-continue"].click();
  check("lt_summary_and_edit",
    env.byId["context-summary-text"].textContent ===
      "Užsakymo numeris 42" &&
    env.byId["context-edit"].textContent === "Keisti");

  /* 6: declined offers Try again/Edit; Edit lands on amount step */
  env = load({ me: meData(), codeStatus: "declined" });
  await flush();
  typeContext(env, "ABC123");
  env.byId["context-continue"].click();
  presetButton(env, 0).click();
  check("no_try_again_before_code", env.byId["try-again"].hidden);
  env.byId["show-code"].click();
  await flush();
  check("declined_try_again_and_edit_shown",
    flow(env) === "scan" && !env.byId["try-again"].hidden &&
    !env.byId["edit-details"].hidden && env.byId["kiosk-retry"].hidden);
  env.byId["edit-details"].click();
  await flush();
  check("edit_details_back_to_amount_preserved",
    flow(env) === "amount" &&
    env.byId["context-summary-text"].textContent ===
      "Vehicle plate ABC 123" &&
    !env.byId["show-code"].disabled &&
    env.byId["try-again"].hidden);

  /* 7: connection failure offers Reconnect, never Try again */
  env = load({ me: meData(), meFails: true });
  await flush();
  check("offline_reconnect_not_try_again",
    !env.byId["kiosk-retry"].hidden &&
    env.byId["kiosk-retry"].textContent === "Reconnect" &&
    env.byId["try-again"].hidden);

  /* 8: language switch keeps the step and the typed value */
  const storage = new Map();
  env = load({ me: meData(), storage });
  await flush();
  typeContext(env, "ABC123");
  env.langLinks[1].click();
  env = load({ lang: "lt", me: meData(), storage });
  await flush();
  check("lang_switch_keeps_details_step_value",
    flow(env) === "context" &&
    env.byId["context-value"].value === "ABC 123" &&
    !env.byId["context-continue"].disabled);
  env.byId["context-continue"].click();
  presetButton(env, 1).click();
  env.langLinks[0].click();
  env = load({ lang: "en", me: meData(), storage });
  await flush();
  check("lang_switch_keeps_amount_step_selection",
    flow(env) === "amount" && !env.byId["show-code"].disabled &&
    env.byId["show-code"].textContent.includes("5.00"));

  /* 9: print job code: label, example, help and purpose are clear */
  env = load({ me: meData({
    context_type: "custom", context_label: "Print job code",
    context_prompt: "Enter the short print job name or code",
    context_placeholder: "e.g. P-042", context_max_length: 20,
  }) });
  await flush();
  check("print_heading_and_label",
    env.byId["mode-label"].textContent === "Pay for printing" &&
    env.byId["context-label"].textContent === "Print job code");
  check("print_placeholder_example",
    env.byId["context-value"].placeholder === "e.g. P-042");
  check("print_hint_and_privacy",
    env.byId["hint"].textContent.includes("print job name or code") &&
    env.byId["context-hint"].textContent.includes("P-042") &&
    env.byId["context-privacy"].textContent ===
      "Used only to match this payment to your print job.");
  typeContext(env, "P-042");
  check("print_keyboard_types_code",
    env.byId["context-value"].value === "P-042" &&
    !env.byId["context-continue"].disabled);
  env.byId["context-continue"].click();
  check("print_summary_on_amount_step",
    flow(env) === "amount" &&
    env.byId["context-summary-text"].textContent ===
      "Print job code P-042");

  /* 10: EN and LT customer screens: amount, QR, expired, cancelled, paid */
  const copy = {
    en: {
      amount: "Choose amount", showQr: "Show QR code",
      waiting: "● Waiting for payment",
      expired: "Code expired", cancelled: "Payment cancelled",
      paid: "Payment received", thanks: "Thank you.", done: "Done",
    },
    lt: {
      amount: "Pasirinkite sumą", showQr: "Rodyti QR kodą",
      waiting: "● Laukiama mokėjimo",
      expired: "Kodo galiojimas baigėsi", cancelled: "Mokėjimas atšauktas",
      paid: "Mokėjimas gautas", thanks: "Ačiū.", done: "Baigta",
    },
  };
  async function toScan(lang, status) {
    const e = load({ lang, me: meData(), codeStatus: status });
    await flush();
    typeContext(e, "ABC123");
    e.byId["context-continue"].click();
    return e;
  }
  for (const lang of ["en", "lt"]) {
    env = await toScan(lang, "issued");
    check(lang + "_amount_copy",
      flow(env) === "amount" &&
      env.byId["mode-label"].textContent === copy[lang].amount &&
      env.byId["show-code"].textContent.includes(copy[lang].showQr));
    presetButton(env, 1).click();
    env.byId["show-code"].click();
    await flush();
    check(lang + "_qr_copy_flow", flow(env) === "scan");
    check(lang + "_qr_copy_panel", !env.byId["code-panel"].hidden);
    check(lang + "_qr_copy_qr", !env.byId.qr.hidden);
    check(lang + "_qr_copy_status",
      env.byId.status.textContent === copy[lang].waiting);
    check(lang + "_qr_copy_amount",
      env.byId["code-amount"].textContent.includes("5.00"));

    env = await toScan(lang, "expired");
    presetButton(env, 1).click();
    env.byId["show-code"].click();
    await flush();
    check(lang + "_expired_copy",
      flow(env) === "scan" &&
      env.byId.status.textContent === copy[lang].expired &&
      env.byId["code-note"].textContent.length > 0 &&
      !env.byId["try-again"].hidden &&
      env.byId.qr.hidden && env.byId["paid-check"].hidden);

    env = await toScan(lang, "cancelled");
    presetButton(env, 1).click();
    env.byId["show-code"].click();
    await flush();
    check(lang + "_cancelled_copy",
      flow(env) === "scan" &&
      env.byId.status.textContent === copy[lang].cancelled &&
      env.byId["code-note"].textContent.length > 0 &&
      env.byId["try-again"].hidden &&
      env.byId.qr.hidden && env.byId["paid-check"].hidden);

    env = await toScan(lang, "paid");
    presetButton(env, 1).click();
    env.byId["show-code"].click();
    await flush();
    check(lang + "_paid_copy",
      flow(env) === "done" &&
      env.byId.status.textContent === copy[lang].paid &&
      env.byId["code-note"].textContent.includes(copy[lang].thanks) &&
      env.byId["code-note"].textContent.includes("123") === false &&
      !env.byId["paid-check"].hidden &&
      env.byId["try-again"].hidden && env.byId.qr.hidden);
    for (const status of ["expired", "cancelled", "paid"]) {
      const text = env.byId.status.textContent + " " + env.byId["code-note"].textContent;
      check(lang + "_" + status + "_no_staff_wording",
        !/ask staff|ask the staff|darbuotoj|klausti/i.test(text));
    }
  }

  console.log(JSON.stringify(checks));
}

main().catch((err) => {
  console.error(err && err.stack || err);
  process.exit(1);
});
