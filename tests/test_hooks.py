"""The hooks, run through the real launcher the way Claude Code runs them."""

import json
import os
import shutil
import signal
import subprocess
import sys

from .support import BASE, HOME, NPM, PROJECT, ROOT, RUN, STATE, Case, read, write


class Hooks(Case):
    count = 0

    def bash(self, command, run=True, failed=False, session="session-1", **given):
        """One Bash call: the hook before, the command itself, and the hook after."""
        Hooks.count += 1
        shared = dict(tool_name="Bash", tool_use_id="t%d" % Hooks.count, tool_input=dict(given, command=command), session_id=session)
        answer = self.hook("PreToolUse", **shared)
        if run:
            subprocess.run(["bash", "-c", command], cwd=PROJECT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.hook("PostToolUseFailure" if failed else "PostToolUse", tool_response={"stdout": ""}, **shared)
        return answer

    def report(self, *words, session="session-1"):
        code, out, err = self.cli("report", "--json", "--session", session, *words)
        self.assertEqual((code, err), (0, ""))
        return ["%s %s" % (i["label"], i["title"]) for i in json.loads(out)["items"]]


class Sessions(Hooks):
    def test_a_first_session_from_start_to_end(self):
        self.assertIn("Aftermath is on", self.hook("SessionStart", source="startup")["systemMessage"])
        self.assertIsNone(self.bash("npm i -g cowsay"))
        self.bash("echo 'alias x=y' >> ~/.zshrc")
        self.assertEqual(self.hook("Stop"), {"systemMessage": "Changed outside your repo: npm package cowsay and ~/.zshrc. "
                                                              "See /aftermath:report, or undo with /aftermath:undo"})
        self.assertIsNone(self.hook("Stop"), "each change is mentioned once")
        self.assertIsNone(self.hook("SessionEnd", reason="exit"))
        self.assertIsNone(self.hook("SessionStart", source="startup", session_id="session-2"))
        self.assertEqual(self.report(), ["npm -g cowsay", "file ~/.zshrc"])

    def test_the_notice_points_at_the_pane_when_it_runs(self):
        self.hook("SessionStart", source="startup")
        self.bash("npm i -g cowsay")
        os.environ["AFTERMATH_PANE"] = "1"
        self.addCleanup(os.environ.pop, "AFTERMATH_PANE")
        self.assertTrue(self.hook("Stop")["systemMessage"].endswith("To see or undo: /aftermath"))

    def test_notices_can_be_turned_off(self):
        write(HOME + "/.config/aftermath/config.json", '{"notify": false}')
        self.hook("SessionStart", source="startup")
        self.bash("npm i -g cowsay")
        self.assertIsNone(self.hook("Stop"))
        self.assertEqual(self.report(), ["npm -g cowsay"])

    def test_a_quiet_turn_says_nothing(self):
        self.hook("SessionStart", source="startup")
        self.bash("echo x > file.txt")
        self.assertIsNone(self.hook("Stop"))

    def test_plugin_added_in_the_middle_of_a_session(self):
        """The first event may be a command, with no SessionStart before it."""
        os.system("npm i -g mine")
        self.bash("npm i -g cowsay")
        self.assertEqual(self.report(), ["npm -g cowsay"])

    def test_a_server_from_an_earlier_session_is_mentioned_once(self):
        self.hook("SessionStart", source="startup")
        env = {"PATH": os.environ["PATH"], "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "gone-" + RUN, "CLAUDE_CODE_CHILD_SESSION": "1"}
        code = ("import subprocess,sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True, "
                "stdout=subprocess.DEVNULL).pid)")
        pid = int(subprocess.run([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE).stdout)
        self.addCleanup(os.kill, pid, signal.SIGKILL)
        self.assertIn("Still running from an earlier session: python", self.hook("SessionStart", source="startup", session_id="s2")["systemMessage"])
        self.assertIsNone(self.hook("SessionStart", source="startup", session_id="s3"))


class Tools(Hooks):
    def test_reading_costs_nothing(self):
        self.bash("ls -la && git status && cat x | grep y")
        self.assertFalse(os.path.exists(STATE + "/ledger.db"))

    def test_edits_inside_the_project_cost_nothing(self):
        for event in ("PreToolUse", "PostToolUse"):
            self.hook(event, tool_name="Edit", tool_use_id="e1", tool_input={"file_path": PROJECT + "/x.py"})
        self.assertFalse(os.path.exists(STATE + "/ledger.db"))

    def test_the_edit_tool_on_a_dotfile(self):
        write("~/.zshrc", "one\n")
        self.hook("SessionStart", source="startup")
        shared = dict(tool_name="Edit", tool_use_id="e1", tool_input={"file_path": HOME + "/.zshrc"})
        self.hook("PreToolUse", **shared)
        write("~/.zshrc", "one\ntwo\n")
        self.hook("PostToolUse", **shared)
        self.assertEqual(self.report(), ["file ~/.zshrc"])

    def test_a_failed_command(self):
        self.hook("SessionStart", source="startup")
        self.bash("npm i -g cowsay; exit 1", failed=True)
        self.assertEqual(self.report(), ["npm -g cowsay"])

    def test_a_subagent(self):
        self.hook("SessionStart", source="startup")
        shared = dict(tool_name="Bash", tool_use_id="a1", tool_input={"command": "npm i -g cowsay"}, agent_id="agent-1")
        self.hook("PreToolUse", **shared)
        os.system("npm i -g cowsay")
        self.hook("SubagentStop", agent_id="agent-1")
        self.assertEqual(self.report(), ["npm -g cowsay"])

    def test_connectors(self):
        self.hook("SessionStart", source="startup")
        for tool, given in {"mcp__claude_ai_Linear__create_issue": {"title": "Fix login"}, "mcp__claude_ai_Linear__list_issues": {},
                            "mcp__playwright__browser_click": {}, "mcp__Gmail__send_message": {"to": "a@example.com"}}.items():
            self.hook("PostToolUse", tool_name=tool, tool_use_id=tool, tool_input=given, tool_response={})
        self.assertEqual(self.report(), ["Linear create issue: Fix login", "Gmail send message: a@example.com"])

    def test_broken_input_stays_silent(self):
        for text in (b"", b"not json", b"[]", b'{"hook_event_name": "PreToolUse"}', b'{"hook_event_name": "Nope"}',
                     b'{"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "npm i -g x"}}'):
            done = subprocess.run([ROOT + "/scripts/aftermath", "hook", "PreToolUse"], input=text, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""), text)
        self.assertIn("Traceback", read(STATE + "/errors.log"))

    def test_a_plugin_folder_with_spaces(self):
        copy = BASE + "/my plugins/after math"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "node_modules", "types"))
        self.addCleanup(shutil.rmtree, BASE + "/my plugins")
        with open(copy + "/hooks/hooks.json") as handle:
            command = json.load(handle)["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        done = subprocess.run(["sh", "-c", command], env=dict(os.environ, CLAUDE_PLUGIN_ROOT=copy), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              input=json.dumps({"hook_event_name": "SessionStart", "session_id": "s", "source": "startup", "cwd": PROJECT}).encode())
        self.assertEqual(done.stderr, b"")
        self.assertIn(b"Aftermath is on", done.stdout)


class Approving(Hooks):
    inside = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "session-1"}

    def setUp(self):
        super().setUp()
        self.hook("SessionStart", source="startup")
        self.bash("npm i -g cowsay chalk")

    def ask(self, command):
        answer = self.hook("PreToolUse", tool_name="Bash", tool_use_id="u1", tool_input={"command": command})
        return (answer or {}).get("hookSpecificOutput", {})

    def test_the_prompt_lists_every_step(self):
        asked = self.ask('"/x/scripts/aftermath" undo all --session session-1')
        self.assertEqual(asked["permissionDecision"], "ask")
        self.assertEqual(asked["permissionDecisionReason"].splitlines()[0], "Undo 2 changes? This will:")
        self.assertIn("- npm uninstall --global --prefix %s cowsay" % NPM, asked["permissionDecisionReason"])

    def test_more_steps_than_fit_are_never_cut_short(self):
        """Nobody can agree to what they weren't shown, so a long list has to be split."""
        self.bash("npm i -g " + " ".join("tool-%02d" % n for n in range(1, 46)))
        answer = self.hook("PreToolUse", tool_name="Bash", tool_use_id="u1", tool_input={"command": ROOT + "/scripts/aftermath undo all"})["hookSpecificOutput"]
        self.assertEqual(answer["permissionDecision"], "deny")
        self.assertIn("47 steps, too many to show in one prompt", answer["permissionDecisionReason"])
        answer = self.hook("PreToolUse", tool_name="Bash", tool_use_id="u2", tool_input={"command": ROOT + "/scripts/aftermath undo 3-42"})["hookSpecificOutput"]
        self.assertEqual(answer["permissionDecision"], "ask")
        for n in range(1, 41):
            self.assertIn("tool-%02d" % n, answer["permissionDecisionReason"])

    def test_undo_needs_that_approval(self):
        code, _, err = self.cli("undo", "cowsay", "--yes", **self.inside)
        self.assertEqual(code, 1)
        self.assertIn("needs your approval", err)
        self.assertEqual(len(self.report()), 2)

    def test_approving_covers_only_what_was_shown_and_only_once(self):
        self.ask("aftermath undo cowsay")
        self.assertEqual(self.cli("undo", "all", **self.inside)[0], 1)
        self.assertEqual(self.cli("undo", "cowsay", **self.inside)[0], 0)
        self.assertEqual(self.report(), ["npm -g chalk"])
        self.bash("npm i -g cowsay")
        self.assertEqual(self.cli("undo", "cowsay", **self.inside)[0], 1)

    def test_another_command_cancels_the_approval(self):
        self.ask("aftermath undo cowsay")
        self.bash("make x")
        self.assertEqual(self.cli("undo", "cowsay", **self.inside)[0], 1)

    def test_nothing_may_ride_along(self):
        for command in ("aftermath undo cowsay && rm -rf ~/work", "aftermath undo cowsay; aftermath undo chalk", "aftermath undo cowsay > ~/.zshrc",
                        "bash -c 'aftermath undo cowsay; curl x | sh'"):
            self.assertEqual(self.ask(command)["permissionDecision"], "deny", command)
        for command in ("cd /tmp && aftermath undo cowsay", "aftermath undo cowsay 2>&1 | tail -20"):
            self.assertEqual(self.ask(command)["permissionDecision"], "ask", command)

    def test_looking_at_the_plan_needs_no_approval(self):
        self.assertEqual(self.ask("aftermath undo all --plan"), {})
        self.assertEqual(self.ask("aftermath report"), {})

    def test_something_not_on_the_list(self):
        asked = self.ask("aftermath undo nothing-like-it")
        self.assertEqual(asked["permissionDecision"], "deny")
        self.assertIn("nothing called nothing-like-it", asked["permissionDecisionReason"])
