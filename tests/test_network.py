"""Waiting out problems with the services."""

import io
import sys
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from music_sorter import cli, jobs, store
from music_sorter.cli import http  # the real one, before the tests replace it

URL = "https://musicbrainz.org/x"


@pytest.fixture
def server(monkeypatch):
    """Answers requests with server.answer(url), and notes when they came."""
    monkeypatch.setattr(cli, "_gates", {})
    monkeypatch.setattr(jobs, "notices", {})
    monkeypatch.setattr(jobs, "BACKOFF", (0.01, 0.02, 0.03))
    monkeypatch.setattr(cli, "BACKOFF", (0.01, 0.02, 0.03))
    server = SimpleNamespace(calls=[], at_once=0, most=0, answer=lambda url: b"ok")
    lock = threading.Lock()

    def urlopen(req, timeout):
        with lock:
            server.calls.append(req.full_url)
            server.agent = req.get_header("User-agent")
            server.at_once += 1
            server.most = max(server.most, server.at_once)
        try:
            answer = server.answer(req.full_url)
        finally:
            with lock:
                server.at_once -= 1
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "", {}, io.BytesIO(b""))
        return io.BytesIO(answer)

    monkeypatch.setattr(cli.urllib.request, "urlopen", urlopen)
    return server


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(jobs._here, "job", jobs.Job("a song"), raising=False)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(jobs, "notices", {})
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: clock.now))
    return clock


def fail(gate, began, **more):
    return gate.failed("MusicBrainz", began, "HTTP 503", **more)


def test_outage(clock):
    """After four failures in a row: 1, 2, 5, 10, 30, 30... seconds. The end after 10 minutes."""
    gate, pauses, warned = jobs.Gate(), [], []
    assert [fail(gate, clock.now) for _ in range(3)] == [False] * 3
    assert gate.free_at == 0
    with pytest.raises(jobs.Fatal, match="MusicBrainz has not worked for 10 minutes.*HTTP 503"):
        while fail(gate, clock.now):
            pauses.append(gate.free_at - clock.now)
            warned.append(bool(jobs.notices))
            clock.now = gate.free_at
    assert pauses[:8] == [1, 2, 5, 10, 30, 30, 30, 30]
    assert sum(pauses) == 600
    assert warned[:7] == [False] * 4 + [True] * 3  # only once it has lasted

    gate.worked("MusicBrainz")
    assert not jobs.notices and not gate.out


def test_what_counts_as_a_failure_in_a_row(clock):
    gate = jobs.Gate()
    for _ in range(9):  # busy, but some get through
        assert not any(fail(gate, clock.now) for _ in range(3))
        clock.now += 1
        gate.worked("MusicBrainz")
    fail(gate, clock.now - 1)  # sent before the last one that got through
    assert gate.failures == 0

    # four requests that time out together are an outage, but a fifth doesn't make it worse
    began, clock.now = clock.now, clock.now + 20
    assert [fail(gate, began + n) for n in range(4)] == [False] * 3 + [True]
    assert fail(gate, began + 4)
    assert gate.failures == 4
    clock.now += 1
    fail(gate, clock.now, asked=90)  # the service may ask for more time
    assert gate.free_at - clock.now == 90


@pytest.mark.parametrize("problem", [503, 429, OSError("no route")])
def test_workers_keep_trying(server, worker, problem):
    def answer(url):
        if len(server.calls) <= 12:
            if isinstance(problem, int):
                return problem
            raise problem
        return b"finally"

    server.answer = answer
    assert http(URL) == b"finally"
    assert len(server.calls) == 13


def test_the_user_does_not_wait_that_long(server):
    server.answer = lambda url: 503
    with pytest.raises(cli.NetError, match="HTTP 503"):
        http(URL)
    assert len(server.calls) == 4


def test_a_refusal_is_not_an_outage(server, worker):
    server.answer = lambda url: 404
    with pytest.raises(cli.NetError, match="HTTP 404"):
        http(URL)
    assert len(server.calls) == 1


def test_one_bad_request_does_not_stop_the_rest(server, worker):
    def answer(url):
        if url.endswith("bad"):
            cli._gates["musicbrainz.org"].worked_at = time.monotonic() + 1  # others get through
            return 500
        return b"ok"

    server.answer = answer
    with pytest.raises(cli.NetError):
        http(URL + "/bad")
    assert len(server.calls) == cli.PATIENCE + 1
    assert http(URL) == b"ok"


@pytest.fixture
def run(monkeypatch, tmp_path, make_wav, server):
    """Runs on eight songs that each need one request."""
    for n in range(8):
        make_wav(tmp_path / "in" / f"Song {n}.wav")

    def by_sound(path, key, digest):
        http(f"{URL}/{path.stem[-1]}")
        c = {"id": path.stem, "title": path.stem, "artist": path.stem, "length": 1, "note": ""}
        return [{**c, "fp": 0.95, "sources": 50, "acoustid": "a"}], 1

    monkeypatch.setattr(cli, "by_sound", by_sound)
    monkeypatch.setattr(cli, "by_text", lambda *a: [])
    monkeypatch.setattr(cli, "enrich", lambda c, *a: cli.manual_meta(c["artist"], c["title"]))

    def run(command):
        lib = str(tmp_path / "lib")
        argv = ["music-sort", command, str(tmp_path / "in"), "-l", lib, "--ai", "off"]
        monkeypatch.setattr(sys, "argv", argv)
        return cli.main(), cli.DB(lib)

    return run


def test_a_busy_service_only_delays_its_own_requests(server, run, monkeypatch):
    """One in three is turned down, but nobody else waits and there is no warning."""
    held = []
    monkeypatch.setattr(jobs.Gate, "hold", lambda *a: held.append(a))
    server.answer = lambda url: 503 if len(server.calls) % 3 == 0 else b"ok"
    code, db = run("scan")
    assert code == 0 and len(db.rows("pending")) == 8
    assert not held and not any("down" in name for name in jobs.notices)


def test_a_run_survives_an_outage(server, run):
    def answer(url):
        time.sleep(0.002)
        return 503 if 2 < len(server.calls) < 40 else b"ok"

    server.answer = answer
    code, db = run("scan")
    assert code == 0
    assert len(db.rows("pending")) == 8 and not db.failures()
    assert len(server.calls) < 50  # the workers don't all keep trying


def test_a_long_outage_stops_the_run_until_tried_again(server, run, monkeypatch, capsys, press):
    monkeypatch.setattr(jobs, "GIVE_UP", 0.3)
    server.answer = lambda url: 503
    code, db = run("scan")
    out = " ".join(capsys.readouterr().out.replace("│", " ").split())
    assert code == 1
    assert "Stopped early: MusicBrainz has not worked for" in out and "HTTP 503" in out
    assert "Not identified yet: 4 files" in out
    assert (store.HOME / "failed.txt").exists()

    # it stops again, but then the service is back
    try_again = cli.Session.try_again

    def back(session):
        server.answer = lambda url: b"ok"
        try_again(session)

    monkeypatch.setattr(cli.Session, "try_again", back)
    monkeypatch.setattr(cli, "BULK", 99)  # one at a time
    press("t", *["enter"] * 9)
    code, db = run("run")
    assert code == 0
    assert len(db.rows("approved")) == 8


def test_contact(server, monkeypatch, tmp_path):
    """The project page is sent, unless the user gives something else."""
    http(URL)
    assert "( https://github.com/humatic/music-sorter )" in server.agent
    argv = ["music-sort", "check", "--ai", "off", "--contact", "me@example.com"]
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    http(URL)
    assert "( me@example.com )" in server.agent
