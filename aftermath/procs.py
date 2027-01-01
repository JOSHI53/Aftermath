"""Finds processes that commands run by Claude left running, and the ports they hold.

Claude Code puts CLAUDE_CODE_SESSION_ID into the environment of every command it
runs (Copilot has one of its own), and child processes inherit it. So a dev server still running days later
can be traced to the exact session that started it, with no guessing by name.
"""

import os
import re
import time

from .paths import LINUX, MAC

_SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh", "tcsh"}

# Apps a person uses. Claude may have opened one (`code .`, `xdg-open`), but by
# now it holds their own windows. A browser driven by a test tool is fair game.
_APPS = (r"^(?:firefox|(?:google-)?chrome|chromium|brave|msedge|microsoft-edge|opera|vivaldi|zen|librewolf|epiphany|"
         r"code|code-insiders|codium|cursor|windsurf|zed|zeditor|sublime_text|idea|pycharm|webstorm|goland|clion|rider|phpstorm|rubymine|"
         r"nautilus|dolphin|thunar|nemo|gnome-terminal-server|konsole|alacritty|kitty|wezterm|ghostty|slack|discord|spotify)"
         r"(?:-(?:stable|beta|dev|nightly|esr|bin|browser|gui))*(?:\.appimage)?$")
_MAC_APPS = re.compile(r"(?:/System|/Users/[^/]+)?/Applications/")  # any app will do there: `ps` cuts "Visual Studio Code" short
_AUTOMATED = ("--headless", "-headless", "--remote-debugging-p", "--enable-automation", "--marionette")

# What a container runs in. The container has a line of its own, and stopping
# this would only kill it.
_PLUMBING = ("containerd-shim", "conmon", "docker-proxy")


class Process:
    __slots__ = ("pid", "ppid", "start", "started", "argv", "session", "marked", "cwd", "ports")

    def __init__(self, pid, ppid, start, started, argv, session="", marked=False):
        self.pid, self.ppid, self.argv = pid, ppid, argv
        self.start = start  # exact text or tick count, used with pid as identity
        self.started = started  # seconds since the epoch
        self.session, self.marked = session, marked
        self.cwd, self.ports = "", []

    @property
    def program(self):
        first = self.argv[0] if self.argv else ""
        return os.path.basename(first.split(" ")[0]).lstrip("-")

    @property
    def command(self):
        return " ".join(self.argv)


# --------------------------------------------------------------------------
# Reading the process table
# --------------------------------------------------------------------------


def _marks(environ):
    """(session id, started by a tool) from an environment block."""
    session, tool, inside, copilot, shell = "", False, False, "", False
    for entry in environ:
        if entry.startswith("AFTERMATH_RUN="):
            return entry[14:], True  # started by `aftermath run`
        if entry.startswith("CLAUDE_CODE_SESSION_ID="):
            session = entry[23:]
        elif entry == "CLAUDE_CODE_CHILD_SESSION=1":
            tool = True
        elif entry == "CLAUDECODE=1":
            inside = True
        elif entry.startswith("COPILOT_AGENT_SESSION_ID="):
            copilot = entry[25:]
        elif entry == "COPILOT_CLI=1":
            shell = True  # its connectors have the id too, but not this
    if copilot and shell and not session and not inside:
        return copilot, True
    return session, tool or (inside and not session)


def _linux():
    table = {}
    try:
        with open("/proc/stat") as handle:
            boot = next(float(l.split()[1]) for l in handle if l.startswith("btime"))
    except (OSError, StopIteration, ValueError):
        boot = 0.0
    ticks = os.sysconf("SC_CLK_TCK")
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        base = "/proc/" + entry
        try:
            with open(base + "/stat") as handle:
                stat_line = handle.read()
            # The program name may contain spaces and brackets, so split after it.
            fields = stat_line[stat_line.rindex(")") + 2:].split()
            with open(base + "/cmdline", "rb") as handle:
                argv = [a.decode("utf-8", "replace") for a in handle.read().split(b"\0") if a]
            if fields[0] == "Z" or not argv:
                continue
            process = Process(int(entry), int(fields[1]), fields[19], boot + int(fields[19]) / ticks, argv)
        except (OSError, ValueError, IndexError):
            continue
        try:
            with open(base + "/environ", "rb") as handle:
                raw = handle.read()
            if b"CLAUDECODE=" in raw or b"CLAUDE_CODE_SESSION_ID=" in raw or b"COPILOT_CLI=" in raw or b"AFTERMATH_RUN=" in raw:
                process.session, process.marked = _marks(e.decode("utf-8", "replace") for e in raw.split(b"\0"))
        except OSError:
            pass
        table[process.pid] = process
    return table


_PS_LINE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]{8}\s+\d{4})\s+(.*)$")


def _parse_ps(text):
    for line in text.splitlines():
        match = _PS_LINE.match(line)
        # Z is a process that has ended and that its parent hasn't asked about yet.
        if match and not match.group(3).startswith("Z"):
            yield int(match.group(1)), int(match.group(2)), " ".join(match.group(4).split()), match.group(5)


def _run(argv, timeout=4):
    import subprocess

    env = dict(os.environ, LC_ALL="C", LANG="C")
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, env=env)
        return done.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def _mac():
    table, hidden = {}, set()
    columns = ["-o", "pid=", "-o", "ppid=", "-o", "stat=", "-o", "lstart=", "-o", "command="]
    for pid, ppid, start, command in _parse_ps(_run(["ps", "-axww"] + columns)):
        try:
            started = time.mktime(time.strptime(start, "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            started = 0.0
        table[pid] = Process(pid, ppid, start, started, command.split(" "))
    for pid, _, start, line in _parse_ps(_run(["ps", "-axwwE"] + columns)):
        if pid not in table or table[pid].start != start:
            continue
        command = table[pid].command
        environ = line[len(command):] if line.startswith(command) else line
        if not environ.strip():
            hidden.add(pid)
        elif "CLAUDE" in environ or "COPILOT_CLI=" in environ or "AFTERMATH_RUN=" in environ:
            table[pid].session, table[pid].marked = _marks(environ.split(" "))
    _fill_in(table, hidden)
    return table


def _fill_in(table, hidden):
    """Give processes the marks that macOS keeps to itself.

    Unless its protection is off, macOS shows nobody the environment of its own
    programs, and every shell is one of those. In `npm run dev` there can be an
    `sh` between npm and the server, which made the server look like a second
    one. Marks are inherited, so the processes around it tell what they were.
    """
    for process in list(table.values()):
        above = table.get(process.ppid)
        # Up only through shells that run a command: past them comes whoever set the marks, or a person's terminal.
        while process.marked and above is not None and above.pid in hidden and not above.marked and _runs_a_command(above):
            above.session, above.marked = process.session, True
            above = table.get(above.ppid)
    for pid in hidden:
        chain, process = [], table[pid]
        while process is not None and process.pid in hidden and not process.marked and process not in chain:
            chain.append(process)
            process = table.get(process.ppid)
        if process is not None and process.marked:
            for below in chain:
                below.session, below.marked = process.session, True


def _runs_a_command(process):
    """Whether this is a shell with something to run, like `sh -c vite`, and not one that a person types in."""
    return process.program in _SHELLS and any(not a.startswith("-") for a in process.argv[1:] if a)


def table():
    if LINUX:
        return _linux()
    return _mac() if MAC else {}


def _attach_ports(processes):
    """Fill in listening TCP ports for the given processes."""
    if not processes:
        return
    if LINUX:
        inodes = {}
        for name in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                with open(name) as handle:
                    next(handle)
                    for line in handle:
                        fields = line.split()
                        if fields[3] == "0A":
                            inodes[fields[9]] = int(fields[1].rsplit(":", 1)[1], 16)
            except (OSError, StopIteration, IndexError, ValueError):
                continue
        for process in processes if inodes else []:
            folder = "/proc/%d/fd" % process.pid
            try:
                links = [os.readlink(os.path.join(folder, fd)) for fd in os.listdir(folder)]
            except OSError:
                continue
            process.ports = sorted({inodes[l[8:-1]] for l in links if l.startswith("socket:[") and l[8:-1] in inodes})
    elif MAC:
        by_pid = {p.pid: p for p in processes}
        output = _run(["lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", ",".join(str(p) for p in by_pid), "-Fpn"])
        current = None
        for line in output.splitlines():
            if line[:1] == "p":
                current = by_pid.get(int(line[1:]))
            elif line[:1] == "n" and current is not None and line.rsplit(":", 1)[-1].isdigit():
                current.ports = sorted(set(current.ports) | {int(line.rsplit(":", 1)[-1])})


def _cwd(process):
    if LINUX:
        try:
            return os.readlink("/proc/%d/cwd" % process.pid)
        except OSError:
            return ""
    if MAC:
        for line in _run(["lsof", "-a", "-d", "cwd", "-p", str(process.pid), "-Fn"]).splitlines():
            if line.startswith("n"):
                return line[1:]
    return ""


# --------------------------------------------------------------------------
# Leftovers
# --------------------------------------------------------------------------


class Leftover:
    """A process tree a session started that is still running."""

    __slots__ = ("root", "members", "ports", "session", "orphan")

    def __init__(self, root, members, orphan):
        self.root, self.members, self.orphan = root, members, orphan
        self.ports = sorted({port for m in members for port in m.ports})
        self.session = root.session

    @property
    def key(self):
        return "%d@%s" % (self.root.pid, self.root.start)

    @property
    def main(self):
        """The process worth naming: the one holding a port, else the first real program."""
        for member in self.members:
            if member.ports:
                return member
        for member in self.members:
            if member.program not in _SHELLS and member.program not in ("npm", "npx", "pnpm", "yarn", "nohup", "timeout"):
                return member
        return self.root

    def describe(self):
        from .shell import redact

        return {
            "pid": self.root.pid, "start": self.root.start, "started": self.root.started, "ports": self.ports,
            "command": redact(short_command(self.main.argv)), "count": len(self.members), "cwd": _cwd(self.main),
        }


def short_command(argv, limit=90):
    """`/usr/bin/node /home/me/app/node_modules/.bin/vite --port 1` -> `node vite --port 1`."""
    words = []
    for index, word in enumerate(argv):
        if index == 0 or (word.startswith("/") and ("/node_modules/" in word or "/bin/" in word)):
            word = os.path.basename(word)
        words.append("python" if index == 0 and word == "Python" else word)  # what Homebrew's Python calls itself
    text = " ".join(words)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def leftovers(session=None, minimum_age=1.0, processes=None, busy=None):
    """Process trees that Claude's commands left running.

    `busy` is what Store.busy() returns. A command that is still going hasn't
    left anything behind yet, and stopping a part of it would break it, so
    whatever started since it did is not listed. For a session the ledger
    doesn't know, only what has outlived Claude Code or Copilot itself counts.
    """
    from .copilot import session_of

    processes, busy, owners = table() if processes is None else processes, busy or {}, {}
    for process in processes.values():
        if process.marked and process.session not in busy:
            if process.session not in owners:
                owners[process.session] = session_of(process.session, process.started)
            process.session = owners[process.session]
    mine = _above(processes)
    found = []
    now = time.time()
    for process in processes.values():
        if not process.marked or process.pid in mine or (session and process.session != session):
            continue
        parent = processes.get(process.ppid)
        if parent is not None and parent.marked and parent.session == process.session:
            continue  # part of a tree counted from its top, or of the very command that is asking
        if now - process.started < minimum_age:
            continue
        orphan, since = _is_orphan(process, processes), busy.get(process.session)
        if process.session not in busy and not orphan or since is not None and process.started > since - 2:
            continue
        members = [p for p in tree(processes, process) if p.pid not in mine]
        if not process.program.startswith(_PLUMBING) and not any(_is_app(m) for m in members):
            found.append((process, members, orphan))
    _attach_ports([m for _, members, _ in found for m in members])
    return [Leftover(root, members, orphan) for root, members, orphan in sorted(found, key=lambda f: f[0].started)]


def _above(processes):
    """The process asking, and everything it runs inside."""
    found, pid = set(), os.getpid()
    while pid in processes and pid not in found:
        found.add(pid)
        pid = processes[pid].ppid
    return found


def tree(processes, root):
    """A process and everything under it, parents first."""
    children = {}
    for process in processes.values():
        children.setdefault(process.ppid, []).append(process)
    found, stack, seen = [], [root], set()
    while stack:
        current = stack.pop(0)
        if current.pid in seen:
            continue
        seen.add(current.pid)
        found.append(current)
        stack = sorted(children.get(current.pid, []), key=lambda p: p.pid) + stack
    return found


def _is_app(process):
    # Up to the first .app, because Xcode has a Python.app further down that runs people's servers.
    folder, _, inside = process.command.partition(".app/")
    named = re.match(_APPS, process.program, re.I) or inside.startswith("Contents/MacOS/") and _MAC_APPS.match(folder)
    return bool(named) and not any(a.startswith(_AUTOMATED) for a in process.argv[1:])


def _is_orphan(process, processes):
    """True when no running Claude Code or Copilot is above this one any more."""
    seen, current = set(), process
    while current.ppid in processes and current.pid not in seen:
        seen.add(current.pid)
        current = processes[current.ppid]
        name = os.path.basename(current.argv[0])
        if current.program in ("claude", "claude.exe") or "claude" in name or "copilot" in name or _is_app(current):
            return False
        if any("claude-code" in a or "/claude" in a or "/copilot" in a for a in current.argv[:2]):
            return False
    return True


def find(pid, start):
    """The process with this pid and start time, or None if it ended or the pid was reused."""
    process = table().get(int(pid))
    return process if process is not None and process.start == start else None


def stop(pid, start, patience=8.0):
    """Stop a process tree. Returns (stopped, message)."""
    import signal

    processes = table()
    root = processes.get(int(pid))
    if root is None or root.start != start:
        return True, "it had already stopped"
    if root.pid in _above(processes):
        return False, "this command is running inside it"
    members = tree(processes, root)
    for process in members:
        _signal(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + patience
    while time.monotonic() < deadline:
        now = table()
        alive = [p for p in members if p.pid in now and now[p.pid].start == p.start]
        if not alive:
            return True, "stopped"
        time.sleep(0.1)
    # Never escalate to a forced kill: this could be a database still writing.
    return False, "it ignored a normal stop. To force it: kill -9 %s" % " ".join(str(p.pid) for p in alive)


def _signal(pid, number):
    try:
        os.kill(pid, number)
    except OSError:
        pass
