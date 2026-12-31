"""Weighing your own tags and folders against MusicBrainz."""

import sys
from pathlib import Path

import mutagen
import pytest
from mutagen import id3

from music_sorter import cli, folders

NAMES = {"ann": "Ann Lee", "bob": "Bob", "va": "Various Artists"}
TITLES = ["Alpha Dawn", "Bravo Night", "Charlie Moon", "Delta Rain", "Echo Valley", "Foxtrot Sun"]


def credit(*ids):
    return [{"name": NAMES[i], "artist": {"id": i, "name": NAMES[i]}} for i in ids]


def release(i, name, titles, kind=(), date="2001", genres=(), prefix="r", by="ann"):
    tracks = [
        {
            "id": f"{i}-t{n}",
            "position": n,
            "title": title,
            "length": 1000,
            "recording": {
                "id": f"{prefix}-{title}",
                "title": title,
                "artist-credit": credit(by),
                "disambiguation": "",
            },
        }
        for n, title in enumerate(titles, 1)
    ]
    return {
        "id": i,
        "title": name,
        "status": "Official",
        "date": date,
        "track-count": len(tracks),
        "artist-credit": credit(by),
        "release-group": {
            "id": f"g-{name}",
            "title": name,
            "primary-type": "Album",
            "secondary-types": list(kind),
            "first-release-date": date,
            "genres": [{"name": g, "count": n} for g, n in genres],
        },
        "media": [{"position": 1, "track-count": len(tracks), "tracks": tracks}],
    }


@pytest.fixture
def music(monkeypatch):
    """A tiny MusicBrainz, to put releases in. What was asked is in music.asked."""

    class Music(dict):
        asked, genres, down = [], {}, False

        def add(self, *args, **more):
            r = release(*args, **more)
            self[r["id"]] = r

    music = Music()
    music.asked, music.genres = [], {}

    def mb(path, **params):
        music.asked.append((path, params.get("query", "")))
        if music.down:
            raise cli.NetError("musicbrainz.org answered HTTP 503")
        kind, _, i = path.partition("/")
        if kind == "artist":
            return {"genres": []}
        if kind == "release" and i:
            if i not in music:
                raise cli.NetError("musicbrainz.org answered HTTP 404")
            return music[i]
        if kind == "release":
            words = params["query"].split("(")[1].split(")")[0].lower()
            return {"releases": [r for r in music.values() if r["title"].lower() == words]}
        found = {}
        for r in music.values():
            for t in r["media"][0]["tracks"]:
                rec = found.setdefault(t["recording"]["id"], {**t["recording"], "releases": []})
                rec["releases"].append(r)
                rec["genres"] = music.genres.get(t["title"], [])
        return found[i] if i else {"recordings": []}

    monkeypatch.setattr(cli, "mb", mb)
    monkeypatch.setattr(cli, "cover", lambda m: b"\xff\xd8\xffnew")
    return music


@pytest.fixture
def song(monkeypatch, tmp_path, make_wav):
    """Makes a file with tags. It sounds like the recording `heard`, if that is given."""
    sounds = {}

    def by_sound(path, key, digest):
        i = sounds.get(path)
        if not i:
            return [], 1
        c = {"id": i, "title": i[2:], "artist": NAMES["ann"], "length": 1, "note": ""}
        return [{**c, "fp": 0.95, "sources": 50, "acoustid": "a"}], 1

    def make(name, heard="", **tags):
        path = make_wav(tmp_path / "old" / f"{name}.wav")
        f = mutagen.File(path)
        f.add_tags()
        for frame, value in tags.items():
            f.tags.add(getattr(id3, frame)(encoding=3, text=[value]))
        f.save()
        sounds[path] = heard
        return path

    monkeypatch.setattr(cli, "by_sound", by_sound)
    monkeypatch.setattr(cli, "by_text", lambda *a: [])
    make.sounds = sounds
    return make


@pytest.fixture
def run(monkeypatch, tmp_path):
    def run(command="scan", root="old", *flags):
        paths = [tmp_path / root] if command != "review" else []
        argv = ["music-sort", command, *paths, "-l", tmp_path / "lib", "--ai", "off", *flags]
        monkeypatch.setattr(sys, "argv", [str(a) for a in argv])
        return cli.main()

    return run


@pytest.fixture
def found(tmp_path):
    """What was decided: {file name: data}."""
    return lambda *status: {
        r[0].stem: r[2] for r in cli.DB(tmp_path / "lib").rows(*(status or ("pending",)))
    }


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "lib"
    return lambda: sorted(str(f.relative_to(lib)) for f in lib.rglob("*.wav"))


def album(song, name="First", titles=TITLES[:4], folder=None, **tags):
    for n, title in enumerate(titles, 1):
        given = {"TIT2": title, "TPE1": "Ann Lee", "TALB": name, **tags}
        song(f"{folder or 'Ann Lee/' + name}/{title}", f"r-{title}", **given)


# ---------------------------------------------------------------- one name against another
@pytest.mark.parametrize(
    "mine, theirs, kind",
    [
        ("", "Echo", "fill"),
        ("Track 01", "Echo", "fill"),
        ("Echo", "", "same"),
        ("Smels Like Teen Spirit", "Smells Like Teen Spirit", "fix"),
        ("Led Zepplin", "Led Zeppelin", "fix"),
        ("Baba O'Reilly", "Baba O’Riley", "fix"),
        ("Beatles", "The Beatles", "fix"),
        ("Beatles, The", "The Beatles", "fix"),
        ("Beyonce", "Beyoncé", "fix"),
        ("hey jude", "Hey Jude", "fix"),
        ("07. Echo (Official Video)", "Echo", "fix"),
        ("Several Species of Small Furry", "Several Species of Small Furry Animals", "fix"),
        # not worth changing
        ("Come As You Are", "Come as You Are", "same"),
        ("Don't Stop", "Don’t Stop", "same"),
        ("Crazy (feat. Jay-Z)", "Crazy", "same"),
        ("Echo (2009 Remaster)", "Echo", "same"),
        ("Echo - Remastered 2009", "Echo", "same"),
        ("Echo (Album Version)", "Echo", "same"),
        # something else, however much it looks the same
        ("You Know I'm Good", "You Know I'm No Good", "conflict"),
        ("Echo (Live)", "Echo", "conflict"),
        ("Interlude 1", "Interlude 2", "conflict"),
        ("Volume II", "Volume III", "conflict"),
        ("Kid A", "Kid B", "conflict"),
        ("Angie", "Angel", "conflict"),
        ("Love Story (Taylor's Version)", "Love Story", "conflict"),
        ("Teenage Wasteland", "Baba O’Riley", "conflict"),
    ],
)
def test_decide(mine, theirs, kind):
    choice = folders.decide(mine, theirs, backed=True)
    assert choice.kind == kind
    assert choice.value == (theirs if kind in ("fill", "fix") else mine)


def test_a_correction_needs_something_to_back_it_up():
    assert folders.decide("Led Zepplin", "Led Zeppelin", backed=False).kind == "conflict"


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("First (Deluxe Edition)", "First", True),
        ("Frist Album", "First Album", True),
        ("Led Zeppelin II", "Led Zeppelin III", False),
        ("Led Zeppelin II", "Led Zeppelin 2", True),
        ("Hits (Vol. 1)", "Hits (Vol. 2)", False),
        ("The Best of Rock", "The Best of Soul", False),
        ("", "", False),
    ],
)
def test_same_title(a, b, same):
    assert folders.same_title(a, b) is same


@pytest.mark.parametrize(
    "mine, votes, expected",
    [
        ("Polka", [[["shoegaze", 9]], [], []], "Shoegaze"),
        ("Polka", [[["shoegaze", 1]], [], []], "Polka"),  # one vote says little
        ("", [[["shoegaze", 1]], [], []], "Shoegaze"),  # but more than nothing
        ("Polka", [[["shoegaze", 1]], [["dream pop", 5]], [["pop", 1]]], "Dream Pop"),
        ("Rock", [[["alternative rock", 9]], [], []], "Rock"),
        ("Pop", [[["shoegaze", 9], ["pop", 1]], [], []], "Shoegaze"),
        ("Pop", [[["shoegaze", 9], ["pop", 4]], [], []], "Pop"),
        ("Other", [[["shoegaze", 1]], [], []], "Shoegaze"),
        ("Polka", [], "Polka"),
    ],
)
def test_genre(mine, votes, expected):
    assert folders.pick_genre(mine, votes) == expected


# ---------------------------------------------------------------- which files belong together
def grouped(files, root="/m"):
    blank = dict.fromkeys(cli.TAG_KEYS, "")
    files = {Path(p): {**blank, **t} for p, t in files.items()}
    units = folders.group(files, folders.home_of(min(files)), Path(root))
    return [(u.album, u.artist, len(u.tagged), len(u.joined)) for u in units]


def test_group():
    def many(folder, n, **tags):
        return {f"{folder}/{tags.get('album', 'x')} {i}.mp3": tags for i in range(n)}

    first = many("/m/Ann/First", 4, artist="Ann", album="First")
    stray = {"/m/Ann/First/a.mp3": {"album": "Hits"}, "/m/Ann/First/b.mp3": {}}
    assert grouped({**first, **stray}) == [("First", "Ann", 4, 2)]
    assert grouped(many("/m/Ann/First", 4)) == [("First", "Ann", 0, 4)]
    assert grouped(many("/m/Rock/Ann", 4, artist="Ann")) == []  # the folder of an artist

    # a folder with a bit of everything: only what has the same album is together
    mess = {**many("/m/Downloads", 3, album="First", artist="Ann"), **many("/m/Downloads", 9)}
    assert grouped(mess) == [("First", "Ann", 3, 0)]
    volumes = {**many("/m/Ann", 3, album="Songs I"), **many("/m/Ann", 3, album="Songs II")}
    assert sorted(u[0] for u in grouped(volumes)) == ["Songs I", "Songs II"]


def test_discs_are_one_album():
    files = {
        f"/m/Ann/First/CD{d}/0{n} x.mp3": {"album": f"First CD{d}", "artist": "Ann"}
        for d in (1, 2)
        for n in (1, 2)
    }
    assert grouped(files) == [("First", "Ann", 4, 0)]


@pytest.mark.parametrize("root", ["/m", "/m/Ann", "/m/Ann/First"])
def test_folders_are_understood_wherever_the_scan_starts(root):
    tags = dict.fromkeys(cli.TAG_KEYS, "")
    hints = cli.make_hints(Path("/m/Ann/First/05 Echo.mp3"), Path(root), tags)
    assert ("Ann", "Echo", "First") in [(h["artist"], h["title"], h["album"]) for h in hints]


def test_a_folder_of_compilations_is_not_an_artist():
    tags = dict.fromkeys(cli.TAG_KEYS, "")
    path = Path("/m/Various Artists/Now 42/05 Echo.mp3")
    hints = cli.make_hints(path, Path("/m"), tags)
    assert {(h["artist"], h["album"]) for h in hints} == {("", "Now 42")}


def test_names_above_your_home_are_never_used(monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: Path("/home/me"))
    tags = dict.fromkeys(cli.TAG_KEYS, "")
    hints = cli.make_hints(Path("/home/me/First/05 Echo.mp3"), Path("/home/me/First"), tags)
    assert "me" not in {h["artist"] for h in hints}


def test_your_own_album_comes_before_the_guess_of_the_ai():
    hints = [{"album": "Hits", "src": "AI"}, {"album": "First", "src": "tags"}]
    assert cli.album_hint({"hints": hints}) == "First"
    assert cli.album_hint({"hints": hints[:1]}) == "Hits"


# ---------------------------------------------------------------- whole folders
def test_an_album_stays_together(music, song, run, found):
    """Even if a song is better known from a greatest hits, or has the wrong album in its tags."""
    music.add("first", "First", TITLES, genres=[("shoegaze", 9)])
    music.add("hits", "Hits", TITLES[3:5], ["Compilation"], prefix="h")
    album(song)
    song("Ann Lee/First/05 x", f"h-{TITLES[4]}", TIT2=TITLES[4], TPE1="Ann Lee", TALB="Hits")
    song("Ann Lee/First/06 y", f"r-{TITLES[5]}", TIT2=TITLES[5], TPE1="Ann Lee")
    run()
    songs = found()
    assert {d["meta"]["album"] for d in songs.values()} == {"First"}
    assert sorted(d["meta"]["track"] for d in songs.values()) == [1, 2, 3, 4, 5, 6]
    assert {d["meta"]["genre"] for d in songs.values()} == {"Shoegaze"}
    # the one that said something else is for the user to look at
    assert [name for name, d in songs.items() if d["conflicts"]] == ["05 x"]
    assert not cli.is_strong(songs["05 x"]) and cli.is_strong(songs["06 y"])


def test_one_edition_for_the_whole_folder(music, song, run, found):
    more = [TITLES[0], TITLES[1], "Bonus Beat", TITLES[2]]
    music.add("plain", "First", TITLES[:3])
    music.add("deluxe", "First", more, date="2002")
    album(song, titles=more)
    run()
    songs = found().values()
    assert {d["meta"]["mb_release"] for d in songs} == {"deluxe"}
    assert sorted(d["meta"]["track"] for d in songs) == [1, 2, 3, 4]


def test_the_edition_without_songs_that_you_miss(music, song, run, found):
    music.add("deluxe", "First", [*TITLES, "Bonus Beat"])
    music.add("plain", "First", TITLES[:4], date="2002")
    album(song)
    run()
    assert {d["meta"]["mb_release"] for d in found().values()} == {"plain"}


def test_an_album_that_musicbrainz_does_not_have(music, song, run, found, library, press):
    music.add("other", "Other Record", TITLES)
    album(song, "Garage Tapes", TRCK="3/9", TDRC="1998")
    run()
    songs = found()
    for d in songs.values():
        assert (d["meta"]["album"], d["meta"]["track"]) == ("Garage Tapes", 3)
        assert d["meta"]["date"] == "1998" and not d["conflicts"]
        assert "mb_release" not in d["meta"]
    press("enter", "enter")
    run("review")
    assert {str(Path(p).parent) for p in library()} == {"Ann Lee/1998 - Garage Tapes"}


def test_an_album_under_another_name(music, song, run, found, library, press):
    """It is kept under your name, and a switches it for all songs."""
    music.add("white", "The Beatles", TITLES[:4])
    album(song, "White Album")
    run()
    assert {d["meta"]["album"] for d in found().values()} == {"White Album"}
    assert all(d["conflicts"] == ["album"] for d in found().values())
    press("a", "a", "a", " ", " ", " ", " ", "enter", "enter")
    run("review")
    assert len(library()) == 4
    assert {str(Path(p).parent) for p in library()} == {"Ann Lee/2001 - The Beatles"}


def test_mistakes_are_fixed_and_differences_kept(music, song, run, found):
    music.add("first", "First Album", TITLES[:4])
    names = ["Alpha Dwan", "bravo night", "Charlie Moon", "Rain Song"]
    for title, name in zip(TITLES, names):
        artist = "Ann Le" if title == TITLES[2] else "Ann Lee"
        song(f"x/y/{title}", f"r-{title}", TIT2=name, TPE1=artist, TALB="Frist Album")
    run()
    songs = found()
    assert [songs[t]["meta"]["title"] for t in TITLES[:4]] == [*TITLES[:3], "Rain Song"]
    assert {d["meta"]["album"] for d in songs.values()} == {"First Album"}
    assert songs[TITLES[3]]["conflicts"] == ["title"]
    fixed = songs[TITLES[0]]["changes"]
    assert {"field": "title", "old": "Alpha Dwan", "new": "Alpha Dawn", "kind": "fix"} in fixed


def test_the_rest_of_the_album_knows_how_the_artist_is_spelled():
    def usual(mine, theirs, songs=4):
        paths = {Path(str(n)) for n in range(songs)}
        return folders.usual_artist(
            mine, theirs, folders.Unit("", Path(), "X", "Ann Lee", paths, set())
        )

    assert usual("Ann Le", "Ann Lee") == "Ann Lee"
    assert usual("Ann Le", "") == ""  # nobody else says so
    assert usual("Ann Le", "Ann Lee", songs=2) == ""
    assert usual("Bob", "Ann Lee") == ""


def test_your_title_and_number_outweigh_another_song_with_the_same_sound(
    music, song, run, found, monkeypatch
):
    """AcoustID may name several songs. One that is on the album is not better for that."""
    music.add("first", "First", TITLES)
    music.add("single", TITLES[1], [TITLES[1]], prefix="s")
    album(song, TRCK="")
    path = song("Ann Lee/First/x", TIT2=TITLES[1], TPE1="Ann Lee", TALB="First", TRCK="2")
    by_sound = cli.by_sound

    def two(p, key, digest):
        if p != path:
            return by_sound(p, key, digest)
        c = {"artist": "Ann Lee", "length": 1, "note": "", "fp": 0.95, "sources": 50}
        c["acoustid"] = "a"
        right, wrong = (f"s-{TITLES[1]}", TITLES[1]), (f"r-{TITLES[5]}", TITLES[5])
        return [{**c, "id": i, "title": title} for i, title in (right, wrong)], 1

    monkeypatch.setattr(cli, "by_sound", two)
    run()
    d = found()["x"]
    assert (d["meta"]["title"], d["meta"]["track"]) == (TITLES[1], 2)
    assert not d["conflicts"] and cli.is_strong(d)


def test_a_title_that_is_kept_keeps_its_number(music, song, run, found):
    music.add("first", "First", TITLES)
    album(song)
    song("Ann Lee/First/x", f"r-{TITLES[5]}", TIT2="Mine", TPE1="Ann Lee", TALB="First", TRCK="5")
    run()
    d = found()["x"]
    assert (d["meta"]["title"], d["meta"]["track"], d["conflicts"]) == ("Mine", 5, ["title"])
    said = f"title kept, but MusicBrainz says \u201c{TITLES[5]}\u201d"
    assert cli.song_changes(d).plain.startswith(said) and "track" not in cli.song_changes(d).plain
    folders.swap(d, "names")  # the title and the number go together
    assert (d["meta"]["title"], d["meta"]["track"]) == (TITLES[5], 6)
    assert f"title: Mine \u2192 {TITLES[5]}; track: 5 \u2192 6" in cli.song_changes(d).plain
    folders.swap(d, "names")
    assert (d["meta"]["title"], d["meta"]["track"]) == ("Mine", 5)


def test_a_mark_is_always_explained(music, song, run, found):
    music.add("first", "First", TITLES[:4])
    album(song, titles=TITLES[:3])
    song("Ann Lee/First/04 - Delta Rain")
    run()
    d = found()["04 - Delta Rain"]
    assert not d["conflicts"]
    assert cli.song_changes(d).plain.startswith("not sure that it is this song")


def test_older_decisions_are_made_again(music, song, run, found, tmp_path, monkeypatch):
    """Without scanning, and as if the earlier decision was never there."""
    music.add("first", "First", TITLES)
    album(song)
    run()
    db = cli.DB(tmp_path / "lib")
    (path,) = [r[0] for r in db.rows("pending") if r[0].stem == TITLES[0]]
    d = db.load(path)
    wrong = {**d["cands"][0], "id": f"r-{TITLES[5]}", "title": TITLES[5], "conf": 0.8}
    d["cands"].insert(0, {**wrong, "strong": False})
    d["meta"].update(track=6)
    db.save(path, "pending", {**d, "settled": True})
    monkeypatch.setattr(cli, "identify", None)  # must not be needed
    run()
    d = found()[TITLES[0]]
    assert d["cands"][0]["title"] == TITLES[0]
    assert (d["meta"]["track"], d["settled"]) == (1, folders.SETTLED)


def test_a_mixed_folder_is_left_alone(music, song, run, found):
    music.add("first", "First", TITLES[:3])
    music.add("second", "Second", TITLES[3:])
    for title in TITLES:
        song(f"Downloads/{title}", f"r-{title}", TIT2=title, TPE1="Ann Lee")
    run()
    assert [found()[t]["meta"]["album"] for t in TITLES] == ["First"] * 3 + ["Second"] * 3
    assert not any("unit" in d for d in found().values())


def test_songs_without_any_match_are_placed_by_their_album(music, song, run, found):
    music.add("first", "First", TITLES[:4])
    album(song, titles=TITLES[:3])
    song("Ann Lee/First/04 - Delta Rain")
    run()
    d = found()["04 - Delta Rain"]
    assert (d["meta"]["title"], d["meta"]["track"]) == ("Delta Rain", 4)
    assert not cli.is_strong(d)  # nobody has heard it


# ---------------------------------------------------------------- songs on their own
def test_a_song_keeps_the_album_that_you_gave_it(music, song, run, found):
    music.add("other", "Other Record", TITLES)
    song("x/Echo", f"r-{TITLES[4]}", TIT2=TITLES[4], TPE1="Ann Lee", TALB="Garage Tapes")
    run()
    (d,) = found().values()
    assert d["meta"]["album"] == "Garage Tapes"
    assert d["conflicts"] == ["album"] and not cli.is_strong(d)
    folders.swap(d, "album")
    assert (d["meta"]["album"], d["meta"]["track"]) == ("Other Record", 5)
    folders.swap(d, "album")
    assert d["meta"]["album"] == "Garage Tapes" and "mb_release" not in d["meta"]


def test_nothing_that_you_had_is_erased(music, song, run, library, press, tmp_path):
    """Not even if MusicBrainz knows the song, but no release that it is on."""
    title = TITLES[0]
    music.add("first", "First", [title])
    music["first"]["media"].append({"position": 2, "tracks": []})
    old = {"TRCK": "5/12", "TPOS": "1/2", "TDRC": "1998", "TCON": "Polka", "TSRC": "X1"}
    path = song("x/a", f"r-{title}", TIT2=title, TPE1="Ann Lee", TALB="My Tape", **old)
    f = mutagen.File(path)
    f.tags.add(id3.APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=b"\xff\xd8\xffmine"))
    f.save()
    press("enter", "enter")
    run("run")
    (saved,) = library()
    tags = mutagen.File(tmp_path / "lib" / saved).tags
    kept = {k: str(tags[k]) for k in old}
    assert kept == old and str(tags["TALB"]) == "My Tape"
    assert [a.data for a in tags.getall("APIC")] == [b"\xff\xd8\xffmine"]


def test_missing_art_is_added(music, song, run, library, press, tmp_path):
    music.add("first", "First", TITLES[:1])
    song("x/a", f"r-{TITLES[0]}", TIT2=TITLES[0], TPE1="Ann Lee")
    press("enter", "enter")
    run("run")
    (saved,) = library()
    assert mutagen.File(tmp_path / "lib" / saved).tags.getall("APIC")


def test_a_doubtful_match_does_not_lend_its_ids():
    """Neither the title nor the artist is right, so it's likely another song."""
    tags = {**dict.fromkeys(cli.TAG_KEYS, ""), "title": "Mine", "artist": "Me"}
    top = {"id": "1", "title": "Theirs", "artist": "Them", "fp": 0.99, "note": ""}
    theirs = {**cli.manual_meta("Them", "Theirs", "Album"), "mb_recording": "1", "isrc": "X"}
    d = {"tags": tags, "cands": [top], "hints": [], "length": 1, "meta": theirs}
    folders.settle_loose(Path("/a.mp3"), d)
    assert (d["meta"]["artist"], d["meta"]["title"]) == ("Me", "Mine")
    assert "mb_recording" not in d["meta"] and not d["meta"].get("album")
    folders.swap(d, "names")
    assert (d["meta"]["title"], d["meta"]["mb_recording"]) == ("Theirs", "1")


def test_ids_that_are_in_the_tags_are_looked_up(music, song, run, found, monkeypatch):
    music.add("first", "First", TITLES[:1])
    i = "12345678-1234-1234-1234-123456789abc"
    music["first"]["media"][0]["tracks"][0]["recording"]["id"] = i
    song("x/a", TIT2=TITLES[0], TPE1="Ann Lee")
    read_file = cli.read_file
    monkeypatch.setattr(cli, "read_file", lambda p: {**read_file(p), "mb_recording": i})
    run()
    assert found()["a"]["meta"]["mb_recording"] == i


# ---------------------------------------------------------------- reviewing and carrying on
def test_review_of_an_album(music, song, run, found, library, press):
    """All at once, but for the songs that need a look. t switches to the other name."""
    music.add("first", "First", TITLES[:4])
    album(song, titles=TITLES[:3])
    for name in ("one", "two"):
        song(f"Ann Lee/First/{name}", f"r-{TITLES[3]}", TIT2=f"Tune {name}", TPE1="Ann Lee")
    run()
    # the last two are marked. Switch the names of one of them; the other comes up by itself
    press("down", "down", "down", "t", "enter", "t", "t", "enter", "1", "enter")
    run("review")
    assert [Path(p).name for p in library()] == [
        "01 - Ann Lee - Alpha Dawn.wav",
        "02 - Ann Lee - Bravo Night.wav",
        "03 - Ann Lee - Charlie Moon.wav",
        "04 - Ann Lee - Delta Rain.wav",
    ]  # and the other is the same song, so we are asked which one to keep
    titles = {d["meta"]["title"] for d in found("approved").values()}
    assert titles == {*TITLES[:4], "Tune two"}


def test_albums_are_offered_one_by_one(music, song, run, press, monkeypatch):
    """However many strong matches there are, and the marked song of one comes before the next."""
    music.add("first", "First", TITLES[:4])
    music.add("second", "Second", ["Golf", "Hotel", "India", "Juliet"])
    album(song)
    album(song, "Second", ["Golf", "Hotel", "India", "Juliet"])
    run()
    seen = []
    bulk_review, review_one = cli.bulk_review, cli.review_one

    def bulk(session, screen, paths, unit=None):
        seen.append([p.stem for p in paths])
        return bulk_review(session, screen, paths, unit)

    def one(session, screen, path, d):
        seen.append(path.stem)
        return review_one(session, screen, path, d)

    monkeypatch.setattr(cli, "bulk_review", bulk)
    monkeypatch.setattr(cli, "review_one", one)
    press(" ", "enter", "enter", "enter", "enter")
    run("review")
    assert seen == [TITLES[:4], TITLES[0], ["Golf", "Hotel", "India", "Juliet"]]


def test_undo_of_an_album(music, song, run, found, library, press):
    music.add("first", "First", TITLES[:4])
    album(song)
    press("enter", "z", "down", " ", "enter", "x", "enter")
    run("run")
    assert len(library()) == 3
    assert list(found("skipped")) == [TITLES[1]]


def test_picking_another_match_uses_its_names(music, song, run, found, library, press):
    music.add("first", "First", TITLES[:4])
    song("x/a", f"r-{TITLES[0]}", TIT2="Mine", TPE1="Me", TALB="Tape")
    press("s", "=Ann Lee", "enter", "=Bravo Night", "enter", "2", "enter")
    cli.by_text = lambda *a: [
        cli.as_candidate(
            {"id": f"r-{TITLES[1]}", "title": TITLES[1], "artist-credit": credit("ann")}
        )
    ]
    run("run")
    (d,) = found("approved").values()
    assert (d["meta"]["artist"], d["meta"]["title"]) == ("Ann Lee", "Bravo Night")
    assert d["meta"]["album"] == "Tape"


def test_a_song_that_is_sent_back_returns_to_its_album(music, song, run, found, press):
    music.add("first", "First", TITLES[:4])
    album(song)
    press(" ", "enter", "r", "enter", "enter", "enter")
    run("run")
    songs = found("approved")
    assert len(songs) == 4
    assert {(d["meta"]["album"], d["meta"]["mb_release"]) for d in songs.values()} == {
        ("First", "first")
    }


def test_a_later_song_joins_what_is_there(music, song, run, found, press):
    music.add("first", "First", TITLES[:5])
    music.add("again", "First", TITLES[:5], date="1999")
    album(song)
    press("enter", "enter")
    run("run")
    before = {d["meta"]["mb_release"] for d in found("approved").values()}
    song(f"Ann Lee/First/{TITLES[4]}", f"r-{TITLES[4]}", TIT2=TITLES[4], TPE1="Ann Lee")
    run()
    (d,) = found().values()
    assert {d["meta"]["mb_release"]} == before and d["meta"]["track"] == 5


def test_results_of_an_earlier_version_are_decided_about(
    music, song, run, found, library, press, tmp_path, monkeypatch
):
    """They have fewer tags, and what MusicBrainz says as the outcome. There is no need to
    scan again."""
    music.add("first", "First Album", TITLES[:4])
    album(song, "Frist Album", TCON="Polka", TDRC="1998")
    run()
    db = cli.DB(tmp_path / "lib")
    for path, status, d, _, _ in db.rows("pending"):
        old = {k: d[k] for k in ("cands", "hints", "length", "ai", "rejected", "root")}
        old["tags"] = {k: d["tags"][k] for k in ("title", "artist", "album", "genre", "bitrate")}
        old["tags"]["length"] = d["tags"]["length"]
        old["meta"] = {**cli.enrich(d["cands"][0]), "genre": "Pop"}
        old["meta"].pop("votes")
        db.save(path, status, old)
    monkeypatch.setattr(cli, "identify", None)  # must not be needed
    press("enter", "enter")
    run("review")
    assert len(library()) == 4
    for d in found("approved").values():
        assert (d["meta"]["album"], d["meta"]["genre"]) == ("First Album", "Polka")
        assert d["meta"]["date"] == "1998"


def test_an_album_waits_for_all_its_songs(music, song, run, found, monkeypatch):
    """Those of an interrupted run are decided about in the next one."""
    music.add("first", "First", TITLES[:4])
    album(song)
    settle = folders.settle

    def stop(*args):
        raise cli.Fatal("out of time")

    monkeypatch.setattr(folders, "settle", stop)
    assert run() == 1
    assert not any(d.get("settled") for d in found().values())
    monkeypatch.setattr(folders, "settle", settle)
    monkeypatch.setattr(cli, "identify", None)  # must not be needed
    assert run() == 0
    assert all(d["settled"] and d["unit"] for d in found().values())


def test_without_the_track_list_each_song_is_decided_by_itself(
    music, song, run, found, monkeypatch
):
    music.add("first", "First", TITLES[:4])
    album(song)
    monkeypatch.setattr(cli, "RETRIES", 0)
    find_release = folders.find_release

    def broken(*args):
        raise cli.NetError("musicbrainz.org answered HTTP 503")

    monkeypatch.setattr(folders, "find_release", broken)
    run()
    assert len(found()) == 4
    assert all("503" in d["folder_problem"] and not cli.is_strong(d) for d in found().values())
    monkeypatch.setattr(folders, "find_release", find_release)
    run()  # has another go
    assert all("folder_problem" not in d and cli.is_strong(d) for d in found().values())
