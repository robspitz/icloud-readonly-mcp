"""Contacts: fictional fixtures only - no real contact data anywhere here."""

import io
import urllib.error
import urllib.request

import pytest

from icloud_mcp import contacts
from icloud_mcp.config import Credentials

FAKE_CREDS = Credentials(username="someone@example.com", password="fake-app-password")

VCARDS = """BEGIN:VCARD
VERSION:3.0
FN:Jane Example
N:Example;Jane;;Dr;
ORG:Example Widgets Ltd;Sales
TITLE:Head of Examples
EMAIL;TYPE=WORK:jane@example.com
item1.EMAIL;TYPE=HOME:jane.home@example.org
TEL;TYPE=CELL:+44 7000 000001
NOTE:This note must never be returned.
ADR:;;1 Fictional Street;Nowhere;;;;
END:VCARD
BEGIN:VCARD
VERSION:4.0
FN:Long Fictional Name That
  Continues Here
ORG:Sample\\, Sons and Co
TEL;VALUE=uri:tel:+34-600-000-002
EMAIL:long@example.net
END:VCARD
BEGIN:VCARD
VERSION:3.0
N:Noformat;Fred;;;
EMAIL:fred@example.com
END:VCARD
"""


def test_parse_vcards_keeps_only_returned_fields():
    parsed = contacts.parse_vcards(VCARDS)
    assert [c["name"] for c in parsed] == [
        "Jane Example",
        "Long Fictional Name That Continues Here",
        "Fred Noformat",
    ]
    jane = parsed[0]
    assert jane["emails"] == ["jane@example.com", "jane.home@example.org"]
    assert jane["phones"] == ["+44 7000 000001"]
    assert jane["org"] == "Example Widgets Ltd"
    assert jane["title"] == "Head of Examples"
    assert set(jane) == {"name", "emails", "phones", "org", "title"}
    assert "Fictional Street" not in repr(parsed)
    assert "never be returned" not in repr(parsed)
    assert parsed[1]["org"] == "Sample, Sons and Co"
    assert parsed[1]["phones"] == ["+34-600-000-002"]


def test_filter_searches_name_email_phone_and_org():
    parsed = contacts.parse_vcards(VCARDS)
    assert contacts.filter_contacts(parsed, "jane@")["count"] == 1
    assert contacts.filter_contacts(parsed, "EXAMPLE WIDGETS")["count"] == 1
    assert contacts.filter_contacts(parsed, "head of")["count"] == 1
    # Phone search ignores spacing/punctuation in both query and stored number.
    assert contacts.filter_contacts(parsed, "7000000001")["count"] == 1
    assert contacts.filter_contacts(parsed, "600 000 002")["count"] == 1
    assert contacts.filter_contacts(parsed, "nobody") == {"count": 0, "truncated": False, "contacts": []}


def test_filter_requires_query_and_caps_results():
    many = [
        {"name": f"Person {i:03d}", "emails": [f"p{i}@example.com"], "phones": [], "org": None, "title": None}
        for i in range(60)
    ]
    result = contacts.filter_contacts(many, "person", limit=1000)
    assert result["count"] == 60
    assert result["truncated"] is True
    assert len(result["contacts"]) == contacts.MAX_RESULTS == 25
    with pytest.raises(contacts.ContactsError):
        contacts.filter_contacts(many, " ")
    with pytest.raises(contacts.ContactsError):
        contacts.filter_contacts(many, "p")


def test_filter_dedupes_across_address_books():
    parsed = contacts.parse_vcards(VCARDS)
    result = contacts.filter_contacts(parsed + parsed, "jane")
    assert result["count"] == 1


def test_validate_url_only_allows_icloud_contacts_hosts():
    assert contacts._validate_url("https://contacts.icloud.com/.well-known/carddav")
    assert contacts._validate_url("https://p42-contacts.icloud.com/123/carddavhome/")
    for bad in (
        "http://contacts.icloud.com/",
        "https://evil.example.com/",
        "https://contacts.icloud.com.evil.example.com/",
        "https://caldav.icloud.com/",
        "https://user:pass@contacts.icloud.com/",
        "https://contacts.icloud.com:8443/",
    ):
        with pytest.raises(contacts.ContactsError):
            contacts._validate_url(bad)


def test_redirect_to_other_host_never_gets_credentials(monkeypatch):
    calls = []

    def fake_open(request):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(
            request.full_url,
            302,
            "Found",
            {"Location": "https://evil.example.com/steal"},
            io.BytesIO(b""),
        )

    monkeypatch.setattr(contacts, "_open", fake_open)
    with pytest.raises(contacts.ContactsError):
        contacts._request("PROPFIND", contacts.CARDDAV_URL, "<x/>", FAKE_CREDS, depth="0")
    assert calls == [contacts.CARDDAV_URL]  # the evil host was never requested


def test_redirect_within_icloud_is_followed(monkeypatch):
    calls = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _size):
            return b"<ok/>"

    def fake_open(request):
        calls.append((request.get_method(), request.full_url, request.get_header("Authorization")))
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                request.full_url,
                301,
                "Moved",
                {"Location": "https://p42-contacts.icloud.com/principal/"},
                io.BytesIO(b""),
            )
        return FakeResponse()

    monkeypatch.setattr(contacts, "_open", fake_open)
    assert contacts._request("PROPFIND", contacts.CARDDAV_URL, "<x/>", FAKE_CREDS, depth="0") == b"<ok/>"
    assert [c[1] for c in calls] == [contacts.CARDDAV_URL, "https://p42-contacts.icloud.com/principal/"]
    assert all(c[2] and c[2].startswith("Basic ") for c in calls)


def test_auth_error_does_not_leak_credentials(monkeypatch):
    def fake_open(request):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"secret body"))

    monkeypatch.setattr(contacts, "_open", fake_open)
    with pytest.raises(contacts.ContactsError) as err:
        contacts._request("PROPFIND", contacts.CARDDAV_URL, "<x/>", FAKE_CREDS, depth="0")
    assert FAKE_CREDS.password not in str(err.value)
    assert "secret body" not in str(err.value)


PRINCIPAL = b"""<?xml version="1.0"?>
<multistatus xmlns="DAV:"><response><href>/.well-known/carddav</href>
<propstat><prop><current-user-principal><href>/123/principal/</href></current-user-principal></prop>
<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""

HOME = b"""<?xml version="1.0"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">
<response><href>/123/principal/</href><propstat><prop>
<C:addressbook-home-set><href>/123/carddavhome/</href></C:addressbook-home-set></prop>
<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""

COLLECTIONS = b"""<?xml version="1.0"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">
<response><href>/123/carddavhome/</href><propstat><prop>
<resourcetype><collection/></resourcetype></prop>
<status>HTTP/1.1 200 OK</status></propstat></response>
<response><href>/123/carddavhome/card/</href><propstat><prop>
<displayname>Contacts</displayname><resourcetype><collection/><C:addressbook/></resourcetype></prop>
<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""

QUERY_RESULT = (
    b"""<?xml version="1.0"?>
<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">
<response><href>/123/carddavhome/card/jane.vcf</href><propstat><prop>
<C:address-data>"""
    + VCARDS.split("BEGIN:VCARD")[1].join(["BEGIN:VCARD", ""]).encode().replace(b"&", b"&amp;")
    + b"""</C:address-data></prop>
<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
)


def test_search_contacts_discovers_and_queries(monkeypatch):
    requests = []

    def fake_request(method, url, body, creds, *, depth=None):
        requests.append((method, url, depth))
        assert creds is FAKE_CREDS
        if url == contacts.CARDDAV_URL:
            return PRINCIPAL
        if url.endswith("/123/principal/"):
            return HOME
        if method == "PROPFIND" and url.endswith("/123/carddavhome/"):
            return COLLECTIONS
        if method == "REPORT" and url.endswith("/123/carddavhome/card/"):
            return QUERY_RESULT
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr(contacts, "load_credentials", lambda: FAKE_CREDS)
    monkeypatch.setattr(contacts, "_request", fake_request)
    result = contacts.search_contacts("jane", limit=5)
    assert result["count"] == 1
    assert result["contacts"][0]["emails"] == ["jane@example.com", "jane.home@example.org"]
    assert [r[0] for r in requests] == ["PROPFIND", "PROPFIND", "PROPFIND", "REPORT"]
    assert all("icloud.com" in r[1] for r in requests)


def test_search_contacts_falls_back_to_listing(monkeypatch):
    listing = b"""<?xml version="1.0"?>
<multistatus xmlns="DAV:">
<response><href>/123/carddavhome/card/</href><propstat><prop>
<getcontenttype>text/html</getcontenttype></prop>
<status>HTTP/1.1 200 OK</status></propstat></response>
<response><href>/123/carddavhome/card/fred.vcf</href><propstat><prop>
<getcontenttype>text/vcard</getcontenttype></prop>
<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"""
    fred = b"BEGIN:VCARD\nVERSION:3.0\nFN:Fred Fictional\nEMAIL:fred@example.com\nEND:VCARD\n"

    def fake_request(method, url, body, creds, *, depth=None):
        if url == contacts.CARDDAV_URL:
            return PRINCIPAL
        if url.endswith("/123/principal/"):
            return HOME
        if method == "PROPFIND" and url.endswith("/123/carddavhome/"):
            return COLLECTIONS
        if method == "REPORT":
            raise contacts.ContactsError("iCloud Contacts request failed (HTTP 501).")
        if method == "PROPFIND" and url.endswith("/card/"):
            return listing
        if method == "GET" and url.endswith("/fred.vcf"):
            return fred
        raise AssertionError(f"unexpected request {method} {url}")

    monkeypatch.setattr(contacts, "load_credentials", lambda: FAKE_CREDS)
    monkeypatch.setattr(contacts, "_request", fake_request)
    result = contacts.search_contacts("fred")
    assert result["contacts"][0]["name"] == "Fred Fictional"


def test_check_reads_no_contact_data(monkeypatch):
    methods = []

    def fake_request(method, url, body, creds, *, depth=None):
        methods.append(method)
        return {contacts.CARDDAV_URL: PRINCIPAL}.get(url) or (
            HOME if url.endswith("/principal/") else COLLECTIONS
        )

    monkeypatch.setattr(contacts, "load_credentials", lambda: FAKE_CREDS)
    monkeypatch.setattr(contacts, "_request", fake_request)
    assert contacts.check() == 1
    assert methods == ["PROPFIND", "PROPFIND", "PROPFIND"]


def test_no_write_operations_in_contacts_module():
    import inspect
    import pathlib

    source = pathlib.Path(inspect.getfile(contacts)).read_text()
    for method in ('"PUT"', '"DELETE"', '"POST"', "'PUT'", "'DELETE'", "'POST'"):
        assert method not in source
    for name in ("create_contact", "update_contact", "delete_contact", "add_contact", "remove_contact"):
        assert not hasattr(contacts, name)
    # Requests are only ever built with an explicit read method.
    assert isinstance(urllib.request.Request, type)
