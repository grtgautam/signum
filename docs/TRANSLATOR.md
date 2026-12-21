# EN/LT language toggle — decision

Date: 2026-12-19. Scope: public and customer pages only (landing, safety,
how, FAQ, privacy, kiosk trust line, pay-page trust line and the
customer dead-end pages). Sign-in, dashboard and operator pages are not
translated and carry no toggle.

## What was considered: a GTranslate-style widget

The reference site style (goalive.eu) suggests a drop-in translator widget
such as GTranslate. Findings from GTranslate's own pages, checked
2026-12-19:

- The free widget is a JavaScript snippet loaded from a third-party CDN
  (`cdn.gtranslate.net`) that machine-translates the page in the browser:
  <https://gtranslate.io/website-translator-widget> and
  <https://gtranslate.io/blog/google-translate-website-widget-discontinued>.
- The free plan is for **non-commercial** use only (personal, educational,
  non-profit, government, internal testing). Commercial or
  revenue-generating use needs a paid subscription. Signum is built for
  businesses that take payments, so the free widget would not be licensed
  for the intended use, even if this demo build moves no money.
- A third-party script on the pay page would have to read the page text to
  translate it. That text includes the shop name, the amount, the
  description and, on context kiosks, the vehicle plate or order number.
  Sending that to a translator is a privacy problem, and the plate is
  personal data.
- Signum's Content-Security-Policy is `script-src 'self'` (see
  `app/main.py`). The widget would be blocked unless the CSP is loosened
  to trust a third-party script origin on every page, including payment
  and sign-in pages. That weakens the exact pages the thesis argues are
  safe, and a compromised or changed third-party script would run with
  full page access.
- Machine translation can change safety wording. "Never pay from a photo
  or sticker" and amounts/references must read exactly as written; a
  widget could also translate a plate, a reference or a shop name into
  something else.

A paid GTranslate plan would fix the licence point only. It would not fix
the CSP, privacy or wording-control points, so it was not chosen either.
If a future owner wants more languages, the safe routes are: add reviewed
strings to the built-in toggle below, or buy a translation service and
ship the translated strings as static text after review — never a live
third-party script on payment pages.

## What was built instead

A built-in EN/LT toggle for core strings:

- Plain links: `?lang=lt` / `?lang=en` on the same page. No external
  script, no cookie, no local storage, no new dependency. The public
  routes validate the value (`app/routes/public.py::_lang`); anything
  that is not exactly `lt` renders English.
- Core strings are translated in the templates: navigation, footer, page
  headings and ledes, the never-pay-a-photo trust rule, the pay-page and
  kiosk trust lines, and the customer dead-end pages (already handled,
  expired, refused, declined, result, wrong shop). Long body text on
  how/FAQ/privacy stays English for now, and the Lithuanian pages say so
  in a short note instead of pretending to be a full translation.
- Never translated, in either language: vehicle plate / order / table
  values, payment references, amounts, organisation and kiosk names, and
  session values. Those elements carry `translate="no"` where they are
  shown, and the toggle links never contain them (the pay session stays
  in its cookie; the toggle only changes the `lang` query value and keeps
  other query values such as a result token on the same page).
- The toggle is not shown on sign-in, register, dashboard or operator
  pages, and no translator script of any kind is loaded anywhere. Tests
  in `tests/test_trust_pack_ui.py` assert this for the pay page and the
  sign-in page.

## Extending it

Add the new language's core strings beside the existing `lang == 'lt'`
branches, extend `SUPPORTED_LANGS` in `app/routes/public.py`, and add a
toggle link in `app/templates/_topbar.html` and the kiosk screen. Keep
the never-translate list above unchanged, and have a native speaker check
the safety sentences before they ship.
