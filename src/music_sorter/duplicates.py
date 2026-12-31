"""Finds files that seem to be the same song, and remembers which of them the user wants.

Two accepted files may be the same song if MusicBrainz has them as the same recording, or if they
have the same artist and title. The same song on two albums that you have doesn't count, as each
album keeps its own. Neither do exact copies: there is nothing to choose between those.

What the user chose is kept with the file, by the contents of the others, so that it survives a
new name:

  beaten_by   {other: its name}: leave this one out, for as long as the other is there
  beside      [other]: keep this one, even though the other is there too
"""

import collections

from music_sorter import cli

Cluster = collections.namedtuple("Cluster", "rows pairs in_album same_recording")


def contents(path, hashes):
    return hashes.get(path) or str(path)


def name_of(meta):
    """The artist and title, to compare by. Unlike MusicBrainz's IDs, they stay the same if the
    song moves to another album."""
    return " - ".join(cli.plain(x) or x.lower() for x in (meta["artist"], meta["title"]))


# ---------------------------------------------------------------- what was chosen
def left_out(rows, hashes):
    """{path: the one that is kept instead}, going by what the user chose."""
    known = {contents(r[0], hashes): r for r in rows}
    out = {}
    for path, _, d, _, _ in rows:
        for other, name in (d.get("beaten_by") or {}).items():
            if other in known and name_of(known[other][2]["meta"]) == name:
                out[path] = known[other][0]
                break
    return out


def only_copies(rows):
    """The files that only exist in the library, so that must never be left out."""
    return {r[0] for r in rows if r[3] and not r[0].exists()}


def wanted_apart(group, hashes):
    """Split the files of one song: those that the user wants next to others, and the rest."""
    here = {contents(r[0], hashes) for r in group}
    parts = collections.defaultdict(list)
    for r in group:
        me = contents(r[0], hashes)
        apart = (here - {me}) & set(r[2].get("beside") or [])
        parts[me if apart else None].append(r)
    return list(parts.values())


def choose(cluster, keep, hashes):
    """{path: (beaten_by, beside)} that makes it so that only the files in `keep` are kept."""
    kept = {contents(r[0], hashes): name_of(r[2]["meta"]) for r in cluster.rows if r[0] in keep}
    out = {}
    for path, _, d, _, _ in cluster.rows:
        if path in keep:  # it loses to nobody, so two files can't both give way to the other
            old = d.get("beside") or []
            others = [k for k in kept if k != contents(path, hashes)]
            out[path] = {}, list(dict.fromkeys([*old, *others]))
        else:
            out[path] = kept, []
    return out


# ---------------------------------------------------------------- what there is to choose
def find(rows, hashes, album_min, new=None):
    """The files that seem to be the same song, and that the user hasn't chosen between.

    With `new`, only what involves one of those paths."""
    out = left_out(rows, hashes)
    rows = [r for r in rows if r[0] not in out]
    sizes = collections.Counter(cli.album_key(r[2]["meta"]) for r in rows)
    facts, alike = {}, collections.defaultdict(list)
    for r in rows:
        meta, album = r[2]["meta"], cli.album_key(r[2]["meta"])
        album = album if album and sizes[album] >= album_min else None
        place = (meta.get("disc") or 1, meta["track"]) if meta.get("track") else None
        facts[r[0]] = contents(r[0], hashes), album, place, r[2].get("beside") or []
        alike["name", name_of(meta)].append(r)
        if meta.get("mb_recording"):
            alike["recording", meta["mb_recording"]].append(r)

    def to_choose(a, b, by):
        (a, album, place, beside), (b, album2, place2, beside2) = facts[a], facts[b]
        if a == b or a in beside2 or b in beside:
            return False
        if album and album2 and album != album2:
            return False
        # An album can have two tracks of the same name
        return by == "recording" or not album or album != album2 or place == place2

    pairs, same = collections.defaultdict(set), set()
    for (by, _), found in alike.items():
        for n, a in enumerate(found):
            for b in found[n + 1 :]:
                if new is not None and a[0] not in new and b[0] not in new:
                    continue
                if to_choose(a[0], b[0], by):
                    pairs[a[0]].add(b[0])
                    pairs[b[0]].add(a[0])
                    if by == "recording":
                        same |= {a[0], b[0]}

    clusters, seen = [], set()
    for path in sorted(pairs):
        if path in seen:
            continue
        group, todo = set(), [path]
        while todo:
            p = todo.pop()
            if p not in group:
                group.add(p)
                todo += pairs[p]
        seen |= group
        # What was there first goes first, and then what is in an album
        own = [r for r in rows if r[0] in group]
        own.sort(key=lambda r: (r[0] in (new or ()), not r[3], not facts[r[0]][1], str(r[0])))
        in_album = {p for p in group if facts[p][1]}
        clusters.append(Cluster(own, {p: pairs[p] for p in group}, in_album, group <= same))
    return clusters


def suggest(cluster):
    """Which files to keep if the user has no preference: the one that is part of an album, or else
    the best one. Also those that aren't an alternative for it, such as from another album."""
    keep = only_copies(cluster.rows)

    def worth(r):
        return r[0] in cluster.in_album, cli.quality(r[0], r[2])

    # sorted() leaves equals in order, so the one that is there already wins
    for r in sorted(cluster.rows, key=worth, reverse=True):
        if not cluster.pairs[r[0]] & keep:
            keep.add(r[0])
    return keep
