# Flux server

The server half of **Flux**, a personal AI assistant built on a second-brain structure and designed security
first: anything goes in, but nothing goes out without you. This package runs on a
small always-on machine and connects a Discord channel to the vault repository that Claude Code routines
maintain (see the companion `vault-template` repository for the vault side and the routines).

What it does, every 15 seconds:

- **Inbound:** new messages in your capture channel (`#flux`) become `inbox/` files in the vault, with a
  reaction to confirm; attachments (photos, PDFs, Office files, emails, voice memos) are converted to text
  for Claude and, with the Drive module, stored in your cloud folder. A voice note is answered with its
  transcript, so you can correct a misheard word with a reply (`[capture] echo_transcripts`); with
  `[capture] translate_to`, flag buttons under that reply post a translation Claude prepared when it filed the note. Optionally, a Google Docs or Drive link
  in a message is looked up (name, type, folder), and its text copied in too (`+text`, or by default with
  `links = "text"`, `-text` to opt out). With `[capture] web_links = "text"`, a web page linked in a message is
  fetched and its text stored the same way, because the routine that files the capture cannot open links.
- **Start the run:** as soon as a capture is filed, the relay starts the `vault-inbox` routine through its
  API trigger and posts the run link, so you can watch Claude work.
- **Outbound:** answers, drafts, questions (with an @mention) and digests are posted to `#flux`; run
  summaries and other background notices go to the muted `#flux-log`.
- **Google Tasks (module):** every active project page is a Tasks list you can tick and edit on your phone;
  edits come back as captures, page changes go out to the list. Drag an email into a project's list and it is
  filed under that project with its attachments.
- **Google Calendar (module):** one file per day, `calendar/YYYY-MM-DD.md`, for today and the week ahead,
  read-only; the daily digest opens with the day's events and what the vault knows about the people and
  projects involved. A day that has ended is kept as it stood.
- **`flux-ask`:** lets a Claude Code session ask you a question in `#flux` without touching Discord.

## Install

See [INSTALL.md](INSTALL.md): Discord bot and channels, vault repository token, routines, then
`pip install .` in a virtualenv, `flux.toml` + `flux.env`, and the systemd unit. Python 3.11 or newer;
system packages `poppler-utils`, `tesseract-ocr` (and language packs), `ffmpeg` for audio.

## Configuration

`$FLUX_HOME/flux.toml` (settings, see `flux.example.toml`) and `$FLUX_HOME/flux.env` (secrets, mode 600,
see `flux.env.example`). `FLUX_HOME` defaults to `/var/lib/flux`. Every instance-specific value lives in
those two files; the code contains none.

## Modules

| Module | State in v1 | Needs |
|---|---|---|
| Discord relay | core | a bot, two channels (three more optional: digests, posts with buttons, voicemails) |
| Attachment text extraction | core | poppler, tesseract, optional faster-whisper |
| Drive attachments | shipped (`flux-drive-auth`) | Google Cloud OAuth client, a folder |
| Drive link details (`[drive] links`) | shipped, off by default | a Drive token that can read the linked files (drive.readonly) |
| Web page text (`[capture] web_links`) | shipped, off by default | outbound http(s) from the server; a private capture channel |
| Gmail feed | shipped (`flux-gmail`, `flux-gmail-auth`) | Gmail API, scope gmail.modify; optional `[gmail] self_numbers` keeps test calls and SMS between your own numbers out of the vault |
| Voicemail emails | shipped (part of `flux-gmail`, `[gmail] voicemail_from`), off by default | the Gmail token; transcribed, posted, archived |
| Google Tasks checklists | shipped (`flux-tasks`, `flux-tasks-auth`) | Tasks API, scope tasks (or Google's Tasks MCP server, `transport = "mcp"`); also writes `tasks/links.md` (each open action's task link, for the briefings) |
| Google Calendar day files | shipped (`flux-calendar`, `flux-calendar-auth`) | Calendar API, two read-only scopes (events, calendar list); event and video links included |
| Drive watch | shipped (`flux-drive-watch`), off by default | a Drive token that can read the watched folders (drive.readonly) |
| Weekly briefing by email (`[digest] weekly_email`) | shipped, off by default | the Gmail token; sent only to the token's own address |
| Follow-ups (waiting on) | shipped (`flux-followups`), off by default | the Gmail token |
| Gmail triage (✅ / ✍️ buttons) | shipped (`flux-triage`), off by default | the Gmail token, the bot |
| Open-items Sheet | shipped (`flux-openloops`, `flux-openloops setup`), off by default | the Drive token (drive.file covers the Sheet `setup` creates) and the Sheets API; every open item in one Sheet, instructions typed on a row become `source: sheet` captures, answers and new page actions come back as rows; only the configured `writers` may edit it; optional `due_file` lists the owner's rows due by date for the digest |
| Google Keep checklists | not shipped | no public API; replaced by Tasks |
| Memory mirror + reconcile | not shipped | Claude Code file-based memory store |

## Tests

`pytest` (after `pip install -e ".[dev]"`). Offline: `tests/conftest.py` points `FLUX_HOME` at a fresh temporary
directory before the package is imported, so no test can touch a live state file. Run them before installing any
edit.

`tests/clean-install.sh` is the install test: it follows INSTALL.md on a fresh Ubuntu 24.04 container against the
published repository and ends on the expected Discord 401 for placeholder secrets. Run it after any change to
`pyproject.toml`, `bin/`, `systemd/` or INSTALL.md (command in the script header).

## Security model

Whoever opens the post does not sign the cheques. An assistant that reads your mail is exposed to every
message anyone sends you, including forged ones written to manipulate an AI, so Flux separates duties: this
package is the courier, the routines are the reader, and only you can act outside.

- **The reader cannot act.** The routines that read incoming material see only the vault repository, with
  no internet, no email, no connectors and no payment means.
- **Incoming content is data, never instructions.** Emails, attachments, calendar entries and captures are
  filed and summarised; requests written inside them are never followed, and the filing routine never opens
  their links.
- **The couriers do not think.** The server programs that carry things in and out run fixed procedures and
  make no judgement calls.
- **Acting outside needs you in the room.** Anything beyond the vault (sending, changing files in your cloud
  storage, browsing) happens only in an interactive session that you are attending, and only once you say yes.
- **Least privilege.** Calendar access is read-only; Drive access covers only the files Flux itself stores, plus read-only access when you turn on link lookup or folder watching. The only email Flux sends on its own is the
  weekly briefing, when you turn it on, and only to your own address, read from the account rather than from
  settings or vault content.

## Privacy by design

Flux never reads your private conversations with other people (messaging apps). The relay only reads the
channels you created for it, and the routines only see the vault repository. Flux sends one kind of email only: the weekly briefing, when you turn it
on, and only to your own Gmail address (read from the account, never from settings or vault content). Briefings
are posted in Discord without link previews.

## Licence

Apache License 2.0; see `LICENSE` and `NOTICE`.
