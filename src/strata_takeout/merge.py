"""strata-takeout-merge: put an extracted archive into the export tree without losing different files that share a path.

Google Photos builds a path out of an item's album and file name. A counter (`name(1).jpg`) keeps names apart inside one archive, but a
big export is split into many archives and each numbers its own, so the same path can turn up in several archives for *different* photos
(a camera's file counter rolls over, so one year folder holds several `IMG_0122.JPG`). Extracting every archive straight into one tree
overwrites: the archive extracted last wins and the other photos are silently gone.

A photo and its metadata file (`<name>.supplemental-metadata.json`) are usually in *different* archives of an export, so each kind is judged on
its own, never by its partner:
- a photo or video (`MEDIA_EXTS`) arriving where a different one with the same path already is: items like these never change after they are
  made, so they are two items. Both are kept as `<stem>~<crc32 hex><ext>` (named by their own checksum, the same whatever order the archives
  come in; the file already in the tree is renamed too). The same bytes again are dropped.
- a metadata file arriving where a different one with the same path is: told apart by Google's id, the end of the `url` inside. Different
  ids are two items, kept as `<name without .json>~<id>.json`; the same id (a newer export of the same photo) is the newer one overwriting.
- anything else (documents, text, the other platforms' files): the newer overwrites, as it always did.
Only paths that actually clash are read twice; everything else is a rename into place. Matching each kept photo with its kept metadata file
is a later step (capture time), because it needs both archives to have been merged.

    strata-takeout-merge merge SRC DEST [--archive NAME] [--map FILE] [--dry-run]
        SRC is a folder the archive was extracted into (on the same filesystem as DEST, so files move by rename); removed when done.
    strata-takeout-merge repair ARCHIVE... --dest DEST --stage DIR [--map FILE] [--dry-run]
        for archives that were already extracted the old way: pulls out the entries whose file in DEST is missing or a different size and
        merges those. Selects by size, so a different file of exactly the same size is missed. Safe to repeat. Needs the archives.

Renames are appended to MAP as `archive<TAB>old path<TAB>new path` (the same file `strata-takeout-safe-extract` writes).
"""

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import zipfile
import zlib
from collections import Counter
from collections.abc import Sequence
from typing import TextIO

from .paths import NAME_LIMIT, NESTED, blen, cut, safe_parts
from .placer import FILE_SUFFIX, Placer

INFIX = "supplemental-metadata"
ID_RE = re.compile(
    r"^[A-Za-z0-9_-]{16,128}$"
)  # Google ids are 44 characters; the 10 hex digits `shorten` adds are not an id
CRC_RE = re.compile(r"^[0-9a-f]{8}$")
COUNTER_RE = re.compile(r"\((\d+)\)$")
SIDE_VARIANT_RE = re.compile(
    r"^(?P<base>.+)~(?P<id>[A-Za-z0-9_-]{8,128})\.json$"
)  # an id, or its start when the name is too long
# Photos and videos: a file like this is never edited in place, so a different one under the same name is a different item.
MEDIA_EXTS = frozenset(
    [
        ".jpg",
        ".jpeg",
        ".jpe",
        ".png",
        ".gif",
        ".webp",
        ".heic",
        ".heif",
        ".avif",
        ".tif",
        ".tiff",
        ".bmp",
        ".dng",
        ".raw",
        ".arw",
        ".cr2",
        ".cr3",
        ".nef",
        ".orf",
        ".rw2",
        ".mp4",
        ".mov",
        ".m4v",
        ".3gp",
        ".3g2",
        ".avi",
        ".mkv",
        ".webm",
        ".mts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".wmv",
    ]
)


def split_ext(name: str) -> tuple[str, str]:
    stem, ext = os.path.splitext(name)
    return (name, "") if not stem else (stem, ext)


def is_media(name: str) -> bool:
    return split_ext(name)[1].lower() in MEDIA_EXTS


def sidecar_media(name: str) -> str | None:
    """The media file name a metadata file describes, or None when `name` is not one in Google's naming.

    `IMG.JPG.supplemental-metadata.json` is for `IMG.JPG`. The counter moves behind the cut name: `IMG.JPG.supplemental-metadata(1).json` is for
    `IMG(1).JPG`. Google shortens long names by cutting the middle part (`.supplemental-metad.json`), so any non-empty start of it counts."""
    if not name.endswith(".json"):
        return None
    body = name[: -len(".json")]
    n = None
    m = COUNTER_RE.search(body)
    if m:
        n, body = m.group(1), body[: m.start()]
    base, dot, infix = body.rpartition(".")
    if not dot or not base or not infix or not INFIX.startswith(infix):
        return None
    if n is None:
        return base
    stem, ext = split_ext(base)
    return f"{stem}({n}){ext}"


def read_id(path: str) -> str | None:
    """Google's id for the item a metadata file describes, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    url = data.get("url") if isinstance(data, dict) else None
    if not isinstance(url, str):
        return None
    ident = url.rstrip("/").rsplit("/", 1)[-1]
    return ident if ID_RE.match(ident) else None


def media_variant(media: str, token: str) -> str:
    """`IMG_0122.JPG` + checksum -> `IMG_0122~<crc>.JPG`, the stem cut if the name would pass the limit."""
    stem, ext = split_ext(media)
    tail = f"~{token}{ext}"
    if blen(stem) + blen(tail) > NAME_LIMIT:
        stem = cut(stem, NAME_LIMIT - blen(tail))
    return stem + tail


def side_variant(sidecar: str, ident: str) -> str | None:
    """`IMG.JPG.supplemental-metadata.json` + id -> `IMG.JPG.supplemental-metadata~<id>.json`. If the name would pass the limit the middle
    part is cut like Google does, then the id (at least 8 characters of it). None when even that cannot fit."""
    head, dot, infix = sidecar[: -len(".json")].rpartition(".")
    while True:
        name = f"{head}{dot}{infix}~{ident}.json"
        if blen(name) <= NAME_LIMIT:
            return name
        if len(infix) <= 1:
            break
        infix = infix[:-1]
    room = NAME_LIMIT - blen(f"{head}{dot}{infix}~.json")
    return f"{head}{dot}{infix}~{ident[:room]}.json" if room >= 8 else None


def kept_for(variants: dict[str, str], ident: str) -> str | None:
    """The kept file for this id in `variants` ({id or its start: name}), if there is one."""
    return next((name for token, name in variants.items() if ident.startswith(token)), None)


def media_variants_in(folder: str, media: str) -> dict[str, str]:
    """{checksum: file name} of the `<stem>~<crc><ext>` files an earlier clash left for `media`'s path."""
    stem, ext = split_ext(media)
    found: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for n in os.listdir(folder):
            if n.startswith(stem + "~") and n.endswith(ext) and len(n) > len(stem) + 1 + len(ext):
                token = n[len(stem) + 1 : len(n) - len(ext)]
                if CRC_RE.match(token):
                    found[token] = n
    return found


def side_variants_in(folder: str, sidecar: str) -> dict[str, str]:
    """{id (or its start): file name} of the `<name>~<id>.json` files an earlier clash left for `sidecar`'s path. Matched by the media file
    they describe, not by exact name, because the middle part of the name may have been cut to fit."""
    target = sidecar_media(sidecar)
    found: dict[str, str] = {}
    with contextlib.suppress(OSError):
        for n in os.listdir(folder):
            m = SIDE_VARIANT_RE.match(n)
            if m and target is not None and sidecar_media(m.group("base") + ".json") == target:
                found[m.group("id")] = n
    return found


def crc32_of(path: str) -> int:
    c = 0
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            c = zlib.crc32(block, c)
    return c


def same_bytes(a: str, b: str) -> bool:
    return os.path.getsize(a) == os.path.getsize(b) and crc32_of(a) == crc32_of(b)


class Merger:
    def __init__(
        self,
        dest: str,
        archive: str = "",
        map_file: str | None = None,
        dry_run: bool = False,
        out: TextIO | None = None,
    ) -> None:
        self.dest, self.archive, self.map_file, self.dry_run = os.path.abspath(dest), archive, map_file, dry_run
        self.out = out or sys.stderr
        self.renames: list[tuple[str, str, str]] = []
        self.stats: Counter[str] = Counter()
        self.placer = Placer(self.dest, on_rename=lambda old, new: self.renames.append((self.archive, old, new)))

    def _note(self, old: str, new: str) -> None:
        self.renames.append((self.archive, os.path.relpath(old, self.dest), os.path.relpath(new, self.dest)))

    def _put(self, src: str, path: str) -> None:
        """Move `src` to `path`, replacing what is there. A folder of that name makes the file `<name>~file`, as for any extraction."""
        if self.dry_run:
            return
        self.placer.ensure_dir(os.path.dirname(path))
        if os.path.isdir(path):
            self._note(path, path + FILE_SUFFIX)
            path += FILE_SUFFIX
        try:
            os.replace(src, path)
        except OSError:  # another filesystem: still correct, only slower
            tmp = path + ".merging"
            shutil.copy2(src, tmp)
            os.replace(tmp, path)
            os.remove(src)

    def _rename(self, folder: str, name: str, new_name: str) -> None:
        old, new = os.path.join(folder, name), os.path.join(folder, new_name)
        if not self.dry_run:
            os.replace(old, new)
        self._note(old, new)

    def _drop(self, src: str) -> None:
        if not self.dry_run:
            os.remove(src)

    def media(self, src_dir: str, folder: str, name: str) -> None:
        """A photo or video: a different file under the same name is a different item, so both are kept, named by checksum."""
        src, plain = os.path.join(src_dir, name), os.path.join(folder, name)
        if os.path.isfile(plain):
            if same_bytes(src, plain):
                self.stats["same"] += 1
                self._drop(src)
                return
            old_token, new_token = f"{crc32_of(plain):08x}", f"{crc32_of(src):08x}"
            print(f"two files share {os.path.relpath(plain, self.dest)!r}: both kept, named by checksum", file=self.out)
            self.stats["split"] += 1
            self._rename(folder, name, media_variant(name, old_token))
            target = media_variant(name, new_token)
            self._note(plain, os.path.join(folder, target))
            self._put(src, os.path.join(folder, target))
            return
        variants = media_variants_in(folder, name)
        if variants:  # an earlier clash already split this name
            token = f"{crc32_of(src):08x}"
            if token in variants:
                self.stats["same"] += 1
                self._drop(src)
                return
            self.stats["split"] += 1
            target = media_variant(name, token)
            self._note(plain, os.path.join(folder, target))
            self._put(src, os.path.join(folder, target))
            return
        self.stats["placed"] += 1
        self._put(src, plain)

    def sidecar(self, src_dir: str, folder: str, name: str) -> None:
        """A metadata file: a different id under the same name is a different item (both kept, named by id), the same id is the newer one."""
        src, plain = os.path.join(src_dir, name), os.path.join(folder, name)
        new_id = read_id(src)
        if os.path.isfile(plain):
            if same_bytes(src, plain):
                self.stats["same"] += 1
                self._drop(src)
                return
            old_id = read_id(plain)
            old_name = side_variant(name, old_id) if old_id else None
            new_name = side_variant(name, new_id) if new_id else None
            if new_id and old_id and new_id != old_id and old_name and new_name:
                self.stats["split_metadata"] += 1
                self._rename(folder, name, old_name)
                self._note(plain, os.path.join(folder, new_name))
                self._put(src, os.path.join(folder, new_name))
                return
            self.stats["replaced"] += 1  # the same item again, or no id to tell: the newer wins
            self._put(src, plain)
            return
        variants = side_variants_in(folder, name)
        if variants and new_id:  # an earlier clash already split this name
            new_name = side_variant(name, new_id)
            if new_name:
                kept = kept_for(variants, new_id)
                if kept:
                    self.stats["replaced"] += 1
                    self._put(src, os.path.join(folder, kept))
                else:
                    self.stats["split_metadata"] += 1
                    self._note(plain, os.path.join(folder, new_name))
                    self._put(src, os.path.join(folder, new_name))
                return
        self.stats["placed"] += 1
        self._put(src, plain)

    def plain(self, src_dir: str, folder: str, name: str) -> None:
        """Any other file: placed, an equal one is dropped, a different one is overwritten (the newer wins)."""
        src, dest = os.path.join(src_dir, name), os.path.join(folder, name)
        if os.path.isfile(dest) and same_bytes(src, dest):
            self.stats["same"] += 1
            self._drop(src)
            return
        self.stats["replaced" if os.path.isfile(dest) else "placed"] += 1
        self._put(src, dest)

    def merge(self, src: str) -> Counter[str]:
        src = os.path.abspath(src)
        for dirpath, _dirs, files in sorted(os.walk(src)):
            rel = os.path.relpath(dirpath, src)
            folder = self.dest if rel == "." else os.path.join(self.dest, rel)
            for name in sorted(files):
                if sidecar_media(name) is not None:
                    self.sidecar(dirpath, folder, name)
                elif is_media(name):
                    self.media(dirpath, folder, name)
                else:
                    self.plain(dirpath, folder, name)
        if not self.dry_run:
            shutil.rmtree(src, ignore_errors=True)
        self.flush()
        return self.stats

    def flush(self) -> None:
        if self.renames and self.map_file and not self.dry_run:
            with open(self.map_file, "a", encoding="utf-8", errors="surrogateescape") as f:
                for r in self.renames:
                    f.write("\t".join(r) + "\n")
        self.renames = []


def present(path: str, size: int) -> bool:
    """True when `path` holds a file of this size, or a kept variant of it does: that item is already in the tree."""
    if os.path.isfile(path):
        return os.path.getsize(path) == size
    folder, name = os.path.split(path)
    kept = list(media_variants_in(folder, name).values()) if is_media(name) else []
    if name.endswith(".json"):
        kept += list(side_variants_in(folder, name).values())
    return any(os.path.getsize(os.path.join(folder, v)) == size for v in kept)


def repair(
    archives: Sequence[str],
    dest: str,
    stage: str,
    map_file: str | None = None,
    dry_run: bool = False,
    nested: tuple[str, ...] = NESTED,
    strip: int = 1,
    out: TextIO | None = None,
) -> Counter[str]:
    """Merge the entries of already extracted archives that are missing or a different size in `dest`."""
    out = out or sys.stderr
    total: Counter[str] = Counter()
    os.makedirs(stage, exist_ok=True)
    for arch in archives:
        if not zipfile.is_zipfile(arch):
            print(f"skipped (not a zip): {arch}", file=out)
            continue
        base = os.path.basename(arch)
        work = os.path.join(stage, base + ".repair")
        shutil.rmtree(work, ignore_errors=True)
        picked = 0
        with zipfile.ZipFile(arch) as z:
            for info in z.infolist():
                if info.is_dir():
                    continue
                parts = safe_parts(info.filename, dest, nested, strip)
                if not parts or present(os.path.join(dest, *parts), info.file_size):
                    continue
                target = os.path.join(work, *parts)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with z.open(info) as s, open(target, "wb") as t:
                    shutil.copyfileobj(s, t, 1 << 20)
                picked += 1
        print(f"{base}: {picked} entries differ from {dest}", file=out)
        if picked:
            total.update(Merger(dest, base, map_file, dry_run, out).merge(work))
        shutil.rmtree(work, ignore_errors=True)
    return total


def main(argv: Sequence[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="strata-takeout-merge", description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge", help="merge an extracted folder into the tree")
    m.add_argument("src")
    m.add_argument("dest")
    m.add_argument("--archive", default="", help="archive name for the map file")
    m.add_argument("--map")
    m.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("repair", help="merge what differs for archives extracted the old way")
    r.add_argument("archives", nargs="+")
    r.add_argument("--dest", required=True)
    r.add_argument("--stage", required=True, help="working folder on the same filesystem as dest")
    r.add_argument("--map")
    r.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "merge":
        stats = Merger(a.dest, a.archive, a.map, a.dry_run).merge(a.src)
    else:
        stats = repair(a.archives, a.dest, a.stage, a.map, a.dry_run)
    print(
        f"strata-takeout-merge{' (dry run)' if a.dry_run else ''}: "
        + ", ".join(f"{k} {v}" for k, v in sorted(stats.items())),
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
