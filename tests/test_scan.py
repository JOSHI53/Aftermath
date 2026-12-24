"""Looking back through saved sessions, and the receipt."""

import json
import os
import re
import time
from unittest import mock

from .support import BREW, HOME, NPM, PROJECT, Case, write

from aftermath import paths, receipt, report, scan


def stamp(when):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(when)) + ".%03dZ" % (when % 1 * 1000)


class Transcripts(Case):
    """Writes transcripts in Claude Code's format."""

    def setUp(self):
        super().setUp()
        self.lines, self.count = [], 0

    def call(self, command, start, end=None, tool="Bash", session="s1", cwd=PROJECT, error=False, **given):
        self.count += 1
        identifier = "toolu_%d" % self.count
        given = dict(given, **({"command": command} if tool == "Bash" else {"file_path": command}))
        self.lines.append({"type": "assistant", "timestamp": stamp(start), "sessionId": session, "cwd": cwd, "message": {
            "role": "assistant", "content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": identifier, "name": tool, "input": given}]}})
        if end is not None:
            self.lines.append({"type": "user", "timestamp": stamp(end), "sessionId": session, "cwd": cwd, "message": {
                "role": "user", "content": [{"tool_use_id": identifier, "type": "tool_result", "content": "done", "is_error": error}]}})

    def ran(self, command, said=None):
        """Run a command now, and note down that Claude ran it, or `said` in its place."""
        start = time.time()
        os.system(command)
        self.call(said or command, start - 1, time.time())

    def save(self, name="-code-app/s1.jsonl"):
        write(paths.CLAUDE_DIR + "/projects/" + name, "".join(json.dumps(l, separators=(",", ":")) + "\n" for l in self.lines))

    def found(self):
        self.save()
        found = {report.Item(f.change, None).title: f for f in scan.scan()["found"]}
        found.pop("~/code", None)  # the project itself is just as new
        return found


class Finding(Transcripts):
    def test_a_named_install(self):
        self.ran("brew install jq")
        found = self.found()
        self.assertEqual(list(found), ["jq"])
        self.assertTrue(found["jq"].named)
        self.assertEqual([d.name for d in found["jq"].dependencies], ["oniguruma"])

    def test_an_install_inside_a_script(self):
        self.ran("npm i -g cowsay", "./setup.sh")
        self.assertFalse(self.found()["cowsay"].named)

    def test_a_folder_i_made_meanwhile(self):
        """On a Mac, `scan` also looks at new folders at the top of the home folder."""
        with mock.patch.object(paths, "MAC", True):
            for command in ("npm i -g cowsay", "npm install", "git pull", "npm test"):
                self.ran("npm i -g cowsay; mkdir -p ~/mine", command)
                self.assertNotIn("~/mine", self.found(), command)
            self.ran("mkdir ~/theirs", "./install.sh")
            self.assertIn("~/theirs", self.found())

    def test_installs_outside_any_command_are_mine(self):
        now = time.time()
        os.system("npm i -g cowsay")
        self.call("brew install jq", now - 500, now - 400)
        self.call("npm test", now + 100, now + 110)
        self.assertEqual(self.found(), {})

    def test_the_commands_of_a_package_are_part_of_it(self):
        site = "~/.local/lib/python3.12/site-packages/fonttools-4.69.1.dist-info"
        now = time.time()
        for command in ("ttx", "pyftsubset", "other"):
            write("~/.local/bin/" + command, "x")
        write(site + "/METADATA", "Name: fonttools\nVersion: 4.69.1\n")
        write(site + "/RECORD", "../../../bin/ttx,sha256=x,900\n../../../bin/pyftsubset,sha256=x,900\nfontTools/__init__.py,sha256=x,30000\n")
        self.call("./setup.sh", now - 1, time.time())
        self.assertEqual(sorted(self.found()), ["fonttools", "~/.local/bin/other"])

    def test_a_command_that_cannot_install_is_not_blamed(self):
        for command in ("sleep 5", "npm test", "git commit -m 'install things'"):
            self.ran("npm i -g cowsay", command)
        self.assertEqual(self.found(), {})

    def test_an_install_in_the_background(self):
        now = time.time()
        os.system("npm i -g cowsay")
        self.call("npm i -g cowsay", now - 60, now - 59.5, run_in_background=True)
        self.assertEqual(list(self.found()), ["cowsay"])

    def test_edited_files(self):
        now = time.time()
        write("~/.zshrc", "x")
        write("~/.gitconfig", "x")
        write(PROJECT + "/x", "x")
        self.call("echo x >> ~/.zshrc", now - 5, now - 4)
        self.call("cat ~/.gitconfig", now - 3, now - 2)
        self.call(HOME + "/.gitconfig", now - 2, now - 1, tool="Edit")
        self.call(PROJECT + "/x", now - 2, now - 1, tool="Edit")
        self.call("echo x >> ~/.profile", now - 1, now, error=True)
        self.save()
        self.assertEqual({paths.tilde(p): len(c) for p, c in scan.scan()["files"].items()}, {"~/.zshrc": 1, "~/.gitconfig": 1})

    def test_repeated_entries_count_once(self):
        now = time.time()
        self.call("git push", now - 5, now - 4)
        self.save("-code-app/s1.jsonl")
        self.save("-code-app/s1-fork.jsonl")
        data = scan.scan()
        self.assertEqual((data["commands"], data["effects"]), (1, {"git": ["pushed to the default remote"]}))

    def test_damaged_lines_are_skipped(self):
        write(paths.CLAUDE_DIR + "/projects/x/a.jsonl", 'nonsense "tool_use" "Bash"\n{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash"}]}}\n\xff\n')
        self.assertEqual(scan.scan()["commands"], 0)

    def test_nothing_saved(self):
        code, out, _ = self.cli("scan")
        self.assertEqual(code, 0)
        self.assertIn("found no saved Claude Code sessions", out)


class Showing(Transcripts):
    def setUp(self):
        super().setUp()
        self.ran("brew install jq && npm i -g acme-secret-tool", "brew install jq && npm i -g acme-secret-tool --token hunter2hunter2")
        now = time.time()
        self.call("git push && git push --force", now + 2, now + 3)
        self.save()

    def test_the_text(self):
        code, out, err = self.cli("scan")
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out, r"^Aftermath  1 Claude session and 2 commands since \d+ \w+")
        self.assertIn("Homebrew", out)
        self.assertIn("git: 1 push, 1 force push", out)
        self.assertNotIn("uninstall", out)
        self.assertIn("brew uninstall --formula jq oniguruma", self.cli("scan", "--commands")[1])

    def test_json_hides_secrets(self):
        out = self.cli("scan", "--json")[1]
        self.assertEqual(len(json.loads(out)["found"]), 2)
        self.assertNotIn("hunter2", out)

    def test_a_receipt_gives_nothing_away(self):
        code, out, _ = self.cli("receipt", "--save", HOME + "/r.svg")
        self.assertEqual(code, 0)
        with open(HOME + "/r.svg") as handle:
            image = handle.read()
        for text in (out, image):
            self.assertIn("2 Homebrew packages", text)
            self.assertIn("1 npm package", text)
            for secret in ("jq", "acme", "hunter2", "code/app", os.path.basename(HOME) + "/"):
                self.assertNotIn(secret, text.replace("Saved to %s/r.svg" % HOME, ""))

    def test_the_image_is_valid(self):
        import xml.dom.minidom

        self.cli("receipt", "--save", HOME + "/r.svg")
        xml.dom.minidom.parse(HOME + "/r.svg")

    def test_every_line_is_the_same_width(self):
        out = self.cli("receipt")[1]
        paper = [l for l in out.splitlines() if re.search(r"\S {3,}\S", l) and "Saved" not in l]
        self.assertTrue(paper)
        self.assertTrue(all(len(l) <= receipt.WIDTH + 6 for l in out.splitlines() if "To save" not in l))


class Words(Case):
    def test_sizes(self):
        self.assertEqual([report.size_text(n) for n in (0, 900, 2048, 999 * 1024, 5 << 20, 1536 << 20, 40 << 30)],
                         ["", "", "2 KB", "999 KB", "5 MB", "1.5 GB", "40 GB"])

    def test_durations(self):
        self.assertEqual([report.duration(n) for n in (5, 90, 7200, 200000)], ["5s", "1m", "2h", "2d"])

    def test_plurals(self):
        self.assertEqual([report.plural(2, n) for n in ("change", "running process", "file outside the repo", "item in your home folder")],
                         ["2 changes", "2 running processes", "2 files outside the repo", "2 items in your home folder"])
