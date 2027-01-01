"""Where things live, and what counts as outside the project."""

import json
import os
import sys

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

HOME = os.path.expanduser("~")


def _xdg(var, default):
    value = os.environ.get(var)
    return value if value and os.path.isabs(value) else os.path.join(HOME, default)


CONFIG_HOME = _xdg("XDG_CONFIG_HOME", ".config")
DATA_HOME = _xdg("XDG_DATA_HOME", ".local/share")
CLAUDE_DIR = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
COPILOT_DIR = os.environ.get("COPILOT_HOME") or os.path.join(HOME, ".copilot")

STATE_DIR = os.environ.get("AFTERMATH_HOME") or os.path.join(_xdg("XDG_STATE_HOME", ".local/state"), "aftermath")
DB_PATH = os.path.join(STATE_DIR, "ledger.db")
BLOB_DIR = os.path.join(STATE_DIR, "blobs")
TRASH_DIR = os.path.join(STATE_DIR, "trash")
ERROR_LOG = os.path.join(STATE_DIR, "errors.log")
CONFIG_PATH = os.environ.get("AFTERMATH_CONFIG") or os.path.join(CONFIG_HOME, "aftermath", "config.json")

#: Homebrew on Linux. A Mac doesn't look there: on macOS a look inside /home wakes
#: the automounter, which took 60 ms on every try.
LINUXBREW = () if MAC else ("/home/linuxbrew/.linuxbrew", HOME + "/.linuxbrew")

DEFAULTS = {
    "notify": True,  # one line after a turn that changed something outside the repo
    "backup": True,  # keep copies of files so edits can be undone
    "max_backup_mb": 20,  # skip copies of single files larger than this
    "retention_days": 30,  # delete history and copies after this long
    "ignore": [],  # glob patterns of paths or "kind:name" to leave out
}

_config = None


def config():
    global _config
    if _config is None:
        _config = dict(DEFAULTS)
        try:
            with open(CONFIG_PATH) as handle:
                user = json.load(handle)
            _config.update({k: v for k, v in user.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
        except (OSError, ValueError, AttributeError):
            pass
    return _config


def ignored(kind, key):
    """True when the user's config says to leave this out."""
    patterns = [os.path.expanduser(p) for p in config()["ignore"] if isinstance(p, str)]
    if not patterns:
        return False
    from fnmatch import fnmatch

    return any(fnmatch(key, p) or fnmatch("%s:%s" % (kind, key), p) for p in patterns)


def like(name, pattern):
    """Does a name match a pattern whose only wildcard is `*`?"""
    pieces = pattern.split("*")
    if len(pieces) == 1:
        return name == pattern
    if not name.startswith(pieces[0]) or not name.endswith(pieces[-1]):
        return False
    position = len(pieces[0])
    for piece in pieces[1:-1]:
        position = name.find(piece, position)
        if position < 0:
            return False
        position += len(piece)
    return position + len(pieces[-1]) <= len(name)


def spread(pattern):
    """Existing paths that match a pattern whose only wildcard is `*`.

    glob.glob gives the same answer, but builds a regular expression for every
    pattern. For the fifty or so looked up here that took longer than all the
    rest of a hook.
    """
    first = pattern.find("*")
    if first < 0:
        return [pattern] if os.path.lexists(pattern) else []
    base = pattern.rfind("/", 0, first)
    found = [pattern[:base]]
    for part in pattern[base + 1:].split("/"):
        if "*" in part:
            found = ["%s/%s" % (f, n) for f in found for n in names(f or "/") if like(n, part) and (part[0] == "." or n[0] != ".")]
        else:
            found = [f for f in ("%s/%s" % (f, part) for f in found) if os.path.lexists(f)]
    return found


def on_path():
    """The folders on PATH. WSL adds the Windows ones, which are slow to look at and hold nothing for this side."""
    folders = [f for f in dict.fromkeys((os.environ.get("PATH") or "").split(os.pathsep)) if f]
    if "microsoft" in os.uname().release.lower():
        folders = [f for f in folders if not f.startswith("/mnt/")]
    return folders


def names(folder):
    """What is in a folder. Empty when it can't be read."""
    try:
        return os.listdir(folder)
    except OSError:
        return []


def make_private(path):
    """Create a directory only the user can read."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def tilde(path):
    """Shorten the home directory to ~ for display."""
    if path == HOME:
        return "~"
    if path.startswith(HOME.rstrip("/") + "/") and HOME != "/":
        return "~" + path[len(HOME.rstrip("/")):]
    return path


def within(path, parent):
    parent = parent.rstrip("/") or "/"
    return path == parent or path.startswith(parent if parent == "/" else parent + "/")


def git_root(path):
    """Closest ancestor that is a git worktree, or None."""
    current = path if os.path.isdir(path) else os.path.dirname(path)
    while current and current != "/":
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    return None


def project_root(cwd, project_dir=None):
    """The folder the user is working in. None when that is the home folder itself.

    Starting Claude in ~ is common, and treating all of ~ as "the project" would
    hide every change this tool exists to show.
    """
    start = project_dir or cwd
    if not start:
        return None
    start = os.path.normpath(start)
    root = git_root(start) or start
    if within(HOME, root):
        return start if start != root and not within(HOME, start) else None
    return root


_TEMP = tuple(
    {
        os.path.normpath(p)
        for p in (
            "/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders",
            "/dev", "/proc", "/sys", "/run", os.environ.get("TMPDIR") or "/tmp",
        )
    }
)

# Folders that programs fill on their own. Listing them would bury real changes.
_NOISE = (
    ".cache", "Library/Caches", "Library/Logs", ".npm/_cacache", ".npm/_logs", ".npm/_npx", ".local/state",
    ".cargo/registry", ".cargo/git", ".gradle/caches", ".m2/repository", ".bun/install/cache", ".local/share/uv",
    ".local/share/pipx", ".local/pipx", ".nvm/.cache", ".yarn/cache", ".config/configstore", ".docker/buildx",
    ".local/share/Trash", ".Trash", ".rustup", ".pyenv", ".rbenv", ".nvm/versions", "go/pkg", ".codex/sessions",
    ".vscode/extensions", ".cursor/extensions", ".ollama/models", "Library/pnpm", ".local/share/pnpm",
)

# Inside ~/.claude and ~/.copilot only these are settings a person would care about.
_CLAUDE_KEPT = ("settings.json", "settings.local.json", "CLAUDE.md", "keybindings.json", "skills", "agents", "commands",
                "hooks", "output-styles", "rules")
_COPILOT_KEPT = ("settings.json", "mcp-config.json", "lsp-config.json", "copilot-instructions.md", "instructions", "skills", "agents", "hooks")


def is_temp(path):
    # A home folder can itself sit under /tmp (containers, tests); it isn't temporary.
    return any(within(path, t) and not (within(HOME, t) and within(path, HOME)) for t in _TEMP)


def is_noise(path):
    if is_temp(path) or within(path, STATE_DIR) or within(path, os.path.dirname(CONFIG_PATH)):
        return True
    for folder, kept in ((CLAUDE_DIR, _CLAUDE_KEPT), (COPILOT_DIR, _COPILOT_KEPT)):
        if within(path, folder):
            return path[len(folder.rstrip("/")) + 1:].split("/", 1)[0] not in kept
    if path.startswith(os.path.join(HOME, ".claude.json")):
        return True
    return any(within(path, os.path.join(HOME, n)) for n in _NOISE)


def outside(path, project):
    """True when a file is neither in the project, nor in any git repo, nor noise.

    Files in another git repo are left out because git already records them.
    """
    if project and within(path, project):
        return False
    if is_noise(path):
        return False
    root = git_root(path)
    return root is None or within(HOME, root)


# Files that commonly hold credentials. Their content is never shown, and is
# copied only when a command is about to change that exact file.
_SENSITIVE_NAMES = (
    ".netrc", ".npmrc", ".pypirc", ".git-credentials", "credentials", "credentials.json", ".env", ".env.*", "*.pem",
    "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa*", "id_ed25519*", "id_ecdsa*", "hosts.yml", ".pgpass", ".my.cnf",
    "secrets.*", ".dockercfg", "auth.json", "token", "*.token", ".boto",
)
_SENSITIVE_PATHS = (".docker/config.json", ".kube/config", ".cargo/credentials.toml", ".gem/credentials")


def is_sensitive(path):
    name = os.path.basename(path)
    if name.endswith(".pub") or name in (".env.example", ".env.sample", ".env.template"):
        return False
    if any(like(name, p) for p in _SENSITIVE_NAMES):
        return True
    return any(path == os.path.join(HOME, p) for p in _SENSITIVE_PATHS)
