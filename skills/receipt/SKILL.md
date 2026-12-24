---
description: Print a shareable receipt of everything Claude Code has left on this machine, with counts and sizes only. Use when the user asks for their Aftermath receipt.
argument-hint: "[--save receipt.png]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" receipt *)
disable-model-invocation: true
---

!`"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" receipt $ARGUMENTS 2>/dev/null`

Show the user the receipt above exactly as printed, in a code block, with nothing before it.

After it, say where the image was saved if a path is shown. If not, add one line: `/aftermath:receipt --save receipt.png` saves it as an image.
