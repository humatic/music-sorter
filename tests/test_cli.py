import sys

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


def test_scan_review_build(monkeypatch, tmp_path, make_wav):
    """The whole flow, with a stand-in for the online lookup."""
    song = make_wav(tmp_path / "in" / "Daft Punk - One More Time.wav")
    original = song.read_bytes()
    lib = tmp_path / "lib"
    match = {"id": "1", "title": "One More Time", "artist": "Daft Punk", "length": 1}
    match.update(note="", fp=0.95, sources=50, acoustid="a")
    monkeypatch.setattr(cli, "by_sound", lambda path, key: ([match], 1))
    monkeypatch.setattr(
        cli, "enrich", lambda c, *a: cli.manual_meta(c["artist"], c["title"], "Discovery", "2001")
    )

    run(monkeypatch, "scan", song.parent, "-l", lib, "--ai", "off")
    assert [r[0] for r in cli.DB(lib).rows("pending")] == [song]

    monkeypatch.setattr("builtins.input", lambda prompt: "")  # Enter = approve all shown
    run(monkeypatch, "review", "-l", lib)
    assert [r[0] for r in cli.DB(lib).rows("approved")] == [song]

    built = lib / "Various Artists" / "Daft Punk - One More Time.wav"
    run(monkeypatch, "build", "-l", lib, "--dry-run")
    assert not built.exists()

    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    run(monkeypatch, "build", "-l", lib, "--no-art")
    assert cli.read_file(built)["album"] == "Discovery"
    assert song.read_bytes() == original
