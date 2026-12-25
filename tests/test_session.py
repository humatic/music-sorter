"""Saving on accept, undo, and what happens when things fail."""

import sys

import pytest

from music_sorter import cli, store


@pytest.fixture
def songs(monkeypatch, tmp_path, make_wav):
    """Makes files that are identified by name: "Artist - Title.wav"."""

    def by_sound(path, key, digest):
        artist, title = path.stem.split(" - ")
        c = {"id": path.stem, "title": title, "artist": artist, "length": 1, "note": ""}
        return [{**c, "fp": 0.95, "sources": 50, "acoustid": "a"}], 1

    def enrich(c, *args):
        return {**cli.manual_meta(c["artist"], c["title"]), "mb_recording": c["id"]}

    monkeypatch.setattr(cli, "by_sound", by_sound)
    monkeypatch.setattr(cli, "enrich", enrich)
    monkeypatch.setattr(cli, "RETRIES", 2)
    return lambda *names: [make_wav(tmp_path / "in" / f"{name}.wav") for name in names]


@pytest.fixture
def run(monkeypatch, tmp_path):
    def run(command="run", *flags):
        paths = [tmp_path / "in"] if command in ("run", "scan") else []
        argv = ["music-sort", command, *paths, "-l", tmp_path / "lib", "--ai", "off", *flags]
        monkeypatch.setattr(sys, "argv", [str(a) for a in argv])
        return cli.main()

    return run


@pytest.fixture
def library(tmp_path):
    def files():
        lib = tmp_path / "lib"
        return sorted(str(f.relative_to(lib)) for f in lib.rglob("*") if f.is_file())

    return files


def test_accepting_saves_and_undo_removes(songs, run, library, press, monkeypatch):
    originals = {p: p.read_bytes() for p in songs("A - One", "B - Two")}
    seen = []
    review_one = cli.review_one

    def spy(session, *args):
        session.finish()  # let the previous decision reach the disk
        seen.append(library())
        return review_one(session, *args)

    monkeypatch.setattr(cli, "review_one", spy)
    monkeypatch.setattr(cli, "WORKERS", 1)
    press("enter", "z", "enter", "x", "enter")
    assert run() == 0
    one = "Various Artists/A - One.wav"
    assert seen == [[], [one], [], [one]]
    assert library() == [one]
    assert {p: p.read_bytes() for p in originals} == originals


def test_undo_goes_back_step_by_step_and_folders_follow(songs, run, library, press):
    songs("A - One", "A - Two", "A - Three")
    press("enter", "enter", "enter", "enter")
    run()
    assert library() == ["A/A - One.wav", "A/A - Three.wav", "A/A - Two.wav"]

    songs("A - Four", "A - Five")
    # accept both, then on the finish screen undo both, then skip them
    press("enter", "enter", "z", "z", "x", "x", "enter")
    run()
    assert library() == ["A/A - One.wav", "A/A - Three.wav", "A/A - Two.wav"]


def test_undo_of_a_list(songs, run, library, press):
    songs(*(f"{c} - Song" for c in "ABCDEF"))
    run("scan")
    press("enter", "z", "down", " ", "enter", "x", "q")
    run("review")
    assert len(library()) == 5
    assert "Various Artists/B - Song.wav" not in library()


def test_undo_of_sending_back(songs, run, library, press, tmp_path, monkeypatch):
    songs("A - One")
    monkeypatch.setattr(cli, "by_text", lambda *a: [])
    press("r", "enter", "z", "z", "enter", "enter")
    monkeypatch.setattr(cli.Session, "send_back", lambda *a: None)  # never gets its turn
    run()
    assert library() == ["Various Artists/A - One.wav"]


def test_better_copy_replaces_the_one_in_the_library(tmp_path, make_wav, library, run):
    db = cli.DB(tmp_path / "lib")
    args = cli.argparse.Namespace(album_min=3, artist_min=3, keep_duplicates=False, no_art=True)
    paths = [make_wav(tmp_path / "in" / name) for name in ("low.wav", "high.wav")]
    meta = {**cli.manual_meta("A", "One"), "mb_recording": "1"}

    def accept(path, bitrate):
        data = {"meta": meta, "tags": {**cli.read_file(path), "bitrate": bitrate}}
        db.put(path, path.stat(), store.content_hash(path), "approved", data)
        assert cli.apply_plan(db, args, cli.plan_library(db, args))[1] == {}
        return {r[0].name: bool(r[3]) for r in db.rows("approved")}

    assert accept(paths[0], 100) == {"low.wav": True}
    assert accept(paths[1], 200) == {"low.wav": False, "high.wav": True}
    assert library() == ["Various Artists/A - One.wav"]
    # the other way round nothing changes
    paths.append(make_wav(tmp_path / "in" / "worst.wav"))
    assert accept(paths[2], 50) == {"low.wav": False, "high.wav": True, "worst.wav": False}
    # the only copy is never replaced
    paths[1].unlink()
    paths.append(make_wav(tmp_path / "in" / "best.wav"))
    assert accept(paths[3], 900)["high.wav"]


def test_undo_brings_back_the_tags_of_an_earlier_run(songs, run, library, press, tmp_path):
    songs("A - One")
    press("enter", "enter")
    run()
    press("e", *["backspace"] * 9, "=B", "enter", *["backspace"] * 9, "=New", "enter")
    press("enter", "enter", "z", "q")
    run("run", "--rescan")
    (name,) = library()
    assert cli.read_file(tmp_path / "lib" / name)["title"] == "One"


def test_undo_keeps_the_only_copy(songs, run, library, press, tmp_path, monkeypatch):
    (song,) = songs("A - One")
    db = cli.DB(tmp_path / "lib")
    press("enter", "enter")
    run()
    song.unlink()
    with pytest.raises(OSError, match="original is gone"):
        cli.take_out(db, None, song, None, None)
    assert library() == ["Various Artists/A - One.wav"]


def test_network_problems_are_tried_again(songs, run, library, press, monkeypatch):
    songs("A - One", "B - Two")
    by_sound, failed = cli.by_sound, []

    def flaky(path, *args):
        if failed.count(path) < 2:
            failed.append(path)
            raise cli.NetError("timed out")
        return by_sound(path, *args)

    monkeypatch.setattr(cli, "by_sound", flaky)
    press("enter", "enter", "enter")
    assert run() == 0
    assert len(library()) == 2
    assert not (store.HOME / "failed.txt").exists()


def test_failures_are_listed_and_retried(capsys, songs, run, library, press, monkeypatch):
    songs("A - One", "B - Two")
    identify, write_tags = cli.identify, cli.write_tags
    broken = {"identify": True, "write": True}

    def bad_identify(path, *args):
        if broken["identify"] and path.stem == "A - One":
            raise KeyError("surprise")
        return identify(path, *args)

    def bad_write(*args):
        if broken["write"]:
            raise OSError("disk full")
        return write_tags(*args)

    monkeypatch.setattr(cli, "identify", bad_identify)
    monkeypatch.setattr(cli, "write_tags", bad_write)
    press("enter", "q")
    assert run() == 1
    assert "2 files FAILED" in capsys.readouterr().out
    listed = (store.HOME / "failed.txt").read_text()
    assert "surprise" in listed and "not saved: disk full" in listed
    assert "KeyError" in (store.HOME / "errors.log").read_text()
    assert library() == []

    # the same command retries both; the finish screen can do so too
    def fixed(*args):
        broken.update(identify=False, write=False)
        return try_again(*args)

    try_again = cli.Session.try_again
    monkeypatch.setattr(cli.Session, "try_again", fixed)
    press("t", "enter", "enter")
    assert run() == 0
    assert len(library()) == 2
    assert not (store.HOME / "failed.txt").exists()


def test_failed_save_puts_the_old_copy_back(songs, run, library, press, tmp_path, monkeypatch):
    songs("A - One")
    press("enter", "enter")
    run()
    db = cli.DB(tmp_path / "lib")
    ((path, _, data, lib_path, _),) = db.rows("approved")
    data["meta"]["title"] = "Other"
    db.save(path, "approved", data)

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "write_tags", broken)
    press("q")
    assert run("review") == 1
    assert library() == ["Various Artists/A - One.wav"]
    assert db.rows("approved")[0][3] == lib_path


def test_keep_leaves_every_tag_alone(songs, run, library, press, tmp_path, monkeypatch):
    """The name and the folder come from the tags, and the copy is identical."""
    monkeypatch.setattr(cli, "by_text", lambda *a: [])
    paths = songs("x - 1", "x - 2", "x - 3")
    for n, path in enumerate(paths, 1):
        meta = cli.manual_meta(f"Artist {n}", f"Song {n}", "Hits", "1999")
        various = {"albumartist": "Various Artists", "albumartist_main": "Various Artists"}
        cli.write_tags(path, {**meta, **various, "va": True, "track": n, "isrc": "X"}, None)
    press("k", "k", "k", "enter")
    assert run() == 0
    folder = "Various Artists/1999 - Hits"
    assert library() == [f"{folder}/0{n} - Artist {n} - Song {n}.wav" for n in (1, 2, 3)]
    for path, name in zip(paths, library()):
        assert (tmp_path / "lib" / name).read_bytes() == path.read_bytes()
    assert run("verify", tmp_path / "in") == 0


def test_edit_keeps_the_track_number(songs, run, library, press, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "by_text", lambda *a: [])
    (path,) = songs("x - 1")
    cli.write_tags(path, {**cli.manual_meta("A", "One", "Hits", "1999"), "track": 4}, None)
    press("e", "enter", "backspace", "backspace", "backspace", "=Two", "enter", "enter", "enter")
    press("enter")
    run()
    saved = cli.tag_meta(tmp_path / "lib" / library()[0])
    assert (saved["title"], saved["track"], saved["date"]) == ("Two", 4, "1999")
