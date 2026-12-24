"""A throwaway home folder and stand-in package managers for the tests.

Import this before anything from `aftermath`: the package reads HOME once, when
it is imported. Nothing here touches the real home folder or real packages.
"""

import atexit
import faulthandler
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

if "aftermath" in sys.modules:
    raise ImportError("import tests.support before aftermath, or the tests would run on your real home folder")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.realpath(tempfile.mkdtemp(prefix="aftermath-test-"))
atexit.register(shutil.rmtree, BASE, ignore_errors=True)
if os.environ.get("CI"):
    faulthandler.dump_traceback_later(240, exit=True)  # say where it is stuck, rather than wait out the job

HOME, BIN, STATE = BASE + "/home", BASE + "/bin", BASE + "/state"
BREW, NPM = BASE + "/brew", BASE + "/npm"
RUN = os.path.basename(BASE)  # ends the session ids of processes this run starts
LAUNCH = [sys.executable, "-I", "-S", ROOT + "/tests/launch.py"]
PROJECT = HOME + "/code/app"

for name in list(os.environ):
    if name.startswith(("CLAUDE", "XDG_", "AFTERMATH", "HOMEBREW", "NVM_", "PIPX_", "UV_", "CARGO_", "npm_", "NPM_", "PNPM_", "VOLTA_", "GEM_", "GO")):
        del os.environ[name]
os.environ.update(HOME=HOME, PATH=BIN + ":/usr/bin:/bin:/usr/sbin:/sbin", AFTERMATH_HOME=STATE, HOMEBREW_PREFIX=BREW, NPM_CONFIG_PREFIX=NPM,
                  DOCKER_HOST="unix:///nonexistent/docker.sock", NO_COLOR="1", COLUMNS="110", LC_ALL="C.UTF-8" if sys.platform != "darwin" else "en_US.UTF-8")
sys.path.insert(0, ROOT)

from tests.machine import only_inside  # noqa: E402

only_inside(BASE, RUN)

_TOOL = r'''#!%s -IS
import json, os, shutil, sys
tool, args = os.path.basename(sys.argv[0]), sys.argv[1:]
BREW, NPM, HOME = %r, %r, %r
DEPENDENCIES = {"jq": ["oniguruma"], "postgresql@17": ["icu4c", "openssl@3"], "node": ["icu4c", "openssl@3"]}
words = [a for a in args if not a.startswith("-")]
log = open(os.path.join(HOME, "..", "tools.log"), "a"); log.write(" ".join([tool] + args) + "\n"); log.close()

def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)

def formula(name, asked, version="1.0"):
    cellar = os.path.join(BREW, "Cellar", name)
    if os.path.exists(cellar):
        return
    receipt = {"installed_on_request": asked, "runtime_dependencies": [{"full_name": d} for d in DEPENDENCIES.get(name, [])]}
    write(os.path.join(cellar, version, "INSTALL_RECEIPT.json"), json.dumps(receipt))
    write(os.path.join(cellar, version, "bin", name), "x" * 5000)
    os.makedirs(BREW + "/opt", exist_ok=True)
    os.symlink("../Cellar/%%s/%%s" %% (name, version), os.path.join(BREW, "opt", name))
    for dependency in DEPENDENCIES.get(name, []):
        formula(dependency, False)

if tool == "brew":
    if words[0] == "install" and "--cask" in args:
        for name in words[1:]:
            os.makedirs(os.path.join(BREW, "Caskroom", name, "2.0"))
    elif words[0] == "install":
        for name in words[1:]:
            formula(name, True)
    elif words[0] == "uninstall":
        for name in words[1:]:
            place = os.path.join(BREW, "Caskroom" if "--cask" in args else "Cellar", name)
            if not os.path.isdir(place):
                sys.exit("Error: No such keg: " + place)
            shutil.rmtree(place)
            if os.path.islink(os.path.join(BREW, "opt", name)):
                os.unlink(os.path.join(BREW, "opt", name))
elif tool == "npm":
    root = (args[args.index("--prefix") + 1] if "--prefix" in args else NPM) + "/lib/node_modules"
    words = [w for w in words if not w.startswith("/")]
    if words[0] in ("install", "i"):
        for spec in words[1:]:
            name, _, version = spec.rpartition("@") if "@" in spec[1:] else (spec, "", "1.0.0")
            write(os.path.join(root, name, "package.json"), json.dumps({"name": name, "version": version}))
            os.utime(root)
    elif words[0] in ("uninstall", "rm"):
        for name in words[1:]:
            if os.environ.get("FAIL_NPM"):
                sys.exit("npm ERR! EACCES: permission denied")
            shutil.rmtree(os.path.join(root, name))
'''


def write(path, text=""):
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    return path


def read(path):
    with open(os.path.expanduser(path)) as handle:
        return handle.read()


def tools_run():
    """Commands the stand-in tools were called with, oldest first."""
    try:
        return read(BASE + "/tools.log").splitlines()
    except OSError:
        return []


def reset():
    """An empty machine: no packages, no dotfiles, no history."""
    from aftermath import paths

    for folder in (HOME, STATE, BREW, NPM, BIN):
        shutil.rmtree(folder, ignore_errors=True)
    if os.path.exists(BASE + "/tools.log"):
        os.unlink(BASE + "/tools.log")
    for folder in (PROJECT + "/.git", BIN, BREW + "/Cellar", BREW + "/opt", BREW + "/Caskroom", NPM + "/lib/node_modules", NPM + "/bin"):
        os.makedirs(folder)
    if sys.platform == "darwin":
        os.makedirs(HOME + "/Library")  # every Mac has one, and Apple's Python would make it in the middle of a test
    script = BIN + "/tool"
    write(script, _TOOL % (sys.executable, BREW, NPM, HOME))
    os.chmod(script, 0o755)
    for name in ("brew", "npm"):
        os.symlink("tool", BIN + "/" + name)
    os.makedirs(BREW + "/bin", exist_ok=True)
    os.symlink(script, BREW + "/bin/brew")
    paths._config = None


class Session:
    """Runs commands the way Claude Code would, with the tracker looking before and after."""

    count = 0

    def __init__(self, name="session-1", project=PROJECT):
        from aftermath.store import Store
        from aftermath.tracker import Tracker

        self.name, self.project = name, project
        self.store = Store()
        self.tracker = Tracker(self.store)
        with self.store:
            self.store.touch_session(name, project)
            self.tracker.observe(record=False)

    def before(self, command, agent="", background=False, prompt="p1"):
        Session.count += 1
        identifier = "tool-%d" % Session.count
        with self.store:
            self.tracker.begin(self.name, identifier, "Bash", command, self.project, self.project, agent=agent, background=background, prompt=prompt)
        return identifier

    def after(self, identifier, command, failed=False, background=False):
        with self.store:
            self.tracker.finish(identifier, command, failed=failed, background=background)

    def run(self, command, failed=False, **options):
        identifier = self.before(command, **options)
        subprocess.run(["bash", "-c", command], cwd=self.project, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.after(identifier, command, failed=failed)
        return self.changes()

    def edit(self, path, text, tool="Write"):
        path = os.path.expanduser(path)
        Session.count += 1
        identifier = "tool-%d" % Session.count
        with self.store:
            self.tracker.begin_edit(self.name, identifier, tool, path, self.project, self.project)
        write(path, text)
        with self.store:
            self.tracker.finish_edit(identifier)
        return self.changes()

    def changes(self):
        """Open changes as short words: `added brew jq`."""
        return [describe(c) for c in self.store.changes(self.name)]

    def undo(self, *words):
        from aftermath import undo

        said = []
        done, left = undo.carry_out(self.store, undo.plan_all(self.store, undo.choose(self.store, list(words) or ["all"], self.name)), said.append)
        return [describe(c) for c in done], [(describe(c), why) for c, why in left]


def describe(change):
    from aftermath import paths

    name = (change.after or change.before or {}).get("name") or change.name
    if change.kind == "remote":
        name = (change.after or {})["summary"]
    return "%s %s %s%s%s" % (change.action, change.kind, paths.tilde(name), " (dependency)" if change.dependency else "", "" if change.certain else " (inferred)")


class Case(unittest.TestCase):
    """Starts every test on an empty machine."""

    maxDiff = None

    def setUp(self):
        reset()
        from aftermath.store import Store

        opened, start = [], Store.__init__

        def noted(store, *args):
            start(store, *args)
            store.owner = threading.get_ident()
            opened.append(store)

        Store.__init__ = noted
        self.addCleanup(lambda: [store.close() for store in opened if store.owner == threading.get_ident()])
        self.addCleanup(setattr, Store, "__init__", start)

    def hook(self, event, **data):
        """Send one event the way Claude Code does. Returns the hook's answer."""
        data = dict({"hook_event_name": event, "session_id": "session-1", "cwd": PROJECT, "permission_mode": "default"}, **data)
        done = subprocess.run(LAUNCH + ["hook", event], input=json.dumps(data).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30, env=dict(os.environ, CLAUDE_PROJECT_DIR=PROJECT))
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertFalse(os.path.exists(STATE + "/errors.log"), os.path.exists(STATE + "/errors.log") and read(STATE + "/errors.log"))
        return json.loads(done.stdout) if done.stdout.strip() else None

    def cli(self, *words, **env):
        """Run the command line tool. Returns (exit code, output, errors)."""
        stdin = env.pop("stdin", None)
        done = subprocess.run(LAUNCH + list(words), input=(stdin or "").encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=60, cwd=PROJECT, env=dict(os.environ, **env))
        return done.returncode, done.stdout.decode(), done.stderr.decode()
