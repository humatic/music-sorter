import wave

import pytest

from music_sorter import cli


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Keep tests off the network and away from the user's saved settings."""

    def no_network(url, *args, **kwargs):
        raise cli.NetError(f"network used in a test: {url}")

    monkeypatch.setattr(cli, "http", no_network)
    monkeypatch.setattr(cli, "CONFIG", tmp_path / "config.json")
    monkeypatch.setattr(cli, "CONTACT", cli.CONTACT)
    monkeypatch.setattr(cli, "_ai", {"name": None, "all": [], "failures": 0, "error": ""})
    monkeypatch.setattr(cli, "_ui", {"jobs": None, "prompt": None})
    monkeypatch.setattr(cli, "notices", {})
    monkeypatch.delenv("ACOUSTID_KEY", raising=False)


@pytest.fixture
def make_wav():
    """Write one second of silence to a path."""

    def make(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 8000)
        return path

    return make
