import shlex
import shutil
import subprocess
import sys

import pytest

from music_sorter import cli, store
from music_sorter.audio import audio_hash

META = {**cli.manual_meta("Björk", "Jóga", "Homogenic", "1997"), "track": 2, "tracks": 10}
ART = b"\xff\xd8\xff" + bytes(5000)
FORMATS = {
    "mp3": ["-c:a", "libmp3lame"],
    "flac": [],
    "ogg": ["-c:a", "libvorbis"],
    "opus": ["-c:a", "libopus"],
    "m4a": ["-c:a", "aac"],
    "wma": ["-c:a", "wmav2"],
    "wav": [],
    "aiff": [],
    "wv": ["-c:a", "wavpack"],
}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make the files")
@pytest.mark.parametrize("kind", FORMATS)
def test_audio_hash_ignores_tags_but_not_damage(tmp_path, kind):
    song, copy = tmp_path / f"a.{kind}", tmp_path / f"b.{kind}"
    source = ["-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-metadata", "title=Old"]
    subprocess.run(["ffmpeg", "-loglevel", "error", *source, *FORMATS[kind], song], check=True)
    shutil.copyfile(song, copy)
    cli.write_tags(copy, META, ART)
    assert song.read_bytes() != copy.read_bytes()
    assert audio_hash(song) == audio_hash(copy)
    assert cli.check_copy(song, copy, META) is None
    assert "another title" in cli.check_copy(song, copy, {**META, "title": "Other"})

    data = bytearray(copy.read_bytes())
    if kind in ("mp3", "flac", "wav", "wv"):  # one flipped bit, well inside the audio
        at = data.index(song.read_bytes()[-3000:-2900])
        data[at] ^= 1
        copy.write_bytes(data)
        assert audio_hash(song) != audio_hash(copy)
    copy.write_bytes(copy.read_bytes()[: len(data) // 2])  # cut off
    known = {store.content_hash(song): [("approved", {"meta": META}, copy, None)]}
    assert cli.verify_file(song, known)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make the files")
@pytest.mark.parametrize("kind", FORMATS)
def test_tag_meta(tmp_path, kind):
    """What we write can be read back, in every format."""
    song = tmp_path / f"a.{kind}"
    source = ["-f", "lavfi", "-i", "sine=duration=1"]
    subprocess.run(["ffmpeg", "-loglevel", "error", *source, *FORMATS[kind], song], check=True)
    meta = {**META, "genre": "Pop", "disc": 1, "discs": 2}
    cli.write_tags(song, meta, None)
    assert cli.tag_meta(song) == meta
    various = {"albumartist": "Various Artists", "albumartist_main": "Various Artists", "va": True}
    cli.write_tags(song, {**meta, **various}, None)
    assert cli.tag_meta(song) == {**meta, **various}


def test_no_audio_is_never_equal(tmp_path):
    empty = tmp_path / "a.mp3"
    empty.write_bytes(b"")
    with pytest.raises(ValueError):
        audio_hash(empty)


@pytest.fixture
def verify(monkeypatch, tmp_path):
    def verify(*paths):
        argv = ["music-sort", "verify", *(paths or [tmp_path / "in"]), "-l", tmp_path / "lib"]
        monkeypatch.setattr(sys, "argv", [str(a) for a in argv])
        code = cli.main()
        return code, (store.HOME / "verify.txt").read_text()

    return verify


@pytest.fixture
def filed(tmp_path, make_wav):
    """A song in the library, and its original."""
    song = make_wav(tmp_path / "in" / "a.wav")
    db = cli.DB(tmp_path / "lib")
    data = {"meta": cli.manual_meta("A", "One"), "tags": cli.read_file(song)}
    db.put(song, song.stat(), store.content_hash(song), "approved", data)
    args = cli.argparse.Namespace(album_min=3, artist_min=3, keep_duplicates=False, no_art=True)
    cli.apply_plan(db, args, cli.plan_library(db, args))
    return song, tmp_path / "lib" / "Various Artists" / "A - One.wav", db


def test_verified(tmp_path, filed, verify, capsys):
    song, _, _ = filed
    shutil.copy(song, tmp_path / "in" / "same.wav")  # a duplicate is in the library too
    (tmp_path / "in" / "cover.jpg").write_bytes(b"x")
    code, listed = verify()
    assert code == 0
    assert "Verified: 2 of 2" in listed and "NOT MUSIC" in listed
    out = capsys.readouterr().out
    assert "VERIFIED" in out and "NOT VERIFIED" not in out and "1 .jpg" in out
    # the folder may have been moved since
    (tmp_path / "in").rename(tmp_path / "elsewhere")
    assert verify(tmp_path / "elsewhere")[0] == 0


def test_verify_finds_what_is_wrong(tmp_path, filed, verify, make_wav):
    song, copy, db = filed

    def expect(text):
        code, listed = verify()
        assert code == 1 and "NOT VERIFIED" in listed
        assert text in listed

    good = copy.read_bytes()
    copy.write_bytes(good.replace(b"\x01\x00" * 50, b"\x02\x00" * 50, 1))
    expect("audio of its copy is different")
    copy.unlink()
    expect("copy is missing")
    copy.symlink_to(song)
    expect("only a link")
    copy.unlink()
    copy.write_bytes(good)
    assert verify()[0] == 0

    new = make_wav(tmp_path / "in" / "new.wav")
    expect("never identified")
    reasons = {"pending": "not reviewed", "skipped": "you skipped", "error": "failed"}
    for status, text in reasons.items():
        db.put(new, new.stat(), store.content_hash(new), status, {"error": "x"})
        expect(text)
    db.put(new, new.stat(), store.content_hash(new), "approved", {"meta": {}})
    expect("another version")
    new.unlink()
    (tmp_path / "in" / "b.aac").write_bytes(b"x")
    expect("format is not supported")


def test_verify_notices_a_library_inside_the_folder(tmp_path, filed, verify):
    code, listed = verify(tmp_path)
    assert code == 1 and "the library itself" in listed
    with pytest.raises(SystemExit):
        verify(tmp_path / "lib")


def test_nothing_is_not_verified(tmp_path, filed, verify):
    (tmp_path / "empty").mkdir()
    assert verify(tmp_path / "empty")[0] == 1


def test_verify_says_how_to_get_a_skipped_song_back(tmp_path, filed, verify, make_wav, capsys):
    _, _, db = filed
    skipped = make_wav(tmp_path / "in" / "it's this one.wav")
    db.put(skipped, skipped.stat(), store.content_hash(skipped), "skipped", {})

    def command():
        capsys.readouterr()
        assert verify()[0] == 1
        return shlex.split(capsys.readouterr().out.splitlines()[-1])

    expected = ["music-sort", "run", str(skipped), "--rescan"]
    assert command() == [*expected, "-l", str(db.lib)]
    store.save_config({"library": str(db.lib)})
    assert command() == expected
