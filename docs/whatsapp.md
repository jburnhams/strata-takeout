# WhatsApp

Why a phone backup: "Export chat" is manual, one chat at a time, capped (about 10k messages with media) and drops replies and reactions; the Drive and iCloud backups cannot be downloaded in a usable form; "Request account info" has no messages; the desktop and web apps keep only a partial cache. A **decrypted backup** of the phone is the one complete source.

## Sources
| Source | State |
|---|---|
| Android `msgstore.db` (old format, table `messages`) + `wa.db` | loaded by `strata-takeout-whatsapp` (schema `whatsapp`) |
| Android new format (`message`, `jid`, `chat` tables) | not yet: needs a backup in that format to test against |
| iOS encrypted backup (`ChatStorage.sqlite`) | loaded by `strata-takeout-whatsapp ingest-ios` (same schema, source `ios-chatstorage`, extra `[ios]`) |
| `WhatsApp Chat - <name>` folders (`_chat.txt` + media) | left alone; a partial, lossy fallback |

## Getting a database
- **Android, current:** turn on end-to-end encrypted backup in WhatsApp with the 64-digit key (store the key in the password manager, never in a repo), make a local backup, copy `msgstore.db.crypt15` and the `Media` folder off the phone, decrypt with [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools).
- **Old backups** (`.crypt12`/`.crypt14`) need the `key` file of the phone they came from; without it they cannot be opened.
- **iOS:** an encrypted local backup (Finder, or `idevicebackup2` from Linux), then extract `ChatStorage.sqlite`.

## Loading an iOS backup
```
STRATA_TAKEOUT_IOS_BACKUP_PASSWORD=... strata-takeout-whatsapp ingest-ios ACCOUNT BACKUP --workdir DIR [--media DIR] [--password-file FILE]
```
`BACKUP` is the backup folder (it holds `Manifest.db`; encrypted or not is read from the manifest, only encrypted is supported). The password comes from the environment or a file, never a default and never logged. The backup is only read: `ChatStorage.sqlite` is decrypted into `--workdir`, and with `--media` the files under `Message/Media/` are decrypted there too, folders kept (`incremental`, so a rerun only touches new or changed files); `media_file` then points into that folder, which is what a filecat collection should be rooted at. Unchanged since the last load (the manifest and status files' size and mtime) is skipped; otherwise the (account, `ios-chatstorage`) rows are replaced. The same account can hold an Android and an iOS source side by side: rows of both describe overlapping history, `(chat_jid, key_id, from_me)` finds the same message.

iOS specifics: times are seconds since 2001, the type codes differ from Android's (`ios.KINDS`), a media message's own text is its caption, media has no content hash recorded (matched by file name, which is a UUID), and contact names come from the chat sessions (saved name) and push names only, there is no `wa.db`.

## Loading
```
strata-takeout-whatsapp ingest ACCOUNT TREE --media DIR [--media DIR2]   # one backup
strata-takeout-whatsapp sync                                               # every configured account
```
`TREE` holds (or is) `msgstore.db`, with `wa.db` next to it. The job passes the accounts and media folders as settings, never defaults: `STRATA_TAKEOUT_WHATSAPP_ACCOUNTS=id[:label]=tree,...` and `STRATA_TAKEOUT_WHATSAPP_MEDIA=id=dir[:dir...],...`. The real database needs `OMARCHY_DB_LIVE=1`. Idempotent: the fingerprint (size and mtime of both files, the media folders and how many files they hold) sits in `sources`; unchanged is skipped, otherwise all rows of (account, source) are replaced in one transaction.

## Tables (schema `whatsapp`)
`accounts`, `sources`, `chats` (jid, subject, group flag, first/last time, count), `contacts`, `participants`, `messages` (kind, raw type code, text, caption, media fields, `media_file` = path under the media root when found, location, starred). `media_file` joins to a filecat collection over the same folder (`filecat collection add whatsapp --root media=DIR`, then `filecat run`).

## Gotchas
- Old databases declare `media_wa_type` as TEXT; sizes can be junk (loaded as NULL); timestamps outside 2001-2100 load as NULL.
- Media is matched by file name (two files with the same name in different folders resolve to the first found); when that finds nothing, by the backup's SHA-256 among files of the same size, which also finds renamed or moved files and files in subfolders.
- Message text is personal data: nothing here logs it, and tests use synthetic databases only.

## Search by meaning (embeddings)
`windows` holds stretches of each conversation: text messages less than 30 minutes apart, kept under 1,600 characters (a longer run becomes several windows), at least 60 characters. A window is embedded as the conversation reads (`[2019-04-02 18:30] Name: text`, `Me` for the account's owner, the contact's name where the backup has one and `Person N`, numbered per chat, where it does not, so no phone number is embedded) with the same strata-models `text-embed` service as mail. Only the span (`first_row_id`..`last_row_id`) is stored, with a SHA-1 of the text: windows are rebuilt after every load and a window whose text did not change keeps its vector.

`strata-takeout-whatsapp embed` fills in what has no (current) vector; `sync`/`ingest --embed` (or `STRATA_TAKEOUT_WHATSAPP_EMBED=1`) does it after a load, quietly skipped when the service is down. `search "the plumber and the boiler"` prints the closest windows.
