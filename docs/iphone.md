# iPhone backup (besides WhatsApp)

An encrypted iOS backup (Finder, Apple Devices, `idevicebackup2`) holds more than WhatsApp (see [whatsapp.md](whatsapp.md) for that). `strata-takeout-iphone sync ACCOUNT BACKUP` loads the system databases into schema `iphone`, each source in its native shape; shared views across sources come on top (`unified.messages_all` has an `iphone` part).

```
STRATA_TAKEOUT_IOS_BACKUP_PASSWORD=... strata-takeout-iphone sync ACCOUNT BACKUP [--workdir DIR] [--password-file FILE]
```
Needs the `[ios]` extra. The password is never defaulted or logged; the backup is only read, the databases are decrypted into a temporary folder (inside `--workdir` when given) that is removed afterwards. Idempotent: the manifest/status fingerprint sits in `sources`; unchanged is skipped, otherwise the account's rows are replaced in one transaction. Real database needs `OMARCHY_DB_LIVE=1`.

| table | from | notes |
|---|---|---|
| `messages`, `chats`, `handles`, `attachments` | `Library/SMS/sms.db` | iMessage, SMS and RCS. Newer iOS keeps the text only in `attributedBody`; `parse.body_text` pulls it out of the typedstream (not a full decoder). `kind`: text / reaction (tapbacks) / system / attachment. Attachment files are not extracted: `backup_path` is the path inside the backup (MediaDomain) |
| `contacts`, `contact_values` | `Library/AddressBook/AddressBook.sqlitedb` | one value row per phone / e-mail / address / URL / date / profile; Apple's built-in labels (`_$!<Mobile>!$_`) are unwrapped |
| `calendars`, `events` | `Library/Calendar/Calendar.sqlitedb` | events and reminders (`entity_type`); recurrences are flagged, not expanded; floating-time events have no `timezone` |
| `calls` | `Library/CallHistoryDB/CallHistory.storedata` | phone, FaceTime, third-party |

Not loaded yet: notes, Photos (`Photos.sqlite` and the camera roll files), Health, other apps' databases.

Times: seconds since 2001-01-01, or (newer `sms.db`) nanoseconds; both load as UTC timestamps, 0 and out-of-range values as NULL. Message text is personal data: nothing logs it and tests use synthetic databases only.
