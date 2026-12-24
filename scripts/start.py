import os
import sys

if sys.version_info < (3, 8):
    if sys.argv[1:2] == ["hook"]:
        sys.exit(0)
    sys.exit("Aftermath needs Python 3.8 or newer. This is Python %d.%d." % sys.version_info[:2])
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aftermath.cli import main  # noqa: E402

sys.exit(main())
