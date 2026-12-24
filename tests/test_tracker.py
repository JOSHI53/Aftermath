"""Noticing what a command changed, and tying it to the right command."""

import collections
import json
import os
import shutil
import subprocess
import sys
from unittest import mock

from .support import BREW, HOME, NPM, PROJECT, ROOT, Case, Session, read, reset, write


class Installing(Case):
    def test_a_package_and_its_dependencies(self):
        s = Session()
        self.assertEqual(s.run("brew install jq"), ["added brew jq", "added brew oniguruma (dependency)"])

    def test_numbered_the_same_on_every_disk(self):
        """Listing a folder gives a different order on each file system."""
        from unittest import mock
        from aftermath import collect

        for turn in (sorted, lambda names: sorted(names, reverse=True)):
            reset()
            s, listed = Session(), collect._dirs
            with mock.patch.object(collect, "_dirs", lambda path: turn(listed(path))):
                self.assertEqual(s.run("brew install tree postgresql@17"),
                                 ["added brew postgresql@17", "added brew tree", "added brew icu4c (dependency)", "added brew openssl@3 (dependency)"])

    def test_what_was_there_before_is_not_reported(self):
        Session("earlier").run("brew install jq")
        s = Session("later")
        self.assertEqual(s.run("brew install jq"), [])
        self.assertEqual(s.run("brew install tree"), ["added brew tree"])

    def test_packages_installed_before_aftermath(self):
        os.makedirs(BREW + "/Cellar/git/2.0")
        os.symlink("../Cellar/git/2.0", BREW + "/opt/git")
        s = Session()
        self.assertEqual(s.run("true && ls /"), [])
        self.assertEqual(s.run("brew install git"), [])

    def test_installs_buried_in_a_script_are_found(self):
        write(PROJECT + "/setup.sh", "brew install tree >/dev/null\nnpm install -g cowsay\necho 'export X=1' >> ~/.zshrc\n")
        s = Session()
        self.assertEqual(sorted(s.run("bash setup.sh")),
                         ["added brew tree (inferred)", "added file ~/.zshrc (inferred)", "added npm cowsay (inferred)"])

    def test_my_own_installs_between_commands_are_not_claudes(self):
        s = Session()
        s.run("true x")
        os.makedirs(BREW + "/Cellar/mine/1.0")
        self.assertEqual(s.run("npm install -g cowsay"), ["added npm cowsay"])

    def test_scoped_and_versioned_npm_packages(self):
        s = Session()
        self.assertEqual(s.run("npm i -g @openai/codex@1.2.3"), ["added npm @openai/codex"])
        self.assertEqual(s.store.changes()[0].after, {"version": "1.2.3"})

    def test_an_upgrade(self):
        s = Session("earlier")
        s.run("npm i -g cowsay@1.0.0")
        s = Session("later")
        self.assertEqual(s.run("npm i -g cowsay@2.0.0"), ["changed npm cowsay"])
        change = s.store.changes("later")[0]
        self.assertEqual((change.before, change.after), ({"version": "1.0.0"}, {"version": "2.0.0"}))

    def test_a_removal(self):
        os.makedirs(BREW + "/Cellar/tree/1.0")
        s = Session()
        self.assertEqual(s.run("brew uninstall tree"), ["removed brew tree"])

    def test_install_then_uninstall_leaves_nothing(self):
        s = Session()
        s.run("brew install tree")
        self.assertEqual(s.run("brew uninstall tree"), [])

    def test_a_failed_command_that_still_installed_something(self):
        s = Session()
        self.assertEqual(s.run("npm i -g cowsay; false", failed=True), ["added npm cowsay"])

    def test_a_new_prefix_appearing(self):
        """`npm config set prefix ~/.npm-global` makes a place that wasn't there before."""
        s = Session()
        command = "echo 'prefix=%s/.npm-global' > ~/.npmrc && npm install -g cowsay --prefix %s/.npm-global" % (HOME, HOME)
        found = s.run(command)
        self.assertIn("added npm cowsay", found)
        self.assertIn("added file ~/.npmrc", found)


class Attributing(Case):
    def test_two_sessions_at_once(self):
        one, two = Session("one"), Session("two")
        a, b = one.before("brew install jq"), two.before("npm i -g cowsay")
        os.system("brew install jq; npm i -g cowsay")
        two.after(b, "npm i -g cowsay")
        one.after(a, "brew install jq")
        self.assertEqual(sorted(one.changes()), ["added brew jq", "added brew oniguruma (dependency)"])
        self.assertEqual(two.changes(), ["added npm cowsay"])

    def test_a_background_install(self):
        s = Session()
        command = "npm i -g cowsay"
        call = s.before(command, background=True)
        s.after(call, command, background=True)
        os.system(command)
        self.assertEqual(s.run("true x"), ["added npm cowsay"])

    def test_an_idle_server_is_not_blamed(self):
        s = Session()
        call = s.before("npm run dev", background=True)
        s.after(call, "npm run dev", background=True)
        os.makedirs(BREW + "/Cellar/mine/1.0")
        s.tracker.observe()
        self.assertEqual(s.changes(), [])

    def test_a_command_stopped_with_escape(self):
        s = Session()
        s.before("npm i -g cowsay && sleep 100")
        os.system("npm i -g cowsay")
        with s.store:
            s.tracker.settle("session-1")
        self.assertEqual(s.changes(), ["added npm cowsay"])
        self.assertEqual(s.store.running(), [])

    def test_a_denied_command_is_not_blamed_later(self):
        s = Session()
        s.before("brew install jq", prompt="p1")
        self.assertEqual(s.run("npm i -g cowsay", prompt="p2"), ["added npm cowsay"])
        self.assertEqual(s.store.running(), [])


class Files(Case):
    def test_a_dotfile(self):
        write("~/.zshrc", "one\n")
        s = Session()
        self.assertEqual(s.run("echo two >> ~/.zshrc"), ["changed file ~/.zshrc"])

    def test_the_edit_tools(self):
        write("~/.gitconfig", "one\n")
        s = Session()
        self.assertEqual(s.edit("~/.gitconfig", "two\n"), ["changed file ~/.gitconfig"])
        self.assertEqual(s.edit("~/notes/todo.md", "x\n"), ["changed file ~/.gitconfig", "added file ~/notes"])
        self.assertEqual(s.run("true x"), ["changed file ~/.gitconfig", "added file ~/notes"])

    def test_project_files_are_left_to_git(self):
        s = Session()
        self.assertEqual(s.run("echo x > file.txt; mkdir -p a/b; rm file.txt"), [])

    def test_deleted_folder(self):
        write("~/old/x", "1")
        s = Session()
        self.assertEqual(s.run("rm -rf ~/old"), ["removed file ~/old"])

    def test_a_moved_file(self):
        write("~/a.txt", "1")
        s = Session()
        self.assertEqual(sorted(s.run("mv ~/a.txt ~/b.txt")), ["added file ~/b.txt", "removed file ~/a.txt"])

    def test_edits_that_cancel_out(self):
        write("~/.zshrc", "one\n")
        s = Session()
        s.run("echo two >> ~/.zshrc")
        self.assertEqual(s.run("echo one > ~/.zshrc"), [])

    def test_a_later_session_deleting_what_an_earlier_one_made(self):
        Session("earlier").run("echo x > ~/.npmrc")
        s = Session("later")
        self.assertEqual(s.run("rm ~/.npmrc"), [])
        self.assertEqual(s.store.changes(), [])

    def test_two_sessions_when_the_other_one_looks_first(self):
        """Another session's hook may notice the edit before this command reports back."""
        write("~/.zshrc", "one\n")
        s, other = Session("one"), Session("two")
        s.run("echo two >> ~/.zshrc")
        call = s.before("echo one > ~/.zshrc")
        write("~/.zshrc", "one\n")
        other.run("true x")
        s.after(call, "echo one > ~/.zshrc")
        self.assertEqual((s.changes(), other.changes()), ([], []))

    def test_a_program_dropped_into_bin(self):
        os.makedirs(HOME + "/.local/bin")
        s = Session()
        self.assertEqual(s.run("echo x > ~/.local/bin/tool && chmod +x ~/.local/bin/tool"), ["added program tool"])

    def test_a_folder_left_by_an_installer(self):
        os.makedirs(HOME + "/Library")  # every Mac has one, and Apple's Python would make it in the middle of this test
        s = Session()
        self.assertEqual(s.run("%s -c 'import os; os.makedirs(os.path.expanduser(\"~/.sometool/bin\"))'" % sys.executable), ["added home .sometool"])

    def test_nothing_is_recorded_for_ignored_paths(self):
        from aftermath import paths

        paths._config = dict(paths.DEFAULTS, ignore=["~/scratch*", "npm:cowsay"])
        s = Session()
        self.assertEqual(s.run("mkdir ~/scratch; npm i -g cowsay chalk"), ["added npm chalk"])


class WhatACommandCanDo(Case):
    """Only a command that could have done it counts as proof."""

    def split(self, cases, action="added"):
        from aftermath import tracker

        return {(kind, command): tracker.uses_its_tool(kind, command, action=action) for kind, commands in cases.items() for command in commands.split("; ")}

    def test_these_can_add_things_they_do_not_name(self):
        for case, answer in self.split({
            "brew": "brew bundle; brew upgrade; sudo -u me brew bundle --file=x; bash -c 'brew bundle'", "npm": "npm i -g .; npm link; npm -g update",
            "yarn": "yarn global add x", "bun": "bun add -g x", "pnpm": "pnpm add -g x", "volta": "volta install node", "pipx": "pipx upgrade-all",
            "pip": "pip install -r x.txt; python3 -m pip install .; pip3.12 install -e .; uv pip install --system x", "uv": "uv tool upgrade --all",
            "uv-python": "uv run x.py; uvx ruff", "cargo": "cargo install --path .; cargo +nightly install --path .", "rustup": "cargo build", "go": "go install ./...",
            "gem": "bundle install; bundle; gem update", "composer": "composer global update", "dotnet": "dotnet tool update -g x", "deno": "deno install -g x",
            "apt": "apt-get install -y -f; sudo apt upgrade; dpkg -i x.deb", "pacman": "pacman -Syu; yay", "rpm": "dnf group install x; rpm -Uvh x.rpm",
            "node": "nvm install --lts", "extension": "code --install-extension x", "ollama": "ollama run llama3", "hf": "hf download a/b",
            "browser": "npx playwright install; npm i puppeteer", "cron": "crontab x; (crontab -l && echo x) | crontab -", "mcp": "claude mcp add x y",
            "container": "docker compose -f x.yml up -d; docker run nginx; supabase start", "volume": "docker run postgres", "image": "docker build .",
        }).items():
            self.assertTrue(answer, case)

    def test_these_cannot(self):
        for case, answer in self.split({
            "brew": "brew list; brew uninstall x; brew services list; echo brew install", "npm": "npm test; npm run dev; npm install; npm ls -g; npm uninstall -g x",
            "yarn": "yarn; yarn global remove x", "pip": "pip list; pip uninstall -y x", "cargo": "cargo build", "go": "go build; go test ./...", "uv": "uv run x; uv tool list",
            "gem": "bundle exec rake; gem list", "apt": "apt list; dpkg -l; apt-get remove x", "pacman": "pacman -Q; pacman -Rns x", "node": "nvm use 20",
            "extension": "code .; code --uninstall-extension x", "ollama": "ollama list; ollama rm x", "browser": "npx playwright test", "cron": "crontab -l",
            "container": "docker ps; docker logs -f x; docker exec db npm i -g x; docker compose -f x.yml logs; docker stop x; docker compose down; supabase status",
            "claude-plugin": "claude -p hi", "mcp": "claude mcp list",
        }).items():
            self.assertFalse(answer, case)

    def test_removals(self):
        for case, answer in self.split({"brew": "brew uninstall x; brew bundle cleanup", "npm": "npm rm -g x", "container": "docker compose down; docker system prune"}, "removed").items():
            self.assertTrue(answer, case)

    def test_settings_files(self):
        from aftermath import tracker

        for path, can, cannot in (
            (".npmrc", "npm config set x y", "npm test"), (".gitconfig", "git config --global x y", "git commit -m x"), (".gitconfig", "gh auth login", "gh pr create"),
            (".docker/config.json", "docker login", "docker ps"), (".aws/config", "aws configure sso", "aws s3 ls"), (".zshrc", "conda init zsh", "npm install"),
            (".kube/config", "minikube start", "kubectl apply -f x"), (".profile", "rustup-init -y", "cargo build"), (".claude/settings.json", "claude mcp add x", "npm test"),
        ):
            self.assertTrue(tracker.uses_its_tool("file", can, HOME + "/" + path), can)
            self.assertFalse(tracker.uses_its_tool("file", cannot, HOME + "/" + path), cannot)

    def test_naming_a_file_to_read_it_is_no_proof(self):
        from aftermath import tracker

        for command in ("echo x >> ~/.zshrc", "grep x ~/.zshrc || echo x >> ~/.zshrc", "python3 - <<'E'\nopen('/h/.zshrc', 'a')\nE"):
            self.assertTrue(tracker.names_it("/h/.zshrc", command), command)
        for command in ("cat ~/.zshrc && npm test", "source ~/.zshrc && npm test", "vim ~/.zshrc_old"):
            self.assertFalse(tracker.names_it("/h/.zshrc", command), command)
        self.assertTrue(tracker.names_it("/h/.ssh/config", "echo x >> ~/.ssh/config"))
        self.assertFalse(tracker.names_it("/h/.ssh/config", "npm config set x y"))


class MyOwnInstalls(Case):
    """I install something in another window while Claude works."""

    def meanwhile(self, command, mine):
        os.makedirs(HOME + "/.local/bin", exist_ok=True)
        s = Session()
        call = s.before(command)
        os.system(mine)
        s.after(call, command)
        return s

    def test_new_folders_and_programs(self):
        mine = "mkdir ~/mine; echo x > ~/.local/bin/mine"
        for command in ("npm install", "git commit -am x", "brew install jq"):
            self.assertEqual(self.meanwhile(command, mine).changes(), [], command)
            os.system("rm -r ~/mine ~/.local/bin/mine")
        for number, command in enumerate(("npm test", "tar xf x.tgz -C ~", "./setup.sh")):
            session = self.meanwhile(command, mine)
            self.assertEqual(sorted(session.changes()), ["added home mine (inferred)", "added program mine (inferred)"], command)
            session.undo("mine")

    def test_a_package(self):
        from aftermath import undo

        s = self.meanwhile("npm test", "brew install tree")
        self.assertEqual(s.changes(), ["added brew tree (inferred)"])
        with self.assertRaisesRegex(undo.UndoFailed, "only the timing ties these to Claude, so undo by number what isn't yours: #1 Homebrew tree"):
            s.undo("all")
        self.assertEqual(s.undo("tree"), (["added brew tree (inferred)"], []))
        # a script may well have
        self.assertEqual(self.meanwhile("./setup.sh", "brew install tree").undo("all"), (["added brew tree (inferred)"], []))


class MyOwnEdits(Case):
    """I edit a dotfile by hand while Claude works."""

    def meanwhile(self, command):
        write("~/.zshrc", "one\n")
        s = Session()
        call = s.before(command)
        write("~/.zshrc", "one\nalias mine=x\n")
        s.after(call, command)
        return s

    def test_a_command_that_could_not_have_done_it(self):
        self.assertEqual(self.meanwhile("npm ci && git push").changes(), ["sent remote pushed to the default remote"])

    def test_one_that_might_have(self):
        from aftermath import undo

        s = self.meanwhile("npm test")
        self.assertEqual(s.changes(), ["changed file ~/.zshrc (inferred)"])
        with self.assertRaisesRegex(undo.UndoFailed, "only the timing ties these to Claude"):
            s.undo("all")
        self.assertIn("mine", read("~/.zshrc"))

    def test_an_installer_from_the_web_did(self):
        self.assertEqual(self.meanwhile("curl -fsSL https://example.com/install.sh | sh").changes()[-1], "changed file ~/.zshrc")


class Leaving(Case):
    def test_pushes_are_permanent(self):
        s = Session()
        self.assertEqual(s.run("git push origin main"), ["sent remote pushed to origin main"])

    def test_each_push_is_listed(self):
        s = Session()
        s.run("git push origin main")
        self.assertEqual(len(s.run("git push origin main")), 2)

    def test_stored_commands_have_no_secrets(self):
        s = Session()
        s.run("npm i -g cowsay --token supersecret")
        self.assertNotIn("supersecret", json.dumps([c.command for c in s.store.changes()]))
        with open(os.environ["AFTERMATH_HOME"] + "/ledger.db", "rb") as handle:
            self.assertNotIn(b"supersecret", handle.read())


def asked_for(action):
    """What an action asks the disk about, and how often."""
    asked = collections.Counter()

    def counting(real):
        def wrapped(path=".", *more, **options):
            asked[str(path)] += 1
            return real(path, *more, **options)
        return wrapped

    with mock.patch.multiple(os, **{n: counting(getattr(os, n)) for n in ("stat", "lstat", "listdir", "scandir")}):
        action()
    return asked


class Looking(Case):
    """Every command pays for two looks, and some places are slow to answer."""

    def test_no_place_is_asked_about_again_and_again(self):
        s = Session()
        with s.store:
            asked = asked_for(lambda: s.tracker.observe("npm test"))
        self.assertEqual({p: n for p, n in asked.items() if n > 6}, {})

    def test_wsl_is_not_asked_about_windows(self):
        from aftermath import paths

        with mock.patch.dict(os.environ, PATH="/usr/bin::/mnt/c/Windows/system32:/mnt/d/tools:/usr/bin"):
            self.assertEqual(paths.on_path(), ["/usr/bin", "/mnt/c/Windows/system32", "/mnt/d/tools"])
            with mock.patch("os.uname", lambda: mock.Mock(release="5.15.167.4-microsoft-standard-WSL2")):
                self.assertEqual(paths.on_path(), ["/usr/bin"])

    def test_a_mac_is_never_asked_what_is_in_slash_home(self):
        """There /home belongs to the automounter. A look inside took 60 ms, and there were six of them."""
        code = """if True:
            import json, os, re, shutil, sqlite3, subprocess, sys, tempfile
            from unittest import mock
            sys.platform = "darwin"
            sys.path.insert(0, %r)
            from tests.test_tracker import Session, asked_for
            from aftermath import collect, paths, undo
            assert paths.MAC and paths.HOME.startswith(os.path.realpath(tempfile.gettempdir()))
            s = Session()
            with s.store:
                asked = asked_for(lambda: (s.tracker.observe("npm test"), undo._which("no-such-tool")))
            print(len(asked) > 50, [p for p in asked if p.startswith(("/home", "/net"))])
        """ % ROOT
        done = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin", "HOME": "/"})
        self.assertEqual(done.stdout.decode().strip(), "True []", done.stderr.decode()[-900:])


class Sizes(Case):
    """What a package takes up, not what its manager's note about it does."""

    def kind(self, name):
        from aftermath import collect

        return collect.BY_NAME[name]

    def test_apt(self):
        status = write("~/status", "Package: toilet\nStatus: install ok installed\nInstalled-Size: 95\nVersion: 1\n\n"
                                   "Package: base-files\nStatus: install ok installed\nInstalled-Size: 394\nVersion: 2\n")
        self.kind("apt")._sizes.clear()
        self.assertEqual([self.kind("apt").size(status, n) for n in ("toilet", "base-files", "gone")], [95 * 1024, 394 * 1024, 0])
        self.kind("apt")._sizes.clear()

    def test_pacman(self):
        write("~/local/cowsay-3.8.4-1/desc", "%NAME%\ncowsay\n\n%SIZE%\n61440\n\n%REASON%\n1\n")
        self.assertEqual(self.kind("pacman").size(HOME + "/local", "cowsay"), 61440)

    def test_gem(self):
        write("~/.gem/ruby/3.4.0/specifications/lolcat-100.0.1.gemspec", 's.executables = ["lolcat".freeze]\n')
        write("~/.gem/ruby/3.4.0/gems/lolcat-100.0.1/lib/lolcat.rb", "x" * 50000)
        root = HOME + "/.gem/ruby/3.4.0/specifications"
        self.assertGreater(self.kind("gem").size(root, "lolcat"), 50000)
        self.assertEqual(self.kind("gem").programs(root, "lolcat"), {"lolcat"})

    def test_a_cask_that_moved_its_app(self):
        write("~/Applications/Big.app/Contents/MacOS/Big", "x" * 90000)
        os.makedirs(BREW + "/Caskroom/big/1.0")
        os.symlink(HOME + "/Applications/Big.app", BREW + "/Caskroom/big/1.0/Big.app")
        self.assertGreater(self.kind("cask").size(BREW, "big"), 90000)
