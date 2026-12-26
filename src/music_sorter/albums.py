"""Finds songs that seem to belong to an incomplete album elsewhere in the library.

It goes by what we know of every accepted song, and by the track lists on MusicBrainz.
"""

import collections
from dataclasses import dataclass, field
from pathlib import Path

from music_sorter import cli
from music_sorter.jobs import Fatal, NetError

ALBUM = "same old album"  # its old tags or folder name this album
FOLDER = "same old folder"  # most of the songs in its old folder are on this album
FITS = "seems to fit"  # only the title, artist and length


@dataclass
class Song:
    path: Path
    data: dict
    folder: Path  # where it is now, within the library
    old_album: str
    old_titles: list

    @property
    def meta(self):
        return self.data["meta"]

    @property
    def name(self):
        return f"{self.meta['artist']} - {self.meta['title']}"


@dataclass
class Stray:
    song: Song
    why: str
    track: dict  # the empty place on the album
    meta: dict  # its tags if it moves there

    @property
    def path(self):
        return self.song.path

    @property
    def now(self):
        return self.song.folder

    @property
    def likely(self):
        return self.why != FITS


@dataclass
class Album:
    group: str  # the MusicBrainz release group
    release: dict
    songs: list  # those that are on it now
    fitting: list = field(default_factory=list)  # (rank, song, why, track)
    strays: list = field(default_factory=list)

    def __post_init__(self):
        media = self.release.get("media") or []
        self.tracks = [t for medium in media for t in medium.get("tracks") or []]
        self.empty = [
            t for t in self.tracks if not any(is_track(t, s, self.release) for s in self.songs)
        ]
        titles = [(t.get("recording") or {}).get("title") or t["title"] for t in self.tracks]
        self.names = {cli.norm(title) for title in titles}
        self.total = len(self.tracks)
        self.have = self.total - len(self.empty)

    @property
    def score(self):
        return cli.release_score(self.release, "", ())

    @property
    def title(self):
        meta = cli.album_fields(self.release)
        year = f" ({meta['album_date'][:4]})" if meta["album_date"] else ""
        return f"{meta['albumartist']} - {meta['album']}{year}"


class Finder:
    def __init__(self, db, args):
        self.min, self.again = args.album_min, args.rescan
        self.missed = self.in_a_row = 0
        self.songs = []
        for path, _, d, lib_path, _ in db.rows("approved"):
            if not lib_path or not d.get("meta"):
                continue
            named = [h for h in d.get("hints") or [] if h["src"].startswith(("tags", "file name"))]
            tags = d["tags"]
            old = cli.good(tags.get("album")) or next((h["album"] for h in named if h["album"]), "")
            titles = [cli.good(tags.get("title")), *(h["title"] for h in named)]
            folder = Path(lib_path).parent
            folder = folder.relative_to(db.lib) if db.lib in folder.parents else folder
            self.songs.append(Song(path, d, folder, old, [t for t in dict.fromkeys(titles) if t]))
        # Songs that the user typed in or kept as they were have no recording, and stay
        self.loose = [s for s in self.songs if s.meta.get("mb_recording")]

        self.groups = collections.defaultdict(list)
        self.folders = collections.defaultdict(collections.Counter)  # what became of each
        for s in self.songs:
            group = s.meta.get("mb_group", "")
            if group and s.meta.get("mb_release"):
                self.groups[group].append(s)
            self.folders[s.path.parent][group] += 1
        self.main_album = {}  # old folder -> the album that most of its songs are on
        for folder, albums in self.folders.items():
            group, n = albums.most_common(1)[0]
            if group and n >= 3 and n * 2 >= sum(albums.values()):
                self.main_album[folder] = group
        self.by_folder = collections.defaultdict(list)
        for s in self.loose:
            if s.path.parent in self.main_album:
                self.by_folder[self.main_album[s.path.parent]].append(s)
        self.by_artist = collections.defaultdict(list)
        self.by_old = collections.defaultdict(list)
        for s in self.loose:
            for name in {cli.norm(a) for a in [s.meta["main"], *(s.meta.get("artists") or [])]}:
                self.by_artist[name].append(s)
            if s.old_album:
                self.by_old[cli.norm(s.old_album)].append(s)

    def in_folder(self, s):
        """Whether a song is on an album that has a folder of its own."""
        return len(self.groups.get(s.meta.get("mb_group"), ())) >= self.min

    def reason(self, s, group, title):
        """Why a song may belong on an album, going by where it was, or None."""
        if s.meta.get("mb_group") == group:
            return None
        if group in s.data.get("stay", []) and not self.again:
            return None  # the user has said no before
        if s.old_album and cli.same_album(s.old_album, title):
            return ALBUM
        if s.old_album and s.meta.get("album") and cli.same_album(s.old_album, s.meta["album"]):
            return None  # it is where it was
        if self.main_album.get(s.path.parent) == group:
            return FOLDER
        return None if self.in_folder(s) else FITS

    def options(self, group, m):
        """[(song, why)] that may belong on the album with these tags."""
        title = m["album"]
        near = [] if m.get("va") else list(self.by_artist[cli.norm(m.get("albumartist_main"))])
        near += self.by_folder[group]
        words = set(cli.norm(title).split())
        for old, same in self.by_old.items():
            if words & set(old.split()) and cli.same_album(old, title):
                near += same
        found = [(s, self.reason(s, group, title)) for s in {id(s): s for s in near}.values()]
        return [(s, why) for s, why in found if why]

    def ask(self, call):
        try:
            found = call()
            self.in_a_row = 0
            return found
        except NetError as e:
            self.missed, self.in_a_row = self.missed + 1, self.in_a_row + 1
            if self.in_a_row == 3:
                raise Fatal(f"MusicBrainz isn't answering, so try again later: {e}")
            return None

    def targets(self, step):
        """The albums that songs may move to, with those that fit."""
        jobs = []
        for group, songs in sorted(self.groups.items()):
            m = songs[0].meta
            if (m.get("discs") or 1) == 1 and 0 < (m.get("tracks") or 0) < self.min:
                continue  # a single
            options = self.options(group, m)
            if options and len(songs) + len(options) >= self.min:
                editions = collections.Counter(s.meta["mb_release"] for s in songs)
                jobs.append((group, songs, options, editions.most_common(1)[0][0]))
        for songs in self.lost_albums():
            jobs.append((None, songs, None, None))
        for n, (group, songs, options, edition) in enumerate(jobs):
            step(n, len(jobs))
            if group:
                release = self.ask(lambda: cli.release_details(edition))
            else:
                release = self.ask(lambda: find_release(songs))
                group = ((release or {}).get("release-group") or {}).get("id")
                if not group or group in self.groups:
                    continue
                options, songs = self.options(group, cli.album_fields(release)), []
            if release:
                yield self.compare(Album(group, release, songs), options)
        step(1, 1)

    def lost_albums(self):
        """Songs that were on an album together, when none of them is on it now."""
        known = {cli.norm(s.meta["album"]) for songs in self.groups.values() for s in songs[:1]}
        for old, songs in sorted(self.by_old.items()):
            artist = collections.Counter(s.meta["main"] for s in songs).most_common(1)[0][0]
            same = [s for s in songs if s.meta["main"] == artist and not self.in_folder(s)]
            if len(same) >= self.min and old not in known:
                yield same

    def compare(self, album, options):
        for track in album.empty:
            for s, why in options:
                if is_track(track, s, album.release, was_there=why != FITS):
                    here = self.folders[s.path.parent][album.group]
                    size = len(album.songs)
                    rank = (why != FITS, why == ALBUM, size >= self.min, here, album.score, size)
                    album.fitting.append((rank, s, why, track))
        return album

    def assign(self, found):
        """Give each song to one album at most, and each place on an album to one song."""
        found = [album for album in found if album.fitting]
        while True:
            best = {}
            for album in found:
                for rank, s, why, track in album.fitting:
                    rank = (*rank, len(album.fitting))
                    if s.path not in best or rank > best[s.path][0]:
                        best[s.path] = (rank, album, s, why, track)
            taken, gone = {}, collections.Counter()
            for _, album, s, why, track in sorted(best.values(), key=lambda b: b[0], reverse=True):
                if taken.setdefault((album.group, track["id"]), (album, s, why, track))[1] is s:
                    gone[s.meta.get("mb_group")] += 1
            size = collections.Counter(group for group, _ in taken)
            for album in found:
                size[album.group] += len(album.songs) - gone[album.group]
            # An album without a folder must get enough songs for one
            small = [album for album in found if size[album.group] < self.min]
            if not small:
                break
            worst = min(small, key=lambda a: (size[a.group], a.score, a.group))
            found = [album for album in found if album is not worst]
        for album, s, why, track in taken.values():
            album.strays.append(Stray(s, why, track, moved(s, album, track)))
        for album in found:
            place = {t["id"]: n for n, t in enumerate(album.tracks)}
            album.strays.sort(key=lambda s: (not s.likely, place[s.track["id"]]))
        found = [album for album in found if album.strays]
        return sorted(found, key=lambda a: cli.norm(a.title))

    def explain(self, seen, found):
        """Lines that say what happened to each song that is not in an album's folder."""
        offered = {s.path: (s, album) for album in found for s in album.strays}
        for s in sorted(self.songs, key=lambda s: (str(s.folder), s.name)):
            if self.in_folder(s) and s.path not in offered:
                continue
            yield f"{s.folder / s.name}  ({cli.clock(s.data.get('length'))})"
            yield f"    file: {s.path}"
            yield f"    album now: {s.meta.get('album') or 'none'}; before: {s.old_album or '?'}"
            if s.path in offered:
                stray, album = offered[s.path]
                yield f"    OFFERED for {album.title}: {stray.why}"
            elif s not in self.loose:
                yield "    not offered: you typed its tags, or kept them"
            else:
                reasons = list(self.obstacles(s, seen))
                yield from reasons or ["    not offered: on no other album that was compared"]
            yield ""

    def obstacles(self, s, seen):
        for album in seen:
            if not any(cli.norm(x) in album.names for x in [s.meta["title"], *s.old_titles]):
                continue
            title = cli.album_fields(album.release)["album"]
            for t in album.tracks:
                name = (t.get("recording") or {}).get("title") or t["title"]
                if s.meta.get("mb_group") == album.group or not any(
                    cli.norm(x) == cli.norm(name) for x in [s.meta["title"], *s.old_titles]
                ):
                    continue
                if album.group in s.data.get("stay", []) and not self.again:
                    why = "you left it where it is before"
                elif not self.reason(s, album.group, title):
                    why = "it is on the album that its old tags name"
                elif t not in album.empty:
                    why = "you have that song there already"
                elif not any(x is s and y is t for _, x, _, y in album.fitting):
                    there = cli.clock(length(t))
                    why = f"another version or artist, or the length differs ({there} there)"
                else:
                    why = f"it would still have fewer than {self.min} songs, or another fits better"
                yield f"    not offered for {album.title}: {why}"


def find(db, args, step=lambda done, total: None):
    """Returns [Album] with strays, how many could not be looked up, and an explanation."""
    finder = Finder(db, args)
    seen = list(finder.targets(step))
    found = finder.assign(seen)
    return found, finder.missed, list(finder.explain(seen, found))


def find_release(songs):
    """The album that these songs were on, going by its old name and their artist."""
    ids = collections.Counter(i for s in songs for i in (s.meta.get("artist_ids") or [])[:1])
    if not ids:
        return None
    name = songs[0].old_album
    query = f"release:({cli.escape(name)}) AND arid:{ids.most_common(1)[0][0]}"
    releases = cli.mb("release", query=query, limit=25).get("releases") or []
    releases = [r for r in releases if cli.is_on(r, name)]
    if not releases:
        return None
    best = min(releases, key=lambda r: (-cli.release_score(r, "", ()), r.get("date") or "9999"))
    return cli.release_details(best["id"])


def length(track):
    return (track.get("length") or (track.get("recording") or {}).get("length") or 0) / 1000


def is_track(track, song, release, was_there=False):
    """Whether a song is this track of an album.

    If we know that it `was_there`, its old titles count too: it may have been matched to
    another version."""
    rec, m = track.get("recording") or {}, song.meta
    if rec.get("id") == m.get("mb_recording"):
        return True
    credits = rec.get("artist-credit") or release.get("artist-credit") or []
    if not {a["artist"]["id"] for a in credits} & set(m.get("artist_ids") or []):
        return False
    there = (rec.get("title") or track["title"], rec.get("disambiguation") or "", length(track))
    titles = [m["title"], *(song.old_titles if was_there else [])]
    return any(cli.same_song((t, "", song.data.get("length")), there) for t in titles)


def moved(song, album, track):
    """The tags of a song when it is on this album."""
    rec, m = track.get("recording") or {}, cli.drop_album(song.meta)
    if rec.get("id") != m.get("mb_recording"):
        m.update(title=rec.get("title") or track["title"], mb_recording=rec.get("id"), isrc="")
        credits = rec.get("artist-credit") or []
        if credits:
            m.update(
                artist=cli.credit(credits),
                artists=[a["name"] for a in credits],
                artist_ids=[a["artist"]["id"] for a in credits],
                main=credits[0]["artist"]["name"],
                main_id=credits[0]["artist"]["id"],
            )
    return {**m, **cli.album_fields(album.release, track["id"])}
