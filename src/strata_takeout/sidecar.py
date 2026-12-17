"""Google Photos sidecars: `<media file>.supplemental-metadata.json` next to each photo or video in a Takeout.

Google's naming quirks, all seen in real exports: the sidecar name is cut when it gets long (`.supplemental-met.json`:
the part before `.json` is at most 46 characters), a second file with the same name is `name(1).jpg` while its
sidecar is `name.jpg.supplemental-metadata(1).json`, an edited copy `name-edited.jpg` has no sidecar of its own (it
uses the original's), and older exports used `<media file>.json`. `candidates` lists the sidecar names to try, most
likely first; `people` reads the names of the people Google lists in one.
"""

import json
import os
import re

SUFFIX = ".supplemental-metadata"
CUT = 46  # longest sidecar name before the final ".json" that Google writes
MEDIA = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif", ".avif")
# Every photo or video extension: items like these are never edited in place, so two different files under one name are two items.
ITEMS = frozenset(
    MEDIA
    + (".jpe", ".dng", ".raw", ".arw", ".cr2", ".cr3", ".nef", ".orf", ".rw2")
    + (".mp4", ".mov", ".m4v", ".3gp", ".3g2", ".avi", ".mkv", ".webm", ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv")
)
ID_RE = re.compile(
    r"^[A-Za-z0-9_-]{16,128}$"
)  # Google ids are 44 characters ("AF1Qip" and 38 more); `paths.shorten`'s 10 hex digits are not one


def candidates(name):
    """Sidecar file names that may belong to the media file `name`, most likely first.

    A numbered duplicate (`name(1).jpg`) tries the duplicate-aware names (`name.jpg.supplemental-metadata(1).json`) before
    the literal ones: a literal name that gets cut at 46 characters loses its `(1)` and would then be the original's sidecar."""
    base, ext = os.path.splitext(name)
    m = re.fullmatch(r"(.*)(\(\d+\))", base)
    variants = ([(m.group(1), ext, m.group(2))] if m else []) + [(base, ext, "")]  # (stem, ext, duplicate suffix "(1)")
    for stem, e, dup in list(variants):
        m = re.fullmatch(
            r"(.*)-edit(?:ed?)?", stem
        )  # an edited copy uses the original's sidecar; Google may cut the name
        if m:
            variants.append((m.group(1), e, dup))
    out = []
    for stem, e, dup in variants:
        media = stem + e
        full = media + SUFFIX
        for cut in dict.fromkeys((full, full[:CUT])):
            out += [cut + dup + ".json", cut[:CUT] + dup + ".json"]
        out += [media + dup + ".json", (media + dup)[:CUT] + ".json"]
    return list(dict.fromkeys(out))


def find(directory, name):
    """Path of the sidecar of `name` in `directory`, or None (a few stat calls: no directory listing per photo)."""
    for c in candidates(name):
        path = os.path.join(directory, c)
        if os.path.isfile(path):
            return path
    return None


def people(path):
    """Names of the people listed in a sidecar (empty when it lists none); ValueError on malformed JSON."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("sidecar is not an object")
    return [p["name"] for p in data.get("people") or () if isinstance(p, dict) and p.get("name")]


def is_item(name):
    """True for a photo or video file name."""
    return os.path.splitext(name)[1].lower() in ITEMS


def media_of(name):
    """The media file name a sidecar file name describes, or None when `name` is not one in this naming.

    The reverse of `candidates`, for a name that still shows its `.supplemental-metadata` part (any non-empty start of it: Google cuts it). The duplicate
    counter moves behind that part (`IMG.JPG.supplemental-metadata(1).json` is for `IMG(1).JPG`). A sidecar cut inside the media name itself, or an older
    `<media>.json`, cannot be told from any other json file by its name alone: use `candidates` with the folder's file list for those."""
    if not name.endswith(".json"):
        return None
    body = name[: -len(".json")]
    n = None
    m = re.search(r"\((\d+)\)$", body)
    if m:
        n, body = m.group(1), body[: m.start()]
    base, dot, infix = body.rpartition(".")
    if not dot or not base or not infix or not SUFFIX[1:].startswith(infix):
        return None
    if n is None:
        return base
    stem, ext = os.path.splitext(base)
    if not stem:
        stem, ext = base, ""
    return f"{stem}({n}){ext}"


def _data(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("sidecar is not an object")
    return data


def google_id(path):
    """Google's id for the item a sidecar describes (the end of its `url`), or None when it has none or the file cannot be read."""
    try:
        url = _data(path).get("url")
    except (OSError, ValueError):
        return None
    ident = url.rstrip("/").rsplit("/", 1)[-1] if isinstance(url, str) else ""
    return ident if ID_RE.match(ident) else None


def taken(path):
    """When the photo was taken, seconds since the epoch (UTC), from a sidecar's `photoTakenTime`; None when it has none."""
    try:
        t = _data(path).get("photoTakenTime")
        return int(t["timestamp"]) if isinstance(t, dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
