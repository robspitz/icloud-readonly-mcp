"""Read-only iCloud Mail + Calendar + Contacts MCP server.

    icloud-readonly-mcp          run the MCP server over stdio
    icloud-readonly-mcp setup    store Apple ID + app-specific password in the macOS Keychain
    icloud-readonly-mcp check    verify the stored credentials against IMAP, CalDAV and CardDAV
    icloud-readonly-mcp serve-http   run over Streamable HTTP on $PORT, requiring $MCP_API_KEY
"""

from __future__ import annotations

import getpass
import sys


def _check() -> int:
    from . import calendar, contacts, mail

    ok = True
    try:
        boxes = mail.list_mailboxes()
        print(f"Mail: OK ({len(boxes)} mailboxes)")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"Mail: FAILED - {exc}")
    try:
        cals = calendar.list_calendars()
        print(f"Calendar: OK ({len(cals)} calendars)")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"Calendar: FAILED - {exc}")
    try:
        books = contacts.check()
        print(f"Contacts: OK ({books} address book{'s' if books != 1 else ''})")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"Contacts: FAILED - {exc}")
    return 0 if ok else 1


def _setup() -> int:
    from .config import store_credentials

    print("Create an app-specific password at https://account.apple.com > Sign-In and Security.")
    username = input("Apple ID email: ").strip()
    password = getpass.getpass("App-specific password (input hidden): ").strip()
    if not username or not password:
        print("Both values are required.")
        return 1
    store_credentials(username, password)
    print("Saved to the system keychain (service 'icloud-readonly-mcp'). Checking…")
    return _check()


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "setup":
        sys.exit(_setup())
    if cmd == "check":
        sys.exit(_check())
    if cmd == "serve-http":
        from .http import run

        run()
        return
    if cmd in ("serve", "stdio"):
        from .server import server

        server.run("stdio")
        return
    print(__doc__)
    sys.exit(2)
