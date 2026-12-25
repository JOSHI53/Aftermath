# Changelog

## 0.2.2

In the Claude desktop app and VS Code:

- The note after a turn points to `/aftermath`, as it does in the terminal.
- The open list updates on its own, so a server that has stopped leaves it.

Several sessions that start at the same moment, right after the install, no longer get in
each other's way.

The README says how to install it in the desktop app.

## 0.2.1

Two fixes for the Mac:

- A server that a script started could be listed twice.
- VS Code, Chrome and other apps with a space in their name could be listed as left
  running after Claude opened them.

## 0.2.0

First public version.

- Notes what Claude changes outside your repo: packages, containers, leftover
  processes, dotfiles, cron jobs, login items, and what left your machine.
- `/aftermath` opens a live pane with an Undo button for each change.
- `/aftermath:undo` shows the exact steps and runs nothing until you approve them.
- `/aftermath:scan` finds what earlier sessions left behind, from before you
  installed this.
- `/aftermath:receipt` prints a till receipt of it all, with counts only.
