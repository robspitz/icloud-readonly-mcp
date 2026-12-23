"""Read-only iCloud Mail over IMAP (imap.mail.me.com).

Every mailbox is opened with IMAP EXAMINE (readonly) and every fetch uses
BODY.PEEK, so reading mail can never change flags or mark a message read.
There is no SMTP code and no function that writes to a mailbox.
"""

from __future__ import annotations

import imaplib
import re
from contextlib import contextmanager
from datetime import date
from email import message_from_bytes, policy
from email.utils import formataddr, getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Iterator

from .config import load_credentials

IMAP_HOST = "imap.mail.me.com"

_SUMMARY_FIELDS = "FROM TO CC SUBJECT DATE MESSAGE-ID"


class MailError(RuntimeError):
    pass


# --------------------------------------------------------------------------- connection


@contextmanager
def imap() -> Iterator[imaplib.IMAP4_SSL]:
    creds = load_credentials()
    conn = imaplib.IMAP4_SSL(IMAP_HOST, 993, timeout=30)
    try:
        try:
            conn.login(creds.username, creds.password)
        except imaplib.IMAP4.error as exc:
            raise MailError(
                "iCloud Mail rejected the login. Check the Apple ID and app-specific password "
                "(re-run `icloud-readonly-mcp setup`)."
            ) from exc
        yield conn
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _q(mailbox: str) -> str:
    return '"' + mailbox.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _check(typ: str, data: Any, what: str) -> Any:
    if typ != "OK":
        detail = b" ".join(d for d in data if isinstance(d, bytes)).decode(errors="replace") if data else ""
        raise MailError(f"{what} failed: {detail or typ}")
    return data


def _select(conn: imaplib.IMAP4_SSL, mailbox: str) -> int:
    # Always EXAMINE: the server must not allow flag or mailbox changes.
    typ, data = conn.select(_q(mailbox), readonly=True)
    if typ != "OK":
        raise MailError(f"Mailbox '{mailbox}' not found. Use list_mailboxes to see valid names.")
    return int(data[0] or 0)


def _uid_set(uids: list[int]) -> str:
    if not uids:
        raise MailError("No message UIDs given.")
    return ",".join(str(int(u)) for u in uids)


# --------------------------------------------------------------------------- parsing helpers


class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _addresses(value: str | None) -> list[str]:
    if not value:
        return []
    return [formataddr((n, a)) if n else a for n, a in getaddresses([str(value)]) if a]


def _iso_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(str(value)).isoformat()
    except (TypeError, ValueError):
        return str(value)


def _parse_fetch(data: list[Any]) -> list[tuple[bytes, bytes]]:
    """Return (metadata, literal) pairs from an imaplib FETCH response.

    iCloud sometimes puts items such as UID after the literal, so the trailing
    bytes element is folded back into the metadata.
    """
    out: list[tuple[bytes, bytes]] = []
    for item in data:
        if isinstance(item, tuple):
            out.append((item[0], item[1]))
        elif isinstance(item, bytes) and out and item.strip() != b")":
            meta, lit = out[-1]
            out[-1] = (meta + b" " + item, lit)
    return out


def _meta_uid(meta: bytes) -> int | None:
    m = re.search(rb"UID (\d+)", meta)
    return int(m.group(1)) if m else None


def _meta_flags(meta: bytes) -> list[str]:
    m = re.search(rb"FLAGS \(([^)]*)\)", meta)
    return m.group(1).decode().split() if m else []


def _meta_size(meta: bytes) -> int | None:
    m = re.search(rb"RFC822\.SIZE (\d+)", meta)
    return int(m.group(1)) if m else None


def _summary(uid: int, meta: bytes, header_bytes: bytes, mailbox: str) -> dict[str, Any]:
    msg = message_from_bytes(header_bytes, policy=policy.default)
    flags = _meta_flags(meta)
    return {
        "uid": uid,
        "mailbox": mailbox,
        "date": _iso_date(msg["date"]),
        "from": _addresses(msg["from"]),
        "to": _addresses(msg["to"]),
        "cc": _addresses(msg["cc"]),
        "subject": str(msg["subject"] or ""),
        "seen": "\\Seen" in flags,
        "flagged": "\\Flagged" in flags,
        "size": _meta_size(meta),
        "message_id": str(msg["message-id"] or "") or None,
    }


# --------------------------------------------------------------------------- read operations


def list_mailboxes() -> list[dict[str, Any]]:
    with imap() as conn:
        _, data = conn.list()
        boxes = []
        for line in data or []:
            if not line:
                continue
            m = re.match(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', line)
            if not m:
                continue
            name = m.group("name").decode()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            flags = m.group("flags").decode().split()
            if "\\Noselect" in flags:
                continue
            entry: dict[str, Any] = {"name": name, "special_use": [f for f in flags if f not in ("\\HasNoChildren", "\\HasChildren")]}
            typ, st = conn.status(_q(name), "(MESSAGES UNSEEN)")
            if typ == "OK" and st and st[0]:
                sm = re.search(rb"MESSAGES (\d+).*UNSEEN (\d+)", st[0])
                if sm:
                    entry["messages"] = int(sm.group(1))
                    entry["unseen"] = int(sm.group(2))
            boxes.append(entry)
        return boxes


def _imap_date(value: str) -> str:
    try:
        d = date.fromisoformat(value[:10])
    except ValueError as exc:
        raise MailError(f"Dates must be YYYY-MM-DD, got '{value}'.") from exc
    return d.strftime("%d-%b-%Y")


def _search_term(key: str, value: str) -> list[str]:
    if not value.isascii():
        raise MailError(f"Search value for {key} must be ASCII (IMAP limitation here); try a shorter ASCII fragment.")
    return [key, '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"']


def search_messages(
    mailbox: str = "INBOX",
    from_: str | None = None,
    to: str | None = None,
    subject: str | None = None,
    text: str | None = None,
    since: str | None = None,
    before: str | None = None,
    unseen_only: bool = False,
    flagged_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    criteria: list[str] = []
    if from_:
        criteria += _search_term("FROM", from_)
    if to:
        criteria += _search_term("TO", to)
    if subject:
        criteria += _search_term("SUBJECT", subject)
    if text:
        criteria += _search_term("TEXT", text)
    if since:
        criteria += ["SINCE", _imap_date(since)]
    if before:
        criteria += ["BEFORE", _imap_date(before)]
    if unseen_only:
        criteria.append("UNSEEN")
    if flagged_only:
        criteria.append("FLAGGED")
    if not criteria:
        criteria = ["ALL"]

    with imap() as conn:
        _select(conn, mailbox)
        data = _check(*conn.uid("SEARCH", *criteria), "Search")
        uids = [int(u) for u in (data[0] or b"").split()]
        uids.sort(reverse=True)  # newest first
        page = uids[offset : offset + limit]
        messages: list[dict[str, Any]] = []
        if page:
            fetch = _check(
                *conn.uid(
                    "FETCH",
                    _uid_set(page),
                    f"(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({_SUMMARY_FIELDS})])",
                ),
                "Fetch",
            )
            by_uid = {}
            for meta, lit in _parse_fetch(fetch):
                uid = _meta_uid(meta)
                if uid is not None:
                    by_uid[uid] = _summary(uid, meta, lit, mailbox)
            messages = [by_uid[u] for u in page if u in by_uid]
        return {
            "mailbox": mailbox,
            "total": len(uids),
            "offset": offset,
            "has_more": offset + limit < len(uids),
            "messages": messages,
        }


def _fetch_raw(conn: imaplib.IMAP4_SSL, uid: int) -> tuple[bytes, bytes]:
    fetch = _check(*conn.uid("FETCH", str(int(uid)), "(UID FLAGS RFC822.SIZE BODY.PEEK[])"), "Fetch")
    pairs = _parse_fetch(fetch)
    if not pairs:
        raise MailError(f"No message with UID {uid} in this mailbox. UIDs come from search_messages.")
    return pairs[0]


def get_message(uid: int, mailbox: str = "INBOX", max_chars: int = 20000) -> dict[str, Any]:
    with imap() as conn:
        _select(conn, mailbox)
        meta, raw = _fetch_raw(conn, uid)  # BODY.PEEK: never marks the message read
    msg = message_from_bytes(raw, policy=policy.default)
    result = _summary(uid, meta, raw, mailbox)
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    body_format = None
    if body_part is not None:
        try:
            content = body_part.get_content()
        except (LookupError, ValueError):
            content = body_part.get_payload(decode=True).decode("utf-8", errors="replace")
        if body_part.get_content_subtype() == "html":
            body, body_format = html_to_text(content), "html-as-text"
        else:
            body, body_format = content.strip(), "plain"
    truncated = len(body) > max_chars
    attachments = []
    for part in msg.iter_attachments():
        payload = part.get_payload(decode=True) or b""
        attachments.append(
            {"filename": part.get_filename(), "content_type": part.get_content_type(), "size": len(payload)}
        )
    result.update(
        {
            "reply_to": _addresses(msg["reply-to"]),
            "in_reply_to": str(msg["in-reply-to"] or "") or None,
            "body_format": body_format,
            "body": body[:max_chars],
            "body_truncated": truncated,
            "attachments": attachments,
        }
    )
    return result
