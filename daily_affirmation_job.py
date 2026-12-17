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
