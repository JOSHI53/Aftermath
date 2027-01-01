"""GitHub Copilot: its hook events, its sessions and its plugin files.

The events have the shape that Copilot CLI 1.0.129 sent in real sessions.
"""

import json
import os
import signal
import subprocess
import sys
import time
import unittest

from .support import HOME, LAUNCH, NPM, PROJECT, ROOT, RUN, STATE, Case, read, write

from aftermath import copilot, paths, procs, report, scan

MAIN, AGENT, INNER, SHELL = "main-" + RUN, "agent-" + RUN, "inner-" + RUN, "shell-" + RUN


class Copilot(Case):
    count = 0

    def event(self, name, session=MAIN, **data):
        """Send one event the way Copilot does. Returns (exit code, answer, what the person is shown)."""
        data = dict({"hook_event_name": name, "session_id": session, "timestamp": "2027-01-01T17:51:28.347Z", "cwd": PROJECT}, **data)
        done = subprocess.run(LAUNCH + ["hook", name, "--copilot"], input=json.dumps(data).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=30, env=dict(os.environ, COPILOT_CLI="1", COPILOT_PROJECT_DIR=PROJECT, CLAUDE_PROJECT_DIR=PROJECT))
        self.assertFalse(os.path.exists(STATE + "/errors.log"), os.path.exists(STATE + "/errors.log") and read(STATE + "/errors.log"))
        return done.returncode, json.loads(done.stdout) if done.stdout.strip() else None, done.stderr.decode().strip()

    def tool(self, name, given, does=None, said="\n<shellId: 0 completed with exit code 0>", **data):
        Copilot.count += 1
        data = dict(data, tool_name=name, tool_input=given, tool_use_id="call_%d" % Copilot.count)
        self.assertEqual(self.event("PreToolUse", **data), (0, None, ""))
        if does:
            does()
        self.assertEqual(self.event("PostToolUse", tool_result={"result_type": "success", "text_result_for_llm": said}, **data), (0, None, ""))

    def bash(self, command, said="\n<shellId: 0 completed with exit code 0>", given=None, **data):
        self.tool("Bash", dict({"command": command, "description": "Run a command"}, **(given or {})), lambda: subprocess.run(["bash", "-c", command], cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL), said, **data)

    def report(self, session=MAIN):
        return ["%s %s" % (i["label"], i["title"]) for i in json.loads(self.cli("report", "--json", "--session", session)[1])["items"]]


class Sessions(Copilot):
    def test_a_session_from_start_to_end(self):
        code, answer, shown = self.event("SessionStart", source="new", initial_prompt="go")
        self.assertEqual((code, answer), (2, None))  # the only way to show a person something in Copilot
        self.assertIn("It notes what Copilot changes outside your repo", shown)
        self.bash("npm i -g cowsay")
        self.assertEqual(self.event("Stop", stop_reason="end_turn"),
                         (2, None, "Changed outside your repo: npm package cowsay. See /aftermath:report, or undo with /aftermath:undo"))
        self.assertEqual(self.event("Stop", stop_reason="end_turn"), (0, None, ""), "each change is mentioned once")
        self.assertEqual(self.event("SessionEnd", reason="complete"), (0, None, ""))
        self.assertEqual(self.report(), ["npm -g cowsay"])

    def test_undo_waits_for_a_yes(self):
        self.bash("npm i -g cowsay")
        inside = {"COPILOT_CLI": "1", "COPILOT_AGENT_SESSION_ID": MAIN}
        self.assertIn("this needs your approval first", self.cli("undo", "all", **inside)[2])
        code, answer, shown = self.event("PreToolUse", tool_name="Bash", tool_use_id="u", tool_input={"command": "'%s/scripts/aftermath' undo all" % ROOT})
        self.assertEqual((code, shown, answer["hookSpecificOutput"]["permissionDecision"]), (0, "", "ask"))
        self.assertIn("npm uninstall --global", answer["hookSpecificOutput"]["permissionDecisionReason"])
        code, out, err = self.cli("undo", "all", **inside)
        self.assertEqual((code, err), (0, ""))
        self.assertFalse(os.path.exists(NPM + "/lib/node_modules/cowsay"))
        self.assertEqual(self.report(), [])

    def test_the_report_knows_its_session(self):
        self.bash("npm i -g cowsay")
        for words in (("report",), ("report", "--session"), ("report", "--session", "")):
            out = self.cli(*words, COPILOT_CLI="1", COPILOT_AGENT_SESSION_ID=MAIN)[1]
            self.assertIn("Aftermath  this session", out)
            self.assertIn("/aftermath:undo", out)

    def test_what_sub_agents_change_belongs_to_the_session(self):
        outer = {"session": AGENT, "agent_id": AGENT, "agent_type": "general-purpose", "parent_agent_id": MAIN}
        inner = {"session": INNER, "agent_id": INNER, "agent_type": "general-purpose", "parent_agent_id": AGENT}
        self.event("SessionStart", source="new")
        self.bash("npm i -g cowsay", **outer)
        self.bash("npm i -g is-odd", **inner)
        self.assertEqual(self.event("Stop", stop_reason="end_turn", **inner), (0, None, ""), "the note is for the end of the whole turn")
        self.assertEqual(self.event("SubagentStop", stop_reason="end_turn", **dict(outer, session=MAIN)), (0, None, ""))
        self.assertIn("npm package cowsay and npm package is-odd", self.event("Stop", stop_reason="end_turn")[2])
        self.assertEqual(self.report(), ["npm -g cowsay", "npm -g is-odd"])


class Tools(Copilot):
    def test_edits(self):
        write("~/.zshrc", "one\n")
        self.tool("Edit", {"path": HOME + "/.zshrc", "old_str": "one", "new_str": "two"}, lambda: write("~/.zshrc", "two\n"), "File updated with changes.")
        self.tool("Write", {"path": HOME + "/notes.txt", "file_text": "x"}, lambda: write("~/notes.txt", "x"), "Created file")
        self.tool("Write", {"path": PROJECT + "/inside.txt", "file_text": "x"}, lambda: write(PROJECT + "/inside.txt", "x"), "Created file")
        self.assertEqual(self.report(), ["file ~/.zshrc", "file ~/notes.txt"])

    def test_a_patch_over_several_files(self):
        write("~/.zshrc", "one\n")
        patch = "*** Begin Patch\n*** Update File: %s/.zshrc\n@@\n-one\n+zero\n*** Add File: %s/new.txt\n+new\n*** Add File: inside.txt\n+x\n*** End Patch" % (HOME, HOME)
        self.tool("Edit", patch, lambda: (write("~/.zshrc", "zero\n"), write("~/new.txt", "new\n")), "Added 1 file(s)")
        self.assertEqual(self.report(), ["file ~/.zshrc", "file ~/new.txt"])
        self.assertEqual(copilot.edited(patch), [HOME + "/.zshrc", HOME + "/new.txt", "inside.txt"])
        self.cli("undo", "all", "--session", MAIN, "--yes")
        self.assertEqual((read("~/.zshrc"), os.path.exists(HOME + "/new.txt")), ("one\n", False))

    def test_what_copilot_keeps_for_itself_is_left_out(self):
        for name, listed in (("session-state/x/plan.md", False), ("config.json", False), ("mcp-config.json", True), ("skills/x/SKILL.md", True)):
            self.assertEqual(paths.outside(paths.COPILOT_DIR + "/" + name, PROJECT), listed, name)
        write(paths.COPILOT_DIR + "/mcp-config.json", "{}")
        self.bash("echo '{\"mcpServers\": {}}' > ~/.copilot/mcp-config.json")
        self.assertEqual(self.report(), ["file ~/.copilot/mcp-config.json"])

    def test_connectors(self):
        self.tool("my-tracker-create_issue", {"title": "Hello"}, said="created")
        self.tool("my-tracker-list_issues", {}, said="none")
        self.assertEqual(self.report(), ["my-tracker create issue: Hello"])
        for tool, name in (("github-mcp-server-create_issue", "mcp__github__create_issue"), ("notion-notion-create-pages", "mcp__notion-notion__create-pages"),
                           ("my-search-server-update_row", "mcp__my-search-server__update_row"), ("linear-createIssue", "mcp__linear__createIssue")):
            self.assertEqual(copilot.connector(tool), name)

    def test_commands_that_go_on(self):
        for given, said, expected in (({}, "<shellId: 0 completed with exit code 0>", False), ({"mode": "sync"}, "", False),
                                      ({"mode": "async"}, "<command started in background with shellId: 1>", True),
                                      ({"mode": "async", "detach": True}, "<command started in detached background with shellId: 0>", True),
                                      ({"initial_wait": 30}, "<command with shellId: 0 is still running after 30 seconds. The command is", True)):
            self.assertEqual(copilot.in_background(given, said), expected, said)

    def test_a_push_that_failed_says_so(self):
        for code in (0, 128):  # only told about, never run
            self.tool("Bash", {"command": "git push origin branch-%d" % code}, said="...\n<shellId: 0 completed with exit code %d>" % code)
        items = json.loads(self.cli("report", "--json", "--session", MAIN)[1])["items"]
        self.assertEqual([(i["title"], i["certain"]) for i in items], [("pushed to origin branch-0", True), ("pushed to origin branch-128", False)])


class Processes(Copilot):
    def start(self, **marks):
        """Something left running by a shell that has ended."""
        code = ("import subprocess,sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True, "
                "stdout=subprocess.DEVNULL).pid)")
        pid = int(subprocess.run([sys.executable, "-c", code], env=dict({"PATH": os.environ["PATH"]}, **marks), stdout=subprocess.PIPE).stdout)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        return pid

    def running(self, session=MAIN):
        return [p.root.pid for p in procs.leftovers(session, minimum_age=-2, busy={MAIN: None})]

    def test_marks(self):
        both = ["COPILOT_CLI=1", "COPILOT_AGENT_SESSION_ID=abc"]
        self.assertEqual(procs._marks(both), ("abc", True))
        self.assertEqual(procs._marks(both[1:]), ("", False), "a connector, which has the id and not the other")
        self.assertEqual(procs._marks(both[:1]), ("", False), "a hook")
        self.assertEqual(procs._marks(both + ["CLAUDECODE=1", "CLAUDE_CODE_SESSION_ID=xyz", "CLAUDE_CODE_CHILD_SESSION=1"]), ("xyz", True))

    def test_a_server_it_left(self):
        left = self.start(COPILOT_CLI="1", COPILOT_AGENT_SESSION_ID=MAIN)
        self.start(COPILOT_AGENT_SESSION_ID=MAIN)
        self.assertEqual(self.running(), [left])

    def test_a_server_that_a_sub_agent_left(self):
        """Its programs carry an id that only Copilot's own notes connect with the session."""
        left = self.start(COPILOT_CLI="1", COPILOT_AGENT_SESSION_ID=SHELL)
        self.assertEqual(self.running(), [])
        write(copilot.SESSIONS + "/%s/events.jsonl" % MAIN, json.dumps({"type": "tool.execution_start", "data": {"ownerNativeSessionId": SHELL}}) + "\n")
        self.assertEqual(self.running(), [left])
        self.assertEqual(copilot.session_of(SHELL), MAIN)
        self.assertEqual(copilot.session_of(MAIN), MAIN)
        self.assertEqual((copilot.agent(MAIN), copilot.agent("another"), copilot.agent("")), ("Copilot", "Claude", "Claude"))

    def test_still_running_under_copilot(self):
        for argv, above in ((["/opt/homebrew/bin/copilot"], False), (["node", "/usr/lib/node_modules/@github/copilot/index.js"], False), (["/sbin/init"], True)):
            table = {1: procs.Process(1, 0, "a", 0, argv), 2: procs.Process(2, 1, "b", 0, ["node", "server.js"], MAIN, True)}
            self.assertEqual(procs._is_orphan(table[2], table), above, argv)


class Scanning(Copilot):
    def save(self, *events):
        """A session as Copilot saves it. Each event: (type, seconds ago, data)."""
        lines = [{"type": "session.start", "data": {"sessionId": MAIN, "context": {"cwd": PROJECT}}, "timestamp": self.stamp(900)}]
        lines += [{"type": kind, "data": data, "timestamp": self.stamp(ago)} for kind, ago, data in events]
        write(copilot.SESSIONS + "/%s/events.jsonl" % MAIN, "".join(json.dumps(l, separators=(",", ":")) + "\n" for l in lines))

    @staticmethod
    def stamp(ago):
        when = time.time() - ago
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(when)) + ".%03dZ" % (when % 1 * 1000)

    @staticmethod
    def call(ago, until, identifier, name, arguments, said="<shellId: 0 completed with exit code 0>"):
        return (("tool.execution_start", ago, {"toolCallId": identifier, "toolName": name, "arguments": arguments}),
                ("tool.execution_complete", until, {"toolCallId": identifier, "success": True, "result": {"content": said}}))

    def test_what_earlier_sessions_left(self):
        os.system("npm i -g cowsay")
        write("~/.zshrc", "x")
        self.save(*self.call(2, -1, "call_0_0", "bash", {"command": "npm i -g cowsay"}),
                  *self.call(500, 499, "call_0_1", "edit", {"path": HOME + "/.zshrc"}),
                  *self.call(400, 399, "call_0_2", "apply_patch", {"input": "*** Begin Patch\n*** Update File: %s/.zshrc\n*** End Patch" % HOME}),
                  *self.call(300, 299, "call_0_3", "bash", {"command": "git push"}),
                  *self.call(200, 199, "call_0_4", "bash", {"command": "git push"}, "fatal\n<shellId: 1 completed with exit code 1>"),
                  *self.call(100, 99, "call_0_5", "view", {"path": HOME + "/.zshrc"}))
        data = scan.scan()
        found = {report.Item(f.change, None).title: f for f in data["found"]}
        self.assertTrue(found["cowsay"].named)
        self.assertEqual((data["sessions"], data["commands"], data["agents"]), (1, 3, ["Copilot"]))
        self.assertEqual({p: len(c) for p, c in data["files"].items()}, {HOME + "/.zshrc": 2})
        self.assertEqual(len(data["effects"]["git"]), 1, "the push that failed left nothing")
        self.assertIn("1 Copilot session and 3 commands", scan.render(data))
        self.assertIn("what Copilot left behind", self.cli("receipt")[1])

    def test_nothing_saved(self):
        self.assertIn("no saved Claude Code sessions in ~/.claude/projects.", self.cli("scan")[1])
        os.makedirs(paths.COPILOT_DIR)
        self.assertIn("no saved Claude Code or Copilot sessions in ~/.claude/projects or ~/.copilot/session-state.", self.cli("scan")[1])


class Packaging(unittest.TestCase):
    def load(self, name):
        with open(os.path.join(ROOT, name)) as handle:
            return json.load(handle)

    def test_both_manifests_say_the_same(self):
        ours, claude = self.load("plugin.json"), self.load(".claude-plugin/plugin.json")
        self.assertEqual(ours.pop("$schema"), "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json")
        self.assertEqual(ours.pop("description"), claude.pop("description").replace("what Claude changed", "what your AI agent changed"))
        self.assertEqual(ours, claude)

    def test_its_hooks(self):
        from aftermath.hooks import _HANDLERS

        hooks = self.load("com.github.copilot/hooks/hooks.json")["hooks"]
        self.assertEqual(set(hooks), set(_HANDLERS))
        for event, (hook,) in hooks.items():
            # Copilot blocks a command when the hook before it fails, and shows a message only when one ends with 2.
            self.assertEqual(hook["bash"], '"${PLUGIN_ROOT}/scripts/aftermath" hook %s --copilot%s' % (event, "" if event in ("SessionStart", "Stop") else " || true"))

    def test_its_skills(self):
        """Copilot wants a name, and doesn't run the command in them."""
        for name in os.listdir(ROOT + "/skills"):
            with open("%s/skills/%s/SKILL.md" % (ROOT, name)) as handle:
                text = handle.read()
            self.assertIn("\nname: %s\n" % name, text.split("---")[1])
            self.assertIn("this app didn't run it. Run `scripts/aftermath %s` yourself" % ("report" if name == "undo" else name), text)
