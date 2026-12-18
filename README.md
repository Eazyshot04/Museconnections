# Job #3: Daily Morning Affirmation Video Automation

Automated pipeline that, on Ellaway's workdays only, generates a fresh
10-second vertical morning-affirmation video with Gemini Omni, uploads it
to the Muse Creations Drive folder, and logs a dated entry inside the
Job #3 section of the Muse Upgrades Blackboard. On off days it does
nothing and spends nothing. Yesterday's video is never reused.

Status: **local package only.** Nothing here runs until Ellaway connects
GitHub, creates/selects a private repository, enters the secrets himself,
and approves the pilot. See "Remaining blockers" below.

## Files

| File | Purpose |
| --- | --- |
| `get_oauth_token.py` | One-time local OAuth 2.0 flow that produces the token JSON for the `GOOGLE_OAUTH_CREDENTIALS_JSON` secret. Run once on Ellaway's machine; never commit its input or output. |
| `daily_affirmation_job.py` | The job itself. Also has `--dry-run` (read-only) and `--self-test` (offline unit tests). |
| `requirements.txt` | Exactly pinned dependencies. |
| `.github/workflows/daily_affirmation.yml` | GitHub Actions schedule + manual dispatch. |

## How it works

1. **Workday gate (before any spend).** The job reads today's events on
   the `IFS ATL OPERATIONAL SCHEDULE Schedule` calendar
   (`43tasjnoh8en094hsujhcvp2660iq7k2@import.calendar.google.com`) in
   America/New_York. Any event counts as a shift **unless** its summary
   or status clearly indicates the day is off or the event was cancelled
   (for example "Day off", "cancelled"). No qualifying event means
   `SKIPPED_OFF_DAY`, an idempotent log entry, and zero spend.
2. **Bounded-section preflight (before any spend).** The job locates the
   standalone section label `Gemini Job #3 daily entries` in the Muse
   Upgrades Blackboard Doc (`1JfvIR8DuZ4W0Fqe6vxL32bQnJa62YivHiiUEWJqLGy0`).
   The label is currently body text, not a styled heading, so the match
   is on the exact standalone paragraph text. If the label is missing or
   appears more than once, the job fails safely **before** any paid call.
   The section ends just before the next HEADING_1/HEADING_2/TITLE
   paragraph or the next sibling `Gemini/Muse Job #N` section label, so
   entries can never land in Job #4 or later sections. The job never
   appends at the end of the document.
3. **Idempotency (before any spend).** If the section already contains
   `Date: YYYY-MM-DD` for today, the job stops. Combined with the GitHub
   concurrency lock (`daily-affirmation-video`), a delayed or duplicate
   run cannot double-generate.
4. **Affirmation + reference.** The day's line is picked deterministically
   from a built-in list, excluding every line already in the log, so
   affirmations do not repeat. The reference image is the first
   PNG/JPEG/WebP (by name) in the Drive input folder; references are
   pre-approved by Ellaway and no daily image-edit call is made.
5. **One paid call.** `gemini-omni-1.2-flash` via the Interactions API
   (`google-genai==3.11.1`, `HttpOptions(api_version="v1beta")`),
   10 seconds, 720p, 9:16, synced audio, voice style from `VOICE_STYLE`
   (default: "warm, confident delivery"). **Hard cap: one paid attempt
   per day. No automatic retry after any failure or uncertain outcome.**
6. **Upload + log.** The MP4 is uploaded to Muse Creations
   (`1vOsvtWRCnIJwCP4Ad5usKZoPxjeMkm02`) as
   `daily-affirmation-YYYY-MM-DD.mp4`, the Doc is re-read, and a dated
   entry (date, status, exact line, file name, Drive file ID, reference
   filename, generation time, model) is inserted inside the bounded
   section. Failures attempt a `FAILED` entry the same way; if logging
   itself is impossible (credentials/network), the failed GitHub run plus
   Muse's morning missing-entry check are the backstop.

## Schedule

GitHub cron is UTC-only and scheduled runs can be delayed or, rarely,
dropped. The workflow therefore fires at both 08:30 and 09:30 UTC; the
script checks the America/New_York clock and only proceeds between
4:00 and 4:59 AM local (4:30 AM target). Entry target is 5:40 AM ET;
Muse checks around 5:50 AM, delivers by 6:00 AM in the dedicated
"Daily Morning Affirmation" chat, and rechecks once around 6:15 AM.
Late videos are labeled late; older videos are never substituted.

## Cost (base video output only)

`gemini-omni-1.2-flash` 720p video output is 5,792 tokens/second at
$12.00 per 1M tokens: **about $0.69504 per 10-second clip**, about
$2.09 for the 3-video pilot, about $13.90–$15.29 per month at 20–22
workdays. Input tokens, taxes/fees, and price changes are extra. The
workday gate is what keeps this at workdays only instead of every day.

## Setup (Ellaway's steps, in order)

1. Connect GitHub to Muse and create a **private** repository; add
   these five files at the paths shown above.
2. Google Cloud: enable the Calendar API, Drive API, and Docs API;
   create a **Desktop app** OAuth client; download `client_secret.json`
   locally. (No service account: service accounts cannot own files in a
   personal My Drive.)
3. Run the one-time token helper locally and follow its printed steps:
   `python get_oauth_token.py --client-secrets client_secret.json --output oauth_token.json`
   If the OAuth consent screen stays in "Testing", refresh tokens expire
   after 7 days; publish the consent screen for unattended runs.
4. In GitHub -> Settings -> Secrets and variables -> Actions, Ellaway
   personally creates exactly these secrets (never paste secrets in
   chat):
   - `GEMINI_API_KEY` (from a paid-tier Google AI Studio project with a
     billing alert set)
   - `GOOGLE_OAUTH_CREDENTIALS_JSON` (contents of `oauth_token.json`;
     then delete both local JSON files)
   - `DRIVE_INPUT_FOLDER_ID` (the dedicated Drive folder holding the
     pre-approved reference images)
   Optional repository variable: `VOICE_STYLE`.
5. **Dry run first (zero spend):** Actions -> "Daily Morning Affirmation
   Video (Job #3)" -> Run workflow with `dry_run = true`. Confirm OAuth
   works, the calendar gate reports today's shift (or SKIPPED_OFF_DAY),
   the bounded section is found exactly once, and the plan looks right.
6. **Pilot (separate approval):** only after Ellaway explicitly approves,
   run `dry_run = false` on 3 workdays and check clip quality, voice,
   lip sync, captions, Drive upload, and bounded logging before letting
   the schedule run live.

## Known limits and open questions

- **"Active shift" ambiguity (logged, not silently resolved).** The gate
  treats any calendar event as a shift unless it clearly says off or
  cancelled. Delta schedule codes (WH, ADO, PBE, PSC, and similar) are
  **not** mapped in code, because their meanings were not confirmed for
  this gate: if a code that actually means a day off ever appears as an
  event on the operational schedule, the job would generate on that day.
  Ellaway should confirm which event types/codes count as workdays; the
  fix belongs in `clearly_indicates_off` / `is_workday`.
- **OAuth scopes are the tested set, not proven minimal.** The token uses
  `calendar.readonly`, `drive.readonly`, `drive.file`, and `documents`.
  `drive.file` only reaches files the app creates or opens, so uploading
  into the pre-existing Muse Creations folder and reading the
  pre-existing blackboard Doc must be proven in the dry run/pilot; if
  Google rejects either, the scope design needs revisiting with
  Ellaway's approval before any sharing or permission change.
- **Captions and exact speech are generation targets, not guarantees.**
  The prompt requires the exact line and matching captions; the pilot
  must verify speech, captions, face, outfit, and lip sync before daily
  use.
- **GitHub schedule timing is best-effort.** Delays are tolerated by the
  window gate and idempotency; a fully dropped run shows up as a missing
  entry at Muse's 5:50/6:15 AM checks, not as a silent success.

## Remaining blockers (as of 2026-12-17)

1. GitHub is not yet connected in Muse; no repository exists yet.
2. No dedicated Drive reference-image folder has been identified, and no
   reference images have been approved for this job yet.
3. Separate explicit approvals from Ellaway are still required before:
   enabling/modifying Google Cloud billing or creating a paid API key;
   granting OAuth permissions or publishing the consent screen; any
   Drive/Calendar/Doc sharing change; the paid 3-video pilot; and
   enabling live scheduled runs.
4. The workday-gate event rule above needs Ellaway's confirmation.

## Local validation

```
python -m py_compile get_oauth_token.py daily_affirmation_job.py
python daily_affirmation_job.py --self-test
```

The self-test exercises the workday gate, bounded-section location,
duplicate/missing-label failures, idempotency, and non-repeating
affirmation choice against mock document data. It makes no network,
Google, or Gemini calls.
