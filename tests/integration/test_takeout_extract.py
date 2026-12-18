"""Runs the real scripts/google/takeout-extract against fake exports (needs bash and bsdtar)."""

import os
import shutil
import subprocess
import sys
import time
import zipfile
import zlib

import pytest

pytestmark = pytest.mark.skipif(not (shutil.which("bsdtar") and shutil.which("bash")), reason="needs bsdtar and bash")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "scripts/google/takeout-extract")


def mkzip(path, files, mtime=None):
    with zipfile.ZipFile(path, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def env(tmp_path):
    ex, stage = tmp_path / "ex", tmp_path / "stage"
    (ex / "google-takeout/archives").mkdir(parents=True)
    stage.mkdir()
    e = dict(
        os.environ,
        EXPORTS_ROOT=str(ex),
        STAGE=str(stage),
        XDG_RUNTIME_DIR=str(tmp_path),
        SETTLE="0",
        TAKEOUT_RUNNING="0",
        SAFE_EXTRACT=f"{sys.executable} -m strata_takeout.safe_extract",
        MERGE=f"{sys.executable} -m strata_takeout.merge",
        FILECAT="true",
        PYTHONPATH=os.path.join(REPO, "src"),
    )

    def run(**kw):
        return subprocess.run(["bash", SCRIPT], env={**e, **kw}, capture_output=True, text=True, timeout=120)

    return type("E", (), dict(ex=ex, stage=stage, gt=ex / "gt", G=ex / "google-takeout", run=staticmethod(run)))


def test_oldest_export_first_so_newer_wins_and_archives_move_to_done(env):
    mkzip(env.stage / "takeout-20261009T000000Z-001.zip", {"Takeout/Photos/a.json": "NEW"})
    mkzip(env.G / "archives/takeout-20260209T000000Z-001.zip", {"Takeout/Photos/a.json": "OLD"})
    r = env.run()
    assert r.returncode == 0, r.stderr
    assert (env.gt / "Photos/a.json").read_text() == "NEW" and sorted(os.listdir(env.G / "done")) == [
        "takeout-20260209T000000Z-001.zip",
        "takeout-20261009T000000Z-001.zip",
    ]
    assert not os.listdir(env.stage) and not os.listdir(env.G / "archives")


def test_waits_while_downloading_and_never_passes_the_oldest_partial(env):
    mkzip(env.stage / "takeout-20260209T000000Z-001.zip", {"Takeout/a.txt": "old"})
    mkzip(env.stage / "takeout-20261009T000000Z-001.zip", {"Takeout/b.txt": "new"})
    (env.stage / "takeout-20260409T000000Z-002.zip.abcd.partial").write_bytes(b"x")
    r = env.run(TAKEOUT_RUNNING="1")
    assert r.returncode == 0
    assert (env.gt / "a.txt").exists() and not (
        env.gt / "b.txt"
    ).exists()  # the 0409 export is still arriving: 1009 must wait
    (env.stage / "takeout-20260409T000000Z-002.zip.abcd.partial").unlink()
    env.run()
    assert (env.gt / "b.txt").exists()


def test_no_partial_in_flight_while_running_waits(env):
    mkzip(env.stage / "takeout-20260209T000000Z-001.zip", {"Takeout/a.txt": "x"})
    r = env.run(TAKEOUT_RUNNING="1")
    assert "waiting" in r.stdout and not (env.gt / "a.txt").exists()


def test_skips_nested_drive_takeout_but_keeps_lookalikes(env):
    mkzip(
        env.stage / "takeout-20261009T000000Z-001.zip",
        {
            "Takeout/Drive/Takeout/nested.zip": "n",
            "Takeout/Drive/Takeout2/ok.txt": "k",
            "Takeout/Drive/docs/Takeout.txt": "d",
        },
    )
    env.run()
    assert sorted(os.path.relpath(os.path.join(d, f), env.gt) for d, _, fs in os.walk(env.gt) for f in fs) == [
        "Drive/Takeout2/ok.txt",
        "Drive/docs/Takeout.txt",
    ]


def test_long_names_fall_back_to_the_safe_extractor_and_are_logged(env):
    mkzip(
        env.stage / "takeout-20261009T000000Z-001.zip",
        {"Takeout/Drive/fine.txt": "f", "Takeout/Drive/" + "y" * 300 + ".txt": "long"},
    )
    r = env.run()
    assert r.returncode == 0, r.stderr
    names = os.listdir(env.gt / "Drive")
    assert "fine.txt" in names and any("~" in n for n in names)
    assert (env.G / "renamed.tsv").read_text().count("\n") == 1 and os.listdir(env.G / "done")


def test_renamed_twins_wait_for_each_other_and_extract_by_mtime(env):
    now = time.time()
    (env.G / "dupes.tsv").write_text("takeout-20261009T000000Z-3-004.zip\t2\n")
    mkzip(
        env.stage / "takeout-20261009T000000Z-3-004-1.zip", {"Takeout/Photos/a.json": "NEWER"}, now
    )  # rclone numbers the NEWER file -1
    r = env.run()
    assert "waiting for the twin" in r.stdout and not (env.gt / "Photos/a.json").exists()
    mkzip(env.stage / "takeout-20261009T000000Z-3-004-2.zip", {"Takeout/Photos/a.json": "OLDER"}, now - 86400)
    env.run()
    assert (env.gt / "Photos/a.json").read_text() == "NEWER" and len(os.listdir(env.G / "done")) == 2


def test_loose_files_are_moved_and_partials_left_alone(env):
    (env.stage / "clip.mp4").write_bytes(b"v")
    (env.stage / "x.zip.partial").write_bytes(b"p")
    mkzip(env.stage / "takeout-20260209T000000Z-001.zip", {"Takeout/a.txt": "x"})
    env.run()
    assert (env.G / "loose/clip.mp4").exists() and (env.stage / "x.zip.partial").exists()


def test_a_corrupt_archive_fails_loudly_and_stays_put(env):
    (env.stage / "takeout-20260209T000000Z-001.zip").write_bytes(b"not a zip at all")
    r = env.run()
    assert (
        r.returncode == 1 and "extract failed" in r.stderr and (env.stage / "takeout-20260209T000000Z-001.zip").exists()
    )


def fake_rclone(env, tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    log = tmp_path / "rclone.log"
    (bin_ / "rclone").write_text(f'#!/bin/bash\necho "$@" >> {log}\nexit 0\n')
    (bin_ / "rclone").chmod(0o755)
    return bin_, log


def test_drive_copy_is_deleted_only_after_a_clean_extract(env, tmp_path):
    name = "takeout-20261209T000000Z-001.zip"
    mkzip(env.stage / name, {"Takeout/Photos/a.json": "A"})
    pend = env.G / ".drive-pending"
    pend.mkdir(parents=True)
    (pend / name).write_text(f"remote:Takeout/{name}\n")
    bin_, log = fake_rclone(env, tmp_path)
    r = env.run(PATH=f"{bin_}:{os.environ['PATH']}")
    assert r.returncode == 0, r.stderr
    assert "deletefile remote:Takeout/" + name in log.read_text()
    assert not (pend / name).exists()


def test_a_partial_extract_keeps_its_drive_copy(env, tmp_path):
    name = "takeout-20261209T000000Z-002.zip"
    raw = open(
        mkzip(tmp_path / "full.zip", {"Takeout/Photos/a.json": "A" * 500, "Takeout/Photos/b.json": "B" * 500}), "rb"
    ).read()
    (env.stage / name).write_bytes(raw[: raw.index(b"PK\x01\x02") - 40])  # truncated: no central directory
    pend = env.G / ".drive-pending"
    pend.mkdir(parents=True)
    (pend / name).write_text(f"remote:Takeout/{name}\n")
    bin_, log = fake_rclone(env, tmp_path)
    r = env.run(PATH=f"{bin_}:{os.environ['PATH']}")
    assert r.returncode == 0, r.stderr
    assert "partial: " + name in r.stderr
    assert name in os.listdir(env.G / "done") and (env.gt / "Photos/a.json").exists()
    assert "deletefile" not in log.read_text()
    assert f"moveto remote:Takeout/{name} remote:Takeout/bad/{name}" in log.read_text()
    assert not (pend / name).exists()


ID_A, ID_B = "AF1Qip" + "A" * 38, "AF1Qip" + "B" * 38
FOLDER = "Takeout/Google Photos/Photos from 2019/"


def crc(body):
    return f"{zlib.crc32(body.encode()):08x}"


def meta(ident):
    return f'{{"title": "IMG_1.JPG", "url": "https://photos.example.test/photo/{ident}"}}'


def test_two_photos_with_one_path_in_one_export_are_both_kept(env):
    # Google splits an export so that a photo and its metadata are usually in different archives, and numbers duplicate names per archive:
    # two archives can hold different photos under one path, and each photo's metadata can be in a third
    mkzip(env.stage / "takeout-20261009T000000Z-1-001.zip", {FOLDER + "IMG_1.JPG": "first photo"})
    mkzip(
        env.stage / "takeout-20261009T000000Z-1-002.zip",
        {FOLDER + "IMG_1.JPG": "second photo", FOLDER + "IMG_1.JPG.supplemental-metadata.json": meta(ID_B)},
    )
    mkzip(
        env.stage / "takeout-20261009T000000Z-1-003.zip", {FOLDER + "IMG_1.JPG.supplemental-metadata.json": meta(ID_A)}
    )
    r = env.run()
    assert r.returncode == 0, r.stderr
    d = env.gt / "Google Photos/Photos from 2019"
    assert sorted(os.listdir(d)) == sorted(
        [
            f"IMG_1~{crc('first photo')}.JPG",
            f"IMG_1~{crc('second photo')}.JPG",
            f"IMG_1.JPG.supplemental-metadata~{ID_A}.json",
            f"IMG_1.JPG.supplemental-metadata~{ID_B}.json",
        ]
    )  # nothing under the plain names, nothing lost
    assert (d / f"IMG_1~{crc('first photo')}.JPG").read_text() == "first photo"
    mapped = (env.G / "renamed.tsv").read_text()
    assert (
        f"Google Photos/Photos from 2019/IMG_1.JPG\tGoogle Photos/Photos from 2019/IMG_1~{crc('second photo')}.JPG"
        in mapped
    )
    assert not os.listdir(env.stage) and not os.listdir(f"{env.gt}.staging")


def test_a_newer_export_of_the_same_photo_still_replaces_the_older_metadata(env):
    mkzip(
        env.G / "archives/takeout-20260209T000000Z-001.zip",
        {FOLDER + "IMG_1.JPG": "photo", FOLDER + "IMG_1.JPG.supplemental-metadata.json": meta(ID_A)},
    )
    mkzip(
        env.stage / "takeout-20261009T000000Z-001.zip",
        {FOLDER + "IMG_1.JPG": "photo", FOLDER + "IMG_1.JPG.supplemental-metadata.json": meta(ID_A) + " "},
    )
    r = env.run()
    assert r.returncode == 0, r.stderr
    d = env.gt / "Google Photos/Photos from 2019"
    assert sorted(os.listdir(d)) == ["IMG_1.JPG", "IMG_1.JPG.supplemental-metadata.json"]
    assert (d / "IMG_1.JPG.supplemental-metadata.json").read_text() == meta(ID_A) + " "


def test_a_missing_merge_tool_stops_before_anything_is_extracted(env):
    # an install that never linked strata-takeout-merge must fail clearly and keep the archive where it is, not unpack it for nothing
    mkzip(env.stage / "takeout-20261009T000000Z-001.zip", {FOLDER + "IMG_1.JPG": "photo"})
    r = env.run(MERGE="strata-takeout-merge-not-installed")
    assert r.returncode == 1 and "merge tool not found" in r.stderr
    assert (os.listdir(env.stage) == ["takeout-20261009T000000Z-001.zip"] and not env.gt.exists()) or not os.listdir(
        env.gt
    )
    assert not os.listdir(env.G / "done")
