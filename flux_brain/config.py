"""Flux configuration: `flux.toml` (settings, committed nowhere but the server) + `flux.env` (secrets, mode 600).

Every instance-specific literal that used to sit in the scripts is resolved here into `CFG`. Since 2026-09-24 nothing
is read at import time: `CFG` is a proxy to the current `Config`, built from `$FLUX_HOME` (default `/var/lib/flux`) on
first access, and `load(home)` replaces it, so a test can point the whole package at a temporary home without
re-importing anything, and no module binds a setting into a constant that a later `load()` could not reach.
"""
import os
import pathlib
import sys
import tomllib

DEFAULT_HOME = "/var/lib/flux"


def _read_env(path):
    """KEY=value lines, `#` comments, optional quotes. Missing file = no secrets (the caller decides if that is fatal)."""
    out = {}
    p = pathlib.Path(path)
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in ("'", '"') and v.count(v[0]) >= 2:      # quoted: up to the closing quote, comment after it ignored
            v = v[1:v.index(v[0], 1)]
        else:                                                # bare: a trailing `# comment` is dropped
            v = v.split("#", 1)[0].strip()
        out[k.strip()] = v
    return out


class Config:
    """One parsed home. Modules read `CFG.<name>` when they need a value, never at import."""

    def __init__(self, home=None):
        self.home = pathlib.Path(home or os.environ.get("FLUX_HOME") or DEFAULT_HOME)
        toml_path = self.home / "flux.toml"
        if toml_path.exists():
            t = tomllib.loads(toml_path.read_text())
        else:
            # Defaults keep the tests and a first `flux-relay` tick working, but on a host they mean a wrong FLUX_HOME:
            # say so once per process instead of quietly talking to the placeholder repository (2026-09-24).
            t = {}
            print(f"flux: {toml_path} not found, running with defaults (is FLUX_HOME right?)", file=sys.stderr, flush=True)
        env = _read_env(self.home / "flux.env")
        g = lambda sect, key, default=None: t.get(sect, {}).get(key, default)  # noqa: E731
        # owner
        self.owner_name = g("owner", "name", "Owner")
        self.owner_discord_id = str(g("owner", "discord_user_id", ""))
        self.git_email = g("owner", "git_email", "flux@localhost")  # committer email on host-side writes
        # vault
        self.vault_repo = g("vault", "repo", "owner/vault")
        self.vault_branch = g("vault", "branch", "main")
        # discord
        self.channel_names = tuple(g("discord", "channel_names", None) or [g("discord", "channel", "flux")])
        self.log_channel_name = g("discord", "log_channel", "flux-log")
        # Optional channels by what the owner does with a post (2026-10-05): digests he reads when he chooses, posts
        # that wait for a tap, voicemail notices. Empty (the default) = that kind stays in the conversation channel,
        # and so does every post while a named channel does not exist or the bot role cannot see it.
        self.digest_channel_name = str(g("discord", "digest_channel", "") or "").strip()
        self.actions_channel_name = str(g("discord", "actions_channel", "") or "").strip()
        self.voice_channel_name = str(g("discord", "voice_channel", "") or "").strip()
        self.button_grace = int(g("discord", "button_grace_s", 600))   # a tap acts after this long unless taken back
        self.discord_token = env.get("DISCORD_BOT_TOKEN", "")
        self.discord_guild = env.get("DISCORD_GUILD_ID", "")
        # routine
        self.fire_url = g("routine", "fire_url", "")
        self.fire_token = env.get("ROUTINE_FIRE_TOKEN", "")
        self.fire_min_interval = int(g("routine", "min_interval_s", 180))
        self.marker_fresh = int(g("routine", "marker_fresh_s", 1200))
        # memory reconcile notes: a start made only of them waits this long after the latest one, at most
        # reconcile_max_s after the first (defaults = relay/watch.py RECONCILE_COALESCE / RECONCILE_MAX)
        self.reconcile_coalesce = int(g("routine", "reconcile_coalesce_s", 300))
        self.reconcile_max = int(g("routine", "reconcile_max_s", 900))
        # run guard (2026-09-29): no start this long after a run ends or after a late routine commit; the git author
        # name of the routines' commits, which the relay audits against the run marker
        self.post_run_quiet = int(g("routine", "post_run_quiet_s", 120))
        self.routine_author = g("routine", "author", "Claude")
        # the relay writes the run marker itself before it starts a run (2026-10-05); off by default: the vault's
        # CLAUDE.md and the vault-inbox prompt must know about it first (vault-template of the same date)
        self.relay_marker = bool(g("routine", "relay_marker", False))
        # capture
        self.phone_settle = int(g("capture", "settle_s", 60))
        self.max_attachment_mb = int(g("capture", "max_attachment_mb", 20))
        self.audio_minutes = int(g("capture", "audio_minutes", 30))
        # transcription quality against speed: a larger model ("medium", "large-v3-turbo") and a wider beam mishear
        # fewer words but take two to four times longer per note on CPU and more RAM (lib/extract.py transcribe)
        self.whisper_model = str(g("capture", "whisper_model", "small"))
        self.whisper_beam = int(g("capture", "whisper_beam", 1))
        # names and terms the owner uses (people, projects, places), given to the model as context so it spells
        # them right instead of guessing; a short comma-separated line, it stays in flux.toml and never in the vault
        self.whisper_prompt = str(g("capture", "whisper_prompt", "")).strip()
        # a transcribed voice note is answered with its transcript in the conversation channel, so the owner sees
        # a misheard name or figure and corrects it with a reply, which the routine applies to what it filed
        # (relay/inbound.py echo_transcripts)
        self.echo_transcripts = bool(g("capture", "echo_transcripts", True))
        # flag buttons under a transcript echo: the languages the owner can ask a translation into (codes from
        # relay/inbound.py TRANSLATE_LANGS, e.g. ["en", "fr"]); empty = no buttons
        self.translate_to = [str(c).lower() for c in (g("capture", "translate_to", []) or [])]
        # Web links in a message (2026-10-07): "off" (default) leaves them as plain URLs; "text" fetches each linked
        # page when the message is filed and stores its text in raw/attachments/, because the routine that files the
        # capture has no network access. `-text` in a message keeps the links as plain URLs. See lib/web.py for what
        # the relay refuses to request.
        self.web_links = str(g("capture", "web_links", "off")).lower()
        # paths
        self.state_dir = self.home / "state"
        self.log_dir = self.home / "logs"
        self.lock_dir = pathlib.Path(g("paths", "lock_dir", "/run/lock"))
        self.whisper_dir = str(self.home / "whisper")
        # derived values the modules used to compute at import
        self.max_attachment_bytes = self.max_attachment_mb * 1024 * 1024
        self.max_audio_seconds = self.audio_minutes * 60
        # modules
        self.mod_drive = bool(g("modules", "drive", False))
        self.mod_memory = bool(g("modules", "memory", False))
        self.mod_gmail = bool(g("modules", "gmail", False))
        self.mod_tasks = bool(g("modules", "tasks", False))
        self.mod_calendar = bool(g("modules", "calendar", False))
        self.mod_drive_watch = bool(g("modules", "drive_watch", False))
        self.mod_followups = bool(g("modules", "followups", False))
        self.mod_triage = bool(g("modules", "triage", False))
        self.mod_openloops = bool(g("modules", "openloops", False))   # open-items Google Sheet (flux_brain.openloops)
        self.drive_id = g("drive", "drive_id", "")
        self.drive_folder_id = g("drive", "folder_id", "")
        self.drive_token_file = str(self.home / g("drive", "token_file", "drive-token.json"))
        # Drive links in a message (2026-09-28): "off" (default) leaves them as plain URLs; "details" looks each one up
        # and adds name, type, folder and last edit to the capture, and its text when the message says `+text`;
        # "text" (2026-09-28) copies the text by default and `-text` in a message asks for the details only.
        # Needs a token that can read the linked files (drive.readonly or drive), not the drive.file of flux-drive-auth.
        self.drive_links = str(g("drive", "links", "off")).lower()
        # Drive watch module (2026-09-28): new files in these folders (sub-folders included) become captures. Each entry
        # is a folder id or {id, project}; the project slug goes into the capture so the run opens that page first.
        self.drive_watch_folders = [f if isinstance(f, dict) else {"id": str(f)} for f in g("drive_watch", "folders", [])]
        self.drive_watch_settle = int(g("drive_watch", "settle_s", 600))
        self.drive_watch_owned_only = bool(g("drive_watch", "owned_only", True))
        self.drive_watch_text = bool(g("drive_watch", "text", True))
        self.drive_watch_max_per_run = int(g("drive_watch", "max_per_run", 10))
        self.drive_watch_starred = bool(g("drive_watch", "starred", False))       # also watch the folders starred in Drive
        self.drive_watch_suggest = bool(g("drive_watch", "suggest", False))       # weekly "watch this folder?" posts
        self.drive_watch_suggest_every = int(g("drive_watch", "suggest_every_days", 7))
        self.drive_watch_suggest_min = int(g("drive_watch", "suggest_min_files", 3))
        self.drive_watch_suggest_max = int(g("drive_watch", "suggest_max", 3))
        self.drive_watch_never = [str(x) for x in g("drive_watch", "never", [])]    # folder ids never suggested nor filed (and below)
        # Follow-up module (2026-09-28): sent emails still waiting for an answer -> <dir>/waiting.md (flux_brain.followups)
        self.followups_days = int(g("followups", "days", 4))
        self.followups_lookback = int(g("followups", "lookback_days", 30))
        self.followups_dismiss_label = g("followups", "dismiss_label", "!🌀 Flux/No reply needed")
        self.followups_ignore = [str(i).lower() for i in g("followups", "ignore", [])]
        self.followups_max_items = int(g("followups", "max_items", 30))
        self.followups_skip_forwards = bool(g("followups", "skip_forwards", True))
        # Open-items Sheet module (2026-11-12): one row per open item, an Instruction column the owner types into
        # (flux_brain.openloops). `writers` has no default on purpose: an empty list refuses to run (fail closed).
        self.openloops_sheet_id = str(g("openloops", "sheet_id", ""))
        self.openloops_tab = str(g("openloops", "tab", "Inbox"))
        self.openloops_title = str(g("openloops", "title", "Flux open items"))
        self.openloops_writers = [str(w).lower() for w in g("openloops", "writers", [])]
        self.openloops_row_owner = str(g("openloops", "row_owner", ""))      # Owner cell of rows the module adds
        # 2026-11-19: vault file listing the owner's open rows whose Next check is past or within `due_days`, read by the
        # daily digest (rows held in memory files have no page action, so the digest never saw their dates). "" = off.
        self.openloops_due_file = str(g("openloops", "due_file", ""))
        self.openloops_due_days = int(g("openloops", "due_days", 14))
        self.openloops_projects = {str(k): str(v) for k, v in (g("openloops", "projects", {}) or {}).items()}  # page -> project
        # default: the Drive token (drive.file is enough for a Sheet that `flux-openloops setup` created)
        self.openloops_token_file = str(self.home / g("openloops", "token_file", g("drive", "token_file", "drive-token.json")))
        # Triage module (2026-09-28): new emails that probably matter -> a post with ✅ / ✍️ buttons (flux_brain.triage)
        self.triage_keywords = [str(k) for k in g("triage", "keywords", [])]
        self.triage_correspondents_days = int(g("triage", "correspondents_days", 180))
        self.triage_hours_utc = tuple(g("triage", "hours_utc", [6, 21]))
        self.triage_max_posts = int(g("triage", "max_posts", 8))
        self.triage_ttl_days = int(g("triage", "ttl_days", 3))
        self.followups_dir = g("followups", "dir", "followups").strip("/")
        self.gmail_label = g("gmail", "label", "📁 Flux")
        self.gmail_filed_label = g("gmail", "filed_label", "📁 Flux/Filed")
        self.gmail_token_file = str(self.home / g("gmail", "token_file", "gmail-token.json"))
        # false: an email and its attachments stay in Gmail only (the capture links the message); the text is still
        # extracted into the vault. Default true keeps the original behaviour (copies in Drive when the Drive module is on).
        self.gmail_originals_to_drive = bool(g("gmail", "originals_to_drive", True))
        # A filed conversation stays followed: a message that arrives in it later is filed without a new label or tap
        # (flux_brain.gmail, the follow pass). `follow_days` is how far back an incoming message is looked for.
        self.gmail_follow_threads = bool(g("gmail", "follow_threads", True))
        self.gmail_follow_days = int(g("gmail", "follow_days", 3))
        # Voicemail senders (flux_brain.gmail, the voicemail pass): addresses whose inbox emails are a phone operator's
        # "new voicemail" notice with the recording attached. Each is filed by itself, its transcript is posted in the
        # conversation channel through notify/, and the email leaves the inbox. Empty = the pass is off.
        self.gmail_voicemail_from = [str(a).strip().lower() for a in g("gmail", "voicemail_from", []) if str(a).strip()]
        self.gmail_voicemail_archive = bool(g("gmail", "voicemail_archive", True))
        # The owner's own phone numbers (2026-11-19): a voip.ms SMS notice or a Google Voice missed-call notice
        # between two of them is a self-test, marked Filed in Gmail but never filed into the vault (flux_brain.gmail,
        # drop_self_tests). Empty = off.
        self.gmail_self_numbers = [str(n).strip() for n in g("gmail", "self_numbers", []) if str(n).strip()]
        # Optional: a Google token that may read the owner's contacts (scope contacts.readonly or contacts). With it, a
        # phone number in a voicemail email that belongs to a contact is shown with that contact's name.
        vct = g("gmail", "voicemail_contacts_token_file", "")
        self.gmail_voicemail_contacts_token_file = str(self.home / vct) if vct else ""
        self.tasks_token_file = str(self.home / g("tasks", "token_file", "tasks-token.json"))
        self.tasks_prefix = g("tasks", "prefix", "📁 ")
        # "rest" (Tasks API) or "mcp" (Google's MCP server, lib.tasksmcp, 2026-12-27)
        self.tasks_transport = g("tasks", "transport", "rest")
        if self.tasks_transport not in ("rest", "mcp"):
            raise SystemExit(f'flux.toml: [tasks] transport must be "rest" or "mcp", not {self.tasks_transport!r}')
        self.tasks_tick = int(g("tasks", "tick_s", 60))
        self.tasks_settle = int(g("tasks", "settle_s", 45))
        # Calendar module (2026-09-25): which calendars ("all", "selected" or a list of ids), the window, the time zone
        # (empty = the primary calendar's), whether attendees + descriptions are written, the vault folder.
        self.calendar_token_file = str(self.home / g("calendar", "token_file", "calendar-token.json"))
        self.calendar_calendars = g("calendar", "calendars", "selected")
        self.calendar_exclude = list(g("calendar", "exclude", []))
        self.calendar_lookahead = int(g("calendar", "lookahead_days", 7))
        self.calendar_timezone = g("calendar", "timezone", "")
        self.calendar_details = bool(g("calendar", "details", False))
        self.calendar_max_desc = int(g("calendar", "max_description", 1000))
        self.calendar_dir = g("calendar", "dir", "calendar").strip("/")
        # Meeting prep (2026-09-28): with details on, the last email exchanged with each attendee of the events of the
        # first `mail_context_days` days (today + tomorrow by default); needs the Gmail token ([gmail] token_file).
        self.calendar_mail_context = bool(g("calendar", "mail_context", False))
        self.calendar_mail_context_days = int(g("calendar", "mail_context_days", 2))
        # Weekly email (2026-10-20): a new briefings/weekly/ file is also mailed to the owner's own Gmail address
        # (lib/selfmail.py; recipient from the Gmail profile, never from config). Needs the Gmail token. Off by default.
        self.digest_weekly_email = bool(g("digest", "weekly_email", False))
        # secrets
        self.github_token = env.get("GITHUB_TOKEN", "")
        self.ops_webhook = env.get("OPS_WEBHOOK_URL", "")

    def require(self, *names):
        """Fail early with a readable message when a needed secret is missing (called by the entry points, not at import)."""
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise SystemExit(f"flux: missing in {self.home}/flux.env or flux.toml: {', '.join(missing)}")

    def state_file(self, name):
        """Path of a state file under $FLUX_HOME/state (each program has one)."""
        return str(self.state_dir / name)


_current = None


def load(home=None):
    """Build the configuration from `home` (default $FLUX_HOME) and make it the one `CFG` reads. Tests call it with a
    temporary directory; the entry points never need to, the first `CFG` access loads it."""
    global _current
    _current = Config(home)
    return _current


def current():
    return _current if _current is not None else load()


class _Proxy:
    """`CFG`: attribute reads and writes go to the current Config, so `CFG.vault_repo` is always the loaded value and a
    test's `monkeypatch.setattr(CFG, "mod_drive", True)` lands on it too."""
    __slots__ = ()

    def __getattr__(self, name):
        return getattr(current(), name)

    def __setattr__(self, name, value):
        setattr(current(), name, value)

    def __repr__(self):
        return f"<CFG {current().home}>"


CFG = _Proxy()
