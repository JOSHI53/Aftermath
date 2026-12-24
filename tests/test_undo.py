"""Undo: it reverses what was recorded, and nothing else."""

import os
from unittest import mock

from . import fake_docker
from .support import BIN, BREW, HOME, NPM, Case, Session, read, tools_run, write

from aftermath import undo
from aftermath.store import Change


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

    def test_by_a_word_or_a_port(self):
        fake_docker.start(self)
        self.session.run("docker run -d --name shop-db postgres:17")
        both = ["id-shop-db", "sha256:postgres:17"]
        self.assertEqual((self.names("postgres"), self.names("Postgres:17"), self.names("shop")), (both, both, both[:1]))
        self.assertEqual((self.names("5433"), self.names(":5433")), (both[:1], both[:1]))
        self.assertEqual(self.names("notes"), [HOME + "/notes.txt"])
        for word in ("post", "home", ":1", "-", "~"):
            with self.assertRaises(undo.UndoFailed, msg=word):
                self.names(word)

    def test_what_the_latest_command_changed(self):
        self.session.run("npm i -g one two")
        self.session.run("true")
        Session("other").run("npm i -g three")
        self.assertEqual(self.names("last"), ["one", "two"])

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


GEMS = HOME + "/.gem/ruby/3.3.0/specifications"
GEM = """#!/bin/sh
# gem uninstall NAME... [--version V] --install-dir DIR
shift; names=; version='*'
while [ $# -gt 0 ]; do case $1 in
  --version) version=$2; shift 2;; --install-dir) dir=$2; shift 2;; -*) shift;; *) names="$names $1"; shift;;
esac; done
for name in $names; do rm "$dir"/specifications/$name-$version.gemspec || exit 1; done
"""


def gem(name, version, *needs):
    """Leaves the file RubyGems would."""
    lines = ['  s.add_runtime_dependency(%%q<%s>.freeze, [">= 0"])' % n for n in needs] + ['  s.add_development_dependency(%q<rake>.freeze, [">= 0"])']
    write("%s/%s-%s.gemspec" % (GEMS, name, version), "Gem::Specification.new do |s|\n%s\nend\n" % "\n".join(lines))


def steps(session):
    """What `undo all` would do, or why not."""
    plans = undo.plan_all(session.store, undo.choose(session.store, ["all"], session.name))
    return [step.text.split(" --install-dir")[0] for p in plans for step in p.steps] + [p.reason for p in plans if p.reason]


class Gems(Case):
    def setUp(self):
        super().setUp()
        write(BIN + "/gem", GEM)
        os.chmod(BIN + "/gem", 0o755)
        gem("rake", "13.0")

    def install(self, *gems):
        s = Session()
        call = s.before("gem install lolcat")
        for each in gems:
            gem(*each)
        s.after(call, "gem install lolcat")
        return s

    def test_what_came_along_goes_too(self):
        s = self.install(("lolcat", "100.0.1", "paint", "optimist"), ("paint", "2.3.0"), ("optimist", "3.0.1"))
        self.assertEqual(sorted(s.changes()), ["added gem lolcat", "added gem optimist (dependency)", "added gem paint (dependency)"])
        self.assertEqual(steps(s), ["gem uninstall lolcat optimist paint --all"])
        self.assertEqual(s.undo(), (["added gem lolcat"], []))
        self.assertEqual((os.listdir(GEMS), s.changes()), (["rake-13.0.gemspec"], []))

    def test_one_that_something_else_needs_stays(self):
        s = self.install(("lolcat", "100.0.1", "paint"), ("paint", "2.3.0"))
        gem("mine", "1.0", "paint")
        self.assertEqual(steps(s), ["gem uninstall lolcat --all"])
        gem("mine", "1.0", "lolcat")
        self.assertEqual(steps(s), ["something else you have installed needs it now"])

    def test_only_the_version_that_was_added(self):
        gem("lolcat", "99.0.0")
        s = self.install(("lolcat", "100.0.1"))
        self.assertEqual(s.changes(), ["changed gem lolcat"])
        self.assertEqual(steps(s), ["gem uninstall lolcat --version 100.0.1"])
        s.undo()
        self.assertEqual((sorted(os.listdir(GEMS)), s.changes()), (["lolcat-99.0.0.gemspec", "rake-13.0.gemspec"], []))

    def test_a_version_i_added_later_stays(self):
        s = self.install(("lolcat", "100.0.1"))
        gem("lolcat", "99.0.0")
        self.assertEqual(steps(s), ["gem uninstall lolcat --version 100.0.1"])


class SystemPackages(Case):
    """dnf would also remove whatever needs the package, so rpm is asked first."""

    def plan(self, *refused):
        s = Session()
        with s.store:
            for name, dependency in (("main", False), ("dep", True)):
                s.store.record(s.name, None, "rpm", "/rpmdb.sqlite", name, "added", None, {"version": "1"}, dependency=dependency)
        asked = []

        def succeeds(argv):
            asked.append(" ".join(argv))
            return not set(refused) & set(argv)

        with mock.patch.multiple(undo, _is_admin=lambda: True, _succeeds=succeeds, _tool=lambda result, argv: result.run(argv), status=lambda *_: undo.STILL):
            return steps(s), asked

    def test_with_what_came_along(self):
        remove = "dnf remove --assumeyes --setopt=clean_requirements_on_remove=False main"
        self.assertEqual(self.plan(), ([remove + " dep"], ["rpm --erase --test main dep"]))
        self.assertEqual(self.plan("dep")[0], [remove])
        self.assertEqual(self.plan("main")[0], ["something else you have installed needs it now"])


class MyEditsAndClaudes(Case):
    """A dotfile holds lines from both. Undo takes out Claude's and leaves mine."""

    def setUp(self):
        super().setUp()
        write("~/.zshrc", "1\n2\n3\n4\n5\n")
        self.session = Session()
        self.session.run("perl -pi -e 's/^2$/two/' ~/.zshrc")

    def edit(self, old, new):
        write("~/.zshrc", read("~/.zshrc").replace(old, new))

    def test_a_later_edit_of_mine_stays(self):
        for mine in (("5", "five"), ("3", "three")):  # further down, and right beside it
            self.edit(*mine)
        self.assertEqual(self.session.undo(), (["changed file ~/.zshrc"], []))
        self.assertEqual(read("~/.zshrc"), "1\n2\nthree\n4\nfive\n")
        self.assertEqual(self.session.changes(), [])

    def test_the_line_i_edited_after_claude_is_left_to_me(self):
        self.edit("two", "zwei")
        self.assertEqual(self.session.undo()[1], [("changed file ~/.zshrc", "it was edited again in the same place")])
        self.assertEqual(read("~/.zshrc"), "1\nzwei\n3\n4\n5\n")

    def test_once_i_took_it_out_myself_it_is_no_longer_listed(self):
        from aftermath import report

        self.edit("5\n", "five")
        self.assertEqual(len(report.gather(self.session.store)), 1)
        self.edit("two", "2")
        self.assertEqual(report.gather(self.session.store), [])
        self.assertEqual(read("~/.zshrc"), "1\n2\n3\n4\nfive")


class TheWholeSequence(Case):
    """What is shown for approval is what runs, also when one step changes what the next one finds."""

    def test_two_packages_where_one_needs_the_other(self):
        s = Session()
        s.run("brew install jq oniguruma")
        self.assertEqual(steps(s), ["brew uninstall --formula jq", "brew uninstall --formula oniguruma"])
        self.assertEqual(s.undo(), (["added brew jq", "added brew oniguruma"], []))
        self.assertEqual(cellar(), [])

    def test_one_file_changed_in_two_sessions(self):
        write("~/.zshrc", "mine\n")
        first, second = Session("one"), Session("two")
        first.run("echo first >> ~/.zshrc")
        second.run("echo second >> ~/.zshrc")
        plans = undo.plan_all(first.store, undo.choose(first.store, ["all"]))
        self.assertEqual([p.texts for p in plans], [["restore ~/.zshrc as it was"], ["restore ~/.zshrc as it was"]])
        done, left = undo.carry_out(first.store, plans, lambda line: None)
        self.assertEqual((len(done), left, read("~/.zshrc")), (2, [], "mine\n"))

    def test_the_same_with_an_edit_of_mine_in_between(self):
        write("~/.zshrc", "1\n2\n3\n4\n5\n6\n7\n8\n")
        first, second = Session("one"), Session("two")
        first.run("perl -pi -e 's/^1$/one/' ~/.zshrc")
        second.run("perl -pi -e 's/^8$/eight/' ~/.zshrc")
        write("~/.zshrc", read("~/.zshrc").replace("4", "four"))
        plans = undo.plan_all(first.store, undo.choose(first.store, ["all"]))
        self.assertEqual([p.texts for p in plans], [["take Claude's edit out of ~/.zshrc and keep yours"]] * 2)
        self.assertEqual(undo.carry_out(first.store, plans, lambda line: None)[1], [])
        self.assertEqual(read("~/.zshrc"), "1\n2\n3\nfour\n5\n6\n7\n8\n")

    def test_deleted_then_made_again(self):
        write("~/.toolrc", "mine\n")
        first, second = Session("one"), Session("two")
        first.run("rm ~/.toolrc")
        second.run("echo new > ~/.toolrc")
        plans = undo.plan_all(first.store, undo.choose(first.store, ["all"]))
        self.assertEqual([p.texts for p in plans], [["move ~/.toolrc to Aftermath's trash"], ["restore ~/.toolrc as it was"]])
        self.assertEqual(undo.carry_out(first.store, plans, lambda line: None)[1], [])
        self.assertEqual(read("~/.toolrc"), "mine\n")

    def test_it_never_does_something_else_than_agreed(self):
        write("~/.zshrc", "1\n2\n3\n4\n5\n")
        s = Session()
        s.run("echo 6 >> ~/.zshrc; npm i -g cowsay")
        plans = undo.plan_all(s.store, undo.choose(s.store, ["all"]))
        write("~/.zshrc", read("~/.zshrc").replace("1", "one"))
        done, left = undo.carry_out(s.store, plans, lambda line: None)
        self.assertEqual([c.name for c in done], ["cowsay"])
        self.assertIn("different steps: take Claude's edit out", left[0][1])
        self.assertEqual(read("~/.zshrc"), "one\n2\n3\n4\n5\n6\n")

    def test_only_what_was_approved(self):
        s = Session()
        s.run("npm i -g cowsay is-odd")
        plans = undo.plan_all(s.store, undo.choose(s.store, ["all"]))
        ids = {p.change.name: str(p.change.id) for p in plans}
        undo.limit_to(plans, {ids["cowsay"]: ["rm -rf /"]})
        self.assertEqual({p.change.name: p.reason for p in plans},
                         {"cowsay": "what it takes has changed since you approved it", "is-odd": "it wasn't in what you approved"})


class ToldApart(Case):
    def test_a_name_that_starts_the_same_is_still_a_dependency(self):
        """`apt install toilet` brings toilet-fonts."""
        s = Session()
        from aftermath import collect

        kind = collect.BY_NAME["brew"]
        with mock.patch.object(type(kind), "is_dependency", lambda self, root, name, version="": name == "jq-fonts"):
            self.assertEqual(s.run("brew install jq && mkdir -p %s/Cellar/jq-fonts/1.0" % BREW),
                             ["added brew jq", "added brew oniguruma", "added brew jq-fonts (dependency)"])


class FindingTools(Case):
    def test_with_the_short_path_of_a_desktop_app(self):
        s = Session()
        call = s.before("cargo install ripgrep")
        write("~/.cargo/bin/rg", "x")
        write("~/.cargo/.crates.toml", '[v1]\n"ripgrep 14.1.1 (registry+https://github.com/rust-lang/crates.io-index)" = ["rg"]\n')
        s.after(call, "cargo install ripgrep")
        self.assertEqual(s.changes(), ["added cargo ripgrep"])
        with mock.patch.object(undo, "_TOOLS", ()):  # this machine may have a cargo of its own
            self.assertEqual(steps(s), ["the cargo command wasn't found"])
        os.chmod(write("~/.cargo/bin/cargo", "#!/bin/sh\nrustup-check || exit 1\n: > ~/.cargo/.crates.toml\n"), 0o755)
        os.chmod(write("~/.local/bin/rustup-check", "#!/bin/sh\nexit 0\n"), 0o755)
        with mock.patch.object(undo, "_TOOLS", ()):
            self.assertEqual(s.undo(), (["added cargo ripgrep"], []))


class Links(Case):
    """`rm` of a link loses nothing but where it pointed."""

    def setUp(self):
        super().setUp()
        self.link = HOME + "/.local/bin/tool"
        os.makedirs(os.path.dirname(self.link))
        os.symlink("/opt/tool/bin/tool", self.link)
        self.session = Session()
        self.assertEqual(self.session.run("rm ~/.local/bin/tool"), ["removed program tool"])

    def test_it_is_made_again(self):
        self.assertEqual(steps(self.session), ["link ~/.local/bin/tool to /opt/tool/bin/tool again"])
        self.assertEqual(self.session.undo(), (["removed program tool"], []))
        self.assertEqual(os.readlink(self.link), "/opt/tool/bin/tool")

    def test_what_took_its_place_stays(self):
        write(self.link, "mine")
        self.session.run("true x")
        self.session.undo("1")
        self.assertEqual(read(self.link), "mine")


class Complete(Case):
    """What a new kind of package needs. CONTRIBUTING.md lists the places."""

    def test_every_kind_has_its_entries(self):
        from aftermath import collect, report, tracker

        for kind in collect.ALL:
            self.assertIn(kind.name, report._NOUNS, "its name in reports is missing from _NOUNS in report.py")
            if kind.name in ("program", "app", "home"):
                continue  # anything can put these there
            self.assertIn(kind.name, tracker._DONE_BY, "the command it belongs to is missing from _DONE_BY in tracker.py")
            change = Change({"id": 1, "session": "s", "kind": kind.name, "root": HOME + "/lib/node_modules", "name": "x", "action": "added", "certain": 1})
            with mock.patch.object(undo, "status", return_value=undo.STILL):
                plan = undo.plan(change)
            self.assertNotIn("doesn't know how", plan.reason or "", "how to remove %s is missing from _plan_uninstall in undo.py" % kind.name)
