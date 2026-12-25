import json
import threading
import time
from pathlib import Path

import pytest

from music_sorter import cli, jobs

PATH = Path("/music/Daft Punk - One More Time.mp3")
TAGS = {"title": "", "artist": "", "album": "", "genre": ""}
HINT = {"artist": "Daft Punk", "title": "One More Time", "album": "", "src": "tags"}


@pytest.fixture
def model(monkeypatch):
    """Pretend a model is installed. Returns a function that sets what it says."""

    def says(text):
        text = text if isinstance(text, str) else json.dumps(text)
        sent = []

        def http(url, data=None, **kwargs):
            sent.append(json.loads(data))
            return json.dumps({"message": {"content": text}}).encode()

        monkeypatch.setattr(cli, "http", http)
        return sent

    cli._ai["name"] = "test"
    return says


def ranked():
    base = {"artist": "Daft Punk", "length": 320, "note": "", "sources": 50, "acoustid": "a"}
    cands = [
        {**base, "id": "1", "title": "One More Time", "fp": 0.95},
        {**base, "id": "2", "title": "Aerodynamic", "fp": 0.5},
    ]
    return cli.rank(cands, [HINT], 320, "")


def test_ai_hints(model):
    sent = model({"guesses": [{"artist": "Daft Punk", "title": "One More Time", "album": ""}]})
    assert cli.ai_hints(PATH, TAGS) == [{**HINT, "src": "AI"}]
    assert sent[0]["think"] is False


def test_answers_with_words_around_the_json(model):
    model('Sure!\n```json\n{"guesses": [{"artist": "A", "title": "B"}]}\n```')
    assert cli.ai_hints(PATH, TAGS)[0]["title"] == "B"


def test_check_agrees(model):
    model({"reason": "same", "verdict": "match", "number": 1})
    matches = ranked()
    assert cli.ai_check(PATH, TAGS, 320, matches)["verdict"] == "match"
    assert matches[0]["strong"] and matches[0]["ai"] == "yes"


@pytest.mark.parametrize(
    "answer",
    [
        {"reason": "", "verdict": "none", "number": 0},
        {"reason": "", "verdict": "unclear", "number": 0},
        {"reason": "", "verdict": "match", "number": 2},
        {"reason": "", "verdict": "match", "number": 9},
        "no JSON at all",
    ],
)
def test_check_holds_back_a_strong_match(model, answer):
    model(answer)
    matches = ranked()
    assert matches[0]["strong"]
    cli.ai_check(PATH, TAGS, 320, matches)
    assert not any(c["strong"] for c in matches)


def test_check_cannot_make_a_match_strong(model):
    model({"reason": "", "verdict": "match", "number": 2})
    matches = ranked()
    cli.ai_check(PATH, TAGS, 320, matches)
    assert not next(c for c in matches if c["id"] == "2")["strong"]


def test_matches_stay_strong_without_ai():
    matches = ranked()
    assert cli.ai_check(PATH, TAGS, 320, matches) is None
    assert matches[0]["strong"]


def test_ai_is_turned_off_after_repeated_failures(model):
    model("nonsense")
    for _ in range(3):
        assert cli.ai_hints(PATH, TAGS) == []
    assert cli._ai["name"] is None
    assert "AI turned off" in cli.notices["AI"]


@pytest.mark.parametrize(
    "installed, wanted, expected",
    [
        (["llama3:8b", "gemma4:e4b", "gemma4:12b"], None, "gemma4:12b"),
        (["nomic-embed-text:latest", "llama3:8b"], None, "llama3:8b"),
        (["gemma4:31b-cloud"], None, None),
        (["gemma4:12b", "llama3:8b"], "llama3", "llama3:8b"),
        (["gemma4:12b"], "llama3", None),
    ],
)
def test_choose_model(monkeypatch, installed, wanted, expected):
    reply = json.dumps({"models": [{"name": n} for n in installed]}).encode()
    monkeypatch.setattr(cli, "http", lambda *a, **k: reply)
    assert cli.choose_model(wanted) == expected


def test_gate_spaces_calls_out_and_lets_the_user_go_first():
    gate, order, threads = jobs.Gate(), [], []

    def call(name):
        if name.startswith("worker"):
            jobs._here.job = jobs.Job(name)
        with gate.turn("test", gap=0.1):
            order.append((name, time.monotonic()))

    call("first")
    for n in range(3):
        threads.append(threading.Thread(target=call, args=(f"worker {n}",)))
        threads[-1].start()
    time.sleep(0.02)
    call("user")
    for t in threads:
        t.join()
    assert [name for name, _ in order][1] == "user"
    times = [at for _, at in order]
    assert all(b - a >= 0.09 for a, b in zip(times, times[1:]))
