# Changelog

Newest first, grouped by day. One entry per change, in the same commit or PR as the change.

## 2026-12-25 (wild first positions)

**A recording's wild position is found.** A watch's first position in another country made a 10 second swim of 978 km. `location.journeys` now checks an activity's own positions against where one was before it, and drops a position nothing can be reached from.

## 2026-12-25 (impossible positions)

**Journeys no longer jump about.** Activities mixed in other sources' positions from far away, giving rides of hundreds of thousands of km. `location.journeys` now measures an activity by its own recording and doubts impossible positions (`jump`, `off-track`).

## 2026-12-24: Python 3.13 or later

- `requires-python`, `uv.lock` and the lint and type-check targets now say 3.13, the version CI and the deployments already run.

## 2026-12-24: one CI job per PR

- `.github/workflows/ci.yml`: one Linux job with parallel steps replaces the separate jobs a PR waited for.
- `.github/workflows/extended.yml`: other platforms and older Pythons, which nothing waits for.

## 2026-12-24

**PostGIS for the location schema**
- Location: stays and journeys worked out from the merged timeline (`journeys`, `stays`, view `journey_lines`).
- Spatial indexes on points and visits; views `positions`, `stops` and `track_lines`. Needs the `postgis` extension.

**Location history (`strata-takeout-location`)**
- New schema `location`: tracks and positions from Garmin and Strava activity files, Google Photos sidecars, Google Location History, My Activity and an iOS backup's camera roll, with duplicate recordings marked and one merged timeline. See `docs/location.md`.

## 2026-12-11 (salvage and delete-after-extract)

**Takeout: truncated zips are salvaged, and Drive copies are deleted only after extraction**
- A zip with no central directory (a truncated download) is read from its local headers: every complete entry is extracted, the damaged ones are reported, and the archive is marked `.partial`. A partial archive keeps its Drive copy.
- `takeout-pull` copies archives from Drive instead of moving them, and writes `.drive-pending/NAME` with the Drive path. Archives with a marker are not copied again.
- `takeout-extract` deletes the Drive file only when the archive extracted cleanly. Until now the pull deleted it as soon as the copy was made.
- A confirmed damaged archive (partial) has its Drive copy moved to `bad/` on Drive, out of the pipeline. The pull never copies from `bad/`.

## 2026-12-11

**Google Chat loader: no transaction open during the slow read (`takeout-googlechat`)**
The 2026-12-10 16:43 UTC run failed: the database ended its session for idling in a transaction while the loader scanned the 19 GB Gmail mbox. The loader now reads each source (mbox, gmvault, Takeout tree) to a spool file under `~/.cache/strata-takeout/spool` first, with no transaction open, then loads from the spool one chat at a time. Tests: the mbox scan is checked to run outside a transaction.

## 2026-12-04

**ChatGPT (OpenAI) export loader (`strata-takeout-openai`, schema `openai`)**
Chats (`conversations-*.json`, every branch of each tree) and Codex tasks (`codex-*.json`) of a ChatGPT data export into schema `openai`, idempotent like the xAI loader (fingerprints in `sources`). The owner's chat turns join `unified.my_writing` and text-bearing user and assistant messages join `unified.messages_all` (platform `openai`). Codex tasks stay in their own tables. Account and settings files, the rendered `index.html` and attachments are not read.
- `src/strata_takeout/openai/`, `migrations_openai/`, `tests/unit/test_openai.py`, `systemd/takeout-openai.service` (triggered by the inbox), `docs/openai.md`, `src/strata_takeout/unified/view.py`.

## 2026-11-29

**takeout-posts.service: one variable per path, so a path with spaces stays one argument**
Takeout's Maps reviews live under `Maps (your places)/`; the unit's `$POSTS_ARGS` was split on spaces by systemd. It now takes `POSTS_MAPS`, `POSTS_STRAVA` and `POSTS_AMAZON` as `${VAR}` (passed whole; a blank one is an empty argument, which the CLI skips).
- `systemd/takeout-posts.service`, `docs/posts.md`.

**Reviews and activity notes (`strata-takeout-posts`, schema `posts`) and YouTube in the unified views**
More of the owner's writing for `unified.my_writing`, from exports already on disk. New app `posts`: `sync ACCOUNT [--maps FILE] [--strava FILE] [--amazon FOLDER]` loads Google Maps reviews (Takeout `Reviews.json`), Strava activity descriptions, names and private notes (`activities.csv`; the app's own names, exactly a time of day and that row's activity type such as "Morning Run", are not kept as titles; a title of the person's that starts the same way is) and Amazon reviews (the newest version of each, from `Retail.CustomerReviews.ReviewsVersions*`), one source at a time, each fingerprinted and replaced on its own.
- `src/strata_takeout/posts/` (**new**): `models.py` (`accounts`, `sources`, `messages`), `parse.py` (the three readers), `ingest.py`, `cli.py`; `migrations_posts/` (**new**); `pyproject.toml` (extra `posts`, script, `[tool.strata-db.apps.posts]`), `scripts/install.sh` (extra).
- `src/strata_takeout/unified/view.py`: parts `posts` and `youtube` in `messages_all` and `my_writing`. YouTube's are the account's comments (`comment`), live-chat lines (`chat`) and its own uploads' descriptions (`post`); `source_id` is `comment:`/`chat:`/`video:` + account + `:` + id, since those ids are strings.
- `systemd/takeout-posts.service` (**new**), started by `OnSuccess=` of `takeout-inbox` and `takeout-extract`; values from a drop-in.
- `tests/unit/test_posts.py` (**new**): the readers, per-source idempotent sync, both view parts on a throwaway Postgres; synthetic data only.
- `docs/posts.md` (**new**), `docs/unified.md`, `AGENTS.md`.

## 2026-11-28

**Move from omarchy-db to strata_python.db (branch `claude/project-thread-gtobw2`)**
Every app is to be on one database library, so the pool limits and timeouts of strata-python PR #97 cover takeout too. Takeout owns eleven schemas in one repo, which strata_python.db could not declare, so strata-python PR #99 (merged) added `[tool.strata-db.apps.NAME]`, `strata-db -p` and the `db_app` marker first; `uv.lock` pins strata-python main after #99, which has 0.2.28's bounded pools (#97). The tables, schemas and Alembic version tables do not change, so no migration runs; the deployed units need `STRATA_DB_DATABASE` in their drop-in.
- `pyproject.toml`: `[tool.omarchy-db]` and its `apps.*` tables are now `[tool.strata-db]`; the extras and the dev group depend on `strata-python[db]` instead of `omarchy-db`; the `omarchy-db` source is removed. `uv.lock`: omarchy-db removed, strata-python moved to main after #99.
- `src/strata_takeout/*/models.py`: `Base` written out as a class with strata_python.db's `NAMING_CONVENTION` (ty cannot subclass the result of `make_base()`); `youtube/models.py` writes its `account` key column out instead of calling `_acct()`, which ty read as a default value.
- `src/strata_takeout/*/cli.py`: imports from `strata_python.db`, `doctor` checks it, sessions without `begin()` and a commit at the end.
- `src/strata_takeout/transactions.py` (**new**): `release(session)`, which ends the read transaction before slow work. `iphone/ingest.py` and `whatsapp/ingest.py` release before decrypting a backup, `gmail/ingest.py` before readpst (and `load` reads the first item before it deletes anything), `pim/ingest.py` before readpst, and `gmail/embed.py` and `whatsapp/windows.py` commit before each call to strata-models. Under strata-python 0.2.28, a transaction held across any of these would be ended by its 2-minute idle timeout.
- `src/strata_takeout/vectors.py`: removed; `gmail/models.py`, `gmail/embed.py`, `whatsapp/models.py`, `whatsapp/windows.py` and the two embedding migrations use `strata_python.db.vectors` (the same types and SQL, as its docstring said it would).
- `systemd/*.service`: `STRATA_DB_LIVE=1` instead of `OMARCHY_DB_LIVE=1`; the comment says `STRATA_DB_DATABASE` comes from the drop-in.
- `tests/unit/*`: imports from `strata_python.db`. `test_embeddings.py`, `test_iphone.py`, `test_whatsapp.py` and `test_pst.py` check that the service, the decryption and readpst run outside a transaction.
- `AGENTS.md`, `docs/*.md`, `scripts/install.sh`: `strata-db` instead of `dbtool`, `STRATA_DB_LIVE`, and a rule about transactions around slow work. `scripts/install.sh` still installs omarchy-db for strata-filecat, which has not moved yet.
- Not changed: loads that stream a file into the database (sms, mbox, facebook, ...) still replace an account's rows in one transaction. They write every batch, so they are not idle; only a statement over 2 minutes would be stopped.

**Contacts and calendars from every source in one schema `pim` (`strata-takeout-pim`), and `unified.contacts_all` / `unified.events_all`**
vCard and iCalendar files (Google Takeout `Contacts/` and `Calendar/`) and Outlook PSTs (through `readpst -cv`) load into `contacts`, `contact_values`, `calendars`, `events` and `event_attendees`, each row keeping its source text in `raw`; group folders of a Takeout are categories of one person, not copies. The two views list `pim` and the `iphone` schema's native contacts and calendar items side by side. Install extra `[pim]`, `migrations_pim/`, `docs/pim.md`.

**claude.ai data export: `strata-takeout-claude` (schema `claude`), and its parts of the unified views**
`sync ACCOUNT FOLDER` loads an unpacked claude.ai export: chats (`conversations.json`), design chats (`design_chats/`) and Claude Code project threads (`claude_code_cloud/channels/`) as `conversations` and `messages` (role human/assistant/agent/notice, `by_owner` from the one account in `users.json`, text as exported, the whole record in `raw`). Idempotent by the files' size and mtime; a change replaces the account's rows. `unified.messages_all` gains platform `claude` (every turn) and `unified.my_writing` the owner's turns as kind `prompt`. Unit `takeout-claude.service`, started by the inbox unit; `migrations_claude/`, extra `[claude]`, `docs/claude.md`.

**Cross-platform view `unified.my_writing`: what the owner wrote, mail and chat together**
One row per mail, chat line, post or comment by the owner across `gmail`, `whatsapp`, `iphone`, `sms`, `facebook`, `instagram` and `googlechat`: `kind` (email/chat/post/comment), `detail`, a `work` flag, time, conversation, recipients/subject/`in_reply_to` for mail, `text` as stored and `source_id`. Who the owner is lives in the new table `unified.identities` (addresses and names per platform, optionally marked work), loaded from a job-supplied file by `strata-takeout-unified build --identities FILE`; WhatsApp and iMessage use `from_me`. Mail is one row per Message-ID across accounts (Outlook copies of Gmail mail count once), drafts and name-only Froms not labelled sent are left out, and so are rows without text. Migration `3f1d9c2a7b40`; `docs/unified.md`.

**SMS and MMS phone backups: `strata-takeout-sms` (schema `sms`)**
`sync ACCOUNT FOLDER [--media-dir DIR]` loads every backup file under a folder: SMS Backup & Restore XML (SMS and MMS, media inline), and the older phone formats (`SMSArchive.dat` records, `SMS.dat` raw PDUs, decoded in `sms/pdu.py`). Files are recognised by content. Cumulative backups repeat each other, so each message is kept once (hash of address, second, direction and content); MMS files are written under `--media-dir` (relative `parts.path`) for filecat. An unchanged set of files is skipped. New part `sms` in `unified.messages_all` (conversation = the other party's number, name = what the backup app had resolved). New app `sms` (`migrations_sms/`, extra `[sms]`), `docs/sms.md`, `systemd/takeout-sms.{service,timer}`; synthetic-fixture tests.

**PST: header-only shells replaced by count, store directory stripped by name**
Follow-up to the libpff recovery: a `readpst` shell keeps no usable subject (and a display name before `MAILER-DAEMON`), so shells are now dropped per folder as many as libpff recovered; the store directory is recognised by being named like the PST file, so a message stored in the store itself no longer leaves the store name in every folder path (and every system label such as `sent`) of that PST.

**PST: header-only messages keep their sender, date and Message-ID (optional extra `[pst]`)**
An Outlook IMAP-account cache holds only the headers of mail it never downloaded; `readpst` wrote those as bodiless `MAILER-DAEMON` shells with no date, which the loader marked as automated senders. With `libpff-python` installed (`pip install strata-takeout[pst]`) `gmail/pst.py` reads the headers from the named property they live in, drops the matching shell and loads the real header block (offsets above 5,000,000 within the folder's range). Without the extra nothing changes.

**Cross-platform view `unified.emails_all`**
Second view in the `unified` app, beside `messages_all`: every mail source (Gmail mbox, gmvault backup, Outlook `.pst`, any account) of the `gmail` schema as one list, with `account` and `account_label`, `source`, thread, Message-ID, `at`, `sender` (name, else address), from/to/cc, subject, labels, `body_text` (kept messages), `has_attachment`/`n_attachments`, tier and classifier label, and `source_id` to join back to `gmail.messages`. Nothing is copied. `strata-takeout-unified build` creates both views; with no `gmail` schema the view is empty. Migration `8d41f0a2b6e7`; `docs/unified.md`.

## 2026-11-27

**Gmail loader: Outlook `.pst` files as a source (`source = pst`)**
`ingest`/`sync` take a `.pst` file: `readpst` exports it (also past folders other readers call damaged), every message becomes a row like an mbox message (labels = folder path plus the standard system label; undated messages fall back to their topmost `Received:` time), so the verdicts/classifier and embedding steps work unchanged. One account per file. New settings `gmail_readpst`, `gmail_workdir`, option `--workdir`. `gmail/pst.py`; tests with a fake `readpst`. See `docs/gmail.md`.

**Cross-platform view `unified.messages_all` (`strata-takeout-unified build`)**
A plain Postgres view (`security_invoker`) over `whatsapp`, `facebook`, `instagram` and `googlechat`: platform, source, account, conversation id and name, sender, `at`, text, kind, `has_attachment` and `source_id` to join back to the platform's own row. Nothing is copied; the platform tables stay the full-fidelity source. It covers the platform schemas that exist when it is built, so `build` is rerun after a new platform is first loaded. New app `unified` (`migrations_unified/`, `engine = "postgres"`, install extra `[unified]`), `docs/unified.md`; tests on a throwaway Postgres with synthetic rows for every platform.

**Gmail: keep a whole account (`--keep-all`, setting `gmail_keep_all`); gmvault zips and unzipped months read together**
For a mailbox with no junk worth sorting out, every message keeps its body and attachments (reason `keep-all`; part of the load's version, so toggling reloads). A gmvault backup with both month zips and unzipped month folders reads both, a Gmail id found twice counting once (review finding).

**Google Chat / Hangouts: Takeout groups, old Gmail chat logs and gmvault backups into schema `googlechat` (`strata-takeout-googlechat`)**
One schema for every Google chat export, each source kept whole: `conversations` (the group's `info` JSON), `members`, `messages` (typed sender/time/text plus the complete source message in `raw`) and `attachments` (original and export names, matched file with size and SHA-256, `status` present | missing | orphan, `match` exact | unquoted | sequence | shared). Takeout `Groups/*/messages.json` is read with its media matched back to messages (the export's duplicate `name(n).ext` and `?`-in-name quirks); chat-log mails labelled Chat in a Gmail mbox, and the same mails in a gmvault tree, become per-line messages from their XML time stamps (falling back to the mail date, then the mbox separator date). Unit `takeout-googlechat.service` is started by the extract and inbox units; `migrations_googlechat/`, install extra `[googlechat]`, `docs/googlechat.md`.

**Gmail: undated messages take the mbox separator's date**
Messages without a `Date` header (Gmail's old chat logs have none) used to load with `at` empty; `parse.when()` now falls back to the date on the mbox `From ` separator line (UTC when it has no zone). A header always wins. `rules.RULES` moved to `r5`, so the next `sync` reloads an unchanged mbox and backfills `at` (idempotent after that).

**Gmail: a gmvault backup is a source for the loader**
`ingest`/`sync` detect a gmvault backup (`db/YYYY-MM.zip` with `.eml`/`.meta` pairs, or unzipped) and load it as source `gmvault` (offset = Gmail id): IMAP labels and flags become the rules' label names, `internal_date` dates a message with no `Date`, a repeated `Message-ID` is dropped, `gmvault-chats` items are skipped. `gmail/gmvault.py`; tests with synthetic month zips. See `docs/gmail.md`.

**Search by meaning: embeddings of kept Gmail bodies and WhatsApp conversation windows (`embed`, `search`)**
Both loaders can embed what they keep through a strata-models service (role `text-embed`, bge-m3, found by `STRATA_MODELS_URL`; extras `[gmail]` and `[whatsapp]` now include `strata-models-client`).
- Gmail: `chunks` (pgvector, HNSW; offsets into the body), `messages.embedded`; `strata-takeout-gmail embed|search`, `sync|ingest --embed`; sync also takes the verdicts file from setting `gmail_verdicts`. Junk is never embedded.
- WhatsApp: `windows` (30-minute-gap conversation windows with the same kind of vector, no phone numbers in the embedded text); rebuilt after each load, unchanged windows keep their vector; `embed|search`, `--embed`.
- `src/strata_takeout/embedding.py` (chunking, the service call) and `vectors.py` (a small copy of `strata_python.db.vectors`: the repo is still on `omarchy-db`, whose test fixtures clash with the newer strata-python's database plugin).
- Migrations `migrations_gmail/…chunks…`, `migrations_whatsapp/…windows…`; tests with a fake client, also run on Postgres (`pytest --pg`).

**Instagram: an export tree into the shared database (`strata-takeout-instagram`)**
Schema `instagram` (the Facebook tables plus `follows`; `migrations_instagram/`, `[tool.omarchy-db.apps.instagram]`, install extra `[instagram]`, unit `systemd/takeout-instagram.service` started by `OnSuccess=` of the inbox and extract units). Direct messages, own posts, archived posts and comments are `messages` with a `kind` and an `audience`; likes and message reactions, attachments (path, size, SHA-256) and followers/following are their own tables. The loader and parsing helpers are shared with `strata_takeout.facebook` (the loader now takes the models module and a reader). See `docs/instagram.md`.

**Facebook: an export tree into the shared database (`strata-takeout-facebook`)**
Schema `facebook` (`accounts`, `sources`, `threads`, `members`, `messages`, `reactions`, `attachments`; `migrations_facebook/`, `[tool.omarchy-db.apps.facebook]`, install extra `[facebook]`, unit `systemd/takeout-facebook.service` started by `OnSuccess=` of the inbox and extract units). Chat lines, posts and comments are all `messages` with a `kind` and an `audience`; reactions and attachments (path relative to the tree, size, SHA-256) are their own tables; the latin-1-read-as-UTF-8 garbling of every string is undone. Idempotent by a fingerprint of the JSON files. See `docs/facebook.md`.

**Inbox: archive names with spaces reach filecat as one argument**
`run_cmd` split command strings on whitespace, so `filecat ingest-archive` got `All Data Categories.1.zip` as four arguments, failed, and left the archive uncatalogued (extraction was unaffected). Strings are now split like a shell and the platform and path arguments are quoted.

**Gmail: a verdict can carry its own `keep` decision (rules r4)**
`{"offset", "keep", "label", ...}`: when `keep` is present it decides whether an `other` message is promoted, else the label does as before. Rules never lose what they keep.

## 2026-11-26

**Gmail: an attached message is an attachment, not part of the body**
A forwarded email attached as `.eml` (`message/rfc822`) used to be entered by the parser, merging its text into the outer body and recording no attachment. `gmail/parse.py` now treats it as one leaf and stores its bytes as the attachment.

**Gmail: a Takeout mbox into the shared database (`strata-takeout-gmail`)**
Schema `gmail` (`accounts`, `sources`, `messages`, `attachments`; `migrations_gmail/`, `[tool.omarchy-db.apps.gmail]`, install extra `[gmail]`). Every message is loaded as metadata; messages the rules pick (sent, and personal received) also keep their body text and attachments (written content-addressed under a folder the job passes). Idempotent: unchanged mbox and rule set are skipped, a changed one replaces its rows. See `docs/gmail.md`.

**WhatsApp: media found by content hash, installed by `scripts/install.sh`**
A message whose file name matches nothing in the media folders is now looked up by the backup's own SHA-256 (`media_hash`, base64) among the files of the same size, so renamed or moved files (and files in subfolders such as chat-export folders) link up. Only candidates of the right size are hashed. The media fingerprint now covers file sizes too. `scripts/install.sh` installs the `[whatsapp]` extra and links `strata-takeout-whatsapp` into `~/.local/bin`.

**WhatsApp: a decrypted Android backup into the shared database (`strata-takeout-whatsapp`)**
First WhatsApp source: the old-format `msgstore.db` (+ `wa.db`) of a decrypted Android backup. See `docs/whatsapp.md`.

- `src/strata_takeout/whatsapp/`: models (schema `whatsapp`: `accounts`, `sources`, `chats`, `contacts`, `participants`, `messages`), a tolerant read-only parser (a missing column reads as NULL; `media_wa_type` is TEXT in old files; junk sizes and times become NULL), and an idempotent loader (fingerprint in `sources`, replace per (account, source) in one transaction; media found by basename under the configured folders, and newly added media triggers a reload). CLI `strata-takeout-whatsapp sync|ingest|doctor|set`; accounts and media folders come from settings, never defaults. Install extra `[whatsapp]`.
- `migrations_whatsapp/`, `[tool.omarchy-db.apps.whatsapp]`: the second schema of this repo, which needs the database library's multi-app support (needs [database PR 15](https://github.com/jburnhams/database/pull/15), merged).
- Not loaded yet: chat exports (`_chat.txt`), the new-format `message` table, call log, quotes and receipts, the iOS backup.

## 2026-11-15

**Google Photos sidecars give filecat the people in each photo (branch `sidecar-labels`).** Pairs with strata-filecat's file labels (`filecat labels`): the `takeout` profile now says which files can carry labels and reads them.

- `src/strata_takeout/sidecar.py`: **new**. `candidates(name)` lists the sidecar names Google may have used (cut at 46 characters before `.json`, `name(1).jpg` -> `name.jpg.supplemental-metadata(1).json`, `-edited` copies use the original's sidecar, older `<file>.json`); `find`, `people`.
- `profile.py`: `Takeout.label_exts` (image extensions) and `Takeout.labels(rel)` -> `[("person", name)]` or None when there is no sidecar.
- Tests: `tests/unit/test_sidecar.py` (synthetic files only), including a long-named duplicate whose truncated literal name would otherwise pick up the original's sidecar.

## 2026-11-10

**Move to uv, ruff, pyright and the shared strata-python gate (branch `claude/project-thread-iw7199`)**
Jonathan asked for every Python project to use the same tooling as [python-app-template](https://github.com/jburnhams/python-app-template): uv, ruff with `ruff format`, pyright and ty, one `scripts/check` gate, and dependencies kept current. Behaviour of the program is unchanged.

- `pyproject.toml`, `uv.lock`: hatchling instead of setuptools (entry points and the `filecat.profiles` group are unchanged); a `dev` group (pytest tooling, ruff, pyright, ty, strata-python for its gate); ruff `E,F,I,B,UP,SIM,RUF,C4,PT,S,TID` with `pytest.importorskip` banned, line length 120 (was 400), pyright strict ratchet starting at `__init__.py`, ty, coverage floor 70 (73% measured with bsdtar installed). `requirements-test.txt`: **removed**. `scripts/check`: **new**.
- `build/`: the setuptools build output (`build/lib/...`) was tracked by mistake; **removed** from git and ignored.
- `src/`, `tests/`: `ruff format` and import sorting (mechanical). `inbox.py`: `noqa: S108` on the `/tmp` fallback for the lock file (only used when `XDG_RUNTIME_DIR` is unset). `tests/unit/test_manifest.py`: the stub HTTP handlers' `log_message` takes the base class's `(format, *args)`.
- `.github/workflows/unit.yml`: uv, current action versions, bsdtar installed, the gate once on 3.13, unit and integration tests with coverage on 3.11-3.13. `upgrade-strata-python.yml`: **new**, weekly PR that moves the library pin after the gate (it installs bsdtar first, as `unit.yml` does). `.github/dependabot.yml`: ecosystem `uv` instead of `pip`.
- `README.md`, `AGENTS.md`: commands for uv. `scripts/install.sh` already used uv and is unchanged.
- Still skipped on a machine without `bsdtar` (22 tests, with a reason; CI installs it): making a missing tool fail instead of skip is a follow-up.
