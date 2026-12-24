# What did Claude Code install on my computer?

Git shows what Claude Code changed in your project. The packages, containers, servers and
shell settings it left elsewhere are not in there. This is how to find them by hand on macOS
and Linux. [One command](#the-short-way) does the same.

## 1. Read Claude Code's own log

Claude Code keeps every session for 30 days in `~/.claude/projects`. With
[jq](https://jqlang.org), this lists the install commands in them:

```sh
find ~/.claude/projects -name '*.jsonl' -exec jq -r 'select(.type == "assistant")
  | .message.content[]? | select(.name? == "Bash") | .input.command' {} + |
  grep -E '(^|[ ;&|(])(brew|npm|pnpm|yarn|pip3?|pipx|uv|cargo|gem|go|apt|apt-get|dnf|docker) (-g |global |tool )?(install|i|add|run|pull) ' |
  sort -u
```

What a script such as `./setup.sh` installed doesn't show up here. The next steps find that.

## 2. Is something still running?

A dev server can outlive the session that started it. The next one then fails with
`EADDRINUSE: address already in use`. To see what is listening, and on which port:

```sh
lsof -nP -iTCP -sTCP:LISTEN
```

Programs that Claude Code started carry its mark in their environment:

```sh
ps -axwwE -o pid,command | grep '[C]LAUDECODE=1' | cut -c1-120    # macOS
ps axeww -o pid,command | grep '[C]LAUDECODE=1' | cut -c1-120     # Linux
```

MCP servers of a session that is still open are in this list too, so leave those. Stop
anything else with `kill` and its number. `kill -9` gives a program no chance to save, so keep
it for one that ignores the first.

## 3. New packages

Newest first:

```sh
ls -lt "$(brew --cellar)" | head                       # Homebrew
ls -lt "$(brew --caskroom)" | head                     # Homebrew apps
ls -lt "$(npm root -g)" | head                         # npm -g
ls -lt ~/.local/share/uv/tools ~/.local/share/pipx/venvs ~/.cargo/bin ~/go/bin 2>/dev/null
grep '^Commandline' /var/log/apt/history.log | tail    # Debian and Ubuntu
```

An upgrade renews the date too, so a recent date doesn't prove that a package is new. Before
you remove one, ask whether anything else needs it, for example with
`brew uses --installed jq`.

## 4. Docker

```sh
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.CreatedAt}}\t{{.Status}}'
docker images
docker volume ls
```

A volume can hold a database. Once removed, its data is gone, so look inside first.

## 5. Shell settings

Dotfiles that changed in the last week:

```sh
find ~ -maxdepth 1 -name '.*' -type f -mtime -7
```

A line that a command appended is at the end of the file: `tail ~/.zshrc`.

## The short way

[Aftermath](../README.md) reads the same sessions, checks what is still there, and changes
nothing:

```sh
uvx --from git+https://github.com/JOSHI53/Aftermath aftermath scan
```

As a plugin for Claude Code it notes such changes when they happen, and can undo them after
showing you every step.
