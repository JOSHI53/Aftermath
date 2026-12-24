"""Runs the command line tool for a test, without this machine's own processes in view.

The tests may themselves run inside Claude Code, on a machine with dev servers
left by real sessions, or beside another run of the tests.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aftermath import cli, hooks, procs  # noqa: E402

RUN = os.path.basename(os.path.dirname(os.environ["AFTERMATH_HOME"]))
real_table, real_leftovers = procs.table, procs.leftovers


def table():
    found = real_table()
    for process in found.values():
        if not process.session.endswith(RUN) and not process.session.startswith("run-"):
            process.marked = False
    return found


procs.table = table
procs.leftovers = lambda session=None, minimum_age=1.0, processes=None: real_leftovers(session, -2, processes)
sys.exit(hooks.main() if sys.argv[1:2] == ["hook"] else cli.main())
