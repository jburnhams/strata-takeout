# Cross-platform views (`unified.messages_all`, `emails_all`, `my_writing`)

One query across every chat platform: `unified.messages_all` is a plain Postgres view, a `UNION ALL` with one `SELECT` per loaded platform schema (`whatsapp`, `sms`, `facebook`, `instagram`, `googlechat`, `claude`, `reddit`, `xai`, `openai`). **Nothing is copied**: each platform keeps its own tables with all its data, the view only maps the common fields, and dropping it loses nothing.

| column | meaning |
|---|---|
| `platform` | `whatsapp`, `sms`, `iphone`, `facebook`, `instagram`, `googlechat`, `reddit`, `xai`, `openai` |
| `source` | the platform's own source value (`takeout`, `gmail`, `gmvault`, a backup, ...) |
| `account` | the account id the job chose |
| `conversation_id`, `conversation_name` | the chat/thread (text). WhatsApp: jid and subject or contact name; Facebook/Instagram: thread and title, or for posts and comments `audience:owner` and the owner; Google chat: the conversation row |
| `sender` | who wrote it (`me` for the WhatsApp owner) |
| `at` | UTC time |
| `text` | the line, post or comment text (WhatsApp: the caption when there is no text) |
| `kind` | the platform's own kind (`text`, `image`, `chat`, `post`, `comment`, `message`, ...) |
| `has_attachment` | the message has a file, media or link attached |
| `source_id` | the row id in the platform's `messages` table, as text: `JOIN whatsapp.messages m ON m.id::text = v.source_id` for the full record |

```sql
select platform, count(*), min(at), max(at) from unified.messages_all group by 1;
select * from unified.messages_all where text ilike '%holiday%' order by at;
```

## Run
`strata-takeout-unified build` migrates schema `unified` and (re)creates the view over the platform schemas that exist at that moment (real database: `STRATA_DB_LIVE=1`). **Run it again after a new platform is loaded for the first time**: a platform that did not exist when the view was built is not in it. Changing a platform column the view reads needs the view dropped first (`build` drops and recreates it). With no platform loaded the view exists and is empty.

## Notes
- Postgres only (`security_invoker`: the reader's rights apply, so the per-app schema owners need no grants on each other). The app is `engine = "postgres"`, so its tests (`tests/unit/test_unified.py`) always run on a throwaway Postgres.
- A plain view is always current but scans the platform tables: fine for filtering by time, account or conversation. If a full scan gets slow, make it a materialized view refreshed after each loader run.
- SMS (`sms`): the conversation is the other party's number, the name is the contact name the backup app had at the time (else the number); `source_id` is `sms.messages.key`.
- Posts and comments (Facebook, Instagram) carry no thread, so their `conversation_id` is `audience:owner`.

The `iphone` part (iMessage/SMS from an iOS backup, source `ios-backup`) joins the same way once schema `iphone` exists; rerun `build`.

# Emails (`unified.emails_all`)

All mail sources land in the one `gmail` schema, told apart by `account` and `source` (`mbox`, `gmvault`, `pst`), so `unified.emails_all` is a view over `gmail.messages` joined to `gmail.accounts`; nothing is copied. Created by the same `strata-takeout-unified build`; with no `gmail` schema it is empty (rerun `build` after the first mail load).

| column | meaning |
|---|---|
| `source`, `account`, `account_label` | which load and which account the job chose |
| `thread_id`, `message_id`, `in_reply_to` | threading (`thread_id` only where the export has it) |
| `at` | UTC time |
| `sender` | sender name, else address (`from_addr`, `from_name` are the parts) |
| `to_addrs`, `cc_addrs` | space-separated lower-case addresses |
| `subject`, `labels` | subject; Gmail labels or the PST folder path |
| `body_text` | text of kept messages only (null for junk-tier rows, which keep metadata) |
| `has_attachment`, `n_attachments` | |
| `tier`, `label` | the rules' tier (`keep`/`other`) and a classifier's verdict if any |
| `source_id` | `gmail.messages.id` as text, to join back |

```sql
select account, source, count(*), min(at), max(at) from unified.emails_all group by 1, 2;
select at, sender, subject from unified.emails_all where subject ilike '%invoice%' order by at;
```

# What the owner wrote (`unified.my_writing`)

One row per mail, chat line, post or comment **the owner wrote**, over every mail and chat schema that is loaded: the raw material for learning how someone writes. A view like the others, nothing copied; created by the same `build`.

**Who "me" is** comes from the table `unified.identities`, loaded from a file the job passes (never kept in this repo):

```
# platform<TAB>address|name<TAB>value[<TAB>work]
*	address	me@example.org
*	address	me@employer.example	work
email	name	My Name
facebook	name	My Name
```

`strata-takeout-unified build --identities FILE` replaces every row from the file (a malformed line stops the run before anything changes); `build` without it keeps the table. Platforms: `email`, `googlechat`, `facebook`, `instagram` or `*`. Values are compared lower-case. WhatsApp, iMessage and SMS backups need no identity: they mark the owner's own lines (`from_me`).

| platform | what counts as mine |
|---|---|
| `email` | a From address that is an `address` identity (any label except drafts); a From with no address whose name is a `name` identity, only when labelled sent (old clients). One row per Message-ID across all accounts (an Outlook copy of a Gmail message counts once): the copy with a body first, then the one loaded first |
| `whatsapp`, `iphone`, `sms` | `from_me` |
| `googlechat` | the sender e-mail is an `address` identity (or, with no e-mail, the sender name a `name` identity) |
| `claude` | the export owner's turns (`by_owner`), kind `prompt`, `source` chat/design/channel, `in_reply_to` the turn they follow |
| `xai` | the owner's turns in Grok conversations (`by_owner`), kind `prompt` |
| `openai` | the owner's turns in ChatGPT chats (`by_owner`), kind `prompt` |
| `reddit` | the owner's comments, posts, private messages and chat lines (`by_owner`, from the account name in the export; no identity needed) |
| `youtube` | all of it is the owner's: comments (`comment`, `in_reply_to` the parent comment), live-chat lines (`chat`), own uploads' descriptions (`post`, title as `subject`); `source_id` is `comment:`/`chat:`/`video:` + account + `:` + the export's id |
| `posts` | every row (Google Maps reviews, Strava activity notes, Amazon reviews): kind `post`, `detail` the source, `subject` the place, product or activity type |
| `facebook`, `instagram` | chat lines whose author is a `name` identity; posts and comments with no author (the export leaves the owner's own out) |

| column | meaning |
|---|---|
| `platform`, `source`, `account` | as in the other views; mail is platform `email` |
| `kind` | `email`, `chat`, `post`, `comment`, or `prompt` (writing to Claude: leave it out for writing addressed to people) |
| `detail` | the platform's own kind (`text`, `image`, `message`, ...) or, for mail, the tier |
| `work` | matched through an identity marked `work` (filter it out to leave work writing aside) |
| `at`, `conversation_id`, `conversation_name` | as in `messages_all`; mail: the thread id and subject |
| `recipients`, `subject`, `in_reply_to` | mail only: to + cc addresses, subject, the Message-ID it answers (join `emails_all.message_id` for the mail it replies to) |
| `text` | as stored (mail: `body_text`, quotes included; WhatsApp: the caption when there is no text). Rows with no text are left out |
| `has_attachment`, `source_id` | as in the other views (`source_id` is the platform's `messages.id`; for mail `gmail.messages.id`) |

```sql
select platform, kind, work, count(*), min(at), max(at) from unified.my_writing group by 1, 2, 3;
select at, text from unified.my_writing where platform = 'whatsapp' and not work order by at desc limit 50;
```

Notes: mail bodies still hold quoted replies and signatures (strip them downstream). Facebook/Instagram strings are re-decoded from Meta's latin-1 mojibake by their loader, so the view needs no fix. A chat line's `in_reply_to` is empty: the message it answers is the previous line by someone else in the same conversation (`messages_all`, by `at`).
