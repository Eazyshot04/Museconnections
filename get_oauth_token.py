#!/usr/bin/env python3
"""One-time local OAuth 2.0 helper for Job #3 (Daily Morning Affirmation).

Run this ONCE on Ellaway's own machine with a Google Cloud "Desktop app"
OAuth client secrets file. It opens a browser, asks Ellaway to approve the
scopes below, and writes the resulting authorized-user JSON (which contains
a refresh token) to a local file.

Then Ellaway pastes the CONTENTS of that file into the GitHub repository
secret GOOGLE_OAUTH_CREDENTIALS_JSON himself (GitHub -> Settings ->
Secrets and variables -> Actions) and DELETES both local JSON files.

Never paste the token file, the client secrets file, or any credential
value into chat, email, or the repository. This script never prints
credential contents.

Usage:
    python get_oauth_token.py --client-secrets client_secret.json \
        --output oauth_token.json
"""

from __future__ import annotations

import argparse
import sys

# Minimal scopes for Job #3 (see README.md "Google Cloud / OAuth setup"):
# - calendar.readonly: read the IFS ATL OPERATIONAL SCHEDULE workday gate
# - drive.readonly:    read/download the pre-approved reference images
# - drive.file:        create the generated video file in Drive
# - documents:         read the blackboard Doc and insert the dated entry
SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/documents",
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--client-secrets",
        required=True,
        help="Path to the Desktop-app OAuth client secrets JSON downloaded "
        "from Google Cloud Console. Keep this file out of the repo.",
    )
    parser.add_argument(
        "--output",
        default="oauth_token.json",
        help="Where to write the authorized-user token JSON "
        "(default: oauth_token.json). Keep this file out of the repo.",
    )
    args = parser.parse_args()

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print(
            "Missing dependency. Install with: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 2

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secrets, SCOPES)
    # access_type=offline + prompt=consent guarantees a refresh token is
    # issued, which the unattended GitHub Actions job needs.
    creds = flow.run_local_server(
        port=0, access_type="offline", prompt="consent"
    )

    if not getattr(creds, "refresh_token", None):
        print(
            "ERROR: Google did not return a refresh token. Revoke the app's "
            "access at myaccount.google.com/permissions and run this again.",
            file=sys.stderr,
        )
        return 1

    with open(args.output, "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())

    print(f"Wrote authorized-user token JSON to {args.output}")
    print("Next steps (do these yourself, never via chat):")
    print(
        "  1. Paste the file contents into GitHub secret "
        "GOOGLE_OAUTH_CREDENTIALS_JSON."
    )
    print(f"  2. Delete {args.output} and {args.client_secrets} from this machine.")
    print(
        "  Note: if the OAuth consent screen is left in 'Testing' status, "
        "Google expires refresh tokens after 7 days. Publish the consent "
        "screen (or move it to production) for unattended runs."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
