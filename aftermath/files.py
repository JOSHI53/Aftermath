"""Copies of files outside the repo, and putting them back.

A file's recorded state ("meta") is a small dict: type, mode, size, mtime, the
content hash ("sha") and, when a copy was kept, the same hash under "blob".
"""

import os
import stat
import time

from . import paths
from .paths import CLAUDE_DIR, CONFIG_HOME, HOME, MAC

# Settings files that tools and people edit most. Relative to the home folder.
WATCHED = (
    ".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zsh_aliases", ".bashrc", ".bash_profile", ".bash_login", ".profile",
    ".bash_aliases", ".aliases", ".exports", ".inputrc", ".hushlogin", ".gitconfig", ".gitignore_global", ".gitignore",
    ".npmrc", ".yarnrc", ".yarnrc.yml", ".nvmrc", ".node-version", ".python-version", ".ruby-version", ".tool-versions",
    ".gemrc", ".condarc", ".curlrc", ".wgetrc", ".netrc", ".pypirc", ".vimrc", ".tmux.conf", ".editorconfig", ".prettierrc",
    ".ssh/config", ".ssh/authorized_keys", ".aws/config", ".aws/credentials", ".docker/config.json", ".docker/daemon.json",
    ".kube/config", ".cargo/config.toml", ".cargo/env", ".pip/pip.conf", ".gnupg/gpg-agent.conf", ".cursor/mcp.json",
    ".codex/config.toml", ".gemini/settings.json", ".gradle/gradle.properties", ".m2/settings.xml",
)
_WATCHED_CONFIG = (
    "git/config", "git/ignore", "fish/config.fish", "nvim/init.lua", "nvim/init.vim", "starship.toml", "pip/pip.conf",
    "uv/uv.toml", "mise/config.toml", "zed/settings.json", "ghostty/config", "alacritty/alacritty.toml", "kitty/kitty.conf",
    "wezterm/wezterm.lua", "Code/User/settings.json", "Cursor/User/settings.json", "containers/registries.conf",
)
_WATCHED_MAC = ("Code/User/settings.json", "Cursor/User/settings.json", "Claude/claude_desktop_config.json")
_WATCHED_CLAUDE = ("settings.json", "settings.local.json", "CLAUDE.md", "keybindings.json")
_WATCHED_COPILOT = ("mcp-config.json", "copilot-instructions.md")
_WATCHED_ETC = ("hosts", "paths", "profile", "zshrc", "bashrc", "bash.bashrc", "environment", "shells", "sudoers")


def _present(folder, wanted):
    """Of all these files, the ones worth a look. One listing answers for most of them that they aren't there."""
    there = set(paths.names(folder))
    return ["%s/%s" % (folder, w) for w in wanted if w.split("/", 1)[0] in there]


def watch_paths():
    out = _present(HOME, WATCHED) + _present(CONFIG_HOME, _WATCHED_CONFIG) + _present(CLAUDE_DIR, _WATCHED_CLAUDE)
    out += _present(paths.COPILOT_DIR, _WATCHED_COPILOT)
    out += _present("/etc", _WATCHED_ETC)
    patterns = [CONFIG_HOME + "/systemd/user/*.*", CONFIG_HOME + "/autostart/*.desktop", CONFIG_HOME + "/fish/conf.d/*.fish",
                CLAUDE_DIR + "/agents/*.md", CLAUDE_DIR + "/commands/*.md", CLAUDE_DIR + "/skills/*/SKILL.md", "/etc/cron.d/*"]
    if MAC:
        out += _present(HOME + "/Library/Application Support", _WATCHED_MAC)
        patterns += [HOME + "/Library/LaunchAgents/*.plist", "/Library/LaunchAgents/*.plist", "/Library/LaunchDaemons/*.plist"]
    else:
        patterns += ["/etc/systemd/system/*.service", "/etc/systemd/system/*.timer"]
    for pattern in patterns:
        out += paths.spread(pattern)
    return out


def quick_stamp(path):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return "%d:%d" % (info.st_mtime_ns, info.st_size) if stat.S_ISREG(info.st_mode) else None


# --------------------------------------------------------------------------
# Recording
# --------------------------------------------------------------------------


def _blob_path(sha):
    return os.path.join(paths.BLOB_DIR, sha[:2], sha)


def _keep(data, sha):
    target = _blob_path(sha)
    if os.path.exists(target):
        return True
    paths.make_private(paths.BLOB_DIR)
    os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    temporary = "%s.%d" % (target, os.getpid())
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, target)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        return False
    return True


def load(meta):
    """The kept content for a recorded state, or None."""
    if not meta or not meta.get("blob"):
        return None
    try:
        with open(_blob_path(meta["blob"]), "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    return data if digest(data) == meta["blob"] else None


def digest(data):
    import hashlib

    return hashlib.sha256(data).hexdigest()


def describe(path, keep=True, limit=None):
    """Record a path as it is right now. None when nothing is there."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    meta = {}
    if stat.S_ISLNK(info.st_mode):
        meta["target"] = os.readlink(path)
        try:
            info = os.stat(path)
        except OSError:
            meta["type"] = "link"
            return meta
    if stat.S_ISDIR(info.st_mode):
        meta["type"] = "dir"
        return meta
    if not stat.S_ISREG(info.st_mode):
        meta["type"] = "other"
        return meta
    meta.update(type="file", mode=stat.S_IMODE(info.st_mode), size=info.st_size, mtime=info.st_mtime_ns)
    limit = paths.config()["max_backup_mb"] * 1048576 if limit is None else limit
    if info.st_size > limit:
        return meta
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return meta
    meta["sha"] = digest(data)
    if keep and paths.config()["backup"] and _keep(data, meta["sha"]):
        meta["blob"] = meta["sha"]
    return meta


def same(a, b):
    """Is this the same file content, mode and link target?"""
    if a is None or b is None:
        return a is b
    if a.get("type") != b.get("type") or a.get("target") != b.get("target"):
        return False
    if a.get("type") != "file":
        return True
    if a.get("mode") != b.get("mode"):
        return False
    if a.get("sha") and b.get("sha"):
        return a["sha"] == b["sha"]
    return (a.get("size"), a.get("mtime")) == (b.get("size"), b.get("mtime"))


def same_tree(a, b):
    """Do two folders hold the same names and sizes?"""

    def listing(top):
        out = {}
        for folder, names, entries in os.walk(top):
            for name in names + entries:
                path = os.path.join(folder, name)
                info = os.lstat(path)
                out[os.path.relpath(path, top)] = (stat.S_IFMT(info.st_mode), info.st_size if stat.S_ISREG(info.st_mode) else 0)
        return out

    try:
        return listing(a) == listing(b)
    except OSError:
        return False


def topmost_missing(path):
    """For `mkdir -p a/b/c`, the first folder that doesn't exist yet."""
    while True:
        parent = os.path.dirname(path)
        if parent == path or os.path.lexists(parent):
            return path
        path = parent


_MAX_PATHS = 200
_SMALL = 2 * 1048576


def capture(targets, project, call_label):
    """Record paths a command is about to touch.

    Returns {path: {"meta": ..., "tree": ...}} for paths outside the project.
    """
    out = {}
    for path, reason in targets:
        for real in _expand_glob(path):
            if len(out) >= _MAX_PATHS:
                return out
            if real in out or not paths.outside(real, project):
                continue
            if not os.path.lexists(real):
                real = topmost_missing(real)
                if real not in out and paths.outside(real, project):
                    out[real] = {"meta": None}
                continue
            entry = {"meta": describe(real, limit=None if reason == "delete" else max(_SMALL, 0))}
            if reason == "delete" and entry["meta"]["type"] == "dir" and "target" not in entry["meta"]:
                tree = _link_tree(real, os.path.join(paths.TRASH_DIR, "%s-%d" % (call_label, len(out))))
                if tree:
                    entry["tree"] = tree
            out[real] = entry
    return out


def _expand_glob(path):
    if not any(c in path for c in "*?["):
        return [path]
    if os.path.lexists(path):
        return [path]
    import glob

    return sorted(glob.glob(path))[:_MAX_PATHS]


def _link_tree(source, destination, max_files=20000, seconds=1.5):
    """Keep a folder that is about to be deleted, using hard links.

    Links cost no disk space and take milliseconds. They only work within one
    disk, so small folders elsewhere are copied and large ones are skipped.
    """
    import shutil

    if not paths.config()["backup"]:
        return None
    deadline, count, copied = time.monotonic() + seconds, 0, 0
    paths.make_private(paths.TRASH_DIR)
    try:
        os.makedirs(destination, mode=0o700)
        for folder, names, entries in os.walk(source):
            target = os.path.join(destination, os.path.relpath(folder, source))
            os.makedirs(target, exist_ok=True)
            shutil.copystat(folder, target)
            for name in list(names):
                if os.path.islink(os.path.join(folder, name)):
                    names.remove(name)
                    entries.append(name)
            for name in entries:
                count += 1
                if count > max_files or time.monotonic() > deadline:
                    raise OSError("too large")
                origin, link = os.path.join(folder, name), os.path.join(target, name)
                info = os.lstat(origin)
                if stat.S_ISLNK(info.st_mode):
                    os.symlink(os.readlink(origin), link)
                elif stat.S_ISREG(info.st_mode):
                    try:
                        os.link(origin, link)
                    except OSError:
                        copied += info.st_size
                        if copied > 100 * 1048576:
                            raise OSError("too large")
                        shutil.copy2(origin, link)
        return destination
    except OSError:
        shutil.rmtree(destination, ignore_errors=True)
        return None


def discard_tree(entry):
    import shutil

    tree = entry.get("tree")
    if tree and paths.within(tree, paths.TRASH_DIR):
        shutil.rmtree(tree, ignore_errors=True)


# --------------------------------------------------------------------------
# Putting things back
# --------------------------------------------------------------------------


class Conflict(Exception):
    """The file changed again since, in a way that can't be separated safely."""


def _write(path, data, mode):
    real = os.path.realpath(path)
    os.makedirs(os.path.dirname(real), exist_ok=True)
    temporary = "%s.aftermath-%d" % (real, os.getpid())
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.chmod(temporary, mode)
        try:
            info = os.stat(real)
            os.chown(temporary, info.st_uid, info.st_gid)
        except (OSError, AttributeError):
            pass
        os.replace(temporary, real)
    except OSError:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def to_trash(path, label):
    """Move something aside instead of deleting it. Returns where it went."""
    import shutil

    folder = os.path.join(paths.TRASH_DIR, str(label))
    paths.make_private(paths.TRASH_DIR)
    paths.make_private(folder)
    target, number = os.path.join(folder, os.path.basename(path)), 1
    while os.path.lexists(target):
        number += 1
        target = os.path.join(folder, "%s-%d" % (os.path.basename(path), number))
    shutil.move(path, target)
    return target


def _copy_aside(path, label):
    """Keep what is about to be overwritten, so an undo can itself be reversed."""
    import shutil

    folder = os.path.join(paths.TRASH_DIR, str(label))
    if os.path.isfile(path):
        paths.make_private(paths.TRASH_DIR)
        paths.make_private(folder)
        target = os.path.join(folder, os.path.basename(path))
        shutil.copyfile(path, target)
        os.chmod(target, 0o600)


def merge3(base, ours, theirs):
    """Apply both sets of edits to base. None when they touch the same lines."""
    import difflib

    def edits(other):
        matcher = difflib.SequenceMatcher(None, base, other, autojunk=False)
        return [(a1, a2, other[b1:b2]) for tag, a1, a2, b1, b2 in matcher.get_opcodes() if tag != "equal"]

    left, right = edits(ours), edits(theirs)
    for start1, end1, lines1 in left:
        for start2, end2, lines2 in right:
            if (start1, end1, lines1) == (start2, end2, lines2):
                continue
            if max(start1, start2) < min(end1, end2):
                return None
            if start1 == end1 and start2 < start1 < end2 or start2 == end2 and start1 < start2 < end1:
                return None
            if start1 == end1 == start2 == end2:
                return None
    out, position = [], 0
    combined = sorted({(s, e, tuple(l)) for s, e, l in left + right}, key=lambda x: (x[0], x[1]))
    for start, end, lines in combined:
        out += base[position:start]
        out += lines
        position = max(position, end)
    return out + base[position:]


def undone_content(before, after, current):
    """Content with only the recorded edit taken out, keeping later edits."""
    if current == after:
        return before
    try:
        texts = [d.decode("utf-8").splitlines(keepends=True) for d in (after, current, before)]
    except UnicodeDecodeError:
        return None
    # A missing final newline shouldn't make an unrelated last line conflict.
    for lines in texts:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
    merged = merge3(*texts)
    if merged == texts[1]:
        return current
    return None if merged is None else "".join(merged).encode("utf-8")


def already_out(path, before, after):
    """Has the recorded edit been taken out by hand, in a file that has other edits since?"""
    old, new = load(before or {}), load(after or {})
    if old is None or new is None:
        return False
    try:
        with open(path, "rb") as handle:
            now = handle.read()
    except OSError:
        return False
    return now != new and undone_content(old, new, now) == now


def plan_restore(path, before, after, foreseen=None):
    """Work out how to undo a file change. Returns (kind of step, detail).

    `foreseen` is the (description, content) the file will have by then, when
    another step changes it first. Raises Conflict when it can't be done without
    risking someone's work.
    """
    current, now = foreseen or (describe(path, keep=False), None)
    if before is None:
        if current is None:
            return "gone", None
        if current["type"] == "file" and after and not same(current, after):
            raise Conflict("it was edited after it was created")
        return "trash", None
    if before.get("type") == "dir":
        if current is not None:
            raise Conflict("something is already there")
        return "tree", None
    if before.get("type") == "link" or (before.get("target") and (current is None or current.get("target") != before["target"])):
        if current is not None and after is None:
            raise Conflict("something is already there")
        return "link", before.get("target")
    if same(current, before):
        return "gone", None
    data = load(before)
    if data is None:
        raise Conflict("no copy of the earlier version was kept")
    if current is None:
        if after is not None:
            raise Conflict("it was deleted afterwards")
        return "write", data
    if after is None:
        raise Conflict("a new file is already there")
    if same(current, after):
        return "write", data
    if current.get("sha") and current["sha"] == after.get("sha"):
        return "write", data
    base = load(after)
    if now is None:
        try:
            with open(path, "rb") as handle:
                now = handle.read()
        except OSError:
            raise Conflict("it can't be read")
    merged = undone_content(data, base, now) if base is not None else None
    if merged is None:
        raise Conflict("it was edited again in the same place")
    return ("gone", None) if merged == now else ("merge", merged)


def restore(path, before, step, detail, label, tree=None):
    """Carry out a step from plan_restore. Returns a sentence saying what happened."""
    import shutil

    if step == "trash":
        where = to_trash(path, label)
        return "moved to %s" % paths.tilde(where)
    if step in ("write", "merge"):
        _copy_aside(path, label)
        _write(path, detail, before.get("mode", 0o644))
        return "restored; nothing else in it had changed" if step == "write" else "took that edit out and kept yours"
    if step == "link":
        if os.path.lexists(path):
            to_trash(path, label)
        os.symlink(detail, path)
        return "restored the link"
    if step == "tree":
        if not tree or not os.path.isdir(tree):
            raise Conflict("no copy was kept")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.move(tree, path)
        return "restored the folder"
    return "nothing to do"


def diff_counts(before, after):
    """(lines added, lines removed) between two recorded states, or None."""
    import difflib

    old, new = load(before) if before else b"", load(after) if after else b""
    if old is None or new is None:
        return None
    try:
        a, b = old.decode("utf-8").splitlines(), new.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    if len(a) + len(b) > 20000:
        return None
    added = removed = 0
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            removed += a2 - a1
            added += b2 - b1
    return added, removed


def diff_text(path, before, after, limit=60):
    """A unified diff with credentials masked, or None when it shouldn't be shown."""
    import difflib

    from .shell import redact

    if paths.is_sensitive(path):
        return None
    old, new = load(before) if before else b"", load(after) if after else b""
    if old is None or new is None:
        return None
    try:
        a, b = old.decode("utf-8").splitlines(), new.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None
    lines = list(difflib.unified_diff(a, b, "before", "after", lineterm="", n=1))[2:]
    if len(lines) > limit:
        lines = lines[:limit] + ["... %d more lines" % (len(lines) - limit)]
    return redact("\n".join(lines))


def sweep(keep):
    """Delete copies nothing refers to, and old trash."""
    import shutil

    cutoff = time.time() - paths.config()["retention_days"] * 86400
    recent = time.time() - 3600
    for folder in paths.spread(paths.BLOB_DIR + "/*"):
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            try:
                if name.split(".")[0] not in keep and os.stat(path).st_mtime < recent:
                    os.unlink(path)
            except OSError:
                pass
    for entry in paths.spread(paths.TRASH_DIR + "/*"):
        try:
            if os.lstat(entry).st_ctime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass
