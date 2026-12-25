"""The ledger: one SQLite file with what was seen and what changed.

Hooks from several Claude sessions can run at the same moment, so every write
happens inside a transaction that takes the lock up front.
"""

import json
import os
import sqlite3
import time

from . import paths

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE state (
  kind TEXT, root TEXT, stamp TEXT, items TEXT, PRIMARY KEY (kind, root)
);
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, project TEXT, started REAL, ended REAL, notified INTEGER DEFAULT 0
);
CREATE TABLE calls (
  id INTEGER PRIMARY KEY, session TEXT, tool_use_id TEXT, agent TEXT, tool TEXT, command TEXT, cwd TEXT,
  background INTEGER DEFAULT 0, started REAL, ended REAL, expires REAL, status TEXT DEFAULT 'running', before TEXT, prompt TEXT
);
CREATE INDEX calls_open ON calls (status) WHERE status = 'running';
CREATE INDEX calls_tool ON calls (tool_use_id);
CREATE TABLE changes (
  id INTEGER PRIMARY KEY, session TEXT, call INTEGER, kind TEXT, root TEXT, name TEXT, action TEXT,
  before TEXT, after TEXT, certain INTEGER DEFAULT 1, dependency INTEGER DEFAULT 0, note TEXT,
  created REAL, updated REAL, status TEXT DEFAULT 'open', extra TEXT
);
CREATE INDEX changes_open ON changes (session, status);
CREATE UNIQUE INDEX changes_one ON changes (session, kind, root, name) WHERE status = 'open';
CREATE TABLE tickets (id INTEGER PRIMARY KEY, session TEXT, changes TEXT, steps TEXT, expires REAL)
"""


class Change:
    """One thing that differs from before Claude touched it."""

    __slots__ = ("id", "session", "call", "kind", "root", "name", "action", "before", "after", "certain", "dependency",
                 "note", "created", "updated", "status", "extra", "command", "tool_use_id")

    def __init__(self, row):
        for key in self.__slots__:
            setattr(self, key, None)
        for key in row.keys():
            if key in self.__slots__:
                setattr(self, key, row[key])
        self.before = json.loads(self.before) if self.before else None
        self.after = json.loads(self.after) if self.after else None
        self.extra = json.loads(self.extra) if self.extra else {}

    def __repr__(self):
        return "Change(#%s %s %s %s)" % (self.id, self.action, self.kind, self.name)


class Store:
    def __init__(self, path=None):
        path = path or paths.DB_PATH
        paths.make_private(os.path.dirname(path))
        self.db = sqlite3.connect(path, timeout=4, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self._switch_to_wal()
        self.db.execute("PRAGMA synchronous=OFF")  # losing the last row on power loss is fine
        if self._version() < SCHEMA_VERSION:
            self._prepare()
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.chmod(path + suffix, 0o600)
                except OSError:
                    pass

    def _switch_to_wal(self):
        """Only a new file needs this. It is the one step where SQLite gives up at once if another hook has the file."""
        until = time.time() + 4
        while True:
            try:
                return self.db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError as error:
                if "locked" not in str(error) or time.time() > until:
                    raise
                time.sleep(0.01)

    def _version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _prepare(self):
        """Create the tables. What an older version left is kept, out of the way."""
        with self:
            version = self._version()
            if version >= SCHEMA_VERSION:
                return  # another session's hook got here first
            for kind, name in self.db.execute("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type='table'").fetchall():
                self.db.execute('ALTER TABLE "%s" RENAME TO "v%d_%s"' % (name, version, name) if kind == "table" else 'DROP %s "%s"' % (kind, name))
            for statement in _SCHEMA.split(";"):
                self.db.execute(statement)
            self.db.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)

    def __enter__(self):
        self.db.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, kind, *_):
        self.db.execute("ROLLBACK" if kind else "COMMIT")

    def close(self):
        self.db.close()

    # -- small values ------------------------------------------------------

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))

    # -- last seen state ---------------------------------------------------

    def stamps(self):
        return {(r["kind"], r["root"]): r["stamp"] for r in self.db.execute("SELECT kind, root, stamp FROM state")}

    def items(self, kind, root):
        row = self.db.execute("SELECT items FROM state WHERE kind=? AND root=?", (kind, root)).fetchone()
        return json.loads(row[0]) if row else None

    def save_state(self, kind, root, stamp, items):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?,?,?)", (kind, root, stamp, json.dumps(items)))

    def drop_state(self, kind, root):
        self.db.execute("DELETE FROM state WHERE kind=? AND root=?", (kind, root))

    # -- sessions and calls ------------------------------------------------

    def touch_session(self, session, project):
        self.db.execute(
            "INSERT INTO sessions (id, project, started) VALUES (?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET ended=NULL, project=COALESCE(sessions.project, excluded.project)",
            (session, project, time.time()),
        )

    def session(self, session):
        return self.db.execute("SELECT * FROM sessions WHERE id=?", (session,)).fetchone()

    def open_call(self, **fields):
        names = sorted(fields)
        cursor = self.db.execute(
            "INSERT INTO calls (%s) VALUES (%s)" % (",".join(names), ",".join("?" * len(names))), [fields[n] for n in names]
        )
        return cursor.lastrowid

    def call_for(self, tool_use_id):
        return self.db.execute("SELECT * FROM calls WHERE tool_use_id=? ORDER BY id DESC LIMIT 1", (tool_use_id,)).fetchone()

    def running(self, session=None):
        if session:
            return self.db.execute("SELECT * FROM calls WHERE status='running' AND session=? ORDER BY id", (session,)).fetchall()
        return self.db.execute("SELECT * FROM calls WHERE status='running' ORDER BY id").fetchall()

    def busy(self):
        """Every session that has run a command, with when its oldest one still going began (or None)."""
        rows = self.db.execute(
            "SELECT session, MIN(CASE WHEN status='running' AND background=0 AND tool IN ('Bash','PowerShell') AND expires>? THEN started END)"
            " FROM calls GROUP BY session", (time.time(),))
        return {row[0]: row[1] for row in rows}

    def finish_call(self, call_id, status="done"):
        self.db.execute("UPDATE calls SET status=?, ended=?, before=NULL WHERE id=?", (status, time.time(), call_id))

    # -- changes -----------------------------------------------------------

    def record(self, session, call, kind, root, name, action, before=None, after=None, certain=True, dependency=False,
               note=None, extra=None):
        """Add a change, folding it into an open one for the same thing.

        Installing and then removing something in one session leaves nothing to
        report, and editing a file twice is one change from the first version to
        the last.
        """
        now = time.time()
        if self._put_back_by(call, kind, root, name, after):
            return None
        row = self.db.execute(
            "SELECT * FROM changes WHERE session=? AND kind=? AND root=? AND name=? AND status='open'", (session, kind, root, name)
        ).fetchone()
        if row:
            first = json.loads(row["before"]) if row["before"] else None
            if _same(first, after):
                self._revert(row["id"], call, now)
                return None
            merged = "removed" if after is None else "added" if first is None else "changed"
            # Seen twice for one command: the better explanation wins. For two commands, the weaker.
            sure = (row["certain"] or certain) if row["call"] == call else (row["certain"] and certain)
            self.db.execute(
                "UPDATE changes SET action=?, after=?, updated=?, call=?, certain=? WHERE id=?",
                (merged, _dump(after), now, call if merged != "added" else row["call"], int(bool(sure)), row["id"]),
            )
            return row["id"]
        if after is None and self._undoes_earlier(call, kind, root, name, before, now):
            return None
        cursor = self.db.execute(
            "INSERT INTO changes (session, call, kind, root, name, action, before, after, certain, dependency, note, created, updated, extra)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (session, call, kind, root, name, action, _dump(before), _dump(after), int(certain), int(bool(dependency)), note, now, now,
             _dump(extra)),
        )
        return cursor.lastrowid

    def _revert(self, change_id, call, now):
        self.db.execute("UPDATE changes SET status='reverted', call=COALESCE(?, call), updated=? WHERE id=?", (call, now, change_id))

    def _put_back_by(self, call, kind, root, name, after):
        """Has this command already been seen putting this back as it was?

        One edit can be noticed twice: by the watch on settings files, and by
        comparing the paths the command named.
        """
        if call is None:
            return False
        rows = self.db.execute("SELECT before FROM changes WHERE call=? AND kind=? AND root=? AND name=? AND status='reverted'",
                               (call, kind, root, name)).fetchall()
        return any(_same(json.loads(r["before"] or "null"), after) for r in rows)

    def _undoes_earlier(self, call, kind, root, name, before, now):
        """Did this remove something an earlier session had added? Then neither is worth reporting."""
        rows = self.db.execute("SELECT id, after FROM changes WHERE kind=? AND root=? AND name=? AND action='added' AND status='open'",
                               (kind, root, name)).fetchall()
        # A file that was edited in between held someone's work, so its removal still counts.
        matching = [r["id"] for r in rows if kind != "file" or _same(json.loads(r["after"] or "null"), before)]
        for identifier in matching:
            self._revert(identifier, call, now)
        return bool(matching)

    def changes(self, session=None, status="open", since=None, ids=None):
        query = "SELECT changes.*, calls.command AS command, calls.tool_use_id AS tool_use_id FROM changes LEFT JOIN calls ON calls.id = changes.call WHERE 1=1"
        args = []
        if session:
            query += " AND changes.session=?"
            args.append(session)
        if status:
            query += " AND changes.status=?"
            args.append(status)
        if since:
            query += " AND changes.created>=?"
            args.append(since)
        if ids is not None:
            query += " AND changes.id IN (%s)" % ",".join("?" * len(ids))
            args += list(ids)
        return [Change(r) for r in self.db.execute(query + " ORDER BY changes.id", args)]

    def set_status(self, change_id, status, note=None):
        self.db.execute("UPDATE changes SET status=?, note=COALESCE(?, note), updated=? WHERE id=?", (status, note, time.time(), change_id))

    # -- approval tickets --------------------------------------------------

    def issue_ticket(self, session, ids, steps, seconds=900):
        """Note what someone is about to be asked to approve: {change id: steps}."""
        self.db.execute("DELETE FROM tickets WHERE expires<?", (time.time(),))
        self.db.execute("INSERT INTO tickets (session, changes, steps, expires) VALUES (?,?,?,?)",
                        (session, json.dumps(sorted(ids)), json.dumps(steps), time.time() + seconds))

    def drop_tickets(self, session):
        """An approval is only good until the session's next command."""
        self.db.execute("DELETE FROM tickets WHERE session=?", (session,))

    def use_ticket(self, session, ids):
        """Use up the approval for exactly these changes. Returns the approved steps, or None."""
        row = self.db.execute("SELECT id, steps FROM tickets WHERE session=? AND changes=? AND expires>=? ORDER BY id DESC LIMIT 1",
                              (session, json.dumps(sorted(ids)), time.time())).fetchone()
        if not row:
            return None
        self.db.execute("DELETE FROM tickets WHERE id=?", (row["id"],))
        return json.loads(row["steps"])

    # -- housekeeping ------------------------------------------------------

    def prune(self):
        """Forget old history. Returns the hashes of copies still worth keeping."""
        cutoff = time.time() - paths.config()["retention_days"] * 86400
        self.db.execute("DELETE FROM changes WHERE updated<?", (cutoff,))
        self.db.execute("DELETE FROM calls WHERE started<? AND id NOT IN (SELECT call FROM changes WHERE call IS NOT NULL)", (cutoff,))
        self.db.execute("DELETE FROM sessions WHERE started<? AND id NOT IN (SELECT session FROM changes)", (cutoff,))
        keep = set()
        for table, column in (("changes", "before"), ("changes", "after"), ("calls", "before"), ("state", "items")):
            for row in self.db.execute("SELECT %s FROM %s WHERE %s LIKE '%%\"blob\"%%'" % (column, table, column)):
                keep.update(_blobs(json.loads(row[0])))
        return keep


def _blobs(value):
    if isinstance(value, dict):
        if isinstance(value.get("blob"), str):
            yield value["blob"]
        for inner in value.values():
            yield from _blobs(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _blobs(inner)


def _dump(value):
    return None if value is None else json.dumps(value)


def _same(a, b):
    """Do two recorded states describe the same thing? Files compare by content."""
    if isinstance(a, dict) and isinstance(b, dict) and a.get("sha") and b.get("sha"):
        return a["sha"] == b["sha"] and a.get("mode") == b.get("mode")
    return a == b
