"""Looks back through saved sessions for what is still on this machine.

Claude Code keeps a transcript of each session (30 days by default) with the
time every command started and ended, and so does Copilot. A package whose creation time falls inside
one of those windows was put there by that command, even deep inside a script.

This only looks. It can't tell a first install from an upgrade of something you
already had, so it never removes anything; it prints the command that would.
"""

import bisect
import calendar
import glob
import json
import os
import re
import sys
import time

from . import collect, copilot, docker, files, paths, procs, report, shell, tracker, undo
from .store import Change


class Call:
    __slots__ = ("start", "end", "session", "cwd", "tool", "text", "background", "failed")

    def __init__(self, start, session, cwd, tool, text, background=False):
        self.start, self.end, self.session, self.cwd, self.tool, self.text = start, None, session, cwd, tool, text
        self.background, self.failed = background, False

    @property
    def project(self):
        return os.path.basename(self.cwd.rstrip("/")) if self.cwd and self.cwd != paths.HOME else "~"


_RESULT = re.compile(rb'"tool_use_id":"([^"]+)"')
_STAMP = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z"')
_ERROR = re.compile(rb'"is_error":\s*true')
_TOOLS = (b'"Bash"', b'"PowerShell"', b'"Edit"', b'"Write"', b'"MultiEdit"', b'"NotebookEdit"')


def _epoch(text):
    whole, _, fraction = text.partition(".")
    return calendar.timegm(time.strptime(whole, "%Y-%m-%dT%H:%M:%S")) + float("0." + fraction if fraction else 0)


def transcripts():
    """(Claude Code's, Copilot's)"""
    return (glob.glob(os.path.join(glob.escape(paths.CLAUDE_DIR), "projects", "**", "*.jsonl"), recursive=True),
            glob.glob(os.path.join(glob.escape(copilot.SESSIONS), "*", "events.jsonl")))


def read_calls(names, progress=None):
    """Every shell command and file edit in the transcripts, and the sessions with any: {id: who}."""
    calls, sessions = {}, {}
    for number, name in enumerate(names):
        if progress:
            progress(number, len(names))
        try:
            handle = open(name, "rb")
        except OSError:
            continue
        with handle:
            if os.path.basename(name) == "events.jsonl":
                _read_copilot(handle, os.path.basename(os.path.dirname(name)), calls, sessions)
                continue
            for line in handle:
                if b'"tool_result"' in line and b'"tool_use_id"' in line:
                    _finish(calls, line)
                elif b'"tool_use"' in line and any(t in line for t in _TOOLS):
                    try:
                        _start(calls, sessions, json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
    return sorted(calls.values(), key=lambda c: c.start), sessions


def _start(calls, sessions, entry):
    blocks = entry["message"]["content"]
    if entry.get("type") != "assistant" or not isinstance(blocks, list):
        return
    when = _epoch(entry["timestamp"].rstrip("Z"))
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "tool_use" or block["id"] in calls:
            continue  # resumed and forked sessions repeat earlier entries
        given = block.get("input") or {}
        text = given.get("command") or given.get("file_path") or given.get("notebook_path")
        if text:
            session = entry.get("sessionId") or ""
            sessions[session] = "Claude"
            calls[block["id"]] = Call(when, session, entry.get("cwd") or "", block["name"], text, bool(given.get("run_in_background")))


def _finish(calls, line):
    stamps = _STAMP.findall(line)
    for identifier in _RESULT.findall(line):
        call = calls.get(identifier.decode("ascii", "replace"))
        if call is not None and call.end is None and stamps:
            call.end = _epoch(stamps[0].decode())
            call.failed = bool(_ERROR.search(line))


def _read_copilot(handle, session, calls, sessions):
    cwd = ""
    for line in handle:
        if not any(mark in line for mark in (b'"session.start"', b'"session.resume"', b'"tool.execution_')):
            continue
        try:
            entry = json.loads(line)
            kind, data = entry["type"], entry["data"]
            if kind in ("session.start", "session.resume"):
                cwd = (data.get("context") or {}).get("cwd") or cwd
            elif kind == "tool.execution_start" and data.get("toolName") in copilot.TOOLS:
                given, when = data.get("arguments") or {}, _epoch(entry["timestamp"].rstrip("Z"))
                tool = copilot.TOOLS[data["toolName"]]
                for number, text in enumerate([given.get("command")] if tool in ("Bash", "PowerShell") else copilot.edited(given)):
                    if text:
                        sessions[session] = "Copilot"
                        calls[(session, data["toolCallId"], number)] = Call(when, session, cwd, tool, text, tool == "Bash" and copilot.in_background(given))
            elif kind == "tool.execution_complete":
                said, number = (data.get("result") or {}).get("content") or "", 0
                while (session, data["toolCallId"], number) in calls:
                    call, number = calls[(session, data["toolCallId"], number)], number + 1
                    call.end, call.background = _epoch(entry["timestamp"].rstrip("Z")), call.background or copilot.in_background({}, said)
                    call.failed = not data.get("success", True) or copilot.failed(said)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

_LAST_RESORT = 900  # seconds a command without a recorded end is assumed to run


class Windows:
    """Finds which command was running at a given moment."""

    def __init__(self, calls):
        self.calls = [c for c in calls if c.tool in ("Bash", "PowerShell")]
        self.starts = [c.start for c in self.calls]
        self.mentions = {}

    def at(self, when, kind, name):
        """(call, named) for the command that explains something appearing at `when`."""
        best = None
        index = bisect.bisect_right(self.starts, when + 1)
        for call in reversed(self.calls[max(0, index - 300):index]):
            end = call.end if call.end is not None else call.start + _LAST_RESORT
            if call.background or call.end is not None and call.end - call.start < 2 and "&" in call.text:
                end = max(end, call.start + _LAST_RESORT)
            if when > end + 2:
                continue
            if self._names(call, kind, name):
                return call, True
            # One that doesn't name it must at least look able to have brought it.
            if best is None and (tracker.uses_its_tool(kind, call.text) or tracker.may_have_brought(kind, call.text)):
                best = call
        return (best, False) if best else (None, False)

    def _names(self, call, kind, name):
        key = id(call)
        if key not in self.mentions:
            self.mentions[key] = {(m.kind, m.name) for m in shell.packages(call.text)}
        if (kind, name) in self.mentions[key] or (kind, "*") in self.mentions[key]:
            return True
        return kind in ("program", "home", "app") and tracker.names_it(name, call.text)


class Found:
    """Something a past command left here."""

    __slots__ = ("change", "call", "named", "dependencies", "size")

    def __init__(self, change, call, named):
        self.change, self.call, self.named = change, call, named
        self.dependencies, self.size = [], None


def _change(kind, root, name, after, dependency=False):
    return Change({"id": 0, "kind": kind, "root": root, "name": name, "action": "added", "before": None, "after": json.dumps(after),
                   "certain": 1, "dependency": int(bool(dependency)), "status": "open"})


def find_installed(calls):
    windows, out = Windows(calls), []
    if not windows.calls:
        return out
    oldest = windows.starts[0] - 2
    for kind in collect.ALL:
        # A folder's change time moves whenever something inside does, so without a creation time it proves nothing.
        if kind.name in ("cron", "mcp", "claude-plugin", "tap") or kind.name == "home" and not paths.MAC:
            continue
        for root in kind.roots():
            for name, version in kind.items(root).items():
                born = kind.born(root, name, version)
                if born is None or born < oldest:
                    continue
                call, named = windows.at(born, kind.name, name)
                if call is not None:
                    out.append(Found(_change(kind.name, root, name, {"version": version}, not named and kind.is_dependency(root, name, version)), call, named))
    commands = set()
    for item in out:
        commands |= collect.BY_NAME[item.change.kind].programs(item.change.root, item.change.name)
    return _fold([i for i in out if i.change.kind != "program" or i.change.name not in commands])


def _fold(found):
    mains, out = {}, []
    for item in found:
        if not item.change.dependency:
            mains.setdefault((id(item.call), item.change.kind, item.change.root), item)
    for item in found:
        main = mains.get((id(item.call), item.change.kind, item.change.root)) if item.change.dependency else None
        if main is not None:
            main.dependencies.append(item.change)
        else:
            out.append(item)
    return out


def find_docker(calls):
    listing, windows, out = docker.listing(), Windows(calls), []
    if not listing or not windows.calls:
        return out
    pulled = {}
    for call in windows.calls:
        if "docker" in call.text or "podman" in call.text:
            for mention in shell.packages(call.text):
                if mention.kind == "image" and mention.action == "add":
                    pulled.setdefault(mention.name, call)
    for kind, items in listing.items():
        for identifier, info in items.items():
            if kind == "image":
                call = next((pulled[t] for t in info["tags"] if t in pulled), None)
                named = call is not None
            else:
                call, named = windows.at(info["born"], kind, info["name"]) if info.get("born") and info["born"] >= windows.starts[0] - 2 else (None, False)
                if call is not None and not named and "docker" not in call.text and "podman" not in call.text:
                    call = None
            if call is not None:
                out.append(Found(_change(kind, "", identifier, info), call, named))
    return out


def find_files(calls):
    """{path: [calls]} for files outside any repo that Claude edited and that still exist."""
    out = {}
    for call in calls:
        if call.failed:
            continue
        project = paths.project_root(call.cwd) if call.cwd and os.path.isdir(call.cwd) else call.cwd or None
        if call.tool in ("Bash", "PowerShell"):
            if "~" not in call.text and "$HOME" not in call.text and paths.HOME not in call.text and "/etc/" not in call.text:
                continue
            if shell.is_read_only(call.text):
                continue
            targets = [p for p, reason in _named_writes(call) if reason == "write"]
        else:
            targets = [shell.expand(call.text, call.cwd)]
        for path in targets:
            if path and os.path.isfile(path) and paths.outside(path, project):
                out.setdefault(path, []).append(call)
    return out


def _named_writes(call):
    """Only redirections, edits in place and the like: not every path an unknown program was given."""
    for path, reason in shell.write_targets(call.text, call.cwd):
        base = os.path.basename(path)
        if re.search(r">>?\s*[\"']?[^\s;&|]*%s|\b(tee|sed|cp|mv|touch|ln|install)\b" % re.escape(base), call.text):
            yield path, reason


def find_effects(calls):
    counts = {}
    for call in calls:
        if call.tool in ("Bash", "PowerShell") and not call.failed:
            for service, summary in shell.external_effects(call.text):
                counts.setdefault(service, []).append(summary)
    return counts


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------


def scan(progress=None, budget=4.0):
    names = sum(transcripts(), [])
    calls, sessions = read_calls(names, progress)
    found = find_installed(calls) + find_docker(calls)
    deadline = time.monotonic() + budget
    for item in found:
        entry = report.Item(item.change, None, item.dependencies)
        item.size = report._size(entry, deadline, None)
    found.sort(key=lambda f: (report.GROUPS.index(report.Item(f.change, None).group), -(f.size or 0), f.change.name))
    return {
        "sessions": len(sessions), "agents": sorted(set(sessions.values())), "transcripts": len(names), "commands": sum(1 for c in calls if c.tool in ("Bash", "PowerShell")),
        "since": calls[0].start if calls else None, "found": found, "running": [p for p in procs.leftovers() if p.orphan],
        "files": find_files(calls), "effects": find_effects(calls),
    }


def _day(when):
    return time.strftime("%d %b", time.localtime(when)).lstrip("0")


_EFFECT_WORDS = {"pushed": "push", "force-pushed": "force push"}


def effect_lines(effects):
    """`git: 14 pushes, 1 force push`."""
    out = []
    for service, summaries in sorted(effects.items(), key=lambda e: -len(e[1])):
        if service == "git":
            forced = sum(1 for s in summaries if s.startswith("force"))
            parts = [report.plural(len(summaries) - forced, "push").replace("pushs", "pushes")] if len(summaries) > forced else []
            parts += [report.plural(forced, "force push").replace("pushs", "pushes")] if forced else []
            out.append("git: " + ", ".join(parts))
        else:
            out.append("%s: %s" % (service, report.plural(len(summaries), "action")))
    return out


def render(data, color=False, width=None, commands=False):
    style = report.Style(color)
    width = min(width or report.shutil.get_terminal_size((100, 24)).columns, 120)
    if not data["commands"]:
        looked, apps = [paths.tilde(os.path.join(paths.CLAUDE_DIR, "projects"))], "Claude Code"
        if os.path.isdir(paths.COPILOT_DIR):
            looked, apps = looked + [paths.tilde(copilot.SESSIONS)], "Claude Code or Copilot"
        return "Aftermath found no saved %s sessions in %s." % (apps, " or ".join(looked))
    lines = [style.bold("Aftermath") + "  %s and %s since %s" % (
        report.plural(data["sessions"], data["agents"][0] + " session" if len(data["agents"]) == 1 else "session"), report.plural(data["commands"], "command"), _day(data["since"])), ""]
    found = data["found"]
    if found:
        lines.append(style("1;36", "Still on this machine"))
        entries = [report.Item(f.change, None, f.dependencies) for f in found]
        label_width = max(len(e.label) for e in entries)
        name_width = min(max(len(e.title) for e in entries), 34)
        for item, entry in zip(found, entries):
            facts = "  ".join(p for p in (entry.detail, report.size_text(item.size)) if p)
            origin = "%s, %s" % (_day(item.call.start), item.call.project) + ("" if item.named else ", inferred")
            left = "  %s  %s  %s" % (entry.label.ljust(label_width), style.bold(report.fit(entry.title, name_width).ljust(name_width)), facts)
            used = 2 + label_width + 2 + name_width + 2 + len(facts)
            lines.append(left + style.dim("  " + report.fit(origin, max(0, width - used - 2))))
            if commands:
                plan = undo.plan(item.change, item.dependencies, quick=True)
                for step in plan.steps or ():
                    lines.append("      " + step.text)
                if plan.manual:
                    lines.append("      " + plan.manual)
        lines.append("")
    if data["running"]:
        lines.append(style("1;36", "Still running, detached from the session that started it"))
        for process in data["running"]:
            info = process.describe()
            ports = " ".join(":%d" % p for p in info["ports"])
            lines.append("  %s  %s" % (style.bold(info["command"]), "  ".join(p for p in (ports, "up " + report.duration(time.time() - info["started"]),
                                                                                         "pid %d" % info["pid"]) if p)))
        lines.append("")
    if data["files"]:
        lines.append(style("1;36", "Files edited outside a repo"))
        ranked = sorted(data["files"].items(), key=lambda f: -len(f[1]))
        for path, calls in ranked[:15]:
            lines.append("  %s  %s, last %s in %s" % (style.bold(paths.tilde(path)), report.plural(len(calls), "edit"), _day(calls[-1].start), calls[-1].project))
        if len(ranked) > 15:
            lines.append("  and %d more" % (len(ranked) - 15))
        lines.append("")
    if data["effects"]:
        lines.append(style("1;31", "Left this machine, and can't be undone"))
        lines.append("  " + "; ".join(effect_lines(data["effects"])))
        lines.append("")
    total = sum(f.size or 0 for f in found)
    if found or data["running"] or data["files"]:
        parts = []
        if found:
            parts.append("%s still here" % report.plural(len(found), "thing") + (" (about %s)" % report.size_text(total) if report.size_text(total) else ""))
        if data["running"]:
            parts.append("%s still running" % report.plural(len(data["running"]), "process"))
        if parts:
            lines.append(style.bold(report.joined(parts) + "."))
        lines.append("This only looked. Aftermath wasn't watching then, so it can't tell an install from an upgrade:")
        lines.append("check before you remove anything." + ("" if commands else " To see the removal commands, add --commands."))
    else:
        lines.append("Nothing from those sessions is still here.")
    return "\n".join(lines)


def as_dict(data):
    return {
        "sessions": data["sessions"], "commands": data["commands"], "since": data["since"],
        "found": [dict(kind=f.change.kind, title=report.Item(f.change, None).title, detail=report.Item(f.change, None, f.dependencies).detail,
                       size=f.size, when=f.call.start, project=f.call.project, command=shell.redact(f.call.text)[:300], named=f.named,
                       dependencies=[d.name for d in f.dependencies],
                       remove=[s.text for s in undo.plan(f.change, f.dependencies, quick=True).steps]) for f in data["found"]],
        "running": [p.describe() for p in data["running"]],
        "files": {paths.tilde(p): len(c) for p, c in data["files"].items()},
        "effects": {service: len(items) for service, items in data["effects"].items()},
    }


def _progress():
    """A counter on stderr, only for people watching a terminal."""
    if not sys.stderr.isatty():
        return None

    def show(number, total):
        if number % 10 == 0 or number == total - 1:
            print("\rReading sessions %d/%d " % (number + 1, total), end="", file=sys.stderr, flush=True)
        if number == total - 1:
            print("\r" + " " * 40 + "\r", end="", file=sys.stderr, flush=True)
    return show


def main(argv):
    data = scan(_progress())
    if "--json" in argv:
        print(json.dumps(as_dict(data), indent=1))
    else:
        print(render(data, report.use_color(), commands="--commands" in argv))
    return 0
