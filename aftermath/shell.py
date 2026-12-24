"""Reads shell commands well enough to answer three questions.

1. Which packages does this command name?          -> packages()
2. Which paths could it write to?                  -> write_targets()
3. Does it send something that can't be recalled?  -> external_effects()

This is deliberately not a full shell parser. Detection of *what changed* comes
from comparing snapshots (see collect.py). Parsing only explains a change that
was already observed, or picks files worth backing up, so a miss here costs
detail and never correctness.
"""

import os
import re

# Words that may come before the real command.
_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "(", "time"}
_WRAPPERS = {"command", "exec", "nohup", "builtin", "caffeinate", "stdbuf", "setsid", "noglob"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}

_OPERATORS = ("&&", "||", ";;", "|&", ";", "|", "&", "\n", "(", ")")
_REDIRECTS = ("&>>", "<<<", "<<-", "<<", ">>", "&>", ">|", ">&", "<&", "<>", ">", "<")


class Segment:
    """One simple command: its words, its redirections, and what follows it."""

    __slots__ = ("argv", "redirects", "sudo", "op", "assigns")

    def __init__(self, argv, redirects, op=""):
        self.argv = argv
        self.redirects = redirects  # [(operator, target)]
        self.sudo = False
        self.op = op  # the operator that ended this segment
        self.assigns = {}

    @property
    def name(self):
        return os.path.basename(self.argv[0]) if self.argv else ""

    def __repr__(self):
        return "Segment(%r, %r)" % (self.argv, self.redirects)


def _heredoc_end(text, pos, delimiter, strip_tabs):
    """Index just past the heredoc body whose first line starts at pos."""
    n = len(text)
    while pos < n:
        end = text.find("\n", pos)
        end = n if end < 0 else end
        line = text[pos:end]
        if (line.lstrip("\t") if strip_tabs else line) == delimiter:
            return end
        pos = end + 1
    return n


def _matching_paren(text, pos):
    """Index of the ')' closing the '(' just before pos, honouring quotes."""
    depth, n, quote = 1, len(text), ""
    while pos < n:
        c = text[pos]
        if quote:
            if c == "\\" and quote == '"':
                pos += 1
            elif c == quote:
                quote = ""
        elif c == "\\":
            pos += 1
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if not depth:
                return pos
        pos += 1
    return n


_PLAIN = re.compile(r"[^\s\\'\"$`#<>&|;()]+")
_PLAIN_QUOTED = re.compile(r'[^"\\$]+')
_parsed = ("", [])  # the last command parsed; each hook asks several questions about one


def parse(text):
    """Split a command line into Segments. Never raises on odd input."""
    global _parsed
    if _parsed[0] != text:
        _parsed = (text, _parse(text, 0))
    return list(_parsed[1])


def _parse(text, depth):
    segments = []
    if not text or depth > 4:
        return segments
    text = text[:200000]
    argv, redirects = [], []
    word, in_word = [], False
    pending = None  # redirect operator waiting for its target
    heredocs = []
    nested = []  # text of $(...) and `...`
    i, n = 0, len(text)

    def end_word():
        nonlocal word, in_word, pending
        if in_word:
            value = "".join(word)
            if pending is None:
                argv.append(value)
            elif pending in ("<<", "<<-"):
                heredocs.append((value, pending == "<<-"))
                pending = None
            else:
                redirects.append((pending, value))
                pending = None
        word, in_word = [], False

    def end_segment(op):
        nonlocal argv, redirects, pending
        end_word()
        pending = None
        if argv or redirects:
            segments.append(Segment(argv, redirects, op))
        elif segments and op != "\n":
            segments[-1].op = op
        argv, redirects = [], []

    while i < n:
        plain = _PLAIN.match(text, i)
        if plain:
            word.append(plain.group())
            in_word = True
            i = plain.end()
            continue
        c = text[i]
        if c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            word.append(text[i + 1 : i + 2])
            in_word = True
            i += 2
            continue
        if c == "'":
            end = text.find("'", i + 1)
            end = n if end < 0 else end
            word.append(text[i + 1 : end])
            in_word = True
            i = end + 1
            continue
        if c == '"':
            in_word = True
            i += 1
            while i < n and text[i] != '"':
                plain = _PLAIN_QUOTED.match(text, i)
                if plain:
                    word.append(plain.group())
                    i = plain.end()
                    continue
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`\n':
                    if text[i + 1] != "\n":
                        word.append(text[i + 1])
                    i += 2
                    continue
                if text.startswith("$(", i) and not text.startswith("$((", i):
                    end = _matching_paren(text, i + 2)
                    nested.append(text[i + 2 : end])
                    word.append(text[i : end + 1])
                    i = end + 1
                    continue
                word.append(text[i])
                i += 1
            i += 1
            continue
        if text.startswith("$(", i) and not text.startswith("$((", i):
            end = _matching_paren(text, i + 2)
            nested.append(text[i + 2 : end])
            word.append(text[i : end + 1])
            in_word = True
            i = end + 1
            continue
        if c == "`":
            end = text.find("`", i + 1)
            end = n if end < 0 else end
            nested.append(text[i + 1 : end])
            word.append(text[i : end + 1])
            in_word = True
            i = end + 1
            continue
        if c == "#" and not in_word:
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        redirect = next((r for r in _REDIRECTS if text.startswith(r, i)), None)
        if redirect:
            # "2>file": the digit is a file descriptor, not an argument.
            if in_word and "".join(word).isdigit():
                word, in_word = [], False
            end_word()
            pending = redirect
            i += len(redirect)
            continue
        operator = next((o for o in _OPERATORS if text.startswith(o, i)), None)
        if operator:
            end_segment(operator)
            i += len(operator)
            if operator == "\n" and heredocs:
                for delimiter, strip_tabs in heredocs:
                    i = min(_heredoc_end(text, i, delimiter, strip_tabs) + 1, n)
                heredocs = []
            continue
        word.append(c)
        in_word = True
        i += 1
    end_segment("")

    result = []
    for segment in segments:
        result.extend(_unwrap(segment, depth))
    for inner in nested:
        result.extend(_parse(inner, depth + 1))
    return result


_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$", re.S)


def _unwrap(segment, depth):
    """Strip prefixes such as `sudo`, `FOO=1` and `bash -c` off a segment."""
    argv = list(segment.argv)
    while argv:
        head = os.path.basename(argv[0])
        match = _ASSIGN.match(argv[0])
        if match:
            segment.assigns[match.group(1)] = match.group(2)
            argv.pop(0)
        elif argv[0] in _KEYWORDS or head in _WRAPPERS:
            argv.pop(0)
            while argv and argv[0].startswith("-") and head in _WRAPPERS:
                argv.pop(0)
        elif head in ("sudo", "doas"):
            segment.sudo = True
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                flag = argv.pop(0)
                if flag in ("-u", "-g", "-h", "-p", "-C", "-U") and argv:
                    argv.pop(0)
        elif head == "env":
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                flag = argv.pop(0)
                if flag in ("-u", "-C", "-S") and argv:
                    argv.pop(0)
        elif head in ("timeout", "gtimeout"):
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                flag = argv.pop(0)
                if flag in ("-k", "-s") and argv:
                    argv.pop(0)
            if argv:
                argv.pop(0)
        elif head in ("nice", "ionice"):
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                flag = argv.pop(0)
                if flag in ("-n", "-c", "-p") and argv:
                    argv.pop(0)
        elif head == "xargs":
            argv.pop(0)
            while argv and argv[0].startswith("-"):
                flag = argv.pop(0)
                if flag in ("-n", "-P", "-I", "-L", "-d", "-s", "-E") and argv:
                    argv.pop(0)
        else:
            break
    segment.argv = argv
    if argv and os.path.basename(argv[0]) in _SHELLS:
        for index, arg in enumerate(argv[1:], 1):
            if re.match(r"^-[a-z]*c$", arg) and index + 1 < len(argv):
                inner = _parse(argv[index + 1], depth + 1)
                for item in inner:
                    item.sudo = item.sudo or segment.sudo
                if segment.redirects:
                    inner.append(Segment([], segment.redirects))
                return inner
            if not arg.startswith("-"):
                break
    return [segment]


# --------------------------------------------------------------------------
# 1. Packages named by a command
# --------------------------------------------------------------------------


class Mention:
    """A package-manager action spelled out in a command."""

    __slots__ = ("kind", "name", "action")

    def __init__(self, kind, name, action="add"):
        self.kind, self.name, self.action = kind, name, action

    def __repr__(self):
        return "Mention(%s, %s, %s)" % (self.kind, self.name, self.action)

    def __eq__(self, other):
        return (self.kind, self.name, self.action) == (other.kind, other.name, other.action)

    def __hash__(self):
        return hash((self.kind, self.name, self.action))


def _split(argv, valued=()):
    """Separate flags from positional words, dropping the values of `valued` flags."""
    flags, words = [], []
    skip = False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg == "--":
            continue
        if arg.startswith("-") and len(arg) > 1:
            flags.append(arg)
            if arg in valued:
                skip = True
        else:
            words.append(arg)
    return flags, words


def npm_name(spec):
    """`@scope/pkg@1.2` -> `@scope/pkg`; None for paths, URLs and tarballs."""
    if re.match(r"^(\.|/|~|git\+|https?:|file:|github:)", spec) or spec.endswith(".tgz"):
        return None
    if spec.startswith("@"):
        scope, _, rest = spec.partition("/")
        return "%s/%s" % (scope, rest.split("@")[0]) if rest else None
    return spec.split("@")[0] or None


def pip_name(spec):
    """`Flask[async]>=2` -> `flask`; None for paths and URLs."""
    if re.match(r"^(\.|/|~|git\+|https?:|file:)", spec) or spec.endswith((".whl", ".tar.gz", ".zip")):
        return None
    match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    return canonical(match.group(1)) if match else None


def canonical(name):
    """PEP 503 normalised project name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def go_binary(spec):
    """`example.com/x/cmd/tool/v2@latest` -> `tool`."""
    parts = [p for p in spec.split("@")[0].split("/") if p not in ("", ".", "...")]
    if parts and re.match(r"^v\d+$", parts[-1]):
        parts.pop()
    return parts[-1] if parts else None


_ADD = {"install", "i", "add", "in", "ins", "inst", "isntall", "reinstall", "upgrade", "update", "up"}
_REMOVE = {"uninstall", "remove", "rm", "un", "unlink", "r", "purge", "autoremove"}


def _verb(word):
    if word in _ADD:
        return "add"
    if word in _REMOVE:
        return "remove"
    return None


def packages(command):
    """Every package-manager action a command spells out, machine-wide ones only."""
    segments = parse(command) if isinstance(command, str) else command
    found = []
    for segment in segments:
        try:
            found.extend(_segment_packages(segment))
        except (IndexError, ValueError):
            continue
    unique = []
    for mention in found:
        if mention.name and mention not in unique:
            unique.append(mention)
    return unique


def _segment_packages(segment):
    argv = segment.argv
    if not argv:
        return []
    tool, rest = segment.name, argv[1:]
    out = []

    def every(kind, names, action):
        out.extend(Mention(kind, n, action) for n in names if n)

    if tool == "brew" and rest:
        flags, words = _split(rest, ("--appdir", "--language"))
        if words[:1] == ["tap"] and len(words) > 1:
            every("tap", [words[1].lower()], "add")
        elif words[:1] == ["services"] and len(words) > 2 and words[1] in ("start", "run", "restart"):
            every("service", words[2:], "add")
        elif words and _verb(words[0]):
            names = [w.rsplit("/", 1)[-1] for w in words[1:]]
            kinds = ("cask",) if "--cask" in flags else ("brew", "cask")
            for kind in kinds:
                every(kind, names, _verb(words[0]))
    elif tool in ("npm", "pnpm", "bun", "cnpm"):
        flags, words = _split(rest, ("--prefix", "--registry", "--tag", "-C", "--dir"))
        is_global = bool({"-g", "--global", "--location=global"} & set(flags))
        if is_global and words and _verb(words[0]):
            kind = "npm" if tool == "cnpm" else tool
            every(kind, [npm_name(w) for w in words[1:]], _verb(words[0]))
        elif is_global and words[:1] == ["link"]:
            every("npm", [npm_name(w) for w in words[1:]], "add")
    elif tool == "yarn" and rest[:1] == ["global"]:
        _, words = _split(rest[1:])
        if words and _verb(words[0]):
            every("yarn", [npm_name(w) for w in words[1:]], _verb(words[0]))
    elif tool in ("pip", "pip3") or re.match(r"^pip3?\.\d+$", tool):
        out.extend(_pip(rest))
    elif re.match(r"^python(\d(\.\d+)?)?$", tool) and rest[:2] == ["-m", "pip"]:
        out.extend(_pip(rest[2:]))
    elif tool == "pipx":
        _, words = _split(rest, ("--python", "--suffix", "--index-url", "--pip-args"))
        if words and _verb(words[0]):
            every("pipx", [pip_name(w) for w in words[1:]], _verb(words[0]))
    elif tool == "uv":
        flags, words = _split(rest, ("--python", "-p", "--with", "--index-url", "--index", "--from"))
        if words[:1] == ["tool"] and len(words) > 1 and _verb(words[1]):
            every("uv", [pip_name(w) for w in words[2:]], _verb(words[1]))
        elif words[:1] == ["pip"] and "--system" in flags and len(words) > 1 and _verb(words[1]):
            every("pip", [pip_name(w) for w in words[2:]], _verb(words[1]))
        elif words[:2] == ["python", "install"]:
            every("uv-python", words[2:], "add")
    elif tool == "cargo":
        valued = ("--version", "--vers", "--git", "--branch", "--tag", "--rev", "--path", "--root", "--features", "-F", "--profile", "--index", "--registry", "-j")
        _, words = _split([w for w in rest if not w.startswith("+")], valued)
        if words and words[0] in ("install", "binstall", "uninstall"):
            every("cargo", [w.split("@")[0] for w in words[1:]], "remove" if words[0] == "uninstall" else "add")
    elif tool == "go" and rest[:1] == ["install"]:
        _, words = _split(rest[1:], ("-ldflags", "-tags", "-gcflags", "-o"))
        every("go", [go_binary(w) for w in words if "/" in w], "add")
    elif tool in ("gem", "gem3"):
        _, words = _split(rest, ("-v", "--version", "-i", "--install-dir", "-n", "--bindir"))
        if words and _verb(words[0]):
            every("gem", words[1:], _verb(words[0]))
    elif tool == "deno" and rest[:1] == ["install"]:
        flags, words = _split(rest[1:], ("-n", "--name", "--root", "--config"))
        if {"-g", "--global"} & set(flags):
            every("deno", [w.rstrip("/").rsplit("/", 1)[-1].split("@")[0] for w in words[:1]], "add")
    elif tool == "composer" and rest[:1] == ["global"]:
        _, words = _split(rest[1:])
        if words[:1] in (["require"], ["remove"]):
            every("composer", [w.split(":")[0] for w in words[1:]], "add" if words[0] == "require" else "remove")
    elif tool == "dotnet" and rest[:1] == ["tool"]:
        flags, words = _split(rest[1:], ("--version", "--add-source"))
        if {"-g", "--global"} & set(flags) and words and _verb(words[0]):
            every("dotnet", [w.lower() for w in words[1:]], _verb(words[0]))
    elif tool in ("apt", "apt-get", "aptitude"):
        _, words = _split(rest, ("-o", "-t", "--target-release", "-c"))
        if words and _verb(words[0]):
            every("apt", [w.split("=")[0].split("/")[0].split(":")[0] for w in words[1:]], _verb(words[0]))
    elif tool in ("dnf", "yum", "microdnf"):
        _, words = _split(rest)
        if words and _verb(words[0]):
            every("rpm", words[1:], _verb(words[0]))
    elif tool in ("pacman", "yay", "paru"):
        flags, words = _split(rest)
        if any(re.match(r"^-S[a-z]*$", f) for f in flags):
            every("pacman", words, "add")
        elif any(re.match(r"^-R[a-z]*$", f) for f in flags):
            every("pacman", words, "remove")
    elif tool in ("snap", "flatpak"):
        _, words = _split(rest)
        if words and _verb(words[0]):
            every(tool, words[1:], _verb(words[0]))
    elif tool in ("docker", "podman", "nerdctl"):
        out.extend(_docker(rest))
    elif tool == "docker-compose":
        out.extend(_docker(["compose"] + rest))
    elif tool in ("code", "cursor", "code-insiders", "codium", "windsurf"):
        for index, arg in enumerate(rest):
            if arg in ("--install-extension", "--uninstall-extension") and index + 1 < len(rest):
                every("extension", [rest[index + 1].split("@")[0].lower()], "add" if arg.startswith("--install") else "remove")
    elif tool == "ollama" and rest[:1] and rest[0] in ("pull", "run", "rm", "create"):
        _, words = _split(rest[1:], ("-f", "--file"))
        names = [w if ":" in w else w + ":latest" for w in words[:1]]
        every("ollama", names, "remove" if rest[0] == "rm" else "add")
    elif tool == "rustup" and rest[:2] == ["toolchain", "install"]:
        _, words = _split(rest[2:], ("--profile", "-c", "--component", "-t", "--target"))
        every("rustup", words, "add")
    elif tool == "pyenv" and rest[:1] == ["install"]:
        _, words = _split(rest[1:])
        every("pyenv", words, "add")
    elif tool == "nvm" and rest[:1] == ["install"]:
        _, words = _split(rest[1:])
        every("node", words, "add")
    elif tool == "claude" and rest[:2] == ["mcp", "add"]:
        _, words = _split(rest[2:], ("-s", "--scope", "-t", "--transport", "-e", "--env", "-H", "--header"))
        every("mcp", words[:1], "add")
    elif tool == "claude" and rest[:1] == ["plugin"] and rest[1:2] and _verb(rest[1]):
        _, words = _split(rest[2:], ("-s", "--scope", "--marketplace"))
        every("claude-plugin", words, _verb(rest[1]))
    return out


def _pip(rest):
    valued = ("-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-t", "--target", "-i", "--index-url",
              "--extra-index-url", "-f", "--find-links", "--prefix", "--root", "--platform", "--python-version")
    _, words = _split(rest, valued)
    if words and _verb(words[0]):
        return [Mention("pip", pip_name(w), _verb(words[0])) for w in words[1:]]
    return []


_DOCKER_RUN_VALUED = (
    "-e", "--env", "--env-file", "-p", "--publish", "-v", "--volume", "--mount", "--name", "--network", "--net", "-w",
    "--workdir", "-u", "--user", "--entrypoint", "-h", "--hostname", "-l", "--label", "--restart", "-m", "--memory",
    "--cpus", "--add-host", "--platform", "--cap-add", "--cap-drop", "--device", "--expose", "--gpus", "--link",
    "--log-driver", "--log-opt", "--pull", "--security-opt", "--shm-size", "--ulimit", "--tmpfs", "--dns", "--ip",
    "--health-cmd", "--health-interval", "--health-timeout", "--health-retries", "--network-alias", "--pid", "--ipc",
    "--stop-signal", "--stop-timeout", "--cidfile", "--group-add", "--volumes-from", "--runtime", "--userns",
)


def _docker(rest):
    out = []
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in ("-H", "--host", "-c", "--context", "--config", "-l", "--log-level") else rest[1:]
    if rest[:1] == ["container"]:
        rest = rest[1:]
    if not rest:
        return out
    verb = rest[0]
    if verb in ("run", "create"):
        name = None
        for index, arg in enumerate(rest):
            if arg == "--name" and index + 1 < len(rest):
                name = rest[index + 1]
            elif arg.startswith("--name="):
                name = arg[7:]
        _, words = _split(rest[1:], _DOCKER_RUN_VALUED)
        out.append(Mention("container", name or "*", "add"))
        if words:
            out.append(Mention("image", image_ref(words[0]), "add"))
    elif verb == "pull":
        _, words = _split(rest[1:], ("--platform",))
        out.extend(Mention("image", image_ref(w), "add") for w in words[:1])
    elif verb == "build" or rest[:2] == ["buildx", "build"]:
        tags = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a in ("-t", "--tag")]
        out.extend(Mention("image", image_ref(t), "add") for t in tags or ["*"])
    elif verb == "compose" and "up" in rest:
        out.extend(Mention(k, "*", "add") for k in ("container", "image", "network", "volume"))
    elif verb in ("volume", "network") and len(rest) > 2 and rest[1] in ("create", "rm"):
        _, words = _split(rest[2:], ("-d", "--driver", "-o", "--opt", "--subnet", "--gateway", "--label"))
        out.extend(Mention(verb, w, "add" if rest[1] == "create" else "remove") for w in words)
    elif verb == "rm":
        _, words = _split(rest[1:])
        out.extend(Mention("container", w, "remove") for w in words)
    elif verb == "rmi" or rest[:2] == ["image", "rm"]:
        _, words = _split(rest[1:] if verb == "rmi" else rest[2:])
        out.extend(Mention("image", image_ref(w), "remove") for w in words)
    return out


def image_ref(name):
    """`postgres` -> `postgres:latest`, with Docker Hub prefixes dropped."""
    for prefix in ("docker.io/library/", "docker.io/", "index.docker.io/library/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    if "@" in name or ":" in name.rsplit("/", 1)[-1]:
        return name
    return name + ":latest"


# A remote script piped into a shell: `curl https://x | sh`, `sh -c "$(curl x)"`.
_FETCH = {"curl", "wget"}


def installer_url(command):
    """URL of a script this command downloads and runs, if any."""
    segments = parse(command)
    fetches = [s for s in segments if s.name in _FETCH]
    if not fetches:
        return None
    runs_shell = any(s.name in _SHELLS for s in segments)
    substituted = re.search(r"(?:\b(?:%s)\b[^\n]*|\beval\b[^\n]*|<\()\$?\(?\s*(?:curl|wget)\b" % "|".join(_SHELLS), command)
    if not (runs_shell or substituted):
        return None
    for segment in fetches:
        for arg in segment.argv[1:]:
            if re.match(r"^https?://", arg):
                return arg
    return None


# --------------------------------------------------------------------------
# 2. Paths a command could write to
# --------------------------------------------------------------------------

# Commands that only read. A path named solely by these needs no backup.
READ_ONLY = {
    "ls", "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ag", "find", "fd", "stat", "file",
    "wc", "diff", "cmp", "echo", "printf", "pwd", "cd", "pushd", "popd", "which", "whereis", "type", "du", "df", "ps",
    "lsof", "tree", "jq", "yq", "sort", "uniq", "cut", "tr", "awk", "column", "date", "whoami", "id", "uname", "env",
    "printenv", "true", "false", "test", "[", "[[", "sleep", "basename", "dirname", "realpath", "readlink", "md5",
    "md5sum", "shasum", "sha256sum", "cksum", "hexdump", "xxd", "strings", "nl", "tac", "rev", "comm", "bat", "eza",
    "exa", "man", "history", "hostname", "sw_vers", "arch", "nproc", "free", "uptime", "top", "seq", "yes", "wait",
    "jobs", "export", "set", "unset", "alias", "done", "fi", "esac", "}", ")", "for", "case", "function", "return",
    "break", "continue", "read", "exit", ":", "tput", "clear", "pgrep", "netstat", "ss", "dig", "host", "nslookup",
    "ping", "zcat", "zgrep", "od", "expr", "let", "declare", "local", "source", ".", "ulimit", "umask", "delta",
}
_GIT_READ = {"status", "log", "diff", "show", "branch", "rev-parse", "blame", "remote", "ls-files", "describe", "grep",
             "shortlog", "reflog", "cat-file", "ls-tree", "ls-remote", "rev-list", "merge-base", "show-ref", "for-each-ref"}

# Tools that can both look and change things: the groups their subcommands come in, and those that only look.
_SUBCOMMANDS = {
    "docker": ("compose container image volume network system builder buildx context stack service",
               "ps logs images inspect stats top port version info events history diff search ls list config df -v"),
    "brew": ("services", "list ls info abv search deps uses leaves outdated desc home log cat config doctor shellenv --prefix --cellar --caskroom "
                         "--cache --repository -v"),
    "npm": ("config", "ls list ll view info show outdated why explain root prefix bin whoami ping search help get -v"),
    "pnpm": ("config", "ls list ll why outdated root bin view info get -v"),
    "yarn": ("config global", "why outdated info get -v"),
    "pip": ("config cache", "list show freeze check index debug help get -V"),
    "uv": ("tool pip python cache", "list show freeze tree check dir find help -V"),
    "pipx": ("", "list environment"),
    "cargo": ("", "tree search metadata info -V"),
    "rustup": ("toolchain component target", "show list which -V"),
    "go": ("", "version list doc vet"),
    "gem": ("", "list info search which environment -v"),
    "node": ("", "-v"), "python": ("", "-V"), "ruby": ("", "-v"),
    "apt": ("", "list show search policy"), "apt-cache": ("", "show search policy depends rdepends"),
    "dpkg": ("", "-l -L -s -S --list --listfiles --status --search --print-architecture"),
    "snap": ("", "list info find"), "flatpak": ("", "list info search"),
    "gh": ("pr issue run repo release auth workflow gist label cache secret variable", "view list status diff checks watch search"),
    "kubectl": ("config", "get describe logs top explain version api-resources cluster-info events view get-contexts current-context"),
    "systemctl": ("", "status show cat list-units list-unit-files list-timers is-active is-enabled is-failed"),
    "launchctl": ("", "list print"), "crontab": ("", "-l"), "journalctl": ("", "-u -f -n -b -e -x"),
    "ollama": ("", "list ls ps show"), "claude": ("mcp plugin", "list get -v"),
    "supabase": ("", "status"), "minikube": ("", "status ip logs version"),
}
_DOCKERS = {"docker", "podman", "nerdctl", "docker-compose", "podman-compose"}
_ALIASES = dict(dict.fromkeys(_DOCKERS, "docker"), pip3="pip", python3="python", gem3="gem", **{"apt-get": "apt"})
_VALUED = {
    "docker": ("-H", "--host", "-c", "--context", "--config", "-l", "--log-level", "-f", "--file", "-p", "--project-name", "--profile", "--env-file",
               "--project-directory", "--progress"),
    "kubectl": ("-n", "--namespace", "--context", "--kubeconfig"), "npm": ("--prefix", "-C"), "pnpm": ("-C", "--dir"),
}
# Words that only take something away, and what Docker does with things that are already there.
_TAKES_AWAY = {"uninstall", "remove", "rm", "un", "unlink", "r", "purge", "autoremove", "erase", "cleanup", "prune", "down", "rmi", "untap", "delete"}
_DOCKER_KEEPS = {"exec", "cp", "attach", "login", "logout", "push", "wait", "start", "restart", "stop", "kill", "pause", "unpause", "rename", "tag",
                 "save", "export"}


def verb(segment):
    """What a command asks of its tool: `docker compose -f x.yml up -d` -> `up`, `uv tool install x` -> `install`."""
    tool = _ALIASES.get(segment.name, segment.name)
    groups = _SUBCOMMANDS.get(tool, ("tool global",))[0].split()
    _, words = _split(segment.argv[1:], _VALUED.get(tool, ()))
    while len(words) > 1 and words[0] in groups:
        words = words[1:]
    return words[0] if words else ""


def leaves_docker_alone(segment):
    """`docker exec` and `docker logs` make no container, image, volume or network."""
    return segment.name in _DOCKERS and (verb(segment) in _DOCKER_KEEPS or only_reads(segment))


def only_takes_away(segment):
    """`brew uninstall x` can't have added anything."""
    return verb(segment) in _TAKES_AWAY or any(a.startswith(("--uninstall", "--remove")) or a.startswith("-R") and segment.name in ("pacman", "yay", "paru")
                                               for a in segment.argv[1:])


def is_read_only(command):
    """True when every part of the command is known to change nothing."""
    segments = parse(command)
    return bool(segments) and all(only_reads(s) for s in segments)


def only_reads(segment):
    """True when this one part of a command is known to change nothing."""
    if writes_a_file(segment):
        return False
    if not segment.argv:
        return True
    name, args = segment.name, segment.argv[1:]
    if name == "git":
        _, words = _split(args, ("-C", "-c", "--git-dir", "--work-tree"))
        return bool(words) and words[0] in _GIT_READ and not (words[0] in ("branch", "remote") and len(words) > 1)
    if name in ("find", "fd"):
        return not {"-delete", "-exec", "-execdir", "-ok", "-fprint", "-x", "-X", "--exec", "--exec-batch"} & set(args)
    if name == "awk":
        return not any(">" in a or "system(" in a for a in args)
    if name == "yq":
        return not any(a.startswith("-i") or a == "--inplace" for a in args)
    if name == "sort":
        return not any(a.startswith(("-o", "--output")) for a in args)
    if len(args) == 1 and args[0] in ("--version", "--help") and "/" not in segment.argv[0]:
        return True
    known = _SUBCOMMANDS.get(_ALIASES.get(name, name))
    if known and args:
        looks = known[1].split()
        return args[0] in looks or verb(segment) in looks
    return name in READ_ONLY and name not in ("source", ".")


# Commands that say all they do: none starts a container, or edits a settings file it doesn't name.
_SAYS_ALL = {
    "git", "gh", "curl", "wget", "cp", "mv", "rm", "rmdir", "mkdir", "touch", "chmod", "chown", "ln", "sed", "perl", "patch", "tee",
    "tar", "zip", "unzip", "gzip", "gunzip", "rsync", "scp", "ssh", "kill", "pkill", "killall", "tsc", "eslint", "prettier", "ruff", "black",
    "mypy", "sqlite3", "psql", "ffmpeg", "convert",
}
_FETCHES = {"install", "i", "ci", "add", "update", "upgrade", "up", "remove", "uninstall", "rm", "ls", "list", "view", "info", "outdated", "audit",
            "sync", "lock", "venv", "build", "check", "clippy", "fmt", "vet", "mod", "get", "fetch", "pip", "freeze", "show", "search"}
_MANAGERS = {"npm", "pnpm", "yarn", "bun", "pip", "pip3", "uv", "cargo", "go", "brew", "apt", "apt-get", "gem", "poetry", "bundle", "composer"}


def _says_all(segment):
    return bool(only_reads(segment) or segment.name in _SAYS_ALL or _segment_packages(segment)
                or segment.name in _MANAGERS and (len(segment.argv) < 2 or segment.argv[1] in _FETCHES)
                or leaves_docker_alone(segment))


def explains_itself(command, files=False):
    """True when a new container or an edited dotfile can't be this command's doing.

    `npm install` and `git commit` can't have. `npm test` or `./setup.sh` might.
    With `files`, the question is about any new file or folder, and unpacking an
    archive is a reason too.
    """
    segments = parse(command)
    return bool(segments) and all(_says_all(s) and not (files and _unpacks(s)) for s in segments)


def _unpacks(segment):
    """Does it write files under names it doesn't mention?"""
    return segment.name in ("tar", "unzip", "cp", "mv", "rsync", "scp", "curl", "wget") or segment.name in ("git", "gh") and "clone" in segment.argv


_INSTALLS = re.compile(r"(?<![\w-])(?:(?:re)?install|setup|bootstrap|provision|upgrade|update|make|just|task|init|npx|uvx|dlx|doctor|bundle|sync|deps|"
                       r"sh|bash|zsh|ansible-playbook|chezmoi|devbox|mise|asdf)(?![\w-])|\.sh\b|^yarn$|^(?:npm|pnpm|yarn|bun) (?:i|ci|add|up)\b")


def may_install(command):
    """True when a package that a command doesn't name could well be its doing.

    `./setup.sh`, `make deps` and `npm install` (it runs install scripts) may bring
    more. `npm test` doesn't, and `brew install jq` says what it brings.
    """
    return any(_INSTALLS.search(" ".join([s.name] + s.argv[1:])) for s in parse(command)
               if not (only_reads(s) or s.name in _SAYS_ALL or _segment_packages(s)))


def writes_a_file(segment):
    """Does it redirect its output into a file?"""
    return any(op not in ("<", "<<", "<<<", "<<-", "<&") and not harmless_target(target, op) for op, target in segment.redirects)


def harmless_target(target, op=">"):
    return target in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "-") or (op in (">&", "<&") and target.isdigit())


def expand(word, cwd, env=None):
    """Resolve ~, $HOME and relative paths. None when the word can't be a known path."""
    env = os.environ if env is None else env
    home = env.get("HOME") or os.path.expanduser("~")
    if word == "~" or word.startswith("~/"):
        word = home + word[1:]
    if "$" in word:
        def sub(match):
            name = match.group(1) or match.group(2)
            return env[name] if name in ("HOME", "USER", "PWD", "TMPDIR") and name in env else match.group(0)
        word = re.sub(r"\$(?:\{(\w+)\}|(\w+))", sub, word)
        if "$" in word:
            return None
    if "`" in word or "\n" in word or "\0" in word or not word:
        return None
    if not os.path.isabs(word):
        if not cwd:
            return None
        word = os.path.join(cwd, word)
    return os.path.normpath(word)


_PATHLIKE = re.compile(r"^(~|/|\.{1,2}(/|$)|\$\{?HOME\}?)")


def write_targets(command, cwd, env=None):
    """Absolute paths the command names in a position where it could change them.

    Returns (path, reason) pairs, where reason is "delete" for the operands of
    rm and mv's sources, and "write" for everything else. Globs are left in place.
    """
    out, seen = [], set()
    here = cwd

    def add(word, reason):
        path = expand(word, here, env)
        if path and (path, reason) not in seen and len(path) < 4096:
            seen.add((path, reason))
            out.append((path, reason))

    for segment in parse(command):
        for op, target in segment.redirects:
            if op in (">", ">>", "&>", "&>>", ">|", "<>") and not harmless_target(target, op):
                add(target, "write")
        argv = segment.argv
        if not argv:
            continue
        name, args = segment.name, argv[1:]
        if name in ("cd", "pushd"):
            words = [a for a in args if not a.startswith("-")]
            here = expand(words[0], here, env) if words else expand("~", here, env)
            continue
        if name in READ_ONLY and name not in ("find", "yq", "sort", "source", "."):
            continue
        _, words = _split(args)
        if name in ("rm", "rmdir", "unlink", "trash", "shred"):
            for word in words:
                add(word, "delete")
        elif name == "mv":
            for word in words[:-1]:
                add(word, "delete")
            for word in words[-1:]:
                add(word, "write")
                target = expand(word, here, env)
                if target and os.path.isdir(target):
                    for source in words[:-1]:
                        add(os.path.join(target, os.path.basename(source.rstrip("/"))), "write")
        elif name in ("cp", "ln", "install", "rsync"):
            for word in words[-1:]:
                add(word, "write")
                target = expand(word, here, env)
                if target and os.path.isdir(target):
                    for source in words[:-1]:
                        add(os.path.join(target, os.path.basename(source.rstrip("/"))), "write")
        elif name == "find":
            if "-delete" in args or "-exec" in args or "-execdir" in args:
                for word in words[:1]:
                    add(word, "delete" if "-delete" in args or "rm" in args else "write")
        elif name == "dd":
            for arg in args:
                if arg.startswith("of="):
                    add(arg[3:], "write")
        elif name in ("tee", "touch", "mkdir", "truncate", "sed", "gsed", "perl", "chmod", "chown", "patch", "ed"):
            if name in ("sed", "gsed", "perl"):
                if not any(re.match(r"^-[a-zA-Z]*i|^--in-place", a) for a in args):
                    continue
                flags, words = _split([a for a in args if a], ("-e", "--expression", "-f", "--file", "-pe", "-pie", "-ne"))
                if not {"-e", "--expression", "-f", "--file", "-pe", "-pie", "-ne"} & set(flags):
                    words = words[1:]  # the first word is the edit itself
            for word in words:
                if name not in ("sed", "gsed", "perl", "chmod", "chown") or _PATHLIKE.match(word) or "/" in word:
                    add(word, "write")
        elif name == "git":
            flags, operands = _split(args, ("-C", "-c", "-b", "--branch", "--depth", "-o", "--origin", "--filter", "--reference"))
            if operands[:1] == ["clone"] and len(operands) > 1:
                target = operands[2] if len(operands) > 2 else re.sub(r"\.git/?$", "", operands[1].rstrip("/")).rsplit("/", 1)[-1].rsplit(":", 1)[-1]
                add(target, "write")
            elif "--global" in flags and operands[:1] == ["config"]:
                add("~/.gitconfig", "write")
        elif name in ("curl", "wget"):
            for index, arg in enumerate(args[:-1]):
                if arg in ("-o", "--output", "-O", "--output-document", "-P", "--directory-prefix"):
                    if name == "curl" and arg == "-O":
                        continue
                    add(args[index + 1], "write")
        else:
            # Unknown command: any word that is plainly a path may be an output.
            for word in args:
                value = word.split("=", 1)[1] if word.startswith("-") and "=" in word else word
                if _PATHLIKE.match(value) and not value.startswith("//"):
                    add(value, "write")
    return out


# --------------------------------------------------------------------------
# 3. Things that left the machine
# --------------------------------------------------------------------------

_DEPLOY = {
    "vercel": ("deploy", "--prod", "promote", "rollback", "rm", "remove", "alias", "env"),
    "netlify": ("deploy", "sites:create", "sites:delete", "env:set"),
    "fly": ("deploy", "launch", "apps", "secrets", "scale", "destroy"),
    "flyctl": ("deploy", "launch", "apps", "secrets", "scale", "destroy"),
    "railway": ("up", "redeploy", "down", "add"),
    "wrangler": ("deploy", "publish", "delete", "secret"),
    "firebase": ("deploy", "hosting:disable", "projects:create"),
    "heroku": ("create", "apps:create", "apps:destroy", "config:set", "ps:scale", "addons:create"),
    "terraform": ("apply", "destroy", "import"),
    "tofu": ("apply", "destroy", "import"),
    "pulumi": ("up", "update", "destroy"),
    "helm": ("install", "upgrade", "uninstall", "rollback"),
    "kubectl": ("apply", "create", "delete", "patch", "scale", "set", "rollout", "replace", "drain", "edit", "annotate", "label"),
    "supabase": ("db", "functions", "secrets", "projects"),
    "serverless": ("deploy", "remove"),
    "sls": ("deploy", "remove"),
    "cdk": ("deploy", "destroy"),
    "eas": ("submit", "update", "build"),
}
_PUBLISH = {
    "npm": ("publish", "unpublish", "deprecate"), "pnpm": ("publish",), "yarn": ("publish",), "bun": ("publish",),
    "cargo": ("publish", "yank"), "gem": ("push", "yank"), "uv": ("publish",), "poetry": ("publish",),
    "twine": ("upload",), "docker": ("push",), "podman": ("push",), "hatch": ("publish",), "flit": ("publish",),
}
_GH_WRITES = {"create", "merge", "close", "reopen", "comment", "edit", "delete", "review", "run", "set", "upload", "fork",
              "rename", "archive", "transfer", "lock", "unlock", "ready", "enable", "disable", "cancel", "rerun", "clone-delete"}
_LOCAL_HOST = re.compile(r"^(localhost|127\.|0\.0\.0\.0|\[?::1|host\.docker\.internal|.*\.local(host)?$|.*\.test$|10\.|192\.168\.)")


def external_effects(command):
    """What the command sent, published or deployed: [(service, summary)]."""
    out = []
    for segment in parse(command):
        argv = segment.argv
        if not argv:
            continue
        name = segment.name
        flags, words = _split(argv[1:], ("-C", "-c", "-R", "--repo", "-n", "--namespace", "--context", "-m", "-t", "--title", "-b", "--body"))
        first = words[0] if words else ""
        if {"--dry-run", "--help", "-h", "--dryrun", "--dry-run=client", "--dry-run=server"} & set(flags):
            continue
        if name == "git" and first == "push":
            target = " ".join(words[1:3]) or "the default remote"
            forced = any(f in ("-f", "--force", "--force-with-lease") or f.startswith("--force") for f in flags)
            out.append(("git", "%s to %s" % ("force-pushed" if forced else "pushed", target)))
        elif name == "gh" and first == "api":
            method = _flag_value(argv, ("-X", "--method"))
            if (method and method.upper() != "GET") or (not method and any(f in ("-f", "-F", "--field", "--raw-field", "--input") for f in flags)):
                path = next((w for w in words[1:] if "=" not in w and w.upper() != method), "")
                out.append(("GitHub", "%s %s" % ((method or "POST").upper(), path)))
        elif name == "gh" and len(words) > 1 and words[1] in _GH_WRITES:
            out.append(("GitHub", "%s %s%s" % (first, words[1], " " + words[2] if len(words) > 2 and len(words[2]) < 60 else "")))
        elif name in _PUBLISH and first in _PUBLISH[name]:
            what = " " + words[1] if len(words) > 1 and name in ("docker", "podman") else ""
            out.append((name, first + what))
        elif name == "vercel" and (not words or first in _DEPLOY["vercel"] or "--prod" in flags):
            if first not in ("env", "alias") or (len(words) > 1 and words[1] not in ("ls", "list", "pull")):
                out.append(("vercel", " ".join(words[:2]) or "deploy"))
        elif name in _DEPLOY and name != "vercel" and first in _DEPLOY[name]:
            if (name, words[1:2]) in (("supabase", ["diff"]), ("kubectl", ["status"])):
                continue
            out.append((name, " ".join(words[:3])))
        elif name == "aws" and len(words) > 1:
            action = words[1]
            if re.match(r"^(create|delete|put|update|run|start|stop|terminate|modify|attach|detach|deploy|publish|send|invoke|cp|mv|rm|sync|rb|mb)\b", action):
                if action in ("cp", "sync", "mv") and len(words) > 3 and not words[3].startswith("s3://"):
                    continue
                out.append(("AWS", "%s %s" % (words[0], action)))
        elif name in ("gcloud", "az", "doctl"):
            verb = next((w for w in words if w in ("create", "delete", "deploy", "update", "set", "add", "remove", "start", "stop", "submit")), None)
            if verb and words[:1] not in (["config"], ["auth"]):
                out.append((name, " ".join(words[: words.index(verb) + 1])))
        elif name in ("curl", "http", "https", "xh"):
            effect = _http_effect(name, argv[1:])
            if effect:
                out.append(effect)
        elif name in ("ssh", "mosh") and words:
            _, operands = _split(argv[1:], ("-i", "-p", "-l", "-L", "-R", "-D", "-o", "-F", "-J", "-W", "-b", "-c"))
            if operands and operands[0].split("@")[-1] not in ("github.com", "gitlab.com", "bitbucket.org"):
                out.append(("ssh", "%s %s" % ("ran a command on" if len(operands) > 1 else "connected to", operands[0].split("@")[-1])))
        elif name in ("scp", "rsync") and words and re.match(r"^[^/]+:", words[-1]):
            out.append((name, "copied files to %s" % words[-1].split(":")[0].split("@")[-1]))
        elif name in ("mail", "mailx", "sendmail", "mutt"):
            out.append(("mail", "sent mail"))
    unique = []
    for item in out:
        if item not in unique:
            unique.append(item)
    return unique


def _flag_value(argv, names):
    for index, arg in enumerate(argv):
        if arg in names and index + 1 < len(argv):
            return argv[index + 1]
        for flag in names:
            if flag.startswith("--") and arg.startswith(flag + "="):
                return arg[len(flag) + 1:]
            if len(flag) == 2 and arg.startswith(flag) and len(arg) > 2 and not arg.startswith("--"):
                return arg[2:]
    return None


def _http_effect(name, args):
    if name == "curl":
        method = _flag_value(args, ("-X", "--request"))
        has_body = any(re.match(r"^(-d|--data|--data-\w+|-F|--form|--json|-T|--upload-file)", a) for a in args)
        if "-G" in args or "--get" in args:
            has_body = False
        method = (method or ("POST" if has_body else "GET")).upper()
        urls = [a for a in args if re.match(r"^https?://", a)]
    else:
        method = next((a for a in args if a in ("POST", "PUT", "PATCH", "DELETE")), "GET")
        urls = [a for a in args if "." in a and not a.startswith("-") and a != method][:1]
    if method in ("GET", "HEAD", "OPTIONS") or not urls:
        return None
    host = re.sub(r"^https?://", "", urls[0]).split("/")[0].split("@")[-1].split("?")[0]
    if _LOCAL_HOST.match(host) or not host:
        return None
    return (host.split(":")[0], method + " request")


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

_NAMES = r"token|secret|passwd|password|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|credential"
_VALUE = r"(?:\"[^\"]*\"|'[^']*'|[^\s\"'&;|]+)"
def _secrets():
    return [
        (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "*** private key ***"),
        (re.compile(r"(?i)(authorization\s*[:=]\s*)(\"?)(bearer|basic|token)?\s*[^\s\"']+"), r"\1\2\3 ***"),
        (re.compile(r"(://[^/\s:@]*:)[^@\s/]+@"), r"\1***@"),
        # Starts only where a word starts. Without that, one long word (a base64
        # blob, say) takes minutes.
        (re.compile(r"(?i)(?<![a-z0-9_-])([a-z0-9_-]*(?:%s)[a-z0-9_-]{0,40}[\"']?\s*[=:]\s*)%s" % (_NAMES, _VALUE)), r"\1***"),
        (re.compile(r"(?i)(--(?:token|password|passwd|secret|api-key|apikey|access-key|auth|pass)[= ])%s" % _VALUE), r"\1***"),
        # curl -u name:password, but not docker run -u 1000:1000.
        (re.compile(r"(\s(?:-u|--user)[= ]?\s*[\"']?[^\s:\"'=]+:)(?!\d+(?:\s|$))[^\s\"']+"), r"\1***"),
        (re.compile(r"(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n|;&]{0,300}?\s-p)[^\s]+"), r"\1***"),
        (re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{16,}|[sr]k_(?:live|test)_\w{10,}|whsec_\w{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|"
            r"xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|npm_[A-Za-z0-9]{20,}|pypi-[\w-]{20,}|hf_[A-Za-z0-9]{20,}|dop_v1_\w{20,}|sbp_\w{20,}|"
            r"shp(?:at|ca|pa|ss)_\w{20,}|SG\.[\w-]{16,}\.[\w-]{16,}|ya29\.[\w-]{20,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+|AIza[\w-]{30,})"), "***"),
    ]


_patterns = None
_MOST = 20000


def redact(text):
    """Remove things that look like credentials before anything is stored or shown."""
    global _patterns
    if len(text) > _MOST:
        # Cutting could leave half a credential that no longer looks like one,
        # so the last word goes too.
        kept = text[:_MOST].rsplit(None, 1)
        text = (kept[0] if len(kept) > 1 else "") + " ..."
    if _patterns is None:
        _patterns = _secrets()
    for pattern, replacement in _patterns:
        text = pattern.sub(replacement, text)
    return text
