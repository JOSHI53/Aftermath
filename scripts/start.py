import os
import sys

if sys.version_info < (3, 8):
    if sys.argv[1:2] == ["hook"]:
        sys.exit(0)
    sys.exit("Aftermath needs Python 3.8 or newer. This is Python %d.%d." % sys.version_info[:2])
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # last, so that Python's own modules are found first

if sys.argv[1:2] == ["hook"]:
    from aftermath.hooks import main  # the short way in: loading everything else would double the time
else:
    from aftermath.cli import main

sys.exit(main())
