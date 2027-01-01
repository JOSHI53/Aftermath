"""Turns before-and-after snapshots into recorded changes, each tied to a command.

Every hook calls observe(). Whatever changed since the last look happened while
the commands still marked as running were running, so they are the candidates.
Naming the package in the command makes a match certain; an install that shows
up while `./setup.sh` runs is recorded too, and marked as inferred.
"""

import json
import os
import re
import time

from . import collect, docker, files, paths, shell

# A command that never reported back (Esc, a crash) stops being a candidate.
_GRACE = 90
_DEFAULT_TIMEOUT = 600
_BACKGROUND_LIFE = 86400

#: What anything can put on a machine, you included, and what may hold your own work.
LOOSE = docker.KINDS + ("file", "home", "program", "app", "cron")


class Tracker:
    def __init__(self, store):
        self.store = store

    # -- looking -----------------------------------------------------------

    def observe(self, command="", record=True):
        """Compare the machine with the last look and record the differences."""
        store, now = self.store, time.time()
        collect.forget()
        last = store.get("observed_at")
        first = last is None
        candidates = [] if first or not record else self._candidates(last)
        since = min([c["started"] for c in candidates] or [now]) - 2
        stamps = store.stamps()
        found = []

        for kind in collect.ALL:
            trigger = getattr(kind, "trigger", None)
            if trigger is not None and not first and not trigger.search(command):
                continue
            roots = kind.roots()
            for root in roots:
                stamp = kind.stamp(root)
                known = stamps.get((kind.name, root))
                if known == stamp:
                    continue
                items = kind.items(root)
                old = store.items(kind.name, root) if known is not None else None
                store.save_state(kind.name, root, stamp, items)
                if first or not candidates:
                    continue
                if old is None:
                    # First sight of this place: only count what is newer than the command.
                    old = {n: v for n, v in items.items() if (kind.born(root, n, v) or 0) < since}
                found += self._compare(kind, root, old, items)
            for (name, root) in stamps:
                if name == kind.name and root not in roots and not os.path.exists(root):
                    old = store.items(name, root) or {}
                    store.drop_state(name, root)
                    if candidates:
                        found += self._compare(kind, root, old, {})

        found += self._observe_files(first or not candidates)
        found += self._observe_docker(first, last, candidates, since)
        store.put("observed_at", now)
        if candidates and found:
            self._attribute(self._deduplicate(found), candidates)
        return found

    def _compare(self, kind, root, old, new):
        out = []
        for name in sorted(new):
            if name not in old:
                out.append(Finding(kind.name, root, name, "added", None, {"version": new[name]}))
            elif old[name] != new[name] and kind.upgrades and old[name] and new[name]:
                out.append(Finding(kind.name, root, name, "changed", {"version": old[name]}, {"version": new[name]}))
        for name in sorted(set(old) - set(new)):
            out.append(Finding(kind.name, root, name, "removed", {"version": old[name]}, None))
        for finding in out:
            if finding.action == "added":
                finding.dependency = kind.is_dependency(root, finding.name, finding.after["version"])
        return out

    def _observe_files(self, baseline):
        store = self.store
        quick = {}
        for path in files.watch_paths():
            stamp = files.quick_stamp(path)
            if stamp:
                quick[path] = stamp
        stamp = json.dumps(sorted(quick.items()))
        stamps = store.db.execute("SELECT stamp FROM state WHERE kind='file' AND root=''").fetchone()
        if stamps and stamps[0] == stamp:
            return []
        old = store.items("file", "") or {}
        new, out = {}, []
        for path, mark in quick.items():
            if path in old and old[path].get("quick") == mark:
                new[path] = old[path]
                continue
            meta = files.describe(path, keep=not paths.is_sensitive(path), limit=1048576)
            if meta:
                new[path] = dict(meta, quick=mark)
        if stamps is not None:
            for path in sorted(set(old) | set(new)):
                before, after = old.get(path), new.get(path)
                if not files.same(before, after):
                    out.append(Finding("file", "", path, _action(before, after), before, after))
        store.save_state("file", "", stamp, new)
        return [] if baseline else out

    def _observe_docker(self, first, last, candidates, since):
        store = self.store
        known = store.get("docker")
        if known is not None and last and docker.socket_path():
            if docker.changed_since(last) is False:
                return []
        current = docker.listing()
        if current is None:
            return []
        store.put("docker", {k: {i: v.get("name") for i, v in items.items()} for k, items in current.items()})
        if first or not candidates:
            return []
        out = []
        for kind, items in current.items():
            old = (known or {}).get(kind) or {}
            for identifier, info in sorted(items.items(), key=lambda item: item[1].get("name") or ""):
                if identifier in old:
                    continue
                # Without an earlier look, trust only objects that carry a date.
                if known is None and (info.get("born") is None or info["born"] < since):
                    continue
                out.append(Finding(kind, "", identifier, "added", None, info))
            for identifier, name in old.items():
                if identifier not in items:
                    out.append(Finding(kind, "", identifier, "removed", {"name": name}, None))
        return out

    # -- explaining --------------------------------------------------------

    def _candidates(self, last):
        """Commands that were running at some point since the last look."""
        out = []
        for call in self.store.running():
            if call["expires"] and call["expires"] < last:
                self.store.finish_call(call["id"], "lost")
            elif call["tool"] in ("Bash", "Monitor", "PowerShell"):
                out.append(call)
        return out

    def _deduplicate(self, found):
        """Drop side effects that are already explained by a package."""
        added = {(f.kind, f.name): f for f in found if f.action == "added"}
        programs = set()
        for finding in found:
            if finding.action != "changed" and finding.kind in collect.BY_NAME:
                programs |= collect.BY_NAME[finding.kind].programs(finding.root, finding.name)
        out = []
        for finding in found:
            if finding.kind == "program" and finding.name in programs:
                continue
            if finding.kind == "app" and any(k == "cask" for k, _ in added):
                continue
            if finding.kind == "home" and finding.action == "added" and finding.name.lstrip(".") in ("nvm", "pyenv", "volta", "ollama", "deno"):
                finding.note = "installer"
            out.append(finding)
        return out

    def _attribute(self, found, candidates):
        mentions = {}
        for call in candidates:
            mentions[call["id"]] = {(m.kind, m.name) for m in shell.packages(call["command"] or "")}
        explained = []
        for finding in found:
            if paths.ignored(finding.kind, finding.label) or finding.path and paths.ignored(finding.kind, finding.path):
                continue
            scored = []
            for call in candidates:
                scored.append((_score(finding, call["command"] or "", mentions[call["id"]]), not call["background"], call["id"], call))
            scored.sort(key=lambda s: s[:3], reverse=True)
            score, _, _, call = scored[0]
            if finding.kind == "home" and score < 2:
                place = os.path.join(finding.root, finding.name)
                if any(paths.within(f.root, place) and _score(f, call["command"] or "", mentions[call["id"]]) >= 2 for f in found if f is not finding):
                    score = 2
            if call["background"] and not score:
                continue  # nothing links it to a command that is only idling in the background
            if score < 2 and _is_someone_elses(finding, candidates):
                continue
            if finding.dependency is None and score < 3 and finding.kind in ("gem", "rpm", "composer"):
                named = any(_score(f, call["command"] or "", mentions[call["id"]]) >= 3 for f in found if f.kind == finding.kind)
                finding.dependency = named
            elif finding.dependency and {(finding.kind, finding.name), (finding.kind, finding.label)} & mentions[call["id"]]:
                finding.dependency = False  # asked for by name, whatever the manager says
            explained.append((finding, call, score))
        explained.sort(key=lambda e: bool(e[0].dependency))  # what was asked for, then what came along with it
        for finding, call, score in explained:
            self.store.record(call["session"], call["id"], finding.kind, finding.root, finding.name, finding.action,
                              finding.before, finding.after, certain=score >= 2, dependency=finding.dependency, note=finding.note)

    # -- commands ----------------------------------------------------------

    def begin(self, session, tool_use_id, tool, command, cwd, project, agent="", background=False, timeout=None, prompt=""):
        """A command is about to run: look now, and copy files it names."""
        store = self.store
        store.touch_session(session, project)
        self.observe(command)
        now = time.time()
        # A foreground command from an earlier prompt was cancelled or denied.
        for call in store.running(session):
            if not agent and not call["agent"] and not call["background"] and prompt and call["prompt"] not in (None, "", prompt):
                self.settle_files(call)
                store.finish_call(call["id"], "lost")
        life = _BACKGROUND_LIFE if background else (timeout or _DEFAULT_TIMEOUT) + _GRACE
        call_id = store.open_call(session=session, tool_use_id=tool_use_id, agent=agent, tool=tool, command=shell.redact(command)[:4000],
                                  cwd=cwd, background=int(background), started=now, expires=now + life, status="running", prompt=prompt)
        targets = shell.write_targets(command, cwd)
        if targets:
            captured = files.capture(targets, project, "call-%d" % call_id)
            if captured:
                store.db.execute("UPDATE calls SET before=? WHERE id=?", (json.dumps(captured), call_id))
        return call_id

    def finish(self, tool_use_id, command="", failed=False, background=False):
        """A command ended, or moved to the background: look again and record what it changed."""
        call = self.store.call_for(tool_use_id)
        self.observe(command)
        if call is None or call["status"] != "running":
            return
        background = background or bool(call["background"])
        self.settle_files(call, final=not background)
        for service, summary in shell.external_effects(command):
            self.store.record(call["session"], call["id"], "remote", service, "%s @%d" % (shell.redact(summary), call["id"]), "sent",
                              None, {"service": service, "summary": shell.redact(summary)}, certain=not failed,
                              note="the command reported an error" if failed else None)
        if background:
            self.store.db.execute("UPDATE calls SET background=1, expires=? WHERE id=?", (time.time() + _BACKGROUND_LIFE, call["id"]))
        else:
            self.store.finish_call(call["id"])

    def settle_files(self, call, final=True):
        """Compare the paths a command named with how they are now.

        A background command may still write, so with final=False nothing kept for it is dropped.
        """
        captured = json.loads(call["before"]) if call["before"] else {}
        for path, entry in captured.items():
            before = entry.get("meta")
            after = files.describe(path)
            if files.same(before, after) or paths.ignored("file", path) or self._explained(call, path):
                if final:
                    files.discard_tree(entry)
                continue
            extra = {"tree": entry["tree"]} if entry.get("tree") else None
            # The home-folder watch may have seen the same new folder already.
            if os.path.dirname(path) == paths.HOME:
                self.store.db.execute("DELETE FROM changes WHERE kind='home' AND name=? AND call=?", (os.path.basename(path), call["id"]))
            self.store.record(call["session"], call["id"], "file", "", path, _action(before, after), before, after, extra=extra)

    def _explained(self, call, path):
        """Is this path part of a package that was already recorded for this command?"""
        rows = self.store.db.execute("SELECT kind, root, name, after FROM changes WHERE call=? AND status='open'", (call["id"],))
        for row in rows:
            kind = collect.BY_NAME.get(row["kind"])
            if kind is None or row["kind"] in ("home", "mcp", "cron", "claude-plugin", "apt", "rpm"):
                continue
            version = (json.loads(row["after"]) if row["after"] else {}).get("version") or ""
            place = kind.location(row["root"], row["name"], version)
            if paths.within(path, place) or paths.within(place, path):
                return True
        return False

    # -- file tools --------------------------------------------------------

    def begin_edit(self, session, tool_use_id, tool, edited, cwd, project, agent=""):
        captured = files.capture([(path, "write") for path in edited], project, "edit")
        if not captured:
            return
        self.store.touch_session(session, project)
        now = time.time()
        self.store.open_call(session=session, tool_use_id=tool_use_id, agent=agent, tool=tool, command=" ".join([tool] + [paths.tilde(path) for path in edited]),
                             cwd=cwd, started=now, expires=now + 3600, status="running", before=json.dumps(captured))

    def finish_edit(self, tool_use_id):
        call = self.store.call_for(tool_use_id)
        if call is None or call["status"] != "running":
            return
        self.settle_files(call)
        self.store.finish_call(call["id"])
        for path in json.loads(call["before"]) if call["before"] else ():
            self._accept_file(path)

    def _accept_file(self, path):
        """Note a settings file's new content so the next look doesn't report it twice."""
        mark, items = files.quick_stamp(path), self.store.items("file", "")
        if items is None or path not in items and path not in files.watch_paths():
            return
        items.pop(path, None)
        if mark:
            items[path] = dict(files.describe(path, keep=not paths.is_sensitive(path), limit=1048576) or {}, quick=mark)
        stamp = json.dumps(sorted((p, m["quick"]) for p, m in items.items()))
        self.store.save_state("file", "", stamp, items)

    # -- reconciling -------------------------------------------------------

    def settle(self, session, agent=None, everything=False):
        """Close commands that will never report back, such as ones stopped with Esc."""
        pending = [c for c in self.store.running(session)
                   if (everything or not c["background"]) and (agent is None or c["agent"] == agent)]
        if not pending:
            return
        self.observe()
        for call in pending:
            self.settle_files(call)
            self.store.finish_call(call["id"], "done" if call["background"] else "lost")

    def check_background(self, session):
        """Pick up files that background commands have written so far."""
        for call in self.store.running(session):
            if call["background"] and call["before"]:
                self.settle_files(call, final=False)


class Finding:
    __slots__ = ("kind", "root", "name", "action", "before", "after", "dependency", "note")

    def __init__(self, kind, root, name, action, before, after):
        self.kind, self.root, self.name, self.action, self.before, self.after = kind, root, name, action, before, after
        self.dependency = None
        self.note = None

    @property
    def label(self):
        info = self.after or self.before or {}
        return info.get("name") or self.name

    @property
    def path(self):
        return os.path.join(self.root, self.name) if self.kind in ("home", "program", "app") else None

    def __repr__(self):
        return "Finding(%s %s %s)" % (self.action, self.kind, self.label)


def _action(before, after):
    return "added" if before is None else "removed" if after is None else "changed"


def _by(tools, verbs):
    return r"(?:%s) (?:-\S+ )*(?:%s)(?![\w-])" % (tools, verbs)


_CHANGES = "(?:re|un)?install|add|remove|rm|upgrade|update"
_GLOBAL = r"(?:%s) (?:.* )?(?:-g|--global|--location=global|global|(?:un)?link)(?!\S)"
_BREW = _by("brew", _CHANGES + "|bundle|autoremove|cleanup|services|(?:un)?link|(?:un)?tap|migrate")

#: What can add or remove each kind of thing without naming it: `brew bundle` can, `brew list` can't.
_DONE_BY = {
    "brew": _BREW, "cask": _BREW, "tap": _BREW,
    "npm": _GLOBAL % "npm|cnpm", "pnpm": _GLOBAL % "pnpm", "yarn": _GLOBAL % "yarn", "bun": _GLOBAL % "bun",
    "volta": _by("volta", "(?:un)?install|pin|fetch") + "|" + _GLOBAL % "npm",
    "pip": _by(r"pip[\d.]*|python[\d.]* -m pip|uv pip", "(?:un)?install|sync"),
    "pipx": _by("pipx", "(?:re|un)?install(?:-all)?|upgrade(?:-all)?|(?:un)?inject"),
    "uv": _by("uv", "tool"),
    "uv-python": r"uvx? ",  # uv fetches a Python whenever it needs one
    "cargo": r"cargo (?:[+-]\S+ )*(?:b?install|uninstall|install-update)(?!\S)",
    "rustup": r"(?:rustup|cargo|rustc) ",  # so do these, when a project asks for a certain Rust
    "go": _by("go", "install|get"),
    "gem": _by("gem3?", "(?:un)?install|update|cleanup") + r"|bundler?(?: (?:install|update|add)(?!\S)|$)",
    "deno": _by("deno", "(?:un)?install"),
    "composer": _by("composer", "global"),
    "dotnet": _by("dotnet", "tool"),
    "apt": _by("apt|apt-get|aptitude", _CHANGES + "|purge|autoremove|(?:dist|full)-upgrade|build-dep") + r"|dpkg (?:.* )?(?:-i|-r|-P|--install|--remove|--purge)(?!\S)",
    "pacman": r"(?:pacman|yay|paru)(?: .*-[SRU]|$)",
    "rpm": _by("dnf|yum|microdnf", _CHANGES + "|erase|autoremove|group|groupinstall|localinstall|builddep|distro-sync|swap|downgrade") + r"|rpm (?:.* )?-[iUFe]",
    "snap": _by("snap", _CHANGES + "|refresh|revert"),
    "flatpak": _by("flatpak", _CHANGES),
    "node": _by("nvm", "(?:un)?install"),
    "pyenv": _by("pyenv", "(?:un)?install"),
    "extension": r"(?:code|cursor|windsurf|code-insiders|codium) (?:.* )?--(?:un)?install-extension",
    "ollama": _by("ollama", "pull|run|create|rm|cp"),
    "browser": r"(?=.*(?:playwright|puppeteer|patchright|cypress))(?=.* (?:install|i|ci|add)(?!\S))",
    "hf": _by("hf|huggingface-cli", "download|cache|delete-cache"),
    "claude-plugin": _by("claude", "plugins?"),
    "mcp": _by("claude", "mcp"),
    "cron": "crontab(?: |$)",
}
_DONE_BY.update(dict.fromkeys(docker.KINDS, r"(?:docker|podman|nerdctl)(?:-compose)? |(?:supabase|devcontainer|localstack|minikube|kind|k3d|ddev|lando|tilt|skaffold|act) "))

_GIT = _by("git", r"config|lfs|maintenance|credential\S*") + "|" + _by("gh", "auth|config")
_SHELL_SETUP = (r"(?:conda|mamba|micromamba|pnpm|pipx|uv|volta|deno|bun|gcloud|pyenv|opam) (?:.* )?(?:init|setup|ensurepath|update-shell|install|completions?)(?!\S)"
                r"|rustup")
#: The same for settings files, by a part of their path.
_SETTINGS_BY = (
    ("/.npmrc", _by("npm|pnpm|yarn|bun", "config|c|set|login|logout|adduser|token")), ("/.yarnrc", _by("yarn", "config|set|policies|plugin")),
    ("/.gitconfig", _GIT), ("/git/", _GIT), ("/.gitignore", _GIT),
    ("/.docker/", _by("docker", "login|logout|context|buildx|desktop|plugin|mcp")), ("/.aws/", _by("aws", "configure|sso|login")),
    ("/.kube/", r"kubectl (?:.* )?config |kube(?:ctx|ns)(?!\S)|(?:k3d|kind|minikube|doctl|eksctl) |gcloud container |aws eks |az aks "),
    ("/.cargo/", "rustup|" + _by("cargo", "login|logout")), ("/pip.conf", _by(r"pip[\d.]*", "config")),
    ("/.ssh/", "ssh-(?:keygen|copy-id)|gh auth |gcloud compute |vagrant |colima |limactl "), ("/.claude/", "claude "),
    ("/systemd/", "systemctl "), ("/LaunchAgents/", "launchctl |brew services "), ("/LaunchDaemons/", "launchctl |brew services "),
    ("/.gemrc", "gem sources "), ("/.tool-versions", "(?:asdf|mise) "), ("/mise/", "mise "), ("/uv/", "uv "), ("/.python-version", "pyenv |uv python "),
    ("/.condarc", _by("conda|mamba", "config")), ("/fish/", "fish"),
) + tuple((name, _SHELL_SETUP) for name in ("/.zshrc", "/.zshenv", "/.zprofile", "/.bashrc", "/.bash_profile", "/.profile"))


def _is_someone_elses(finding, candidates):
    """For what only the timing ties to a command: could you have done this in another window?"""
    if finding.kind not in LOOSE:
        return False
    if finding.kind in docker.KINDS and finding.action == "removed" and not (finding.kind == "volume" and not re.match(r"^[0-9a-f]{64}$", finding.name)):
        return True  # `docker run --rm` ends like this all the time. Only a named volume is worth a mention.
    return all(shell.explains_itself(call["command"] or "", finding.kind in ("home", "program", "app")) for call in candidates)


def uses_its_tool(kind, command, name="", action="added"):
    """Could this command have done it without naming it?"""
    pattern = _DONE_BY.get(kind) if kind != "file" else next((p for part, p in _SETTINGS_BY if part in name), None)
    if pattern is None:
        return False
    return any(re.match(pattern, " ".join([s.name] + s.argv[1:])) and not shell.only_reads(s) and not (action == "added" and shell.only_takes_away(s))
               and not (kind in docker.KINDS and shell.leaves_docker_alone(s)) for s in shell.parse(command))


def names_it(name, command):
    """Does the command name this file or program, other than to read it?"""
    folder, base = os.path.split(name)
    if base and folder and not base.startswith("."):
        base = os.path.basename(folder) + "/" + base  # many files are called `config`
    pattern = r"(?<![\w.-])%s(?![\w-])" % re.escape(base)
    seen = len(re.findall(pattern, command)) if base else 0
    return seen > 0 and seen > sum(len(re.findall(pattern, " ".join(s.argv))) for s in shell.parse(command) if shell.only_reads(s) or s.name in ("source", "."))


def may_have_brought(kind, command):
    """Could this command have brought something that neither its words nor its tool explain?"""
    if shell.may_install(command):
        return not (kind in LOOSE and shell.explains_itself(command, kind not in docker.KINDS))
    return kind in ("browser", "hf") and not shell.explains_itself(command)  # any program may fetch these


def _score(finding, command, mentions):
    """3: the command names it. 2: it runs the right tool. 0: only the timing fits."""
    name = finding.label
    wanted = {n for k, n in mentions if k == finding.kind}
    if finding.kind == "image":
        if wanted & {t for t in (finding.after or {}).get("tags") or [name]}:
            return 3
    elif name in wanted or finding.name in wanted:
        return 3
    elif finding.kind in ("brew", "cask", "apt", "ollama", "node", "pyenv", "rustup", "uv-python") and any(
        name.startswith(w + "@") or name.startswith(w) and len(w) > 2 for w in wanted
    ):
        return 3
    elif finding.kind == "tap" and any(name in w or w in name for w in wanted):
        return 3
    if finding.kind in ("file", "program", "home", "app"):
        if names_it(name, command):
            return 3
        if finding.kind != "app" and shell.installer_url(command):
            return 2
    return 2 if uses_its_tool(finding.kind, command, name, finding.action) else 0
