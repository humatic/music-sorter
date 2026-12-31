"""Keeping songs with their album."""

import pytest

from music_sorter import cli, store

ARTIST = [{"name": "Ann", "artist": {"id": "ann", "name": "Ann"}}]
TITLES = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"]


def release(name, titles, kind=(), prefix="r"):
    tracks = [
        {
            "id": f"{name}-t{n}",
            "position": n,
            "title": title,
            "length": 1000,
            "recording": {"id": f"{prefix}-{title}", "title": title, "artist-credit": ARTIST},
        }
        for n, title in enumerate(titles, 1)
    ]
    group = {"id": f"g-{name}", "title": name, "primary-type": "Album", "secondary-types": kind}
    media = [{"position": 1, "track-count": len(tracks), "tracks": tracks}]
    return {
        "id": name,
        "title": name,
        "status": "Official",
        "date": "2001",
        "artist-credit": ARTIST,
        "release-group": {**group, "first-release-date": "2001"},
        "media": media,
    }


RELEASES = {
    "First": release("First", TITLES),
    # the same songs, but the hits have recordings of their own
    "Hits": release("Hits", ["Echo", "Foxtrot", "Zulu", "Yankee"], ["Compilation"], "h"),
}


@pytest.fixture
def lookups(monkeypatch):
    """A tiny MusicBrainz. Returns the list of what was asked."""
    asked = []

    def mb(path, **params):
        asked.append(path)
        kind, _, i = path.partition("/")
        if kind == "release":
            return RELEASES[i]
        if kind == "artist":
            return {"genres": []}
        found = {}
        for r in RELEASES.values():
            for t in r["media"][0]["tracks"]:
                rec = {**t["recording"], "length": t["length"]}
                found[rec["id"]] = {**rec, "releases": [r], "score": 100}
        if i:
            return found[i]
        return {"recordings": [r for r in found.values() if r["title"] in params["query"]]}

    monkeypatch.setattr(cli, "mb", mb)
    return asked


def test_enrich_prefers_the_album_you_had(lookups):
    match = {"id": "h-Echo", "title": "Echo", "artist": "Ann"}
    assert cli.enrich(match)["album"] == "Hits"
    m = cli.enrich(match, "First (Deluxe Edition)")
    assert (m["album"], m["track"], m["mb_recording"]) == ("First", 5, "r-Echo")
    assert cli.enrich(match, "Hits")["album"] == "Hits"
    assert cli.enrich(match, "Something else")["album"] == "Hits"


@pytest.mark.parametrize(
    "a, b, same",
    [
        (("Echo", "", 100), ("Echo", "", 104), True),
        (("Echo", "", 100), ("Echo", "live", 104), False),
        (("Echo", "", 100), ("Echo", "", 130), False),
        (("Echo", "", 100), ("Echo", "", 0), False),
        (("Interlude 1", "", 100), ("Interlude 2", "", 100), False),
    ],
)
def test_same_song(a, b, same):
    assert cli.same_song(a, b) is same


def test_same_album():
    assert cli.same_album("The Album (Deluxe Edition)", "The Album")
    assert cli.same_album("The Album CD2", "The Album")
    assert not cli.same_album("Greatest Hits 1", "Greatest Hits 2")


@pytest.fixture
def add(tmp_path, make_wav):
    """Puts an accepted song in the library."""
    db = cli.DB(tmp_path / "lib")

    def add(folder, title, album):
        path = make_wav(tmp_path / "in" / folder / f"{title}.wav")
        r = RELEASES[album]
        (track,) = [t for t in r["media"][0]["tracks"] if t["title"] == title]
        meta = {
            "title": title,
            "artist": "Ann",
            "artists": ["Ann"],
            "artist_ids": ["ann"],
            "main": "Ann",
            "mb_recording": track["recording"]["id"],
            **cli.album_fields(r, track["id"]),
        }
        data = {"meta": meta, "tags": cli.read_file(path)}
        db.put(path, path.stat(), store.content_hash(path), "approved", data)
        return path

    add.db = db
    return add


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "lib"
    return lambda: sorted(str(f.relative_to(lib)) for f in lib.rglob("*.wav"))


def save(add):
    args = cli.argparse.Namespace(album_min=3, artist_min=3, keep_duplicates=False, no_art=True)
    assert cli.apply_plan(add.db, args, cli.plan_library(add.db, args))[1] == {}


def test_the_same_song_on_two_albums(add, library, monkeypatch):
    """Both albums keep it, but a loose copy is still a duplicate."""
    monkeypatch.setitem(RELEASES, "Second", release("Second", ["Alpha", "Kilo", "Lima"]))
    for title in TITLES[:3]:
        add("First", title, "First")
    for title in ("Alpha", "Kilo", "Lima"):
        add("Second", title, "Second")
    save(add)
    assert len(library()) == 6
    monkeypatch.setitem(RELEASES, "Single", release("Single", ["Alpha"]))
    add("loose", "Alpha", "Single")
    save(add)
    assert len(library()) == 6
