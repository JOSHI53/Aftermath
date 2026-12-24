"""Installs real things with real package managers, undoes them, and checks nothing is left.

"Nothing is left" is judged by the managers themselves: what `brew list`,
`npm ls -g` and the rest print must be the same before and after.

This changes the machine it runs on, so it only starts in CI or when told that
the machine is disposable:

    AFTERMATH_REAL=1 python3 tests/real.py [part of a name ...]
"""

import functools
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

print = functools.partial(print, flush=True)  # so a run that is cut short still shows how far it got
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = ROOT + "/scripts/aftermath"
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
PORT = 8765
LIMIT = 240  # seconds for one command
# Homebrew has no ready-made packages for Intel Macs any more, except for those that are the same everywhere.
FORMULA = "cowsay" if MAC and platform.machine() == "x86_64" else "tmux"
CONNECT = "python3 -c 'import socket; print(socket.socket().connect_ex((\"127.0.0.1\", %(port)d)) == 0)'"

# (name, tools it needs, command, what the report must list, commands whose output must be unchanged afterwards)
CASES = [
    ("Homebrew", "brew", "brew install " + FORMULA, ["Homebrew " + FORMULA], ["brew list --formula -1 2>/dev/null", "brew leaves >/dev/null 2>&1; brew leaves 2>/dev/null"]),
    ("Homebrew cask", "brew mac", "brew install --cask font-inconsolata", ["Homebrew cask font-inconsolata"], ["brew list --cask -1"]),
    ("npm", "npm", "npm install -g cowsay @antfu/ni", ["npm -g cowsay", "npm -g @antfu/ni"], ["npm ls -g --depth=0 --parseable"]),
    ("npm, inside a script", "npm", "sh %(work)s/setup.sh", ["npm -g is-odd"], ["npm ls -g --depth=0 --parseable"]),
    ("npm, a changed version", "npm", "npm install -g is-odd@2.0.0 && npm install -g is-odd@3.0.1", ["npm -g is-odd"], ["npm ls -g --depth=0 --parseable"]),
    ("pip", "pip", "python3 -m pip install --no-warn-script-location python-slugify", ["pip python-slugify"], ["python3 -m pip list --format=freeze"]),
    ("pipx", "pipx", "pipx install pycowsay", ["pipx pycowsay"], ["pipx list --short"]),
    ("uv tool", "uv", "uv tool install pycowsay", ["uv tool pycowsay"], ["uv tool list"]),
    ("gem", "gem", "gem install --no-document lolcat", ["gem lolcat"], ["gem list --local"]),
    ("go", "go", "go install github.com/rakyll/hey@v0.1.4", ["go install hey"], ["ls -A \"$(go env GOPATH)/bin\" 2>/dev/null; true"]),
    ("apt", "apt-get admin", "%(sudo)sapt-get update -qq && %(sudo)sapt-get install -y toilet", ["apt toilet"], ["dpkg-query -W -f '${Package} ${Status}\\n' | grep -v deinstall"]),
    ("dnf", "dnf admin", "%(sudo)sdnf install -y cowsay", ["dnf cowsay"], ["rpm -qa | sort"]),
    ("pacman", "pacman admin", "%(sudo)spacman -S --noconfirm cowsay", ["pacman cowsay"], ["pacman -Q"]),
    ("Docker", "docker linux", "docker volume create aftermath-data && docker run -d --name aftermath-web -v aftermath-data:/data alpine:3.20 sleep 600",
     ["container aftermath-web", "image alpine:3.20", "volume aftermath-data"],
     ["docker ps -aq", "docker images -q", "docker volume ls -q"]),
    ("dotfile", "", "echo 'alias gs=\"git status\"' >> ~/.zshrc", ["file ~/.zshrc"], ["cat ~/.zshrc; true", "ls -l ~/.zshrc | cut -c1-10; true"]),
    ("deleted folder", "", "rm -rf ~/aftermath-old", ["folder ~/aftermath-old"], ["cat ~/aftermath-old/a/b"]),
    ("downloaded program", "", "mkdir -p ~/.local/bin && printf '#!/bin/sh\\necho hi\\n' > ~/.local/bin/aftermath-hi && chmod +x ~/.local/bin/aftermath-hi",
     ["program ~/.local/bin/aftermath-hi"], ["ls ~/.local/bin/aftermath-hi 2>&1 | sed 's/^[^:]*: //'; true"]),
    ("login item", "mac", "cp %(work)s/dev.aftermath.test.plist ~/Library/LaunchAgents/ && launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.aftermath.test.plist",
     ["file ~/Library/LaunchAgents/dev.aftermath.test.plist"], ["launchctl print gui/$(id -u)/dev.aftermath.test >/dev/null 2>&1; echo $?"]),
    ("cron job", "crontab", "(crontab -l 2>/dev/null; echo '0 9 * * 1 true # aftermath-test') | crontab -", ["cron job 0 9 * * 1 true # aftermath-test"], ["crontab -l 2>/dev/null; true"]),
    ("server left running, node", "node", "nohup node -e 'require(\"http\").createServer().listen(%(port)d)' >/dev/null 2>&1 &",
     ["process node -e"], ["node -e 'require(\"net\").connect(%(port)d,\"127.0.0.1\").on(\"connect\",()=>{console.log(\"up\");process.exit()}).on(\"error\",()=>console.log(\"down\"))'"]),
    ("server left running, npm run dev", "npm", "(cd %(work)s/app && nohup npm run dev) >/dev/null 2>&1 &", ["process node server.js"], [CONNECT]),
    ("server left running, python", "", "nohup python3 -m http.server %(port)d --bind 127.0.0.1 >/dev/null 2>&1 &",
     ["process python -m http.server" if MAC else "process python3 -m http.server"], [CONNECT]),
    ("server left running, Apple's python", "mac", "nohup /usr/bin/python3 -m http.server %(port)d --bind 127.0.0.1 >/dev/null 2>&1 &",
     ["process python -m http.server"], [CONNECT]),
]

_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>dev.aftermath.test</string>
<key>ProgramArguments</key><array><string>/bin/sleep</string><string>600</string></array><key>RunAtLoad</key><true/></dict></plist>
"""


def call(argv, errors):
    """Run a command. One that takes too long is stopped, with everything it started."""
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errors, start_new_session=True) as process:
        try:
            out, err = process.communicate(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            raise
    return subprocess.CompletedProcess(argv, process.returncode, out, err)


def sh(command):
    return call(["bash", "-c", command], subprocess.STDOUT)


def tool(*words):
    done = call([TOOL] + list(words), subprocess.PIPE)
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")


def listed():
    """What `aftermath run` recorded here, and nothing that belongs to a Claude session on this machine."""
    found = [i for i in json.loads(tool("report", "--all", "--json")[1])["items"] if i["session"].startswith("run-")]
    return ["%s %s" % (i["label"], i["title"]) for i in found if i["section"] != "permanent"], found


def clean_up(items, *how):
    return tool(*how + tuple(str(i["id"]) for i in items) + ("--all", "--yes")) if items else (0, "", "")


def wait_for_port():
    """On a Mac, Python's web server can take half a minute to look up its own name before it opens the port."""
    began = time.monotonic()
    while time.monotonic() < began + 60:
        with socket.socket() as probe:
            if not probe.connect_ex(("127.0.0.1", PORT)):
                break
        time.sleep(0.2)
    waited = time.monotonic() - began
    if waited > 5:
        print("      the port took %d s to open" % waited)


def available(needs):
    for need in needs.split():
        if need == "mac" and not MAC or need == "linux" and MAC:
            return False
        if need == "pip" and sh("python3 -m pip --version").returncode:
            return False
        if need == "docker" and sh("docker info").returncode:
            return False
        if need == "admin" and os.geteuid() and sh("sudo -n true").returncode:
            return False
        if need not in ("mac", "linux", "pip", "admin") and not shutil.which(need):
            return False
    return True


def check(name, command, expected, inventories):
    """Returns a list of problems, empty when all is well."""
    problems, values = [], [sh(i).stdout for i in inventories]
    started = time.time()
    code, out, err = tool("run", command)
    if code:
        return ["the command itself failed (%d):\n%s" % (code, (out + err)[-1500:])]
    if name.startswith("server"):
        time.sleep(1.5)  # a process has to live a moment before it counts as left running
        wait_for_port()
    took = time.time() - started
    titles, items = listed()
    for want in expected:
        if not any(t == want or name.startswith("server") and t.startswith(want) for t in titles):
            problems.append("missing from the report: %s\n    it has: %s" % (want, titles))
    if len(titles) != len(expected):
        problems.append("the report has %d lines, expected %d: %s" % (len(titles), len(expected), titles))
    if name.startswith("server") and items and ":%d" % PORT not in items[0]["detail"]:
        problems.append("the port is missing: %s" % items[0]["detail"])
    for item in items:
        if item["group"] == "Packages" and (item["size"] or 0) <= 4096:
            problems.append("%s: %s bytes is not the size of a package" % (item["title"], item["size"]))
    code, out, err = clean_up(items, "undo")
    if code or "Left alone" in out:
        problems.append("undo had trouble:\n%s" % (out + err)[-1500:])
    for inventory, before in zip(inventories, values):
        after = sh(inventory).stdout
        if after != before:
            old, new = before.decode("utf-8", "replace").splitlines(), after.decode("utf-8", "replace").splitlines()
            problems.append("`%s` changed: gone %s, new %s" % (inventory[:60], [l for l in old if l not in new][:8], [l for l in new if l not in old][:8]))
    titles, _ = listed()
    if titles:
        problems.append("still listed after the undo: %s" % titles)
    if not problems:
        print("ok    %-32s %5.1f s   %s" % (name, took, "  ".join(expected)))
    return problems


def main(wanted):
    if not (os.environ.get("CI") or os.environ.get("AFTERMATH_REAL")):
        sys.exit("This installs and removes real packages. Set AFTERMATH_REAL=1 if this machine is disposable.")
    work = tempfile.mkdtemp(prefix="aftermath-real-")
    os.environ["AFTERMATH_HOME"] = work + "/state"
    os.environ.update(PIP_BREAK_SYSTEM_PACKAGES="1", PIP_ROOT_USER_ACTION="ignore", HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_INSTALL_CLEANUP="1", HOMEBREW_NO_ENV_HINTS="1", NO_COLOR="1")
    os.environ["PATH"] += ":/home/linuxbrew/.linuxbrew/bin"  # GitHub's Linux machines have Homebrew, but not on PATH
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
        os.environ.pop(name, None)
    with open(work + "/setup.sh", "w") as handle:
        handle.write("npm install -g is-odd >/dev/null 2>&1\n")
    os.makedirs(work + "/app")
    with open(work + "/app/package.json", "w") as handle:
        handle.write('{"scripts": {"dev": "echo starting && node server.js"}}\n')  # with one command alone, the shell would make way for it
    with open(work + "/app/server.js", "w") as handle:
        handle.write('require("http").createServer().listen(%d, "127.0.0.1")\n' % PORT)
    with open(work + "/dev.aftermath.test.plist", "w") as handle:
        handle.write(_PLIST)
    os.makedirs(HOME + "/aftermath-old/a", exist_ok=True)
    with open(HOME + "/aftermath-old/a/b", "w") as handle:
        handle.write("still here\n")
    if MAC:
        os.makedirs(HOME + "/Library/LaunchAgents", exist_ok=True)
    failed, skipped = [], []
    print(tool("doctor")[1])
    for name, needs, command, expected, inventories in CASES:
        if wanted and not any(w.lower() in name.lower() for w in wanted):
            continue
        if not available(needs):
            skipped.append(name)
            continue
        facts = {"work": work, "port": PORT, "sudo": "sudo " if os.geteuid() else ""}
        try:
            problems = check(name, command % facts, expected, [i % facts if "%(port)" in i else i for i in inventories])
        except (OSError, ValueError, subprocess.SubprocessError) as problem:
            problems = [repr(problem)]
        if problems:
            failed.append(name)
            print("FAIL  %s" % name)
            for problem in problems:
                print("  - %s" % problem)
                if os.environ.get("GITHUB_ACTIONS"):
                    print("::error title=%s on %s::%s" % (name, sys.platform, problem.replace("%", "%25").replace("\n", "%0A")))
            for how in ("undo", "keep"):
                clean_up(listed()[1], how)
    log = work + "/state/errors.log"
    if os.path.exists(log):
        failed.append("errors.log")
        with open(log) as handle:
            print(handle.read()[-3000:])
    shutil.rmtree(HOME + "/aftermath-old", ignore_errors=True)
    shutil.rmtree(work, ignore_errors=True)
    print("\n%d failed%s. Not available here: %s" % (len(failed), ": " + ", ".join(failed) if failed else "", ", ".join(skipped) or "none"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
