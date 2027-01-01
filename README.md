<div align="center">

![](assets/icon.svg)

# Aftermath

**See what Claude Code changed on your machine outside your repo, and undo it.**

[![Tests](https://github.com/JOSHI53/Aftermath/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/JOSHI53/Aftermath/actions/workflows/tests.yml)
![macOS and Linux](https://img.shields.io/badge/runs_on-macOS_and_Linux-1b1d26)
[![MIT license](https://img.shields.io/badge/license-MIT-1b1d26)](LICENSE)

English | [简体中文](README.zh-CN.md)

![Claude sets up a project. Aftermath lists six changes outside the repo, shows every step of the undo, and puts it all back.](assets/demo.gif)

</div>

Git shows you what Claude changed in your repo. It says nothing about the rest: the
global package that got a build through, the Postgres container, the dev server still
holding port 5173, the line added to your `~/.zshrc`. Aftermath notes those as they
happen, and can undo each one.

## Install

In Claude Code:

```
/plugin install aftermath --marketplace JOSHI53/Aftermath
```

Then work as usual. After a turn that changed something outside your repo, you get one
line about it.

| | |
|---|---|
| `/aftermath` | Everything this session changed, with an Undo button for each |
| `/aftermath:undo postgres` | Undo by name or port, or say `last` or `all` |
| `/aftermath:scan` | What earlier sessions left behind, from before you installed this |
| `/aftermath:receipt` | The same as a receipt you can share |

It needs Python 3.8 or newer, and nothing else. One install covers the terminal, the
desktop app and VS Code on the same computer.

<details>
<summary>In the Claude desktop app</summary>

<br>

The app has no `/plugin` command. In the Code tab, start a new session that runs on
**Local**, not **Cloud**, and paste this:

```
Install a plugin with your own copy of Claude Code. Run "$CLAUDE_CODE_EXECPATH" plugin marketplace add JOSHI53/Aftermath and then "$CLAUDE_CODE_EXECPATH" plugin install aftermath@aftermath
```

Aftermath is on from your next local session.

</details>

<details>
<summary>In VS Code</summary>

<br>

1. Type `/plugins` in the Claude Code panel.
2. On the **Marketplaces** tab, add `JOSHI53/Aftermath`.
3. On the **Plugins** tab, find `aftermath`, click **Install** and choose **Install for you**.
4. Start a new session.

</details>

<details>
<summary>In GitHub Copilot</summary>

<br>

In your terminal:

```
copilot plugin marketplace add JOSHI53/Aftermath
copilot plugin install aftermath@aftermath
```

`/aftermath:report`, `/aftermath:undo`, `/aftermath:scan` and `/aftermath:receipt` work as
they do in Claude Code. The list with buttons is only in Claude Code, so here
`/aftermath:report` takes the place of `/aftermath`.

This is tested with Copilot's command line. VS Code and the Copilot app run on the same
base and pick up what you install there, but nobody has tried Aftermath in them yet. If you
do, [tell me how it went](https://github.com/JOSHI53/Aftermath/issues/new/choose).

</details>

<details>
<summary>Older versions of Claude Code</summary>

<br>

Before 2.1.275, install it in two steps:

```
/plugin marketplace add JOSHI53/Aftermath
/plugin install aftermath@aftermath
```

The live pane needs 2.1.287. Before that you get the same list as text, and
`/aftermath:report` in place of `/aftermath`.

</details>

<details>
<summary>What does “a hook may approve or rewrite every tool call” mean?</summary>

<br>

Claude Code says this at the install, because it can't check what the code behind `/aftermath`
does. It says so about any plugin that adds something to its window.

Aftermath never approves or rewrites a command. The only ones it holds back are its own
undos, until you have approved them. Both can be read in [hooks.py](aftermath/hooks.py) and
[pane.tsx](hooks/pane.tsx).

</details>

## What has Claude already left on your machine?

Claude Code keeps your sessions for 30 days. Aftermath can read them and check what is
still there, before you install anything:

```
uvx --from git+https://github.com/JOSHI53/Aftermath aftermath receipt
```

<div align="center">

![A till receipt: 13 sessions, 345 commands, 5 Docker images, 16 apt packages, 1.4 GB in total. No refunds on 11 pushes.](assets/receipt.svg)

</div>

That one is from the machine Aftermath was written on. A receipt has counts and sizes, and
never the name of a package, file or project, so it gives nothing away when you post it. To
see the names yourself, run `aftermath scan`. Both only look, and change nothing.

You can also [look for it by hand](docs/what-did-claude-code-install.md).

<details>
<summary>Without uv</summary>

<br>

```
git clone https://github.com/JOSHI53/Aftermath
Aftermath/scripts/aftermath receipt
```

</details>

## What it notices

| | |
|---|---|
| **Packages** | Homebrew (formulae, casks and taps), npm, pnpm, yarn, bun, Volta, pip, pipx, uv, cargo, go, gem, deno, composer, dotnet, apt, dnf, pacman, snap, flatpak |
| **Running now** | Dev servers and other processes left behind, with their ports |
| **Docker** | Containers, images, volumes and networks |
| **Files** | Dotfiles and anything else changed, created or deleted outside the project |
| **System** | Cron jobs, login items, services, apps, programs dropped into a `bin` folder |
| **Downloads** | Node, Python and Rust versions, Ollama and Hugging Face models, test browsers |
| **Tools** | Claude Code plugins, MCP servers, editor extensions |
| **What left the machine** | Pushes, pull requests, published packages, deploys, and what Claude did through connectors. Nobody can undo these, so they are listed for you to know about |

It compares what is there before and after each command instead of guessing from the
command, so it also catches an install buried inside `./setup.sh`.

## An undo you can trust

- **You see every step first**, such as `brew uninstall jq`. Nothing runs until you have
  approved the exact steps, and only those run. If one would now go differently, it is
  skipped.
- **What you had stays.** If you already had `jq`, Claude's `brew install jq` changed
  nothing, so there is nothing to undo.
- **What something else needs stays.** You get the reason instead.
- **Your own edits stay.** If you have changed `~/.zshrc` since, only Claude's lines come
  out.
- **Your own work isn't blamed on Claude.** If only the timing ties a change to Claude,
  such as a container you started in another window, Undo all leaves it for you to decide.
- **Nothing is forced.** Processes get a normal stop, never `kill -9`. Files Claude created
  go to a trash folder, not into thin air.

Every change to Aftermath is tested by installing real packages with Homebrew, npm, pip,
pipx, gem, go, apt, dnf, pacman and Docker, undoing them, and checking that each one lists
exactly what it did before.

## Why not just…

**…use `/rewind`?** It brings back files Claude edited. Packages, containers and
processes stay, and so do files that only a shell command changed. The two go well together.

**…run Claude in a container?** If your work fits in one, do. Aftermath is for when Claude
works on your real machine.

**…ask Claude to clean up?** It knows what it remembers doing. That leaves out the
dependencies an installer brought, whether you had the package before, and all of last
week.

## Any command, not only Claude's

`aftermath run` does the same for a command of your own, such as an installer you have
doubts about:

```
aftermath run ./install.sh
aftermath undo last
```

To have `aftermath` in your terminal: `uv tool install git+https://github.com/JOSHI53/Aftermath`

## Privacy

Everything stays on your computer. Aftermath has no telemetry, no account and no
dependencies, and opens no network connections of its own.

Its notes are in `~/.local/state/aftermath`, readable only by you. They include copies of
files from before Claude changed them, so if a dotfile holds a token, the copy does too.
Everything is deleted after 30 days, or right away with `aftermath purge`.

## Limits

- macOS and Linux only. Windows isn't supported yet.
- Homebrew, apt, dnf and pacman can't go back to an older version, so an upgrade is
  listed but can't be undone.
- Undo removes the thing, not what it did. Rows written to a database stay written.
- It sees this machine only, not what happens over SSH.
- macOS hides who started some of Apple's own programs. A server run by one of those can be
  missed. One run by node, Homebrew's Python or Postgres isn't.
- It is there for accidents. It isn't a sandbox and won't stop a harmful command.

<details>
<summary>How much does it slow Claude down?</summary>

<br>

A command takes about 0.1 seconds longer on GitHub's M1 Macs, and up to 0.35 on its much slower
Intel one. Half of that is the look before it, the other half the look after. A command that
only reads, like `git status` or `cat`, costs a quarter to a third of that. `/aftermath doctor`
measures it on your machine.

</details>

<details>
<summary>How does it know which session started a server?</summary>

<br>

Claude Code and Copilot put a session id into the environment of every command, and programs
pass that on to what they start. A dev server can be traced to its session days later, with no
guessing by name.

</details>

<details>
<summary>Settings</summary>

<br>

`~/.config/aftermath/config.json`. All of it is optional, and these are the defaults:

```json
{
  "notify": true,
  "backup": true,
  "max_backup_mb": 20,
  "retention_days": 30,
  "ignore": []
}
```

`ignore` takes paths and names with `*`, such as `"~/scratch/*"` or `"npm:typescript"`.
`/aftermath doctor` shows what is being watched, how long it takes, and whether anything
went wrong.

</details>

## Contributing

Found something Claude left behind that Aftermath missed? That's the most useful bug
report there is: [tell me about it](https://github.com/JOSHI53/Aftermath/issues/new/choose).
Adding a package manager usually takes a few lines, and [CONTRIBUTING.md](CONTRIBUTING.md)
shows how.

If Aftermath saved you a cleanup, a star helps other people find it.
