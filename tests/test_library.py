import struct
from pathlib import Path

import mutagen
import pytest

from music_sorter import cli


def meta(title, artist="Daft Punk", album="Discovery", track=None):
    m = cli.manual_meta(artist, title, album, "2001")
    return {**m, "track": track} if track else m


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("AC/DC", "AC-DC"),
        ("Who? What*", "Who What"),
        ("Alive: 2007", "Alive - 2007"),
        ("...", "Unknown"),
        ("CON", "_CON"),
    ],
)
def test_safe(raw, expected):
    assert cli.safe(raw) == expected


def test_plan_layout():
    items = [(n, meta(f"Song {n}", track=n), ".mp3") for n in (1, 2, 3)]
    items += [
        ("same artist", meta("Loose", album=""), ".mp3"),
        ("one-off", meta("Hey Ya!", artist="Outkast", album=""), ".mp3"),
    ]
    plan = cli.plan_layout(items, album_min=3, artist_min=3)
    assert plan == {
        1: Path("Daft Punk/2001 - Discovery/01 - Daft Punk - Song 1.mp3"),
        2: Path("Daft Punk/2001 - Discovery/02 - Daft Punk - Song 2.mp3"),
        3: Path("Daft Punk/2001 - Discovery/03 - Daft Punk - Song 3.mp3"),
        "same artist": Path("Daft Punk/Daft Punk - Loose.mp3"),
        "one-off": Path("Various Artists/Outkast - Hey Ya!.mp3"),
    }


def test_plan_layout_numbers_discs_only_when_there_are_several():
    items = [(n, {**meta(f"Song {n}", track=n), "disc": n}, ".mp3") for n in (1, 2, 3)]
    plan = cli.plan_layout(items, album_min=3, artist_min=3)
    assert plan[2] == Path("Daft Punk/2001 - Discovery/2-02 - Daft Punk - Song 2.mp3")


def test_write_tags_id3(tmp_path, make_wav):
    song = make_wav(tmp_path / "a.wav")
    cli.write_tags(song, meta("One More Time", track=1), b"\xff\xd8\xff")
    tags = cli.read_file(song)
    assert (tags["artist"], tags["title"], tags["album"]) == (
        "Daft Punk",
        "One More Time",
        "Discovery",
    )
    assert mutagen.File(song).tags.getall("APIC")


def test_write_tags_vorbis(tmp_path):
    song = tmp_path / "a.flac"
    rate_channels_bits_samples = (44100 << 44) | (1 << 41) | (15 << 36) | 44100
    info = struct.pack(">HH6xQ16x", 4096, 4096, rate_channels_bits_samples)
    song.write_bytes(b"fLaC\x80\x00\x00\x22" + info)
    cli.write_tags(song, meta("One More Time", track=1), b"\xff\xd8\xff")
    f = mutagen.File(song)
    assert f["title"] == ["One More Time"]
    assert f["tracknumber"] == ["1"]
    assert len(f.pictures) == 1


@pytest.mark.parametrize("by, main, va", [("Various Artists", "A", True), ("B", "B", None)])
def test_tag_meta_goes_by_the_album_artist(tmp_path, make_wav, by, main, va):
    song = make_wav(tmp_path / "a.wav")
    cli.write_tags(song, {**cli.manual_meta("A", "One", "Hits"), "albumartist": by}, None)
    meta = cli.tag_meta(song)  # there is no compilation flag here
    assert (meta["albumartist"], meta["main"], meta.get("va")) == (by, main, va)
