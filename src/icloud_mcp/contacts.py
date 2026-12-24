"""Read-only iCloud Contacts over CardDAV.

This module deliberately contains only read operations: CardDAV discovery
(PROPFIND), an addressbook-query (REPORT) and, as a fallback for servers that
reject that query, fetching individual vCard resources (GET). There are no
functions here that can change an address book, and no code path that sends
anything other than those read requests.

Privacy notes:
- Authenticated requests are only ever sent to Apple iCloud Contacts hosts
  (``contacts.icloud.com`` or a ``pNN-contacts.icloud.com`` partition), over
  HTTPS. Redirects are followed manually and re-validated, so credentials
  can never be forwarded to another host.
- Contact data is never logged or cached. A search fetches the address
  book, filters it in memory and returns at most 25 matches; there is no
  bulk-export operation.
- Error messages contain a status code or an exception type only - never a
  URL (paths contain account identifiers), a credential or contact content.
"""

from __future__ import annotations

import base64
import quopri
import re
import ssl
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urljoin, urlsplit

import truststore
from lxml import etree

from .config import Credentials, load_credentials

CARDDAV_URL = "https://contacts.icloud.com/.well-known/carddav"
MAX_RESULTS = 25
_TIMEOUT_SECONDS = 30
_MAX_RESPONSE_BYTES = 25 * 1024 * 1024
_MAX_FALLBACK_RESOURCES = 5000
_MAX_REDIRECTS = 5

# Only Apple's Contacts hosts may ever receive the app-specific password:
# the discovery host and its per-account partitions (p01-contacts, ...).
_ALLOWED_HOST = re.compile(r"^(?:contacts|p\d+-contacts)\.icloud\.com$")

_NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:carddav"}
_SAFE_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)

_PRINCIPAL_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
)
_HOME_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav">'
    "<d:prop><c:addressbook-home-set/></d:prop></d:propfind>"
)
_COLLECTIONS_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:displayname/><d:resourcetype/></d:prop></d:propfind>'
)
_QUERY_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<c:addressbook-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:carddav">'
    "<d:prop><d:getetag/><c:address-data/></d:prop></c:addressbook-query>"
)
_LIST_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:getcontenttype/></d:prop></d:propfind>'
)


class ContactsError(RuntimeError):
    pass


# --------------------------------------------------------------------------- transport


def _validate_url(url: str) -> str:
    """Return ``url`` if it is an HTTPS iCloud Contacts URL, else raise."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme.lower() != "https"
        or not _ALLOWED_HOST.match(host)
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ContactsError("Refusing to send iCloud credentials to a non-iCloud Contacts address.")
    return url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Surface redirects as HTTPError so we can validate each hop ourselves."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN202
        return None


def _open(request: urllib.request.Request) -> Any:
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # system trust store; certificates still verified
    opener = urllib.request.build_opener(_NoRedirectHandler(), urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=_TIMEOUT_SECONDS)


def _request(method: str, url: str, body: str | None, creds: Credentials, *, depth: str | None = None) -> bytes:
    """One authenticated read request, following only validated iCloud redirects."""
    token = base64.b64encode(f"{creds.username}:{creds.password}".encode()).decode()
    current = _validate_url(url)
    for _ in range(_MAX_REDIRECTS + 1):
        headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/xml, text/xml, text/vcard",
            "User-Agent": "icloud-readonly-mcp (+https://github.com/robspitz/icloud-readonly-mcp)",
        }
        if body is not None:
            headers["Content-Type"] = "application/xml; charset=utf-8"
        if depth is not None:
            headers["Depth"] = depth
        request = urllib.request.Request(
            current,
            data=body.encode() if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with _open(request) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if exc.code in (301, 302, 307, 308) and location:
                # Re-validate before the credentials go anywhere near it.
                current = _validate_url(urljoin(current, location))
                continue
            if exc.code in (401, 403):
                raise ContactsError(
                    "iCloud rejected the credentials. Check the Apple ID and that the password is an "
                    "app-specific password (re-run the setup command)."
                ) from exc
            raise ContactsError(f"iCloud Contacts request failed (HTTP {exc.code}).") from exc
        except (urllib.error.URLError, ssl.SSLError, TimeoutError, OSError) as exc:
            raise ContactsError(f"Could not reach iCloud Contacts ({type(exc).__name__}).") from exc
        if len(data) > _MAX_RESPONSE_BYTES:
            raise ContactsError("iCloud Contacts response was unexpectedly large.")
        return data
    raise ContactsError("iCloud Contacts redirected too many times.")


# --------------------------------------------------------------------------- discovery


def _parse_xml(data: bytes) -> Any:
    try:
        return etree.fromstring(data, parser=_SAFE_XML_PARSER)
    except etree.XMLSyntaxError as exc:
        raise ContactsError("iCloud Contacts returned an unreadable response.") from exc


def _href_under(root: Any, prop_path: str, base_url: str) -> str | None:
    for prop in root.iterfind(f".//{prop_path}", _NS):
        href = prop.findtext("d:href", namespaces=_NS)
        if href and href.strip():
            return _validate_url(urljoin(base_url, href.strip()))
    return None


def parse_addressbooks(data: bytes, base_url: str) -> list[str]:
    """Address book collection URLs from a depth-1 PROPFIND of the home set."""
    books: list[str] = []
    for resp in _parse_xml(data).findall("d:response", _NS):
        href = (resp.findtext("d:href", namespaces=_NS) or "").strip()
        if not href:
            continue
        types: set[str] = set()
        for rtype in resp.iterfind(".//d:resourcetype", _NS):
            types.update(etree.QName(child).localname for child in rtype)
        if "addressbook" in types:
            books.append(_validate_url(urljoin(base_url, href)))
    return books


def _addressbook_urls(creds: Credentials) -> list[str]:
    principal_xml = _request("PROPFIND", CARDDAV_URL, _PRINCIPAL_BODY, creds, depth="0")
    principal = _href_under(_parse_xml(principal_xml), "d:current-user-principal", CARDDAV_URL)
    if not principal:
        raise ContactsError("Could not find the iCloud Contacts account.")
    home_xml = _request("PROPFIND", principal, _HOME_BODY, creds, depth="0")
    home = _href_under(_parse_xml(home_xml), "c:addressbook-home-set", principal)
    if not home:
        raise ContactsError("Could not find the iCloud address book.")
    books = parse_addressbooks(_request("PROPFIND", home, _COLLECTIONS_BODY, creds, depth="1"), home)
    # Some accounts expose the home set itself as the only address book.
    return books or [home]


def check() -> int:
    """Verify sign-in and discovery; returns the number of address books.

    Reads no contact data, so it is safe for the CLI ``check`` command.
    """
    return len(_addressbook_urls(load_credentials()))


# --------------------------------------------------------------------------- vCard parsing


def _unescape(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _decode_value(value: str, params: dict[str, str]) -> str:
    if params.get("ENCODING", "").upper() == "QUOTED-PRINTABLE":
        raw = quopri.decodestring(value.encode())
        return raw.decode(params.get("CHARSET", "utf-8"), errors="replace")
    return value


def _split_unescaped(value: str, sep: str = ";") -> list[str]:
    parts, current, escaped = [], [], False
    for char in value:
        if escaped:
            current.append("\\" + char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == sep:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    parts.append("".join(current))
    return parts


def parse_vcards(text: str) -> list[dict[str, Any]]:
    """Parse vCard text into the few fields this server returns.

    Everything else in the card (notes, addresses, photos, birthdays, ...)
    is dropped here and never reaches a caller.
    """
    # Unfold continuation lines (a leading space or tab continues the last line).
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw.strip():
            lines.append(raw)

    contacts: list[dict[str, Any]] = []
    card: dict[str, Any] | None = None
    structured_name: list[str] = []
    nickname = ""
    for line in lines:
        if ":" not in line:
            continue
        left, value = line.split(":", 1)
        segments = left.split(";")
        name = segments[0].rsplit(".", 1)[-1].upper()  # strip group prefix, e.g. item1.EMAIL
        params = {}
        for segment in segments[1:]:
            if "=" in segment:
                key, _, param_value = segment.partition("=")
                params[key.upper()] = param_value.strip('"')
        value = _decode_value(value, params)

        if name == "BEGIN" and value.strip().upper() == "VCARD":
            card = {"name": "", "emails": [], "phones": [], "org": None, "title": None}
            structured_name, nickname = [], ""
        elif name == "END" and value.strip().upper() == "VCARD":
            if card is not None:
                if not card["name"] and structured_name:
                    # N is family;given;additional;prefix;suffix
                    parts = [structured_name[i] for i in (3, 1, 2, 0, 4) if i < len(structured_name)]
                    card["name"] = " ".join(p for p in parts if p).strip()
                card["name"] = card["name"] or nickname
                if card["name"] or card["emails"] or card["phones"]:
                    contacts.append(card)
            card = None
        elif card is None:
            continue
        elif name == "FN":
            card["name"] = _unescape(value)
        elif name == "N":
            structured_name = [_unescape(p) for p in _split_unescaped(value)]
        elif name == "NICKNAME":
            nickname = _unescape(value)
        elif name == "EMAIL":
            email = _unescape(value)
            if email and email not in card["emails"]:
                card["emails"].append(email)
        elif name == "TEL":
            phone = _unescape(value)
            if phone.lower().startswith("tel:"):
                phone = phone[4:]
            if phone and phone not in card["phones"]:
                card["phones"].append(phone)
        elif name == "ORG":
            org = _unescape(_split_unescaped(value)[0])
            card["org"] = org or card["org"]
        elif name == "TITLE":
            card["title"] = _unescape(value) or card["title"]
    return contacts


# --------------------------------------------------------------------------- search


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _matches(contact: dict[str, Any], needle: str) -> bool:
    haystacks = [contact["name"], contact.get("org") or "", contact.get("title") or ""]
    haystacks += contact["emails"] + contact["phones"]
    if any(needle in h.casefold() for h in haystacks):
        return True
    needle_digits = _digits(needle)
    return len(needle_digits) >= 3 and any(needle_digits in _digits(p) for p in contact["phones"])


def filter_contacts(contacts: list[dict[str, Any]], query: str, limit: int = 10) -> dict[str, Any]:
    """Substring search over name, email, phone, organisation and title.

    The result is always capped at MAX_RESULTS, however large ``limit`` is,
    and a query is required - this cannot be used to export the address book.
    """
    needle = query.strip().casefold()
    if len(needle) < 2:
        raise ContactsError("Give at least two characters to search contacts by.")
    capped = max(1, min(int(limit), MAX_RESULTS))
    seen: set[tuple[Any, ...]] = set()
    matches: list[dict[str, Any]] = []
    for contact in contacts:
        key = (contact["name"].casefold(), tuple(contact["emails"]), tuple(contact["phones"]))
        if key in seen or not _matches(contact, needle):
            continue
        seen.add(key)
        matches.append(contact)
    matches.sort(key=lambda c: (c["name"].casefold(), c["emails"][0].casefold() if c["emails"] else ""))
    return {"count": len(matches), "truncated": len(matches) > capped, "contacts": matches[:capped]}


def _fetch_book(book_url: str, creds: Credentials) -> list[dict[str, Any]]:
    try:
        data = _request("REPORT", book_url, _QUERY_BODY, creds, depth="1")
    except ContactsError as exc:
        if not any(code in str(exc) for code in ("HTTP 400", "HTTP 405", "HTTP 501")):
            raise
        return _fetch_book_by_listing(book_url, creds)
    contacts: list[dict[str, Any]] = []
    for address_data in _parse_xml(data).iterfind(".//c:address-data", _NS):
        if address_data.text:
            contacts.extend(parse_vcards(address_data.text))
    return contacts


def _fetch_book_by_listing(book_url: str, creds: Credentials) -> list[dict[str, Any]]:
    """Fallback: list the collection and fetch each vCard resource."""
    listing = _parse_xml(_request("PROPFIND", book_url, _LIST_BODY, creds, depth="1"))
    contacts: list[dict[str, Any]] = []
    fetched = 0
    for resp in listing.findall("d:response", _NS):
        href = (resp.findtext("d:href", namespaces=_NS) or "").strip()
        content_type = (resp.findtext(".//d:getcontenttype", namespaces=_NS) or "").lower()
        if not href or href.rstrip("/") == urlsplit(book_url).path.rstrip("/"):
            continue
        if "vcard" not in content_type and not href.lower().endswith(".vcf"):
            continue
        if fetched >= _MAX_FALLBACK_RESOURCES:
            raise ContactsError("Address book is too large to search this way.")
        fetched += 1
        raw = _request("GET", _validate_url(urljoin(book_url, href)), None, creds)
        contacts.extend(parse_vcards(raw.decode("utf-8", errors="replace")))
    return contacts


def search_contacts(query: str, limit: int = 10) -> dict[str, Any]:
    """Search iCloud Contacts by name, email, phone, organisation or title.

    Returns at most MAX_RESULTS contacts with name, emails, phones, org and
    title. The address book is filtered in memory and never cached or logged.
    """
    if len(query.strip()) < 2:
        raise ContactsError("Give at least two characters to search contacts by.")
    creds = load_credentials()
    contacts: list[dict[str, Any]] = []
    for book_url in _addressbook_urls(creds):
        contacts.extend(_fetch_book(book_url, creds))
    return filter_contacts(contacts, query, limit)
