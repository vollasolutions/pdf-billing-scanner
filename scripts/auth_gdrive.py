#!/usr/bin/env python3
"""
One-time Google Drive OAuth authentication.

Run this ONCE after setting up credentials.json from Google Cloud Console.
It opens a browser window for you to log in and authorise the app, then
writes token.json which the pipeline uses for all subsequent uploads.

Usage:
    uv run python scripts/auth_gdrive.py
"""

import sys
import tomllib
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
SCOPES = ["https://www.googleapis.com/auth/drive.file"]


def main() -> None:
    config_path = PROJECT_ROOT / "config.toml"
    if not config_path.exists():
        print(f"ERROR: config.toml not found at {config_path}", file=sys.stderr)
        sys.exit(1)

    with open(config_path, "rb") as f:
        cfg = tomllib.load(f)

    credentials_file = cfg["google_drive"]["credentials_file"]
    token_file = cfg["google_drive"]["token_file"]

    if not Path(credentials_file).exists():
        print(
            f"ERROR: credentials.json not found at {credentials_file}\n"
            "\nTo get credentials.json:\n"
            "  1. Go to https://console.cloud.google.com/\n"
            "  2. Create a project → Enable 'Google Drive API'\n"
            "  3. Credentials → Create OAuth 2.0 Client ID → Desktop app\n"
            "  4. Download JSON → save as credentials.json in the project root\n"
            "\nSee SETUP.md for detailed steps.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Import here so missing deps give a clear error before we check files
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print(
            "ERROR: google-auth-oauthlib not installed.\n"
            "Run: uv sync",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Opening browser for Google Drive authorisation...")
    print("(If the browser doesn't open automatically, check the terminal for a URL)\n")

    flow = InstalledAppFlow.from_client_secrets_file(credentials_file, SCOPES)
    # port=0 lets the OS pick a free port for the local redirect server
    creds = flow.run_local_server(port=0)

    with open(token_file, "w") as f:
        f.write(creds.to_json())

    print(f"\nAuthorisation successful!")
    print(f"Token saved to: {token_file}")
    print("\nYou can now start the pipeline:")
    print("  uv run pdf-scanner")
    print("  # or load the launchd agent (see SETUP.md)")


if __name__ == "__main__":
    main()
