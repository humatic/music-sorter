import json
import sqlite3
import time

import pytest

from music_sorter import cli, store


@pytest.fixture
def db(tmp_path):
    return store.DB(tmp_path / "lib")


def test_hash_depends_on_contents_only(tmp_path, make_wav):
    a, b = make_wav(tmp_path / "a.wav", same=True), make_wav(tmp_path / "b.wav", same=True)
    assert store.content_hash(a) == store.content_hash(b)
    assert store.content_hash(a) != store.content_hash(make_wav(tmp_path / "c.wav"))


def test_progress_is_kept_per_library(tmp_path, db, make_wav):
    song = make_wav(tmp_path / "in" / "a.wav")
    db.put(song, song.stat(), "h", "pending", {"n": 1})
    db.save(song, "approved", {"n": 2})
    assert store.DB(tmp_path / "lib").rows("approved") == [(song, "approved", {"n": 2}, None, None)]
    assert store.DB(tmp_path / "other").rows("approved") == []


def test_claim(tmp_path, db, make_wav):
    a, b, c = (make_wav(tmp_path / name, same=True) for name in ("a.wav", "b.wav", "c.wav"))
    assert db.claim("h", a) == (None, None)
    assert db.claim("h", b) == ("duplicate", a)  # even before `a` has been saved
    db.put(a, a.stat(), "h", "approved", {})
    assert store.DB(tmp_path / "lib").claim("h", c) == ("duplicate", a)
    a.unlink()
    assert store.DB(tmp_path / "lib").claim("h", c) == ("moved", a)


def test_cache(monkeypatch):
    cache = store.Cache()
    cache.put("k", b"v")
    assert cache.get("k") == cache.get("k", days=1) == b"v"
    now = time.time()
    monkeypatch.setattr(store.time, "time", lambda: now + 2 * store.DAY)
    assert cache.get("k", days=1) is None
    assert store.Cache(fresh=True).get("k") is None


def test_musicbrainz_is_asked_once(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "http", lambda url, **k: calls.append(url) or b'{"a": 1}')
    assert cli.mb("recording/1") == cli.mb("recording/1") == {"a": 1}
    assert len(calls) == 1


def test_old_settings_are_moved():
    store.OLD_CONFIG.write_text('{"key": "k"}')
    assert store.load_config() == {"key": "k"}
    assert not store.OLD_CONFIG.exists()
    store.save_config({"key": "k2"})
    assert store.load_config() == {"key": "k2"}


def test_old_progress_is_imported(tmp_path, make_wav):
    song = make_wav(tmp_path / "a.wav")
    old = tmp_path / "lib" / store.OLD_STATE
    old.parent.mkdir(parents=True)
    c = sqlite3.connect(old)
    c.execute(
        "CREATE TABLE files(path TEXT PRIMARY KEY, size INT, "
        "mtime REAL, status TEXT, data TEXT, lib_path TEXT, built TEXT)"
    )
    for path in (song, tmp_path / "gone.wav"):
        values = (str(path), 1, 2.0, "approved", json.dumps({"n": 1}), "x", "y")
        c.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?)", values)
    c.commit()
    c.close()
    for _ in range(2):  # the second time there is nothing left to do
        db = store.DB(tmp_path / "lib")
        assert len(db.rows("approved")) == 2
    assert db.hashes() == {song: store.content_hash(song), tmp_path / "gone.wav": None}
