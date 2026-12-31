import re
import sys
import threading

import pytest

from music_sorter import cli


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["music-sort", *map(str, argv)])
    return cli.main()


def test_help(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "--help")
    assert e.value.code == 0
    assert "usage: music-sort" in capsys.readouterr().out


def test_library_is_required(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "review")
    assert e.value.code == 2
    assert "-l FOLDER" in capsys.readouterr().err


def match(**changes):
    c = {"id": "1", "title": "One More Time", "artist": "Daft Punk", "length": 1, "note": ""}
    return {**c, "fp": 0.95, "sources": 50, "acoustid": "a", **changes}


@pytest.fixture
def online(monkeypatch):
    """Stand-ins for the online lookups."""
    monkeypatch.setattr(cli, "by_sound", lambda path, key, digest: ([match()], 1))
    monkeypatch.setattr(cli, "by_text", lambda artist, title, limit=10: [])
    monkeypatch.setattr(
        cli, "enrich", lambda c, *a: cli.manual_meta(c["artist"], c["title"], "Discovery", "2001")
    )


def test_scan_and_review(monkeypatch, tmp_path, make_wav, online, press):
    """The whole flow, one step at a time."""
    song = make_wav(tmp_path / "in" / "Daft Punk - One More Time.wav")
    original = song.read_bytes()
    lib = tmp_path / "lib"

    run(monkeypatch, "scan", song.parent, "-l", lib, "--ai", "off")
    assert [r[0] for r in cli.DB(lib).rows("pending")] == [song]

    press("?", " ", "down", "enter", "enter")
    run(monkeypatch, "review", "-l", lib, "--ai", "off", "--dry-run")
    assert [r[0] for r in cli.DB(lib).rows("approved")] == [song]

    saved = lib / "Various Artists" / "Daft Punk - One More Time.wav"
    assert str(saved) in (cli.store.HOME / "plan.txt").read_text()
    assert not saved.exists()

    # what was accepted is saved by the next run without --dry-run
    run(monkeypatch, "review", "-l", lib, "--ai", "off")
    assert cli.read_file(saved)["album"] == "Discovery"
    assert song.read_bytes() == original


def test_review_starts_before_identifying_ends(monkeypatch, tmp_path, make_wav, online, press):
    for n in (1, 2):
        make_wav(tmp_path / "in" / f"{n} - One More Time.wav")
    reviewed = threading.Event()

    def by_sound(path, key, digest):
        if path.name.startswith("2"):
            assert reviewed.wait(10), "the first file was not offered while the second one ran"
        return [match()], 1

    def review_one(*args):
        reviewed.set()
        return original(*args)

    original = cli.review_one
    monkeypatch.setattr(cli, "by_sound", by_sound)
    monkeypatch.setattr(cli, "review_one", review_one)
    press("enter", "enter", "b", "enter")
    run(monkeypatch, "run", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off", "--dry-run")
    assert len(cli.DB(tmp_path / "lib").rows("approved")) == 2


def test_sent_back_files_are_identified_again(monkeypatch, tmp_path, make_wav, online, press):
    make_wav(tmp_path / "in" / "One More Time.wav")
    better = match(id="2", title="Another", fp=None)
    searches = []

    def by_text(artist, title, limit=10):
        searches.append(limit)
        return [better] if limit == 25 else []

    monkeypatch.setattr(cli, "by_text", by_text)
    press("r", "=try harder", "enter", "enter", "enter")
    run(monkeypatch, "run", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off", "--dry-run")
    ((_, _, data, _, _),) = cli.DB(tmp_path / "lib").rows("approved")
    assert searches == [10, 25]
    assert [c["id"] for c in data["cands"]] == ["2", "1"]  # the rejected one goes last
    assert data["meta"]["title"] == "Another"


def test_strong_matches_are_offered_together(monkeypatch, tmp_path, make_wav, online, press):
    for n in range(6):
        make_wav(tmp_path / "in" / f"{n}" / "Daft Punk - One More Time.wav")
    lib = tmp_path / "lib"
    run(monkeypatch, "scan", tmp_path / "in", "-l", lib, "--ai", "off")
    press("down", " ", "enter", "x", "enter")  # mark number 2, approve the rest; then skip it
    run(monkeypatch, "review", "-l", lib, "--ai", "off", "--keep-duplicates")
    db = cli.DB(lib)
    assert len(db.rows("approved")) == 5
    assert [r[0].parent.name for r in db.rows("skipped")] == ["1"]


def test_search_edit_and_back(monkeypatch, tmp_path, make_wav, online, press):
    make_wav(tmp_path / "in" / "a.wav")
    lib = tmp_path / "lib"
    monkeypatch.setattr(
        cli, "by_text", lambda a, t, n=10: [match(id=t, title=t, artist=a, fp=None)]
    )
    scan = ("run", tmp_path / "in", "-l", lib, "--ai", "off", "--dry-run")
    # search, look at the second match, then type everything by hand
    press("s", "=Queen", "enter", "=Flash", "enter", "down", "up")
    press("e", *["backspace"] * 40, "=Me", "enter", *["backspace"] * 40, "=Mine", "enter")
    press(*["backspace"] * 40, "enter", "=1999", "enter", "enter")
    run(monkeypatch, *scan)
    ((_, _, data, _, _),) = cli.DB(lib).rows("approved")
    assert data["cands"][0]["title"] == "Flash"
    assert (data["meta"]["artist"], data["meta"]["title"]) == ("Me", "Mine")
    assert data["meta"]["originaldate"] == "1999"


def test_review_needs_a_terminal(monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "review", "-l", tmp_path / "lib", "--ai", "off")
    assert "needs a terminal" in str(e.value)


def test_network_failures_stop_the_run(monkeypatch, tmp_path, make_wav, capsys):
    for n in range(8):
        make_wav(tmp_path / "in" / f"Song {n}.wav")

    def by_sound(path, key, digest):
        raise cli.NetError("down")

    monkeypatch.setattr(cli, "by_sound", by_sound)
    assert run(monkeypatch, "scan", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off") == 1
    assert "five network problems in a row" in capsys.readouterr().out


def test_duplicates_and_moved_files(monkeypatch, tmp_path, make_wav, online, press):
    """Copies are identified and filed once; a renamed file keeps its review."""
    songs, lib = tmp_path / "in", tmp_path / "lib"
    first = make_wav(songs / "a.wav", same=True)
    make_wav(songs / "b.wav", same=True)
    scan = ("scan", songs, "-l", lib, "--ai", "off")
    run(monkeypatch, *scan)
    db = cli.DB(lib)
    assert len(db.rows("pending")) == len(db.rows("duplicate")) == 1

    press("enter", "enter")
    run(monkeypatch, "review", "-l", lib, "--ai", "off")
    assert len(list(lib.rglob("*.wav"))) == 1

    for f in list(songs.iterdir()):
        f.unlink()
    renamed = make_wav(songs / "renamed.wav", same=True)
    monkeypatch.setattr(cli, "identify", None)  # must not be needed
    run(monkeypatch, *scan)
    assert renamed in [r[0] for r in db.rows("approved")]
    assert first not in [r[0] for r in db.rows("approved", "pending")]


def test_default_library(monkeypatch, tmp_path, make_wav, online, capsys):
    song = make_wav(tmp_path / "in" / "Daft Punk - One More Time.wav")
    lib, other = tmp_path / "lib", tmp_path / "other"
    with pytest.raises(SystemExit):
        run(monkeypatch, "scan", song.parent, "--ai", "off")
    assert "music-sort check -l FOLDER" in capsys.readouterr().err

    # it is saved as a full path, whatever folder it was given from
    monkeypatch.chdir(tmp_path)
    run(monkeypatch, "check", "-l", "lib", "--ai", "off")
    assert cli.store.load_config()["library"] == str(lib)
    assert not lib.exists()
    monkeypatch.chdir("/")

    # -l is for one run only
    run(monkeypatch, "scan", song.parent, "-l", other, "--ai", "off")
    assert not lib.exists() and cli.store.load_config()["library"] == str(lib)
    run(monkeypatch, "scan", song.parent, "--ai", "off")
    assert [r[0] for r in cli.DB(lib).rows("pending")] == [song]


def test_input_inside_the_library(monkeypatch, tmp_path, make_wav):
    song = make_wav(tmp_path / "lib" / "unsorted" / "a.wav")
    with pytest.raises(SystemExit, match="is in the library"):
        run(monkeypatch, "scan", song.parent, "-l", tmp_path / "lib", "--ai", "off")


def test_version(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "--version")
    assert e.value.code == 0
    assert re.fullmatch(r"music-sort \d+\.\S+\n", capsys.readouterr().out)
