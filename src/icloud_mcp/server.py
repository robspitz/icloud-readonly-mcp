"""MCP server exposing read-only iCloud Mail, Calendar and Contacts.

Only six read tools exist. The write tools from the upstream project were
removed in code, along with the underlying write functions, so there is no
setting that can turn writing back on.
"""

from __future__ import annotations

import functools
from typing import Annotated, Any, Callable, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import calendar as cal
from . import contacts
from . import mail
from .config import CredentialsMissing

server = MCPServer(
    name="icloud-readonly",
    instructions=(
        "Access to the user's iCloud Mail, iCloud Calendar and iCloud Contacts. "
        "Times are ISO 8601; times without an offset are the user's local time. "
        "Mail messages are addressed by (mailbox, uid) from icloud_search_messages; "
        "calendar events by event_id from icloud_list_events; "
        "contacts are found with icloud_search_contacts (name, email, phone or organisation). "
        "This server is READ-ONLY: no tool can send, move, flag, draft, create, update or delete anything, and reading a message never marks it read."
    ),
)

F = TypeVar("F", bound=Callable[..., Any])

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


def _errors(fn: F) -> F:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (cal.CalendarError, contacts.ContactsError, mail.MailError, CredentialsMissing) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


Mailbox = Annotated[str, Field(description="Mailbox name, e.g. 'INBOX', 'Archive', 'Sent Messages'. See icloud_list_mailboxes.")]


# =========================================================================== mail


@server.tool(name="icloud_list_mailboxes", annotations=READ)
@_errors
def icloud_list_mailboxes() -> list[dict[str, Any]]:
    """List iCloud Mail mailboxes with total and unread message counts."""
    return mail.list_mailboxes()


@server.tool(name="icloud_search_messages", annotations=READ)
@_errors
def icloud_search_messages(
    mailbox: Mailbox = "INBOX",
    from_address: Annotated[str | None, Field(description="Substring of the From header.")] = None,
    to_address: Annotated[str | None, Field(description="Substring of the To header.")] = None,
    subject: Annotated[str | None, Field(description="Substring of the subject.")] = None,
    text: Annotated[str | None, Field(description="Substring anywhere in headers or body.")] = None,
    since: Annotated[str | None, Field(description="On or after this date, YYYY-MM-DD.")] = None,
    before: Annotated[str | None, Field(description="Before this date, YYYY-MM-DD.")] = None,
    unseen_only: bool = False,
    flagged_only: bool = False,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
    offset: Annotated[int, Field(ge=0)] = 0,
) -> dict[str, Any]:
    """Search one mailbox and return message summaries (newest first) with uid, sender, subject, date and flags.

    With no filters it lists the most recent messages. Use offset/has_more to page.
    """
    return mail.search_messages(
        mailbox, from_address, to_address, subject, text, since, before, unseen_only, flagged_only, limit, offset
    )


@server.tool(name="icloud_get_message", annotations=READ)
@_errors
def icloud_get_message(
    uid: Annotated[int, Field(description="Message UID from icloud_search_messages.")],
    mailbox: Mailbox = "INBOX",
    max_chars: Annotated[int, Field(ge=500, le=200000, description="Truncate the body to this many characters.")] = 20000,
) -> dict[str, Any]:
    """Read one message: headers, body as text (HTML converted), and the attachment list.

    Reading never marks the message as read.
    """
    return mail.get_message(uid, mailbox, max_chars)


@server.tool(name="icloud_list_calendars", annotations=READ)
@_errors
def icloud_list_calendars() -> list[dict[str, Any]]:
    """List the user's iCloud calendars: their own and shared ones (kind 'calendar'), plus calendars they
    subscribe to such as sports fixtures or app feeds (kind 'subscribed'). All are read-only here."""
    return cal.list_calendars()


@server.tool(name="icloud_list_events", annotations=READ)
@_errors
def icloud_list_events(
    start: Annotated[str, Field(description="Range start, ISO 8601, e.g. '2026-12-01' or '2026-12-01T09:00'.")],
    end: Annotated[str, Field(description="Range end (exclusive), ISO 8601. Max one year after start.")],
    calendar: Annotated[str | None, Field(description="Calendar name or calendar_id. Omit for all calendars.")] = None,
    query: Annotated[str | None, Field(description="Only events whose summary, location or description contain this text.")] = None,
    limit: Annotated[int, Field(ge=1, le=500)] = 100,
    include_subscribed: Annotated[bool, Field(description="Include subscribed (read-only) calendars when no calendar is given.")] = True,
) -> dict[str, Any]:
    """List events in a time range across calendars, recurring events expanded into occurrences, sorted by start.

    Includes subscribed calendars. Every event is read-only. All-day events report `end` as the last day inclusive.
    If a subscribed feed cannot be fetched, its error is listed under `warnings` and the rest still return.
    """
    return cal.list_events(start, end, calendar, query, limit, include_subscribed)


@server.tool(name="icloud_search_contacts", annotations=READ)
@_errors
def icloud_search_contacts(
    query: Annotated[str, Field(min_length=2, description="Substring of a name, email address, phone number, organisation or job title.")],
    limit: Annotated[int, Field(ge=1, le=25)] = 10,
) -> dict[str, Any]:
    """Search iCloud Contacts and return matching contacts: name, emails, phones, organisation and title.

    Read-only and capped at 25 results; there is no way to list or export the whole address book.
    Notes, addresses and other card fields are never returned.
    """
    return contacts.search_contacts(query, limit)
