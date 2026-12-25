import sys
import threading

import pytest

from music_sorter import cli


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["music-sort", *map(str, argv)])
    cli.main()


def test_help(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "--help")
    assert e.value.code == 0
    assert "usage: music-sort" in capsys.readouterr().out


def test_library_is_required(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "build")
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


def answers(monkeypatch, *replies):
    replies = iter(replies)
    monkeypatch.setattr("builtins.input", lambda prompt: next(replies))


def test_scan_review_build(monkeypatch, tmp_path, make_wav, online):
    """The whole flow, one step at a time."""
    song = make_wav(tmp_path / "in" / "Daft Punk - One More Time.wav")
    original = song.read_bytes()
    lib = tmp_path / "lib"

    run(monkeypatch, "scan", song.parent, "-l", lib, "--ai", "off")
    assert [r[0] for r in cli.DB(lib).rows("pending")] == [song]

    answers(monkeypatch, "")
    run(monkeypatch, "review", "-l", lib, "--ai", "off")
    assert [r[0] for r in cli.DB(lib).rows("approved")] == [song]

    built = lib / "Various Artists" / "Daft Punk - One More Time.wav"
    run(monkeypatch, "build", "-l", lib, "--dry-run")
    assert not built.exists()

    answers(monkeypatch, "y")
    run(monkeypatch, "build", "-l", lib, "--no-art")
    assert cli.read_file(built)["album"] == "Discovery"
    assert song.read_bytes() == original


def test_review_starts_before_identifying_ends(monkeypatch, tmp_path, make_wav, online):
    for n in (1, 2):
        make_wav(tmp_path / "in" / f"{n} - One More Time.wav")
    reviewed = threading.Event()

    def by_sound(path, key, digest):
        if path.name.startswith("2"):
            assert reviewed.wait(10), "the first file was not offered while the second one ran"
        return [match()], 1

    def answer(prompt):
        reviewed.set()
        return ""

    monkeypatch.setattr(cli, "by_sound", by_sound)
    monkeypatch.setattr("builtins.input", answer)
    run(monkeypatch, "run", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off", "--dry-run")
    assert len(cli.DB(tmp_path / "lib").rows("approved")) == 2


def test_sent_back_files_are_identified_again(monkeypatch, tmp_path, make_wav, online):
    make_wav(tmp_path / "in" / "One More Time.wav")
    better = match(id="2", title="Another", fp=None)
    searches = []

    def by_text(artist, title, limit=10):
        searches.append(limit)
        return [better] if limit == 25 else []

    monkeypatch.setattr(cli, "by_text", by_text)
    answers(monkeypatch, "r", "try harder", "")
    run(monkeypatch, "run", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off", "--dry-run")
    ((_, _, data, _, _),) = cli.DB(tmp_path / "lib").rows("approved")
    assert searches == [10, 25]
    assert [c["id"] for c in data["cands"]] == ["2", "1"]  # the rejected one goes last
    assert data["meta"]["title"] == "Another"


def test_strong_matches_are_offered_together(monkeypatch, tmp_path, make_wav, online):
    for n in range(6):
        make_wav(tmp_path / "in" / f"{n}" / "Daft Punk - One More Time.wav")
    lib = tmp_path / "lib"
    run(monkeypatch, "scan", tmp_path / "in", "-l", lib, "--ai", "off")
    answers(monkeypatch, "2", "x")  # check number 2, approve the rest; then skip it
    run(monkeypatch, "review", "-l", lib, "--ai", "off")
    db = cli.DB(lib)
    assert (len(db.rows("approved")), len(db.rows("skipped"))) == (5, 1)


def test_network_failures_stop_the_run(monkeypatch, tmp_path, make_wav):
    for n in range(8):
        make_wav(tmp_path / "in" / f"Song {n}.wav")

    def by_sound(path, key, digest):
        raise cli.NetError("down")

    monkeypatch.setattr(cli, "by_sound", by_sound)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, "scan", tmp_path / "in", "-l", tmp_path / "lib", "--ai", "off")
    assert "Five network failures" in str(e.value)


def test_duplicates_and_moved_files(monkeypatch, tmp_path, make_wav, online):
    """Copies are identified and filed once; a renamed file keeps its review."""
    songs, lib = tmp_path / "in", tmp_path / "lib"
    first = make_wav(songs / "a.wav", same=True)
    make_wav(songs / "b.wav", same=True)
    scan = ("scan", songs, "-l", lib, "--ai", "off")
    run(monkeypatch, *scan)
    db = cli.DB(lib)
    assert len(db.rows("pending")) == len(db.rows("duplicate")) == 1

    answers(monkeypatch, "", "y")
    run(monkeypatch, "review", "-l", lib, "--ai", "off")
    run(monkeypatch, "build", "-l", lib, "--no-art")
    assert len(list(lib.rglob("*.wav"))) == 1

    for f in list(songs.iterdir()):
        f.unlink()
    renamed = make_wav(songs / "renamed.wav", same=True)
    monkeypatch.setattr(cli, "identify", None)  # must not be needed
    run(monkeypatch, *scan)
    assert renamed in [r[0] for r in db.rows("approved")]
    assert first not in [r[0] for r in db.rows("approved", "pending")]
