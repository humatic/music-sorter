"""Songs that are there twice, and files that want the same name."""

import pytest

from music_sorter import cli, duplicates, store

ONE, TWO = "Various Artists/A - One.wav", "Various Artists/A - One (2).wav"


@pytest.fixture
def twice(songs):
    """Two files of the same recording."""
    return songs("x/A - One", "y/A - One")


@pytest.fixture
def source(tmp_path):
    """Tells which original a file in the library was made from."""

    def source(name):
        def sound(path):
            return path.read_bytes()[100:200]  # past the header; the tags are at the end

        copy = sound(tmp_path / "lib" / name)
        return next(p.parent.name for p in (tmp_path / "in").rglob("*.wav") if sound(p) == copy)

    return source


@pytest.fixture
def asked(monkeypatch):
    """What was shown each time the user had to choose."""
    seen, choose_files = [], cli.choose_files

    def spy(session, screen, cluster, new=()):
        seen.append([r[0].parent.name for r in cluster.rows])
        return choose_files(session, screen, cluster, new)

    monkeypatch.setattr(cli, "choose_files", spy)
    monkeypatch.setattr(cli, "WORKERS", 1)  # in order
    return seen


@pytest.fixture
def filing(tmp_path, make_wav):
    """Files songs without a review: accept(path, title, ...), then save()."""
    db = cli.DB(tmp_path / "lib")
    args = cli.argparse.Namespace(album_min=3, artist_min=3, keep_duplicates=False, no_art=True)

    class Filing:
        def accept(self, name, title, recording="", **more):
            path = tmp_path / "in" / f"{name}.wav"
            if not path.exists():
                make_wav(path)
            meta = {**cli.manual_meta("A", title), "mb_recording": recording}
            data = {"meta": meta, "tags": cli.read_file(path), **more}
            db.put(path, path.stat(), store.content_hash(path), "approved", data)
            return path

        def save(self, skip=()):
            return cli.apply_plan(db, args, cli.plan_library(db, args, skip))[1]

        def titles(self):
            return {f.name: cli.read_file(f)["title"] for f in db.lib.rglob("*.wav")}

        def places(self):
            return {r[0].stem: cli.Path(r[3]).name if r[3] else None for r in db.rows("approved")}

    filing = Filing()
    filing.db = db
    return filing


# ---------------------------------------------------------------- choosing
@pytest.mark.parametrize(
    "keys, files, first",
    [("1", [ONE], "x"), ("2", [ONE], "y"), ("b", [TWO, ONE], "x"), (["enter"], [ONE], "x")],
)
def test_one_the_other_or_both(twice, run, library, press, asked, source, keys, files, first):
    press("enter", "enter", *keys, "enter")
    assert run() == 0
    assert asked == [["x", "y"]]
    assert library() == files
    assert source(ONE) == first  # the one that was there first keeps its name
    if len(files) == 2:
        assert source(TWO) == "y"
    run()  # it is remembered
    assert len(asked) == 1 and library() == files


def test_the_first_one_keeps_its_name(songs, run, library, press, source):
    songs("y/A - One")
    press("enter", "enter")
    run()
    songs("x/A - One")
    press("enter", "b", "enter")
    run()
    assert library() == [TWO, ONE]
    assert (source(ONE), source(TWO)) == ("y", "x")


def test_going_back_changes_nothing(twice, run, library, press, asked):
    press("enter", "enter", "escape", "x", "enter")
    run()
    assert len(asked) == 1 and library() == [ONE]
    assert len(cli.DB(cli.Path(twice[0]).parents[2] / "lib").rows("skipped")) == 1


def test_going_back_forgets_what_was_typed(twice, run, library, press, tmp_path):
    press("enter", "e", "enter", "enter", "=Hits", "enter", "enter", "escape", "enter", "2")
    press("enter")
    run()
    ((_, _, d, _, _),) = [r for r in cli.DB(tmp_path / "lib").rows("approved") if r[3]]
    assert "album" not in d["meta"]


def test_undo_brings_the_other_one_back(twice, run, library, press, asked, source):
    press("enter", "enter", "2", "z", "x", "enter")
    assert run() == 0
    assert library() == [ONE] and source(ONE) == "x"


def test_same_name_but_another_recording(twice, run, press, library, asked, monkeypatch):
    enrich = cli.enrich
    ids = iter(range(9))
    monkeypatch.setattr(cli, "enrich", lambda *a: {**enrich(*a), "mb_recording": str(next(ids))})
    press("enter", "enter", "b", "enter")
    run()
    assert len(asked) == 1 and library() == [TWO, ONE]


def test_in_a_list(songs, run, library, press, asked, source):
    """Both the ones that were there before, and those that are in the list twice."""
    songs("x/A - Song")
    press("enter", "enter")
    run()
    songs("y/A - Song", *(f"y/{c} - Song" for c in "BCDE"), "z/E - Song")
    run("scan")
    press("enter", "2", "escape")  # back to the list
    press("enter", "2", "b", "enter")
    run("review")
    assert asked == [["x", "y"], ["y", "z"]] * 2
    names = ["A", "B", "C", "D", "E"]
    assert library() == sorted(
        [f"Various Artists/{c} - Song.wav" for c in names] + ["Various Artists/E - Song (2).wav"]
    )
    assert source("Various Artists/A - Song.wav") == "y"


def test_a_third_file(songs, run, library, press, asked, source):
    songs("x/A - One", "y/A - One", "z/A - One")
    # keep both; then those two are ticked, and the third is not
    press("enter", "enter", "b", "enter", "enter", "enter")
    run()
    assert asked == [["x", "y"], ["x", "y", "z"]]
    assert library() == [TWO, ONE]
    assert (source(ONE), source(TWO)) == ("x", "y")


def test_something_has_to_be_kept(twice, run, library, press):
    press("enter", "enter", " ", "enter", " ", "enter", "enter")
    run()
    assert library() == [ONE]


def test_no_questions_with_keep_duplicates(twice, run, library, press, asked):
    press("enter", "enter", "enter")
    run("run", "--keep-duplicates")
    assert asked == [] and library() == [TWO, ONE]


def test_the_only_copy_stays(songs, run, library, press, source):
    (song,) = songs("x/A - One")
    press("enter", "enter")
    run()
    song.unlink()
    songs("y/A - One")
    press("enter", "2", "b", "enter")  # 2 is refused
    run()
    assert library() == [TWO, ONE]


def test_songs_accepted_without_a_choice(filing, run, library, press, asked):
    """By an earlier version, which picked one by itself."""
    filing.accept("x/a", "One", "r")
    filing.accept("y/a", "One", "r")
    filing.save()
    assert library() == [ONE]
    press("escape")
    run("review")  # not now
    assert library() == [ONE]
    press("b", "z", "b", "enter")
    run("review")
    assert library() == [TWO, ONE]
    run("review")
    assert len(asked) == 3


def test_verify_says_that_it_was_your_choice(twice, run, press, monkeypatch):
    press("enter", "enter", "1", "enter")
    run()
    lib = twice[0].parents[2] / "lib"
    monkeypatch.setattr(
        "sys.argv", ["music-sort", "verify", str(lib.parent / "in"), "-l", str(lib)]
    )
    assert cli.main() == 1
    assert "you kept another version" in (store.HOME / "verify.txt").read_text()


# ---------------------------------------------------------------- what counts as one
def row(name, title="One", recording="", library=None, bitrate=0, **meta):
    m = {**cli.manual_meta("A", title, meta.pop("album", "")), "mb_recording": recording, **meta}
    return (
        cli.Path(f"/{name}.mp3"),
        "approved",
        {"meta": m, "tags": {"bitrate": bitrate}},
        library,
        "",
    )


def found(*rows, new=None):
    new = new and {cli.Path(f"/{n}.mp3") for n in new}
    clusters = duplicates.find(list(rows), {}, 3, new)
    return [[r[0].stem for r in c.rows] for c in clusters]


def test_what_is_a_duplicate():
    assert found(row("a", recording="1"), row("b", "Uno", recording="1")) == [["a", "b"]]
    assert found(row("a", "It's One!"), row("b", "Its one")) == [["a", "b"]]
    assert found(row("a", "One"), row("b", "One (live)")) == []
    assert found(row("a"), row("b"), row("c", "Two"), new=["c"]) == []
    assert found(row("a"), row("b"), row("c"), new=["c"]) == [["a", "b", "c"]]


def test_albums_keep_their_own():
    first = [row(f"a{n}", f"S{n}", f"r{n}", album="First", track=n) for n in (1, 2, 3)]
    other = [("O1", "o1"), ("S1", "r1"), ("O2", "o2")]
    other = [row(f"b{n}", t, r, album="Other", track=n) for n, (t, r) in enumerate(other)]
    assert found(*first, *other) == []
    # one that isn't in an album is an alternative to both, but they aren't to each other
    loose = row("c", "S1", "r1", bitrate=900)
    (cluster,) = duplicates.find([*first, *other, loose], {}, 3)
    assert {p.stem for p in duplicates.suggest(cluster)} == {"a1", "b1"}
    # an album can have two songs with the same name
    assert found(*first, row("a4", "S1", "r4", album="First", track=4)) == []
    assert found(*first, row("a4", "S1", "r4", album="First", track=1)) == [["a1", "a4"]]


def test_the_best_one_is_suggested():
    def suggested(*rows):
        (cluster,) = duplicates.find(list(rows), {}, 3)
        return {p.stem for p in duplicates.suggest(cluster)}

    assert suggested(row("a", bitrate=1), row("b", bitrate=2)) == {"b"}
    assert suggested(row("a", bitrate=1), row("b", bitrate=1, library="/lib/b")) == {"b"}


def test_a_choice_holds_for_as_long_as_the_other_is_there(filing, library):
    beaten_by = {
        store.content_hash(filing.accept("x", "One", "r")): duplicates.name_of(
            cli.manual_meta("A", "One")
        )
    }
    filing.accept("y", "One", "r", beaten_by=beaten_by)
    filing.save()
    assert filing.places() == {"x": "A - One.wav", "y": None}
    x = filing.accept("x", "Another")  # it was a different song after all
    filing.save()
    assert filing.places() == {"x": "A - Another.wav", "y": "A - One.wav"}
    filing.accept("x", "One", "r")
    filing.save()
    assert filing.places() == {"x": "A - One.wav", "y": None}
    filing.db.save(x, "skipped", {})
    filing.save()
    assert filing.places() == {"y": "A - One (2).wav"}  # the copy of x is not ours any more


# ---------------------------------------------------------------- the same name
def test_a_song_that_could_not_be_saved_keeps_its_place(filing):
    """It has new tags, but its copy is still there with the old ones. Nobody may replace it."""
    x = filing.accept("x", "One")
    filing.save()
    filing.accept("x", "Two")
    filing.accept("y", "One")
    filing.save(skip={x})
    assert filing.titles() == {"A - One.wav": "One", "A - One (2).wav": "One"}
    assert filing.places() == {"x": "A - One.wav", "y": "A - One (2).wav"}
    filing.save()  # try again
    assert filing.titles() == {"A - Two.wav": "Two", "A - One.wav": "One"}


@pytest.mark.parametrize("names", ["xy", "yx"])
def test_a_copy_that_is_put_back_replaces_nothing(filing, monkeypatch, names):
    """The song that takes its place can be saved before or after it."""
    one, other = names
    x = filing.accept(one, "One")
    filing.save()
    filing.accept(one, "Two")
    filing.accept(other, "One")
    write_tags = cli.write_tags

    def broken(path, meta, art):
        if meta["title"] == "Two":
            raise OSError("disk full")
        return write_tags(path, meta, art)

    monkeypatch.setattr(cli, "write_tags", broken)
    assert list(filing.save()) == [x]
    assert filing.titles() == {"A - One.wav": "One", "A - One (2).wav": "One"}
    assert set(filing.places().values()) == {"A - One.wav", "A - One (2).wav"}
    assert [p for p, _ in filing.db.failures()] == [x]
    monkeypatch.setattr(cli, "write_tags", write_tags)
    filing.save()
    assert filing.places() == {one: "A - Two.wav", other: "A - One.wav"}


def test_a_file_that_is_not_ours_is_left_alone(filing, make_wav):
    theirs = make_wav(filing.db.lib / ONE)
    before = theirs.read_bytes()
    filing.accept("x", "One")
    filing.save()
    assert filing.places() == {"x": "A - One (2).wav"} and theirs.read_bytes() == before
