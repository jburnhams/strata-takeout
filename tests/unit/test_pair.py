"""Pairing kept photos with kept metadata files by capture time, and the EXIF reader it uses."""

import calendar
import json
import struct
from pathlib import Path

from strata_takeout import capture, merge, pair


def jpeg(taken: str | None, body: bytes = b"") -> bytes:
    """A minimal JPEG whose EXIF says it was taken at `taken` ("YYYY:MM:DD HH:MM:SS"), or has no EXIF."""
    if taken is None:
        return bytes([0xFF, 0xD8, 0xFF, 0xDA, 0, 2]) + body + bytes([0xFF, 0xD9])
    text = taken.encode() + b"\0"
    exif_ifd = (
        struct.pack("<H", 1)
        + struct.pack("<HHI4s", 0x9003, 2, len(text), struct.pack("<I", 26 + 2 + 12 + 4))
        + struct.pack("<I", 0)
        + text
    )
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
    tiff = b"II*\0" + struct.pack("<I", 8) + ifd0 + exif_ifd
    seg = b"Exif\0\0" + tiff
    return (
        bytes([0xFF, 0xD8, 0xFF, 0xE1])
        + struct.pack(">H", len(seg) + 2)
        + seg
        + bytes([0xFF, 0xDA, 0, 2])
        + body
        + bytes([0xFF, 0xD9])
    )


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def tiff(taken: str) -> bytes:
    """The TIFF part of an EXIF block (as in `jpeg`)."""
    text = taken.encode() + b"\0"
    exif_ifd = (
        struct.pack("<H", 1)
        + struct.pack("<HHI4s", 0x9003, 2, len(text), struct.pack("<I", 26 + 2 + 12 + 4))
        + struct.pack("<I", 0)
        + text
    )
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 26) + struct.pack("<I", 0)
    return b"II*\0" + struct.pack("<I", 8) + ifd0 + exif_ifd


def heic(taken: str) -> bytes:
    """A minimal HEIC: ftyp, then meta with an item list (one Exif item) and its location, then the Exif data after it."""
    payload = struct.pack(">I", 0) + tiff(taken)
    infe = box(b"infe", struct.pack(">B3sHH4s", 2, b"\0\0\0", 7, 0, b"Exif") + b"\0")
    iinf = box(b"iinf", struct.pack(">B3sH", 0, b"\0\0\0", 1) + infe)

    def iloc(offset: int) -> bytes:
        body = struct.pack(">B3sBBH", 0, b"\0\0\0", 0x44, 0x00, 1) + struct.pack(
            ">HHHII", 7, 0, 1, offset, len(payload)
        )
        return box(b"iloc", body)

    ftyp = box(b"ftyp", b"heic\0\0\0\0mif1heic")
    meta_len = len(box(b"meta", b"\0\0\0\0" + iinf + iloc(0)))
    meta = box(b"meta", b"\0\0\0\0" + iinf + iloc(len(ftyp) + meta_len))
    return ftyp + meta + payload


def mp4(created_utc: int) -> bytes:
    mvhd = box(b"mvhd", struct.pack(">B3sII", 0, b"\0\0\0", created_utc + capture.MAC_TO_UNIX, 0) + b"\0" * 80)
    return box(b"ftyp", b"mp42\0\0\0\0mp42isom") + box(b"free", b"\0" * 20) + box(b"moov", mvhd) + box(b"mdat", b"data")


def utc(text: str) -> int:
    d, t = text.split(" ")
    y, mo, day = (int(x) for x in d.split(":"))
    h, mi, s = (int(x) for x in t.split(":"))
    return calendar.timegm((y, mo, day, h, mi, s, 0, 0, 0))


def meta(ident: str, when: int | None) -> bytes:
    return json.dumps(
        {
            "title": "x",
            "url": f"https://photos.example.test/photo/{ident}",
            "photoTakenTime": {"timestamp": str(when)} if when else None,
        }
    ).encode()


A, B = "AF1Qip" + "A" * 38, "AF1Qip" + "B" * 38
T_A, T_B = "2019:02:10 08:28:35", "2019:12:27 11:06:10"


def put(folder: Path, files: dict[str, bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for n, data in files.items():
        (folder / n).write_bytes(data)
    return folder


def names(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_exif_date_is_read_from_a_jpeg_and_missing_otherwise(tmp_path):
    (tmp_path / "a.jpg").write_bytes(jpeg(T_A))
    (tmp_path / "b.jpg").write_bytes(jpeg(None))
    (tmp_path / "c.png").write_bytes(b"\x89PNG....")
    assert capture.jpeg_taken(str(tmp_path / "a.jpg")) == utc(T_A)
    assert capture.jpeg_taken(str(tmp_path / "b.jpg")) is None and capture.jpeg_taken(str(tmp_path / "c.png")) is None
    assert capture.jpeg_taken(str(tmp_path / "missing.jpg")) is None


def test_capture_time_is_read_from_heic_mp4_and_by_content_not_by_name(tmp_path):
    (tmp_path / "a.heic").write_bytes(heic(T_A))
    (tmp_path / "b.mp4").write_bytes(mp4(utc(T_B)))
    (tmp_path / "c.HEIC").write_bytes(
        jpeg(T_A)
    )  # a JPEG saved under a .HEIC name: Google exports these, so the content decides
    (tmp_path / "d.heic").write_bytes(b"not a picture at all")
    assert capture.taken(str(tmp_path / "a.heic")) == utc(T_A)
    assert capture.taken(str(tmp_path / "b.mp4")) == utc(T_B)
    assert capture.taken(str(tmp_path / "c.HEIC")) == utc(T_A)
    assert capture.taken(str(tmp_path / "d.heic")) is None and capture.taken(str(tmp_path / "missing")) is None


def test_videos_and_heic_pair_by_their_own_time(tmp_path):
    va, vb = mp4(utc(T_A)), mp4(utc(T_B))
    files = {
        f"clip~{merge.crc32_of_bytes(va):08x}.mp4": va,
        f"clip~{merge.crc32_of_bytes(vb):08x}.mp4": vb,
        f"clip.mp4.supplemental-metadata~{A}.json": meta(A, utc(T_B)),
        f"clip.mp4.supplemental-metadata~{B}.json": meta(B, utc(T_A)),
    }
    folder = put(tmp_path / "g", files)
    assert pair.pair_tree(str(tmp_path))["paired"] == 2
    got = names(folder)
    assert json.loads(got[f"clip~{merge.crc32_of_bytes(va):08x}.mp4.supplemental-metadata.json"])["url"].endswith(
        B
    )  # the one taken at T_A


def test_time_zones_are_whole_quarter_hours_and_nothing_else_matches():
    t = utc(T_A)
    assert (
        capture.offset_matches(t, t) and capture.offset_matches(t + 3600, t) and capture.offset_matches(t + 19800, t)
    )  # +5:30
    assert capture.offset_matches(t - 8 * 3600, t) and capture.offset_matches(t + 1, t)
    assert (
        not capture.offset_matches(t + 5, t)
        and not capture.offset_matches(t + 3600 + 40, t)
        and not capture.offset_matches(t + 15 * 3600, t)
    )


def kept(tmp_path: Path, swap: bool = False) -> Path:
    """Two photos that share a name, merged: kept by checksum; their metadata kept by id, in no particular order."""
    pa, pb = jpeg(T_A, b"a"), jpeg(T_B, b"bb")
    ca, cb = f"{merge.crc32_of_bytes(pa):08x}", f"{merge.crc32_of_bytes(pb):08x}"
    files = {
        f"IMG_1~{ca}.JPG": pa,
        f"IMG_1~{cb}.JPG": pb,
        f"IMG_1.JPG.supplemental-metadata~{A}.json": meta(A, utc(T_A)),
        f"IMG_1.JPG.supplemental-metadata~{B}.json": meta(B, utc(T_B) - 3600),  # the camera was an hour ahead of UTC
    }
    return put(tmp_path / ("g2" if swap else "g"), files)


def test_each_photo_gets_the_metadata_of_its_own_capture_time(tmp_path):
    folder = kept(tmp_path)
    ca = next(n for n in names(folder) if n.startswith("IMG_1~") and capture.jpeg_taken(str(folder / n)) == utc(T_A))
    cb = next(n for n in names(folder) if n.startswith("IMG_1~") and n != ca and n.endswith(".JPG"))
    stats = pair.pair_tree(str(tmp_path), map_file=str(tmp_path / "renamed.tsv"))
    got = names(folder)
    assert stats["paired"] == 2 and not stats["unpaired_photos"] and not stats["unpaired_metadata"]
    assert json.loads(got[f"{ca}.supplemental-metadata.json"])["url"].endswith(A)
    assert json.loads(got[f"{cb}.supplemental-metadata.json"])["url"].endswith(B)
    assert sorted(got) == sorted([ca, cb, f"{ca}.supplemental-metadata.json", f"{cb}.supplemental-metadata.json"])
    assert (
        f"pair\tg/IMG_1.JPG.supplemental-metadata~{A}.json\tg/{ca}.supplemental-metadata.json"
        in (tmp_path / "renamed.tsv").read_text()
    )
    assert not pair.pair_tree(str(tmp_path))  # a second run finds nothing to do


def test_a_dry_run_changes_nothing(tmp_path):
    folder = kept(tmp_path)
    before = names(folder)
    assert pair.pair_tree(str(tmp_path), dry_run=True)["paired"] == 2
    assert names(folder) == before


def test_photos_with_the_same_time_are_ambiguous_and_left_alone(tmp_path):
    p1, p2 = jpeg(T_A, b"1"), jpeg(T_A, b"22")
    files = {
        f"IMG_2~{merge.crc32_of_bytes(p1):08x}.JPG": p1,
        f"IMG_2~{merge.crc32_of_bytes(p2):08x}.JPG": p2,
        f"IMG_2.JPG.supplemental-metadata~{A}.json": meta(A, utc(T_A)),
        f"IMG_2.JPG.supplemental-metadata~{B}.json": meta(B, utc(T_A)),
    }
    folder = put(tmp_path / "g", files)
    stats = pair.pair_tree(str(tmp_path), report_file=str(tmp_path / "unpaired.txt"))
    assert (
        not stats["paired"]
        and stats["unpaired_photos"] == 2
        and stats["unpaired_metadata"] == 2
        and names(folder) == files
    )
    assert len((tmp_path / "unpaired.txt").read_text().splitlines()) == 4


def test_the_last_photo_without_a_time_is_paired_by_elimination_but_a_disagreeing_time_is_not(tmp_path):
    p1, p2 = jpeg(T_A, b"1"), b"\x89PNG-no-exif"
    files = {
        f"IMG_3~{merge.crc32_of_bytes(p1):08x}.JPG": p1,
        f"IMG_3~{merge.crc32_of_bytes(p2):08x}.JPG": p2,
        f"IMG_3.JPG.supplemental-metadata~{A}.json": meta(A, utc(T_A)),
        f"IMG_3.JPG.supplemental-metadata~{B}.json": meta(B, utc(T_B)),
    }
    folder = put(tmp_path / "g", files)
    stats = pair.pair_tree(str(tmp_path))
    assert stats["paired"] == 2 and stats["paired_by_elimination"] == 1
    other = put(
        tmp_path / "h",
        {
            f"IMG_4~{merge.crc32_of_bytes(jpeg(T_A, b'z')):08x}.JPG": jpeg(T_A, b"z"),
            f"IMG_4.JPG.supplemental-metadata~{B}.json": meta(B, utc(T_B)),
        },
    )
    assert not pair.pair_tree(str(other))["paired"]  # both times known and different: not a pair
    assert len(names(folder)) == 4


def test_a_photo_and_sidecar_that_already_belong_together_are_left_alone(tmp_path):
    files = {
        "IMG_5.JPG": jpeg(T_A),
        "IMG_5.JPG.supplemental-metadata.json": meta(A, utc(T_A)),
        "IMG_6~1a2b3c4d.JPG": jpeg(T_B),
    }
    folder = put(tmp_path / "g", files)
    assert not pair.pair_tree(str(tmp_path))["paired"] and names(folder) == files


def test_a_plain_sidecar_left_by_a_split_photo_is_paired_with_the_matching_version(tmp_path):
    # the metadata files had the same id, so merge left one plain; the photos were split by checksum
    pa, pb = jpeg(T_A, b"a"), jpeg(T_B, b"bb")
    ca, cb = f"{merge.crc32_of_bytes(pa):08x}", f"{merge.crc32_of_bytes(pb):08x}"
    folder = put(
        tmp_path / "g",
        {f"IMG_7~{ca}.JPG": pa, f"IMG_7~{cb}.JPG": pb, "IMG_7.JPG.supplemental-metadata.json": meta(A, utc(T_B))},
    )
    stats = pair.pair_tree(str(tmp_path))
    assert stats["paired"] == 1 and stats["unpaired_photos"] == 1
    assert f"IMG_7~{cb}.JPG.supplemental-metadata.json" in names(folder)


def test_a_cut_middle_part_is_kept_in_the_new_name(tmp_path):
    p = jpeg(T_A, b"a")
    c = f"{merge.crc32_of_bytes(p):08x}"
    folder = put(tmp_path / "g", {f"IMG_8~{c}.JPG": p, f"IMG_8.JPG.supplemental-metad~{A}.json": meta(A, utc(T_A))})
    assert pair.pair_tree(str(tmp_path))["paired"] == 1
    assert f"IMG_8~{c}.JPG.supplemental-metad.json" in names(folder)
