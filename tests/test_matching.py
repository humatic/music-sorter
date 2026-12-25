from pathlib import Path

import pytest

from music_sorter import cli

NO_TAGS = {"title": "", "artist": "", "album": "", "genre": ""}


def candidate(**changes):
    c = {"id": "1", "title": "One More Time", "artist": "Daft Punk", "length": 320}
    return {**c, "note": "", "fp": 0.95, "sources": 50, "acoustid": "a", **changes}


HINT = {"artist": "Daft Punk", "title": "One More Time", "album": "", "src": "tags"}


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Beyoncé", "beyonce"),
        ("Simon & Garfunkel", "simon and garfunkel"),
        ("Don't Stop", "dont stop"),
        ("Crazy (feat. Jay-Z)", "crazy"),
        (None, ""),
    ],
)
def test_norm(raw, expected):
    assert cli.norm(raw) == expected


def test_sim_ignores_word_order():
    assert cli.sim("Beatles, The", "The Beatles") == 1
    assert cli.sim("", "The Beatles") == 0


@pytest.mark.parametrize("junk", ["Track 01", "Unknown Artist", "www.example.com", " ", None])
def test_good_drops_junk_tags(junk):
    assert cli.good(junk) == ""


@pytest.mark.parametrize(
    "stem, first",
    [
        ("03_-_Daft_Punk_-_One_More_Time_(Official_Video)", ("Daft Punk", "One More Time")),
        ("Daft Punk - One More Time [320kbps]", ("Daft Punk", "One More Time")),
        ("07 - Yesterday", ("", "Yesterday")),
    ],
)
def test_split_name(stem, first):
    assert cli.split_name(stem)[0] == first


def test_make_hints_uses_folders_when_tags_are_missing():
    path = Path("/music/Daft Punk/2001 - Discovery/01 - One More Time.mp3")
    hint = cli.make_hints(path, Path("/music"), NO_TAGS)[0]
    assert (hint["artist"], hint["title"], hint["album"]) == (
        "Daft Punk",
        "One More Time",
        "Discovery",
    )


def test_score_is_strong_only_when_sound_and_names_agree():
    assert cli.score(candidate(), [HINT], 320)["strong"]
    assert not cli.score(candidate(fp=None), [HINT], 320)["strong"]
    assert not cli.score(candidate(title="Aerodynamic"), [HINT], 320)["strong"]
    assert not cli.score(candidate(title="One More Time (live)"), [HINT], 320)["strong"]


def test_rank_prefers_the_sound_match_for_the_same_recording():
    ranked = cli.rank([candidate(fp=None), candidate()], [HINT], 320, "")
    assert len(ranked) == 1
    assert ranked[0]["fp"] == 0.95
