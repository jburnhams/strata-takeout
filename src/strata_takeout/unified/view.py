"""Cross-platform views: `unified.messages_all` (chat), `unified.emails_all` (mail) and `unified.my_writing` (what the owner wrote, at the end).

`unified.messages_all`: one row per chat line, post or comment of every platform that is loaded, so a question across WhatsApp, Facebook, Instagram and Google
chat is a single query. A plain view over the platforms' own tables: nothing is copied, the platform tables stay the full-fidelity source, dropping the view loses nothing.

Columns: platform, source (the platform's own source value), account, conversation_id (text), conversation_name, sender, at, text, kind, has_attachment,
source_id (the row id in the platform's `messages` table, as text, to join back).

Postgres only (`security_invoker`: the reader's rights apply, so the per-app schema owners need no grants). The parts are the platforms whose schema exists when the view is built; a
platform loaded later needs `strata-takeout-unified build` again (the view is replaced, nothing else changes). Changing a platform column the view reads needs the view dropped first."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

COLUMNS = (
    "platform, source, account, conversation_id, conversation_name, sender, at, text, kind, has_attachment, source_id"
)

WHATSAPP = """
SELECT 'whatsapp'::text AS platform, m.source, m.account, m.chat_jid::text AS conversation_id,
       coalesce(c.subject, cc.display_name, cc.wa_name, m.chat_jid)::text AS conversation_name,
       (CASE WHEN m.from_me THEN 'me' ELSE coalesce(ct.display_name, ct.wa_name, m.sender_jid, m.chat_jid) END)::text AS sender,
       m.at, coalesce(m.text, m.caption) AS text, m.kind::text AS kind,
       (m.media_mime IS NOT NULL OR m.media_name IS NOT NULL OR m.media_path IS NOT NULL OR m.media_file IS NOT NULL) AS has_attachment,
       m.id::text AS source_id
FROM whatsapp.messages m
LEFT JOIN whatsapp.chats c ON c.account = m.account AND c.source = m.source AND c.jid = m.chat_jid
LEFT JOIN whatsapp.contacts cc ON cc.account = m.account AND cc.source = m.source AND cc.jid = m.chat_jid
LEFT JOIN whatsapp.contacts ct ON ct.account = m.account AND ct.source = m.source AND ct.jid = m.sender_jid
"""

# Facebook and Instagram share one shape (Instagram's schema is Facebook's plus follows)
META = """
SELECT '{schema}'::text AS platform, m.source, m.account,
       coalesce(m.thread_id, m.audience || ':' || coalesce(m.audience_name, ''))::text AS conversation_id,
       coalesce(t.title, m.audience_name)::text AS conversation_name,
       m.author::text AS sender, m.at, m.body AS text, m.kind::text AS kind,
       EXISTS (SELECT 1 FROM {schema}.attachments a WHERE a.message_id = m.id) AS has_attachment,
       m.id::text AS source_id
FROM {schema}.messages m
LEFT JOIN {schema}.threads t ON t.account = m.account AND t.source = m.source AND t.thread_id = m.thread_id
"""

GOOGLECHAT = """
SELECT 'googlechat'::text AS platform, m.source, m.account, m.conversation_id::text AS conversation_id,
       coalesce(c.name, c.ext_id)::text AS conversation_name,
       coalesce(m.sender_name, m.sender_email)::text AS sender, m.at, m.text AS text, m.kind::text AS kind,
       m.has_attachment AS has_attachment, m.id::text AS source_id
FROM googlechat.messages m
JOIN googlechat.conversations c ON c.id = m.conversation_id
"""

# Phone SMS/MMS backups: the other party's number is the conversation; the name is whatever the backup app had resolved then
SMS = """
SELECT 'sms'::text AS platform, m.source, m.account, m.address::text AS conversation_id,
       coalesce(m.contact_name, m.address)::text AS conversation_name,
       (CASE WHEN m.from_me THEN 'me' ELSE coalesce(m.contact_name, m.address) END)::text AS sender,
       m.at, m.body AS text, m.kind::text AS kind, m.has_attachments AS has_attachment, m.key::text AS source_id
FROM sms.messages m
"""

IPHONE = """
SELECT 'iphone'::text AS platform, 'ios-backup'::text AS source, m.account, coalesce(c.guid, m.handle, 'unknown')::text AS conversation_id,
       coalesce(c.display_name, c.identifier, m.handle)::text AS conversation_name,
       (CASE WHEN m.from_me THEN 'me' ELSE coalesce(m.handle, c.identifier) END)::text AS sender,
       m.at, m.text AS text, m.kind::text AS kind, m.has_attachments AS has_attachment, m.row_id::text AS source_id
FROM iphone.messages m
LEFT JOIN iphone.chats c ON c.account = m.account AND c.row_id = m.chat_row
"""

# claude.ai chats, design chats and Claude Code project threads: one row per turn, the owner's turns as `me`
CLAUDE = """
SELECT 'claude'::text AS platform, m.kind::text AS source, m.account, c.ext_id::text AS conversation_id, c.name::text AS conversation_name,
       (CASE WHEN m.by_owner THEN 'me' ELSE m.role END)::text AS sender, m.at, m.text AS text, m.role::text AS kind,
       (m.n_files > 0) AS has_attachment, m.id::text AS source_id
FROM claude.messages m
JOIN claude.conversations c ON c.id = m.conversation_id
"""

# xAI (Grok) conversations: one row per response, the owner's side as `me`
XAI = """
SELECT 'xai'::text AS platform, coalesce(c.source, 'grok')::text AS source, m.account, c.ext_id::text AS conversation_id, c.name::text AS conversation_name,
       (CASE WHEN m.by_owner THEN 'me' ELSE 'grok' END)::text AS sender, m.at, m.text AS text, m.role::text AS kind,
       (m.n_files > 0) AS has_attachment, m.id::text AS source_id
FROM xai.messages m
JOIN xai.conversations c ON c.id = m.conversation_id
"""

# ChatGPT chats: one row per message with text (both sides of every branch), the owner's side as `me`
OPENAI = """
SELECT 'openai'::text AS platform, 'chatgpt'::text AS source, m.account, c.ext_id::text AS conversation_id, c.title::text AS conversation_name,
       (CASE WHEN m.by_owner THEN 'me' ELSE 'chatgpt' END)::text AS sender, m.at, m.text AS text, m.role::text AS kind,
       (m.n_files > 0) AS has_attachment, m.id::text AS source_id
FROM openai.messages m
JOIN openai.conversations c ON c.id = m.conversation_id
WHERE m.role IN ('user', 'assistant') AND m.text IS NOT NULL
"""

# Reddit: comments and posts (audience = the subreddit), private messages and chat lines; the owner's lines are `me`
REDDIT = """
SELECT 'reddit'::text AS platform, m.kind::text AS source, m.account, coalesce(m.conversation_id, m.ext_id)::text AS conversation_id,
       coalesce(m.conversation_name, m.subreddit)::text AS conversation_name,
       (CASE WHEN m.by_owner THEN 'me' ELSE m.author END)::text AS sender, m.at,
       nullif(concat_ws(E'\\n\\n', m.title, m.body), '') AS text, m.kind::text AS kind, false AS has_attachment, m.id::text AS source_id
FROM reddit.messages m
"""

# YouTube (Takeout): the account's own comments, live-chat lines and the descriptions of its own uploads; all are the
# owner's. Their ids are strings, so `source_id` is `comment:`/`chat:`/`video:` + account + `:` + the export's id
# (join back: `youtube.comments WHERE 'comment:' || account || ':' || comment_id = source_id`).
YOUTUBE = """
SELECT 'youtube'::text AS platform, 'comment'::text AS source, c.account, coalesce(c.video_id, c.comment_id)::text AS conversation_id,
       v.title::text AS conversation_name, 'me'::text AS sender, c.created_at AS at, c.text AS text, 'comment'::text AS kind,
       false AS has_attachment, ('comment:' || c.account || ':' || c.comment_id)::text AS source_id
FROM youtube.comments c
LEFT JOIN youtube.videos v ON v.account = c.account AND v.video_id = c.video_id
UNION ALL
SELECT 'youtube'::text, 'chat'::text, l.account, coalesce(l.video_id, l.chat_id)::text, NULL::text, 'me'::text, l.created_at, l.text, 'chat'::text,
       false, ('chat:' || l.account || ':' || l.chat_id)::text
FROM youtube.live_chats l
UNION ALL
SELECT 'youtube'::text, 'video'::text, v.account, v.video_id::text, v.title::text, 'me'::text, coalesce(v.published_at, v.created_at),
       v.description, 'post'::text, true, ('video:' || v.account || ':' || v.video_id)::text
FROM youtube.videos v
"""

# Reviews and activity notes (schema posts: Google Maps, Strava, Amazon); every row is the owner's
POSTS = """
SELECT 'posts'::text AS platform, m.source::text AS source, m.account, (m.source || ':' || m.ext_id)::text AS conversation_id,
       m.about::text AS conversation_name, 'me'::text AS sender, m.at, nullif(concat_ws(E'\\n\\n', m.title, m.body, m.note), '') AS text,
       m.source::text AS kind, false AS has_attachment, m.id::text AS source_id
FROM posts.messages m
"""

PARTS = {
    "whatsapp": WHATSAPP,
    "sms": SMS,
    "iphone": IPHONE,
    "facebook": META.format(schema="facebook"),
    "instagram": META.format(schema="instagram"),
    "googlechat": GOOGLECHAT,
    "claude": CLAUDE,
    "reddit": REDDIT,
    "xai": XAI,
    "openai": OPENAI,
    "youtube": YOUTUBE,
    "posts": POSTS,
}
EMPTY = """
SELECT NULL::text AS platform, NULL::text AS source, NULL::text AS account, NULL::text AS conversation_id, NULL::text AS conversation_name,
       NULL::text AS sender, NULL::timestamptz AS at, NULL::text AS text, NULL::text AS kind, NULL::boolean AS has_attachment, NULL::text AS source_id
WHERE false
"""


def present(conn: Connection) -> list[str]:
    """The platform schemas that exist (with their messages table) right now."""
    rows = conn.execute(
        text(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'messages' AND table_schema = ANY(:s)"
        ),
        {"s": list(PARTS)},
    )
    have = {r[0] for r in rows}
    return [p for p in PARTS if p in have]


def sql(platforms: list[str]) -> str:
    body = "\nUNION ALL\n".join(f"({PARTS[p].strip()})" for p in platforms) if platforms else EMPTY.strip()
    return f"CREATE OR REPLACE VIEW unified.messages_all WITH (security_invoker = true) AS\n{body}"


def build(conn: Connection) -> list[str]:
    """(Re)create the view over the platforms that exist; returns them. A no-op on a database that is not Postgres."""
    if conn.dialect.name != "postgresql":
        return []
    have = present(conn)
    conn.execute(text("CREATE SCHEMA IF NOT EXISTS unified"))
    conn.execute(text("DROP VIEW IF EXISTS unified.messages_all"))  # a column list may differ from the old one
    conn.execute(text(sql(have)))
    return have


# ---- emails ----------------------------------------------------------------------------------------------------------------------------------------------
# Every mail source (a Gmail mbox, a gmvault backup, an Outlook .pst, whatever account) is loaded into the one `gmail` schema, told apart by `account` and `source`,
# so the emails view is a view over `gmail.messages` with the same naming as messages_all where the meaning is the same.
EMAIL_COLUMNS = (
    "source, account, account_label, thread_id, message_id, in_reply_to, at, sender, from_addr, from_name, to_addrs, cc_addrs, subject, labels, "
    "body_text, has_attachment, n_attachments, tier, label, source_id"
)

EMAILS = """
SELECT m.source, m.account, a.label::text AS account_label, m.thread_id::text AS thread_id, m.message_id, m.in_reply_to, m.at,
       coalesce(m.from_name, m.from_addr)::text AS sender, m.from_addr, m.from_name, m.to_addrs, m.cc_addrs, m.subject, m.labels,
       m.body_text, (m.n_attachments > 0) AS has_attachment, m.n_attachments, m.tier::text AS tier, m.label::text AS label, m.id::text AS source_id
FROM gmail.messages m
JOIN gmail.accounts a ON a.id = m.account
"""
EMAILS_EMPTY = """
SELECT NULL::text AS source, NULL::text AS account, NULL::text AS account_label, NULL::text AS thread_id, NULL::text AS message_id, NULL::text AS in_reply_to,
       NULL::timestamptz AS at, NULL::text AS sender, NULL::text AS from_addr, NULL::text AS from_name, NULL::text AS to_addrs, NULL::text AS cc_addrs,
       NULL::text AS subject, NULL::text AS labels, NULL::text AS body_text, NULL::boolean AS has_attachment, NULL::integer AS n_attachments,
       NULL::text AS tier, NULL::text AS label, NULL::text AS source_id
WHERE false
"""


def emails_present(conn: Connection) -> bool:
    """Whether the gmail schema (with its messages table) exists right now."""
    return bool(
        conn.execute(
            text("SELECT 1 FROM information_schema.tables WHERE table_schema = 'gmail' AND table_name = 'messages'")
        ).first()
    )


def emails_sql(have: bool) -> str:
    body = EMAILS.strip() if have else EMAILS_EMPTY.strip()
    return f"CREATE OR REPLACE VIEW unified.emails_all WITH (security_invoker = true) AS\n{body}"


def build_emails(conn: Connection) -> bool:
    """(Re)create `unified.emails_all`; returns whether the gmail schema existed (else the view is empty). A no-op when not Postgres."""
    if conn.dialect.name != "postgresql":
        return False
    have = emails_present(conn)
    conn.execute(text("CREATE SCHEMA IF NOT EXISTS unified"))
    conn.execute(text("DROP VIEW IF EXISTS unified.emails_all"))
    conn.execute(text(emails_sql(have)))
    return have


# ---- contacts and calendar -------------------------------------------------------------------------------------------------------------------------------
# `unified.contacts_all` / `unified.events_all`: the people and calendar items of every source, side by side (the shared `pim` tables for Outlook and Google files, the
# phone backup's native `iphone` tables). People are not merged: a person two sources know is two rows. A part is left out when its schema does not exist yet.

CONTACT_COLUMNS = "platform, source, account, display_name, first, last, organization, job_title, birthday, note, categories, emails, phones, source_id"
EVENT_COLUMNS = "platform, source, account, calendar, summary, description, location, start_at, end_at, all_day, status, recurring, uid, source_id"

CONTACT_PARTS = {
    "pim": """
SELECT 'pim'::text AS platform, c.source, c.account, c.display_name, c.first, c.last, c.organization, c.job_title, c.birthday, c.note, c.categories,
       (SELECT string_agg(v.value, ', ' ORDER BY v.id) FROM pim.contact_values v WHERE v.contact_id = c.id AND v.kind = 'email') AS emails,
       (SELECT string_agg(v.value, ', ' ORDER BY v.id) FROM pim.contact_values v WHERE v.contact_id = c.id AND v.kind = 'phone') AS phones,
       c.id::text AS source_id
FROM pim.contacts c
""",
    "iphone": """
SELECT 'iphone'::text AS platform, 'backup'::text AS source, c.account, c.display_name, c.first, c.last, c.organization, c.job_title, c.birthday, c.note, NULL::text AS categories,
       (SELECT string_agg(v.value, ', ' ORDER BY v.row_id) FROM iphone.contact_values v WHERE v.account = c.account AND v.contact_row = c.row_id AND v.kind = 'email') AS emails,
       (SELECT string_agg(v.value, ', ' ORDER BY v.row_id) FROM iphone.contact_values v WHERE v.account = c.account AND v.contact_row = c.row_id AND v.kind = 'phone') AS phones,
       c.row_id::text AS source_id
FROM iphone.contacts c
""",
}
EVENT_PARTS = {
    "pim": """
SELECT 'pim'::text AS platform, e.source, e.account, k.name AS calendar, e.summary, e.description, e.location, e.start_at, e.end_at, e.all_day, e.status,
       (e.rrule IS NOT NULL OR e.recurrence_id IS NOT NULL) AS recurring, e.uid, e.id::text AS source_id
FROM pim.events e LEFT JOIN pim.calendars k ON k.id = e.calendar_id
""",
    "iphone": """
SELECT 'iphone'::text AS platform, 'backup'::text AS source, e.account, k.title AS calendar, e.summary, e.description, e.location, e.start_at, e.end_at, e.all_day,
       (CASE e.entity_type WHEN 3 THEN 'reminder' ELSE NULL END)::text AS status, e.has_recurrences AS recurring, e.uid, e.row_id::text AS source_id
FROM iphone.events e LEFT JOIN iphone.calendars k ON k.account = e.account AND k.row_id = e.calendar_row
""",
}
CONTACTS_EMPTY = """
SELECT NULL::text AS platform, NULL::text AS source, NULL::text AS account, NULL::text AS display_name, NULL::text AS first, NULL::text AS last, NULL::text AS organization,
       NULL::text AS job_title, NULL::text AS birthday, NULL::text AS note, NULL::text AS categories, NULL::text AS emails, NULL::text AS phones, NULL::text AS source_id
WHERE false
"""
EVENTS_EMPTY = """
SELECT NULL::text AS platform, NULL::text AS source, NULL::text AS account, NULL::text AS calendar, NULL::text AS summary, NULL::text AS description, NULL::text AS location,
       NULL::timestamptz AS start_at, NULL::timestamptz AS end_at, NULL::boolean AS all_day, NULL::text AS status, NULL::boolean AS recurring, NULL::text AS uid, NULL::text AS source_id
WHERE false
"""


def pim_present(conn: Connection) -> dict[str, list[str]]:
    """{"contacts": [schemas with a contacts table], "events": [...]}: `pim` and `iphone` as they exist right now."""
    out: dict[str, list[str]] = {"contacts": [], "events": []}
    rows = conn.execute(
        text(
            "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema IN ('pim', 'iphone') AND table_name IN ('contacts', 'events')"
        )
    )
    have = {(r[0], r[1]) for r in rows}
    for part in ("pim", "iphone"):
        for what in ("contacts", "events"):
            if (part, what) in have:
                out[what].append(part)
    return out


def build_pim(conn: Connection) -> dict[str, list[str]]:
    """(Re)create `unified.contacts_all` and `unified.events_all`; returns which schemas each covers. A no-op when not Postgres."""
    if conn.dialect.name != "postgresql":
        return {"contacts": [], "events": []}
    have = pim_present(conn)
    conn.execute(text("CREATE SCHEMA IF NOT EXISTS unified"))
    for name, parts, table, empty in (
        ("contacts_all", have["contacts"], CONTACT_PARTS, CONTACTS_EMPTY),
        ("events_all", have["events"], EVENT_PARTS, EVENTS_EMPTY),
    ):
        body = "\nUNION ALL\n".join(f"({table[p].strip()})" for p in parts) if parts else empty.strip()
        conn.execute(text(f"DROP VIEW IF EXISTS unified.{name}"))
        conn.execute(text(f"CREATE OR REPLACE VIEW unified.{name} WITH (security_invoker = true) AS\n{body}"))
    return have


# ---- my writing ------------------------------------------------------------------------------------------------------------------------------------------
# Everything the owner wrote, mail and chat, one row each: the raw material for a model of how they write. Who "me" is comes from `unified.identities`
# (loaded from a file by `build --identities`); WhatsApp, iMessage and SMS backups mark the owner themselves (`from_me`). Text is as stored (no normalisation);
# rows without text (media-only, system, call lines) are left out. Facebook/Instagram strings are already re-decoded by their loader.
WRITING_COLUMNS = (
    "platform, source, account, kind, detail, work, at, conversation_id, conversation_name, recipients, subject, text, has_attachment, "
    "in_reply_to, source_id"
)

# a label list (comma-separated; Gmail labels or a PST folder path) that says sent / draft
_SENT = r"'(^|,)\s*([^,]*/)?sent( items| mail)?\s*(,|$)'"
_DRAFT = r"'(^|,)\s*([^,]*/)?drafts?\s*(,|$)'"

# One row per Message-ID: the same mail in two accounts (an Outlook copy of a Gmail message) counts once, the copy with a body first, then the one
# loaded first. A From that is the owner's address counts whatever its labels (sent, notes to self) except drafts; a name-only From (no address,
# old clients) only when labelled sent.
W_EMAIL = f"""
SELECT DISTINCT ON (coalesce(m.message_id, 'row:' || m.id))
       'email'::text AS platform, m.source::text AS source, m.account::text AS account, 'email'::text AS kind, m.tier::text AS detail,
       bool_or(i.work) OVER (PARTITION BY m.id) AS work, m.at, m.thread_id::text AS conversation_id, m.subject AS conversation_name,
       nullif(concat_ws(' ', nullif(m.to_addrs, ''), nullif(m.cc_addrs, '')), '') AS recipients, m.subject, m.body_text AS text,
       (m.n_attachments > 0) AS has_attachment, m.in_reply_to, m.id::text AS source_id
FROM gmail.messages m
JOIN unified.identities i ON i.platform IN ('email', '*') AND (
       (i.kind = 'address' AND lower(m.from_addr) = i.value)
    OR (i.kind = 'name' AND position('@' IN coalesce(m.from_addr, '')) = 0
        AND lower(coalesce(nullif(m.from_name, ''), m.from_addr)) = i.value AND coalesce(m.labels, '') ~* {_SENT}))
WHERE coalesce(m.labels, '') !~* {_DRAFT}
ORDER BY coalesce(m.message_id, 'row:' || m.id), (m.body_text IS NULL), m.id
"""

W_WHATSAPP = """
SELECT 'whatsapp'::text AS platform, m.source::text AS source, m.account::text AS account, 'chat'::text AS kind, m.kind::text AS detail,
       false AS work, m.at, m.chat_jid::text AS conversation_id,
       coalesce(c.subject, cc.display_name, cc.wa_name, m.chat_jid)::text AS conversation_name, NULL::text AS recipients, NULL::text AS subject,
       coalesce(m.text, m.caption) AS text,
       (m.media_mime IS NOT NULL OR m.media_name IS NOT NULL OR m.media_path IS NOT NULL OR m.media_file IS NOT NULL) AS has_attachment,
       NULL::text AS in_reply_to, m.id::text AS source_id
FROM whatsapp.messages m
LEFT JOIN whatsapp.chats c ON c.account = m.account AND c.source = m.source AND c.jid = m.chat_jid
LEFT JOIN whatsapp.contacts cc ON cc.account = m.account AND cc.source = m.source AND cc.jid = m.chat_jid
WHERE m.from_me
"""

W_IPHONE = """
SELECT 'iphone'::text AS platform, 'ios-backup'::text AS source, m.account::text AS account, 'chat'::text AS kind, m.kind::text AS detail,
       false AS work, m.at, coalesce(c.guid, m.handle, 'unknown')::text AS conversation_id,
       coalesce(c.display_name, c.identifier, m.handle)::text AS conversation_name, NULL::text AS recipients, NULL::text AS subject,
       m.text AS text, m.has_attachments AS has_attachment, NULL::text AS in_reply_to, m.row_id::text AS source_id
FROM iphone.messages m
LEFT JOIN iphone.chats c ON c.account = m.account AND c.row_id = m.chat_row
WHERE m.from_me
"""

# a sender e-mail matches an address identity; a sender with no e-mail matches by name
W_SMS = """
SELECT 'sms'::text AS platform, m.source::text AS source, m.account::text AS account, 'chat'::text AS kind, m.kind::text AS detail,
       false AS work, m.at, m.address::text AS conversation_id, coalesce(m.contact_name, m.address)::text AS conversation_name,
       NULL::text AS recipients, m.subject::text AS subject, m.body AS text, m.has_attachments AS has_attachment, NULL::text AS in_reply_to,
       m.key::text AS source_id
FROM sms.messages m
WHERE m.from_me
"""

W_GOOGLECHAT = """
SELECT 'googlechat'::text AS platform, m.source::text AS source, m.account::text AS account, 'chat'::text AS kind, m.kind::text AS detail,
       i.work, m.at, m.conversation_id::text AS conversation_id, coalesce(c.name, c.ext_id)::text AS conversation_name,
       NULL::text AS recipients, NULL::text AS subject, m.text AS text, m.has_attachment AS has_attachment, NULL::text AS in_reply_to,
       m.id::text AS source_id
FROM googlechat.messages m
JOIN googlechat.conversations c ON c.id = m.conversation_id
JOIN LATERAL (
    SELECT bool_or(i.work) AS work FROM unified.identities i
    WHERE i.platform IN ('googlechat', '*') AND (
           (i.kind = 'address' AND lower(m.sender_email) = i.value)
        OR (i.kind = 'name' AND m.sender_email IS NULL AND lower(m.sender_name) = i.value))
    HAVING count(*) > 0
) i ON true
"""

# chat lines by an author whose name is an identity; posts and comments with no author are the owner's own (the export leaves it out)
W_META = """
SELECT '{schema}'::text AS platform, m.source::text AS source, m.account::text AS account,
       (CASE WHEN m.kind IN ('post', 'comment') THEN m.kind ELSE 'chat' END)::text AS kind, m.kind::text AS detail, coalesce(i.work, false) AS work,
       m.at, coalesce(m.thread_id, m.audience || ':' || coalesce(m.audience_name, ''))::text AS conversation_id,
       coalesce(t.title, m.audience_name)::text AS conversation_name, NULL::text AS recipients, m.title::text AS subject, m.body AS text,
       EXISTS (SELECT 1 FROM {schema}.attachments a WHERE a.message_id = m.id) AS has_attachment, NULL::text AS in_reply_to, m.id::text AS source_id
FROM {schema}.messages m
LEFT JOIN {schema}.threads t ON t.account = m.account AND t.source = m.source AND t.thread_id = m.thread_id
LEFT JOIN LATERAL (
    SELECT bool_or(i.work) AS work FROM unified.identities i
    WHERE i.platform IN ('{schema}', '*') AND i.kind = 'name' AND lower(m.author) = i.value
    HAVING count(*) > 0
) i ON true
WHERE i.work IS NOT NULL OR (m.author IS NULL AND m.kind IN ('post', 'comment'))
"""

# the owner's own turns in conversations with Claude: kind `prompt`, so voice work can leave writing addressed to an assistant aside
W_CLAUDE = """
SELECT 'claude'::text AS platform, m.kind::text AS source, m.account::text AS account, 'prompt'::text AS kind, m.role::text AS detail,
       false AS work, m.at, c.ext_id::text AS conversation_id, c.name::text AS conversation_name, NULL::text AS recipients,
       NULL::text AS subject, m.text AS text, (m.n_files > 0) AS has_attachment, m.parent_ext_id::text AS in_reply_to, m.id::text AS source_id
FROM claude.messages m
JOIN claude.conversations c ON c.id = m.conversation_id
WHERE m.by_owner
"""

# the owner's own turns in conversations with Grok: kind `prompt`, like the Claude turns
W_XAI = """
SELECT 'xai'::text AS platform, coalesce(c.source, 'grok')::text AS source, m.account::text AS account, 'prompt'::text AS kind, m.role::text AS detail,
       false AS work, m.at, c.ext_id::text AS conversation_id, c.name::text AS conversation_name, NULL::text AS recipients,
       NULL::text AS subject, m.text AS text, (m.n_files > 0) AS has_attachment, m.parent_ext_id::text AS in_reply_to, m.id::text AS source_id
FROM xai.messages m
JOIN xai.conversations c ON c.id = m.conversation_id
WHERE m.by_owner
"""

# the owner's own turns in ChatGPT chats: kind `prompt`, like the Claude and Grok turns
W_OPENAI = """
SELECT 'openai'::text AS platform, 'chatgpt'::text AS source, m.account::text AS account, 'prompt'::text AS kind, m.role::text AS detail,
       false AS work, m.at, c.ext_id::text AS conversation_id, c.title::text AS conversation_name, NULL::text AS recipients,
       NULL::text AS subject, m.text AS text, (m.n_files > 0) AS has_attachment, m.parent_ext_id::text AS in_reply_to, m.id::text AS source_id
FROM openai.messages m
JOIN openai.conversations c ON c.id = m.conversation_id
WHERE m.by_owner AND m.text IS NOT NULL
"""

# the owner's comments and posts (kind comment | post, as on Facebook) and the private messages and chat lines they sent
W_REDDIT = """
SELECT 'reddit'::text AS platform, m.kind::text AS source, m.account::text AS account,
       (CASE WHEN m.kind IN ('post', 'comment') THEN m.kind ELSE 'chat' END)::text AS kind, m.kind::text AS detail, false AS work, m.at,
       coalesce(m.conversation_id, m.ext_id)::text AS conversation_id, coalesce(m.conversation_name, m.subreddit)::text AS conversation_name,
       m.recipient::text AS recipients, m.title::text AS subject, nullif(concat_ws(E'\\n\\n', m.title, m.body), '') AS text,
       false AS has_attachment, m.parent_ext_id::text AS in_reply_to,
       m.id::text AS source_id
FROM reddit.messages m
WHERE m.by_owner
"""

# YouTube: comments (`comment`), live-chat lines (`chat`) and own uploads' descriptions (`post`, the title as subject)
W_YOUTUBE = """
SELECT 'youtube'::text AS platform, 'comment'::text AS source, c.account::text AS account, 'comment'::text AS kind, 'comment'::text AS detail,
       false AS work, c.created_at AS at, coalesce(c.video_id, c.comment_id)::text AS conversation_id, v.title::text AS conversation_name,
       NULL::text AS recipients, NULL::text AS subject, c.text AS text, false AS has_attachment, c.parent_id::text AS in_reply_to,
       ('comment:' || c.account || ':' || c.comment_id)::text AS source_id
FROM youtube.comments c
LEFT JOIN youtube.videos v ON v.account = c.account AND v.video_id = c.video_id
UNION ALL
SELECT 'youtube'::text, 'chat'::text, l.account::text, 'chat'::text, 'live-chat'::text, false, l.created_at, coalesce(l.video_id, l.chat_id)::text,
       NULL::text, NULL::text, NULL::text, l.text, false, NULL::text, ('chat:' || l.account || ':' || l.chat_id)::text
FROM youtube.live_chats l
UNION ALL
SELECT 'youtube'::text, 'video'::text, v.account::text, 'post'::text, 'video-description'::text, false, coalesce(v.published_at, v.created_at),
       v.video_id::text, v.title::text, NULL::text, v.title::text, v.description, true, NULL::text, ('video:' || v.account || ':' || v.video_id)::text
FROM youtube.videos v
"""

# Reviews and activity notes (schema posts): kind `post`, `detail` the source (maps-review, strava-activity, amazon-review),
# `subject` what it is about (the place, the product, the activity type)
W_POSTS = """
SELECT 'posts'::text AS platform, m.source::text AS source, m.account::text AS account, 'post'::text AS kind, m.source::text AS detail,
       false AS work, m.at, (m.source || ':' || m.ext_id)::text AS conversation_id, m.about::text AS conversation_name, NULL::text AS recipients,
       m.about::text AS subject, nullif(concat_ws(E'\\n\\n', m.title, m.body, m.note), '') AS text, false AS has_attachment,
       NULL::text AS in_reply_to, m.id::text AS source_id
FROM posts.messages m
"""

WRITING_PARTS = {
    "gmail": W_EMAIL,
    "whatsapp": W_WHATSAPP,
    "iphone": W_IPHONE,
    "sms": W_SMS,
    "facebook": W_META.format(schema="facebook"),
    "instagram": W_META.format(schema="instagram"),
    "googlechat": W_GOOGLECHAT,
    "claude": W_CLAUDE,
    "reddit": W_REDDIT,
    "xai": W_XAI,
    "openai": W_OPENAI,
    "youtube": W_YOUTUBE,
    "posts": W_POSTS,
}
WRITING_EMPTY = """
SELECT NULL::text AS platform, NULL::text AS source, NULL::text AS account, NULL::text AS kind, NULL::text AS detail, NULL::boolean AS work,
       NULL::timestamptz AS at, NULL::text AS conversation_id, NULL::text AS conversation_name, NULL::text AS recipients, NULL::text AS subject,
       NULL::text AS text, NULL::boolean AS has_attachment, NULL::text AS in_reply_to, NULL::text AS source_id
"""


def writing_present(conn: Connection) -> list[str]:
    """The schemas (mail and chat) that exist right now, in view order."""
    rows = conn.execute(
        text(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'messages' AND table_schema = ANY(:s)"
        ),
        {"s": list(WRITING_PARTS)},
    )
    have = {r[0] for r in rows}
    return [p for p in WRITING_PARTS if p in have]


def writing_sql(platforms: list[str]) -> str:
    parts = [f"({WRITING_PARTS[p].strip()})" for p in platforms] or [f"({WRITING_EMPTY.strip()})"]
    body = "\nUNION ALL\n".join(parts)
    return (
        "CREATE OR REPLACE VIEW unified.my_writing WITH (security_invoker = true) AS\n"
        f"SELECT {WRITING_COLUMNS} FROM (\n{body}\n) w WHERE nullif(btrim(w.text), '') IS NOT NULL"
    )


def build_my_writing(conn: Connection) -> list[str]:
    """(Re)create `unified.my_writing` over the schemas that exist; returns them. A no-op when not Postgres."""
    if conn.dialect.name != "postgresql":
        return []
    have = writing_present(conn)
    conn.execute(text("CREATE SCHEMA IF NOT EXISTS unified"))
    conn.execute(text("DROP VIEW IF EXISTS unified.my_writing"))
    conn.execute(text(writing_sql(have)))
    return have


PLATFORMS_OF_IDENTITY = ("email", "googlechat", "facebook", "instagram", "*")


def parse_identities(lines: list[str]) -> list[tuple[str, str, str, bool]]:
    """`platform<TAB>kind<TAB>value[<TAB>work]` per line (`#` comments and blank lines skipped); the value is lower-cased. Raises ValueError on a bad line."""
    out: dict[tuple[str, str, str], bool] = {}
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        f = [x.strip() for x in line.split("\t")]
        if len(f) not in (3, 4) or f[0] not in PLATFORMS_OF_IDENTITY or f[1] not in ("address", "name") or not f[2]:
            raise ValueError(f"identities line {n}: want platform<TAB>address|name<TAB>value[<TAB>work]")
        if len(f) == 4 and f[3] not in ("", "work"):
            raise ValueError(f"identities line {n}: the fourth field is 'work' or empty")
        out[(f[0], f[1], f[2].lower())] = len(f) == 4 and f[3] == "work"
    return [(p, k, v, w) for (p, k, v), w in out.items()]


def load_identities(conn: Connection, rows: list[tuple[str, str, str, bool]]) -> int:
    """Replace every row of `unified.identities` with `rows` (one transaction with the caller's)."""
    conn.execute(text("DELETE FROM unified.identities"))
    for p, k, v, w in rows:
        conn.execute(
            text("INSERT INTO unified.identities (platform, kind, value, work) VALUES (:p, :k, :v, :w)"),
            {"p": p, "k": k, "v": v, "w": w},
        )
    return len(rows)
