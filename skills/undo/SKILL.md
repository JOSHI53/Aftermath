---
description: Undo changes Claude made outside the repo. Uninstalls packages, removes containers, stops leftover processes and restores dotfiles, after the user approves. Use when the user asks to undo, uninstall or clean up something a session left on their computer.
argument-hint: "[number, name, port, last or all]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" report *)
---

Changes still in place:

!`"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" report --session ${CLAUDE_SESSION_ID}`

What the user asked to undo: "$ARGUMENTS"

1. If that is empty, show the report in a code block, ask which numbers to undo, and wait for the answer. If the user has already said what to undo, here or earlier, don't ask again.
2. Run this once, with the numbers from the report, a name or port the user gave, `last` (what the latest command changed) or `all`:

   `"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" undo NUMBERS --session ${CLAUDE_SESSION_ID}`

   The user then gets one prompt that lists every step, so don't ask them to confirm first.
3. Say in a sentence or two what was undone and what was left, with the reason it gives.

Undo only through this command. Don't uninstall, delete or edit anything by hand instead, even if it refuses: pass on the reason and any command it suggests, and stop there.
