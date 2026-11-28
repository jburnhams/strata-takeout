# claude.ai data export (`strata-takeout-claude`, schema `claude`)

The conversations of a claude.ai data export (Settings > Privacy > Export data; the zip unpacked by the inbox), each kept whole. The cross-platform views are `unified.messages_all` (platform `claude`, every turn) and `unified.my_writing` (the owner's turns, kind `prompt`).

```
strata-takeout-claude sync ACCOUNT FOLDER [--label L] [--force]
```

| source (`kind`) | file | what |
|---|---|---|
| `chat` | `conversations.json` | claude.ai chats: `chat_messages`, `sender` human/assistant; text from `text`, else the text content blocks joined (tool blocks left out) |
| `design` | `design_chats/*.json` | design chats: `messages` with `role` user/assistant and the turn in `content` |
| `channel` | `claude_code_cloud/channels/{channels,messages}.json` | Claude Code project threads: a line with an author account is `human`, an agent's is `agent`, an automatic notice `notice` |

`by_owner` marks the export owner's turns: the one account in `users.json` (chats: a human turn in a chat of that account; channels and design chats: the author account uuid). Every message keeps its exported record in `raw`. The other export files (artifacts, memories, projects, session transcripts) are not read.

The files' sizes and modification times are kept in `sources`: an unchanged export is skipped, a changed one replaces all rows of the account. `systemd/takeout-claude.service` (started by `OnSuccess=` of the inbox unit) takes the account and folder from a drop-in (`CLAUDE_ACCOUNT`, `CLAUDE_EXPORT`). Change a model → `strata-db -p claude revision -m "..."`, `strata-db -p claude check`.
