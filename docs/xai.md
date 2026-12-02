# xAI (Grok) data export (`strata-takeout-xai`, schema `xai`)

The conversations of an xAI data export (accounts.x.ai > Data export; the zip unpacked by the inbox, which nests the files a few folders deep: the loader finds them), each response kept whole. The cross-platform views are `unified.messages_all` (platform `xai`, every response) and `unified.my_writing` (the owner's turns, kind `prompt`).

```
strata-takeout-xai sync ACCOUNT FOLDER [--label L] [--force]
```

| table | from | what |
|---|---|---|
| `conversations` | `prod-grok-backend.json` | title, summary, start/modify time, `starred`, `source` (where it was started), the exported record in `info` |
| `messages` | same, each conversation's `responses` | `role` human/assistant (`ASSISTANT` and `model` fold into assistant), `text` = `message`, `parent_ext_id`, `model`, `n_files` (attachments and generated images), `raw` the whole record (thinking traces, searches, cited posts) |
| `media_posts` | same, `media_posts` | Grok Imagine prompts, kind (image/video) and link |
| `assets` | `prod-mc-asset-server/<id>/content` | asset id and size only; the bytes stay in the extracted tree (filecat catalogues it) |

`by_owner` marks the human side of every conversation (the export holds one account).

**Never read:** the account-management file (e-mail, birth date, sessions with IP addresses and locations, team and API-key records) and the billing file.

The files' sizes and modification times are kept in `sources`: an unchanged export is skipped, a changed one replaces all rows of the account, so a newer export supersedes the old one. `systemd/takeout-xai.service` (started by `OnSuccess=` of the inbox unit) takes the account and folder from a drop-in (`XAI_ACCOUNT`, `XAI_EXPORT`). Change a model → `strata-db -p xai revision -m "..."`, `strata-db -p xai check`.
