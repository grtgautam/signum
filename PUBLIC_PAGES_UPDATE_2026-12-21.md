# Public pages update — 21 December 2026

## Scope
Updated the public website in `app/templates/public/` and the new PNG screenshots in `app/static/img/`.
No thesis files were touched. Nothing was committed, pushed or deployed.

## Text changes by page

### `/` — `public/landing.html`
- Hero eyebrow now reads “Signed QR payments for self-service kiosks”; the hero lede is shorter and describes the real flow: scan, check organisation/amount/plate or order, pay once, 90-second code.
- Kept the single demo notice: “Demo system — payments are simulated.” and the short never-pay note.
- Updated the three steps to name preset and custom amounts, and to say the pay page asks for no card number.
- Added an “Inside Signum” screenshot section showing the current public site, owner overview, transactions, kiosk settings, kiosk screen, phone payment, staff check and operator console.
- Updated the three kiosk stories: Parking (plate, 30 min / 1 h / 2 h or another amount, staff check paid/grace/expired), Cafe (order number, presets such as espresso, coffee and cake, lunch), Library (no plate, print job name or code, printing presets).
- Updated the system paragraph to name kiosk scenes (parking, cafe, library), contexts (plate, order, table, custom reference), staff check, security events, audit log and EN/LT.
- Rebuilt the pricing proposal as three plain cards: Free EUR 0, Pro EUR 9 base, Business EUR 19 base, with the agreed extra kiosk/location amounts; kept “proposal only”, no billing, VAT excluded, active estate only.
- Kept the CTAs “Create organisation account”, “Sign in”, “See how it works” and the “One rule for every code” section.

### `/how` — `public/how.html`
- Removed the extra simulated-gateway sentence from the lede (the footer keeps the single demo notice).
- New lede: “A signed QR code on the kiosk screen, checked on the customer's phone before paying. No app, no card terminal and no card details.”
- Replaced the hero image with the current kiosk QR screen.

### `/safety` — `public/safety.html`
- No copy change; kept the full trust rule, limits and no-card-data wording.
- Replaced the old mock phone image with the current phone payment screenshot in a clean phone frame.

### `/faq` — `public/faq.html`
- Lede changed from “Five answers…” to “Short answers that match how this build works.”
- Kept the existing FAQ structure (TOC + expandable details + contact card).
- Updated Q4 “What does the shop see?” to include locations/kiosks, filters/export, staff check, security events, audit log, and pseudonymised source references (no raw IP).
- Updated Q5 “Does Signum take money today?” for the simulated gateway, no card data, no billing, proposal-only plans.
- Added Q6 kiosk contexts/presets/scenes/EN-LT; Q7 accounts, mandatory 2FA, recovery codes and labelled exemptions; Q8 data stored (including pseudonymised logs); Q9 cookies (strict cookies only, no analytics/tracking, kiosk credentials in session storage).
- Contact card now points to the organisation or platform operator and links to `privacy#contact`.

### `/privacy` — `public/privacy.html`
- Summary band adds “No tracking cookies”.
- Section 4 gateway now says the gateway is simulated in this build.
- Added section 8 “Cookies” with the actual cookie names and lifetimes (`sess`, `fcsrf`, `totp_pending`, `psess`, `sc_device`), no analytics/advertising/tracking cookies, no third-party translator scripts, kiosk credentials in session storage.
- Contact moved to section 9; TOC updated. Existing sections on records, pseudonymised source references (no raw IPs), no card data, code lifetime, plate/order/table retention, limits and contact retained.

### `/terms` — `public/terms.html`
- Section 1 notes the simulated payment gateway.
- Section 3 covers custom references and says values are not checked against a till or other system.
- Section 6 now gives the full pricing proposal (Free EUR 0, Pro EUR 9 base, Business EUR 19 base, extras as shown in the product), still proposal-only, no billing, VAT excluded, active estate only.

## Screenshots

All new files are PNG in `app/static/img/`.

| Old file / place | New file | Size |
|---|---|---|
| Homepage hero: `hero-parking.webp` | `kiosk-amount.png` | 1440×900 |
| Homepage gallery (new): public landing hero | `landing-hero.png` | 1440×900 |
| Homepage gallery (new): owner dashboard | `owner-overview.png` | 1440×900 |
| Homepage gallery (new): transactions list | `transactions.png` | 1440×900 |
| Homepage gallery (new): kiosk settings | `kiosk-settings.png` | 1440×900 |
| Homepage gallery (new): kiosk screen | `kiosk-screen.png` | 1440×900 |
| Homepage gallery (new): phone payment | `phone-payment.png` | 390×844 |
| Homepage gallery (new): staff check | `staff-check.png` | 1440×900 |
| Homepage gallery (new): `/ops` operator console | `ops.png` | 1440×900 |
| `/how` hero: `hero-parking.webp` | `kiosk-screen.png` | 1440×900 |
| `/safety` hero: `safety-verify.webp` | `phone-payment.png` | 390×844 |

- Screens other than `landing-hero.png` were captured from the live system at `https://signum-ydir.onrender.com` (21 Dec 2026).
- `landing-hero.png` was captured from the updated local preview (`http://127.0.0.1:8000/`), because the live site is not deployed yet; it shows the new hero with the demo notice and the kiosk amount screen.
- Owner overview uses Krantas, UAB (no test payment in view); transactions uses Evertas, UAB filtered to Parking kiosk 2 today (4 seeded approved rows, no test plate); kiosk settings/screen use Evertas Parking kiosk 1; staff check shows the seeded `ABC 123` result `Paid`; `/ops` shows the operator console with the separate demo subtotal (3 demo organisations).
- The test payment plate `TST 909` is not shown. No passwords, kiosk secrets, private keys or demo account emails appear; the account email is hidden in the dashboard and operator screenshots.
- The phone screenshot code was cancelled after capture; the kiosk QR was left to expire/cancel via Back.
- Old `hero-parking.webp`, `safety-verify.webp` and other old image files remain in `static/img/` but no template references them now.

## Verification
- Full test suite: `467 passed` (`pytest -q`, 247.71 s).
- Updated only the changed-asset assertion in `tests/test_landing_demo.py`: `hero-parking.webp` is now checked as `kiosk-amount.png`, plus `landing-hero.png` and `phone-payment.png`.
- Browser check on local preview with headless Chrome: 7 public routes (`/`, `/how`, `/safety`, `/faq`, `/privacy`, `/terms`, `/verify`) × EN/LT × 4 viewports (1440, 1024, 768, 390) = 56 views; `scrollWidth` never exceeded `clientWidth` (0 overflow).
- Visually checked the updated homepage hero, screenshot gallery, pricing cards, mobile homepage, `/how` and `/safety` screenshots.

## What Gautam should look at
1. Homepage screenshot gallery and the portrait phone-payment card on desktop and mobile.
2. Pricing cards wording and numbers against the agreed proposal.
3. FAQ Q6–Q9 and the new privacy cookies section for any legal wording changes he wants.
4. `/how` and `/safety` hero images (replaced old AI mockups with real screens).
5. Whether he wants the old unused images deleted, and whether to commit/push/deploy when ready (not done here).
