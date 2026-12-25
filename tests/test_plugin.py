"""The plugin's own files: what Claude Code and its directory expect of them."""

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

from .support import ROOT

import aftermath


def load(name):
    with open(os.path.join(ROOT, name)) as handle:
        return json.load(handle)


def text(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


class Packaging(unittest.TestCase):
    def test_one_version_everywhere(self):
        self.assertEqual(load(".claude-plugin/plugin.json")["version"], aftermath.__version__)
        self.assertIn("## %s" % aftermath.__version__, text("CHANGELOG.md"))

    def test_the_marketplace_lists_this_plugin(self):
        market = load(".claude-plugin/marketplace.json")
        self.assertEqual([p["name"] for p in market["plugins"]], [load(".claude-plugin/plugin.json")["name"]])
        for readme in ("README.md", "README.zh-CN.md"):
            self.assertIn("/plugin install aftermath --marketplace JOSHI53/Aftermath", text(readme))
            self.assertIn('"$CLAUDE_CODE_EXECPATH" plugin install %s@%s' % (market["plugins"][0]["name"], market["name"]), text(readme))

    def test_every_hook_runs_a_file_that_exists(self):
        hooks = load("hooks/hooks.json")
        from aftermath.hooks import _HANDLERS

        self.assertEqual(set(hooks["hooks"]), set(_HANDLERS))
        for event, groups in hooks["hooks"].items():
            for group in groups:
                for hook in group["hooks"]:
                    self.assertEqual(hook["command"], '"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" hook ' + event)
        self.assertTrue(os.access(ROOT + "/scripts/aftermath", os.X_OK))
        for module in hooks["modules"]:
            self.assertTrue(os.path.exists(os.path.join(ROOT, "hooks", module)))

    def test_skills_say_when_to_use_them(self):
        for name in os.listdir(ROOT + "/skills"):
            head = text("skills/%s/SKILL.md" % name).split("---")[1]
            self.assertRegex(head, r"description: .{60,}", name)

    def test_only_the_standard_library(self):
        names = set()
        for name in os.listdir(ROOT + "/aftermath"):
            if name.endswith(".py"):
                for node in ast.walk(ast.parse(text("aftermath/" + name))):
                    if isinstance(node, ast.Import):
                        names |= {alias.name.split(".")[0] for alias in node.names}
                    elif isinstance(node, ast.ImportFrom) and not node.level:
                        names.add(node.module.split(".")[0])
        known = getattr(sys, "stdlib_module_names", None)
        if known is None:
            self.skipTest("this Python can't list its standard library")
        self.assertEqual(names - set(known), {"aftermath"})

    def test_it_never_approves_or_rewrites_a_command(self):
        code = text("aftermath/hooks.py")
        self.assertEqual(set(re.findall(r'_decision\("(\w+)"', code)), {"ask", "deny"})
        self.assertNotIn("updatedInput", code)
        self.assertIn("const result = await next(e)", text("hooks/pane.tsx"))

    def test_it_never_opens_a_network_connection(self):
        for name in os.listdir(ROOT + "/aftermath"):
            if name.endswith(".py"):
                self.assertNotRegex(text("aftermath/" + name), r"urlopen|http\.client|AF_INET|requests\.", name)

    def test_the_launcher_on_a_mac(self):
        """Which Python it takes there, and how, with stand-ins that say how they were called."""
        with tempfile.TemporaryDirectory() as mac:
            script = re.sub(r"(?<!\w)/(opt|usr|Library)/", mac + r"/\1/", text("scripts/aftermath"))

            def add(path, body):
                os.makedirs(os.path.dirname(mac + path), exist_ok=True)
                with open(mac + path, "w") as handle:
                    handle.write("#!/bin/sh\n%s\n" % body)
                os.chmod(mac + path, 0o755)

            def run():
                done = subprocess.run(["/bin/sh", "-c", script, "/plugin/scripts/aftermath", "hook", "Stop"], stdout=subprocess.PIPE,
                                      env={"HOME": "/Users/me", "PATH": mac + "/nothing"})
                return done.returncode, done.stdout.decode().strip()

            plain, start = "-I -S", "/plugin/scripts/start.py hook Stop"
            cached = plain + " -X pycache_prefix=/Users/me/Library/Caches/com.apple.python"
            add("/usr/bin/python3", 'echo shim "$@"')
            add("/usr/bin/xcode-select", "exit 2")
            self.assertEqual(run(), (0, ""), "without developer tools this one only opens a dialog")
            add("/usr/bin/xcode-select", "exit 0")
            self.assertEqual(run(), (0, "shim %s %s" % (cached, start)))
            add("/Library/Developer/CommandLineTools/usr/bin/python3", 'echo tools "$@"')
            self.assertEqual(run(), (0, "tools %s %s" % (cached, start)))
            add("/usr/local/bin/python3", 'echo local "$@"')
            self.assertEqual(run(), (0, "local %s %s" % (plain, start)))
            add("/opt/homebrew/bin/python3", 'echo homebrew "$@"')
            self.assertEqual(run(), (0, "homebrew %s %s" % (plain, start)))

    def test_the_launcher_explains_a_missing_python(self):
        script = text("scripts/aftermath").replace('/opt/homebrew/bin/python3 /usr/local/bin/python3 "$apple" /usr/bin/python3 python3', "no-such-python")
        for words, expected in ((["hook", "Stop"], (0, b"")), (["report"], (1, b"Aftermath needs Python 3.8 or newer, and none was found.\n"))):
            done = subprocess.run(["sh", "-c", script, ROOT + "/scripts/aftermath"] + words, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual((done.returncode, done.stderr), expected)
