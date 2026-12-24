---
description: Look back through past Claude Code sessions for things they left on this machine that are still there, such as global packages, Docker images and processes still running. Use when the user asks what Claude has installed or left behind over time.
argument-hint: "[--commands]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" scan *)
---

!`"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" scan $ARGUMENTS`

Show the user the result above exactly as printed, in a code block.

Then add one line: they can type `/aftermath:scan --commands` to see how to remove each thing, or `/aftermath:receipt` for a version to share. Don't remove anything unless they ask, and then only what they name.
