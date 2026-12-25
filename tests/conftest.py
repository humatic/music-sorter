import itertools
import sys
import time
import wave
from types import SimpleNamespace

import pytest

from music_sorter import cli, store
from music_sorter.jobs import console
from music_sorter.screen import Screen


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Keep tests off the network and away from the user's saved settings."""

    def no_network(url, *args, **kwargs):
        raise cli.NetError(f"network used in a test: {url}")

    monkeypatch.setattr(cli, "http", no_network)
    monkeypatch.setattr(store, "HOME", tmp_path / "home")
    monkeypatch.setattr(store, "OLD_CONFIG", tmp_path / "old.json")
    monkeypatch.setattr(cli, "CONTACT", cli.CONTACT)
    monkeypatch.setattr(cli, "_ai", {"name": None, "all": [], "failures": 0, "error": ""})
    monkeypatch.setattr(cli, "_ui", {"cache": store.Cache()})
    monkeypatch.setattr(cli, "notices", {})
    monkeypatch.delenv("ACOUSTID_KEY", raising=False)


@pytest.fixture
def make_wav():
    """Write one second of silence to a path. Each file is different, unless `same`."""
    count = itertools.count(1)

    def make(path, same=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(bytes([0 if same else next(count), 0]) * 8000)
        return path

    return make


@pytest.fixture
def press(monkeypatch):
    """Press keys on the review screen. "=text" types some text."""
    todo = []

    class Scripted(Screen):
        def __enter__(self):
            self.live = SimpleNamespace(refresh=lambda: None)
            return self

        def __exit__(self, *exc):
            assert exc[0] or not todo, f"keys not used: {todo}"

        def key(self, until=None):
            while until:
                if until():
                    return None
                time.sleep(0.01)
            with console.capture():
                console.print(self.render())
            return todo.pop(0)

        def forget(self):
            pass

        def wait(self, message, call):
            return call()

    def script(*keys):
        for key in keys:
            todo.extend(key[1:] if key.startswith("=") else [key])

    monkeypatch.setattr(cli, "Screen", Scripted)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    return script
