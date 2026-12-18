"""strata-takeout-merge pair: match each photo kept by `merge` with its metadata file, by when it was taken, and name them together.

`merge` keeps two different photos that share a path as `name~<crc>.ext` and the metadata files of different items as `name.supplemental-metadata~<id>.json`,
because the two kinds arrive in different archives and nothing in a name says which belongs to which. Once every archive of an export has been merged the
pairs can be found: the sidecar's `photoTakenTime` (UTC) is the photo's own EXIF capture date, equal to the second up to the camera's time zone
(`capture.offset_matches`). A matched sidecar is renamed to the standard name for its photo (`name~<crc>.ext.supplemental-metadata.json`), where
`sidecar.find` and the filecat profile look for it; the rest stay as they are.

Only a photo that has no sidecar of its own and a sidecar that no photo has claimed are considered, one name at a time. A pair needs one clear match both
ways. A photo with no readable capture time (not a JPEG, or no EXIF) is paired only by elimination: the last one left for the last sidecar, unless both
have a time and the times disagree. Anything else stays unpaired and is listed.

    strata-takeout-merge pair DEST [--under SUBDIR] [--map FILE] [--report FILE] [--dry-run]
"""

import os
import re
from collections import Counter, defaultdict
from collections.abc import Iterator

from . import capture
from . import sidecar as gp
from .merge import CRC_RE, NAME_LIMIT, SIDE_VARIANT_RE, blen, split_ext

CRC_STEM_RE = re.compile(r"^(?P<stem>.+)~(?P<crc>[0-9a-f]{8})$")


def media_base(name: str) -> str:
    """`IMG~1a2b3c4d.JPG` -> `IMG.JPG`: the name every kept version of a photo shares."""
    stem, ext = split_ext(name)
    m = CRC_STEM_RE.match(stem)
    return m.group("stem") + ext if m and CRC_RE.match(m.group("crc")) else name


def sidecar_info(name: str) -> tuple[str, str, bool] | None:
    """(media name it describes, its middle part, whether it is an id variant) for a metadata file name, or None for any other file."""
    m = SIDE_VARIANT_RE.match(name)
    probe = m.group("base") + ".json" if m else name
    media = gp.media_of(probe)
    if media is None:
        return None
    return media, probe[: -len(".json")].rpartition(".")[2], m is not None


def standard_sidecar(media: str, infix: str) -> str:
    """`<media>.supplemental-metadata.json`, the middle part cut (as Google does) if the name would pass the limit."""
    while True:
        name = f"{media}.{infix}.json"
        if blen(name) <= NAME_LIMIT or len(infix) <= 1:
            return name
        infix = infix[:-1]


def pair_folder(folder: str, names: list[str], report: list[str]) -> tuple[list[tuple[str, str]], Counter[str]]:
    """The renames ((old name, new name) of sidecars) that pair the photos and metadata files of one folder, and the counts."""
    stats: Counter[str] = Counter()
    present = set(names)
    free: dict[str, list[str]] = defaultdict(list)  # media base name -> sidecars no photo has claimed
    for n in names:
        info = sidecar_info(n)
        if info is None:
            continue
        media, _infix, is_variant = info
        if not is_variant and media in present:  # named after a photo that is here: already a pair
            continue
        free[media_base(media)].append(n)
    needs: dict[str, list[str]] = defaultdict(list)  # media base name -> photos without a sidecar of their own
    for n in names:
        if gp.is_item(n) and gp.media_of(n) is None and not any(c in present for c in gp.candidates(n)):
            needs[media_base(n)].append(n)
    renames: list[tuple[str, str]] = []
    for base in sorted(set(needs) & set(free)):
        photos, sidecars = sorted(needs[base]), sorted(free[base])
        taken = {s: gp.taken(os.path.join(folder, s)) for s in sidecars}
        shot = {p: capture.taken(os.path.join(folder, p)) for p in photos}
        edges = {
            p: [
                s
                for s in sidecars
                if shot[p] is not None and taken[s] is not None and capture.offset_matches(shot[p] or 0, taken[s] or 0)
            ]
            for p in photos
        }
        matched: dict[str, str] = {}
        for p, ss in edges.items():
            if len(ss) == 1 and sum(ss[0] in e for e in edges.values()) == 1:
                matched[p] = ss[0]
        left_p = [p for p in photos if p not in matched]
        left_s = [s for s in sidecars if s not in matched.values()]
        if len(left_p) == 1 and len(left_s) == 1:  # by elimination, unless both have a time and they disagree
            p, s = left_p[0], left_s[0]
            if shot[p] is None or taken[s] is None:
                matched[p] = s
                stats["paired_by_elimination"] += 1
        for p, s in matched.items():
            info = sidecar_info(s)
            infix = info[1] if info else "supplemental-metadata"
            renames.append((s, standard_sidecar(p, infix)))
            stats["paired"] += 1
        for p in photos:
            if p not in matched:
                stats["unpaired_photos"] += 1
                report.append(os.path.join(folder, p))
        for s in sidecars:
            if s not in matched.values():
                stats["unpaired_metadata"] += 1
                report.append(os.path.join(folder, s))
    return renames, stats


def folders(root: str) -> Iterator[tuple[str, list[str]]]:
    """Folders under `root` that hold a kept variant (a name with `~` before an 8-hex checksum or a Google id)."""
    for dirpath, _dirs, files in os.walk(root):
        if any("~" in f and (gp.is_item(f) or f.endswith(".json")) for f in files):
            yield dirpath, files


def pair_tree(
    dest: str,
    under: str = "",
    map_file: str | None = None,
    report_file: str | None = None,
    dry_run: bool = False,
) -> Counter[str]:
    dest = os.path.abspath(dest)
    total: Counter[str] = Counter()
    report: list[str] = []
    mapped: list[tuple[str, str, str]] = []
    for folder, files in folders(os.path.join(dest, under) if under else dest):
        renames, stats = pair_folder(folder, files, report)
        total.update(stats)
        for old, new in renames:
            a, b = os.path.join(folder, old), os.path.join(folder, new)
            if os.path.lexists(b):
                total["target_taken"] += 1
                report.append(b)
                continue
            if not dry_run:
                os.rename(a, b)
            mapped.append(("pair", os.path.relpath(a, dest), os.path.relpath(b, dest)))
    if mapped and map_file and not dry_run:
        with open(map_file, "a", encoding="utf-8", errors="surrogateescape") as f:
            for r in mapped:
                f.write("\t".join(r) + "\n")
    if report_file and report:
        with open(report_file, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write("\n".join(os.path.relpath(r, dest) for r in report) + "\n")
    return total
