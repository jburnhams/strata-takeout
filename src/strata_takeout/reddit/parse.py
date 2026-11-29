"""Read the CSV files of a Reddit data export into plain dicts for the `reddit` schema. Only what is the owner's own writing, voting and lists is read;
the account's private settings (IP logs, birth date, inferred age and gender, ad preferences, linked identities, payments) are never opened, and the `ip`
column of the content files is dropped before anything is kept."""

import csv
import json
import re
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# every file that is read (the fingerprint covers exactly these)
READ = (
    "comments.csv", "posts.csv", "messages_archive.csv", "chat_history.csv", "comment_votes.csv", "post_votes.csv",
    "poll_votes.csv", "saved_posts.csv", "saved_comments.csv", "hidden_posts.csv", "subscribed_subreddits.csv", "statistics.csv",
)  # fmt: skip
DROP = {"ip"}  # never stored, not even in `raw`

csv.field_size_limit(sys.maxsize)


def find(folder: str | Path) -> Path | None:
    """The folder holding the export's CSV files: the given one, or its only subfolder that does."""
    root = Path(folder)
    for d in [root, *sorted(p for p in root.glob("*") if p.is_dir())] if root.is_dir() else []:
        if (d / "comments.csv").is_file() or (d / "posts.csv").is_file() or (d / "chat_history.csv").is_file():
            return d
    return None


def files(root: Path) -> list[Path]:
    return [root / n for n in READ if (root / n).is_file()]


def rows(path: Path) -> Iterator[dict[str, str]]:
    if not path.is_file():
        return
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            yield {k: (v or "") for k, v in r.items() if k and k not in DROP}


def when(s: str | None) -> datetime | None:
    """`2026-10-17 08:29:25 UTC`, an ISO stamp or a bare date, as UTC."""
    if not s or not s.strip():
        return None
    t = s.strip().removesuffix(" UTC").removesuffix("Z").replace("T", " ")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return None
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def user(name: str | None) -> str | None:
    """`/u/Name`, `u/Name` and `Name` are one author; empty stays None."""
    n = re.sub(r"^/?u/", "", (name or "").strip())
    return n or None


def username(root: Path) -> str | None:
    for r in rows(root / "statistics.csv"):
        if r.get("statistic", "").strip().lower() == "account name":
            return user(r.get("value"))
    return None


def post_id(link: str | None) -> str | None:
    """The post a comment belongs to, as the bare id a post row uses (`/r/a/comments/p1/title` -> `p1`), so a post and its replies share a conversation."""
    m = re.search(r"/comments/([^/?#]+)", link or "")
    return m.group(1) if m else (link or None)


def _raw(r: dict[str, str]) -> str:
    return json.dumps(r, ensure_ascii=False, sort_keys=True)


def _same(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.lower() == b.lower())


def messages(root: Path, me: str | None) -> Iterator[dict[str, Any]]:
    for r in rows(root / "comments.csv"):
        yield dict(
            kind="comment", ext_id=r["id"], audience="subreddit", at=when(r.get("date")), by_owner=True, author=me,
            subreddit=r.get("subreddit") or None, conversation_id=post_id(r.get("link")), conversation_name=r.get("subreddit") or None,
            body=r.get("body") or None, permalink=r.get("permalink") or None, parent_ext_id=r.get("parent") or None, raw=_raw(r),
        )  # fmt: skip
    for r in rows(root / "posts.csv"):
        yield dict(
            kind="post", ext_id=r["id"], audience="subreddit", at=when(r.get("date")), by_owner=True, author=me,
            subreddit=r.get("subreddit") or None, conversation_id=r["id"], conversation_name=r.get("subreddit") or None,
            title=r.get("title") or None, body=r.get("body") or None, url=r.get("url") or None,
            permalink=r.get("permalink") or None, raw=_raw(r),
        )  # fmt: skip
    for r in rows(root / "messages_archive.csv"):
        sender, to = user(r.get("from")), user(r.get("to"))
        yield dict(
            kind="dm", ext_id=r["id"], audience="private", at=when(r.get("date")),
            by_owner=_same(sender, me), author=sender, recipient=to, conversation_id=r.get("thread_id") or r["id"],
            conversation_name=r.get("subject") or None, title=r.get("subject") or None, body=r.get("body") or None,
            permalink=r.get("permalink") or None, raw=_raw(r),
        )  # fmt: skip
    for r in rows(root / "chat_history.csv"):
        sender = user(r.get("username"))
        yield dict(
            kind="chat", ext_id=r["message_id"], audience="private", at=when(r.get("created_at")),
            by_owner=_same(sender, me), author=sender, subreddit=r.get("subreddit") or None,
            conversation_id=r.get("channel_url") or None, conversation_name=r.get("channel_name") or None,
            body=r.get("message") or None, parent_ext_id=r.get("thread_parent_message_id") or None, raw=_raw(r),
        )  # fmt: skip


def votes(root: Path) -> Iterator[dict[str, Any]]:
    for kind, name in (("comment", "comment_votes.csv"), ("post", "post_votes.csv")):
        for r in rows(root / name):
            yield dict(
                kind=kind,
                ref=r["id"],
                direction=r.get("direction") or None,
                permalink=r.get("permalink") or None,
                raw=None,
            )
    for r in rows(root / "poll_votes.csv"):
        yield dict(kind="poll", ref=r["post_id"], direction=None, permalink=None, raw=_raw(r))


def collections(root: Path) -> Iterator[dict[str, Any]]:
    for kind, name in (
        ("saved_post", "saved_posts.csv"),
        ("saved_comment", "saved_comments.csv"),
        ("hidden_post", "hidden_posts.csv"),
    ):
        for r in rows(root / name):
            link = r.get("permalink") or ""
            m = re.search(r"/r/([^/]+)/", link)
            yield dict(kind=kind, ref=r.get("id") or None, permalink=link or None, subreddit=m.group(1) if m else None)
    for r in rows(root / "subscribed_subreddits.csv"):
        yield dict(kind="subscribed_subreddit", ref=None, permalink=None, subreddit=r.get("subreddit") or None)
