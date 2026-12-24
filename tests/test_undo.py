"""Undo: it reverses what was recorded, and nothing else."""

import os

from .support import BREW, HOME, NPM, Case, Session, read, tools_run, write

from aftermath import undo


def cellar():
    return sorted(os.listdir(BREW + "/Cellar"))


class Packages(Case):
    def test_a_package_takes_its_own_dependencies(self):
        s = Session()
        s.run("brew install jq")
        self.assertEqual(s.undo(), (["added brew jq"], []))
        self.assertEqual(cellar(), [])
        self.assertEqual(tools_run()[-1], "brew uninstall --formula jq oniguruma")
        self.assertEqual(s.changes(), [])

    def test_a_dependency_i_need_elsewhere_stays(self):
        """Claude's postgresql brought icu4c and openssl; my own node needs both."""
        s = Session()
        s.run("brew install postgresql@17")
        os.system("brew install node")
        self.assertEqual(s.undo()[1], [])
        self.assertEqual(cellar(), ["icu4c", "node", "openssl@3"])

    def test_a_dependency_that_was_there_first_stays(self):
        os.system("brew install openssl@3")
        s = Session()
        self.assertNotIn("added brew openssl@3 (dependency)", s.run("brew install postgresql@17"))
        s.undo()
        self.assertEqual(cellar(), ["openssl@3"])

    def test_a_package_something_else_now_needs(self):
        s = Session()
        s.run("brew install oniguruma")
        os.system("brew install jq")
        done, left = s.undo()
        self.assertEqual(done, [])
        self.assertIn("needs it now", left[0][1])
        self.assertEqual(cellar(), ["jq", "oniguruma"])

    def test_npm(self):
        s = Session()
        s.run("npm i -g @openai/codex cowsay")
        self.assertEqual(sorted(s.undo()[0]), ["added npm @openai/codex", "added npm cowsay"])
        self.assertEqual(os.listdir(NPM + "/lib/node_modules/@openai"), [])

    def test_an_upgrade_goes_back_to_the_old_version(self):
        Session("earlier").run("npm i -g cowsay@1.0.0")
        s = Session("later")
        s.run("npm i -g cowsay@2.0.0")
        s.undo()
        self.assertIn('"version": "1.0.0"', read(NPM + "/lib/node_modules/cowsay/package.json"))

    def test_a_removed_package_is_reinstalled(self):
        os.system("npm i -g cowsay@1.4.0")
        s = Session()
        s.run("npm uninstall -g cowsay")
        s.undo()
        self.assertIn('"version": "1.4.0"', read(NPM + "/lib/node_modules/cowsay/package.json"))

    def test_a_failing_command_is_reported_and_stays_on_the_list(self):
        s = Session()
        s.run("npm i -g cowsay")
        os.environ["FAIL_NPM"] = "1"
        try:
            done, left = s.undo()
        finally:
            del os.environ["FAIL_NPM"]
        self.assertEqual(done, [])
        self.assertIn("EACCES", left[0][1])
        self.assertEqual(s.changes(), ["added npm cowsay"])

    def test_something_already_removed_by_hand(self):
        s = Session()
        s.run("npm i -g cowsay")
        os.system("npm rm -g cowsay")
        self.assertEqual(s.undo(), (["added npm cowsay"], []))

    def test_an_undo_is_not_reported_as_a_new_change(self):
        s = Session()
        s.run("brew install jq && npm i -g cowsay && echo x >> ~/.zshrc")
        s.undo()
        self.assertEqual(s.run("true x"), [])

    def test_names_are_never_read_as_shell(self):
        s = Session()
        name = "x;touch pwned"
        os.makedirs(NPM + "/lib/node_modules/" + name)
        call = s.before("npm i -g something")
        write(NPM + "/lib/node_modules/y;touch pwned/package.json", '{"version": "1"}')
        s.after(call, "npm i -g something")
        s.undo()
        self.assertFalse(os.path.exists("pwned"))
        self.assertEqual(tools_run()[-1], "npm uninstall --global --prefix %s y;touch pwned" % NPM)


class Everything(Case):
    def test_order_newest_first_and_packages_before_their_settings(self):
        s = Session()
        s.run("echo 'prefix=%s/.npm-global' > ~/.npmrc && npm install -g cowsay --prefix %s/.npm-global" % (HOME, HOME))
        s.run("brew install tree")
        done, left = s.undo()
        self.assertEqual(left, [])
        self.assertEqual(done[0], "added brew tree")
        self.assertLess(done.index("added npm cowsay"), done.index("added file ~/.npmrc"))
        self.assertFalse(os.path.exists(HOME + "/.npmrc"))

    def test_other_sessions_are_left_alone(self):
        one, two = Session("one"), Session("two")
        one.run("npm i -g cowsay")
        two.run("npm i -g chalk")
        two.undo("all")
        self.assertEqual((one.changes(), two.changes()), (["added npm cowsay"], []))

    def test_what_left_the_machine_is_not_offered(self):
        s = Session()
        s.run("git push origin main")
        with self.assertRaisesRegex(undo.UndoFailed, "nothing to undo"):
            s.undo("all")
        done, left = s.undo(str(s.store.changes()[0].id))
        self.assertEqual((done, left[0][1]), ([], "it was sent to another service"))

    def test_one_problem_does_not_stop_the_rest(self):
        write("~/.zshrc", "one\n")
        s = Session()
        s.run("echo two > ~/.zshrc")
        s.run("npm i -g cowsay")
        write("~/.zshrc", "mine\n")
        done, left = s.undo()
        self.assertEqual(done, ["added npm cowsay"])
        self.assertEqual(left[0][1], "it was edited again in the same place")
        self.assertEqual(read("~/.zshrc"), "mine\n")


class Choosing(Case):
    def setUp(self):
        super().setUp()
        self.session = Session()
        self.session.run("npm i -g cowsay chalk")
        self.session.run("echo x > ~/notes.txt")

    def names(self, *words):
        return sorted(c.name for c in undo.choose(self.session.store, words, "session-1"))

    def test_by_number_range_name_and_path(self):
        first = self.session.store.changes()[0].id
        self.assertEqual(len(self.names(str(first))), 1)
        self.assertEqual(len(self.names("#%d" % first)), 1)
        self.assertEqual(len(self.names("%d-%d" % (first, first + 1))), 2)
        self.assertEqual(self.names("cowsay"), ["cowsay"])
        self.assertEqual(self.names("cowsay,chalk"), ["chalk", "cowsay"])
        self.assertEqual(self.names("~/notes.txt"), [HOME + "/notes.txt"])
        self.assertEqual(len(self.names("all")), 3)

    def test_unknown_words_are_refused(self):
        for words in (["nothing-like-it"], ["999"], [], ["--session", "x"]):
            with self.assertRaises(undo.UndoFailed):
                self.names(*words)

    def test_a_package_named_all_or_a_number_cannot_widen_the_choice(self):
        self.assertEqual(self.names("chalk", "chalk"), ["chalk"])


class Folders(Case):
    def test_a_deleted_folder_comes_back(self):
        write("~/old/a/x", "deep\n")
        s = Session()
        s.run("rm -rf ~/old")
        self.assertEqual(s.undo(), (["removed file ~/old"], []))
        self.assertEqual(read("~/old/a/x"), "deep\n")

    def test_a_deleted_folder_i_made_again_is_left(self):
        write("~/old/x", "1")
        s = Session()
        s.run("rm -rf ~/old")
        write("~/old/mine", "2")
        self.assertEqual(s.undo()[1], [("removed file ~/old", "something is already there")])
        self.assertEqual(os.listdir(HOME + "/old"), ["mine"])

    def test_new_things_go_to_the_trash_not_away(self):
        s = Session()
        s.run("mkdir ~/made && echo precious > ~/made/x")
        s.undo()
        self.assertFalse(os.path.exists(HOME + "/made"))
        trash = [os.path.join(f, n) for f, _, names in os.walk(os.environ["AFTERMATH_HOME"] + "/trash") for n in names]
        self.assertEqual([read(p) for p in trash], ["precious\n"])
