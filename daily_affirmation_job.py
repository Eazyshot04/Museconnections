#!/usr/bin/env python3
"""Job #3: Daily Morning Affirmation Video (workdays only).

Pipeline (America/New_York):
  1. Workday gate: check the IFS ATL OPERATIONAL SCHEDULE calendar for a
     shift today. No shift -> SKIPPED_OFF_DAY, zero spend.
  2. Bounded-section + idempotency preflight: locate the standalone
     section label "Gemini Job #3 daily entries" in the Muse Upgrades
     Blackboard Doc. If it is missing or duplicated, FAIL BEFORE any paid
     call. If today's date already has an entry, stop (no paid call).
  3. Pick the day's affirmation (never repeats a line already in the log)
     and one pre-approved reference image from the Drive input folder.
  4. ONE paid call to gemini-omni-1.2-flash (10s, 720p, 9:16, synced
     audio). No automatic retry, ever.
  5. Upload the video to the Muse Creations Drive folder and insert a
     dated entry INSIDE the bounded Job #3 section only.

Modes:
  --dry-run   Read-only checks only: zero paid calls, zero Drive/Docs
              writes. Prints the plan and exits.
  --self-test Offline unit tests for the pure helpers. No network, no
              Google/Gemini calls.

All secrets come from the environment (GitHub Actions Secrets). No
credential value is ever printed or written to the repo.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------
# Constants (non-secret configuration)
# --------------------------------------------------------------------------

TZ = ZoneInfo("America/New_York")

BLACKBOARD_DOC_ID = "1JfvIR8DuZ4W0Fqe6vxL32bQnJa62YivHiiUEWJqLGy0"
SECTION_LABEL = "Gemini Job #3 daily entries"

SCHEDULE_CALENDAR_ID = (
    "43tasjnoh8en094hsujhcvp2660iq7k2@import.calendar.google.com"
)

OUTPUT_FOLDER_ID = "1vOsvtWRCnIJwCP4Ad5usKZoPxjeMkm02"  # Muse Creations

VIDEO_MODEL = "gemini-omni-1.2-flash"
VIDEO_DURATION = "10s"
VIDEO_RESOLUTION = "720p"
VIDEO_ASPECT_RATIO = "9:16"

DEFAULT_VOICE_STYLE = "warm, confident delivery"

OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/documents",
]

IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/webp")

# A calendar event counts as a shift UNLESS its summary clearly indicates
# the day is off or the event was cancelled. We deliberately do NOT invent
# mappings for Delta schedule codes (WH, ADO, PBE, ...): if a code's
# meaning is ambiguous, the event still counts as a shift. See README.md.
_OFF_PATTERNS = (
    re.compile(r"\bcancel+ed\b", re.IGNORECASE),
    re.compile(r"\bcancelled\b", re.IGNORECASE),
    re.compile(r"\bday off\b", re.IGNORECASE),
    re.compile(r"\boff day\b", re.IGNORECASE),
    re.compile(r"\bday of leave\b", re.IGNORECASE),
    re.compile(r"\bno shift\b", re.IGNORECASE),
    re.compile(r"^\s*off\s*$", re.IGNORECASE),
)

AFFIRMATIONS = [
    "I start today clear, steady, and ready.",
    "I handle what comes my way, one thing at a time.",
    "My focus is sharp and my pace is my own.",
    "I bring calm to every room I walk into.",
    "Today I lead with patience and purpose.",
    "I am prepared, and I trust my preparation.",
    "Small steps, done well, move me forward.",
    "I choose steady over rushed, every time.",
    "My work matters, and I do it with care.",
    "I meet challenges early and solve them cleanly.",
    "I keep my word to myself today.",
    "I am the calm in the middle of the busy.",
    "Today I notice what's working and build on it.",
    "I give my best attention to what matters most.",
    "I finish what I start, and I start what matters.",
    "My energy goes where my priorities are.",
    "I speak clearly, listen fully, and act fairly.",
    "I am grateful for how far I've come.",
    "Today is a fresh page, and I write it well.",
    "I stay grounded when the day gets loud.",
    "I trust the process I've built for myself.",
    "I show up early, prepared, and present.",
    "Every task today gets my honest best.",
    "I turn pressure into focus.",
    "I am building a life I don't need a break from.",
    "Today I protect my time and my peace.",
    "I learn fast, adjust faster, and keep moving.",
    "My consistency is my advantage.",
    "I start strong and stay steady.",
    "Today, I am exactly where I need to be.",
]


class JobError(Exception):
    """Fatal, expected failure (fail safely, no paid retry)."""


class SectionError(JobError):
    """The bounded blackboard section is missing, duplicated, or unsafe."""


# --------------------------------------------------------------------------
# Pure helpers (unit-tested by --self-test; no network, no Google imports)
# --------------------------------------------------------------------------


def clearly_indicates_off(summary: str, status: str = "") -> bool:
    """True only when an event CLEARLY means off/cancelled."""
    if (status or "").lower() == "cancelled":
        return True
    text = summary or ""
    return any(p.search(text) for p in _OFF_PATTERNS)


def is_workday(events: list[dict]) -> bool:
    """Any event that does not clearly indicate off/cancelled = a shift."""
    return any(
        not clearly_indicates_off(e.get("summary", ""), e.get("status", ""))
        for e in events
    )


def paragraphs_from_document(doc: dict) -> list[dict]:
    """Flatten a Docs API document into paragraph records."""
    out = []
    body = (doc or {}).get("body", {})
    for element in body.get("content", []):
        para = element.get("paragraph")
        if not para:
            continue
        text = "".join(
            (el.get("textRun") or {}).get("content", "")
            for el in para.get("elements", [])
        )
        style = (para.get("paragraphStyle") or {}).get("namedStyleType", "")
        out.append(
            {
                "text": text,
                "style": style,
                "start": element.get("startIndex", 0),
                "end": element.get("endIndex", 0),
            }
        )
    return out


_SIBLING_SECTION_RE = re.compile(
    r"^\s*(Gemini|Muse)\s+Job\s+#\d+\b|^\s*Job\s+#\d+\b", re.IGNORECASE
)
_HEADING_STYLES = {"HEADING_1", "HEADING_2", "TITLE"}


def find_section_bounds(
    paragraphs: list[dict], doc_end_index: int
) -> tuple[int, int]:
    """Return (insert_index, section_start) for the bounded Job #3 section.

    The section starts at the standalone paragraph whose text is exactly
    SECTION_LABEL and ends just before the next heading at the same or
    higher level, or the next sibling Job section label, or the document
    end. Raises SectionError if the label is missing or duplicated.
    """
    matches = [
        i for i, p in enumerate(paragraphs) if p["text"].strip() == SECTION_LABEL
    ]
    if not matches:
        raise SectionError(
            f"Section label {SECTION_LABEL!r} not found in blackboard Doc. "
            "Refusing to continue (no paid call made)."
        )
    if len(matches) > 1:
        raise SectionError(
            f"Section label {SECTION_LABEL!r} found {len(matches)} times in "
            "blackboard Doc. Refusing to continue (no paid call made)."
        )
    start_i = matches[0]
    section_start = paragraphs[start_i]["start"]
    insert_index = doc_end_index - 1  # last valid insert position
    for p in paragraphs[start_i + 1 :]:
        if p["style"] in _HEADING_STYLES or _SIBLING_SECTION_RE.match(p["text"]):
            insert_index = p["start"]
            break
    if insert_index <= section_start:
        raise SectionError("Computed section bounds are invalid; refusing.")
    return insert_index, section_start


def section_text(paragraphs: list[dict], section_start: int, insert_index: int) -> str:
    """Text of the paragraphs inside the bounded section."""
    return "".join(
        p["text"] for p in paragraphs if section_start < p["start"] < insert_index
    ) + "".join(
        p["text"]
        for p in paragraphs
        if p["start"] == section_start and p["text"].strip() != SECTION_LABEL
    )


def entry_exists_for_date(text: str, date_str: str) -> bool:
    """Idempotency check: a dated entry already exists in the section."""
    return re.search(rf"^Date:\s*{re.escape(date_str)}\s*$", text, re.MULTILINE) is not None


def used_lines(text: str) -> set[str]:
    """Affirmation lines already present in the section log."""
    return {
        m.group(1).strip().strip('"')
        for m in re.finditer(r"^Line:\s*(.+)$", text, re.MULTILINE)
    }


def choose_affirmation(date_str: str, used: set[str]) -> str:
    """Deterministic, non-repeating pick for the date."""
    remaining = [a for a in AFFIRMATIONS if a not in used]
    if not remaining:
        raise JobError(
            "All built-in affirmations have been used in the log. "
            "Add more lines to AFFIRMATIONS before running again."
        )
    digest = hashlib.sha256(date_str.encode("utf-8")).hexdigest()
    return remaining[int(digest, 16) % len(remaining)]


def build_entry_text(
    *,
    date_str: str,
    status: str,
    line: str = "",
    file_name: str = "",
    drive_file_id: str = "",
    reference_name: str = "",
    generated_at: str = "",
    note: str = "",
) -> str:
    lines = [f"Date: {date_str}", f"Status: {status}"]
    if line:
        lines.append(f'Line: "{line}"')
    if file_name:
        lines.append(f"File: {file_name}")
    if drive_file_id:
        lines.append(f"Drive file ID: {drive_file_id}")
    if reference_name:
        lines.append(f"Reference: {reference_name}")
    if generated_at:
        lines.append(f"Generated: {generated_at}")
    lines.append(f"Model: {VIDEO_MODEL}")
    if note:
        lines.append(f"Note: {note}")
    return "\n" + "\n".join(lines) + "\n"
# --------------------------------------------------------------------------
# Google / Gemini access (lazy imports so --self-test needs no deps)
# --------------------------------------------------------------------------


def _load_oauth_credentials():
    raw = os.environ.get("GOOGLE_OAUTH_CREDENTIALS_JSON", "").strip()
    if not raw:
        raise JobError(
            "GOOGLE_OAUTH_CREDENTIALS_JSON is not set. Ellaway must add it "
            "as a GitHub Actions secret himself (never via chat)."
        )
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise JobError(
            "GOOGLE_OAUTH_CREDENTIALS_JSON is not valid JSON."
        ) from exc
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_info(info, OAUTH_SCOPES)
    if creds.expired and creds.refresh_token:
        from google.auth.transport.requests import Request

        creds.refresh(Request())
    return creds


def _build_services(creds):
    from googleapiclient.discovery import build

    return (
        build("calendar", "v3", credentials=creds, cache_discovery=False),
        build("drive", "v3", credentials=creds, cache_discovery=False),
        build("docs", "v1", credentials=creds, cache_discovery=False),
    )


def _todays_events(calendar_svc, date_local: datetime) -> list[dict]:
    start = datetime.combine(date_local.date(), time.min, TZ)
    end = start + timedelta(days=1)
    resp = (
        calendar_svc.events()
        .list(
            calendarId=SCHEDULE_CALENDAR_ID,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )
    return [
        {"summary": e.get("summary", ""), "status": e.get("status", "")}
        for e in resp.get("items", [])
    ]


def _get_blackboard(docs_svc) -> tuple[list[dict], int]:
    doc = docs_svc.documents().get(documentId=BLACKBOARD_DOC_ID).execute()
    paragraphs = paragraphs_from_document(doc)
    end_index = 1
    content = (doc.get("body") or {}).get("content", [])
    if content:
        end_index = content[-1].get("endIndex", 1)
    return paragraphs, end_index


def _insert_into_section(docs_svc, insert_index: int, text: str) -> None:
    docs_svc.documents().batchUpdate(
        documentId=BLACKBOARD_DOC_ID,
        body={
            "requests": [
                {"insertText": {"location": {"index": insert_index}, "text": text}}
            ]
        },
    ).execute()


def _list_reference_images(drive_svc) -> list[dict]:
    folder_id = os.environ.get("DRIVE_INPUT_FOLDER_ID", "").strip()
    if not folder_id:
        raise JobError(
            "DRIVE_INPUT_FOLDER_ID is not set. Ellaway must add the "
            "reference-images folder ID as a GitHub Actions secret."
        )
    mime_q = " or ".join(f"mimeType = '{m}'" for m in IMAGE_MIME_TYPES)
    resp = (
        drive_svc.files()
        .list(
            q=f"'{folder_id}' in parents and ({mime_q}) and trashed = false",
            fields="files(id,name,mimeType)",
            orderBy="name",
            pageSize=10,
        )
        .execute()
    )
    files = resp.get("files", [])
    if not files:
        raise JobError(
            "No PNG/JPEG/WebP reference images found in the Drive input "
            "folder. Refusing to continue (no paid call made)."
        )
    return files


def _download_file_bytes(drive_svc, file_id: str) -> bytes:
    from googleapiclient.http import MediaIoBaseDownload

    request = drive_svc.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buf.getvalue()


def _generate_video(reference: dict, reference_bytes: bytes, line: str) -> bytes:
    """The single paid call. Called at most once per run, never retried."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise JobError(
            "GEMINI_API_KEY is not set. Ellaway must add it as a GitHub "
            "Actions secret himself (never via chat)."
        )
    from google import genai
    from google.genai import types

    voice_style = os.environ.get("VOICE_STYLE", DEFAULT_VOICE_STYLE)
    prompt = (
        "In a single continuous shot, the character from the reference "
        "image stands in a futuristic workspace, wearing a fully compliant "
        "outfit, and speaks exactly this one line and nothing else, with a "
        f"{voice_style}: \"{line}\" No other dialogue. On-screen captions "
        "show exactly that same line and no other text."
    )
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta"),
    )
    interaction = client.interactions.create(
        model=VIDEO_MODEL,
        input=[
            {
                "type": "image",
                "data": base64.b64encode(reference_bytes).decode("ascii"),
                "mime_type": reference["mimeType"],
            },
            {"type": "text", "text": prompt},
        ],
        response_format={
            "type": "video",
            "aspect_ratio": VIDEO_ASPECT_RATIO,
            "resolution": VIDEO_RESOLUTION,
            "duration": VIDEO_DURATION,
        },
    )
    data = getattr(getattr(interaction, "output_video", None), "data", None)
    if not data:
        # Fallback: scan the interaction steps for a video content block.
        for step in getattr(interaction, "steps", []) or []:
            for block in getattr(step, "content", []) or []:
                if getattr(block, "type", "") == "video" and getattr(
                    block, "data", None
                ):
                    data = block.data
                    break
            if data:
                break
    if not data:
        raise JobError("Gemini returned no video data. Not retrying.")
    return base64.b64decode(data)


def _upload_video(drive_svc, file_name: str, video_bytes: bytes) -> str:
    from googleapiclient.http import MediaIoBaseUpload

    media = MediaIoBaseUpload(
        io.BytesIO(video_bytes), mimetype="video/mp4", resumable=False
    )
    created = (
        drive_svc.files()
        .create(
            body={"name": file_name, "parents": [OUTPUT_FOLDER_ID]},
            media_body=media,
            fields="id",
        )
        .execute()
    )
    return created["id"]


# --------------------------------------------------------------------------
# Main flow
# --------------------------------------------------------------------------


def run(dry_run: bool) -> int:
    now_local = datetime.now(TZ)
    date_str = now_local.date().isoformat()

    # Scheduled-run window guard: the two UTC crons (08:30 / 09:30) cover
    # EDT and EST; only the one landing in 04:00-04:59 America/New_York
    # proceeds. Manual runs are not window-gated.
    if os.environ.get("SCHEDULED_RUN", "").lower() == "true":
        if now_local.hour != 4:
            print(
                f"SKIPPED_OUTSIDE_WINDOW: local time {now_local:%H:%M} ET "
                "is outside the 4:00-4:59 AM window."
            )
            return 0

    missing = [
        name
        for name in (
            "GOOGLE_OAUTH_CREDENTIALS_JSON",
            "DRIVE_INPUT_FOLDER_ID",
        )
        if not os.environ.get(name, "").strip()
    ]
    if not dry_run and not os.environ.get("GEMINI_API_KEY", "").strip():
        missing.append("GEMINI_API_KEY")
    if missing:
        print(
            "BLOCKED: missing required environment secret(s): "
            + ", ".join(missing)
            + ". Ellaway adds these in GitHub -> Settings -> Secrets and "
            "variables -> Actions. Nothing was called or written."
        )
        return 2

    creds = _load_oauth_credentials()
    calendar_svc, drive_svc, docs_svc = _build_services(creds)

    # 1. Workday gate (read-only).
    events = _todays_events(calendar_svc, now_local)
    if not is_workday(events):
        print(f"SKIPPED_OFF_DAY: no shift on {date_str}. Zero spend.")
        if not dry_run:
            try:
                paragraphs, end_index = _get_blackboard(docs_svc)
                insert_index, start = find_section_bounds(paragraphs, end_index)
                if not entry_exists_for_date(
                    section_text(paragraphs, start, insert_index), date_str
                ):
                    _insert_into_section(
                        docs_svc,
                        insert_index,
                        build_entry_text(
                            date_str=date_str,
                            status="SKIPPED_OFF_DAY",
                            note="No shift on the operational schedule.",
                        ),
                    )
            except Exception as exc:  # logging must never crash the gate
                print(f"WARNING: could not log SKIPPED_OFF_DAY: {exc}")
        return 0

    shift_summaries = [
        e["summary"] for e in events if not clearly_indicates_off(
            e["summary"], e["status"]
        )
    ]
    print(f"Workday confirmed for {date_str}: {shift_summaries}")

    # 2. Bounded-section + idempotency preflight (read-only, before spend).
    paragraphs, end_index = _get_blackboard(docs_svc)
    insert_index, start = find_section_bounds(paragraphs, end_index)
    existing_text = section_text(paragraphs, start, insert_index)
    if entry_exists_for_date(existing_text, date_str):
        print(f"ALREADY_LOGGED: an entry for {date_str} exists. No paid call.")
        return 0

    # 3. Reference image + affirmation (read-only).
    references = _list_reference_images(drive_svc)
    reference = references[0]
    line = choose_affirmation(date_str, used_lines(existing_text))
    file_name = f"daily-affirmation-{date_str}.mp4"

    if dry_run:
        print("DRY_RUN plan (zero paid calls, zero Drive/Docs writes):")
        print(f"  Date:        {date_str}")
        print(f"  Shift(s):    {shift_summaries}")
        print(f"  Section:     {SECTION_LABEL!r} found once, insert index {insert_index}")
        print(f"  Reference:   {reference['name']}")
        print(f"  Line:        {line!r}")
        print(f"  Output:      {file_name} -> Muse Creations folder")
        print(f"  Model:       {VIDEO_MODEL} ({VIDEO_DURATION}, {VIDEO_RESOLUTION}, {VIDEO_ASPECT_RATIO})")
        return 0

    # 4-5. One paid call, upload, bounded log entry. No retries.
    try:
        reference_bytes = _download_file_bytes(drive_svc, reference["id"])
        video_bytes = _generate_video(reference, reference_bytes, line)
        drive_file_id = _upload_video(drive_svc, file_name, video_bytes)
        # Re-read the Doc right before writing so the insert index is fresh.
        paragraphs, end_index = _get_blackboard(docs_svc)
        insert_index, start = find_section_bounds(paragraphs, end_index)
        if entry_exists_for_date(
            section_text(paragraphs, start, insert_index), date_str
        ):
            print(
                "WARNING: a dated entry appeared during generation; "
                "video was uploaded but no duplicate entry was written."
            )
            return 0
        _insert_into_section(
            docs_svc,
            insert_index,
            build_entry_text(
                date_str=date_str,
                status="GENERATED",
                line=line,
                file_name=file_name,
                drive_file_id=drive_file_id,
                reference_name=reference["name"],
                generated_at=now_local.isoformat(timespec="seconds"),
            ),
        )
        print(f"GENERATED: {file_name} uploaded and logged for {date_str}.")
        return 0
    except Exception as exc:
        # Best-effort FAILED log inside the bounded section. If logging
        # itself fails (credentials, network), the GitHub run failure plus
        # Muse's morning missing-entry check are the backstop.
        try:
            paragraphs, end_index = _get_blackboard(docs_svc)
            insert_index, start = find_section_bounds(paragraphs, end_index)
            if not entry_exists_for_date(
                section_text(paragraphs, start, insert_index), date_str
            ):
                _insert_into_section(
                    docs_svc,
                    insert_index,
                    build_entry_text(
                        date_str=date_str,
                        status="FAILED",
                        line=line,
                        reference_name=reference["name"],
                        note=f"{type(exc).__name__}: {exc}"[:300],
                    ),
                )
        except Exception as log_exc:
            print(f"WARNING: could not log FAILED entry: {log_exc}")
        print(f"FAILED: {type(exc).__name__}: {exc}. No retry attempted.")
        return 1


# --------------------------------------------------------------------------
# Offline self-test for the pure helpers
# --------------------------------------------------------------------------


def _fake_doc() -> dict:
    def para(text, style="NORMAL_TEXT"):
        return {
            "paragraph": {
                "elements": [{"textRun": {"content": text + "\n"}}],
                "paragraphStyle": {"namedStyleType": style},
            }
        }

    content = []
    idx = 1
    raw = [
        ("Job #3: Daily Morning Affirmation", "HEADING_1"),
        ("Some instructions.", "NORMAL_TEXT"),
        (SECTION_LABEL, "NORMAL_TEXT"),
        ("Date: 2026-12-16", "NORMAL_TEXT"),
        ("Status: GENERATED", "NORMAL_TEXT"),
        ('Line: "I start today clear, steady, and ready."', "NORMAL_TEXT"),
        ("Gemini Job #4 redesign", "NORMAL_TEXT"),
        ("Job #4 content must not be touched.", "NORMAL_TEXT"),
    ]
    for text, style in raw:
        p = para(text, style)
        p["startIndex"] = idx
        idx += len(text) + 1
        p["endIndex"] = idx
        content.append(p)
    return {"body": {"content": content}}


def self_test() -> int:
    failures = []

    def check(name, cond):
        print(("PASS " if cond else "FAIL ") + name)
        if not cond:
            failures.append(name)

    # Workday gate
    check("no events = off day", not is_workday([]))
    check("shift event = workday", is_workday([{"summary": "Shift as WH 9", "status": ""}]))
    check(
        "cancelled event = off",
        not is_workday([{"summary": "Shift as WH 9", "status": "cancelled"}]),
    )
    check(
        "'Day off' summary = off",
        not is_workday([{"summary": "Day off", "status": "confirmed"}]),
    )
    check(
        "ambiguous code still counts as shift",
        is_workday([{"summary": "Shift as ADO", "status": "confirmed"}]),
    )

    # Bounded section
    doc = _fake_doc()
    paragraphs = paragraphs_from_document(doc)
    end_index = doc["body"]["content"][-1]["endIndex"]
    insert_index, start = find_section_bounds(paragraphs, end_index)
    job4 = next(p for p in paragraphs if p["text"].startswith("Gemini Job #4"))
    check("insert lands before Job #4 section", insert_index == job4["start"])
    text = section_text(paragraphs, start, insert_index)
    check("section text has prior entry", "Date: 2026-12-16" in text)
    check("section text excludes Job #4", "must not be touched" not in text)

    dup = _fake_doc()
    dup["body"]["content"].append(
        {
            "startIndex": 9999,
            "endIndex": 10030,
            "paragraph": {
                "elements": [{"textRun": {"content": SECTION_LABEL + "\n"}}],
                "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
            },
        }
    )
    try:
        find_section_bounds(paragraphs_from_document(dup), 10031)
        check("duplicated label raises", False)
    except SectionError:
        check("duplicated label raises", True)

    missing = {"body": {"content": []}}
    try:
        find_section_bounds(paragraphs_from_document(missing), 1)
        check("missing label raises", False)
    except SectionError:
        check("missing label raises", True)

    # Idempotency + non-repeat
    check("entry exists for 2026-12-16", entry_exists_for_date(text, "2026-12-16"))
    check("no entry for 2026-12-17", not entry_exists_for_date(text, "2026-12-17"))
    used = used_lines(text)
    pick1 = choose_affirmation("2026-12-17", used)
    pick2 = choose_affirmation("2026-12-17", used)
    check("affirmation is deterministic", pick1 == pick2)
    check("affirmation does not repeat log", pick1 not in used)

    entry = build_entry_text(
        date_str="2026-12-17", status="GENERATED", line=pick1, file_name="x.mp4"
    )
    check("entry carries Date line", entry_exists_for_date(entry, "2026-12-17"))

    print("SELF-TEST " + ("FAILED" if failures else "PASSED"))
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read-only preflight: zero paid calls, zero Drive/Docs writes.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline unit tests for the pure helpers and exit.",
    )
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    dry_run = args.dry_run or os.environ.get("DRY_RUN", "").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        return run(dry_run)
    except JobError as exc:
        print(f"BLOCKED: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
