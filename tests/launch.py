"""Runs the command line tool for a test, seeing only what the tests set up."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aftermath import cli, hooks, procs  # noqa: E402
from tests.machine import only_inside  # noqa: E402

BASE = os.path.dirname(os.environ["AFTERMATH_HOME"])
only_inside(BASE, os.path.basename(BASE))
real_leftovers = procs.leftovers
procs.leftovers = lambda session=None, minimum_age=1.0, processes=None, busy=None: real_leftovers(session, -2, processes, busy)
sys.exit(hooks.main() if sys.argv[1:2] == ["hook"] else cli.main())
