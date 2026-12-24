"""Notices what is installed on this machine by looking at folders, not by asking.

Running `brew list` or `npm ls -g` before and after every command would add
seconds. Every manager keeps one folder or file that changes when a package is
added or removed, so each Kind here has:

  roots()      the places it installs into
  stamp(root)  a cheap fingerprint (modification times); same stamp, same content
  items(root)  {name: version}, read only when the stamp moved

Comparing items before and after a command shows what it installed even when the
install happened deep inside a script.
"""

import json
import os
import re
import stat

from . import paths
from .paths import DATA_HOME, HOME, MAC


def _ls(path):
    try:
        return os.listdir(path)
    except OSError:
        return []


def _dirs(path):
    try:
        with os.scandir(path) as entries:
            return [e.name for e in entries if not e.name.startswith(".") and e.is_dir()]
    except OSError:
        return []


def _mtime(path):
    try:
        return str(os.stat(path).st_mtime_ns)
    except OSError:
        return "-"


def _born(path):
    """Creation time. Linux doesn't offer one here, so use the last change to the entry."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return getattr(info, "st_birthtime", info.st_ctime)


def _read(path, limit=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(limit) if limit else handle.read()
    except OSError:
        return ""


def _json(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _home(*names):
    return [os.path.join(HOME, n) for n in names]


def _env_dir(var, default):
    value = os.environ.get(var)
    return value if value and os.path.isabs(value) else os.path.join(HOME, default)


def _unique_dirs(candidates):
    """Existing folders, without two names for the same place."""
    out, seen = [], set()
    for path in dict.fromkeys(candidates):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) not in seen:
            seen.add((info.st_dev, info.st_ino))
            out.append(path)
    return out


class Kind:
    """One way of adding something to the machine."""

    label = ""  # shown in reports
    group = "Packages"
    #: False when a version change happens on its own (editors update extensions).
    upgrades = True

    def __init__(self, name):
        self.name = name

    def roots(self):
        return []

    def stamp(self, root):
        return _mtime(root)

    def items(self, root):
        return {n: "" for n in _dirs(root)}

    def location(self, root, name, version=""):
        """Folder or file holding this item, for its size and creation time."""
        return os.path.join(root, name)

    def programs(self, root, name):
        """Commands it puts into a shared bin folder, which are not changes of their own."""
        return set()

    def is_dependency(self, root, name, version=""):
        """True or False when the manager records it, None when it doesn't."""
        return None

    def born(self, root, name, version=""):
        """When this item appeared, in seconds, or None when unknown."""
        return _born(self.location(root, name, version))


# --------------------------------------------------------------------------
# Homebrew
# --------------------------------------------------------------------------


_prefixes = []


def forget():
    """Look again at what is only looked up once. A hook lives for a moment, so it never has to."""
    del _prefixes[:]


def brew_prefixes():
    if not _prefixes:
        _prefixes.append(_find_brew())
    return _prefixes[0]


def _find_brew():
    found = []
    for prefix in (os.environ.get("HOMEBREW_PREFIX"), "/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew",
                   os.path.join(HOME, ".linuxbrew")):
        if prefix and prefix not in found and (
            os.path.isdir(os.path.join(prefix, "Cellar")) or os.path.exists(os.path.join(prefix, "bin", "brew"))
        ):
            found.append(prefix)
    return found


class Brew(Kind):
    label = "Homebrew"

    def roots(self):
        return brew_prefixes()

    def stamp(self, root):
        return _mtime(root + "/Cellar") + "," + _mtime(root + "/opt")

    def items(self, root):
        out = {}
        for name in _dirs(root + "/Cellar"):
            versions = _dirs(os.path.join(root, "Cellar", name))
            if not versions:
                continue
            try:
                out[name] = os.path.basename(os.readlink(os.path.join(root, "opt", name)))
            except OSError:
                out[name] = max(versions)
        return out

    def location(self, root, name, version=""):
        return os.path.join(root, "Cellar", name)

    def receipt(self, root, name, version):
        return _json(os.path.join(root, "Cellar", name, version, "INSTALL_RECEIPT.json"))

    def is_dependency(self, root, name, version=""):
        receipt = self.receipt(root, name, version)
        if "installed_on_request" in receipt:
            return not receipt["installed_on_request"]
        return None

    def born(self, root, name, version=""):
        when = self.receipt(root, name, version).get("time")
        return float(when) if isinstance(when, (int, float)) else super().born(root, name, version)

    def needed(self, root, leaving):
        """Formulae that something staying installed still depends on."""
        needed = set()
        for name, version in self.items(root).items():
            if name in leaving:
                continue
            for dep in self.receipt(root, name, version).get("runtime_dependencies") or []:
                needed.add(str(dep.get("full_name", "")).rsplit("/", 1)[-1])
        return needed


class Cask(Kind):
    label = "Homebrew cask"

    def roots(self):
        return [p for p in brew_prefixes() if os.path.isdir(p + "/Caskroom")]

    def stamp(self, root):
        room = root + "/Caskroom"
        return ",".join([_mtime(room)] + [_mtime(os.path.join(room, n)) for n in sorted(_dirs(room))])

    def items(self, root):
        room = root + "/Caskroom"
        return {n: ",".join(sorted(_dirs(os.path.join(room, n)))) for n in _dirs(room)}

    def location(self, root, name, version=""):
        return os.path.join(root, "Caskroom", name)

    def size(self, root, name):
        """The app itself is moved to /Applications, and only a link to it stays here."""
        found = [os.path.realpath(p) for p in paths.spread(self.location(root, name) + "/*/*")]
        return sum(folder_size(p)[0] for p in found)


class Tap(Kind):
    label = "Homebrew tap"

    def roots(self):
        return [t for p in brew_prefixes() for t in (p + "/Library/Taps", p + "/Homebrew/Library/Taps") if os.path.isdir(t)]

    def stamp(self, root):
        return ",".join([_mtime(root)] + [_mtime(os.path.join(root, u)) for u in sorted(_dirs(root))])

    def items(self, root):
        out = {}
        for user in _dirs(root):
            for repo in _dirs(os.path.join(root, user)):
                name = "%s/%s" % (user, repo[9:] if repo.startswith("homebrew-") else repo)
                if user != "homebrew":
                    out[name] = ""
        return out

    def location(self, root, name, version=""):
        user, _, repo = name.partition("/")
        return os.path.join(root, user, "homebrew-" + repo)


# --------------------------------------------------------------------------
# JavaScript
# --------------------------------------------------------------------------


def _node_prefixes():
    found = [os.environ.get("NPM_CONFIG_PREFIX") or os.environ.get("npm_config_prefix")]
    match = re.search(r"^\s*prefix\s*=\s*(.+?)\s*$", _read(os.path.join(HOME, ".npmrc")), re.M)
    if match:
        found.append(os.path.expanduser(match.group(1).strip("\"'").replace("${HOME}", HOME)))
    found += brew_prefixes()
    found += ["/usr/local", "/usr"]
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        npm = os.path.join(folder, "npm")
        if folder and os.path.exists(npm):
            real = os.path.realpath(npm)
            if "/lib/node_modules/npm/" in real:
                found.append(real.split("/lib/node_modules/npm/")[0])
    nvm = _env_dir("NVM_DIR", ".nvm")
    fnm = [os.environ.get("FNM_DIR"), DATA_HOME + "/fnm", HOME + "/Library/Application Support/fnm", HOME + "/.fnm"]
    patterns = [nvm + "/versions/node/*", HOME + "/.nodenv/versions/*", HOME + "/.asdf/installs/nodejs/*",
                DATA_HOME + "/mise/installs/node/*", HOME + "/n"]
    patterns += [f + "/node-versions/*/installation" for f in fnm if f]
    for pattern in patterns:
        found += paths.spread(pattern)
    return [p for p in found if p]


class Npm(Kind):
    label = "npm -g"

    def roots(self):
        return _unique_dirs(os.path.join(p, "lib", "node_modules") for p in _node_prefixes())

    def stamp(self, root):
        scopes = sorted(n for n in _ls(root) if n.startswith("@"))
        return ",".join([_mtime(root)] + [_mtime(os.path.join(root, s)) for s in scopes])

    def items(self, root):
        names = []
        for entry in _ls(root):
            if entry.startswith("@"):
                names += ["%s/%s" % (entry, n) for n in _ls(os.path.join(root, entry)) if not n.startswith(".")]
            elif not entry.startswith(".") and entry not in ("npm", "corepack"):
                names.append(entry)
        out = {}
        for name in names:
            if os.path.islink(os.path.join(root, name)):
                out[name] = "linked"
            else:
                version = _json(os.path.join(root, name, "package.json")).get("version")
                if version:
                    out[name] = str(version)
        return out


class ManifestGlobals(Kind):
    """Managers that keep global packages as dependencies of one package.json."""

    def __init__(self, name, label, manifests, field="dependencies"):
        super().__init__(name)
        self.label, self._manifests, self._field = label, manifests, field

    def roots(self):
        return sorted({p for pattern in self._manifests() for p in paths.spread(pattern)})

    def items(self, root):
        found = _json(root).get(self._field)
        return {str(k): str(v).lstrip("^~") for k, v in found.items()} if isinstance(found, dict) else {}

    def location(self, root, name, version=""):
        folder = "vendor" if self.name == "composer" else "node_modules"
        return os.path.join(os.path.dirname(root), folder, name)


def _pnpm_manifests():
    bases = [os.environ.get("PNPM_HOME"), HOME + "/Library/pnpm", DATA_HOME + "/pnpm"]
    return [b + "/global/*/package.json" for b in bases if b]


def _yarn_manifests():
    out = [paths.CONFIG_HOME + "/yarn/global/package.json"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        out.append("/usr/local/share/.config/yarn/global/package.json")
    return out


class Volta(Kind):
    label = "Volta"

    def roots(self):
        return _unique_dirs([_env_dir("VOLTA_HOME", ".volta") + "/tools/user/packages"])

    def items(self, root):
        return {n[:-5]: str(_json(os.path.join(root, n)).get("version") or "") for n in _ls(root) if n.endswith(".json")}

    def location(self, root, name, version=""):
        return os.path.join(root, name + ".json")

    def programs(self, root, name):
        return {name} | set(_json(self.location(root, name)).get("bins") or ())

    def size(self, root, name):
        return folder_size(os.path.join(os.path.dirname(os.path.dirname(root)), "image", "packages", name))[0]


# --------------------------------------------------------------------------
# Python
# --------------------------------------------------------------------------


def _python_prefixes():
    found = list(brew_prefixes())
    found += ["/usr/local", HOME + "/.local"]
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        python = os.path.join(folder, "python3")
        # A virtualenv belongs to a project, so it isn't a machine-wide place.
        if folder and os.path.exists(python) and not os.path.exists(os.path.join(os.path.dirname(folder), "pyvenv.cfg")):
            found.append(os.path.dirname(os.path.dirname(os.path.realpath(python))))
    for pattern in (
        "/Library/Frameworks/Python.framework/Versions/3*",
        _env_dir("PYENV_ROOT", ".pyenv") + "/versions/*",
        HOME + "/miniconda3", HOME + "/anaconda3", HOME + "/miniforge3", HOME + "/mambaforge", "/opt/miniconda3", "/opt/conda",
        HOME + "/.asdf/installs/python/*", DATA_HOME + "/mise/installs/python/*", DATA_HOME + "/uv/python/*",
    ):
        found += paths.spread(pattern)
    return found


class Pip(Kind):
    label = "pip"
    _infra = {"pip", "setuptools", "wheel", "distribute", "pkg-resources"}

    def __init__(self, name):
        super().__init__(name)
        self._entries = {}  # {root: {package: folder name}}, from the last items()

    def roots(self):
        folders = []
        for prefix in dict.fromkeys(_python_prefixes()):
            for lib in ("lib", "lib64"):
                folders += paths.spread(prefix + "/%s/python3*/site-packages" % lib)
                # On Debian, /usr/lib/python3/dist-packages belongs to apt.
                if prefix != "/usr":
                    folders += paths.spread(prefix + "/%s/python3*/dist-packages" % lib)
        folders += paths.spread(HOME + "/Library/Python/3*/lib/python/site-packages")
        return [f for f in _unique_dirs(folders) if not f.startswith(("/usr/lib/", "/usr/lib64/"))]

    def items(self, root):
        from .shell import canonical

        out, self._entries[root] = {}, {}
        for entry in _ls(root):
            if entry.endswith((".dist-info", ".egg-info")):
                name, _, version = entry.rsplit(".", 1)[0].partition("-")
                name = canonical(name)
                if name not in self._infra and not name.startswith("~"):
                    out[name] = version.split("-py")[0]
                    self._entries[root][name] = entry
        return out

    def _info(self, root, name, version):
        from .shell import canonical

        known = self._entries.get(root, {}).get(name)
        if known and os.path.exists(os.path.join(root, known)):
            return os.path.join(root, known)
        for entry in _ls(root):
            if entry.endswith((".dist-info", ".egg-info")) and canonical(entry.partition("-")[0]) == name:
                return os.path.join(root, entry)
        return os.path.join(root, name + ".dist-info")

    def location(self, root, name, version=""):
        return self._info(root, name, version)

    def is_dependency(self, root, name, version=""):
        info = self._info(root, name, version)
        if not os.path.exists(info + "/INSTALLER"):
            return None
        return not os.path.exists(info + "/REQUESTED")

    def files(self, root, name):
        """Paths a package installed, relative to root, from its RECORD."""
        out = []
        for line in _read(self._info(root, name, "") + "/RECORD").splitlines():
            out.append(line.split(",")[0].strip('"'))
        return out

    def programs(self, root, name):
        return {os.path.basename(p) for p in self.files(root, name) if "/bin/" in p}

    def size(self, root, name):
        """Bytes installed, from the sizes pip writes into RECORD."""
        total = 0
        for line in _read(self._info(root, name, "") + "/RECORD").splitlines():
            count = line.rsplit(",", 1)[-1]
            total += int(count) if count.isdigit() else 0
        return total

    def needed(self, root, leaving):
        from .shell import canonical

        needed = set()
        for name in self.items(root):
            if name in leaving:
                continue
            for line in _read(self._info(root, name, "") + "/METADATA", 200000).splitlines():
                if not line:
                    break
                if line.startswith("Requires-Dist:") and "extra ==" not in line:
                    match = re.match(r"\s*([A-Za-z0-9._-]+)", line[14:])
                    if match:
                        needed.add(canonical(match.group(1)))
        return needed


class Pipx(Kind):
    label = "pipx"

    def roots(self):
        bases = [os.environ.get("PIPX_HOME"), DATA_HOME + "/pipx", HOME + "/.local/pipx", HOME + "/Library/Application Support/pipx"]
        return _unique_dirs(b + "/venvs" for b in bases if b)

    def items(self, root):
        out = {}
        for name in _dirs(root):
            package = _json(os.path.join(root, name, "pipx_metadata.json")).get("main_package") or {}
            out[name] = str(package.get("package_version") or "")
        return out


class UvTool(Kind):
    label = "uv tool"

    def roots(self):
        return _unique_dirs([os.environ.get("UV_TOOL_DIR") or DATA_HOME + "/uv/tools"])

    def items(self, root):
        from .shell import canonical

        out = {}
        for name in _dirs(root):
            out[name] = ""
            for info in paths.spread(os.path.join(root, name, "lib/python3*/site-packages/*.dist-info")):
                dist, _, version = os.path.basename(info)[:-10].partition("-")
                if canonical(dist) == canonical(name):
                    out[name] = version
        return out


# --------------------------------------------------------------------------
# Other language tools
# --------------------------------------------------------------------------


class Cargo(Kind):
    label = "cargo"

    def roots(self):
        folders = [os.environ.get("CARGO_INSTALL_ROOT"), _env_dir("CARGO_HOME", ".cargo")]
        return [f for f in _unique_dirs(f for f in folders if f)]

    def stamp(self, root):
        return _mtime(root + "/.crates.toml")

    def items(self, root):
        return dict(re.findall(r'^"([^ "]+) ([^ "]+) \([^)]*\)" = ', _read(root + "/.crates.toml"), re.M))

    def binaries(self, root, name):
        match = re.search(r'^"%s [^"]*" = \[(.*)\]' % re.escape(name), _read(root + "/.crates.toml"), re.M)
        return re.findall(r'"([^"]+)"', match.group(1)) if match else []

    def location(self, root, name, version=""):
        names = self.binaries(root, name)
        return os.path.join(root, "bin", names[0] if names else name)

    def programs(self, root, name):
        return set(self.binaries(root, name))


class FolderKind(Kind):
    """Managers with one entry per installed thing in a folder."""

    def __init__(self, name, label, folders, group="Packages", files=False, skip=(), pattern=None, upgrades=True):
        super().__init__(name)
        self.label, self.group, self.upgrades = label, group, upgrades
        self._folders, self._files, self._skip, self._pattern = folders, files, set(skip), pattern

    def roots(self):
        return _unique_dirs(p for pattern in self._folders() for p in ([pattern] if "*" not in pattern else paths.spread(pattern)))

    def _entries(self, root):
        for entry in _ls(root):
            path = os.path.join(root, entry)
            if entry.startswith(".") or entry in self._skip or os.path.islink(path) and not self._files:
                continue
            if os.path.isdir(path) != self._files:
                if self._pattern:
                    match = re.match(self._pattern, entry)
                    if match:
                        yield entry, match.group(1), (match.group(2) if match.re.groups > 1 else "") or ""
                else:
                    yield entry, entry, ""

    def items(self, root):
        out = {}
        for _, name, version in self._entries(root):
            out[name] = version if name not in out else ",".join(sorted([out[name], version]))
        return out

    def location(self, root, name, version=""):
        if self._pattern:
            for entry, found, _ in self._entries(root):
                if found == name:
                    return os.path.join(root, entry)
        return os.path.join(root, name)

    def programs(self, root, name):
        return {name} if self._files and not self._pattern else set()


class Gem(FolderKind):
    """Ruby gems. Several versions of one gem can sit side by side."""

    def __init__(self, name):
        super().__init__(name, "gem", _gem_specs, files=True, pattern=r"^(.+?)-(\d[^-]*)(?:-.+)?\.gemspec$")

    def needed(self, root, leaving):
        needed = set()
        for entry, name, _ in self._entries(root):
            if name not in leaving:
                needed.update(re.findall(r"add_(?:runtime_)?dependency\(%q<([^>]+)>", _read(os.path.join(root, entry))))
        return needed

    def programs(self, root, name):
        match = re.search(r"\.executables = \[(.*?)\]", _read(self.location(root, name)))
        return set(re.findall(r'"([^"]+)"', match.group(1))) if match else set()

    def size(self, root, name):
        gems = os.path.join(os.path.dirname(root), "gems")
        return sum(folder_size(os.path.join(gems, entry[: -len(".gemspec")]))[0] for entry, found, _ in self._entries(root) if found == name)


def _go_bins():
    gopath = (os.environ.get("GOPATH") or HOME + "/go").split(os.pathsep)[0]
    return [os.environ.get("GOBIN") or gopath + "/bin"]


def _gem_specs():
    ruby = [HOME + "/.gem/ruby/*", DATA_HOME + "/gem/ruby/*", "/var/lib/gems/*", HOME + "/.rvm/gems/*"]
    ruby += [p + "/lib/ruby/gems/*" for p in brew_prefixes() + ["/usr/local"]]
    ruby += [_env_dir("RBENV_ROOT", ".rbenv") + "/versions/*/lib/ruby/gems/*", HOME + "/.asdf/installs/ruby/*/lib/ruby/gems/*",
             DATA_HOME + "/mise/installs/ruby/*/lib/ruby/gems/*"]
    if os.environ.get("GEM_HOME"):
        ruby.append(os.environ["GEM_HOME"])
    return [r + "/specifications" for r in ruby]


# --------------------------------------------------------------------------
# System package managers
# --------------------------------------------------------------------------


class Apt(Kind):
    label = "apt"
    _status = "/var/lib/dpkg/status"
    _sizes = {}

    def roots(self):
        return [self._status] if os.path.isfile(self._status) else []

    def items(self, root):
        out, name, ok = {}, "", False
        try:
            with open(root, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if line.startswith("Package: "):
                        name, ok = line[9:].strip(), False
                    elif line.startswith("Status: "):
                        ok = line.strip().endswith(" installed")
                    elif ok and line.startswith("Version: "):
                        out[name] = line[9:].strip()
        except OSError:
            pass
        return out

    def location(self, root, name, version=""):
        for suffix in ("", ":amd64", ":arm64", ":armhf", ":i386", ":riscv64"):
            path = "/var/lib/dpkg/info/%s%s.list" % (name, suffix)
            if os.path.exists(path):
                return path
        return "/var/lib/dpkg/info/%s.list" % name

    def size(self, root, name):
        """Bytes installed, as the package says. Its files are spread over the whole system."""
        if not self._sizes:
            package = ""
            for line in _read(root).splitlines():
                if line.startswith("Package: "):
                    package = line[9:].strip()
                elif line.startswith("Installed-Size: "):
                    self._sizes[package] = int(line[16:]) * 1024
        return self._sizes.get(name, 0)

    def is_dependency(self, root, name, version=""):
        text = _read("/var/lib/apt/extended_states")
        return bool(re.search(r"^Package: %s\n(?:.+\n)*?Auto-Installed: 1" % re.escape(name), text, re.M))


class Pacman(Kind):
    label = "pacman"

    def roots(self):
        return _unique_dirs(["/var/lib/pacman/local"])

    def items(self, root):
        return {n.rsplit("-", 2)[0]: "-".join(n.rsplit("-", 2)[1:]) for n in _dirs(root) if n.count("-") >= 2}

    def location(self, root, name, version=""):
        return os.path.join(root, "%s-%s" % (name, version))

    def size(self, root, name):
        found = re.search(r"%SIZE%\n(\d+)", _read(self.location(root, name, self.items(root).get(name, "")) + "/desc"))
        return int(found.group(1)) if found else 0

    def is_dependency(self, root, name, version=""):
        return "%REASON%\n1" in _read(self.location(root, name, version) + "/desc")


class Rpm(Kind):
    label = "dnf"
    _sizes = {}

    def roots(self):
        for path in ("/usr/lib/sysimage/rpm/rpmdb.sqlite", "/var/lib/rpm/rpmdb.sqlite"):
            if os.path.isfile(path):
                return [path]
        return []

    def stamp(self, root):
        return _mtime(root) + "," + _mtime(root + "-wal")

    def _ask(self, what):
        import subprocess

        try:
            result = subprocess.run(["rpm", "-qa", "--qf", "%{NAME} " + what + "\n"], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=8)
        except (OSError, subprocess.SubprocessError):
            return {}
        rows = (line.split(" ", 1) for line in result.stdout.decode("utf-8", "replace").splitlines() if " " in line)
        return {name: value for name, value in rows if name != "gpg-pubkey"}

    def items(self, root):
        return self._ask("%{VERSION}-%{RELEASE}")

    def size(self, root, name):
        if not self._sizes:
            self._sizes.update(self._ask("%{SIZE}"))
        return int(self._sizes.get(name, 0))

    def born(self, root, name, version=""):
        return None


class Ollama(Kind):
    label = "Ollama model"
    group = "Downloads"

    def roots(self):
        base = os.environ.get("OLLAMA_MODELS") or HOME + "/.ollama/models"
        return _unique_dirs([base + "/manifests"])

    def _models(self, root):
        for path in paths.spread(root + "/*/*/*/*"):
            registry, namespace, model, tag = path[len(root) + 1:].split("/")
            yield path, ("%s:%s" if namespace == "library" else namespace + "/%s:%s") % (model, tag)

    def stamp(self, root):
        return ",".join([_mtime(root)] + [_mtime(p) for p in sorted(paths.spread(root + "/*/*") + paths.spread(root + "/*/*/*"))])

    def items(self, root):
        return {name: "" for _, name in self._models(root)}

    def location(self, root, name, version=""):
        return next((p for p, n in self._models(root) if n == name), root)

    def size(self, root, name):
        manifest = _json(self.location(root, name))
        layers = (manifest.get("layers") or []) + [manifest.get("config") or {}]
        return sum(int(layer.get("size") or 0) for layer in layers)


# --------------------------------------------------------------------------
# Loose programs and folders
# --------------------------------------------------------------------------

_MANAGED = re.compile(r"/(Cellar|Caskroom|node_modules|site-packages|pipx/venvs|uv/tools|\.volta|\.cargo|\.rustup|mise|\.asdf|Homebrew|homebrew/Library)/")


class Programs(Kind):
    """Executables dropped straight into a bin folder, by curl or an installer."""

    label = "program"
    group = "Files"

    def roots(self):
        return _unique_dirs(_home(".local/bin", "bin") + ["/usr/local/bin", "/opt/homebrew/bin"])

    def items(self, root):
        out = {}
        for name in _ls(root):
            path = os.path.join(root, name)
            try:
                link = os.readlink(path)
            except OSError:
                link = ""
            if name.startswith(".") or (link and _MANAGED.search(os.path.normpath(os.path.join(root, link)) + "/")):
                continue
            out[name] = "-> " + link if link else ""
        return out


_HOME_NOISE = re.compile(
    r"^(\.cache|\.npm|\.local|\.config|\.ssh|\.claude.*|\.DS_Store|\.CFUserTextEncoding|\.Trash|\.lesshst|\.viminfo|"
    r"\.wget-hsts|\.python_history|\.node_repl_history|\.zcompdump.*|\.zsh_sessions|\.zsh_history|\.bash_history|"
    r"\.bash_sessions|.*_history|\.sudo_as_admin_successful|\.motd_shown|\.xsession.*|\.Xauthority|\.ICEauthority|"
    r"\.bun|\.yarn|\.pnpm.*|\.node-gyp|\.keras|\.ipython|\.jupyter|\.matplotlib|\.pki|\.gnupg|\.dbus|\.gvfs|\.landscape|"
    r"\.lock|.*\.lock|.*\.tmp.*|.*\.swp|.*~|\.#.*|\.docker|\.kube|\.gradle|\.m2|\.cargo|\.rustup|go|\.eslintcache|"
    r"\.v8flags.*|\.babel\.json|\.yarnrc|\.anthropic|\.codex|\.gemini|\.fontconfig|\.java|\.swiftpm|\.cocoapods|\.expo|\.aftermath)$"
)


class HomeFolder(Kind):
    """New files and folders at the top of the home folder, left by installers."""

    label = "home folder"
    group = "Files"

    def roots(self):
        return [HOME]

    def items(self, root):
        from .files import WATCHED

        watched = {w.split("/")[0] for w in WATCHED if "/" not in w}
        out = {}
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if entry.name in watched or _HOME_NOISE.match(entry.name):
                        continue
                    out[entry.name] = "folder" if entry.is_dir(follow_symlinks=False) else "file"
        except OSError:
            pass
        return out


class Applications(Kind):
    label = "app"
    group = "Files"

    def roots(self):
        return _unique_dirs(["/Applications", HOME + "/Applications"]) if MAC else []

    def items(self, root):
        return {n: "" for n in _ls(root) if n.endswith(".app")}


class ClaudePlugins(Kind):
    label = "Claude Code plugin"
    group = "Claude Code"

    def roots(self):
        path = paths.CLAUDE_DIR + "/plugins/installed_plugins.json"
        return [path] if os.path.exists(path) else []

    def items(self, root):
        plugins = _json(root).get("plugins")
        out = {}
        for name, entry in (plugins or {}).items() if isinstance(plugins, dict) else []:
            first = entry[0] if isinstance(entry, list) and entry else entry
            out[name] = str(first.get("version") or "") if isinstance(first, dict) else ""
        return out

    def location(self, root, name, version=""):
        return root


class McpServers(Kind):
    """MCP servers added for the user. The file is rewritten constantly and can
    be large, so it is read only for commands that could have touched it."""

    label = "MCP server"
    group = "Claude Code"
    trigger = re.compile(r"\bmcp\b|\.claude\.json")

    def roots(self):
        path = os.path.join(HOME, ".claude.json")
        return [path] if os.path.exists(path) else []

    def items(self, root):
        servers = _json(root).get("mcpServers")
        return {str(n): "" for n in servers} if isinstance(servers, dict) else {}

    def location(self, root, name, version=""):
        return root


class Crontab(Kind):
    """Each line of the user's crontab is one item."""

    label = "cron job"
    group = "Runs automatically"

    def roots(self):
        for path in ("/var/spool/cron/crontabs", "/var/at/tabs", "/var/spool/cron"):
            if os.path.isdir(path):
                return [path]
        return []

    def items(self, root):
        out = {}
        for line in read_crontab().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out[line] = ""
        return out

    def location(self, root, name, version=""):
        return root


def read_crontab():
    import subprocess

    try:
        result = subprocess.run(["crontab", "-l"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3)
        return result.stdout.decode("utf-8", "replace") if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _editor_folders():
    return _home(".vscode/extensions", ".cursor/extensions", ".vscode-insiders/extensions", ".windsurf/extensions",
                 ".vscode-oss/extensions", ".vscode-server/extensions")


def _browser_folders():
    caches = [paths._xdg("XDG_CACHE_HOME", ".cache"), HOME + "/Library/Caches"]
    out = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""]
    for cache in caches:
        out += [cache + "/ms-playwright", cache + "/puppeteer/*", cache + "/Cypress"]
    return [o for o in out if os.path.isabs(o)]


ALL = [
    Brew("brew"),
    Cask("cask"),
    Tap("tap"),
    Npm("npm"),
    ManifestGlobals("pnpm", "pnpm -g", _pnpm_manifests),
    ManifestGlobals("yarn", "yarn global", _yarn_manifests),
    ManifestGlobals("bun", "bun -g", lambda: [_env_dir("BUN_INSTALL", ".bun") + "/install/global/package.json"]),
    Volta("volta"),
    Pip("pip"),
    Pipx("pipx"),
    UvTool("uv"),
    Cargo("cargo"),
    FolderKind("go", "go install", _go_bins, files=True),
    Gem("gem"),
    FolderKind("deno", "deno", lambda: [_env_dir("DENO_INSTALL", ".deno") + "/bin"], files=True, skip=("deno",)),
    ManifestGlobals("composer", "composer global", lambda: [HOME + "/.composer/composer.json", paths.CONFIG_HOME + "/composer/composer.json"], "require"),
    FolderKind("dotnet", "dotnet tool", lambda: _home(".dotnet/tools/.store")),
    Apt("apt"),
    Pacman("pacman"),
    Rpm("rpm"),
    FolderKind("snap", "snap", lambda: ["/snap"], skip=("bin", "snapd", "bare")),
    FolderKind("flatpak", "flatpak", lambda: ["/var/lib/flatpak/app", DATA_HOME + "/flatpak/app"]),
    FolderKind("node", "Node.js version", lambda: [_env_dir("NVM_DIR", ".nvm") + "/versions/node"], group="Runtimes"),
    FolderKind("pyenv", "pyenv Python", lambda: [_env_dir("PYENV_ROOT", ".pyenv") + "/versions"], group="Runtimes"),
    FolderKind("uv-python", "uv Python", lambda: [DATA_HOME + "/uv/python"], group="Runtimes"),
    FolderKind("rustup", "Rust toolchain", lambda: [_env_dir("RUSTUP_HOME", ".rustup") + "/toolchains"], group="Runtimes"),
    FolderKind("extension", "editor extension", _editor_folders, pattern=r"^(.+?)-(\d+\.\d+\.\d+.*)$", upgrades=False),
    Ollama("ollama"),
    FolderKind("browser", "test browser", _browser_folders, group="Downloads"),
    FolderKind("hf", "Hugging Face model", lambda: [paths._xdg("XDG_CACHE_HOME", ".cache") + "/huggingface/hub"], group="Downloads",
               pattern=r"^(?:models|datasets)--(.+)$"),
    ClaudePlugins("claude-plugin"),
    McpServers("mcp"),
    Crontab("cron"),
    Programs("program"),
    Applications("app"),
    HomeFolder("home"),
]
BY_NAME = {k.name: k for k in ALL}


def folder_size(path, deadline=None):
    """Bytes on disk under path. Returns (bytes, complete)."""
    import time

    try:
        info = os.lstat(path)
    except OSError:
        return 0, True
    if not os.path.isdir(path) or os.path.islink(path):
        return info.st_blocks * 512, True
    total, stack, seen = 0, [path], set()
    while stack:
        if deadline and time.monotonic() > deadline:
            return total, False
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if info.st_nlink > 1:
                        if info.st_ino in seen:
                            continue
                        seen.add(info.st_ino)
                    total += info.st_blocks * 512
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    return total, True
