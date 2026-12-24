"""Keeps the machine the tests run on out of view.

It may have packages that were installed a minute ago, dev servers left by real
sessions, or a second run of these tests going on.
"""

from aftermath import collect, procs


def only_inside(base, run):
    """See only packages under `base`, and only processes whose session id ends in `run`."""
    for kind in collect.ALL:
        kind.roots = (lambda real: lambda: [root for root in real() if root.startswith(base)])(kind.roots)
    real_table = procs.table

    def table():
        found = real_table()
        for process in found.values():
            if not process.session.endswith(run) and not process.session.startswith("run-"):
                process.marked = False
        return found

    procs.table = table
