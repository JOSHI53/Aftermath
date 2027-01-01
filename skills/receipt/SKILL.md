---
name: receipt
description: Print a shareable receipt of everything past sessions have left on this machine, with counts and sizes only. Use when the user asks for their Aftermath receipt.
argument-hint: "[--save receipt.png]"
allowed-tools: Bash("${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" receipt *)
disable-model-invocation: true
---

!`"${CLAUDE_PLUGIN_ROOT}/scripts/aftermath" receipt $ARGUMENTS 2>/dev/null`

If you see a command above and no receipt, this app didn't run it. Run `scripts/aftermath receipt` yourself, by its full path in the plugin's folder (two levels above this skill's folder), with whatever the user added.

Show the user the receipt above exactly as printed, in a code block, with nothing before it.

After it, say where the image was saved if a path is shown. If not, add one line: `/aftermath:receipt --save receipt.png` saves it as an image.
