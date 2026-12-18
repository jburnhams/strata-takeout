"""When a photo was taken, read from the file itself: the EXIF date of a JPEG, standard library only.

Used by `pair` to match a photo with its Google sidecar (`photoTakenTime`): the sidecar says it in UTC, the camera wrote its own clock without a zone, so
the two agree to the second up to a whole number of quarter hours (`offset_matches`). Readers: JPEG (EXIF), HEIC/HEIF (the EXIF item inside the file) and
MP4/MOV (the creation time in the movie header). Anything else (PNG, ...) returns None.
"""

import calendar
import os
import struct

DATE_ORIGINAL, DATE_DIGITIZED, DATE_MODIFIED, EXIF_POINTER = 0x9003, 0x9004, 0x0132, 0x8769
SOI, EOI, SOS, APP1 = 0xD8, 0xD9, 0xDA, 0xE1


def _ifd(tiff: bytes, offset: int, endian: str) -> dict[int, bytes | int]:
    """The ASCII values and the pointer of one TIFF directory: {tag: bytes or an offset}."""
    (count,) = struct.unpack_from(endian + "H", tiff, offset)
    out: dict[int, bytes | int] = {}
    for i in range(count):
        tag, kind, n, value = struct.unpack_from(endian + "HHI4s", tiff, offset + 2 + 12 * i)
        if kind == 2:  # ASCII: inline when it fits in four bytes, else at an offset
            start = struct.unpack(endian + "I", value)[0] if n > 4 else offset + 2 + 12 * i + 8
            out[tag] = tiff[start : start + n].split(b"\0")[0]
        elif kind == 4 and n == 1:  # LONG: the Exif directory pointer
            out[tag] = struct.unpack(endian + "I", value)[0]
    return out


def _tiff_date(tiff: bytes) -> str | None:
    endian = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if endian is None or struct.unpack_from(endian + "H", tiff, 2)[0] != 42:
        return None
    ifd0 = _ifd(tiff, struct.unpack_from(endian + "I", tiff, 4)[0], endian)
    exif = ifd0.get(EXIF_POINTER)
    tags = _ifd(tiff, exif, endian) if isinstance(exif, int) else {}
    for tag, source in ((DATE_ORIGINAL, tags), (DATE_DIGITIZED, tags), (DATE_MODIFIED, ifd0)):
        value = source.get(tag)
        if isinstance(value, bytes) and len(value) >= 19:
            return value[:19].decode("ascii", "replace")
    return None


def jpeg_taken(path: str) -> int | None:
    """The EXIF capture date of a JPEG as seconds since the epoch *as if the camera's clock were UTC*, or None (no EXIF date, or not a JPEG)."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != bytes([0xFF, SOI]):
                return None
            while True:
                head = f.read(4)
                if len(head) < 4 or head[0] != 0xFF:
                    return None
                if head[1] in (EOI, SOS):  # image data starts: no EXIF came before it
                    return None
                size = struct.unpack(">H", head[2:4])[0]
                segment = f.read(size - 2)
                if head[1] == APP1 and segment[:6] == b"Exif\0\0":
                    text = _tiff_date(segment[6:])
                    if text is None:
                        return None
                    d, t = text.split(" ")
                    y, mo, day = (int(x) for x in d.split(":"))
                    h, mi, sec = (int(x) for x in t.split(":"))
                    return calendar.timegm((y, mo, day, h, mi, sec, 0, 0, 0))
    except (OSError, ValueError, struct.error, IndexError):
        return None


def _text_time(text: str) -> int | None:
    try:
        d, t = text.split(" ")
        y, mo, day = (int(x) for x in d.split(":"))
        h, mi, sec = (int(x) for x in t.split(":"))
        return calendar.timegm((y, mo, day, h, mi, sec, 0, 0, 0))
    except ValueError:
        return None


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    """(type, body start, body end) of the ISO base media boxes in data[start:end]."""
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        head = 8
        if size == 1 and pos + 16 <= end:
            (size,) = struct.unpack_from(">Q", data, pos + 8)
            head = 16
        if size == 0:
            size = end - pos
        if size < head:
            return
        yield kind, pos + head, min(pos + size, end)
        pos += size


def _int(data: bytes, pos: int, width: int) -> int:
    return int.from_bytes(data[pos : pos + width], "big") if width else 0


def heic_taken(path: str) -> int | None:
    """The EXIF capture date of a HEIC/HEIF file (its `Exif` item), as for `jpeg_taken`, or None."""
    try:
        with open(path, "rb") as f:
            data = f.read(4 << 20)  # the metadata box is at the start; the picture data is not needed
        meta = next(((a, b) for kind, a, b in _boxes(data) if kind == b"meta"), None)
        if meta is None:
            return None
        inner = meta[0] + 4  # a full box: version and flags
        exif_id = None
        loc: dict[int, tuple[int, int]] = {}
        for kind, a, b in _boxes(data, inner, meta[1]):
            if kind == b"iinf":
                n_at = a + 4
                count = _int(data, n_at, 2 if data[a] == 0 else 4)
                for k2, a2, b2 in _boxes(data, n_at + (2 if data[a] == 0 else 4), b):
                    if k2 == b"infe" and data[a2] >= 2 and count:
                        width = 2 if data[a2] == 2 else 4
                        if data[a2 + 4 + width + 2 : a2 + 4 + width + 6] == b"Exif":
                            exif_id = _int(data, a2 + 4, width)
            elif kind == b"iloc":
                version = data[a]
                off_size, len_size = data[a + 4] >> 4, data[a + 4] & 15
                base_size, index_size = data[a + 5] >> 4, (data[a + 5] & 15) if version in (1, 2) else 0
                pos = a + 6
                count = _int(data, pos, 2 if version < 2 else 4)
                pos += 2 if version < 2 else 4
                for _ in range(count):
                    item = _int(data, pos, 2 if version < 2 else 4)
                    pos += 2 if version < 2 else 4
                    if version in (1, 2):
                        pos += 2  # construction method
                    pos += 2  # data reference index
                    base = _int(data, pos, base_size)
                    pos += base_size
                    extents = _int(data, pos, 2)
                    pos += 2
                    first = None
                    for _e in range(extents):
                        pos += index_size
                        offset, length = _int(data, pos, off_size), _int(data, pos + off_size, len_size)
                        pos += off_size + len_size
                        first = first or (base + offset, length)
                    if first:
                        loc[item] = first
        if exif_id is None or exif_id not in loc:
            return None
        offset, length = loc[exif_id]
        if offset + length > len(data):
            with open(path, "rb") as f:
                f.seek(offset)
                blob = f.read(length)
        else:
            blob = data[offset : offset + length]
        skip = struct.unpack_from(">I", blob, 0)[0]
        text = _tiff_date(blob[4 + skip :])
        return _text_time(text) if text else None
    except (OSError, struct.error, IndexError, ValueError):
        return None


MAC_TO_UNIX = 2082844800  # seconds from 1904-01-01 (the movie header's epoch) to 1970-01-01


def mp4_taken(path: str) -> int | None:
    """The creation time of an MP4/MOV (its `mvhd` box, UTC), or None. Boxes are walked by their sizes, so a large file is not read."""
    try:
        with open(path, "rb") as f:
            pos, size = 0, os.fstat(f.fileno()).st_size
            while pos + 8 <= size:
                f.seek(pos)
                head = f.read(16)
                box, kind = struct.unpack(">I4s", head[:8])
                skip = 8
                if box == 1:
                    (box,) = struct.unpack(">Q", head[8:16])
                    skip = 16
                if box == 0:
                    box = size - pos
                if box < skip:
                    return None
                if kind == b"moov":
                    f.seek(pos + skip)
                    body = f.read(min(box - skip, 1 << 20))
                    for k, a, _b in _boxes(body):
                        if k == b"mvhd":
                            created = _int(body, a + 4, 4) if body[a] == 0 else _int(body, a + 4, 8)
                            return created - MAC_TO_UNIX if created > MAC_TO_UNIX else None
                    return None
                pos += box
    except (OSError, struct.error, IndexError):
        return None
    return None


def taken(path: str) -> int | None:
    """When the file says it was taken (seconds, the camera's clock read as UTC). The format is told by the file's first bytes, not its name
    (a `.HEIC` that Google exported can be a JPEG): JPEG (EXIF), HEIC/HEIF (EXIF item) and MP4/MOV (movie header) are read, anything else is None."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        return None
    if head[:2] == bytes([0xFF, SOI]):
        return jpeg_taken(path)
    if head[4:8] == b"ftyp":
        return (
            heic_taken(path)
            if head[8:12] in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif")
            else mp4_taken(path)
        )
    return None


def offset_matches(camera_clock: int, utc: int, slack: int = 2, max_hours: int = 14) -> bool:
    """True when the two times are the same moment, allowing the camera's clock to be a whole number of quarter hours from UTC (a time zone)."""
    diff = camera_clock - utc
    zone = round(diff / 900) * 900
    return abs(zone) <= max_hours * 3600 and abs(diff - zone) <= slack
