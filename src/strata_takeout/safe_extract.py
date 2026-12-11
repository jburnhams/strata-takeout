"""strata-takeout-safe-extract ARCHIVE DEST_DIR [MAP_FILE] [--strip N] [--nested A/B]

Extract a Takeout zip/tar/tgz into DEST_DIR, dropping the leading top-level directory, renaming anything the filesystem would refuse (see
paths.py) and skipping nested earlier exports (Drive/Takeout/), so extraction never fails on names. Every rename is appended to MAP_FILE as
"archive<TAB>original path<TAB>stored path". Exit 1 if any entry still failed. Used by scripts/google/takeout-extract when bsdtar fails
(bsdtar is faster and handles the normal case; it exits 1 on names over 255 bytes). Later archives overwrite earlier ones; links and devices are skipped.
"""

import mmap
import os
import struct
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib

from .paths import NESTED, clean_parts, safe_parts
from .placer import FILE_SUFFIX, Placer  # noqa: F401  (FILE_SUFFIX re-exported)

LOCAL_HEADER = b"PK\x03\x04"


def _mtime(date, tm):
    """A zip entry's DOS date and time as seconds since the epoch."""
    try:
        return time.mktime(
            ((date >> 9) + 1980, (date >> 5) & 0xF, date & 0x1F, tm >> 11, (tm >> 5) & 0x3F, (tm & 0x1F) * 2, 0, 0, -1)
        )
    except (OverflowError, ValueError):
        return None


def salvage(arch, put, err):
    """Entries of a zip whose central directory is missing or cut short (a truncated download), read from their local headers.

    Each complete entry is handed to put(name, fileobj, mtime) and the rest are skipped. Returns (kept, skipped) with skipped
    counting the local headers that could not be read through to their end. Only deflate and stored entries occur in Takeout."""
    kept = skipped = 0
    with open(arch, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        pos = mm.find(LOCAL_HEADER)
        while pos >= 0:
            hdr = mm[pos : pos + 30]
            if len(hdr) < 30:
                break
            _, _, flags, method, tm, date, _, csize, _, nlen, xlen = struct.unpack("<4sHHHHHIIIHH", hdr)
            name = mm[pos + 30 : pos + 30 + nlen].decode("utf-8", "replace")
            start = pos + 30 + nlen + xlen
            end = None
            data = None
            crc = 0
            if method == 8:  # deflate: the end is where the stream ends, whatever the header says (data descriptors)
                d = zlib.decompressobj(-15)
                data = tempfile.TemporaryFile()
                i = start
                try:
                    while not d.eof and i < len(mm):
                        chunk = mm[i : i + (1 << 20)]
                        i += len(chunk)
                        out = d.decompress(chunk)
                        crc = zlib.crc32(out, crc)
                        data.write(out)
                        if d.eof:
                            end = i - len(d.unused_data)
                except zlib.error:  # a damaged stream: the entry is lost, the next header is still found below
                    end = None
                if end is not None:
                    data.seek(0)
            elif method == 0 and not flags & 8 and start + csize <= len(mm):  # stored, sized by its header
                data = tempfile.TemporaryFile()
                data.write(mm[start : start + csize])
                data.seek(0)
                crc = zlib.crc32(mm[start : start + csize])
                end = start + csize
            if end is not None:
                # the CRC-32 is in the data descriptor after the data (flag bit 3) or in the local header; a mismatch is damage
                if flags & 8:
                    at = end + 4 if mm[end : end + 4] == b"PK\x07\x08" else end
                    want = struct.unpack("<I", mm[at : at + 4])[0] if at + 4 <= len(mm) else None
                else:
                    want = struct.unpack("<I", hdr[14:18])[0]
                if want is None or want != crc:
                    data.close()
                    end = None
            if end is None:
                skipped += 1
                print(f"salvage: skipped {name[:120]!r} (incomplete or unsupported)", file=err)
                pos = mm.find(LOCAL_HEADER, start)
                continue
            try:
                if not name.endswith("/"):
                    put(name, data, _mtime(date, tm))
                    kept += 1
            except Exception as e:  # one entry the filesystem refuses does not stop the rest
                skipped += 1
                print(f"salvage: failed {name[:120]!r}: {e}", file=err)
            finally:
                data.close()
            pos = mm.find(LOCAL_HEADER, end)
    return kept, skipped


def extract(arch, dest, mapf=None, err=None, strip=1, nested=NESTED):
    err = err or sys.stderr
    dest = os.path.abspath(dest)
    renames, failed = [], 0
    placer = Placer(dest, lambda old, new: renames.append((os.path.basename(arch), old, new)))
    ensure_dir, put = (
        (lambda d: placer.ensure_dir(d) if os.path.abspath(d) != dest else None),
        (lambda path, src, mtime: placer.put(path, src, mtime)),
    )

    def target(name):
        parts = safe_parts(name, dest, nested, strip)
        if parts is None:
            return None
        orig = clean_parts(name)[strip:]
        if parts != orig:
            renames.append((os.path.basename(arch), "/".join(orig), "/".join(parts)))
        return os.path.join(dest, *parts) if parts else None

    with open(arch, "rb") as f:
        head = f.read(4)
    zf = None
    unreadable = False  # a central directory that does not parse: read the entries instead
    if zipfile.is_zipfile(arch):
        try:
            zf = zipfile.ZipFile(arch)
        except (zipfile.BadZipFile, OSError, UnicodeDecodeError):
            unreadable = True
    if zf is None and (unreadable or head == LOCAL_HEADER):
        # a truncated zip has no central directory: keep every complete entry, report the rest
        def put_salvaged(name, fileobj, mtime):
            p = target(name)
            if p is not None:
                put(p, fileobj, mtime or time.time())

        kept, skipped = salvage(
            arch, put_salvaged, err
        )  # damaged entries are reported, not failures: the good bits are in
        print(f"salvaged {os.path.basename(arch)}: {kept} entries kept, {skipped} skipped (damaged)", file=err)
    elif zf is not None:
        with zf as z:
            for i in z.infolist():
                try:
                    p = target(i.filename)
                    if p is None:
                        continue
                    if i.is_dir():
                        ensure_dir(p)
                        continue
                    with z.open(i) as src:
                        put(p, src, time.mktime(i.date_time + (0, 0, -1)))
                except Exception as e:
                    failed += 1
                    print(f"failed: {i.filename[:120]!r}: {e}", file=err)
    else:
        with tarfile.open(arch) as t:
            for m in t:
                try:
                    p = target(m.name)
                    if p is None:
                        continue
                    if m.isdir():
                        ensure_dir(p)
                    elif m.isreg():
                        put(p, t.extractfile(m), m.mtime)
                except Exception as e:
                    failed += 1
                    print(f"failed: {m.name[:120]!r}: {e}", file=err)
    if renames and mapf:
        with open(mapf, "a", encoding="utf-8", errors="surrogateescape") as f:
            for r in renames:
                f.write("\t".join(r) + "\n")
    print(f"safe-extract {os.path.basename(arch)}: {len(renames)} renamed, {failed} failed", file=err)
    return failed


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(prog="strata-takeout-safe-extract", description=__doc__.split("\n\n")[0])
    ap.add_argument("archive")
    ap.add_argument("dest")
    ap.add_argument("map", nargs="?")
    ap.add_argument("--strip", type=int, default=1, help="leading path components to drop (default 1: Takeout/)")
    ap.add_argument(
        "--nested",
        default="/".join(NESTED),
        help="path (A/B) whose entries are skipped; empty = skip nothing (default Drive/Takeout)",
    )
    a = ap.parse_args(argv)
    sys.exit(
        1 if extract(a.archive, a.dest, a.map, strip=a.strip, nested=tuple(p for p in a.nested.split("/") if p)) else 0
    )


if __name__ == "__main__":
    main()
