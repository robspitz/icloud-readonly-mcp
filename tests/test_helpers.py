from datetime import date, datetime, timedelta

import pytest

from icloud_mcp import calendar as cal
from icloud_mcp import mail


def test_parse_when_naive_gets_local_zone(monkeypatch):
    monkeypatch.setenv("ICLOUD_TIMEZONE", "America/New_York")
    dt = cal.parse_when("2026-07-01T09:30")
    assert isinstance(dt, datetime)
    assert dt.utcoffset() == timedelta(hours=-4)  # EDT


def test_parse_when_all_day_returns_date():
    assert cal.parse_when("2026-12-25", all_day=True) == date(2026, 12, 25)


def test_parse_when_rejects_garbage():
    with pytest.raises(cal.CalendarError):
        cal.parse_when("next tuesday")


def test_html_to_text_drops_style_and_keeps_blocks():
    html = "<html><head><style>p{}</style></head><body><p>Hello</p><p>World&nbsp;!</p></body></html>"
    assert mail.html_to_text(html) == "Hello\nWorld !"


def test_parse_fetch_folds_trailing_uid():
    data = [(b"1 (FLAGS (\\Seen) BODY[HEADER.FIELDS (SUBJECT)] {12}", b"Subject: x\r\n"), b" UID 42)"]
    pairs = mail._parse_fetch(data)
    assert mail._meta_uid(pairs[0][0]) == 42
    assert mail._meta_flags(pairs[0][0]) == ["\\Seen"]


def test_search_term_quotes():
    assert mail._search_term("SUBJECT", 'say "hi"') == ["SUBJECT", '"say \\"hi\\""']
