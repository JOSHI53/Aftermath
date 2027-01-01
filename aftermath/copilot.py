"""What is different about GitHub Copilot, so that the rest needs to know little of it.

Its command line, VS Code and its app share one runtime. That runtime sends hook
events in nearly the form Claude Code uses; translate() takes care of the rest.
Written against Copilot CLI 1.0.129.
"""

import glob
import json
import os
import re

from . import paths

SESSIONS = os.path.join(paths.COPILOT_DIR, "session-state")
TOOLS = {"bash": "Bash", "powershell": "PowerShell", "create": "Write", "edit": "Edit", "str_replace_editor": "Edit", "apply_patch": "Edit"}

_ENDED = re.compile(r"<shellId: \S+ completed with exit code (-?\d+)>\s*$")
_GOES_ON = re.compile(r"<command with shellId: \S+ is still running after ")
_PATCHED = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", re.M)


def translate(data):
    """A hook event from Copilot, in the form that Claude Code sends."""
    data, given = dict(data), data.get("tool_input")
    if data.get("tool_use_id"):  # some models number their calls from zero in every session
        data["tool_use_id"] = "%s:%s" % (data.get("session_id"), data["tool_use_id"])
    if data.get("agent_id"):
        # A sub-agent reports under an id of its own. What it changes belongs to the session it works for.
        data["session_id"] = _works_for(data["agent_id"], data.get("parent_agent_id") or data.get("session_id"))
        if data.get("hook_event_name") == "Stop":
            data["hook_event_name"] = "SubagentStop"
    tool = data.get("tool_name") or ""
    if tool in ("Bash", "PowerShell"):
        said = (data.get("tool_result") or {}).get("text_result_for_llm") or ""
        data["tool_input"] = dict(given, run_in_background=in_background(given, said))
        if data.get("hook_event_name") == "PostToolUse" and failed(said):
            data["hook_event_name"] = "PostToolUseFailure"
    elif tool in ("Edit", "Write"):
        data["tool_input"] = {"file_paths": edited(given)}
    elif "-" in tool:
        data["tool_name"] = connector(tool)
    return data


def in_background(given, said=""):
    """Does this shell command go on after the tool has answered?"""
    return given.get("mode") == "async" or bool(given.get("detach")) or bool(_GOES_ON.search(said))


def failed(said):
    ended = _ENDED.search(said)
    return bool(ended) and ended.group(1) != "0"


def edited(given):
    """The files an edit is about. GPT models send a whole patch, the others a path."""
    if isinstance(given, dict):
        given = given.get("path") or given.get("input") or given.get("patch") or ""
    return _PATCHED.findall(given) if "*** Begin Patch" in given else [given] if given else []


def connector(tool):
    """`my-tracker-create_issue` -> `mcp__my-tracker__create_issue`.

    Copilot puts a dash between server and tool, and both can have dashes of
    their own. So this looks for the part that is written like a tool.
    """
    from .hooks import _READS, _WRITES

    parts = tool.split("-")
    spelled = [i for i in range(1, len(parts)) if "_" in parts[i]]
    verbs = [i for i in range(1, len(parts)) if re.split(r"(?<=[a-z])(?=[A-Z])", parts[i])[0].lower() in _READS | _WRITES]
    at = spelled[-1] if spelled else verbs[0] if verbs else len(parts) - 1
    server = re.sub(r"[-_]mcp([-_]server)?$", "", "-".join(parts[:at]))
    return "mcp__%s__%s" % (server, "-".join(parts[at:]))


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------


def _works_for(agent, parent):
    """The session at the top, when sub-agents start sub-agents."""
    from .store import Store

    store = Store()
    with store:
        known = store.get("copilot_agents") or {}
        top = known.get(parent, parent)
        if known.get(agent) != top:
            known[agent] = top
            store.put("copilot_agents", dict(list(known.items())[-200:]))
    store.close()
    return top


def session_of(identifier, since=0):
    """The session a command belongs to, by the id in its environment.

    For a sub-agent's commands that id is a third one, which no hook ever
    mentions. Copilot notes it in the session's own folder.
    """
    if not identifier or not os.path.isdir(SESSIONS) or is_session(identifier):
        return identifier
    wanted = identifier.encode()
    for name in glob.glob(os.path.join(glob.escape(SESSIONS), "*", "events.jsonl")):
        try:
            if os.path.getmtime(name) >= since:
                with open(name, "rb") as handle:
                    if any(wanted in line for line in handle):
                        return os.path.basename(os.path.dirname(name))
        except OSError:
            continue
    return identifier


def is_session(identifier):
    return bool(identifier) and "/" not in identifier and os.path.isdir(os.path.join(SESSIONS, identifier))


def agent(session):
    """Who did it, in the words of a message."""
    return "Copilot" if is_session(session) else "Claude"
