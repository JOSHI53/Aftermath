"""Describes open changes in words: the report, one-line notices and JSON."""

import os
import re
import shutil
import sys
import time

from . import collect, docker, files, paths, undo
from .shell import redact

GROUPS = ("Running now", "Packages", "Runtimes", "Docker", "Files and settings", "Runs automatically", "Claude Code", "Downloads")
UNDO, MANUAL, PERMANENT = "undo", "manual", "permanent"


class Item:
    """One line of the report: a change, what it took, and how to reverse it."""

    def __init__(self, change, plan, extra=()):
        self.change, self.plan = change, plan
        self.extra = list(extra)  # dependencies shown under this change
        self.size = None

    @property
    def section(self):
        if self.change.kind in undo.PERMANENT:
            return PERMANENT
        return UNDO if self.plan.possible else MANUAL

    @property
    def group(self):
        kind = self.change.kind
        if kind == "process":
            return "Running now"
        if kind in docker.KINDS:
            return "Docker"
        if kind == "file":
            path = self.change.name
            if re.search(r"/Launch(Agents|Daemons)/|/systemd/|/cron\.d/|/autostart/", path):
                return "Runs automatically"
            return "Claude Code" if paths.within(path, paths.CLAUDE_DIR) else "Files and settings"
        source = collect.BY_NAME.get(kind)
        return {"Files": "Files and settings"}.get(source.group, source.group) if source else "Packages"

    @property
    def label(self):
        kind = self.change.kind
        if kind == "process":
            return "process"
        if kind in docker.LABELS:
            return kind
        if kind in ("file", "home"):
            return "folder" if (self.change.after or self.change.before or {}).get("type", (self.change.after or {}).get("version")) in ("dir", "folder") else "file"
        if kind in undo.PERMANENT:
            return (self.change.after or {}).get("service", kind)
        source = collect.BY_NAME.get(kind)
        return source.label if source else kind

    @property
    def title(self):
        change, info = self.change, self.change.after or self.change.before or {}
        if change.kind == "process":
            return info.get("command", "")
        if change.kind in undo.PERMANENT:
            return info.get("summary", "")
        if change.kind in docker.KINDS:
            name = info.get("name") or change.name
            return name[:12] if info.get("anonymous") else name
        if change.kind == "file":
            return paths.tilde(change.name)
        if change.kind in ("home", "program", "app"):
            return paths.tilde(os.path.join(change.root, change.name))
        return redact(change.name)

    @property
    def detail(self):
        change, before, after = self.change, self.change.before or {}, self.change.after or {}
        kind, parts = change.kind, []
        if kind == "process":
            parts += [", ".join(":%d" % p for p in after.get("ports") or [])] if after.get("ports") else []
            parts.append("up %s" % duration(time.time() - (after.get("started") or time.time())))
        elif kind in undo.PERMANENT:
            pass
        elif kind in docker.KINDS:
            if change.action == "removed":
                parts.append("deleted")
            elif kind == "container":
                parts.append(after.get("image", ""))
                parts.append(after.get("state", ""))
                parts += [":%d" % p for p in after.get("ports") or []]
        elif kind == "file":
            if change.action == "added":
                parts.append("new")
            elif change.action == "removed":
                parts.append("deleted")
            else:
                counts = files.diff_counts(before, after)
                parts.append("+%d -%d lines" % counts if counts else "changed")
        elif change.action == "changed":
            parts.append("%s to %s" % (before.get("version"), after.get("version")))
        elif change.action == "removed":
            parts.append("removed" + (", was %s" % before["version"] if before.get("version") else ""))
        else:
            version = after.get("version") or ""
            parts.append("new" if version in ("folder", "file") or version.startswith("-> ") or kind in ("program", "app") else version)
        if self.extra:
            parts.append("+ %d dependenc%s" % (len(self.extra), "y" if len(self.extra) == 1 else "ies"))
        if not change.certain and kind not in undo.PERMANENT and kind != "process":
            parts.append("inferred")
        return ", ".join(p for p in parts if p)

    @property
    def command(self):
        text = " ".join((self.change.command or "").split())
        return "" if self.change.kind == "process" and text == self.title else text

    def as_dict(self):
        change, plan = self.change, self.plan
        return {
            "id": change.id, "kind": change.kind, "group": self.group if self.section != PERMANENT else "Left the machine",
            "label": self.label, "title": self.title, "detail": self.detail, "action": change.action, "section": self.section,
            "size": self.size, "command": self.command, "certain": bool(change.certain), "unsure": undo.is_unsure(change), "session": change.session, "when": change.created,
            "steps": [s.text for s in plan.steps] if plan else [], "warning": plan.warning if plan else None,
            "reason": plan.reason if plan else None, "manual": plan.manual if plan else None,
            "dependencies": [c.name for c in self.extra], "tool_use_id": change.tool_use_id,
        }


# --------------------------------------------------------------------------
# Gathering
# --------------------------------------------------------------------------


def gather(store, session=None, sizes=True, look=None, budget=1.5):
    """Open changes that are still in place. Ones that are gone are closed on the way."""
    look = look or undo.Look()
    changes = store.changes(session)
    alive, gone = [], []
    for change in changes:
        if undo.status(change, look) == undo.GONE:
            gone.append(change)
        else:
            alive.append(change)
    if gone:
        with store:
            for change in gone:
                store.set_status(change.id, "gone")
    items, folded = [], {}
    mains = {}
    for change in alive:
        if not change.dependency:
            mains.setdefault((change.session, change.call, change.kind, change.root), change)
    for change in alive:
        main = mains.get((change.session, change.call, change.kind, change.root)) if change.dependency else None
        if main is not None:
            folded.setdefault(main.id, []).append(change)
    folded_ids = {c.id for group in folded.values() for c in group}
    for change in alive:
        if change.id in folded_ids:
            continue
        siblings = [c for c in alive if c.id != change.id]
        items.append(Item(change, undo.plan(change, siblings, look, quick=True), folded.get(change.id, ())))
    _fold_volumes(items)
    if sizes:
        deadline = time.monotonic() + budget
        for item in items:
            item.size = _size(item, deadline, look)
    order = {name: number for number, name in enumerate(GROUPS)}
    items.sort(key=lambda i: (i.section == PERMANENT, order.get(i.group, 99), i.change.id))
    return items


def _fold_volumes(items):
    """An unnamed volume belongs to its container; removing one removes the other."""
    covered = {c.id for i in items for c in i.plan.also if c.kind == "volume"}
    items[:] = [i for i in items if i.change.id not in covered]


def _size(item, deadline, look):
    change = item.change
    if change.action == "removed" or change.kind in undo.PERMANENT or time.monotonic() > deadline:
        return None
    if change.kind == "image":
        return (change.after or {}).get("size") or None
    if change.kind == "container":
        return docker.container_size(change.name) or None
    if change.kind == "file":
        if change.action != "added":
            return None
        return collect.folder_size(change.name, deadline)[0] or None
    source = collect.BY_NAME.get(change.kind)
    if source is None or change.kind in ("cron", "mcp", "claude-plugin", "tap"):
        return None
    total = 0
    for entry in [change] + item.extra:
        version = (entry.after or {}).get("version") or ""
        if hasattr(source, "size"):
            total += source.size(entry.root, entry.name)
        else:
            total += collect.folder_size(source.location(entry.root, entry.name, version), deadline)[0]
    return total or None


# --------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------


def size_text(count):
    if not count or count < 1024:
        return ""
    for unit in ("KB", "MB", "GB", "TB"):
        count /= 1024.0
        if count < 1000 or unit == "TB":
            return "%.1f %s" % (count, unit) if count < 10 and unit in ("GB", "TB") else "%d %s" % (round(count), unit)
    return ""


def duration(seconds):
    seconds = max(0, seconds)
    for limit, unit, name in ((60, 1, "s"), (3600, 60, "m"), (172800, 3600, "h"), (float("inf"), 86400, "d")):
        if seconds < limit:
            return "%d%s" % (seconds // unit, name)
    return ""


_NOUNS = {
    "npm": "npm package", "pnpm": "pnpm package", "yarn": "Yarn package", "bun": "Bun package", "volta": "Volta package",
    "brew": "Homebrew package", "cask": "Homebrew cask", "tap": "Homebrew tap", "pip": "Python package", "pipx": "pipx app",
    "uv": "uv tool", "cargo": "Cargo program", "go": "Go program", "gem": "Ruby gem", "deno": "Deno program",
    "composer": "Composer package", "dotnet": ".NET tool", "apt": "apt package", "pacman": "pacman package", "rpm": "dnf package",
    "snap": "snap", "flatpak": "Flatpak app", "node": "Node.js version", "pyenv": "Python version", "uv-python": "Python version",
    "rustup": "Rust toolchain", "extension": "editor extension", "ollama": "Ollama model", "browser": "test browser",
    "hf": "Hugging Face model", "claude-plugin": "Claude Code plugin", "mcp": "MCP server", "cron": "cron job", "program": "program",
    "app": "app", "home": "item in your home folder", "container": "container", "image": "Docker image", "volume": "Docker volume",
    "network": "Docker network", "process": "running process", "file": "file outside the repo",
}


def plural(count, noun):
    if count == 1:
        return "1 " + noun
    if noun.endswith("process"):
        return "%d %ses" % (count, noun)
    first, _, rest = noun.partition(" ")
    if rest.startswith(("in ", "outside ")):
        return "%d %ss %s" % (count, first, rest)
    return "%d %ss" % (count, noun)


def named(changes, limit=3):
    """`npm package cowsay, container pg-dev and 4 more`."""
    parts = []
    for change in changes:
        if change.dependency or change.kind in undo.PERMANENT:
            continue
        title = Item(change, None).title
        noun = "" if change.kind in ("file", "home", "program", "app") else _NOUNS.get(change.kind, change.kind) + " "
        parts.append("%s%s%s" % ("removed " if change.action == "removed" else "", noun, fit(title, 48)))
    if len(parts) > limit + 1:
        parts = parts[:limit] + ["%d more" % (len(parts) - limit)]
    return joined(parts)


def joined(parts):
    return parts[0] if len(parts) == 1 else "%s and %s" % (", ".join(parts[:-1]), parts[-1]) if parts else ""


# --------------------------------------------------------------------------
# Layout
# --------------------------------------------------------------------------


class Style:
    """ANSI colours, or nothing at all when the output isn't a terminal."""

    def __init__(self, on):
        self.on = on

    def __call__(self, code, text):
        return "\033[%sm%s\033[0m" % (code, text) if self.on and text else text

    def bold(self, text):
        return self("1", text)

    def dim(self, text):
        return self("2", text)


def use_color(stream=None):
    if os.environ.get("NO_COLOR"):
        return False
    return (stream or sys.stdout).isatty() or bool(os.environ.get("FORCE_COLOR"))


def fit(text, width):
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def render(items, title, color=False, width=None, undo_hint="aftermath undo", more=0, all_hint="aftermath report --all", section_of=None):
    """The report as text. `section_of` names the heading an item goes under; by default its group."""
    style = Style(color)
    width = min(width or shutil.get_terminal_size((100, 24)).columns, 120)
    lines = [style.bold("Aftermath") + "  " + title]
    undoable = [i for i in items if i.section == UNDO]
    manual = [i for i in items if i.section == MANUAL]
    permanent = [i for i in items if i.section == PERMANENT]
    if not items:
        lines += ["", "Nothing outside the repo has changed."]
    if undoable:
        id_width = max(len(str(i.change.id)) for i in undoable + manual) + 1
        name_width = min(max(len(i.title) for i in undoable), 34)
        label_width = max(len(i.label) for i in undoable)
        facts = {i: "  ".join(p for p in (i.detail, size_text(i.size)) if p) for i in undoable}
        facts_width = min(max(len(f) for f in facts.values()), 40)
        heading = None
        for item in undoable:
            name = section_of(item) if section_of else item.group
            if name != heading:
                heading = name
                lines += ["", style("1;36", name)]
            left = "  %s  %s  %s" % (style("33", ("#%d" % item.change.id).rjust(id_width)), item.label.ljust(label_width),
                                     style.bold(fit(item.title, name_width).ljust(name_width)))
            room = width - (2 + id_width + 2 + label_width + 2 + name_width) - 2
            words = fit(facts[item], room).ljust(min(facts_width, room))
            source = "  " + item.command if item.command and room - len(words) > 20 else ""
            lines.append((left + "  " + words + style.dim(fit(source, room - len(words)))).rstrip())
    if manual:
        lines += ["", style("1;33", "Needs you")]
        for item in manual:
            lines.append("  %s  %s: %s" % (style("33", "#%d" % item.change.id), item.title, item.plan.reason))
            if item.plan.manual:
                lines.append("      " + style.bold(item.plan.manual))
    if permanent:
        lines += ["", style("1;31", "Can't be undone")]
        for item in permanent:
            note = "  (%s)" % item.change.note if item.change.note else ""
            lines.append("  %s: %s%s" % (item.label, item.title, note))
    if undoable:
        freed = size_text(sum(i.size or 0 for i in undoable))
        lines += ["", "%s can be undone%s: %s" % (plural(len(undoable), "change"), ", freeing about %s" % freed if freed else "", style.bold(undo_hint))]
    if more:
        lines.append(style.dim("%s from other sessions: %s" % (plural(more, "change"), all_hint)))
    return "\n".join(lines)
