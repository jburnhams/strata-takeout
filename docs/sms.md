# SMS and MMS phone backups (`strata-takeout-sms`, schema `sms`)

Texts backed up from a phone, each source in its own shape; the cross-platform view is `unified.messages_all` (platform `sms`).

```
strata-takeout-sms sync ACCOUNT FOLDER [--media-dir DIR] [--label L] [--force]
```

Every file under `FOLDER` is looked at and recognised by its content (names do not matter):

| format | what it is |
|---|---|
| SMS Backup & Restore XML | `<smses>` with `<sms>` and `<mms>`; MMS media is base64 inline |
| archive `.dat` | a phone-suite archive: records with the text, epoch time and raw PDU |
| PDU `.dat` | CSV rows `TEL,flag,index,<hex PDU>,<DDMMYYYYHHMMSS>`; the text, number and direction are decoded from the PDU (`sms/pdu.py`: SMS-DELIVER/SUBMIT, GSM 7-bit, 8-bit, UCS-2) |

Backups of one phone are cumulative, so the files overlap heavily. A message is identified by a hash (`key`) of the other party's number, the second, the direction and the content; it is stored once, credited to the newest file that has it. The set of files (name, size, mtime) is kept in `sources`: an unchanged set is skipped, a changed one reloads the account in one transaction. Nothing is written back to the source folder.

## Tables
`messages` (`kind` sms/mms, `address`, `contact_name`, `from_me`, `box`, `at`, `sent_at`, `read`, `subject`, `body`, `recipients` JSON for MMS), `parts` (MMS parts other than the layout: `ct`, `name`, `text`, `path`, `size`), `sources`, `accounts`. Times are UTC; the old PDU dumps without a time stamp (sent messages) use the file's UK local time.

MMS attachments are written to `--media-dir/<account>/<key[:2]>/<key>-<n><ext>`; `parts.path` is relative to it, so a filecat catalogue of that folder shows the same path. Without `--media-dir` only the metadata is loaded.

## Run
`systemd/takeout-sms.service` (daily timer, cheap when unchanged); the folder, account and media dir come from a drop-in (`SMS_ACCOUNT`, `SMS_FOLDER`, `SMS_MEDIA_DIR`). Real database needs `STRATA_DB_LIVE=1` (set by the unit). After the first load run `strata-takeout-unified build` so the view gains the `sms` part. Change a model: `strata-db -p sms revision -m "..."`, `strata-db -p sms check`.

## Notes
- Numbers are matched as written (spaces and punctuation dropped): `07...` and `+447...` are not merged here, resolve people by number in the contacts layer.
- iMessage/SMS from an iPhone backup lives in schema `iphone`; the combined view puts both side by side.
