# Cross-platform view (`unified.messages_all`)

One query across every chat platform: `unified.messages_all` is a plain Postgres view, a `UNION ALL` with one `SELECT` per loaded platform schema (`whatsapp`, `sms`, `facebook`, `instagram`, `googlechat`). **Nothing is copied**: each platform keeps its own tables with all its data, the view only maps the common fields, and dropping it loses nothing.

| column | meaning |
|---|---|
| `platform` | `whatsapp`, `sms`, `iphone`, `facebook`, `instagram`, `googlechat` |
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
`strata-takeout-unified build` migrates schema `unified` and (re)creates the view over the platform schemas that exist at that moment (real database: `OMARCHY_DB_LIVE=1`). **Run it again after a new platform is loaded for the first time**: a platform that did not exist when the view was built is not in it. Changing a platform column the view reads needs the view dropped first (`build` drops and recreates it). With no platform loaded the view exists and is empty.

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
