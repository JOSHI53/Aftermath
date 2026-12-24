"""The `aftermath` command."""

import json
import os
import pty
import re
import select
import subprocess
import time

from .support import LAUNCH, NPM, PROJECT, STATE, Case, Session, tools_run, write


class Reporting(Case):
    def test_an_empty_report(self):
        self.assertEqual(self.cli()[:2], (0, "Aftermath  all sessions\n\nNothing outside the repo has changed.\n"))

    def test_the_report(self):
        write("~/.zshrc", "one\n")
        s = Session()
        s.run("brew install jq")
        s.run("echo 'export TOKEN=abc123' >> ~/.zshrc")
        s.run("git push origin main")
        code, out, err = self.cli("report", "--session", "session-1")
        self.assertEqual((code, err), (0, ""))
        for line in (r"#1  Homebrew  jq +1\.0, \+ 1 dependency  \d+ KB  brew install jq", r"#\d  file +~/\.zshrc +\+1 -0 lines", r"git: pushed to origin main",
                     r"2 changes can be undone, freeing about \d+ KB: aftermath undo"):
            self.assertRegex(out, line)
        self.assertNotIn("abc123", out)
        self.assertNotIn("\033", out)

    def test_colour_only_in_a_terminal(self):
        env = dict(os.environ, FORCE_COLOR="1")
        del env["NO_COLOR"]
        done = subprocess.run(LAUNCH, stdout=subprocess.PIPE, env=env)
        self.assertIn(b"\033[1m", done.stdout)

    def test_inside_claude_it_shows_that_session(self):
        Session("one").run("npm i -g cowsay")
        Session("two").run("npm i -g chalk")
        out = self.cli(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="two")[1]
        self.assertIn("chalk", out)
        self.assertNotIn("cowsay", out)
        self.assertIn("1 change from other sessions: /aftermath:report --all", out)
        out = self.cli("--all", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="two")[1]
        self.assertIn("cowsay", out)

    def test_changes_i_undid_myself_drop_off(self):
        Session().run("npm i -g cowsay")
        os.system("npm rm -g cowsay")
        self.assertIn("Nothing outside the repo has changed", self.cli()[1])

    def test_showing_one_change(self):
        write("~/.zshrc", "one\n")
        Session().run("echo 'export API_KEY=abc123 # x' >> ~/.zshrc")
        out = self.cli("show", "1")[1]
        self.assertIn("+export API_KEY=***", out)
        self.assertIn("restore ~/.zshrc as it was", out)
        self.assertNotIn("abc123", out)

    def test_keeping_something(self):
        s = Session()
        s.run("brew install jq")
        self.assertEqual(self.cli("keep", "jq")[:2], (0, "Keeping 1 change. Aftermath won't list it again.\n"))
        self.assertIn("Nothing outside the repo has changed", self.cli()[1])

    def test_unknown_words(self):
        code, out, err = self.cli("frobnicate")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no command called frobnicate", err)
        self.assertEqual(self.cli("--help")[0], 0)
        self.assertRegex(self.cli("--version")[1], r"^aftermath \d+\.\d+\.\d+\n$")


class Undoing(Case):
    def setUp(self):
        super().setUp()
        self.session = Session()
        self.session.run("npm i -g cowsay chalk")

    def test_the_plan_changes_nothing(self):
        code, out, _ = self.cli("undo", "all", "--plan")
        self.assertEqual(code, 0)
        self.assertIn("npm uninstall --global --prefix %s cowsay" % NPM, out)
        self.assertEqual(len(self.session.changes()), 2)

    def test_without_a_terminal_it_needs_yes(self):
        code, _, err = self.cli("undo", "all")
        self.assertEqual((code, len(self.session.changes())), (1, 2))
        self.assertIn("--yes", err)
        code, out, _ = self.cli("undo", "all", "--yes")
        self.assertEqual((code, self.session.changes()), (0, []))
        self.assertIn("Undone: 2.", out)

    def test_json(self):
        plan = json.loads(self.cli("undo", "cowsay", "--plan", "--json")[1])["changes"][0]
        self.assertEqual((plan["title"], plan["possible"]), ("cowsay", True))
        self.assertEqual(json.loads(self.cli("undo", "nope", "--json")[1]), {"error": "nothing called nope is on the list"})
        self.assertEqual(json.loads(self.cli("undo", "cowsay", "--yes", "--json")[1])["done"], [{"id": plan["id"], "title": "cowsay"}])

    def terminal(self, *words, answers=()):
        """Run it in a real terminal, answering each question as it appears."""
        main, other = pty.openpty()
        process = subprocess.Popen(LAUNCH + list(words), stdin=other, stdout=other, stderr=other, close_fds=True)
        os.close(other)
        text, answers, deadline = "", list(answers), time.time() + 20
        while time.time() < deadline:
            if select.select([main], [], [], 0.1)[0]:
                try:
                    data = os.read(main, 4096)
                except OSError:
                    break
                if not data:
                    break
                text += data.decode("utf-8", "replace")
                if answers and re.search(r"(\] |cancel: )$", text):
                    os.write(main, (answers.pop(0) + "\n").encode())
            elif process.poll() is not None:
                break
        os.close(main)
        return process.wait(5), text.replace("\r\n", "\n")

    def test_answering_no_in_a_terminal(self):
        code, text = self.terminal("undo", "cowsay", answers=["n"])
        self.assertEqual((code, len(self.session.changes())), (0, 2))
        self.assertIn("Go ahead? [y/N]", text)
        self.assertIn("Nothing was changed.", text)

    def test_picking_from_the_list_in_a_terminal(self):
        first = self.session.store.changes()[0]
        code, text = self.terminal("undo", answers=[str(first.id), "y"])
        self.assertEqual(code, 0)
        self.assertIn("pick what to undo", text)
        self.assertEqual(len(self.session.changes()), 1)
        self.assertNotIn(first.id, [c.id for c in self.session.store.changes()])

    def test_yes_skips_the_question_in_a_terminal(self):
        code, text = self.terminal("undo", "all", "--yes")
        self.assertEqual((code, self.session.changes()), (0, []))
        self.assertNotIn("Go ahead?", text)


class Others(Case):
    def test_running_any_command(self):
        code, out, err = self.cli("run", "npm i -g cowsay; echo done; exit 3")
        self.assertEqual((code, out), (3, "done\n"))
        self.assertIn("what that command changed", err)
        self.assertIn("cowsay", err)
        self.cli("undo", "cowsay", "--yes")
        self.assertEqual(os.listdir(NPM + "/lib/node_modules"), [])

    def test_undoing_only_what_was_run(self):
        Session().run("npm i -g chalk")
        self.assertIn("aftermath undo last", self.cli("run", "npm i -g cowsay; echo x > ~/new.txt")[2])
        self.assertIn("Undone: 2.", self.cli("undo", "last", "--yes")[1])
        self.assertEqual(os.listdir(NPM + "/lib/node_modules"), ["chalk"])

    def test_running_inside_claude(self):
        """There it belongs to the session, so that one list has everything."""
        Session("s9").run("npm i -g chalk")
        err = self.cli("run", "npm i -g cowsay", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s9")[2]
        self.assertIn("cowsay", err)
        self.assertNotIn("chalk", err)
        self.assertIn("/aftermath:undo", err)
        out = self.cli("report", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s9")[1]
        self.assertRegex(out, r"(?s)this session.*chalk.*cowsay")

    def test_what_may_be_yours_after_a_run(self):
        write("~/.zshrc", "one\n")
        write(PROJECT + "/setup.sh", "echo two >> ~/.zshrc\n")
        self.cli("run", "sh setup.sh")
        self.assertIn("may be yours (only its timing ties it to that command)", self.cli("undo", "last", "--plan")[1])
        self.assertIn("only the timing ties these to that command", self.cli("undo", "all", "--plan")[2])

    def test_running_a_command_word_by_word(self):
        self.cli("run", "--", "npm", "i", "-g", "a b")
        self.assertIn("npm i -g a b", tools_run())

    def test_the_doctor(self):
        Session()
        code, out, _ = self.cli("doctor")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"hooks +last ran \d+s ago")
        self.assertRegex(out, r"watching +Homebrew, .*npm -g")
        self.assertRegex(out, r"speed +adds \d+ ms to a command that only reads, \d+ ms before and \d+ ms after")
        self.assertRegex(out, r"errors +none")

    def test_deleting_everything(self):
        Session().run("npm i -g cowsay")
        self.assertEqual(self.cli("purge")[0], 1)
        self.assertTrue(os.path.exists(STATE))
        self.assertEqual(self.cli("purge", "--yes")[:2], (0, "Deleted.\n"))
        self.assertFalse(os.path.exists(STATE))

    def test_claude_cannot_delete_the_history(self):
        Session()
        self.assertEqual(self.cli("purge", "--yes", CLAUDECODE="1")[0], 1)
        self.assertTrue(os.path.exists(STATE))
