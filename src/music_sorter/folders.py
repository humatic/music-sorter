"""Weighs what your own tags and folders say against what MusicBrainz says.

Songs that were in one folder, under one album, are looked at together: which release explains
most of them? Then every tag is decided by itself: a missing one is filled in, a likely error is
fixed, and one that is clearly different is kept, for the user to look at.
"""

import collections
import re
from dataclasses import dataclass, field
from pathlib import Path

from music_sorter import cli
from music_sorter.jobs import NetError

GENRE_VOTES = 2  # votes on MusicBrainz that it takes to replace a genre
MOSTLY = 0.6  # the part of a folder that has to agree
SOUND = 0.8  # how sure AcoustID has to be to back up a correction
LOOK_AT = 4  # releases to compare with a folder, at most
SLACK = 10  # seconds that a song may differ from the one on the album
SETTLED = 2  # goes up when decisions get better, to decide again about what is not reviewed yet
ON_ALBUM = "on this album"

SONG = (
    "title artist artists artist_ids main main_id isrc mb_recording acoustid originaldate"
).split()
ALBUM = (
    "album albumartist albumartist_main albumartist_id albumartist_ids va album_date "
    "mb_release mb_group discs"
).split()
PLACE = ["track", "tracks", "disc", "mb_track", "date"]


# ---------------------------------------------------------------- comparing names
SMALL_WORDS = {"the", "a", "an", "and"}
HARMLESS = re.compile(  # says which edition it is, not which song
    r"[\(\[][^)\]]*\b(remaster(ed)?|(album|single|radio|lp|original|extended|\d+)\W*\s"
    r"(version|mix|edit)|mono|stereo|bonus|deluxe|edition|explicit|expanded|anniversary)\b"
    r"[^)\]]*[\)\]]|\s-\s[^-]*\bremaster(ed)?\b.*$",
    re.I,
)
ASCII = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "‐": "-", "–": "-", "—": "-"})


def edits(a, b):
    """How many letters to add, drop, change or swap to get from one word to the other."""
    before, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            row.append(min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y)))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                row[j] = min(row[j], older[j - 2] + 1)
    return row[-1]


def misspelled(a, b):
    """Whether two words may be the same one. Short words have to be, or have letters swapped."""
    longest = max(len(a), len(b))
    if longest <= 3:
        return sorted(a) == sorted(b) and edits(a, b) == 1
    return edits(a, b) <= (1 if longest <= 6 else 2)


def digits(word):
    """ "II" and "two" -> "2", but not "I", which is mostly just a word."""
    for numerals in (cli.NUMBERS, cli.ROMAN[1:]):
        if word in numerals and word not in ("v", "x"):
            return str(numerals.index(word) + (1 if numerals is cli.NUMBERS else 2))
    return word


def is_typo(a, b):
    """Whether one name looks like the other with a mistake in it.

    It goes word by word. As a whole, "I'm Good" and "I'm No Good" are nearly the same."""
    if cli.numbers_in(a) != cli.numbers_in(b) or cli.versions(a) != cli.versions(b):
        return False
    x, y = ([digits(w) for w in cli.plain(name).split()] for name in (a, b))
    if not x or not y:
        return False
    if sorted(x) == sorted(y) or "".join(x) == "".join(y):
        return True
    x, y = ([w for w in words if w not in SMALL_WORDS] for words in (x, y))
    if x == y:
        return bool(x)
    if len(x) != len(y):
        return False
    wrong = [(v, w) for v, w in zip(x, y) if v != w]
    return len(wrong) <= max(1, (len(x) + 1) // 2) and all(misspelled(v, w) for v, w in wrong)


def cut_off(mine, theirs):
    """Old MP3 tags have room for 30 letters."""
    a, b = cli.plain(mine), cli.plain(theirs)
    return 28 <= len(mine.strip()) <= 31 and len(b) > len(a) and b.startswith(a)


def volumes(title):
    """Which part of a series it is, if that is in brackets: "(Vol. 2)"."""
    inside = " ".join(re.findall(r"[\(\[](.*?)[\)\]]", title or ""))
    return re.findall(r"\b(?:vol|volume|part|pt|no|number)\b\.?\s*(\w+)", inside.lower())


def same_title(a, b):
    """Whether two names are of the same album, whatever the edition. Stricter than same_album."""
    if volumes(a) != volumes(b):
        return False
    pairs = ((a, b), (cli.short_title(a), cli.short_title(b)))
    return any(cli.plain(x) and (cli.plain(x) == cli.plain(y) or is_typo(x, y)) for x, y in pairs)


def without_disc(album):
    """ "The Album CD2" -> ("The Album", 2)"""
    found = re.search(r"[\s\-,:(\[]+(cd|dis[ck])\s*(\d+)\s*[)\]]?\s*$", album or "", re.I)
    if not found or not album[: found.start()].strip():
        return album or "", None
    return album[: found.start()].strip(), int(found[2])


def tidy(name):
    """Without a track number in front, or "(Official Video)" and the like."""
    name = cli.JUNK_NAME.sub(" ", name)
    return " ".join(re.sub(r"^\(?\d{1,3}\)?\s*[-.)]\s+", "", name).split())


# ---------------------------------------------------------------- deciding about one tag
Choice = collections.namedtuple("Choice", "value kind other")
# kind: same, fill (it was missing), fix (a likely error), conflict (kept, but look at it)


def decide(mine, theirs, backed, note=""):
    """Your tag, or the one of MusicBrainz? `backed`: something else says it is this song too."""
    mine, theirs = cli.good(mine), (theirs or "").strip()
    if not mine or not theirs:
        return Choice(mine or theirs, "fill" if theirs else "same", "")
    a, b = mine.translate(ASCII), theirs.translate(ASCII)
    if a == b or (a.casefold() == b.casefold() and not (a.islower() or a.isupper())):
        return Choice(mine, "same", "")
    if cli.plain(a) and cli.plain(a) == cli.plain(b):
        return Choice(theirs, "fix", "")  # accents, punctuation, capitals
    if cli.norm(a) and cli.norm(a) == cli.norm(b):
        return Choice(mine, "same", "")  # only "feat. X" is different
    if cli.versions(a) == cli.versions(f"{b} {note}"):
        if cli.plain(HARMLESS.sub(" ", a)) == cli.plain(HARMLESS.sub(" ", b)):
            return Choice(mine, "same", "")
        clean = tidy(a)
        if cli.plain(clean) == cli.plain(b):
            return Choice(theirs, "fix", "")
        if backed and (is_typo(clean, b) or cut_off(a, b)):
            return Choice(theirs, "fix", "")
    return Choice(mine, "conflict", theirs)


def pick_genre(mine, votes):
    """Yours if it's a fair description. Otherwise the most telling one that people voted for."""
    mine = "" if cli.plain(mine) in ("other", "misc", "genre", "general") else cli.good(mine)
    words = set(cli.plain(mine).split())
    for genres in votes:
        top = max((n for _, n in genres), default=0)
        fair = [name for name, n in genres if top >= GENRE_VOTES and n * 3 >= top]
        if words and any(words <= set(cli.plain(name).split()) for name in fair):
            return mine  # such as "Rock" for alternative rock
    for enough in (GENRE_VOTES,) if mine else (GENRE_VOTES, 1):
        for genres in votes:
            name, n = max(genres, key=lambda g: g[1], default=("", 0))
            if n >= enough:
                return name.title()
    return mine


def pick_date(mine, theirs):
    """Both may be a year or a full date. Yours, unless theirs is the same but says more."""
    if mine and cli.year_in(mine) != cli.year_in(theirs):
        return mine
    return max(theirs or "", mine or "", key=len)


# ---------------------------------------------------------------- songs that belong together
@dataclass
class Unit:
    """Songs from one folder that seem to be one album, going by their tags and names only."""

    id: str
    folder: Path
    album: str  # the way most of them spell it
    artist: str  # if most have the same one
    tagged: set  # those that name this album in their tags
    joined: set  # the others in that folder, that may belong with them
    various: bool = False
    sure: bool = True  # else only the names of the folders above say so
    named: bool = False  # the folder has the same name
    numbered: bool = False  # the file names have track numbers

    @property
    def paths(self):
        return self.tagged | self.joined

    @property
    def core(self):
        return self.tagged or self.joined


def home_of(path):
    """The folder that a file's album is in: the one above "CD1"."""
    return path.parent.parent if cli.DISC_DIR.match(path.parent.name) else path.parent


def most_common(values):
    """The most common of these names, and the part of them that it is."""
    values = [v for v in values if v]
    counts = collections.Counter(cli.norm(v) for v in values)
    if not counts:
        return "", 0.0
    key, n = counts.most_common(1)[0]
    spelled = collections.Counter(v for v in values if cli.norm(v) == key)
    return spelled.most_common(1)[0][0], n / len(values)


def lead(artist):
    """Without "feat. X"."""
    return re.split(r"\s*[\(\[]?\b(?:feat|ft|featuring)\b", artist, flags=re.I)[0] or artist


def file_number(path):
    """(disc, track) as in "07 - Song" and "1-07 Song"."""
    found = re.match(r"\(?(?:(\d)-)?(\d{1,2})\)?(?=\s*[-._)\s])", path.stem)
    return (int(found[1] or 0) or None, int(found[2]) or None) if found else (None, None)


def own_number(path, tags, numbered=False):
    """(disc, track) of a song, going by its tags, and by its name if that can be trusted."""
    disc, track = cli.numbers(tags.get("disc"))[0], cli.numbers(tags.get("track"))[0]
    named = file_number(path) if numbered else (None, None)
    folder = cli.DISC_DIR.match(path.parent.name)
    disc = disc or without_disc(tags.get("album"))[1] or (int(folder[2]) if folder else named[0])
    return disc, track or named[1]


def group(files, folder, root):
    """Split the files of a folder into albums. `files`: {path: tags}. Returns [Unit].

    Files that seem to have nothing to do with each other are in none of them."""
    if len(files) < 2:
        return []
    some = min(files)
    clusters = []
    for path in sorted(files):
        album = without_disc(cli.good(files[path].get("album")))[0]
        if not album:
            continue
        for names, paths in clusters:
            if same_title(names[0], album):
                names.append(album)
                paths.add(path)
                break
        else:
            clusters.append(([album], {path}))
    clusters.sort(key=lambda c: -len(c[1]))
    albums = [c for c in clusters if len(c[1]) >= 2]
    rest = set(files) - {p for _, paths in albums for p in paths}
    named_artist, named_album, clear = cli.folder_names(some, root)
    if not clear:
        above = cli.guessed_names(some, root)
        named_artist, named_album = above if all(above) else (named_artist, "")

    numbers = [file_number(p) + (p.parent,) for p in files]
    numbered = len({n for n in numbers if n[1]}) >= MOSTLY * len(files)

    def unit(names, tagged, joined, sure=True):
        paths = tagged or joined
        by, part = most_common(cli.good(files[p].get("albumartist")) for p in paths)
        artists = [lead(cli.good(files[p].get("artist"))) for p in paths]
        artist, share = most_common(artists)
        flags = sum((files[p].get("compilation") or "").lower() in ("1", "true") for p in paths)
        various = share < MOSTLY and (
            any(cli.is_various(files[p].get("albumartist")) for p in paths)
            or flags * 2 > len(paths)
            or len({cli.norm(a) for a in artists if a}) >= (2 if joined or not rest else 3)
        )
        if by and part >= MOSTLY:
            artist = by
        elif various or (artist and share < MOSTLY):
            artist = ""
        elif not artist and clear:
            artist = named_artist
        album = collections.Counter(names).most_common(1)[0][0]
        key = f"{folder}|{cli.plain(album)}"
        named = bool(named_album) and same_title(named_album, album)
        return Unit(key, folder, album, artist, tagged, joined, various, sure, named, numbered)

    units, used = [], False
    for names, paths in albums:
        tagged = sum(len(c[1]) for c in clusters)
        fits_folder = bool(named_album) and same_title(named_album, names[0])
        main = not used and (
            len(paths) >= MOSTLY * len(files) or (fits_folder and len(paths) >= MOSTLY * tagged)
        )
        units.append(unit(names, paths, rest if main else set()))
        used = used or main
    if used or not named_album or len(rest) < max(2, MOSTLY * len(files)):
        return units

    # Hardly any of them name an album, but the folder may
    tags = [files[p] for p in rest]
    artist, share = most_common(lead(cli.good(t.get("artist"))) for t in tags)
    if artist and same_title(artist, named_album) and not same_title(artist, named_artist):
        return units  # it's the folder of an artist
    known_artist = bool(artist) and share >= MOSTLY and same_title(artist, named_artist)
    if clear or (len(rest) >= 4 and (numbered or known_artist)):
        units.append(unit([named_album], set(), rest, sure=clear and (numbered or known_artist)))
    return units


# ---------------------------------------------------------------- finding the release
@dataclass
class Song:
    path: Path
    data: dict
    held: bool = True  # else it is only here to compare with
    decided: bool = False  # the album it is on is already chosen


@dataclass
class Fit:
    """How well a release explains the songs of a unit."""

    release: dict
    places: dict = field(default_factory=dict)  # path -> (medium, track, by sound)
    cover: float = 0.0  # the part of the songs that are on it
    filled: float = 0.0  # the part of the release that we have
    numbers: float = 1.0  # the part of the track numbers that agree
    titled: bool = False  # it has the name that we had
    value: float = 0.0


def place(song, release, number):
    """Which track of a release a song is: (medium, track, whether the sound says so).

    The sound may point to several songs, so it doesn't outweigh a title that is on the album."""
    d, best = song.data, None
    tags, disc_track = d["tags"], number
    names = [h["title"] for h in d.get("hints", [])] + [cli.good(tags.get("title"))]
    names = [HARMLESS.sub(" ", tidy(n)) for n in names if n]
    ids = {c["id"]: c for c in d["cands"] if not c.get("rejected") and c["conf"] >= 0.4}
    for medium in release.get("media") or []:
        for t in medium.get("tracks") or []:
            rec = t.get("recording") or {}
            if rec.get("id") in d.get("rejected", []):
                continue
            title = HARMLESS.sub(" ", rec.get("title") or t.get("title") or "")
            seconds = (t.get("length") or rec.get("length") or 0) / 1000
            gap = abs(seconds - d["length"]) if seconds and d["length"] else None
            disc, track = disc_track
            numbered = track == t.get("position") and disc in (None, medium.get("position") or 1)
            points, heard = 0, False
            note = f"{title} {rec.get('disambiguation') or ''}"
            titled = any(
                cli.versions(n) == cli.versions(note)
                and (cli.norm(n) == cli.norm(title) or is_typo(n, title))
                for n in names
            )
            if rec.get("id") in ids:
                c = ids[rec["id"]]
                points = (4 if titled else 1 if names else 3) + c["conf"]
                heard = (c.get("fp") or 0) >= SOUND
            elif titled and (gap is None or gap <= SLACK or numbered):
                points = 3
            elif numbered and gap is not None and gap <= 3 and not cli.good(tags.get("title")):
                points = 1
            if points and numbered:
                points += 0.5
            if points and (best is None or points > best[0]):
                best = (points, medium, t, heard)
    return best and best[1:]


def compare(unit, songs, release, in_use):
    fit = Fit(release)
    agree = []
    for s in songs:
        number = own_number(s.path, s.data["tags"], unit.numbered)
        found = place(s, release, number)
        if found:
            fit.places[s.path] = found
            if number[1]:
                agree.append(number[1] == found[1].get("position"))
    core = [s for s in songs if s.path in unit.core]
    total = sum(len(m.get("tracks") or []) for m in release.get("media") or [])
    distinct = {t["id"] for _, t, _ in fit.places.values()}
    fit.cover = sum(s.path in fit.places for s in core) / max(1, len(core))
    fit.filled = len(distinct) / total if total else 0
    fit.numbers = sum(agree) / len(agree) if agree else 1.0
    fit.titled = is_titled(release, unit.album)
    decided = any(
        s.decided and (s.data.get("meta") or {}).get("mb_release") == release["id"] for s in songs
    )
    years = {cli.year_in(s.data["tags"].get("date")) for s in core} - {""}
    fit.value = (
        10 * fit.cover
        + 4 * fit.titled
        + 3 * decided  # the others are on it already
        + 2 * fit.numbers
        + len(fit.places) / len(songs)
        + fit.filled
        + 0.3 * (cli.year_in(release.get("date")) in years)
        + 0.1 * (release["id"] in in_use)
        + cli.release_score(release, "", ()) / 200
    )
    if len(distinct) < 2:
        fit.value = 0
    return fit


def is_titled(release, album):
    group = release.get("release-group") or {}
    return bool(album) and any(same_title(album, r.get("title")) for r in (release, group))


def is_good(fit, unit):
    """Whether a release explains enough of the songs. Under another name, it has to be all."""
    if fit is None or not fit.value or fit.cover < MOSTLY:
        return False
    return fit.titled or (fit.cover >= 0.8 and len(unit.core) >= 4 and fit.filled >= 0.7)


def find_release(unit, songs, in_use):
    """The release that explains most of the songs, or None."""
    counts, known = collections.Counter(), {}
    for s in songs:
        top = next((c for c in s.data["cands"] if not c.get("rejected")), None)
        if top and top["conf"] >= 0.4:
            for r in cli.recording(top["id"])[1]:
                counts[r["id"]] += 1
                known[r["id"]] = r
    tagged = collections.Counter(s.data["tags"].get("mb_release") for s in songs)
    tagged.pop("", None)
    tagged.pop(None, None)
    decided = collections.Counter(
        (s.data.get("meta") or {}).get("mb_release") for s in songs if s.decided
    )
    decided.pop(None, None)
    first = [i for i, _ in decided.most_common(1)]
    first += [i for i, n in tagged.most_common(1) if n >= MOSTLY * len(songs)]

    def rank(i):
        r = known[i]
        titled = is_titled(r, unit.album)
        return (-titled, -counts[i], -cli.release_score(r, "", in_use), r.get("date") or "9999", i)

    best, seen = None, set()

    def look_at(ids):
        nonlocal best
        for i in ids:
            if i in seen:
                continue
            seen.add(i)
            try:
                fit = compare(unit, songs, cli.release_details(i), in_use)
            except NetError as e:
                if "HTTP 404" in str(e):
                    continue  # it was in the tags, but is no longer there
                raise
            if best is None or fit.value > best.value:
                best = fit
            if fit.titled and len(fit.places) == len(songs) and fit.filled > 0.95:
                break  # it can't get better
        return best

    look_at(dict.fromkeys(first + sorted(known, key=rank)[:LOOK_AT]))
    if not (is_good(best, unit) and best.titled) and cli.good(unit.album):
        look_at(search(unit, len(songs)))
    return best if is_good(best, unit) else None


def search(unit, n):
    """The releases with this name on MusicBrainz, those with about as many tracks first."""
    query = f"release:({cli.escape(cli.short_title(unit.album).strip() or unit.album)})"
    if unit.artist and not cli.is_various(unit.artist):
        query += f" AND artist:({cli.escape(unit.artist)})"
    found = cli.mb("release", query=query, limit=25).get("releases") or []
    found = [r for r in found if is_titled(r, unit.album)]

    def rank(r):
        tracks = r.get("track-count") or 0
        return (tracks < n, abs(tracks - n), -cli.release_score(r, "", ()), r["id"])

    return [r["id"] for r in sorted(found, key=rank)[: LOOK_AT - 1]]


# ---------------------------------------------------------------- deciding about a song
class Result:
    """The tags of a song as they are decided one by one, and what is different."""

    def __init__(self):
        self.meta, self.changes = {}, []

    def note(self, name, old, new, kind, other=""):
        old, new = str(old or ""), str(new or "")
        if old != new or kind in ("conflict", "joined", "kept"):
            change = {"field": name, "old": old, "new": new, "kind": kind}
            self.changes.append({**change, "other": str(other)} if other else change)

    @property
    def conflicts(self):
        return [c["field"] for c in self.changes if c["kind"] in ("conflict", "joined")]


def usual_artist(mine, theirs, unit):
    """How the rest of the album spells this artist, if this looks like a mistake."""
    usual = unit.artist if len(unit.core) >= 4 and not unit.various else ""
    if not mine or not usual or cli.norm(mine) == cli.norm(usual):
        return ""
    if is_typo(mine, usual):
        return usual
    # If MusicBrainz says so too, even a short word may be wrong
    a, b = cli.plain(mine), cli.plain(usual)
    near = len(b) >= 5 and edits(a, b) == 1 and cli.numbers_in(a) == cli.numbers_in(b)
    return usual if near and cli.norm(theirs) == cli.norm(usual) else ""


def merge_names(d, theirs, backed, unit=None, take=False):
    """The tags about the song itself. `take`: the user chose this match, so use its names."""
    out, t = Result(), d["tags"]
    top = d["cands"][0] if d["cands"] else {}
    m = {k: v for k, v in theirs.items() if k in SONG}
    for name in ("title", "artist"):
        mine, other = t.get(name), m.get(name)
        if take and other:
            choice = Choice(other, "fix" if cli.good(mine) else "fill", "")
        else:
            choice = decide(mine, other, backed, top.get("note", "") if name == "title" else "")
            if name == "artist" and choice.kind != "fix" and unit:
                usual = usual_artist(mine or "", other, unit)
                choice = Choice(usual, "fix", "") if usual else choice
        m[name] = choice.value
        out.note(name, t.get(name), choice.value, choice.kind, choice.other)
    if not theirs or cli.norm(m["artist"]) != cli.norm(theirs.get("artist")):
        by = lead(m["artist"])
        m.update(artists=[by], main=by, main_id="", artist_ids=[])
    doubt = out.conflicts
    if doubt and ((top.get("fp") or 0) < SOUND or len(doubt) == 2):
        for k in ("mb_recording", "isrc", "acoustid", "originaldate", "main_id", "artist_ids"):
            m.pop(k, None)  # it may well be another song
    m["isrc"] = m.get("isrc") or t.get("isrc") or ""
    m["originaldate"] = m.get("originaldate") or cli.year_in(t.get("date"))
    votes = [] if doubt and not m.get("mb_recording") else theirs.get("votes") or []
    m["genre"] = pick_genre(t.get("genre") or "", votes)
    out.note("genre", t.get("genre"), m["genre"], "fix" if t.get("genre") else "fill")
    out.meta = m
    return out


def note_place(out, t):
    """Mention a new track number and year."""
    m = out.meta
    was = cli.numbers(t.get("track"))[0]
    out.note("track", was, m.get("track"), "fix" if was else "fill")
    year = cli.year_in(t.get("date"))
    now = cli.year_in(m.get("date") or m.get("originaldate"))
    out.note("year", year, now, "fix" if year else "fill")


def own_album(path, t, album, artist, various=False, numbered=False):
    """The album tags that we can fill in ourselves. `artist`: if no album artist is given."""
    own = cli.own_meta({**t, "album": album})
    by = own["albumartist"]
    if not cli.good(t.get("albumartist")) and not own.get("va"):
        by = cli.VA if various else artist
    disc, track = own_number(path, t, numbered)
    m = {
        **{k: own[k] for k in ("tracks", "discs") if own.get(k)},
        "album": album,
        "albumartist": by,
        "albumartist_main": by,
        "date": t.get("date") or "",
        "album_date": cli.year_in(t.get("date")),
        "track": track,
        "disc": disc,
    }
    if cli.is_various(by):
        m["va"] = True
    return m


def merge_loose(path, d, theirs, take=False):
    """Decide about a song by itself. Returns a Result, or None if there is nothing to go by."""
    t = d["tags"]
    if not theirs and not (cli.good(t.get("title")) and cli.good(t.get("artist"))):
        return None
    theirs = theirs or {}
    heard = bool(d["cands"]) and (d["cands"][0].get("fp") or 0) >= SOUND
    out = merge_names(d, theirs, heard, take=take)
    m, doubted = out.meta, bool(out.conflicts) and not out.meta.get("mb_recording")
    mine, disc = without_disc(cli.good(t.get("album")))
    other = "" if doubted else theirs.get("album") or ""
    if other and (not mine or same_title(mine, other)):
        m.update({k: theirs[k] for k in [*ALBUM, *PLACE] if k in theirs})
        choice = decide(mine, other, True)
        m["album"] = other if choice.kind == "conflict" else choice.value
        out.note("album", t.get("album"), m["album"], "fix" if mine else "fill")
        number = cli.numbers(t.get("track"))[0]
        if number and number != m.get("track"):  # another edition, it seems
            m.update(track=number, disc=cli.numbers(t.get("disc"))[0] or disc, tracks=None)
            m.pop("mb_track", None)
        m["date"] = pick_date(t.get("date"), theirs.get("date"))
    elif mine:
        m.update(own_album(path, t, mine, m["main"]))
        if other:
            offered = {k: theirs.get(k) for k in [*ALBUM, *PLACE]}
            out.note("album", t.get("album"), mine, "conflict", other)
            d.setdefault("take", {})["album"] = offered
    else:
        m["date"] = t.get("date") or ""
    note_place(out, t)
    return out


def finish(d, out, theirs):
    """Put the outcome in the data of a song."""
    names = {"title", "artist"} & set(out.conflicts)
    if names:
        d.setdefault("take", {})["names"] = {k: theirs.get(k) for k in SONG}
    d["meta"] = {k: v for k, v in out.meta.items() if v is not None}
    d["changes"], d["conflicts"] = out.changes, out.conflicts
    return d


def clear(d):
    for k in ("take", "changes", "conflicts", "unit", "folder_problem"):
        d.pop(k, None)


def settle_loose(path, d):
    """Decide about a song that is in no album. Its "meta" is what MusicBrainz says."""
    theirs = d.pop("meta", None)
    clear(d)
    out = merge_loose(path, d, theirs)
    d["settled"] = SETTLED
    return finish(d, out, theirs or {}) if out else d


def pick(path, d, theirs):
    """The user chose another match: use its names, but keep the song with its album."""
    unit, before = d.get("unit"), d.get("meta") or {}
    clear(d)
    out = merge_loose(path, d, theirs, take=True)
    if unit and before.get("album") and same_title(before["album"], out.meta.get("album") or ""):
        out.meta.update({k: before[k] for k in ALBUM if k in before})
    finish(d, out, theirs)
    if unit:
        d["unit"] = unit
    return d["meta"]


def swap(d, part):
    """Use the names from MusicBrainz instead of your own, or the other way round."""
    offered = d["take"][part]
    kept = {k: d["meta"].get(k) for k in offered}
    d["meta"] = {k: v for k, v in {**d["meta"], **offered}.items() if v is not None}
    d["take"][part] = kept
    for c in d["changes"]:
        if c.get("other") and (c["field"] == "album") == (part == "album"):
            c["new"], c["other"] = c["other"], c["new"]


def in_order(d, path):
    m = d.get("meta") or {}
    return m.get("disc") or 1, m.get("track") or 999, str(path)


# ---------------------------------------------------------------- deciding about an album
def track_fields(track, release, c):
    """The tags about a song, from the track list of an album."""
    rec = track.get("recording") or {}
    rec = {**rec, "id": rec.get("id") or "", "title": rec.get("title") or track.get("title")}
    rec["artist-credit"] = rec.get("artist-credit") or release.get("artist-credit")
    return cli.recording_fields(rec, {"artist": "", **c})


def settle(unit, songs, in_use=()):
    """Decide about songs that belong together. Changes the data of those that are held."""
    fit = find_release(unit, songs, in_use)
    if fit is None and not unit.sure:
        for s in songs:
            if s.held:
                settle_loose(s.path, s.data)
        return
    years = [cli.year_in(s.data["tags"].get("date")) for s in songs if s.path in unit.core]
    year, share = most_common(years)
    year = year if share >= MOSTLY else ""
    if fit:
        shared, name = shared_fields(unit, songs, fit)
        about = cli.year_in(shared.get("album_date"))
        found = f"{len({t['id'] for _, t, _ in fit.places.values()})} of "
        found += f"{sum(len(m.get('tracks') or []) for m in fit.release.get('media') or [])} tracks"
    else:
        shared, name, about = None, Choice(unit.album, "same", ""), year
        offered = {}
        found = "not on MusicBrainz, so your tags are kept"
    taken = {
        (m.get("position") or 1, t.get("position"))
        for m, t, _ in (fit.places.values() if fit else ())
    }
    title = f"{(shared or {}).get('albumartist') or unit.artist or cli.VA} - {name.value}"
    label = {"id": unit.id, "title": title + (f" ({about})" if about else ""), "found": found}
    for s in songs:
        if not s.held:
            continue
        d, t = s.data, s.data["tags"]
        theirs = d.get("meta") or {}
        spot = fit.places.get(s.path) if fit else None
        other_album = without_disc(cli.good(t.get("album")))[0]
        stranger = s.path not in unit.tagged and other_album
        if not spot and stranger:
            settle_loose(s.path, d)  # its tags name another album, and nothing says otherwise
            continue
        clear(d)
        if spot:
            theirs = on_track(d, theirs, spot, fit.release)
        if not theirs and not (cli.good(t.get("title")) and cli.good(t.get("artist"))):
            settle_loose(s.path, d)
            continue
        heard = bool(d["cands"]) and (d["cands"][0].get("fp") or 0) >= SOUND
        out = merge_names(d, theirs, bool(spot) or heard, unit)
        m = out.meta
        if fit:
            m.update(shared)
            put_on_album(s.path, m, t, spot, fit, unit, taken)
            offered = keep_number(s.path, out, t, spot) if "title" in out.conflicts and spot else {}
            m["date"] = pick_date(year, shared["date"]) if year else shared["date"]
        else:
            by = unit.artist or m["main"]
            m.update(own_album(s.path, t, unit.album, by, unit.various, unit.numbered))
            m["album_date"] = year
            m["date"] = m["date"] or year
        kind = name.kind
        if stranger or (not spot and s.path not in unit.tagged):
            kind = "joined"  # only its folder says so, or its tags say something else
        elif not other_album:
            kind = "fill"
        elif kind == "same":
            kind = "fix"
        if not other_album and unit.named and not fit:
            kind = "fill"
        out.note("album", t.get("album"), m["album"], kind, name.other if fit else "")
        if fit and name.kind == "conflict":
            d.setdefault("take", {})["album"] = {"album": name.other}
        note_place(out, t)
        finish(d, out, theirs)
        if offered:
            d["take"]["names"].update(offered)
        d["unit"], d["settled"] = dict(label), SETTLED


def on_track(d, theirs, spot, release):
    """What MusicBrainz says about a song, now that we know which track it is."""
    _, track, _ = spot
    i = track["recording"]["id"]
    top = d["cands"][0] if d["cands"] else None
    if theirs.get("mb_recording") == i and top:
        if theirs.get("mb_release") == release["id"]:
            return theirs
        votes = cli.genre_votes(cli.recording(i)[0], release, theirs.get("main_id"))
        return {**theirs, "votes": votes}
    known = next((c for c in d["cands"] if c["id"] == i), None)
    fresh = track_fields(track, release, known or top or {})
    if known:
        d["cands"] = [known] + [c for c in d["cands"] if c is not known]
    elif not top or cli.norm(top["title"]) != cli.norm(fresh["title"]):
        c = cli.as_candidate({**track["recording"], "artist-credit": []})
        c.update(artist=fresh["artist"], title=fresh["title"], note=ON_ALBUM)
        c["length"] = (track.get("length") or 0) / 1000
        d["cands"] = [cli.score(c, d.get("hints", []), d["length"]), *d["cands"]]
        fresh["acoustid"] = ""
    votes = cli.genre_votes(track["recording"], release, (fresh["artist_ids"] or [""])[0])
    return {**fresh, "votes": votes}


def shared_fields(unit, songs, fit):
    """The tags that all songs of an album have in common, and the Choice about its name."""
    shared = {k: v for k, v in cli.album_fields(fit.release).items() if k != "mb_track"}
    mine = unit.album if unit.tagged else ""
    name = decide(mine, shared["album"], True)
    if name.kind == "conflict" and fit.titled:  # it only goes by another edition's name
        name = Choice(mine, "same", "")
    shared["album"] = name.value
    by, part = most_common(cli.good(s.data["tags"].get("albumartist")) for s in songs)
    if by and part >= MOSTLY:
        choice = decide(by, shared["albumartist"], True)
        if choice.kind == "conflict":
            shared.update(albumartist=by, albumartist_main=by, albumartist_id="")
            shared.update(albumartist_ids=[], va=cli.is_various(by))
        else:
            shared["albumartist"] = choice.value
    return shared, name


def track_place(medium, track):
    return {
        "track": track["position"],
        "tracks": medium.get("track-count") or len(medium.get("tracks") or []),
        "disc": medium.get("position") or 1,
        "mb_track": track["id"],
    }


def keep_number(path, out, t, spot):
    """Your title is not the one of this track, so your number stays as well.

    Returns the place on the album that goes with the other title."""
    disc, track = own_number(path, t)
    medium, found, _ = spot
    offered = track_place(medium, found)
    if not track or track == offered["track"]:
        return {}
    out.note("track", track, track, "kept", offered["track"])
    out.meta.update(track=track, disc=disc or out.meta.get("disc"))
    out.meta.pop("mb_track", None)
    return offered


def put_on_album(path, m, t, spot, fit, unit, taken):
    """Track and disc numbers. Yours are only kept if the album you had was numbered otherwise."""
    disc, track = own_number(path, t, unit.numbered)
    if spot and (fit.numbers >= 0.5 or not track):
        m.update(track_place(*spot[:2]))
    elif track and (fit.numbers < 0.5 or (disc or 1, track) not in taken):
        m.update(track=track, disc=disc)
