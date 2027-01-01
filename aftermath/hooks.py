"""What Claude Code and Copilot call: one short-lived process per event.

A hook that fails must never get in the way of someone's work, so every error is
written to errors.log and the event carries on as if this plugin weren't there.
"""

import json
import os
import re
import sys
import time

from . import paths, shell

SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
FILE_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
_PLAN_FLAGS = {"--plan", "--dry-run", "--help", "-h"}


def main():
    try:
        data = json.load(sys.stdin)
        if "--copilot" in sys.argv:
            from .copilot import translate

            data = translate(data)
        handler = _HANDLERS.get(data.get("hook_event_name"))
        answer = handler(data) if handler else None
        if answer and "--copilot" in sys.argv and "systemMessage" in answer:
            print(answer["systemMessage"], file=sys.stderr)
            return 2  # Copilot shows a message only this way. It blocks nothing at the start or end of a turn
        if answer:
            print(json.dumps(answer))
    except Exception:
        log_error()
    return 0


def log_error():
    import traceback

    try:
        paths.make_private(paths.STATE_DIR)
        if os.path.exists(paths.ERROR_LOG) and os.path.getsize(paths.ERROR_LOG) > 200000:
            os.replace(paths.ERROR_LOG, paths.ERROR_LOG + ".1")
        with open(paths.ERROR_LOG, "a") as handle:
            handle.write("%s %s\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(sys.argv[1:]), traceback.format_exc()))
        os.chmod(paths.ERROR_LOG, 0o600)
    except OSError:
        pass


def _open():
    from .store import Store
    from .tracker import Tracker

    store = Store()
    return store, Tracker(store)


def _project(data):
    return paths.project_root(data.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"))


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


def before_tool(data):
    tool, given = data.get("tool_name"), data.get("tool_input") or {}
    if tool in SHELL_TOOLS:
        command = given.get("command") or ""
        if not command or shell.is_read_only(command):
            return None
        wanted = undo_request(command)
        if wanted is not None:
            if not _on_its_own(command):
                return _decision("deny", "Aftermath: run the undo as a command of its own, so the prompt can show everything it does.")
            return _ask_before_undo(data, wanted)
        store, tracker = _open()
        limit = given.get("timeout") or given.get("timeout_ms")
        with store:
            store.drop_tickets(data["session_id"])
            tracker.begin(data["session_id"], data.get("tool_use_id"), tool, command, data.get("cwd"), _project(data),
                          agent=data.get("agent_id") or "", background=bool(given.get("run_in_background")) or tool == "Monitor",
                          timeout=limit / 1000.0 if isinstance(limit, (int, float)) and limit > 0 else None, prompt=data.get("prompt_id") or "")
    elif tool in FILE_TOOLS:
        edited = _edited_outside(data)
        if edited:
            store, tracker = _open()
            with store:
                tracker.begin_edit(data["session_id"], data.get("tool_use_id"), tool, edited, data.get("cwd"), _project(data),
                                   agent=data.get("agent_id") or "")
    return None


def after_tool(data):
    tool, given = data.get("tool_name") or "", data.get("tool_input") or {}
    failed = data.get("hook_event_name") == "PostToolUseFailure"
    if tool in SHELL_TOOLS:
        command = given.get("command") or ""
        if not command or shell.is_read_only(command) or undo_request(command) is not None:
            return None
        response = data.get("tool_response")
        background = tool == "Monitor" or bool(given.get("run_in_background"))
        if isinstance(response, dict) and response.get("backgroundTaskId"):
            background = True
        store, tracker = _open()
        with store:
            tracker.finish(data.get("tool_use_id"), command, failed=failed, background=background)
    elif tool in FILE_TOOLS:
        if _edited_outside(data):
            store, tracker = _open()
            with store:
                tracker.finish_edit(data.get("tool_use_id"))
    elif tool.startswith("mcp__") and not failed:
        effect = connector_effect(tool, given)
        if effect:
            store, _ = _open()
            with store:
                store.touch_session(data["session_id"], _project(data))
                store.record(data["session_id"], None, "connector", effect[0], data.get("tool_use_id") or str(time.time()), "sent", None,
                             {"service": effect[0], "summary": effect[1]})
    return None


def _edited_outside(data):
    """The files outside the repo that this edit is about."""
    given, project = data.get("tool_input") or {}, _project(data)
    named = given.get("file_paths") or [given.get("file_path") or given.get("notebook_path")]
    return [path for path in (shell.expand(name, data.get("cwd")) for name in named if name) if path and paths.outside(path, project)]


# -- connectors ------------------------------------------------------------

_WRITES = {
    "create", "update", "delete", "send", "post", "add", "remove", "write", "publish", "merge", "reply", "upload", "move", "archive",
    "unarchive", "set", "insert", "apply", "deploy", "execute", "edit", "append", "trash", "share", "invite", "schedule", "cancel",
    "assign", "unassign", "close", "reopen", "comment", "submit", "approve", "reject", "rename", "copy", "duplicate", "fork", "push",
    "transfer", "pause", "resume", "restore", "rollback", "promote", "complete", "book", "pay", "refund", "forward", "label", "react",
    "respond", "replace", "patch", "put", "save", "start", "stop", "run", "trigger", "enable", "disable", "purge", "reset", "revoke",
    "rotate", "import", "sync", "unlabel", "pin", "unpin", "star", "follow", "transition", "resolve", "dismiss", "request", "order", "buy",
}
_READS = {"get", "list", "search", "read", "fetch", "find", "query", "lookup", "describe", "view", "show", "check", "count", "download",
          "validate", "preview", "suggest", "analyze", "explain", "browse", "export", "estimate", "whoami", "ping", "help"}
# Servers that only act on this machine or only look things up.
_LOCAL_SERVERS = (
    r"playwright|puppeteer|chrome|browser|computer|filesystem|memory|sequential|context7|serena|^ide$|desktop-commander|xcode|"
    r"simulator|^ccd|claude-code|thinking|devtools|scratchpad|time$|fetch$|terminal")


def connector_effect(tool, given):
    """(service, summary) when an MCP call changed something in another app."""
    server, _, name = tool[5:].rpartition("__")
    if not server or re.search(_LOCAL_SERVERS, server, re.I):
        return None
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    verb = next((w for w in words if w in _READS or w in _WRITES), None)
    if verb not in _WRITES:
        return None
    service = re.sub(r"^(claude_ai_|plugin_[^_]+_)", "", server).replace("_", " ").strip() or server
    target = next((str(given[k]) for k in ("title", "name", "subject", "summary", "channel", "to", "repo", "file_name") if isinstance(given.get(k), str)), "")
    summary = " ".join(words)
    return service, shell.redact("%s: %s" % (summary, target[:60]) if target else summary)


# --------------------------------------------------------------------------
# Undo needs a yes
# --------------------------------------------------------------------------


def undo_request(command):
    """The arguments of an `aftermath undo ...` in this command, or None.

    Asking for the plan alone changes nothing, so it doesn't count.
    """
    if "undo" not in command or "aftermath" not in command:
        return None
    return next((words for words in map(_undo_words, shell.parse(command)) if words is not None), None)


def _undo_words(segment):
    words = segment.argv
    for index, word in enumerate(words[:6]):
        if os.path.basename(word) in ("aftermath", "aftermath.pyz") and words[index + 1: index + 2] == ["undo"]:
            rest = words[index + 2:]
            return None if _PLAN_FLAGS & set(rest) else rest
    return None


def _on_its_own(command):
    """Is the undo the only part of this command that changes anything?

    The prompt describes the undo alone, so nothing else may ride along with it.
    """
    undos = 0
    for segment in shell.parse(command):
        if _undo_words(segment) is None:
            if not shell.only_reads(segment):
                return False
        elif shell.writes_a_file(segment):
            return False
        else:
            undos += 1
    return undos == 1


_ROOM = 40  # lines a permission prompt can show


def _ask_before_undo(data, words):
    from . import undo

    store, _ = _open()
    session = data["session_id"]
    try:
        aside = []
        chosen = undo.choose(store, words, session, aside)
    except undo.UndoFailed as problem:
        return _decision("deny", "Aftermath: %s" % problem)
    lines, ready = [], {}
    for plan in undo.plan_all(store, chosen, aside):
        if not plan.possible:
            lines.append("- leave #%d %s: %s" % (plan.change.id, undo.describe(plan.change), plan.reason))
            continue
        ready[plan.change.id] = plan.texts
        lines += ["- %s" % text for text in plan.texts]
        if plan.warning:
            lines.append("  This %s." % plan.warning)
    if not ready:
        return _decision("deny", "Aftermath: nothing here can be undone.\n" + "\n".join(lines[:20]))
    if len(lines) > _ROOM:  # nobody can agree to what they weren't shown
        return _decision("deny", "Aftermath: that is %d steps, too many to show in one prompt. Undo them in parts, by name or by number like 1-20, "
                                 "or run `aftermath undo` in your own terminal." % len(lines))
    with store:
        store.drop_tickets(session)
        store.issue_ticket(session, [c.id for c in chosen], ready)
    return _decision("ask", "Undo %s? This will:\n%s" % ("1 change" if len(ready) == 1 else "%d changes" % len(ready), "\n".join(lines)))


def _decision(decision, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}}


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------


def session_start(data):
    if data.get("source") == "compact":
        return None
    store, tracker = _open()
    session, message = data["session_id"], None
    with store:
        store.touch_session(session, _project(data))
        first = store.get("observed_at") is None
        tracker.observe(record=False)
        if first:
            message = ("Aftermath is on. It notes what %s changes outside your repo so you can undo it. "
                       "To see what earlier sessions left behind: /aftermath:scan" % ("Copilot" if "--copilot" in sys.argv else "Claude"))
        if time.time() - (store.get("pruned_at") or 0) > 86400:
            store.put("pruned_at", time.time())
            from . import files

            files.sweep(store.prune())
    if not message and paths.config()["notify"]:
        message = _still_running(store, session)
    return {"systemMessage": message} if message else None


def _still_running(store, session):
    """Name dev servers and the like that outlived the session that started them."""
    from . import procs, report

    found = [p for p in procs.leftovers(minimum_age=5, busy=store.busy()) if p.orphan and p.session != session]
    keys = sorted(p.key for p in found)
    told = store.get("told_running") or {}
    if not found or (told.get("keys") == keys and time.time() - told.get("at", 0) < 86400):
        return None
    with store:
        store.put("told_running", {"keys": keys, "at": time.time()})
        for process in found:
            record_process(store, process)
    names = []
    for process in found[:3]:
        info = process.describe()
        port = " on :%d" % info["ports"][0] if info["ports"] else ""
        names.append("%s%s (%s)" % (report.fit(info["command"], 40), port, report.duration(time.time() - info["started"])))
    if len(found) > 3:
        names.append("%d more" % (len(found) - 3))
    return "Still running from an earlier session: %s. To stop %s: /aftermath:undo" % (report.joined(names), "it" if len(found) == 1 else "them")


def record_process(store, leftover):
    session = leftover.session or "unknown"
    store.touch_session(session, None)
    store.record(session, None, "process", "", leftover.key, "added", None, leftover.describe())


def note_processes(store, session):
    from . import procs

    found = procs.leftovers(session, busy=store.busy())
    if found:
        with store:
            for process in found:
                record_process(store, process)
    return found


def stop(data):
    store, tracker = _open()
    session = data["session_id"]
    with store:
        tracker.settle(session, agent="")
        tracker.check_background(session)
    row = store.session(session)
    if row is None:
        return None
    fresh = [c for c in store.changes(session) if c.id > (row["notified"] or 0) and c.kind != "process"]
    if not fresh:
        return None
    with store:
        store.db.execute("UPDATE sessions SET notified=? WHERE id=?", (max(c.id for c in fresh), session))
    from . import report

    words = report.named(fresh)
    if not words or not paths.config()["notify"]:
        return None
    return {"systemMessage": "Changed outside your repo: %s. %s" % (words, _where_to_look())}


def _where_to_look():
    if os.environ.get("AFTERMATH_PANE"):  # set by hooks/pane.tsx when it is running
        return "To see or undo: /aftermath"
    return "See /aftermath:report, or undo with /aftermath:undo"


def subagent_stop(data):
    if data.get("agent_id"):
        store, tracker = _open()
        with store:
            tracker.settle(data["session_id"], agent=data["agent_id"])


def session_end(data):
    store, tracker = _open()
    session = data["session_id"]
    with store:
        tracker.settle(session, everything=True)
        store.db.execute("UPDATE sessions SET ended=? WHERE id=?", (time.time(), session))
    if store.session(session) is not None:
        note_processes(store, session)


_HANDLERS = {
    "PreToolUse": before_tool, "PostToolUse": after_tool, "PostToolUseFailure": after_tool, "SessionStart": session_start,
    "Stop": stop, "SubagentStop": subagent_stop, "SessionEnd": session_end,
}
