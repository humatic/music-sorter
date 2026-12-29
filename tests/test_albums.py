"""Keeping songs with their album, and bringing back those that got separated."""

import sys

import pytest

from music_sorter import albums, cli, store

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

    def add(folder, title, album, old_album="", keep=False):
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
        if keep:
            meta = {**cli.manual_meta("Ann", title), "keep": True}
        data = {"meta": meta, "length": 1, "hints": [], "cands": []}
        data["tags"] = {**cli.read_file(path), "album": old_album}
        db.put(path, path.stat(), store.content_hash(path), "approved", data)
        return path

    add.db = db
    return add


@pytest.fixture
def run(monkeypatch, tmp_path):
    def run(*flags):
        argv = ["music-sort", "albums", "-l", str(tmp_path / "lib"), "--no-art", *flags]
        monkeypatch.setattr(sys, "argv", argv)
        return cli.main()

    return run


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "lib"
    return lambda: sorted(str(f.relative_to(lib)) for f in lib.rglob("*.wav"))


FOUR = [f"Ann/2001 - First/0{n} - Ann - {t}.wav" for n, t in enumerate(TITLES[:4], 1)]


def test_move_and_undo(add, run, library, lookups, press, tmp_path):
    for title in TITLES[:4]:
        add("First", title, "First")
    echo = add("First", "Echo", "Hits")  # the rest of its folder is on the album
    add("Downloads", "Foxtrot", "Hits")  # might be anything
    press("enter")
    assert run() == 0
    assert library() == [*FOUR, "Ann/2001 - First/05 - Ann - Echo.wav", "Ann/Ann - Foxtrot.wav"]
    copy = tmp_path / "lib" / "Ann/2001 - First/05 - Ann - Echo.wav"
    assert cli.tag_meta(copy)["album"] == "First" and cli.tag_meta(copy)["track"] == 5
    assert cli.check_copy(echo, copy, add.db.load(echo)["meta"]) is None

    # what was left is not offered again, unless asked for
    assert run() == 0
    press(" ", "enter")
    assert run("--rescan") == 0
    assert "Ann/2001 - First/06 - Ann - Foxtrot.wav" in library()


def test_undo_puts_songs_back(add, run, library, lookups, press, monkeypatch):
    for title in TITLES[:4]:
        add("First", title, "First")
    add("First", "Echo", "Hits")
    other = cli.Path("Ann/Ann - Echo.wav")
    seen = []
    review_album = cli.review_album
    twice = []

    def spy(session, *args):
        session.finish()
        seen.append(str(other) in library())
        return review_album(session, *args)

    found = albums.find

    def two(*args):  # a second album to look at, so that there is a moment to undo
        result, missed = found(*args)
        twice.append(albums.Album("x", RELEASES["Hits"], 1, 2, "Ann", []))
        return [*result, *twice], missed

    monkeypatch.setattr(albums, "find", two)
    monkeypatch.setattr(cli, "review_album", spy)
    press("enter", "z", "x", "enter")
    assert run() == 0
    assert seen == [True, False, True, True]
    assert library() == [*FOUR, str(other)]


def test_moves_without_the_original(add, run, library, lookups, press):
    for title in TITLES[:4]:
        add("First", title, "First")
    echo = add("First", "Echo", "Hits")
    press("x")
    run()  # saves everything
    echo.unlink()
    press("enter")
    assert run("--rescan") == 0
    assert "Ann/2001 - First/05 - Ann - Echo.wav" in library()


def find(add, **more):
    args = cli.argparse.Namespace(
        album_min=3, artist_min=3, keep_duplicates=False, no_art=True, rescan=False, **more
    )
    cli.apply_plan(add.db, args, cli.plan_library(add.db, args))
    found, missed = albums.find(add.db, args)
    assert not missed
    return {(s.meta["title"], a.release["id"]): s.why for a in found for s in a.strays}


def test_what_is_offered(add, lookups):
    for title in TITLES[:4]:
        add("First", title, "First")
    add("elsewhere", "Echo", "Hits", old_album="First")
    add("elsewhere", "Foxtrot", "Hits", old_album="Hits")  # it is where it was
    assert find(add) == {("Echo", "First"): albums.TAGS}


def test_a_real_greatest_hits_stays_together(add, lookups):
    for title in TITLES[:4]:
        add("First", title, "First")
    for title in ("Echo", "Foxtrot", "Zulu", "Yankee"):
        add("Hits", title, "Hits")
    assert find(add) == {}


def test_songs_the_user_typed_in_are_left_alone(add, lookups):
    for title in TITLES[:4]:
        add("First", title, "First")
    add("First", "Echo", "Hits", keep=True)
    assert find(add) == {}


def test_nothing_is_looked_up_without_a_reason(add, lookups):
    for title in TITLES[:4]:
        add("First", title, "First")
    assert find(add) == {}
    assert lookups == []


def test_the_same_song_on_two_albums(add, library, monkeypatch):
    """Both albums keep it, but a loose copy is still a duplicate."""
    monkeypatch.setitem(RELEASES, "Second", release("Second", ["Alpha", "Kilo", "Lima"]))
    for title in TITLES[:3]:
        add("First", title, "First")
    for title in ("Alpha", "Kilo", "Lima"):
        add("Second", title, "Second")
    find(add)
    assert len(library()) == 6
    monkeypatch.setitem(RELEASES, "Single", release("Single", ["Alpha"]))
    add("loose", "Alpha", "Single")
    find(add)
    assert len(library()) == 6


def test_a_remix_stays_where_it_is(add, lookups, monkeypatch):
    """Even if the album misses the song itself, and the old tags and folder name that album."""
    mix = "Echo (Bird Shake mix)"
    monkeypatch.setitem(RELEASES, "Remixes", release("Remixes", [mix], prefix="m"))
    for title in TITLES[:4]:
        add("First", title, "First")
    path = add("First", mix, "Remixes", old_album="First")
    data = add.db.load(path)
    add.db.save(path, "approved", {**data, "tags": {**data["tags"], "title": "Echo"}})
    assert find(add) == {}


def test_albums_without_a_folder_are_left_alone(add, lookups):
    add("x", "Alpha", "First")
    add("x", "Bravo", "First")
    add("y", "Echo", "Hits")
    assert find(add) == {}
