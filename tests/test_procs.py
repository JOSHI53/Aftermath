"""Finding and stopping what a session left running, with real processes."""

import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

from .support import ROOT, RUN, Case, Session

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
        return procs.leftovers(session, minimum_age=-2, busy={session: None})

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

    def test_a_shell_in_the_middle_of_the_tree(self):
        # What `npm run dev` looks like: npm, then a shell, then the server.
        process, port = self.start("import subprocess,sys; subprocess.run(['sh', '-c', '\"$0\" -c \"$1\"; true', sys.executable, %r])" % SERVER)
        found = self.find()
        self.assertEqual([(f.root.pid, f.ports, len(f.members)) for f in found], [(process.pid, [int(port)], 3)])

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

        s = Session(SESSION)
        s.run("true")
        process, port = self.start()
        time.sleep(1.1)
        hooks.note_processes(s.store, SESSION)
        self.assertEqual(len(s.changes()), 1)
        s.undo()
        self.assertIsNotNone(process.wait(5))

    def test_a_command_that_is_still_going_has_left_nothing_yet(self):
        from aftermath import hooks

        s = Session(SESSION)
        kept = s.before("npm run dev", background=True)
        early, _ = self.start()
        s.after(kept, "npm run dev", background=True)
        time.sleep(3.1)  # start times are only good to a second or two
        going = s.before("npm test")
        late, _ = self.start()
        time.sleep(1.1)
        self.assertEqual([f.root.pid for f in hooks.note_processes(s.store, SESSION)], [early.pid])
        s.after(going, "npm test")
        self.assertEqual([f.root.pid for f in hooks.note_processes(s.store, SESSION)], [early.pid, late.pid])

    def test_the_rest_of_the_pipeline_is_not_a_leftover(self):
        # `(sleep 1; aftermath undo all) | cat` once stopped the `cat`.
        env = dict(os.environ, CLAUDECODE="1", CLAUDE_CODE_SESSION_ID=SESSION, CLAUDE_CODE_CHILD_SESSION="1")
        s = Session(SESSION)
        s.run("true")
        look = "import sys; sys.path.insert(0, %r); from aftermath import procs; print(len(procs.leftovers(%r, -2, busy={%r: None})))" % (ROOT, SESSION, SESSION)
        done = subprocess.run(["sh", "-c", "(sleep 0.2; '%s' -c '%s'; true) | cat; true" % (sys.executable, look.replace("'", '"'))], env=env, stdout=subprocess.PIPE)
        self.assertEqual(done.stdout, b"0\n")


class MadeUp(Case):
    """Process tables that would be awkward to set up for real."""

    def setUp(self):
        super().setUp()
        # In a container this process can have a number as small as the made-up ones, and undo never stops what it runs inside.
        mine = mock.patch("os.getpid", lambda: 5000)
        mine.start()
        self.addCleanup(mine.stop)

    def table(self, *rows):
        """(pid, parent, command, session) rows. Everything started an hour ago."""
        found = {}
        for pid, parent, command, session in rows:
            found[pid] = procs.Process(pid, parent, "s%d" % pid, time.time() - 3600, command.split(), session, bool(session))
        return found

    def roots(self, table, **more):
        return [f.main.command for f in procs.leftovers(processes=table, **more)]

    def test_a_session_the_ledger_does_not_know(self):
        table = self.table((1, 0, "init", ""), (50, 1, "claude", ""), (60, 50, "vite", "a"), (70, 1, "redis-server", "a"))
        self.assertEqual(self.roots(table), ["redis-server"])
        self.assertEqual(self.roots(table, busy={"a": None}), ["vite", "redis-server"])

    def test_the_browser_and_editor_stay_open(self):
        opened = ["/usr/lib/firefox/firefox http://localhost:3000", "/opt/google/chrome/chrome --profile=x", "/usr/share/code/code .", "Cursor.AppImage .",
                  "/usr/bin/google-chrome-stable", "/opt/brave.com/brave/brave-browser", "firefox-esr"]
        driven = ["/opt/chrome/chrome --headless=new --remote-debugging-port=0", "/ms/firefox -headless -profile x", "code-server --port 8080", "node codegen.js"]
        table = self.table((1, 0, "init", ""), *[(100 + i, 1, c, "a") for i, c in enumerate(opened + driven)])
        self.assertEqual(self.roots(table), driven)

    def test_apps_on_a_mac_stay_open(self):
        # `code .` hands its whole environment to the app it opens.
        opened = ["/Applications/Visual Studio Code.app/Contents/MacOS/Electron .", "/Applications/Cursor.app/Contents/MacOS/Cursor", "/Users/me/Applications/IntelliJ IDEA.app/Contents/MacOS/idea",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"]
        others = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome --headless=new", "/Applications/Postgres.app/Contents/Versions/18/bin/postgres -D data",
                  "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/Resources/Python.app/Contents/MacOS/Python -m http.server",
                  "/opt/homebrew/Cellar/python@3.14/3.14.2/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python -m http.server",
                  "/Users/me/shop/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron ."]
        table = self.table((1, 0, "/sbin/launchd", ""), *[(100 + i, 1, c, "a") for i, c in enumerate(opened + others)])
        self.assertEqual(self.roots(table), others)

    def test_a_container_is_not_listed_twice(self):
        table = self.table((1, 0, "init", ""), (60, 1, "dockerd", "a"), (61, 60, "containerd --config x", "a"), (62, 1, "/usr/bin/containerd-shim-runc-v2 -id 1", "a"),
                           (63, 62, "postgres", ""), (64, 1, "/usr/bin/conmon -c 1", "a"))
        self.assertEqual(self.roots(table), ["dockerd"])

    def test_docker_itself_is_stopped_last(self):
        from aftermath import undo

        s = Session(SESSION)
        table = self.table((1, 0, "init", ""), (60, 1, "dockerd --debug", "a"), (70, 1, "vite", "a"))
        with mock.patch.object(procs, "table", lambda: table):
            with s.store:
                for leftover in procs.leftovers(processes=table):
                    s.store.record(SESSION, None, "process", "", leftover.key, "added", None, leftover.describe())
                s.store.record(SESSION, None, "container", "", "c1", "added", None, {"name": "db"})
            changes = undo.order(s.store.changes(SESSION))
            self.assertEqual([c.kind for c in changes], ["process", "container", "process"])
            self.assertEqual(undo.plan(changes[-1], look=undo.Look()).warning, "stops Docker, with every container in it")

    def test_undo_never_stops_what_it_runs_inside(self):
        me = os.getpid()
        table = self.table((1, 0, "init", ""), (70, 1, "tmux new", "a"), (80, 70, "bash", "a"), (me, 80, "aftermath undo all", "a"), (90, 70, "vim", "a"))
        with mock.patch.object(procs, "table", lambda: table), mock.patch.object(procs, "_signal") as signalled:
            self.assertEqual(procs.stop(70, "s70"), (False, "this command is running inside it"))
            self.assertEqual(self.roots(table), [])
        self.assertFalse(signalled.called)

    def test_the_plan_says_how_much_goes_with_it(self):
        from aftermath import undo

        s = Session(SESSION)
        table = self.table((1, 0, "init", ""), (70, 1, "tmux new -d vite", "a"), (80, 70, "vite", "a"), (90, 70, "bash", "a"), (99, 1, "npm run dev", "a"), (100, 99, "sh -c vite", "a"))
        with mock.patch.object(procs, "table", lambda: table):
            for leftover in procs.leftovers(processes=table):
                with s.store:
                    s.store.record(SESSION, None, "process", "", leftover.key, "added", None, leftover.describe())
            plans = [undo.plan(c, look=undo.Look()) for c in s.store.changes(SESSION)]
        self.assertEqual([p.steps[0].text for p in plans], ["stop process 70 (tmux new -d vite)", "stop process 99 (npm run dev)"])
        self.assertEqual([p.warning for p in plans], ["closes every window in that tmux server, including any you opened", "also stops the process it started"])


@unittest.skipUnless(procs.LINUX and shutil.which("ps") and shutil.which("lsof"), "needs ps and lsof")
class LeftoversTheMacWay(Leftovers):
    """The same again through `ps` and `lsof`, so that a Mac's code is tried on every machine."""

    hidden = ()  # programs that don't show their environment

    def setUp(self):
        super().setUp()
        real, starts = procs._run, {}

        def run(argv, **more):
            lines = real([a.replace("-axwwE", "axwwe") for a in argv], **more).splitlines()  # what Linux calls it
            bare = {}
            if self.hidden and "-axwwE" in argv:
                bare = {str(pid): command for pid, _, _, command in procs._parse_ps(real([a.replace("-axwwE", "-axww") for a in argv]))}
            for index, line in enumerate(lines):
                match = procs._PS_LINE.match(line)
                if match:  # on Linux this time can be a second off from one look to the next
                    lines[index] = line.replace(match.group(4), starts.setdefault(match.group(1), match.group(4)), 1)
                    if os.path.basename(bare.get(match.group(1), "").split(" ")[0]) in self.hidden:
                        lines[index] = lines[index].replace(match.group(5), bare[match.group(1)])
            return "\n".join(lines)

        for name, value in (("LINUX", False), ("MAC", True), ("_run", run)):
            patch = mock.patch.object(procs, name, value)
            patch.start()
            self.addCleanup(patch.stop)


class LeftoversOnAnEverydayMac(LeftoversTheMacWay):
    """There, macOS keeps the environment of its own programs to itself, and each shell is one. GitHub's Macs have that switched off."""

    hidden = procs._SHELLS


class AnEverydayMac(Case):
    """Whatever macOS keeps to itself, the list has to come out the same."""

    def listed(self, rows, protected):
        """The (pid, size) of each leftover, for (pid, parent, command, session) rows as `ps` would print them."""
        def run(argv, **more):
            lines = []
            for pid, parent, command, session in rows if argv[0] == "ps" else ():
                environ = " PATH=/bin" + (" CLAUDECODE=1 CLAUDE_CODE_CHILD_SESSION=1 CLAUDE_CODE_SESSION_ID=" + session if session else "")
                if "-axwwE" not in argv or pid == 1 or protected and command.startswith(("/bin/", "/usr/bin/", "-")):
                    environ = ""
                lines.append("%5d %5d S    Mon Dec 22 09:14:03 2025     %s%s" % (pid, parent, command, environ))
            return "\n".join(lines)

        with mock.patch.object(procs, "_run", run), mock.patch("os.getpid", lambda: 5000), mock.patch.object(procs, "_attach_ports", lambda processes: None):
            return [(f.root.pid, len(f.members)) for f in procs.leftovers(processes=procs._mac(), busy={"a": None})]

    def check(self, expected, *rows):
        rows = ((1, 0, "/sbin/launchd", ""),) + rows
        self.assertEqual(self.listed(rows, protected=False), expected)
        self.assertEqual(self.listed(rows, protected=True), expected)

    def test_npm_run_dev(self):
        self.check([(70, 4)], (70, 1, "npm run dev", "a"), (80, 70, "/bin/sh -c vite", "a"), (90, 80, "node /app/node_modules/.bin/vite", "a"), (91, 90, "/app/esbuild --service", "a"))

    def test_in_the_background_of_a_session(self):
        self.check([(60, 4)], (40, 1, "-zsh", ""), (50, 40, "claude", ""), (60, 50, "/bin/zsh -c npm run dev", "a"), (70, 60, "npm run dev", "a"), (80, 70, "/bin/sh -c vite", "a"),
                   (90, 80, "node vite", "a"))

    def test_a_loop_that_starts_its_server_again(self):
        self.check([(60, 2)], (60, 1, "/bin/bash ./keep-running.sh", "a"), (70, 60, "node server.js", "a"))

    def test_the_rest_of_the_pipeline(self):
        self.check([], (50, 1, "claude", ""), (60, 50, "/bin/zsh -c aftermath undo all | jq", "a"), (5000, 60, "/usr/bin/python3 start.py undo all", "a"), (70, 60, "jq .", "a"))

    def test_a_person_in_a_terminal_is_left_alone(self):
        # The marks come from `aftermath run` here, and Apple's Python doesn't show that it hasn't got them itself.
        rows = ((1, 0, "/sbin/launchd", ""), (30, 1, "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal", ""), (40, 30, "-zsh", ""),
                (50, 40, "/usr/bin/python3 start.py run ./install.sh", ""), (60, 50, "/bin/sh ./install.sh", "a"), (70, 60, "node server.js", "a"), (80, 40, "node mine.js", ""))
        for protected in (False, True):
            self.assertEqual(self.listed(rows, protected), [(60, 2)])
        typed = ((1, 0, "/sbin/launchd", ""), (40, 1, "-zsh", ""), (70, 40, "node server.js", "a"))
        self.assertEqual(self.listed(typed, True), [(70, 1)])


class ReadingMacOutput(Case):
    """macOS has no /proc, so there the table comes from `ps`."""

    def test_the_format(self):
        text = ("  501     1 S+   Mon Dec 22 09:14:03 2026     /usr/local/bin/node /Users/me/app/node_modules/.bin/vite --port 5173\n garbage\n"
                "  502   501 Z    Mon Dec 22 09:14:04 2026     (node)\n")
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
        framework = "/opt/homebrew/Cellar/python@3.14/3.14.2/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/MacOS/Python"
        self.assertEqual(procs.short_command([framework, "-m", "http.server"]), "python -m http.server")
