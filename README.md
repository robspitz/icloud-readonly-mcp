# icloud-readonly-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI assistant read your
**iCloud Mail**, **iCloud Calendar** and **iCloud Contacts** - and nothing else.
It cannot send, draft, move, flag, create, update or delete anything, and reading
a message never marks it as read.

This is a hardened, read-only fork of
[mcdscot/icloud-mcp](https://github.com/mcdscot/icloud-mcp) by Billy McDiarmid,
used under the MIT licence. All credit for the original server goes to him. This
fork exists because I wanted the read access without handing an AI assistant the
keys to write to my mailbox, calendar or address book. Contacts support was
added in this fork - the original server did not have it - and was written
read-only from the start: it contains no code that can change a contact.

## What was changed

- The seven write tools from the original - create draft, send message, move
  messages, set flags, create event, update event, delete event - were removed
  in code, along with the functions underneath them. There is no setting or
  environment variable that turns writing back on.
- The SMTP code is gone, so sending mail is impossible, not just switched off.
- Mailboxes are always opened read-only (IMAP EXAMINE) and messages are fetched
  with `BODY.PEEK`, so reading mail never changes its flags or marks it read.
- The remote HTTP server requires an API key, and failed attempts are rate
  limited: 10 failures per IP address in 5 minutes, then HTTP 429.
- Subscribed calendar feed URLs, which often contain private tokens, are never
  returned to callers - only the publisher's host name.
- Contacts are searched, never exported: a query is required, results are
  capped at 25, and only name, email addresses, phone numbers, organisation
  and job title are returned. Notes, postal addresses, photos and everything
  else on the card are dropped before anything reaches the caller. Contact
  data is never logged or cached.

## Tools

| Tool | What it does |
| --- | --- |
| `icloud_list_mailboxes` | List mailboxes with total and unread counts |
| `icloud_search_messages` | Search one mailbox, newest first, with paging |
| `icloud_get_message` | Read one message: headers, body as text, attachment list |
| `icloud_list_calendars` | List your calendars and any subscribed feeds |
| `icloud_list_events` | List events in a time range, recurring events expanded |
| `icloud_search_contacts` | Search contacts by name, email, phone, organisation or title (max 25) |

Notes:

- Mail messages are addressed by mailbox and UID, from `icloud_search_messages`.
- Calendar events are addressed by `event_id`, from `icloud_list_events`.
- iCloud rejects CalDAV UID queries, so own events use their CalDAV URL as the ID.
- Subscribed calendars (webcal feeds such as sports fixtures) are included and
  downloaded by the server, cached for 15 minutes.
- Legacy CalDAV Reminders lists are hidden. Current Reminders are not available
  over CalDAV.
- All-day events report `end` as the last day, inclusive.
- Contact search matches substrings, case-insensitively; phone numbers match
  on digits, so spacing and punctuation do not matter. There is deliberately
  no tool that lists the whole address book.

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- An Apple app-specific password, created at
  [account.apple.com](https://account.apple.com) under Sign-In and Security.
  The server never sees your Apple ID password and needs no two-factor handling.

## Run locally

```bash
git clone https://github.com/robspitz/icloud-readonly-mcp.git
cd icloud-readonly-mcp
uv run icloud-readonly-mcp setup    # prompts for Apple ID and app-specific password
uv run icloud-readonly-mcp check    # verifies Mail, Calendar and Contacts sign-in
```

`setup` stores the credentials in your system keychain (macOS Keychain, Windows
Credential Manager or the Linux Secret Service). The password is never echoed or
written to a file.

Then add it to your MCP client as a stdio server. For example, with Claude Code:

```bash
claude mcp add --scope user icloud-readonly -- uv run --directory /path/to/icloud-readonly-mcp icloud-readonly-mcp
```

## Host it remotely

Remote MCP clients need an HTTPS endpoint. `icloud-readonly-mcp serve-http`
serves stateless Streamable HTTP on `$PORT` (default 8080), at both `/` and
`/mcp`, and refuses any request without the API key in `$MCP_API_KEY`.
`GET /healthz` is open for health checks.

Clients authenticate with either header:

```text
Authorization: Bearer <key>
X-API-Key: <key>
```

### Deploy to Fly.io

```bash
cp fly.example.toml fly.toml    # set your app name, region and ICLOUD_TIMEZONE
fly apps create <your-app-name>
python3 -c "import secrets; print('icmcp_' + secrets.token_urlsafe(32))"   # your API key: keep it safe
fly secrets set ICLOUD_USERNAME=<apple-id> ICLOUD_APP_PASSWORD=<app-specific-password> MCP_API_KEY=<your-api-key>
fly deploy
```

Your endpoint is `https://<your-app-name>.fly.dev`.

Never commit your real `fly.toml` - it is git-ignored, and it should only hold
your app name and non-secret settings. Every secret belongs in your host's
secret store, set through environment variables, never in the repository. Other
hosts work the same way: run the `Dockerfile` and set the same variables.

## Configuration

| Variable | Purpose |
| --- | --- |
| `ICLOUD_USERNAME` | Apple ID email. Overrides the keychain |
| `ICLOUD_APP_PASSWORD` | App-specific password. Overrides the keychain |
| `ICLOUD_TIMEZONE` | IANA zone for times given without an offset. Defaults to the machine's zone |
| `MCP_API_KEY` | Required by `serve-http`. At least 32 characters |
| `PORT` | Port for `serve-http`. Default `8080` |

## Security

Read-only does not mean risk-free. This server can still read your mail,
calendar and contacts, so treat it accordingly.

- **Other people's data.** Contacts are mostly information about other
  people, who never agreed to an AI assistant reading it. The search-only,
  capped, minimal-fields design limits casual exposure, but think before
  pointing this at an address book full of clients or colleagues, and before
  repeating a contact's details anywhere else.
- **Prompt injection.** Emails and calendar invites are written by other people.
  An assistant reading them can be tricked by instructions hidden in a message.
  Read-only limits the damage it can do with your mailbox, but it can still be
  talked into repeating private information somewhere else. Stay alert to what
  your assistant does with what it reads.
- **The API key is the only lock** on a hosted server. Generate a long random
  key, give it only to your MCP client's credential store, never paste it into
  a chat, and rotate it if it leaks. Failed attempts are rate limited, but that
  is a speed bump, not a substitute for a strong key.
- **Use an app-specific password**, never your Apple ID password. The same
  app-specific password covers Mail, Calendar and Contacts - no extra setup.
  You can revoke it at any time at
  [account.apple.com](https://account.apple.com) without affecting anything
  else.
- **Credentials only go to Apple.** Authenticated Contacts requests are sent
  only to `contacts.icloud.com` and its per-account partitions over HTTPS,
  and redirects are checked before they are followed, so the password cannot
  be forwarded to another host.
- **Single user.** One deployment serves one iCloud account. There is no
  per-user isolation, so do not share a deployment.
- **Keep secrets out of git.** Credentials belong in your keychain locally, or
  your host's secret store remotely. If a secret ever lands in a commit, rotate
  it - deleting the commit is not enough.

## Development

```bash
uv run pytest
```

## Licence

MIT. The original copyright notice is kept in [LICENSE](LICENSE).
