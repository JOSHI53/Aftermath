"""Finding and stopping what a session left running, with real processes."""

import os
import signal
import subprocess
import sys
import time

from .support import RUN, Case, Session

from aftermath import procs

SESSION = "session-" + RUN
SERVER = "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); print(s.getsockname()[1], flush=True); time.sleep(60)"


class Leftovers(Case):
    def start(self, code=SERVER, session=SESSION, shell=False, **env):
        env = dict(os.environ, CLAUDECODE="1", CLAUDE_CODE_SESSION_ID=session, CLAUDE_CODE_CHILD_SESSION="1", **env)
        argv = ["sh", "-c", '"$0" -c "$1"; true', sys.executable, code] if shell else [sys.executable, "-c", code]
        process = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(self.kill, process.pid)
        return process, process.stdout.readline().decode().strip()

    @staticmethod
    def kill(pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass

    def find(self, session=SESSION):
        return procs.leftovers(session, minimum_age=-2)

    def test_a_server_and_its_port(self):
        process, port = self.start()
        found = self.find()
        self.assertEqual([(f.root.pid, f.ports) for f in found], [(process.pid, [int(port)])])
        self.assertAlmostEqual(found[0].root.started, time.time(), delta=5)
        self.assertEqual(self.find("another-session"), [])

    def test_a_whole_tree_is_one_entry_named_after_the_server(self):
        process, port = self.start(shell=True)
        found = self.find()
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].root.pid, found[0].ports, len(found[0].members)), (process.pid, [int(port)], 2))
        self.assertTrue(found[0].describe()["command"].startswith("python"), found[0].describe())

    def test_other_processes_are_never_listed(self):
        plain = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={"PATH": os.environ["PATH"]})
        self.addCleanup(plain.wait)
        self.addCleanup(plain.kill)
        self.assertNotIn(plain.pid, [f.root.pid for f in procs.leftovers(minimum_age=-2)])

    def test_stopping_a_tree(self):
        process, _ = self.start(shell=True)
        root = self.find()[0].root
        self.assertEqual(procs.stop(root.pid, root.start), (True, "stopped"))
        self.assertEqual(self.find(), [])

    def test_a_process_that_ignores_the_request_is_not_killed(self):
        process, _ = self.start("import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)")
        root = self.find()[0].root
        stopped, message = procs.stop(root.pid, root.start, patience=0.4)
        self.assertFalse(stopped)
        self.assertIn("kill -9 %d" % process.pid, message)
        self.assertIsNone(process.poll())

    def test_a_reused_number_is_left_alone(self):
        process, _ = self.start()
        self.assertEqual(procs.stop(process.pid, "not the same start"), (True, "it had already stopped"))
        self.assertIsNone(process.poll())

    def test_undo_stops_it(self):
        from aftermath import hooks

        process, port = self.start()
        time.sleep(1.1)
        s = Session(SESSION)
        hooks.note_processes(s.store, SESSION)
        self.assertEqual(len(s.changes()), 1)
        s.undo()
        self.assertIsNotNone(process.wait(5))


class ReadingMacOutput(Case):
    """macOS has no /proc, so there the table comes from `ps`."""

    def test_the_format(self):
        text = "  501     1 Mon Dec 22 09:14:03 2026     /usr/local/bin/node /Users/me/app/node_modules/.bin/vite --port 5173\n garbage\n"
        self.assertEqual(list(procs._parse_ps(text)), [
            (501, 1, "Mon Dec 22 09:14:03 2026", "/usr/local/bin/node /Users/me/app/node_modules/.bin/vite --port 5173")])

    def test_marks_in_the_environment(self):
        line = "node vite PATH=/bin CLAUDECODE=1 CLAUDE_CODE_SESSION_ID=abc CLAUDE_CODE_CHILD_SESSION=1"
        self.assertEqual(procs._marks(line.split(" ")), ("abc", True))
        self.assertEqual(procs._marks(["CLAUDE_CODE_SESSION_ID=abc", "CLAUDECODE=1"]), ("abc", False))
        self.assertEqual(procs._marks(["PATH=/bin"]), ("", False))
        self.assertEqual(procs._marks(["AFTERMATH_RUN=run-1"]), ("run-1", True))

    def test_short_names(self):
        self.assertEqual(procs.short_command(["/usr/bin/node", "/home/me/app/node_modules/.bin/vite", "--port", "1"]), "node vite --port 1")
