"""Finds songs that seem to belong to an incomplete album elsewhere in the library.

It goes by what we know of every accepted song, and by the track lists on MusicBrainz.
"""

import collections
from dataclasses import dataclass, field
from pathlib import Path

from music_sorter import cli
from music_sorter.jobs import Fatal, NetError

TAGS = "in its old tags"
FOLDER = "same old folder"
FITS = "seems to fit"
NAMES = ("album", "albumartist", "albumartist_main", "va", "album_date")


@dataclass
class Stray:
    path: Path
    data: dict
    now: Path  # the folder it is in, within the library
    why: str
    track: dict  # the empty place on the album
    meta: dict  # its tags if it moves there

    @property
    def likely(self):
        return self.why != FITS


@dataclass
class Album:
    group: str  # the MusicBrainz release group
    release: dict
    have: int
    total: int
    main: str
    strays: list = field(default_factory=list)
    names: dict = field(default_factory=dict)  # as the songs that are there have it

    @property
    def title(self):
        meta = cli.album_fields(self.release)
        year = f" ({meta['album_date'][:4]})" if meta["album_date"] else ""
        return f"{meta['albumartist']} - {meta['album']}{year}"


def find(db, args, step=lambda done, total: None):
    """Returns [Album] with strays, and how many albums could not be looked up."""
    songs = [r for r in db.rows("approved") if r[3] and r[2].get("meta")]
    groups = collections.defaultdict(list)
    for r in songs:
        m = r[2]["meta"]
        if m.get("mb_release") and m.get("mb_group"):
            groups[m["mb_group"]].append(r)
    full = {g: rows for g, rows in groups.items() if len(rows) >= args.album_min}
    folders = collections.defaultdict(collections.Counter)  # what became of each old folder
    for path, _, d, _, _ in songs:
        folders[path.parent][d["meta"].get("mb_group", "")] += 1

    # The songs that may move, by artist: not those the user typed in or kept as they were
    loose = [r for r in songs if r[2]["meta"].get("mb_recording")]
    by_artist = collections.defaultdict(list)
    for r in loose:
        m = r[2]["meta"]
        for name in {cli.norm(a) for a in [m["main"], *(m.get("artists") or [])]}:
            by_artist[name].append(r)

    by_old_album = collections.defaultdict(list)
    for r in loose:
        by_old_album[cli.norm(cli.good(r[2]["tags"].get("album")))].append(r)

    def reason(r, group, title):
        """Why this song may belong on that album, going by where it was. None if it doesn't."""
        path, _, d, _, _ = r
        m, old = d["meta"], cli.good(d["tags"].get("album"))
        if m.get("mb_group") == group:
            return None
        if group in d.get("stay", []) and not args.rescan:
            return None  # the user has said no before
        if old and cli.same_album(old, title):
            return TAGS
        if old and m.get("album") and cli.same_album(old, m["album"]):
            return None  # it is where it was
        here = folders[path.parent]
        if here[group] >= 3 and here[group] * 2 >= sum(here.values()):
            return FOLDER
        return None if m.get("mb_group") in full else FITS

    found, best, missed, in_a_row = [], {}, 0, 0
    for n, (group, rows) in enumerate(sorted(full.items())):
        step(n, len(full))
        m = rows[0][2]["meta"]
        nearby = {r[0]: r for r in by_artist[cli.norm(m.get("albumartist_main"))]}
        if m.get("va"):
            nearby = {}
        for r in loose:
            if folders[r[0].parent][group]:
                nearby[r[0]] = r
        words = set(cli.norm(m["album"]).split())
        for old, same in by_old_album.items():
            if words & set(old.split()) and cli.same_album(old, m["album"]):
                nearby.update((r[0], r) for r in same)
        options = [(r, reason(r, group, m["album"])) for r in nearby.values()]
        options = [(r, why) for r, why in options if why]
        if not options:
            continue
        editions = collections.Counter(r[2]["meta"]["mb_release"] for r in rows)
        try:
            release = cli.release_details(editions.most_common(1)[0][0])
            in_a_row = 0
        except NetError as e:
            missed, in_a_row = missed + 1, in_a_row + 1
            if in_a_row == 3:
                raise Fatal(f"MusicBrainz isn't answering, so try again later: {e}")
            continue
        tracks = [t for medium in release.get("media") or [] for t in medium.get("tracks") or []]
        empty = [t for t in tracks if not any(is_track(t, r[2], release) for r in rows)]
        album = Album(group, release, len(tracks) - len(empty), len(tracks), m["main"])
        album.names = {k: m[k] for k in NAMES if k in m}
        found.append(album)
        score = cli.release_score({**release, "status": release.get("status")}, "", ())
        for track in empty:
            fitting = [(r, why) for r, why in options if is_track(track, r[2], release)]
            for r, why in fitting:
                rank = (why != FITS, why == TAGS, folders[r[0].parent][group], score, len(rows))
                if r[0] not in best or rank > best[r[0]][0]:
                    best[r[0]] = (rank, album, r, why, track)
    step(len(full), len(full))

    # Each song goes to one album at most, and each place on an album to one song
    taken = set()
    for _, album, r, why, track in sorted(best.values(), key=lambda b: b[0], reverse=True):
        if (album.group, track["id"]) in taken:
            continue
        taken.add((album.group, track["id"]))
        path, _, d, lib_path, _ = r
        meta = {**cli.drop_album(d["meta"]), **cli.album_fields(album.release, track["id"])}
        meta["mb_recording"] = track["recording"]["id"]
        meta.update(album.names)
        now = Path(lib_path).parent
        now = now.relative_to(db.lib) if db.lib in now.parents else now
        album.strays.append(Stray(path, d, now, why, track, meta))
    for album in found:
        places = {
            t["id"]: (medium.get("position") or 1, t["position"])
            for medium in album.release.get("media") or []
            for t in medium.get("tracks") or []
        }
        album.strays.sort(key=lambda s: (not s.likely, places[s.track["id"]]))
    found = [album for album in found if album.strays]
    return sorted(found, key=lambda a: (cli.norm(a.main), a.title)), missed


def is_track(track, data, release):
    """Whether a song is this track of an album."""
    rec, m = track.get("recording") or {}, data["meta"]
    if rec.get("id") == m.get("mb_recording"):
        return True
    artists = {a["artist"]["id"] for a in rec.get("artist-credit") or release["artist-credit"]}
    return bool(artists & set(m.get("artist_ids") or [])) and cli.same_song(
        (m["title"], "", data.get("length")),
        (
            rec.get("title") or track["title"],
            rec.get("disambiguation") or "",
            (track.get("length") or rec.get("length") or 0) / 1000,
        ),
    )
