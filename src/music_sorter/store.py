"""Everything kept between runs, in ~/.music-sorter:

config.json   settings: key, contact, model and default library
state.db      progress for every library
cache.db      fingerprints, lookups and cover art; safe to delete
plan.txt      the plan that the last --dry-run showed
    failed.txt    what failed in the last run, if anything did
    errors.log    details of unexpected errors
    verify.txt    what the last verify found
"""

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from rich.progress import track

from music_sorter.jobs import console

HOME = Path.home() / ".music-sorter"
OLD_CONFIG = Path.home() / ".music_sorter.json"  # where settings were before
OLD_STATE = ".music_sorter/state.db"  # where progress was before, inside the library
DAY = 24 * 60 * 60


def home():
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    return HOME


def content_hash(path):
    """Identifies a file by what is in it, whatever it is called."""
    digest = hashlib.blake2b(digest_size=20)
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- settings
def load_config():
    path = home() / "config.json"
    if OLD_CONFIG.exists() and not path.exists():
        os.replace(OLD_CONFIG, path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(config):
    path = home() / "config.json"
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)  # it has the AcoustID key in it


# ---------------------------------------------------------------- databases
class Database:
    """A SQLite file shared by the workers, one at a time."""

    def __init__(self, path, schema):
        self.lock = threading.RLock()
        self.c = sqlite3.connect(str(path), check_same_thread=False)
        self.c.executescript(schema)

    def run(self, sql, *values):
        with self.lock:
            rows = self.c.execute(sql, values).fetchall()
            self.c.commit()
        return rows


class Cache(Database):
    """Answers we already have, so that no service is asked the same thing twice."""

    def __init__(self, fresh=False):
        super().__init__(
            home() / "cache.db",
            "CREATE TABLE IF NOT EXISTS answers(key TEXT PRIMARY KEY, saved REAL, value BLOB)",
        )
        self.since = time.time() if fresh else 0  # ignore what earlier runs saved

    def get(self, key, days=None):
        oldest = max(self.since, time.time() - days * DAY if days else 0)
        rows = self.run("SELECT value FROM answers WHERE key=? AND saved>=?", key, oldest)
        return rows[0][0] if rows else None

    def put(self, key, value):
        self.run("INSERT OR REPLACE INTO answers VALUES(?,?,?)", key, time.time(), value)
        return value


class DB(Database):
    """Progress for one library, saved after every file.

    A file's status is one of:
      pending     identified, waiting for review       approved   reviewed, to be filed
      queued      sent back to be identified again     skipped    left out by the user
      duplicate   same contents as another file        error      failed; tried again next time
    """

    def __init__(self, library):
        super().__init__(
            home() / "state.db",
            """
            CREATE TABLE IF NOT EXISTS files(
                library TEXT, path TEXT, hash TEXT, size INT, mtime REAL,
                status TEXT, data TEXT, lib_path TEXT, built TEXT,
                PRIMARY KEY(library, path));
            CREATE INDEX IF NOT EXISTS files_by_hash ON files(library, hash);
            """,
        )
        self.lib = Path(library).expanduser().resolve()
        self.lib.mkdir(parents=True, exist_ok=True)
        self.name = str(self.lib)
        if "problem" not in [column[1] for column in self.run("PRAGMA table_info(files)")]:
            self.run("ALTER TABLE files ADD COLUMN problem TEXT")  # why it couldn't be saved
        self.releases = None
        self.claims = {}
        self._import_old()

    def _import_old(self):
        """Bring over progress that an earlier version kept inside the library."""
        old = self.lib / OLD_STATE
        if not old.exists() or self.run("SELECT 1 FROM files WHERE library=? LIMIT 1", self.name):
            return
        source = sqlite3.connect(str(old))
        rows = source.execute(
            "SELECT path,size,mtime,status,data,lib_path,built FROM files"
        ).fetchall()
        source.close()
        moved = []
        for path, size, mtime, *rest in track(rows, "Moving your progress...", console=console):
            try:
                digest = content_hash(path)
            except OSError:
                digest = None  # the file is no longer there
            moved.append((self.name, path, digest, size, mtime, *rest))
        with self.lock, self.c:
            self.c.executemany(
                "INSERT INTO files(library,path,hash,size,mtime,status,data,lib_path,built) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                moved,
            )
        if moved:
            console.print(f"Moved the progress of {len(moved)} files to {HOME}.", markup=False)

    def get(self, path):
        rows = self.run(
            "SELECT size,mtime,status FROM files WHERE library=? AND path=?", self.name, str(path)
        )
        return rows[0] if rows else None

    def load(self, path):
        sql = "SELECT data FROM files WHERE library=? AND path=?"
        return json.loads(self.run(sql, self.name, str(path))[0][0])

    def found(self, path):
        """The status and data of a file, or None if we don't know it."""
        sql = "SELECT status,data FROM files WHERE library=? AND path=?"
        rows = self.run(sql, self.name, str(path))
        return (rows[0][0], json.loads(rows[0][1])) if rows else None

    def put(self, path, st, digest, status, data):
        self.run(
            "INSERT INTO files(library,path,hash,size,mtime,status,data) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(library,path) DO UPDATE SET hash=excluded.hash, size=excluded.size, "
            "mtime=excluded.mtime, status=excluded.status, data=excluded.data",
            self.name,
            str(path),
            digest,
            st.st_size,
            st.st_mtime,
            status,
            json.dumps(data),
        )
        self._note_release(data)

    def save(self, path, status, data):
        self.run(
            "UPDATE files SET status=?, data=? WHERE library=? AND path=?",
            status,
            json.dumps(data),
            self.name,
            str(path),
        )
        self._note_release(data)

    def placed(self, path, lib_path, built):
        self.run(
            "UPDATE files SET lib_path=?, built=?, problem=NULL WHERE library=? AND path=?",
            str(lib_path) if lib_path else None,
            built,
            self.name,
            str(path),
        )

    def snapshot(self, path):
        """Everything that a decision can change: status, data, lib_path and built."""
        sql = "SELECT status,data,lib_path,built FROM files WHERE library=? AND path=?"
        return self.run(sql, self.name, str(path))[0]

    def problem(self, path, why):
        sql = "UPDATE files SET problem=? WHERE library=? AND path=?"
        self.run(sql, why, self.name, str(path))

    def failures(self):
        """[(path, why)] for the files that need another try."""
        rows = self.run(
            "SELECT path,data,problem FROM files WHERE library=? AND "
            "(status='error' OR (status='approved' AND problem IS NOT NULL)) ORDER BY path",
            self.name,
        )
        found = [(Path(p), why or json.loads(d).get("error", "")) for p, d, why in rows]
        return [(p, why) for p, why in found if p.exists() or why.startswith("not saved")]

    def rows(self, *status):
        marks = ",".join("?" * len(status))
        found = self.run(
            "SELECT path,status,data,lib_path,built FROM files "
            f"WHERE library=? AND status IN ({marks}) ORDER BY path",
            self.name,
            *status,
        )
        return [(Path(p), s, json.loads(d), lib, b) for p, s, d, lib, b in found]

    def accepted(self):
        """The approved rows, with only what it takes to compare them. Much faster than all."""
        parts = ("meta", "tags", "length", "beaten_by", "beside")
        wanted = ",".join(f"'$.{part}'" for part in parts)
        found = self.run(
            f"SELECT path,status,json_extract(data,{wanted}),lib_path,built "
            "FROM files WHERE library=? AND status='approved' ORDER BY path",
            self.name,
        )
        return [(Path(p), s, dict(zip(parts, json.loads(d))), lib, b) for p, s, d, lib, b in found]

    def hashes(self):
        rows = self.run("SELECT path,hash FROM files WHERE library=?", self.name)
        return {Path(p): digest for p, digest in rows}

    # ------------------------------------------------------------ same contents
    def claim(self, digest, path):
        """Find out whether we know these contents under another path.

        Returns ("duplicate", other) if that file is still there, ("moved", other) if it
        isn't but we have a result for it, or (None, None): it's up to the caller."""
        with self.lock:
            other = self.claims.setdefault(digest, path)
            if other != path:
                return "duplicate", other
            rows = self.run(
                "SELECT path,status FROM files "
                "WHERE library=? AND hash=? AND path!=? AND status!='duplicate' ORDER BY path",
                self.name,
                digest,
                str(path),
            )
            for p, _ in rows:
                if Path(p).exists():
                    self.claims[digest] = Path(p)
                    return "duplicate", Path(p)
            for p, status in rows:
                if status != "error":
                    return "moved", Path(p)
            return None, None

    def move(self, old, new, st, root):
        """The file was moved or renamed: keep what we know. Returns its status and data."""
        with self.lock:
            data = {**self.load(old), "root": str(root)}
            self.run("DELETE FROM files WHERE library=? AND path=?", self.name, str(new))
            self.run(
                "UPDATE files SET path=?, size=?, mtime=?, data=?, "
                "status=CASE status WHEN 'queued' THEN 'pending' ELSE status END "
                "WHERE library=? AND path=?",
                str(new),
                st.st_size,
                st.st_mtime,
                json.dumps(data),
                self.name,
                str(old),
            )
            return self.get(new)[2], data

    # ------------------------------------------------------------ albums in use
    def _note_release(self, data):
        release = (data.get("meta") or {}).get("mb_release")
        if release:
            with self.lock:
                self.releases_in_use()
                self.releases.add(release)

    def releases_in_use(self):
        with self.lock:
            if self.releases is None:
                found = [d.get("meta") or {} for _, _, d, _, _ in self.rows("pending", "approved")]
                self.releases = {m["mb_release"] for m in found if m.get("mb_release")}
            return set(self.releases)
