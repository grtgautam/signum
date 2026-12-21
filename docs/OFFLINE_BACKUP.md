# Offline backup: screenshots and video

Purpose: if the live demo fails at the defence, the same 90-second story can
still be shown with no network. This file is the preparation checklist. How
to switch during the defence is in
[DEMO_AND_MANUAL_TEST.md](DEMO_AND_MANUAL_TEST.md#offline-backup-plan-if-the-live-demo-fails).

State when this file was written (2026-12-19): there is **no
`docs/screenshots/` folder and no screenshot set in this repository**, so
there is nothing to reuse yet — the set below still has to be captured.
The images under `app/static/img/` are website illustrations, not evidence
screenshots; do not present them as screens of the working system. No
automated capture script is included: this machine has no headless browser
or Playwright installed, and an untested capture script would be worse than
none. Capture by hand with the checklist below; it takes one careful run.

## Rules for every capture

- Demo database and demo data only. Never production, never real names,
  plates, order numbers or payment data. Use a clearly fake plate or order
  value, for example order `0042`.
- No secrets in any frame: no kiosk secret, no `.demo.json`, no seed
  printout, no password, no recovery codes, no session address bar token.
  Connect kiosks and sign in **before** recording starts.
- Payments are simulated. Keep the simulated wording visible in frame; do
  not crop it out to make the screen look like real payment.
- Capture at the size the projector will show: full window, browser zoom
  100%, text readable from the back of the room. Check one image full-screen
  before capturing the rest.
- One fresh seed for the whole set, so dates, counts and amounts agree
  across every image and with the spoken script. If you re-seed, recapture
  the whole set; never mix two seeds.
- Name files in demo order (below) so they sort correctly with no presenter
  software. Keep the originals unchanged; annotate copies only, if at all.

## Screenshot checklist (in demo order)

Capture each screen once. Tick, date and initial each row when the file is
saved and checked full-screen.

| # | File name | Screen | Must be visible | Done |
|---|---|---|---|---|
| 01 | `01-parking-kiosk-amounts.png` | Parking kiosk, amounts | Parking prices incl. Parking 1 hour 5.00 EUR, parking scene | [ ] |
| 02 | `02-parking-code-countdown.png` | Parking kiosk, code shown | QR code, 90-second countdown, amount, plate if entered | [ ] |
| 03 | `03-pay-page-checks.png` | Phone pay page | Organisation name/logo, 5.00 EUR, "Paying for", plate if shown, green server banner, advisory browser check, simulated wording | [ ] |
| 04 | `04-receipt.png` | Phone receipt | Amount, organisation, simulated / no money moved wording | [ ] |
| 05 | `05-kiosk-paid.png` | Parking kiosk after payment | Paid / next-customer state | [ ] |
| 06 | `06-reuse-refused.png` | Phone, same code scanned again | Refusal reason, **no pay button** | [ ] |
| 07 | `07-cafe-kiosk-amounts.png` | Cafe kiosk, amounts | Cafe prices incl. Coffee and cake 4.50 EUR, cafe scene | [ ] |
| 08 | `08-cafe-pay-page.png` | Phone pay page, cafe | Krantas, UAB, 4.50 EUR, Coffee and cake, order number if entered | [ ] |
| 09 | `09-owner-overview.png` | Owner console overview | Today's paid count and amount including the two demo payments | [ ] |
| 10 | `10-owner-transactions.png` | Owner console, Transactions | The parking and cafe payments just made | [ ] |
| 11 | `11-owner-security-events.png` | Owner console, Security events | The repeated-scan refusal | [ ] |
| 12 | `12-operator-ops.png` | Operator console `/ops`, Today | Both organisations, approved volume, funnel, security events, plan estimate, simulated / no-billing wording | [ ] |
| 13 | `13-expired-refused.png` | Phone, expired code (optional) | Expired reason, no pay button | [ ] |

Phone screens (03, 04, 06, 08, 13): use the phone's own screenshot, then
copy the files to the laptop. Do not photograph the phone with another
camera; glare makes the checks unreadable, and unreadable checks are the
whole point of the demo.

## Video checklist

One continuous recording of the 90-second demo, following the table in
[DEMO_AND_MANUAL_TEST.md](DEMO_AND_MANUAL_TEST.md#the-90-second-demo):

- [ ] Record the laptop screen and the phone screen. If only one recording
      is possible, record the laptop and hold the phone to the camera only
      if every check on the pay page stays readable; otherwise record two
      clips and name them `video-1-laptop.mp4` and `video-2-phone.mp4`.
- [ ] Speak the same one-sentence lines as the live script, or record
      silent and speak over it in the room. Silent is safer: no wrong
      number is baked into the audio.
- [ ] Pause points must be obvious: code shown, pay page, receipt, reuse
      refused, owner console, operator view. Leave 2 seconds still on each.
- [ ] Total length close to 90 seconds; a long video invites skipping, and
      skipping loses the refusal.
- [ ] Play the finished file once with the network off, full-screen, sound
      as it will be in the room. A file that only plays in the editor is
      not a backup.
- [ ] File name: `00-demo-video.mp4` so it sorts before the screenshots.

## Where the backup lives

Keep three copies, all offline. A cloud link is not an offline backup.

| Copy | Location | Checked offline (date) |
|---|---|---|
| 1 | Laptop folder used at the defence, e.g. `signum-offline-backup/` | |
| 2 | USB stick carried separately from the laptop bag | |
| 3 | Phone, in the photos/files app, not only in a chat thread | |

Printed set: print screenshots 01–12 (one per page, colour if possible) and
carry the paper separately. Paper is backup 4 in the demo plan.

## Final check the day before

- [ ] Laptop in airplane mode: open the video and every screenshot.
- [ ] Phone in airplane mode: open its copy of the set.
- [ ] Every amount, organisation name and count matches the spoken script
      and the seeded story (parking 5.00 EUR, cafe 4.50 EUR).
- [ ] No secret, real plate, real name or production data in any frame —
      check address bars and window titles too.
- [ ] Battery charged, charger packed, USB stick packed, paper set packed.
- [ ] One full rehearsal switching from live to video mid-sentence, inside
      30 seconds, using the switch lines in the demo plan.

Record the capture date, seed date and any screen you could not capture in
[DECISION_AND_MANUAL_TEST_LOG.md](DECISION_AND_MANUAL_TEST_LOG.md). If a
screen has changed since capture, recapture it; a stale screenshot that
disagrees with the thesis is worse than a missing one.
