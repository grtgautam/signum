# Decision and manual test log — for Gautam to fill in

This is a blank template. Nothing here is written as if Gautam already said
or did it. Fill each row in your own words, on the day it happens. If
something was not done, write "not done" — that is a true and useful entry.
Do not backdate entries, and do not copy wording from the thesis, from chat,
or from an AI tool into the "my words" columns: this log exists so the
defence answers and the AI declaration can point at what you actually
decided, tested and found.

How to use it:

1. One row per decision, test session or problem. Add rows as needed; never
   delete a row because the result was bad.
2. Keep each entry short: what, when, what happened, what you decided next.
3. Where a row asks for exact screen wording, copy it from the screen.
4. If a decision changes later, add a new row and link it to the old one
   ("changes row D-__"). Do not edit the old row into the new decision.

## 1. Decisions

Prompts only — the decision and the reason must be yours. Add your own rows
for decisions not listed here.

| ID | Date | Question to decide | Options I considered | My decision (my words) | Why (my words) | What it changes (code / thesis / demo) | Still open? |
|---|---|---|---|---|---|---|---|
| D-01 | | Are the supervisor-suggested features sign-off conditions, or improvements if time allows? | | | | | |
| D-02 | | At thesis freeze: deploy the supervisor updates, or show a local preview only? | | | | | |
| D-03 | | Which recommended defaults for the thesis update do I accept, change or reject? (name each one) | | | | | |
| D-04 | | What is the exact new row for the Appendix AI declaration for the supervisor-update work? (tool, what it did, what I did) | | | | | |
| D-05 | | Pricing basis and free tier: what exactly did I choose, and why? | | | | | |
| D-06 | | Two-factor method: what did I choose between the options, and why? | | | | | |
| D-07 | | | | | | | |
| D-08 | | | | | | | |

## 2. Manual test sessions

Use the 5 tasks × 3 runs script in
[DEMO_AND_MANUAL_TEST.md](DEMO_AND_MANUAL_TEST.md#timed-manual-test-5-tasks--3-runs).
Copy the session block for each session. Times in seconds. A hint given
during a run is a failed run — write the hint down.

### Session ___ — date: ______  tester(s): ______________  build/branch: ______________  database: demo / other (say which): ______

| Task | Run 1 time / pass? | Run 2 time / pass? | Run 3 time / pass? | Notes (hints, confusion, exact wording misread) |
|---|---|---|---|---|
| 1 Parking pay (limit 90 s) | | | | |
| 2 Cafe pay (limit 90 s) | | | | |
| 3 Reuse refused + recover (limit 120 s) | | | | |
| 4 Owner console (limit 120 s) | | | | |
| 5 Operator `/ops` (limit 120 s) | | | | |

Session summary (fill after the 15 runs):

- Median time per task: 1 ___ 2 ___ 3 ___ 4 ___ 5 ___
- Passes out of 3 per task: 1 ___ 2 ___ 3 ___ 4 ___ 5 ___
- Single worst confusion, in the tester's words if possible:
- What I will change because of this session (or "nothing, because…"):
- Screens I could not test, and why:

## 3. Problems found by hand

One row per problem, including problems in the thesis file and the demo,
not only in the website.

| ID | Date | Where (screen / page / file) | What I did | What I expected | What happened (exact wording if shown) | Fixed? How / commit | Checked again by me? Date |
|---|---|---|---|---|---|---|---|
| P-01 | | | | | | | |
| P-02 | | | | | | | |
| P-03 | | | | | | | |
| P-04 | | | | | | | |
| P-05 | | | | | | | |

## 4. Demo rehearsals and offline backup

| Date | Live, video, screenshots or paper? | Time for the 90-second script | Where I got stuck | Backup switch practised? Time to switch | What I will change |
|---|---|---|---|---|---|
| | | | | | |
| | | | | | |
| | | | | | |

Offline backup capture (see [OFFLINE_BACKUP.md](OFFLINE_BACKUP.md)):

- Screenshots captured on: ______  seed date used: ______  screens missing:
- Video recorded on: ______  length: ______  plays with network off? yes / no
- Copies checked offline — laptop: ______  USB: ______  phone: ______  paper printed: ______

## 5. Final checks before submission / defence

Tick and date only what you personally checked. Leave the rest blank.

| Check | Done? | Date | Note in my words |
|---|---|---|---|
| Thesis file opens in Microsoft Word in edit mode | | | |
| Word updated fields; page count confirmed | | | |
| Appendix AI declaration signed and dated | | | |
| Programme code on the title page checked against the guideline template | | | |
| Lithuanian abstract read by me | | | |
| Key AI prompts/outputs kept until the defence ends | | | |
| Demo rehearsed live once, start to finish | | | |
| Offline backup tested with network off | | | |
| Allowed websites list reviewed for removal after code and thesis finish | | | |

## 6. Defence-day record (fill the same day)

- Date and place:
- Live demo worked? If not, which backup did I use, and what failed?
- Questions I was asked that I could not answer well:
- Anything I said that I later realised was wrong:
- Follow-ups I promised, and to whom:
