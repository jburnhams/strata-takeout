# Reddit data export (`strata-takeout-reddit`, schema `reddit`)

The CSV files of a Reddit data request (reddit.com/settings/data-request; the zip unpacked by the inbox into the platform's tree), kept in the export's own shape. The cross-platform views are `unified.messages_all` (platform `reddit`) and `unified.my_writing` (the owner's comments, posts, private messages and chat lines).

```
strata-takeout-reddit sync                                      # every account in STRATA_TAKEOUT_REDDIT_ACCOUNTS=id[:label]=folder[,...]
strata-takeout-reddit ingest ACCOUNT FOLDER [--label L] [--username U] [--force]
```

| table | from | what |
|---|---|---|
| `messages` kind `comment` | `comments.csv` | audience = the subreddit; `conversation_id` the post (`link`), `parent_ext_id` the comment it answers (empty = top level) |
| `messages` kind `post` | `posts.csv` | `title`, `body` (self post) and `url` (link post; media is only linked, never in the export) |
| `messages` kind `dm` | `messages_archive.csv` | old private messages, `conversation_id` = `thread_id`, subject as `title` |
| `messages` kind `chat` | `chat_history.csv` | chat.reddit.com lines, `conversation_id` = the channel |
| `votes` | `comment_votes.csv`, `post_votes.csv`, `poll_votes.csv` | up/down by exported id (the export cuts permalinks short, so `ref` is the key); poll selections in `raw` |
| `collections` | `saved_posts`, `saved_comments`, `hidden_posts`, `subscribed_subreddits` | the owner's lists |

`by_owner` marks the owner's lines: all comments and posts, and the dm/chat lines whose sender is the account name from `statistics.csv` (`/u/` prefix and case ignored; `--username` overrides). Every message keeps its exported row in `raw`.

**Never read:** IP logs, birth date, inferred age and gender, ad preferences, linked identities, payments and the other settings files; the `ip` column of the content files is dropped before anything is kept (not even in `raw`). The file list that is read is `parse.READ`.

The files' sizes and mtimes are kept in `sources`: an unchanged export is skipped, a changed one replaces all rows of the account in one transaction, so a newer export (they contain everything since the account began) simply supersedes the old one. `systemd/takeout-reddit.service` (started by `OnSuccess=` of the inbox and extract units) takes the accounts from a drop-in. Change a model → `strata-db -p reddit revision -m "..."`, `strata-db -p reddit check`.
