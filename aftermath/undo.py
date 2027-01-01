"""Works out how to reverse a recorded change, and does it.

The rule throughout: only remove what was not there before, and only if nothing
else has come to rely on it since. When that can't be shown, say why and leave
it alone. Commands are argument lists, never shell strings built from names.
"""

import os
import re
import shlex
import shutil
import subprocess

from . import collect, docker, files, paths, procs, tracker

STILL, GONE, UNKNOWN = "still there", "gone", "unknown"

#: Changes that left the machine. Nothing here can take them back.
PERMANENT = ("remote", "connector")


class Step:
    """One command or built-in action."""

    def __init__(self, text, argv=None, env=None, action=None, sudo=False):
        self.text, self.argv, self.env, self.action, self.sudo = text, argv, env or {}, action, sudo


class Plan:
    """How to undo one change, or why it can't be undone."""

    def __init__(self, change, quick=False, going=()):
        self.change = change
        self.quick = quick  # for reports: skip the checks that start other programs
        self.going = going  # plans that will have been carried out by then
        self.leaves = None  # (description, content) of the file once this is done
        self.steps = []
        self.reason = None  # set when it can't be undone automatically
        self.manual = None  # a command the user can run instead
        self.warning = None
        self.also = []  # dependency changes this plan covers

    @property
    def possible(self):
        return bool(self.steps) and self.reason is None

    @property
    def texts(self):
        """The steps in words: what someone reads before saying yes."""
        return [step.text for step in self.steps]

    def gone_by_then(self):
        """Names of the same kind, in the same place, that the plans before this one remove."""
        same = (self.change.kind, self.change.root, "added")
        return {c.name for p in self.going for c in [p.change] + p.also if (c.kind, c.root, c.action) == same}

    def refuse(self, reason, manual=None):
        self.reason, self.manual, self.steps = reason, manual, []
        return self

    def run(self, argv, env=None, sudo=False):
        self.steps.append(Step(show(argv), argv, env, None, sudo))
        return self

    def do(self, text, action):
        self.steps.append(Step(text, action=action))
        return self


def show(argv):
    """A command as someone would type it: `brew uninstall jq`, `~/.npm-global`."""
    words = [os.path.basename(argv[0])]
    for word in argv[1:]:
        if word.startswith(paths.HOME + "/"):
            words.append("~/" + shlex.quote(paths.tilde(word)[2:]))
        else:
            words.append(shlex.quote(word))
    return " ".join(words)


# --------------------------------------------------------------------------
# Is the change still in place?
# --------------------------------------------------------------------------


class Look:
    """Reads each folder once while many changes are checked."""

    def __init__(self):
        self._items, self._docker, self._processes = {}, None, None

    def items(self, source, root):
        key = (source.name, root)
        if key not in self._items:
            self._items[key] = source.items(root)
        return self._items[key]

    def docker(self):
        if self._docker is None:
            self._docker = (docker.listing(),)
        return self._docker[0]

    def processes(self):
        if self._processes is None:
            self._processes = procs.table()
        return self._processes

    def process(self, pid, start):
        found = self.processes().get(int(pid))
        return found if found is not None and found.start == start else None


def status(change, look=None):
    """STILL, GONE or UNKNOWN, from looking at the machine now."""
    look = look or Look()
    kind = change.kind
    if kind in PERMANENT:
        return STILL
    if kind == "process":
        return STILL if look.process(change.after["pid"], change.after["start"]) else GONE
    if kind in docker.KINDS:
        listing = look.docker()
        if listing is None:
            return UNKNOWN
        return STILL if (change.name in listing[kind]) == (change.action == "added") else GONE
    if kind == "file":
        now = files.describe(change.name, keep=False)
        if change.action == "added":
            return STILL if now is not None else GONE
        if now is not None and now["type"] == "dir" and change.extra.get("tree") and os.path.isdir(change.extra["tree"]):
            # A folder with this name exists again. That alone doesn't make it the old one.
            return GONE if files.same_tree(change.extra["tree"], change.name) else STILL
        if files.same(now, change.before) or change.action == "changed" and files.already_out(change.name, change.before, change.after):
            return GONE
        return STILL
    source = collect.BY_NAME.get(kind)
    if source is None:
        return UNKNOWN
    if kind == "cron":
        present = change.name in look.items(source, change.root)
        return STILL if present == (change.action == "added") else GONE
    if not os.path.exists(change.root):
        return GONE if change.action != "removed" else UNKNOWN
    items = look.items(source, change.root)
    if change.action == "added":
        return STILL if change.name in items else GONE
    if change.action == "removed":
        return GONE if change.name in items else STILL
    return STILL if change.name in items and items[change.name] != (change.before or {}).get("version") else GONE


# --------------------------------------------------------------------------
# Planning
# --------------------------------------------------------------------------


def _culprit(change):
    from .copilot import agent

    return "that command" if change.session.startswith("run-") else agent(change.session)


def is_unsure(change):
    """Only the timing ties it to Claude, so `all` leaves it for you to pick out.

    A package that turned up while `./setup.sh` ran most likely came from it, and
    is quickly installed again. While `npm test` ran, it was probably you. With a
    database or a dotfile, guessing is never worth it.
    """
    if change.certain or change.kind == "process" or change.kind in PERMANENT:
        return False
    return change.kind in tracker.LOOSE or not tracker.may_have_brought(change.kind, change.command or "")


def plan(change, siblings=(), look=None, quick=False, going=()):
    """Build a Plan. `siblings` are other open changes, used to find dependencies."""
    result = _plan(change, siblings, look, quick, going)
    if result.possible and is_unsure(change):
        result.warning = " and ".join(["may be yours (only its timing ties it to %s)" % _culprit(change)] + ([result.warning] if result.warning else []))
    return result


def _plan(change, siblings, look, quick, going):
    result = Plan(change, quick, going)
    if change.kind == "remote":
        return result.refuse("it was sent to another service")
    if change.kind == "connector":
        return result.refuse("it happened in another app; change it there")
    if change.kind == "file" and any(p.leaves and p.change.name == change.name for p in going):
        return _plan_file(result, change)
    now = status(change, look)
    if now == GONE:
        return result.refuse("it's already gone")
    if now == UNKNOWN:
        return result.refuse("Docker isn't running" if change.kind in docker.KINDS else "it can't be checked right now")
    if change.kind == "process":
        return _plan_process(result, change.after, look or Look())
    if change.kind == "file":
        return _plan_file(result, change)
    if change.kind in docker.KINDS:
        return _plan_docker(result, change, siblings)
    if change.kind in ("program", "home", "app", "go", "browser", "hf"):
        return _plan_loose(result, change)
    if change.kind == "cron":
        return _plan_cron(result, change)
    if change.action == "added":
        return _plan_uninstall(result, change, siblings)
    return _plan_reinstall(result, change)


def plan_all(store, chosen, aside=(), look=None):
    """A plan for each change, in the order they will be carried out.

    Each one counts on the ones before it, so what is shown for approval is what
    will run. A library that has to wait for the program using it moves behind
    it, and something that goes along with another change isn't listed twice.
    """
    look, everything = look or Look(), store.changes()
    plans, covered, waiting = [], set(), order(chosen)
    while waiting:
        refused, count = [], len(plans)
        for change in waiting:
            if change.id in covered:
                continue
            result = plan(change, [c for c in everything if c.id != change.id and c.id not in covered], look, going=list(plans))
            if result.possible:
                plans.append(result)
                covered.update(c.id for c in [change] + result.also)
            else:
                refused.append(result)
        if len(plans) == count:
            plans += refused
            break
        waiting = [r.change for r in refused]
    return plans + [Plan(c).refuse("only its timing ties it to " + _culprit(c), "If it isn't yours: aftermath undo %d" % c.id) for c in aside]


def limit_to(plans, approved):
    """Leave out whatever isn't, word for word, what was approved ({change id: steps})."""
    for each in plans:
        if each.possible and each.texts != approved.get(str(each.change.id)):
            each.refuse("what it takes has changed since you approved it" if str(each.change.id) in approved else "it wasn't in what you approved")
    return plans


_ENGINES = ("dockerd", "containerd", "colima", "limactl")


def _plan_process(result, info, look):
    root = look.process(info["pid"], info["start"])
    more = len(procs.tree(look.processes(), root)) - 1
    if root.program.lower() in _ENGINES:
        result.warning = "stops Docker, with every container in it"
    elif root.program.lower() in ("tmux", "screen"):
        result.warning = "closes every window in that %s server, including any you opened" % root.program.lower()
    elif more:
        result.warning = "also stops %s it started" % ("the process" if more == 1 else "%d processes" % more)
    return result.do("stop process %d (%s)" % (info["pid"], info["command"]), lambda: _stop(info))


def _stop(info):
    done, message = procs.stop(info["pid"], info["start"])
    if not done:
        raise UndoFailed(message)
    return message


class UndoFailed(Exception):
    pass


def _plan_file(result, change):
    path, before, after = change.name, change.before, change.after
    label = "change-%s" % change.id
    try:
        step, detail = files.plan_restore(path, before, after, next((p.leaves for p in reversed(result.going) if p.leaves and p.change.name == path), None))
    except files.Conflict as conflict:
        return result.refuse(str(conflict))
    if step == "gone":
        return result.refuse("it's already gone")
    tree = change.extra.get("tree")
    if step == "tree" and not (tree and os.path.isdir(tree)):
        return result.refuse("the folder was too large to keep a copy")
    result.leaves = (None, None) if step == "trash" else (before, detail if step == "write" else None)
    if step == "merge":
        result.leaves = (dict(before, sha=files.digest(detail)), detail)
    shown = paths.tilde(path)
    if step == "trash" and _is_service(path):
        _stop_service(result, path)
    text = {
        "trash": "move %s to Aftermath's trash" % shown, "write": "restore %s as it was" % shown,
        "merge": "take %s's edit out of %s and keep yours" % (_culprit(change), shown), "link": "restore the link %s" % shown,
        "tree": "restore the folder %s" % shown,
    }[step]
    return result.do(text, lambda: files.restore(path, before, step, detail, label, tree))


def _is_service(path):
    return (path.endswith(".plist") and "/Launch" in path) or "/systemd/" in path


def _stop_service(result, path):
    """Unload a background service before its definition goes away."""
    name = os.path.basename(path)
    if path.endswith(".plist"):
        domain = "gui/%d" % os.getuid() if paths.within(path, paths.HOME) else "system"
        result.run(["launchctl", "bootout", domain, path], sudo=domain == "system")
    elif paths.within(path, paths.HOME):
        result.run(["systemctl", "--user", "disable", "--now", name])
    else:
        result.run(["systemctl", "disable", "--now", name], sudo=True)
    result.steps[-1].optional = True


def _plan_loose(result, change):
    kind = collect.BY_NAME[change.kind]
    path = kind.location(change.root, change.name)
    was = (change.before or {}).get("version") or ""
    if change.action == "removed" and was.startswith("-> "):
        return _plan_link(result, path, was[3:])
    if change.action != "added":
        return result.refuse("no copy was kept" if change.action == "removed" else "the earlier version isn't known")
    if not os.path.lexists(path):
        return result.refuse("it's already gone")
    if change.kind in ("browser", "hf"):
        return result.do("delete %s (it can be downloaded again)" % paths.tilde(path), lambda: _delete_download(path, change.root))
    if not os.access(os.path.dirname(path), os.W_OK):
        return result.refuse("it needs an administrator", "sudo rm -r %s" % shlex.quote(path))
    return result.do("move %s to Aftermath's trash" % paths.tilde(path),
                     lambda: "moved to %s" % paths.tilde(files.to_trash(path, "change-%s" % change.id)))


def _plan_link(result, path, target):
    """A deleted link holds nothing but where it pointed, so it can always be made again."""
    if os.path.lexists(path):
        return result.refuse("something else has that name now")
    if not os.access(os.path.dirname(path), os.W_OK):
        return result.refuse("it needs an administrator", shlex.join(["sudo", "ln", "-s", target, path]))
    return result.do("link %s to %s again" % (paths.tilde(path), paths.tilde(target)), lambda: os.symlink(target, path))


def _delete_download(path, root):
    if not paths.within(os.path.realpath(path), os.path.realpath(root)) or os.path.realpath(path) == os.path.realpath(root):
        raise UndoFailed("the path is not where it should be")
    shutil.rmtree(path)
    return "deleted"


def _plan_cron(result, change):
    def edit():
        lines = collect.read_crontab().splitlines(keepends=True)
        if change.action == "added":
            for index, line in enumerate(lines):
                if line.strip() == change.name:
                    del lines[index]
                    break
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(change.name + "\n")
        done = subprocess.run(["crontab", "-"], input="".join(lines).encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        if done.returncode:
            raise UndoFailed(done.stdout.decode("utf-8", "replace").strip() or "crontab refused the change")
        return "updated your crontab"

    from .shell import redact

    verb = "remove from" if change.action == "added" else "put back in"
    return result.do("%s your crontab: %s" % (verb, redact(change.name)[:80]), edit)


def _plan_docker(result, change, siblings):
    engine = _which("docker") or _which("podman")
    if change.action == "removed":
        name = (change.before or {}).get("name") or change.name[:12]
        if change.kind == "image" and name != "untagged" and engine:
            return result.run([engine, "pull", name.split(", ")[0]])
        return result.refuse("a deleted %s can't be brought back" % change.kind)
    if not engine:
        return result.refuse("the docker command isn't installed")
    info = change.after or {}
    if change.kind == "container":
        volumes = set(info.get("volumes") or ())
        result.also = [s for s in siblings if s.kind == "volume" and s.name in volumes and (s.after or {}).get("anonymous")]
        if info.get("state") == "running" or result.also:
            result.warning = "deletes anything stored inside the container"
        return result.run([engine, "rm", "--force", "--volumes", info.get("name") or change.name])
    if change.kind == "image":
        return result.run([engine, "rmi"] + (info.get("tags") or [change.name]))
    if change.kind == "volume":
        result.warning = "deletes the data in this volume for good"
        return result.run([engine, "volume", "rm", change.name])
    return result.run([engine, "network", "rm", info.get("name") or change.name])


#: Where these tools live besides the home folder.
_TOOLS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/local/go/bin", "/snap/bin") + tuple(p + "/bin" for p in paths.LINUXBREW)


def _search_path(*first):
    """PATH, then the usual homes of these tools.

    An app started from the desktop gets a PATH without Homebrew or Cargo in it,
    and so do the hooks of a Claude Code it starts.
    """
    usual = list(_TOOLS) + [os.path.join(paths.HOME, p) for p in (
        ".local/bin", ".cargo/bin", ".bun/bin", ".volta/bin", ".deno/bin", "go/bin", ".rbenv/shims", ".pyenv/bin", ".pyenv/shims",
        "Library/pnpm", ".local/share/pnpm", ".composer/vendor/bin", ".dotnet/tools", ".docker/bin", ".orbstack/bin", ".rd/bin")]
    return os.pathsep.join(list(first) + [os.environ.get("PATH") or os.defpath] + usual)


def _which(name, *folders):
    return shutil.which(name, path=_search_path(*folders))


def _with_path(*folders):
    return {"PATH": _search_path(*folders)}


def _came_along(change, siblings):
    """{name: change} for the dependencies recorded with this package."""
    return {s.name: s for s in siblings
            if s.kind == change.kind and s.root == change.root and s.call == change.call and s.dependency and s.action == "added"}


def _dependencies(result, siblings):
    """Dependencies recorded with this package that nothing else needs."""
    change, gone = result.change, result.gone_by_then()
    kind = collect.BY_NAME[change.kind]
    present = kind.items(change.root)
    recorded = {n: s for n, s in _came_along(change, siblings).items() if n in present}
    leaving = {change.name} | set(recorded)
    while True:
        needed = kind.needed(change.root, leaving | gone) & leaving
        if change.name in needed:
            return [], needed
        if not needed & set(recorded):
            break
        leaving -= needed
    return [recorded[n] for n in sorted(leaving - {change.name})], set()


_NEEDS_ADMIN = "it needs an administrator password"
_NEEDED = "something else you have installed needs it now"


def _plan_uninstall(result, change, siblings):
    kind, root, name = change.kind, change.root, change.name
    if kind in ("brew", "pip", "gem"):
        result.also, blocked = _dependencies(result, siblings)
        if blocked:
            return result.refuse(_NEEDED)
    names = [name] + [s.name for s in result.also]
    version = (change.after or {}).get("version") or ""

    if kind in ("brew", "cask", "tap"):
        prefix = root if kind != "tap" else root.split("/Homebrew/Library/Taps")[0].split("/Library/Taps")[0]
        brew = _which("brew", prefix + "/bin")
        if not brew:
            return result.refuse("the brew command wasn't found")
        # Without this, brew also removes unused packages that were there before.
        env = {"HOMEBREW_NO_AUTOREMOVE": "1", "HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ENV_HINTS": "1"}
        argv = {"brew": ["uninstall", "--formula"] + names, "cask": ["uninstall", "--cask", name], "tap": ["untap", name]}[kind]
        return result.run([brew] + argv, env)
    if kind == "npm":
        prefix = root[: -len("/lib/node_modules")]
        npm = _which("npm", prefix + "/bin")
        return result.run([npm, "uninstall", "--global", "--prefix", prefix, name], _with_path(prefix + "/bin")) if npm else _missing(result, "npm")
    if kind == "pnpm":
        home = os.path.dirname(os.path.dirname(os.path.dirname(root)))
        return _tool(result, ["pnpm", "remove", "--global", name], dict(_with_path(home, home + "/bin"), PNPM_HOME=home))
    if kind == "yarn":
        return _tool(result, ["yarn", "global", "remove", name])
    if kind == "bun":
        base = root.split("/install/global/")[0]
        return _tool(result, ["bun", "remove", "--global", name], dict(_with_path(base + "/bin"), BUN_INSTALL=base))
    if kind == "volta":
        return _tool(result, ["volta", "uninstall", name])
    if kind == "pip":
        return _plan_pip(result, root, ["uninstall", "--yes"] + names)
    if kind == "pipx":
        return _tool(result, ["pipx", "uninstall", name], {"PIPX_HOME": os.path.dirname(root)})
    if kind == "uv":
        return _tool(result, ["uv", "tool", "uninstall", name], {"UV_TOOL_DIR": root})
    if kind == "cargo":
        return _tool(result, ["cargo", "uninstall", "--root", root, name], _with_path(root + "/bin"))
    if kind == "gem":
        return _plan_gem(result, [change] + result.also)
    if kind == "deno":
        return _tool(result, ["deno", "uninstall", "--global", name], _with_path(root))
    if kind == "composer":
        return _tool(result, ["composer", "global", "remove", name])
    if kind == "dotnet":
        return _tool(result, ["dotnet", "tool", "uninstall", "--global", name])
    if kind == "snap":
        return _admin(result, ["snap", "remove", name])
    if kind == "flatpak":
        return _tool(result, ["flatpak", "uninstall", "--noninteractive", name])
    if kind == "apt":
        return _plan_apt(result, change, siblings)
    if kind == "pacman":
        # Stops by itself when something else needs one of them.
        return _plan_together(result, change, siblings, ["pacman", "-R", "--print"], ["pacman", "-R", "--noconfirm"])
    if kind == "rpm":
        # dnf removes whatever needs the package as well, so ask rpm first.
        ask = ([] if _is_admin() else ["sudo", "-n"]) + ["rpm", "--erase", "--test"]
        return _plan_together(result, change, siblings, ask, ["dnf", "remove", "--assumeyes", "--setopt=clean_requirements_on_remove=False"])
    if kind == "node":
        script = '. "$NVM_DIR/nvm.sh" && nvm uninstall "$1"'
        folder = os.path.dirname(os.path.dirname(root))
        return result.run(["bash", "-c", script, "nvm", name], {"NVM_DIR": folder})
    if kind == "pyenv":
        return _tool(result, ["pyenv", "uninstall", "--force", name])
    if kind == "uv-python":
        return _tool(result, ["uv", "python", "uninstall", name])
    if kind == "rustup":
        return _tool(result, ["rustup", "toolchain", "uninstall", name])
    if kind == "extension":
        editor = {".cursor": "cursor", ".windsurf": "windsurf", ".vscode-insiders": "code-insiders", ".vscode-oss": "codium"}.get(
            os.path.basename(os.path.dirname(root)), "code")
        return _tool(result, [editor, "--uninstall-extension", name])
    if kind == "ollama":
        return _tool(result, ["ollama", "rm", name])
    if kind == "claude-plugin":
        return _tool(result, ["claude", "plugin", "uninstall", name])
    if kind == "mcp":
        return _tool(result, ["claude", "mcp", "remove", "--scope", "user", name])
    return result.refuse("Aftermath doesn't know how to remove this yet")


def _missing(result, tool):
    return result.refuse("the %s command wasn't found" % tool)


def _tool(result, argv, env=None):
    path = shutil.which(argv[0], path=(env or {}).get("PATH") or _search_path())
    return result.run([path] + argv[1:], env) if path else _missing(result, argv[0])


def _is_admin():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _can_sudo():
    try:
        return subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _admin(result, argv):
    if _is_admin():
        return _tool(result, argv)
    if _can_sudo():
        return result.run(["sudo", "-n"] + argv, sudo=True)
    return result.refuse(_NEEDS_ADMIN, "sudo " + " ".join(shlex.quote(a) for a in argv))


def _plan_together(result, change, siblings, ask, remove):
    """Remove a package with the dependencies it brought, if nothing else needs them, or else alone."""
    recorded = _came_along(change, siblings)
    if not _is_admin() and not _can_sudo():
        return _admin(result, remove + [change.name] + sorted(recorded))  # explains itself
    for names in (sorted(recorded), []):
        if result.quick or _succeeds(ask + sorted(result.gone_by_then()) + [change.name] + names):
            result.also = [recorded[n] for n in names]
            return _admin(result, remove + [change.name] + names)
    return result.refuse(_NEEDED)


def _succeeds(argv):
    try:
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _plan_gem(result, changes):
    """Take out exactly the versions that were added, and put back any that went."""
    base = os.path.dirname(changes[0].root)
    options = ["--install-dir", base, "--executables", "--ignore-dependencies"]
    versions = {c.name: _gem_versions(c) for c in changes}
    present = collect.BY_NAME["gem"].items(changes[0].root)
    if all(not before and after == set(present.get(name, "").split(",")) for name, (before, after) in versions.items()):
        return _tool(result, ["gem", "uninstall"] + [c.name for c in changes] + ["--all"] + options)
    for name, (before, after) in versions.items():
        for version in sorted(after - before):
            _tool(result, ["gem", "uninstall", name, "--version", version] + options)
        for version in sorted(before - after):
            _tool(result, ["gem", "install", name, "--version", version, "--install-dir", base, "--no-document"])
    return result


def _gem_versions(change):
    return tuple({v for v in ((side or {}).get("version") or "").split(",") if v} for side in (change.before, change.after))


def _plan_apt(result, change, siblings):
    recorded = _came_along(change, siblings)
    if result.quick:
        result.also = [recorded[n] for n in sorted(recorded)]
        return _admin(result, ["apt-get", "remove", "--yes", change.name] + sorted(recorded))
    # Ask apt what would really go, and stop if that includes anything older.
    gone = result.gone_by_then()
    ours = {change.name} | set(recorded) | gone
    removed = _apt_would_remove(sorted(gone) + [change.name] + sorted(recorded))
    if removed is None or not removed <= ours:
        removed = _apt_would_remove(sorted(gone) + [change.name])
        if removed is None:
            return result.refuse("apt can't work out how to remove it")
        if not removed <= ours:
            return result.refuse("removing it would also remove %s" % ", ".join(sorted(removed - ours)[:3]))
    removed -= gone
    result.also = [recorded[n] for n in sorted(removed - {change.name}) if n in recorded]
    return _admin(result, ["apt-get", "remove", "--yes"] + sorted(removed))


def _apt_would_remove(names):
    try:
        done = subprocess.run(["apt-get", "--simulate", "remove"] + names, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20,
                              env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    return set(re.findall(r"^(?:Remv|Purg) (\S+)", done.stdout.decode("utf-8", "replace"), re.M))


def _plan_pip(result, root, arguments):
    match = re.search(r"/python(3\.\d+)(?:t)?/(?:site|dist)-packages$", root) or re.search(r"/Python/(3\.\d+)/lib/python/site-packages$", root)
    version = match.group(1) if match else "3"
    prefix = root.split("/lib/python")[0].split("/lib64/python")[0]
    user_site = paths.within(root, os.path.join(paths.HOME, ".local/lib")) or "/Library/Python/" in root
    python = _which("python" + version, prefix + "/bin") if not user_site else _which("python" + version)
    if not python and version == "3.9" and os.path.exists("/usr/bin/python3"):
        python = "/usr/bin/python3"
    if not python:
        return result.refuse("python%s wasn't found" % version)
    env = {"PIP_BREAK_SYSTEM_PACKAGES": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_ROOT_USER_ACTION": "ignore"}
    if not user_site:
        # Otherwise pip prefers a copy of the same package in the user folder.
        env["PYTHONNOUSERSITE"] = "1"
        if not os.access(root, os.W_OK):
            return result.refuse(_NEEDS_ADMIN, "sudo %s -m pip %s" % (python, " ".join(arguments)))
    has_pip = result.quick or subprocess.run([python, "-m", "pip", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
                             env=dict(os.environ, **env)).returncode == 0
    if has_pip:
        return result.run([python, "-m", "pip"] + arguments, env)
    uv = _which("uv")
    if uv:
        words = [a for a in arguments[1:] if a != "--yes"]
        return result.run([uv, "pip", arguments[0], "--python", python, "--break-system-packages"] + words, env)
    return result.refuse("pip isn't available for %s" % paths.tilde(python))


def _plan_reinstall(result, change):
    """Put back a package that was removed, or an older version that was replaced."""
    kind, name = change.kind, change.name
    version = (change.before or {}).get("version") or ""
    if kind == "gem":
        return _plan_gem(result, [change])
    if change.action == "changed" and kind in ("brew", "cask", "apt", "pacman", "rpm", "snap", "flatpak"):
        return result.refuse("%s can't go back to an older version" % collect.BY_NAME[kind].label)
    if version == "linked" or "," in version:
        return result.refuse("the earlier version can't be downloaded")
    pinned = {"npm": "%s@%s", "pnpm": "%s@%s", "yarn": "%s@%s", "bun": "%s@%s", "volta": "%s@%s", "pip": "%s==%s", "pipx": "%s==%s",
              "uv": "%s==%s"}.get(kind)
    spec = pinned % (name, version) if pinned and version else name
    if kind == "npm":
        prefix = change.root[: -len("/lib/node_modules")]
        npm = _which("npm", prefix + "/bin")
        return result.run([npm, "install", "--global", "--prefix", prefix, spec], _with_path(prefix + "/bin")) if npm else _missing(result, "npm")
    if kind == "pip":
        return _plan_pip(result, change.root, ["install", spec])
    commands = {
        "brew": ["brew", "install", name], "cask": ["brew", "install", "--cask", name], "tap": ["brew", "tap", name],
        "pnpm": ["pnpm", "add", "--global", spec], "yarn": ["yarn", "global", "add", spec], "bun": ["bun", "add", "--global", spec],
        "volta": ["volta", "install", spec], "pipx": ["pipx", "install", "--force", spec], "uv": ["uv", "tool", "install", "--force", spec],
        "cargo": ["cargo", "install", "--force", name] + (["--version", version] if version else []),
        "composer": ["composer", "global", "require", name], "ollama": ["ollama", "pull", name],
        "dotnet": ["dotnet", "tool", "install", "--global", name], "rustup": ["rustup", "toolchain", "install", name],
        "extension": ["code", "--install-extension", name], "uv-python": ["uv", "python", "install", name],
    }
    if kind in commands:
        return _tool(result, commands[kind])
    if kind == "apt":
        return _admin(result, ["apt-get", "install", "--yes", name])
    return result.refuse("Aftermath doesn't know how to put this back")


# --------------------------------------------------------------------------
# Doing
# --------------------------------------------------------------------------


def execute(result, say):
    """Run a plan's steps. Returns (worked, message)."""
    messages = []
    for step in result.steps:
        say("  $ %s" % step.text if step.argv else "  %s" % step.text)
        optional = getattr(step, "optional", False)
        try:
            if step.action:
                messages.append(step.action())
                continue
            done = subprocess.run(step.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
                                  env=dict(os.environ, **dict(_with_path(), **step.env)))
        except (UndoFailed, files.Conflict) as problem:
            return False, str(problem)
        except (OSError, shutil.Error, subprocess.SubprocessError) as problem:
            if optional:
                continue
            return False, str(problem)
        if done.returncode and not optional:
            tail = done.stdout.decode("utf-8", "replace").strip().splitlines()[-4:]
            return False, "it failed:\n    " + "\n    ".join(tail or ["exit code %d" % done.returncode])
    if result.leaves and result.leaves[0]:
        worked = files.same(files.describe(result.change.name, keep=False), result.leaves[0])
    else:
        worked = status(result.change) == GONE
    if not worked:
        return False, "the command ran, but the change is still there"
    return True, next((m for m in reversed(messages) if m), "undone")


def order(changes):
    """Newest first, with things that use other things going before them."""
    rank = {"process": 0, "container": 1, "network": 2, "volume": 3, "image": 4}
    # Within one command, packages go before the settings and folders that hold them.
    holders = ("file", "home", "program", "app")

    def place(change):
        if change.kind == "process" and (change.after or {}).get("command", "").split(" ")[0].lower() in _ENGINES:
            return 9  # containers can only be removed while Docker still runs
        return rank.get(change.kind, 5)

    return sorted(changes, key=lambda c: (place(c), -(c.call or 0), c.kind in holders, c.dependency or 0, -c.id))


# --------------------------------------------------------------------------
# Choosing and carrying out
# --------------------------------------------------------------------------


def describe(change):
    """A few words naming a change, for messages."""
    from .report import Item

    item = Item(change, None)
    return "%s %s" % (item.label, item.title)


def choose(store, words, session=None, aside=None):
    """The open changes that ids, names, ports, `last` or `all` refer to.

    What `all` leaves for you to decide is added to the list `aside`.
    """
    open_changes = store.changes()
    chosen, scope, skip = [], session, False
    for index, word in enumerate(words):
        if word == "--session" and index + 1 < len(words):
            scope = words[index + 1]
    if "--all" in words:
        scope = None
    for word in words:
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = word == "--session"
            continue
        for part in word.split(","):
            part = part.strip().lstrip("#")
            if not part:
                continue
            if part == "all":
                every = [c for c in open_changes if (scope is None or c.session == scope) and c.kind not in PERMANENT]
                found = [c for c in every if not is_unsure(c)]
                unsure = [c for c in every if is_unsure(c)]
                if not every:
                    raise UndoFailed("there is nothing to undo here")
                if not found:
                    raise UndoFailed("only the timing ties these to %s, so undo by number what isn't yours: %s"
                                     % (_culprit(unsure[0]), ", ".join("#%d %s" % (c.id, describe(c)) for c in unsure)))
                if aside is not None:
                    aside += unsure
            elif part == "last":
                found = _last([c for c in open_changes if (scope is None or c.session == scope) and c.kind not in PERMANENT])
            else:
                found = _match(open_changes, part, scope)
            chosen += [c for c in found if c not in chosen]
    if not chosen:
        raise UndoFailed("say which changes to undo, by number or name, or use `last` or `all`")
    if aside:
        aside[:] = [c for c in aside if c not in chosen]
    mains = {(c.session, c.call, c.kind, c.root) for c in chosen if not c.dependency}
    return order([c for c in chosen if not (c.dependency and (c.session, c.call, c.kind, c.root) in mains)])


def _last(changes):
    """What the latest command changed. With `aftermath run`, that includes what it left running."""
    if not changes:
        raise UndoFailed("there is nothing to undo here")
    newest = max(changes, key=lambda c: c.id)
    if newest.session.startswith("run-"):
        return [c for c in changes if c.session == newest.session]
    return [c for c in changes if c is newest or newest.call and (c.session, c.call) == (newest.session, newest.call)]


def _match(changes, word, scope):
    if re.match(r"^\d+(-\d+)?$", word):
        first, _, last = word.partition("-")
        wanted = range(int(first), int(last or first) + 1)
        found = [c for c in changes if c.id in wanted]
        if found or last:
            return found
    path = os.path.normpath(os.path.expanduser(word))
    port = int(word.lstrip(":")) if re.match(r"^:?\d{2,5}$", word) else None
    named = ([c for c in changes if word in (c.name, (c.after or c.before or {}).get("name")) or c.name == path
              or c.kind in ("home", "program", "app") and os.path.join(c.root, c.name) == path]
             or [c for c in changes if port and port in ((c.after or {}).get("ports") or ())]
             or [c for c in changes if port is None and _words(word) and _words(word) <= _called(c) and not c.dependency and c.kind not in PERMANENT])
    near = [c for c in named if c.session == scope]
    if not named:
        raise UndoFailed("there is no open change #%s" % word if word.isdigit() else "nothing called %s is on the list" % word)
    return near or named


def _words(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _called(change):
    """Words someone might use for this. `postgres` finds the image postgres:17 and the container that runs it."""
    about = change.after or change.before or {}
    name = os.path.basename(change.name) if change.kind == "file" else change.name
    return _words(" ".join(str(t) for t in (name, about.get("name"), about.get("image"), about.get("command")) if t))


def carry_out(store, plans, say):
    """Carry out plans from plan_all(). Returns (undone, [(change, why not)]).

    Each is worked out once more just before it runs, and left alone if it would
    now take anything other than the steps that were agreed to.
    """
    from .tracker import Tracker

    done, left = [], []
    try:
        for agreed in plans:
            change, look = agreed.change, Look()
            now = plan(change, [c for c in store.changes() if c.id != change.id], look)
            if change.kind not in PERMANENT and status(change, look) == GONE:
                worked, message = True, "gone along with an earlier step" if done else "it was already gone"
            elif not (agreed.possible and now.possible):
                refusal = agreed if not agreed.possible else now
                left.append((change, refusal.reason))
                say("#%d %s: left alone, %s" % (change.id, describe(change), refusal.reason))
                if refusal.manual:
                    say("    " + refusal.manual)
                continue
            elif now.texts != agreed.texts:
                worked, message = False, "it would now take different steps: %s" % "; ".join(now.texts)
            else:
                say("#%d %s" % (change.id, describe(change)))
                worked, message = execute(now, lambda line: say("  " + line.strip()))
            if not worked:
                left.append((change, message))
                say("  not undone: %s" % message)
                continue
            say("  %s" % message)
            after = Look()
            with store:
                for item in [change] + [c for c in now.also if status(c, after) == GONE]:
                    store.set_status(item.id, "undone")
            done.append(change)
    finally:
        # Take a fresh look, so the removals aren't reported as new changes.
        with store:
            Tracker(store).observe(record=False)
    return done, left
