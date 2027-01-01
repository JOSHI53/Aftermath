---
name: report
description: Show what this session changed on this machine outside the repo, such as global packages, Docker containers, processes still running and dotfiles, and what can be undone. Use when the user asks what was installed, changed or left running on their computer.
argument-hint: "[--all]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" report *)
---

!`"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" report --session ${CLAUDE_SESSION_ID} $ARGUMENTS`

If you see a command above and no report, this app didn't run it. Run `scripts/aftermath report` yourself, by its full path in the plugin's folder (two levels above this skill's folder), without `--session` and with whatever the user added.

Show the user the report above exactly as printed, in a code block. Don't summarise it or repeat it in other words.

If something in it can be undone, end with one line: they can type `/aftermath:undo`, or tell you which numbers. Don't undo anything until they ask.
