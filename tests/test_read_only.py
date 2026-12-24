"""The read-only guarantee is structural: write code does not exist here."""

import asyncio
import inspect

from icloud_mcp import calendar as cal
from icloud_mcp import contacts
from icloud_mcp import mail
from icloud_mcp.server import server

WRITE_FUNCTIONS = [
    "create_draft",
    "send_message",
    "move_messages",
    "set_flags",
    "create_event",
    "update_event",
    "delete_event",
    "create_contact",
    "update_contact",
    "delete_contact",
]


def test_only_six_read_tools_registered():
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == [
        "icloud_get_message",
        "icloud_list_calendars",
        "icloud_list_events",
        "icloud_list_mailboxes",
        "icloud_search_contacts",
        "icloud_search_messages",
    ]
    assert all(t.annotations.read_only_hint for t in tools)


def test_no_write_functions_in_mail_calendar_or_contacts():
    for name in WRITE_FUNCTIONS:
        assert not hasattr(mail, name), name
        assert not hasattr(cal, name), name
        assert not hasattr(contacts, name), name


def test_get_message_cannot_mark_read():
    assert "mark_read" not in inspect.signature(mail.get_message).parameters
