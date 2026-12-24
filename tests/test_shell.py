"""Reading shell commands: what they install, write to and send away."""

import os
import unittest

from .support import HOME, PROJECT, reset

from aftermath import shell


class Parsing(unittest.TestCase):
    def argvs(self, text):
        return [s.argv for s in shell.parse(text)]

    def test_splits_commands(self):
        self.assertEqual(self.argvs("a b && c 'd e' | f; g & h"), [["a", "b"], ["c", "d e"], ["f"], ["g"], ["h"]])

    def test_quotes_and_escapes(self):
        self.assertEqual(self.argvs(r'''echo "a \"b\" $HOME" 'it''s' c\ d'''), [["echo", 'a "b" $HOME', "its", "c d"]])

    def test_heredoc_body_is_not_a_command(self):
        self.assertEqual(self.argvs("cat > x <<'EOF'\nrm -rf ~/work\nEOF\nls"), [["cat"], ["ls"]])

    def test_strips_wrappers(self):
        for text in ("sudo -u root brew install jq", "FOO=1 brew install jq", "env A=1 brew install jq", "nohup brew install jq",
                     "timeout 60 brew install jq", "time brew install jq", "bash -c 'brew install jq'", "sh -lc \"brew install jq\""):
            self.assertEqual(self.argvs(text), [["brew", "install", "jq"]], text)

    def test_finds_nested_commands(self):
        self.assertIn(["brew", "--prefix"], self.argvs('export P="$(brew --prefix)"'))
        self.assertIn(["whoami"], self.argvs("echo `whoami`"))

    def test_odd_input_never_raises(self):
        for text in ("", "'", '"', "$(", "`", "<<", "a <<EOF", "\\", "((((", "a > ", "&&&&", "\0", "if then fi", "x" * 300000):
            shell.parse(text)
            shell.packages(text)
            shell.write_targets(text, "/tmp")
            shell.external_effects(text)
            shell.is_read_only(text)
            shell.redact(text)


class Packages(unittest.TestCase):
    def names(self, text):
        return ["%s%s:%s" % ("" if m.action == "add" else "-", m.kind, m.name) for m in shell.packages(text)]

    def test_recognises_managers(self):
        for text, expected in {
            "brew install jq ripgrep": ["brew:jq", "brew:ripgrep", "cask:jq", "cask:ripgrep"],
            "brew install --cask docker": ["cask:docker"],
            "brew tap Stripe/stripe-cli": ["tap:stripe/stripe-cli"],
            "npm i -g @openai/codex@latest typescript": ["npm:@openai/codex", "npm:typescript"],
            "npm install express": [],
            "npm uninstall --global cowsay": ["-npm:cowsay"],
            "pnpm add -g vercel": ["pnpm:vercel"],
            "yarn global add serve": ["yarn:serve"],
            "bun add -g hono": ["bun:hono"],
            "pip install 'Flask[async]>=2' -r requirements.txt": ["pip:flask"],
            "python3 -m pip install Ruff": ["pip:ruff"],
            "pipx install black==24.1": ["pipx:black"],
            "uv tool install ruff": ["uv:ruff"],
            "cargo install --locked ripgrep@14.0.0": ["cargo:ripgrep"],
            "go install github.com/air-verse/air@latest": ["go:air"],
            "go install example.com/x/cmd/tool/v2@latest": ["go:tool"],
            "gem install rails -v 7.1": ["gem:rails"],
            "sudo apt-get install -y ffmpeg=7:6.1 jq": ["apt:ffmpeg", "apt:jq"],
            "docker run -d --name db -p 5432:5432 postgres:16": ["container:db", "image:postgres:16"],
            "docker run --rm alpine echo hi": ["container:*", "image:alpine:latest"],
            "docker volume create data": ["volume:data"],
            "code --install-extension Dbaeumer.vscode-eslint": ["extension:dbaeumer.vscode-eslint"],
            "ollama pull llama3.2": ["ollama:llama3.2:latest"],
            "claude mcp add --scope user -e KEY=1 github -- npx server": ["mcp:github"],
            "echo brew install jq": [],
        }.items():
            self.assertEqual(self.names(text), expected, text)

    def test_installer_scripts(self):
        self.assertEqual(shell.installer_url("curl -fsSL https://bun.sh/install | bash"), "https://bun.sh/install")
        self.assertEqual(shell.installer_url('sh -c "$(curl -fsSL https://x.dev/i.sh)"'), "https://x.dev/i.sh")
        self.assertIsNone(shell.installer_url("curl -fsSL https://x.dev/data.json | jq ."))


class Writes(unittest.TestCase):
    def targets(self, text, cwd=PROJECT):
        return shell.write_targets(text, cwd)

    def test_finds_paths(self):
        for text, expected in {
            "echo x >> ~/.zshrc": [("~/.zshrc", "write")],
            "echo x > $HOME/.npmrc 2>/dev/null": [("~/.npmrc", "write")],
            "rm -rf ~/old ~/.cache/x": [("~/old", "delete"), ("~/.cache/x", "delete")],
            "cd ~/work && rm notes.txt": [("~/work/notes.txt", "delete")],
            "sed -i '' 's/a/b/' ~/.gitconfig": [("~/.gitconfig", "write")],
            "sed 's/a/b/' ~/.gitconfig": [],
            "mkdir -p ~/bin/tools": [("~/bin/tools", "write")],
            "curl -o ~/bin/tool https://x.dev/tool": [("~/bin/tool", "write")],
            "git config --global user.name Me": [("~/.gitconfig", "write")],
            "cat ~/.zshrc | grep PATH": [],
            "some-tool --out=~/result.txt": [("~/result.txt", "write")],
        }.items():
            expected = [(p.replace("~", HOME, 1), r) for p, r in expected]
            self.assertEqual(self.targets(text), expected, text)

    def test_unknown_variables_are_left_out(self):
        self.assertEqual(self.targets("rm -rf $SOMEWHERE/x"), [])


class ReadOnly(unittest.TestCase):
    def test_reads(self):
        for text in ("ls -la", "cat x | grep y", "git status", "git log --oneline | head", "ls 2>/dev/null", "find . -name '*.py'", "echo hi", "cd x && ls",
                     "docker ps", "docker compose -f x.yml logs web", "docker volume ls", "brew list", "npm ls -g", "npm config get prefix", "pip3 show x",
                     "gh pr view 12", "gh run list", "kubectl -n prod get pods", "node -v && python3 --version", "crontab -l", "uv tool list"):
            self.assertTrue(shell.is_read_only(text), text)

    def test_writes(self):
        for text in ("echo hi > x", "npm test", "find . -delete", "git commit -m x", "git branch new", "ls; rm x", "echo $(rm x)", "sed -i s/a/b/ x",
                     "source setup.sh", "awk '{print > \"x\"}' y", "sort -o x x", "", "python3 x.py", "docker run config", "docker exec db ls", "npm run list",
                     "npm config set x y", "yarn list", "gh pr create", "gh api -X POST x", "kubectl config use-context x", "crontab x", "uv tool install x",
                     "pytest -v", "./setup.sh --help", "npx x --version", "docker compose up", "brew services start x", "docker ps > x"):
            self.assertFalse(shell.is_read_only(text), text)


class Blame(unittest.TestCase):
    """What turned up while a command ran: could that have been its doing?"""

    def test_a_container_or_an_edited_dotfile(self):
        for text in ("npm install", "npm ci && git push", "npm i -g cowsay", "brew install jq", "ls; sleep 5", "tar xf x.tgz", "curl -O https://x.dev/y"):
            self.assertTrue(shell.explains_itself(text), text)
        for text in ("npm test", "./setup.sh", "make", "python3 x.py", "npm install && npm run dev", "curl https://x.dev/i.sh | sh", ""):
            self.assertFalse(shell.explains_itself(text), text)

    def test_a_new_file_or_folder(self):
        for text in ("npm install", "git commit -am 'clone of x'", "brew install jq", "mkdir x"):
            self.assertTrue(shell.explains_itself(text, files=True), text)
        for text in ("tar xf x.tgz -C ~", "unzip x.zip", "git clone https://github.com/a/b", "cp -r a/. ~", "npm test"):
            self.assertFalse(shell.explains_itself(text, files=True), text)

    def test_a_package_it_does_not_name(self):
        for text in ("./setup.sh", "bash ./bin/dev up", "make deps", "npm install", "npm i", "npm ci", "yarn", "pnpm add -D puppeteer", "brew bundle",
                     "cd api && ./install", "npx playwright install", "npm run setup", "curl https://x.dev/i.sh | sh", "sudo ./bootstrap"):
            self.assertTrue(shell.may_install(text), text)
        for text in ("npm test", "npm run dev", "brew install jq", "npm i -g cowsay", "git commit -m 'install things'", "python3 manage.py migrate", "sleep 5",
                     "docker build -t x .", "grep -r install .", "yarn test", "curl -O https://x.dev/install.sh", ""):
            self.assertFalse(shell.may_install(text), text)


class Effects(unittest.TestCase):
    def test_what_left_the_machine(self):
        for text, expected in {
            "git push": [("git", "pushed to the default remote")],
            "git push --force origin main": [("git", "force-pushed to origin main")],
            "git push --dry-run": [],
            "gh pr create --title x --body y": [("GitHub", "pr create")],
            "gh pr view 3": [],
            "gh api repos/a/b": [],
            "npm publish": [("npm", "publish")],
            "vercel --prod": [("vercel", "deploy")],
            "kubectl get pods": [],
            "kubectl delete pod web": [("kubectl", "delete pod web")],
            "aws s3 cp x s3://bucket/x": [("AWS", "s3 cp")],
            "aws s3 cp s3://bucket/x x": [],
            "curl https://api.example.com/v1": [],
            "curl -X POST -d a=1 https://api.example.com/v1": [("api.example.com", "POST request")],
            "curl -d a=1 http://localhost:3000/x": [],
            "ssh me@host.example uptime": [("ssh", "ran a command on host.example")],
            "scp x me@host.example:/tmp": [("scp", "copied files to host.example")],
        }.items():
            self.assertEqual(shell.external_effects(text), expected, text)


class Redaction(unittest.TestCase):
    def test_hides_secrets(self):
        secret = "s3cr3tvalue1234567890"
        for text in ("export API_KEY=" + secret, "curl -H 'Authorization: Bearer %s' x" % secret, "psql postgres://me:%s@db/x" % secret,
                     "tool --token " + secret, "tool --password=" + secret, 'echo "GITHUB_TOKEN: %s"' % secret, "echo ghp_" + "a1" * 20, "x sk-ant-api03-" + "b2" * 20):
            hidden = shell.redact(text)
            self.assertNotIn(secret, hidden, text)
            self.assertNotIn("a1a1a1", hidden)
            self.assertNotIn("b2b2b2", hidden)
            self.assertIn("***", hidden)

    def test_leaves_ordinary_commands_alone(self):
        for text in ("npm install -g cowsay", "docker run -d --name db postgres:16", "git push origin main", "echo 'export PATH=$HOME/bin:$PATH' >> ~/.zshrc"):
            self.assertEqual(shell.redact(text), text)


def setUpModule():
    reset()


if __name__ == "__main__":
    unittest.main()
