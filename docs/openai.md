# ChatGPT (OpenAI) data export (`strata-takeout-openai`, schema `openai`)

The chats and Codex tasks of an OpenAI data export (ChatGPT > Settings > Data controls > Export; the zip unpacked by the inbox), kept in the export's own shape. Chats are chats: a `conversations` row each, its `messages` the whole tree (every branch, with the parent link). Codex coding sessions are `tasks` with their `turns`. The cross-platform view is `unified.messages_all` (platform `openai`, source `chatgpt`, text-bearing user and assistant messages only) and `unified.my_writing` (the owner's chat turns, kind `prompt`). Codex tasks are not in the unified views.

```
strata-takeout-openai sync ACCOUNT FOLDER [--label L] [--force]
```

| table | from | what |
|---|---|---|
| `conversations` | `conversations-*.json` | title, create and update times, `archived`, `starred`, default model, `info` the record without its messages |
| `messages` | same, each `mapping` node that carries a message | `role` user / assistant / system / tool, `by_owner` for the user, `text` for `text` and `multimodal_text` parts only, `content_type`, `parent_ext_id`, `model`, `n_files` the non-text parts, `raw` the whole message (thinking and reasoning records included) |
| `tasks` | `codex-*.json` | title, `archived`, `info` |
| `turns` | same, each task's `turns` | `seq`, `role`, `text` of the input items, `raw` the whole turn |

**Not read:** the account and settings files (`user.json`, `user_settings.json`, billing, ads), the rendered `index.html` (a copy of the chats), the attachment files (`file-*.dat`, `file_*.dat`: the bytes stay in the tree), the summaries and library listings.

Each file's size and modification time is kept in `sources`: an unchanged export is skipped, a changed one replaces every row of the account in one transaction, so a newer export supersedes the old one. A chat seen in two files of one export is loaded once. `systemd/takeout-openai.service` (started by `OnSuccess=` of the inbox unit) takes the account and folder from a drop-in (`OPENAI_ACCOUNT`, `OPENAI_EXPORT`). Change a model → `strata-db -p openai revision -m "..."`, `strata-db -p openai check`.
