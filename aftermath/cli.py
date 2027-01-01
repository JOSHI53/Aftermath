"""The `aftermath` command."""

import json
import os
import re
import subprocess
import sys
import time

from . import __version__, paths, report, undo
from .store import Store

USAGE = """\
See what changed on your machine outside your repo, and undo it.

  aftermath                    what is still there (in Claude Code or Copilot: in
                               this session)
  aftermath undo [ID|NAME|all] reverse changes, after asking you (or `last`:
                               what the latest command changed)
  aftermath show ID            one change in full, with the edit it made
  aftermath keep ID|all        stop listing a change you want
  aftermath scan               what past sessions left behind
  aftermath receipt            the same as a receipt you can share
  aftermath run COMMAND        run any command and see what it changed
  aftermath doctor             check the setup
  aftermath purge              delete everything Aftermath has stored

Options: --all (every session), --session ID, --json, --plan (undo: only show
what would happen), --version
"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--version" in argv:
        print("aftermath " + __version__)
        return 0
    name = argv.pop(0) if argv and not argv[0].startswith("-") else "report"
    if name == "help" or {"-h", "--help"} & set(argv) and name != "run":
        print(USAGE, end="")
        return 0
    command = _COMMANDS.get(name)
    if command is None:
        print("aftermath: there is no command called %s\n\n%s" % (name, USAGE), end="", file=sys.stderr)
        return 2
    try:
        return command(argv) or 0
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def _option(argv, name):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return None


def _scope(argv):
    """The session to look at: named, or the one this command runs in. None means all."""
    if "--all" in argv:
        return None
    named = _option(argv, "--session")
    return named if named and not named.startswith("-") else _session()


def _session():
    """The session of Claude Code or Copilot that this command runs in, or None."""
    claude, other = os.environ.get("CLAUDE_CODE_SESSION_ID"), os.environ.get("COPILOT_AGENT_SESSION_ID")
    if claude or not other:
        return claude or None
    from .copilot import session_of

    return session_of(other)


def _inside_agent():
    return any(os.environ.get(name) for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "COPILOT_CLI", "COPILOT_AGENT_SESSION_ID"))


def _undo_hint():
    return "/aftermath:undo" if _inside_agent() else "aftermath undo"


# --------------------------------------------------------------------------


def report_command(argv):
    from . import hooks

    store, session = Store(), _scope(argv)
    hooks.note_processes(store, session)
    items = report.gather(store, session)
    if "--json" in argv:
        earlier = 0 if session is None else len([c for c in store.changes() if c.session != session and not c.dependency and c.kind not in undo.PERMANENT])
        print(json.dumps({"session": session, "items": [i.as_dict() for i in items], "earlier": earlier}, indent=None if "--compact" in argv else 1))
        return 0
    color = report.use_color()
    if session is not None:
        more = len([c for c in store.changes() if c.session != session and not c.dependency and c.kind not in undo.PERMANENT])
        print(report.render(items, "this session" if session == _session() else "session " + session[:8],
                            color, undo_hint=_undo_hint(), more=more, all_hint="/aftermath:report --all" if _inside_agent() else "aftermath report --all"))
        return 0
    names, latest = {}, {}
    for item in items:
        identifier = item.change.session
        latest[identifier] = max(latest.get(identifier, 0), item.change.created)
        if identifier not in names:
            row = store.session(identifier)
            where = "aftermath run" if identifier.startswith("run-") else os.path.basename(row["project"]) if row and row["project"] else "home folder"
            names[identifier] = "%s, %s" % (where, time.strftime("%a %d %b %H:%M", time.localtime(row["started"] if row else item.change.created)))
    items.sort(key=lambda i: (-latest[i.change.session], i.change.session, i.change.id))
    print(report.render(items, "all sessions", color, undo_hint=_undo_hint(), section_of=lambda i: names[i.change.session]))
    return 0


def undo_command(argv):
    store, session = Store(), _scope(argv)
    as_json = "--json" in argv
    say = (lambda line: None) if as_json else (lambda line: print(line, flush=True))
    planning, sure = bool({"--plan", "--dry-run"} & set(argv)), bool({"--yes", "-y"} & set(argv))
    words = [w for w in argv if w not in ("--plan", "--dry-run", "--yes", "-y", "--json")]
    interactive = sys.stdin.isatty() and not _inside_agent() and not as_json
    named = [w for i, w in enumerate(words) if not w.startswith("-") and (i == 0 or words[i - 1] != "--session")]
    if not named:
        if not interactive and not planning:
            return _problem("say which changes to undo, by number or name, or use `all`. `aftermath` lists them.", as_json)
        items = [i for i in report.gather(store, session) if i.section != report.PERMANENT]
        if not items:
            print(json.dumps({"changes": []}) if as_json else "There is nothing to undo.")
            return 0
        if interactive and not planning:
            print(report.render(items, "pick what to undo", report.use_color(), undo_hint="type the numbers below"))
            answer = input("\nNumbers, `all`, or Enter to cancel: ").strip()
            if not answer:
                print("Nothing was changed.")
                return 0
            words += answer.replace(",", " ").split()
        else:
            words.append("all")
    try:
        aside = []
        chosen = undo.choose(store, words, session, aside)
    except undo.UndoFailed as problem:
        return _problem(str(problem), as_json)

    plans = undo.plan_all(store, chosen, aside)
    if planning or interactive:
        if as_json:
            print(json.dumps({"changes": [_plan_dict(p) for p in plans]}))
            return 0
        _print_plans(plans, say)
        if planning:
            return 0
        if not sure and input("\nGo ahead? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 0
    elif os.environ.get("AFTERMATH_CONFIRMED"):
        undo.limit_to(plans, json.loads(os.environ["AFTERMATH_CONFIRMED"]))  # someone read these steps in the pane and pressed the button
    elif _inside_agent():
        with store:
            approved = store.use_ticket(_session() or "", [c.id for c in chosen])
        if approved is None:
            return _problem("this needs your approval first. Use /aftermath:undo, or run `aftermath undo` in your own terminal.\n"
                            "(If the list changed after you approved it, ask again.)", as_json)
        undo.limit_to(plans, approved)
    elif not sure:
        return _problem("nobody is here to confirm. Add --yes to go ahead.", as_json)

    done, left = undo.carry_out(store, plans, say)
    if as_json:
        print(json.dumps({"done": [{"id": c.id, "title": report.Item(c, None).title} for c in done],
                          "left": [{"id": c.id, "title": report.Item(c, None).title, "reason": why} for c, why in left]}))
    else:
        print("\nUndone: %d. Left alone: %d." % (len(done), len(left)) if left else "\nUndone: %d." % len(done))
    return 1 if left and not done else 0


def _problem(message, as_json=False):
    if as_json:
        print(json.dumps({"error": message}))
    else:
        print("aftermath: %s" % message, file=sys.stderr)
    return 1


def _plan_dict(plan):
    item = report.Item(plan.change, plan)
    return {"id": plan.change.id, "label": item.label, "title": item.title, "possible": plan.possible, "steps": plan.texts,
            "warning": plan.warning, "reason": plan.reason, "manual": plan.manual}


def _print_plans(plans, say):
    say("")
    for plan in plans:
        change = plan.change
        if plan.possible:
            for step in plan.steps:
                say("  #%d  %s" % (change.id, step.text))
            if plan.warning:
                say("       This %s." % plan.warning)
        else:
            say("  #%d  %s: left alone, %s" % (change.id, undo.describe(change), plan.reason))
            if plan.manual:
                say("       %s" % plan.manual)


def show_command(argv):
    from . import files

    store = Store()
    try:
        chosen = undo.choose(store, argv, _scope(argv))
    except undo.UndoFailed as problem:
        return _problem(str(problem))
    everything = store.changes()
    for change in chosen:
        plan = undo.plan(change, [c for c in everything if c.id != change.id], quick=True)
        item = report.Item(change, plan)
        print("#%d  %s %s  (%s)" % (change.id, item.label, item.title, item.detail or change.action))
        print("  when     %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(change.created)))
        if change.command:
            print("  command  %s" % change.command.replace("\n", "\n           "))
        if not change.certain:
            print("  note     the command doesn't name this; it appeared while the command ran")
        for step in plan.steps:
            print("  undo     %s" % step.text)
        if plan.reason:
            print("  undo     not possible: %s" % plan.reason)
        if change.kind == "file" and change.action != "added":
            text = files.diff_text(change.name, change.before, change.after)
            print("\n" + text if text else "  (its content isn't shown)")
    return 0


def keep_command(argv):
    store = Store()
    try:
        chosen = undo.choose(store, argv, _scope(argv))
    except undo.UndoFailed as problem:
        return _problem(str(problem))
    with store:
        for change in chosen:
            store.set_status(change.id, "kept")
            for other in store.changes(change.session):
                if other.dependency and (other.call, other.kind, other.root) == (change.call, change.kind, change.root):
                    store.set_status(other.id, "kept")
    print("Keeping %s. Aftermath won't list %s again." % (report.plural(len(chosen), "change"), "it" if len(chosen) == 1 else "them"))
    return 0


def run_command(argv):
    """Run any command, then report what it changed."""
    from . import hooks
    from .tracker import Tracker

    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        print("Usage: aftermath run COMMAND [ARGUMENTS]", file=sys.stderr)
        return 2
    import shlex

    # One word with spaces is a shell line: aftermath run "curl -fsSL x | sh"
    line = argv[0] if len(argv) == 1 else " ".join(shlex.quote(a) for a in argv)
    began, cwd, agent = time.time(), os.getcwd(), _session()
    identifier = "run-%x" % int(began * 1000)
    session = agent or identifier  # inside Claude Code or Copilot it belongs to that session, and is listed there too
    store = Store()
    tracker = Tracker(store)
    with store:
        call = tracker.begin(session, identifier, "Bash", line, cwd, paths.project_root(cwd), timeout=86400)
    shell = os.environ.get("SHELL") or "/bin/sh"
    if os.path.basename(shell) not in ("sh", "bash", "zsh", "dash", "ksh"):
        shell = "/bin/sh"
    try:
        code = subprocess.call([shell, "-c", line], env=dict(os.environ, **({} if agent else {"AFTERMATH_RUN": session})))
    except KeyboardInterrupt:
        code = 130
    with store:
        tracker.finish(identifier, line, failed=code != 0)
    hooks.note_processes(store, session)
    items = [i for i in report.gather(store, session)
             if i.change.call == call or i.change.kind == "process" and i.change.after["started"] > began - 1]
    out = sys.stderr
    print("", file=out)
    print(report.render(items, "what that command changed", report.use_color(out),
                        undo_hint=_undo_hint() if agent else "aftermath undo last"), file=out)
    return code


def scan_command(argv):
    from . import scan

    return scan.main(argv)


def receipt_command(argv):
    from . import receipt

    return receipt.main(argv)


def _speed():
    """What the hooks add to a command here, in milliseconds: one that only reads, then before and after any other."""
    import tempfile

    launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "aftermath")
    if not os.path.exists(launcher):
        return None
    times = {}
    with tempfile.TemporaryDirectory() as scratch:
        for turn in range(6):
            for name, event, command in (("read", "PreToolUse", "git status"), ("before", "PreToolUse", "npm test"), ("after", "PostToolUse", "npm test")):
                data = {"hook_event_name": event, "session_id": "speed", "cwd": os.getcwd(), "tool_name": "Bash", "tool_use_id": "%s-%d" % (command, turn),
                        "tool_input": {"command": command}}
                began = time.perf_counter()
                subprocess.run([launcher, "hook", event], input=json.dumps(data).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=dict(os.environ, AFTERMATH_HOME=scratch))
                times.setdefault(name, []).append((time.perf_counter() - began) * 1000)
    return [sorted(times[name][1:])[2] for name in ("read", "before", "after")]  # the first turn also sets up the ledger


def doctor_command(argv):
    from . import collect, docker

    store = Store()
    seen = store.get("observed_at")
    print("aftermath %s, Python %s, %s" % (__version__, sys.version.split()[0], sys.platform))
    print("  data      %s (%s)" % (paths.tilde(paths.STATE_DIR), report.size_text(collect.folder_size(paths.STATE_DIR)[0]) or "under 1 KB"))
    print("  hooks     %s" % ("last ran %s ago" % report.duration(time.time() - seen) if seen else "have not run yet: start a new session"))
    print("  Docker    %s" % ("connected" if docker.listing() is not None else "not running"))
    watched = []
    for kind in collect.ALL:
        roots = kind.roots()
        if roots and kind.name not in ("home", "program", "app", "mcp", "claude-plugin"):
            watched.append(kind.label)
    print("  watching  %s" % (", ".join(watched) or "no package managers found"))
    speed = _speed()
    if speed:
        print("  speed     adds %.0f ms to a command that only reads, %.0f ms before and %.0f ms after any other" % tuple(speed))
    try:
        with open(paths.ERROR_LOG) as handle:
            count = len(re.findall(r"^\d{4}-\d\d-\d\d ", handle.read(), re.M))
    except OSError:
        count = 0
    print("  errors    %s" % ("%d in %s" % (count, paths.tilde(paths.ERROR_LOG)) if count else "none"))
    return 0


def purge_command(argv):
    import shutil

    if not os.path.isdir(paths.STATE_DIR):
        print("There is nothing stored.")
        return 0
    if "--yes" not in argv or _inside_agent():
        if not sys.stdin.isatty():
            print("aftermath: run this in your own terminal, so you can confirm it.", file=sys.stderr)
            return 1
        print("This deletes the history, the copies of files, and Aftermath's trash in %s." % paths.tilde(paths.STATE_DIR))
        print("After that, nothing recorded so far can be undone.")
        if input("Delete it? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was deleted.")
            return 0
    for name in ("ledger.db", "ledger.db-wal", "ledger.db-shm", "errors.log", "errors.log.1"):
        try:
            os.unlink(os.path.join(paths.STATE_DIR, name))
        except OSError:
            pass
    for folder in (paths.BLOB_DIR, paths.TRASH_DIR):
        shutil.rmtree(folder, ignore_errors=True)
    try:
        os.rmdir(paths.STATE_DIR)
    except OSError:
        pass
    print("Deleted.")
    return 0


_COMMANDS = {
    "report": report_command, "undo": undo_command, "show": show_command, "keep": keep_command, "run": run_command,
    "scan": scan_command, "receipt": receipt_command, "doctor": doctor_command, "purge": purge_command,
}
