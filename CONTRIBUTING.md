# Contributing

The most useful thing you can send is an example of something Claude changed on your
machine that Aftermath missed. The [issue form](https://github.com/JOSHI53/Aftermath/issues/new/choose)
asks for what is needed.

## Try your changes

```
git clone https://github.com/JOSHI53/Aftermath && cd Aftermath
claude --plugin-dir .
```

If you have the plugin installed, turn it off first with `/plugin disable aftermath`, or both
copies will watch.

## Test

```
python3 -m unittest
```

This takes about 20 seconds and touches nothing of yours: it uses a throwaway home folder and
stand-ins for `brew`, `npm` and Docker. For the pane, run `claude plugin test .`.

`tests/real.py` installs and removes real packages with the real tools. CI runs it on Linux and
macOS for every push, so there is no need to run it on your own machine.

## Add a package manager

Most of them keep one folder or file per installed package, and then it takes four short
entries. This is all there is for `dotnet tool`:

| Where | What to add |
|---|---|
| `ALL` in `aftermath/collect.py` | where to look: `FolderKind("dotnet", "dotnet tool", lambda: _home(".dotnet/tools/.store"))` |
| `_DONE_BY` in `aftermath/tracker.py` | the commands that can add or remove one: `"dotnet": _by("dotnet", "tool")` |
| `_plan_uninstall` in `aftermath/undo.py` | how to remove one: `_tool(result, ["dotnet", "tool", "uninstall", "--global", name])` |
| `_NOUNS` in `aftermath/report.py` | what to call it: `"dotnet": ".NET tool"` |

A unit test tells you if one of them is missing. Then add a case to `tests/real.py`: a command
that installs something small, and the command whose output has to be the same afterwards.

## What to keep in mind

- **Hooks must never disturb a session.** They run before and after every command, so an error
  goes to a log file, and anything slow is loaded only when it is needed. `aftermath doctor`
  shows what they cost.
- **Look, don't guess.** A change is found by comparing what is there before and after. The
  command only helps explain it.
- **Undo removes only what wasn't there before.** When in doubt it leaves the thing alone, says
  why, and gives the command to do it by hand.
- **Nothing runs that wasn't shown.** What someone approves is the exact list of steps.
- Python 3.8 and the standard library only, and no network connections.
