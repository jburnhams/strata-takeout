"""The merge step: different photos that share a path are both kept (named by checksum), their metadata files too (named by id)."""

import io
import itertools
import json
import os
import zipfile
import zlib
from pathlib import Path

import pytest

from strata_takeout import merge

A = "AF1Qip" + "A" * 38  # synthetic ids, 44 characters like the real ones
B = "AF1Qip" + "B" * 38
C = "AF1Qip" + "C" * 38
P = "Photos from 2019"


def crc(body: str) -> str:
    return f"{zlib.crc32(body.encode()):08x}"


def meta(ident: str | None) -> str:
    return json.dumps({"title": "x", "url": f"https://photos.example.test/photo/{ident}" if ident else None})


def tree(root: Path, files: dict[str, str]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
    return root


def listing(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def run(tmp: Path, dest: Path, files: dict[str, str], name: str = "a.zip", dry: bool = False):
    src = tree(tmp / ("src-" + name), files)
    return merge.Merger(str(dest), name, str(tmp / "renamed.tsv"), dry_run=dry, out=io.StringIO()).merge(str(src))


def test_sidecar_names():
    assert merge.sidecar_media("IMG.JPG.supplemental-metadata.json") == "IMG.JPG"
    assert (
        merge.sidecar_media("IMG.JPG.supplemental-metadata(1).json") == "IMG(1).JPG"
    )  # the counter sits behind the middle part
    assert (
        merge.sidecar_media("IMG.JPG.supplemental-metad.json") == "IMG.JPG"
    )  # Google cuts that part when the name is long
    assert merge.sidecar_media("IMG.JPG.s.json") == "IMG.JPG"
    assert merge.sidecar_media("IMG.JPG.other.json") is None
    assert merge.sidecar_media("metadata.json") is None
    assert (
        merge.is_media("a.JPG")
        and merge.is_media("b.mp4")
        and not merge.is_media("notes.txt")
        and not merge.is_media("jpg")
    )


def test_first_arrival_is_placed_and_the_same_photo_again_is_not_duplicated(tmp_path):
    dest = tmp_path / "gt"
    files = {f"{P}/IMG_1.JPG": "one", f"{P}/IMG_1.JPG.supplemental-metadata.json": meta(A)}
    assert run(tmp_path, dest, files, "a.zip") == {"placed": 2}
    assert run(tmp_path, dest, files, "b.zip") == {"same": 2}
    assert sorted(listing(dest)) == [f"{P}/IMG_1.JPG", f"{P}/IMG_1.JPG.supplemental-metadata.json"]


def test_two_photos_on_one_path_are_both_kept_named_by_checksum_whatever_the_order(tmp_path):
    results = []
    for n, order in enumerate([("one", "two"), ("two", "one")]):
        dest = tmp_path / f"gt{n}"
        for i, body in enumerate(order):
            run(tmp_path, dest, {f"{P}/IMG_1.JPG": body}, f"{n}{i}.zip")
        results.append(listing(dest))
    assert results[0] == results[1] == {f"{P}/IMG_1~{crc('one')}.JPG": "one", f"{P}/IMG_1~{crc('two')}.JPG": "two"}


def test_photos_and_metadata_in_different_archives_in_any_order(tmp_path):
    # as in a real split export: nothing says which metadata file belongs to which photo when each arrives
    arrivals = {
        "photo A": {f"{P}/IMG_1.JPG": "photo A"},
        "meta A": {f"{P}/IMG_1.JPG.supplemental-metadata.json": meta(A)},
        "photo B": {f"{P}/IMG_1.JPG": "photo B"},
        "meta B": {f"{P}/IMG_1.JPG.supplemental-metadata.json": meta(B)},
    }
    outcomes = set()
    for n, order in enumerate(itertools.permutations(arrivals)):
        dest = tmp_path / f"gt{n}"
        for i, k in enumerate(order):
            run(tmp_path, dest, arrivals[k], f"{n}-{i}.zip")
        outcomes.add(tuple(sorted(listing(dest).items())))
    assert len(outcomes) == 1  # the same tree for all 24 orders
    got = dict(next(iter(outcomes)))
    assert sorted(got) == sorted(
        [
            f"{P}/IMG_1~{crc('photo A')}.JPG",
            f"{P}/IMG_1~{crc('photo B')}.JPG",
            f"{P}/IMG_1.JPG.supplemental-metadata~{A}.json",
            f"{P}/IMG_1.JPG.supplemental-metadata~{B}.json",
        ]
    )  # nothing is left under the plain name, and nothing is lost


def test_a_third_photo_joins_and_a_repeat_of_a_kept_one_is_not_added(tmp_path):
    dest = tmp_path / "gt"
    for i, body in enumerate(["a", "b", "c", "b"]):
        run(tmp_path, dest, {f"{P}/IMG_1.JPG": body}, f"{i}.zip")
    assert sorted(listing(dest)) == sorted(f"{P}/IMG_1~{crc(b)}.JPG" for b in "abc")


def test_a_counter_in_the_name_is_part_of_the_name(tmp_path):
    dest = tmp_path / "gt"
    run(tmp_path, dest, {f"{P}/IMG_2(1).JPG": "old"}, "a.zip")
    run(tmp_path, dest, {f"{P}/IMG_2(1).JPG": "new"}, "b.zip")
    assert sorted(listing(dest)) == sorted([f"{P}/IMG_2(1)~{crc('old')}.JPG", f"{P}/IMG_2(1)~{crc('new')}.JPG"])


def test_metadata_with_the_same_id_is_the_newer_export(tmp_path):
    dest = tmp_path / "gt"
    name = f"{P}/IMG_3.JPG.supplemental-metadata.json"
    run(tmp_path, dest, {name: meta(A) + " "}, "a.zip")
    assert run(tmp_path, dest, {name: meta(A)}, "b.zip") == {"replaced": 1}
    assert listing(dest) == {name: meta(A)}


def test_metadata_without_an_id_is_the_newer_export(tmp_path):
    dest = tmp_path / "gt"
    name = f"{P}/IMG_3.JPG.supplemental-metadata.json"
    run(tmp_path, dest, {name: meta(None) + " "}, "a.zip")
    run(tmp_path, dest, {name: meta(A)}, "b.zip")
    assert listing(dest) == {name: meta(A)}


def test_other_files_keep_the_old_rule_the_newer_wins(tmp_path):
    dest = tmp_path / "gt"
    run(tmp_path, dest, {"Drive/notes.txt": "old", "Drive/doc.json": '{"a": 1}'}, "a.zip")
    stats = run(tmp_path, dest, {"Drive/notes.txt": "new", "Drive/doc.json": '{"a": 2}'}, "b.zip")
    assert stats == {"replaced": 2} and listing(dest) == {"Drive/notes.txt": "new", "Drive/doc.json": '{"a": 2}'}


def test_a_file_and_a_folder_with_one_name_still_become_name_and_name_file(tmp_path):
    dest = tmp_path / "gt"
    run(tmp_path, dest, {"Drive/clip.mp4": "file"}, "a.zip")
    run(tmp_path, dest, {"Drive/clip.mp4/part.txt": "inside"}, "b.zip")
    assert listing(dest) == {"Drive/clip.mp4/part.txt": "inside", "Drive/clip.mp4~file": "file"}


def test_long_names_stay_within_the_limit(tmp_path):
    dest = tmp_path / "gt"
    stem = (
        "n" * 200
    )  # the id does not fit whole next to a name this long: it is cut (and the middle part of the metadata name stays)
    run(tmp_path, dest, {f"{stem}.JPG": "a", f"{stem}.JPG.supplemental-metadata.json": meta(A)}, "a.zip")
    run(tmp_path, dest, {f"{stem}.JPG": "b", f"{stem}.JPG.supplemental-metadata.json": meta(B)}, "b.zip")
    run(
        tmp_path, dest, {f"{stem}.JPG.supplemental-metadata.json": meta(B) + " "}, "c.zip"
    )  # the same item again finds its kept file
    names = [os.path.basename(n) for n in listing(dest)]
    assert len(names) == 4 and all(len(n.encode()) <= 255 for n in names)
    assert sum(n.endswith(".JPG") for n in names) == 2 and sum(n.endswith(".json") for n in names) == 2
    assert sum(meta(B) + " " == v for v in listing(dest).values()) == 1


def test_a_name_at_the_limit_never_fails_and_the_photos_are_still_both_kept(tmp_path):
    dest = tmp_path / "gt"
    stem = "n" * 240  # no room for any id beside it: the newer metadata wins, as before
    run(tmp_path, dest, {f"{stem}.JPG": "a", f"{stem}.JPG.s.json": meta(A)}, "a.zip")
    run(tmp_path, dest, {f"{stem}.JPG": "b", f"{stem}.JPG.s.json": meta(B)}, "b.zip")
    names = [os.path.basename(n) for n in listing(dest)]
    assert all(len(n.encode()) <= 255 for n in names) and sum(n.endswith(".JPG") for n in names) == 2


def test_a_dry_run_changes_nothing_and_rerunning_is_safe(tmp_path):
    dest = tmp_path / "gt"
    run(tmp_path, dest, {f"{P}/IMG_5.JPG": "a"}, "a.zip")
    before = listing(dest)
    assert run(tmp_path, dest, {f"{P}/IMG_5.JPG": "b"}, "dry.zip", dry=True)["split"] == 1
    assert listing(dest) == before and (tmp_path / "src-dry.zip").exists()
    run(tmp_path, dest, {f"{P}/IMG_5.JPG": "b"}, "b.zip")
    after = listing(dest)
    run(
        tmp_path, dest, {f"{P}/IMG_5.JPG": "b"}, "b2.zip"
    )  # an interrupted merge run again: nothing moves, nothing is duplicated
    assert listing(dest) == after


def test_renames_are_written_to_the_map(tmp_path):
    dest = tmp_path / "gt"
    run(tmp_path, dest, {f"{P}/IMG_6.JPG": "a"}, "a.zip")
    run(tmp_path, dest, {f"{P}/IMG_6.JPG": "b"}, "b.zip")
    lines = (tmp_path / "renamed.tsv").read_text().splitlines()
    assert f"b.zip\t{P}/IMG_6.JPG\t{P}/IMG_6~{crc('a')}.JPG" in lines
    assert f"b.zip\t{P}/IMG_6.JPG\t{P}/IMG_6~{crc('b')}.JPG" in lines


def test_repair_brings_back_the_overwritten_photo_and_its_metadata_from_an_archive_extracted_the_old_way(tmp_path):
    g = f"Google Photos/{P}"
    # what an old-style extraction left: the last archive's photo and metadata under the plain names
    dest = tree(
        tmp_path / "gt",
        {f"{g}/IMG_7.JPG": "winner", f"{g}/IMG_7.JPG.supplemental-metadata.json": meta(B), f"{g}/other.JPG": "same"},
    )
    z = tmp_path / "takeout-1-001.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(f"Takeout/{g}/IMG_7.JPG", "loser photo")  # a different size from the tree's: it was overwritten
        zf.writestr(f"Takeout/{g}/IMG_7.JPG.supplemental-metadata.json", meta(A) + "  ")
        zf.writestr(f"Takeout/{g}/other.JPG", "same")
    stats = merge.repair([str(z)], str(dest), str(tmp_path / "stage"), str(tmp_path / "renamed.tsv"), out=io.StringIO())
    assert stats["split"] == 1 and stats["split_metadata"] == 1
    got = listing(dest)
    assert (
        got[f"{g}/IMG_7~{crc('loser photo')}.JPG"] == "loser photo"
        and got[f"{g}/IMG_7~{crc('winner')}.JPG"] == "winner"
    )
    assert got[f"{g}/IMG_7.JPG.supplemental-metadata~{A}.json"] == meta(A) + "  "
    assert got[f"{g}/IMG_7.JPG.supplemental-metadata~{B}.json"] == meta(B) and got[f"{g}/other.JPG"] == "same"
    stats2 = merge.repair(
        [str(z)], str(dest), str(tmp_path / "stage"), out=io.StringIO()
    )  # repairing again finds nothing to do
    assert not stats2 and listing(dest) == got


@pytest.mark.parametrize("ident", ["short", "has space and is long enough", "x" * 200])
def test_odd_ids_are_not_used(ident):
    assert merge.ID_RE.match(ident) is None
