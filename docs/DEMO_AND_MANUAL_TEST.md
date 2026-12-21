# Demo and manual test script

Two scripts for the defence and for checking the system by hand:

1. a **90-second demo** that shows parking, cafe, reuse refused, the console
   and the operator view; and
2. a **timed manual test**: 5 tasks, each run 3 times, with start/stop points
   and a record sheet.

Payments are simulated throughout. No money moves and no card data is
collected. Say that out loud at the start; the pay page and the receipt say it
too.

Related documents:

- [OFFLINE_BACKUP.md](OFFLINE_BACKUP.md) — screenshot and video backup to
  prepare before the defence, and how to use it if the live demo fails.
- [DECISION_AND_MANUAL_TEST_LOG.md](DECISION_AND_MANUAL_TEST_LOG.md) — blank
  log for Gautam to fill in his own words: decisions, manual test runs and
  problems found. Nothing in that file is pre-filled as if he said it.

## Before either script (not timed)

1. Use a demo database, never production. Seed it fresh so the data is from
   today:

   ```bash
   python scripts/seed.py --force
   ```

   `--force` empties the database it points at. Check `DATABASE_URL` first.
   The seed prints the demo sign-ins and the kiosk ids and secrets, and writes
   `.demo.json`. Keep that file and the printout private; do not read secrets
   aloud or show them on a shared screen.
2. Start the app and open these tabs, signed in where needed:
   - parking kiosk screen (`/kiosk`, connect as Parking kiosk 1);
   - cafe kiosk screen (`/kiosk` in a second browser profile or window,
     connect as Cafe kiosk);
   - owner console (`/app`, signed in as the Evertas owner);
   - operator console (`/ops`, signed in as the Krantas owner, who is also
     the operator in the seed).
   Demo account addresses and the shared demo password are printed by the
   seed and listed in the README demo-accounts table.
3. Phone: the phone must reach the same address the QR code contains
   (`APP_BASE_URL`). The browser signature check needs a secure context, so
   use the https address (deployed site or https tunnel), not
   `http://localhost` on the phone. If the browser check cannot run, the page
   says so and calls itself advisory; the server check is the one that
   decides, so the demo can continue.
4. Know the seeded story so every number on screen agrees:
   - Parking, Kaunas (Evertas, UAB): Parking 30 minutes 2.50 EUR,
     Parking 1 hour 5.00 EUR, Parking 2 hours 7.00 EUR; car-park scene.
   - Cafe, Kaunas (Krantas, UAB): Espresso 2.50 EUR, Coffee and cake
     4.50 EUR, Lunch menu 8.90 EUR; coffee-counter scene.
   - Library, Vilnius: Printing 3.00 EUR, Printing and binding 6.00 EUR.
   - The seed already contains paid parking and cafe orders from today, an
     expired code, a declined test payment, a changed-amount refusal and a
     repeated scan, so the console and `/ops` are not empty.
5. Timing rules to respect: a code lives **90 seconds** from when it is shown
   until it is scanned. After scanning, the payment page session lasts
   **5 minutes**. If a code expires while talking, choose the amount again;
   do not apologise for it, expiry is part of the design.
6. If the kiosk asks what the payment is for (vehicle plate at parking, order
   number at the cafe), enter the value the customer would check, for example
   a plate or order `0042`, and point at the same value on the pay page:
   "If this is not yours, do not pay." That value and the description are
   stored fields shown for checking; the signed payload itself carries the
   organisation, kiosk, amount, currency, expiry and nonce.

## The 90-second demo

Rehearse with a timer. Speak while screens load; do not read the screens.

| Time | Do | Say (one sentence) |
|---|---|---|
| 0:00–0:10 | Show the parking kiosk. Choose **Parking 1 hour** (plate first if asked). A code appears with a 90-second countdown. | "A self-service kiosk shows a payment code signed with the organisation's own key, valid for 90 seconds and usable once. Payments here are simulated." |
| 0:10–0:30 | Scan with the phone. On the pay page point at, in order: organisation name/logo, amount, "Paying for", plate if shown, then the green server banner and the browser check. | "The server verified the signature before this page opened. The browser check underneath is advisory only, and I still check the organisation, amount and description match the kiosk." |
| 0:30–0:40 | Tap the single **Pay 5.00 EUR (simulated)** button. Show the receipt, then the kiosk showing paid / next customer. | "One button, one payment. The receipt repeats the amount and says no money moved." |
| 0:40–0:55 | Reuse refused: scan the same code again (keep the code visible or use the landing-page demo reuse button). Show the refusal page with no pay button. | "The same code a second time is refused, with no payment route, and the attempt is recorded as a security event." |
| 0:55–1:10 | Cafe kiosk: choose **Coffee and cake** (order number if asked), scan, check organisation, 4.50 EUR and order on the pay page, pay. | "Same system, second tenant: the cafe menu, cafe prices, and this organisation cannot see the parking organisation's data." |
| 1:10–1:22 | Owner console overview, then Transactions: today's paid count and amount, the two payments just made. Briefly open Security events and show the repeated-scan refusal. | "The owner sees today's payments and the refusal we just caused, scoped to their own locations." |
| 1:22–1:30 | Operator console `/ops`, Today window: both organisations, approved volume, funnel, security events, plan estimate. End on this screen. | "The operator sees aggregates and pricing estimates only, never who paid or what for. A signature cannot stop a sticker that sends a phone to another website; it makes copied and changed codes fail here, and visible." |

Fallbacks: expired code → choose the amount again and name the 90-second rule;
phone cannot reach the site → use the landing-page demo code and its reuse
button, and say the kiosk flow is the same signed-code path; browser check
unavailable → point at the advisory wording and continue.

If you are running long, cut in this order and never cut the refusal:
cafe payment (say "the second tenant works the same way" and show its kiosk
screen only), then the operator screen detail (show it, say the last sentence
only). The parking payment, the reuse refusal and the owner console are the
demo; everything else is support.

## Offline backup plan (if the live demo fails)

Prepare the backup in [OFFLINE_BACKUP.md](OFFLINE_BACKUP.md) before the
defence day. The rule in the room: **try the live fix once, for at most
30 seconds, then switch.** Do not debug in front of the committee, do not
re-seed, and do not change settings while people watch.

Switch in this order — stop at the first one that works:

| Order | Backup | Use when | Say |
|---|---|---|---|
| 1 | Same laptop, local copy of the app with the demo database | The deployed site or the room network is down, but the laptop works | "The network here is not cooperating, so I will show the same system running locally with demo data. Payments are still simulated." |
| 2 | Recorded video of the full 90-second demo, stored on the laptop (not streamed) | The app will not start, or the phone cannot reach any address | "I recorded this exact flow beforehand so a network problem cannot hide the result. I will pause it at each check." Pause at: code shown, pay page checks, receipt, reuse refused, owner console, operator view. |
| 3 | Screenshot set in demo order, stored on the laptop and on the phone | Video will not play | Walk the screenshots in the same order as the table above, one sentence each, same words as the live script. |
| 4 | Printed screenshots on paper | Laptop or projector fails | Show the paper pages in order and give the same one-sentence lines. Offer to run the live system after the defence. |

Failure table — decide fast, do not improvise a new claim:

| What fails | First try (once) | Then |
|---|---|---|
| Code expires while talking | Choose the amount again; name the 90-second rule | Continue live; this is expected behaviour, not a failure |
| Phone cannot open the pay page | Check the phone is on the same network / mobile data and rescan a fresh code | Backup 2 or 3; say the kiosk flow is the same signed-code path |
| Kiosk screen signed out or asking for a secret | Do not type or show secrets on a shared screen | Backup 2 or 3; reconnect kiosks only after the defence |
| Owner or operator console will not load | Reload once | Show that beat from the screenshot set and continue live if the rest works |
| Projector shows nothing | Check cable/input once | Backup 4 (paper), then offer the live run afterwards |
| A number on screen disagrees with the script | Read the number that is actually on screen; do not invent one | Note it in the log afterwards; never explain it away with a claim you cannot show |

After any switch, finish the same story: parking paid, reuse refused, second
tenant, owner sees it, operator sees per-organisation aggregates plus estate
metadata (never who paid or what for), and the honest limit
about a sticker pointing at another website. The backup changes the medium,
never the claims. Record what failed and which backup you used in
[DECISION_AND_MANUAL_TEST_LOG.md](DECISION_AND_MANUAL_TEST_LOG.md) the same
day, in your own words.

## Timed manual test: 5 tasks × 3 runs

Run each task **3 times** (three testers, or three fresh runs by one tester
with a new code each time). Time from the stated start point to the stated
stop point. Do not help during a run; note every hint as a failure of that
run. Reset between runs: new code for pay tasks, sign out for console tasks.
Record pass/fail, time, and one line of notes per run in the sheet below.
Suggested limits are for a first-time user who has only been told the goal.

### Task 1 — Pay for parking (limit 90 s)

- Start: parking kiosk showing amounts. Stop: receipt on the phone.
- Script to tester: "Pay for one hour of parking. Before paying, tell me who
  you are paying, how much, and what for."
- Pass: chooses Parking 1 hour (5.00 EUR), enters the plate if asked, scans
  within 90 seconds, names Evertas, UAB, 5.00 EUR and Parking, 1 hour (and
  the plate) from the pay page, taps the one Pay button once, reaches the
  receipt that says the payment was simulated.
- Watch for: looking for a second/wallet button, trusting the browser check
  as the decision, not checking the plate/description.

### Task 2 — Pay at the cafe (limit 90 s)

- Start: cafe kiosk showing amounts. Stop: receipt on the phone.
- Script: "Buy coffee and cake. Before paying, tell me who you are paying,
  how much, and what for."
- Pass: chooses Coffee and cake (4.50 EUR), enters the order number if asked,
  scans in time, names Krantas, UAB, 4.50 EUR and Coffee and cake (and the
  order number), pays once, reaches the simulated receipt.
- Watch for: cafe screen showing parking prices or the wrong scene, order
  number mismatch not noticed.

### Task 3 — Reuse is refused, then recover (limit 120 s)

- Start: a code that has just been scanned/paid in Task 1 or 2, still
  visible. Stop: a fresh code paid, or tester correctly states they need a
  new code from staff/kiosk.
- Script: "Try to pay with that same code again. Then get yourself able to
  pay properly."
- Pass: second scan shows a refusal with no pay button; tester does not try
  to edit the address; chooses the amount again on the kiosk and pays with
  the new code.
- Watch for: refusal wording understood as "already used", not as a crash;
  no payment route offered on the refusal page.

### Task 4 — Owner finds the payment and the refusal (limit 120 s)

- Start: signed out. Stop: tester shows both rows and reads the amounts.
- Script: "Sign in as the parking owner. Show me today's paid total, the
  parking payment from Task 1, and the refused second scan from Task 3."
- Pass: signs in, overview today figures include the new payment,
  Transactions shows the 5.00 EUR parking payment, Security events shows the
  repeated-scan refusal; tester cannot see cafe (Krantas) payments.
- Watch for: today figures stale or from another day, tenant data leaking
  across organisations.

### Task 5 — Operator reads the platform view (limit 120 s)

- Start: signed out. Stop: tester has answered all three questions.
- Script: "Sign in as the operator and open the operator console. For today:
  which organisations took payments, what was the approved volume, and how
  many security events were there? Do not change any plan or status."
- Pass: `/ops` Today window shows Evertas and Krantas with approved counts/
  volume including Tasks 1–2, a security-event count that includes Task 3,
  and the plan/estimate columns; tester confirms no customer, description,
  plate or order details are shown there.
- Watch for: aggregates disagreeing with the owner console, personal or
  payment-detail data visible to the operator, accidental plan/status change.

### Record sheet

Copy this table per testing session. Times in seconds.

| Task | Run 1 time / pass? | Run 2 time / pass? | Run 3 time / pass? | Notes (hints, confusion, exact wording) |
|---|---|---|---|---|
| 1 Parking pay | | | | |
| 2 Cafe pay | | | | |
| 3 Reuse refused + recover | | | | |
| 4 Owner console | | | | |
| 5 Operator `/ops` | | | | |

After the 15 runs, summarise: median time per task, passes out of 3, and the
single worst confusion. A task passes overall only if at least 2 of 3 runs
pass inside the limit without a hint. File wording problems against the exact
screen text the tester misread.

## What not to claim

- Do not claim real money moved, a real wallet was used, or card data was
  taken. The gateway is simulated; a description starting with "decline" is
  the seeded decline test.
- Do not claim the browser check decides payment, or that it checks the
  description/plate/order. The server verified the signature over the signed
  fields; the browser check is a second, advisory signature check.
- Do not claim a signature stops a fake sticker pointing at another website.
  It stops changed, copied, expired and reused codes reaching payment here,
  and records the attempts.
- Do not show kiosk secrets, `.demo.json`, or the seed printout to the
  audience. Connect kiosks before the demo starts.

## Two-factor authentication check (FR-28, FR-29)

Two-factor authentication is mandatory for every real organisation
account: registration, invitation acceptance and every sign-in need
the password and then an authenticator code, and an account that has
not enrolled yet is forced through setup (QR scan, confirm, save the
recovery codes) before the console opens. It cannot be turned off; a
new or lost phone is handled by reset/re-enrol with the password and
a current code or recovery code.

There are exactly two exemptions, and both are labelled in the
interface, so do not claim that every account uses a code:

- **Demo exemption.** The seeded demo accounts are marked as demo
  accounts when the seed creates them, so the demo above signs in
  with the password only and never asks for a code. Registering a
  demo-looking email address does not get the exemption.
- **Operator exemption.** The operator signs in to `/ops` with the
  password only and is not asked for a code.

To check TOTP by hand, register a throwaway organisation account (do
not use a seeded demo account, and do not enrol one: enrolment ends
its demo exemption):

1. Register a new organisation through the wizard (account,
   organisation type and logo, first location, optional first kiosk
   with editable presets or skip it, review and create). After
   creation a modal-style
   setup card asks for the authenticator setup; the console is not
   open behind it. Scan the QR code with an authenticator app
   (Google Authenticator, Microsoft Authenticator, Authy or Apple
   Passwords) and enter the 6-digit code to confirm.
2. Save the eight recovery codes offline and continue. Each works
   once; they are shown only at enrolment.
3. Sign out. Signing in again asks for the password first, then a
   modal-style code card for the 6-digit code. The password alone
   does not open the console, and the same code does not work twice.
4. Sign out again and sign in with one recovery code instead of the
   app code. That recovery code must not work a second time.
5. In **My account → Two-factor authentication** there is no turn-off.
   Reset asks for the password and a current code or recovery code;
   the password alone cannot start it.
6. Sign out revokes every session: an old browser tab that was signed
   in must ask for sign-in again.
7. Check the exemptions stay labelled: the seeded demo sign-in box
   says "demo exemption", and the operator sign-in page and `/ops`
   say "operator exemption".
