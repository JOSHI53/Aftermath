"""The ledger: folding repeated changes together, approvals and housekeeping."""

import os
import sqlite3
import stat
import threading
import time

from .support import ROOT, STATE, Case

from aftermath import paths
from aftermath.store import Store


class Ledger(Case):
    def setUp(self):
        super().setUp()
        self.store = Store()

    def record(self, name="jq", action="added", before=None, after=None, session="s1", kind="brew", **more):
        with self.store:
            return self.store.record(session, None, kind, "/r", name, action, before, after, **more)

    def rows(self, status="open", **more):
        return [(c.name, c.action, c.before, c.after) for c in self.store.changes(status=status, **more)]

    def test_adding_then_removing_leaves_nothing(self):
        self.record(after={"version": "1"})
        self.record(action="removed", before={"version": "1"})
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(self.rows("reverted")), 1)

    def test_two_edits_are_one_change(self):
        self.record("~/.zshrc", "changed", {"sha": "a"}, {"sha": "b"}, kind="file")
        self.record("~/.zshrc", "changed", {"sha": "b"}, {"sha": "c"}, kind="file")
        self.assertEqual(self.rows(), [("~/.zshrc", "changed", {"sha": "a"}, {"sha": "c"})])

    def test_editing_back_leaves_nothing(self):
        self.record("~/.zshrc", "changed", {"sha": "a", "mtime": 1}, {"sha": "b", "mtime": 2}, kind="file")
        self.record("~/.zshrc", "changed", {"sha": "b", "mtime": 2}, {"sha": "a", "mtime": 3}, kind="file")
        self.assertEqual(self.rows(), [])

    def test_a_later_session_removing_it_settles_the_earlier_one(self):
        self.record(after={"version": "1"}, session="s1")
        self.record(action="removed", before={"version": "1"}, session="s2")
        self.assertEqual(self.rows(), [])

    def test_removing_a_file_someone_edited_since_still_counts(self):
        self.record("~/notes", after={"sha": "a"}, kind="file", session="s1")
        self.record("~/notes", "removed", before={"sha": "b"}, kind="file", session="s2")
        self.assertEqual([r[:2] for r in self.rows()], [("~/notes", "added"), ("~/notes", "removed")])

    def test_an_approval_works_once_and_only_for_the_same_changes(self):
        with self.store:
            self.store.issue_ticket("s1", [2, 1], {1: ["rm x"]})
            self.assertIsNone(self.store.use_ticket("s2", [1, 2]))
            self.assertIsNone(self.store.use_ticket("s1", [1]))
            self.assertEqual(self.store.use_ticket("s1", [1, 2]), {"1": ["rm x"]})
            self.assertIsNone(self.store.use_ticket("s1", [1, 2]))

    def test_an_approval_runs_out(self):
        with self.store:
            self.store.issue_ticket("s1", [1], {}, seconds=-1)
            self.assertIsNone(self.store.use_ticket("s1", [1]))
            self.store.issue_ticket("s1", [1], {})
            self.store.drop_tickets("s1")
            self.assertIsNone(self.store.use_ticket("s1", [1]))

    def test_a_failed_write_changes_nothing(self):
        with self.assertRaises(RuntimeError):
            with self.store:
                self.store.record("s1", None, "brew", "/r", "jq", "added", None, {})
                raise RuntimeError
        self.assertEqual(self.rows(), [])

    def test_sessions_writing_at_once_lose_nothing(self):
        def work(session):
            store = Store()
            for number in range(20):
                with store:
                    store.record(session, None, "brew", "/r", "p%d" % number, "added", None, {})
            store.close()

        threads = [threading.Thread(target=work, args=("s%d" % n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.store.changes()), 120)

    def test_what_an_older_version_left_is_kept_out_of_the_way(self):
        path = STATE + "/older/ledger.db"
        paths.make_private(os.path.dirname(path))
        old = sqlite3.connect(path)
        old.executescript("CREATE TABLE changes (id INTEGER PRIMARY KEY, what TEXT); CREATE INDEX changes_open ON changes (what);"
                          "CREATE TABLE notes (text TEXT); INSERT INTO changes VALUES (7, 'mine'); PRAGMA user_version=1;")
        old.close()
        store = Store(path)
        with store:
            store.record("s", None, "npm", "/lib", "cowsay", "added")
        self.assertEqual([c.name for c in store.changes("s")], ["cowsay"])
        self.assertEqual([tuple(r) for r in store.db.execute("SELECT * FROM v1_changes")], [(7, "mine")])
        self.assertEqual([c.name for c in Store(path).changes("s")], ["cowsay"], "and only once")

    def test_two_sessions_starting_at_once(self):
        import subprocess, sys

        code = "import sys; sys.path.insert(0, %r)\nfrom aftermath.store import Store\ns = Store()\nwith s: s.touch_session(sys.argv[1], None)" % ROOT
        for round_ in range(3):
            for name in os.listdir(paths.STATE_DIR) if os.path.isdir(paths.STATE_DIR) else ():
                if name.startswith("ledger"):
                    os.remove(os.path.join(paths.STATE_DIR, name))
            running = [subprocess.Popen([sys.executable, "-c", code, "s%d" % i], stderr=subprocess.PIPE) for i in range(8)]
            self.assertEqual([p.communicate()[1].decode() for p in running], [""] * 8)
            self.assertEqual(Store().db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 8)

    def test_a_new_ledger_waits_for_its_turn(self):
        path = os.path.join(STATE, "waiting.db")
        other = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        done = threading.Timer(0.3, other.execute, ["COMMIT"])
        done.start()
        self.addCleanup(done.join)
        store = Store(path)
        self.addCleanup(store.close)
        self.assertFalse(done.is_alive(), "it has to wait for the other one")
        self.assertEqual(store.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_only_the_user_can_read_it(self):
        self.assertEqual(stat.S_IMODE(os.stat(STATE).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(STATE + "/ledger.db").st_mode), 0o600)

    def test_old_history_is_forgotten(self):
        kept = self.record("new", after={"blob": "keep-me"}, kind="file")
        old = self.record("old", after={"blob": "drop-me"}, kind="file")
        with self.store:
            self.store.db.execute("UPDATE changes SET updated=? WHERE id=?", (time.time() - 40 * 86400, old))
            blobs = self.store.prune()
        self.assertEqual([c.id for c in self.store.changes()], [kept])
        self.assertEqual(blobs, {"keep-me"})


class Config(Case):
    def test_bad_settings_fall_back(self):
        from .support import write

        write(paths.CONFIG_PATH, '{"notify": "yes", "retention_days": 7, "unknown": 1}')
        paths._config = None
        self.assertEqual((paths.config()["notify"], paths.config()["retention_days"]), (True, 7))
        write(paths.CONFIG_PATH, "not json")
        paths._config = None
        self.assertEqual(paths.config(), paths.DEFAULTS)

    def test_ignore_patterns(self):
        paths._config = dict(paths.DEFAULTS, ignore=["~/scratch/*", "brew:jq", "npm:@acme/*"])
        self.assertTrue(paths.ignored("file", paths.HOME + "/scratch/a/b"))
        self.assertTrue(paths.ignored("brew", "jq"))
        self.assertFalse(paths.ignored("npm", "jq"))
        self.assertTrue(paths.ignored("npm", "@acme/cli"))


class Outside(Case):
    def test_what_counts_as_outside_the_project(self):
        from .support import HOME, PROJECT

        project = paths.project_root(PROJECT)
        self.assertEqual(project, PROJECT)
        for path, expected in {
            PROJECT + "/src/x.py": False, HOME + "/.zshrc": True, HOME + "/notes.txt": True, "/etc/hosts": True, "/usr/local/bin/x": True,
            "/tmp/x": False, HOME + "/.cache/x": False, HOME + "/.claude/settings.json": True, HOME + "/.claude/projects/x.jsonl": False,
            HOME + "/.claude.json": False, STATE + "/ledger.db": False,
        }.items():
            self.assertEqual(paths.outside(path, project), expected, path)

    def test_files_in_another_repo_are_left_to_git(self):
        os.makedirs(paths.HOME + "/code/other/.git")
        self.assertFalse(paths.outside(paths.HOME + "/code/other/x.py", paths.HOME + "/code/app"))

    def test_dotfiles_still_count_when_home_is_a_repo(self):
        os.makedirs(paths.HOME + "/.git")
        self.assertTrue(paths.outside(paths.HOME + "/.zshrc", paths.HOME + "/code/app"))

    def test_starting_claude_in_the_home_folder(self):
        self.assertIsNone(paths.project_root(paths.HOME))
        self.assertTrue(paths.outside(paths.HOME + "/.zshrc", paths.project_root(paths.HOME)))
