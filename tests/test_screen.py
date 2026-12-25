from pathlib import Path

import pytest
from prompt_toolkit.input import create_pipe_input
from rich.console import Group
from rich.text import Text

from music_sorter import cli, screen


@pytest.fixture
def ui(monkeypatch):
    """The real screen, with typing sent through ui.type()."""
    with create_pipe_input() as pipe:
        monkeypatch.setattr(screen, "create_input", lambda: pipe)
        with screen.Screen(lambda: (Text("work"), 3)) as s:
            s.type = pipe.send_text
            yield s


def test_keys(ui):
    ui.type("a\r\x1b[A\x1b[B ")
    assert [ui.key() for _ in range(5)] == ["a", "enter", "up", "down", " "]
    ui.type("\x1b")
    assert ui.key() == "escape"
    assert ui.key(until=lambda: True) is None


def test_text(ui):
    ui.type("Beyoncx\x7fé\r")
    assert ui.text("Artist") == "Beyoncé"
    ui.type("!\r")
    assert ui.text("Title", "Halo") == "Halo!"
    ui.type("\x1b")
    assert ui.text("Title", "Halo") is None


def test_ctrl_c_works_while_waiting(ui):
    ui.type("\x03")
    with pytest.raises(KeyboardInterrupt):
        ui.wait("Working", lambda: screen.time.sleep(1))


def test_wait_passes_on_results_and_errors(ui):
    assert ui.wait("Working", lambda: 1) == 1
    with pytest.raises(ZeroDivisionError):
        ui.wait("Working", lambda: 1 / 0)


@pytest.mark.parametrize("width, height", [(80, 24), (130, 40)])
def test_everything_fits(monkeypatch, ui, width, height):
    monkeypatch.setattr(type(screen.console), "width", width)
    monkeypatch.setattr(type(screen.console), "height", height)
    ui.work = lambda: (Text("work"), 7)
    match = {"artist": "A", "title": "T", "note": "", "conf": 0.9, "length": 60, "fp": None}
    tags = {"artist": "", "title": "", "album": ""}
    opinion = {"verdict": "match", "reason": "same"}
    data = {"tags": tags, "length": 60, "ai": opinion, "cands": [match] * 5, "meta": {}}
    data["meta"] = {"album": "The album"}
    facts = cli.file_facts_table(Path("/a/b.mp3"), data)
    ui.show("Your turn", Group(facts, "", cli.match_table(data, 0, 0)), cli.MATCH_KEYS)
    with screen.console.capture() as out:
        screen.console.print(ui.render(), height=height, width=width)
    for text in ("folder", "The album", " 5 ", "accept", "? help", "q quit"):
        assert text in out.get()
    assert "'message'" not in out.get()
