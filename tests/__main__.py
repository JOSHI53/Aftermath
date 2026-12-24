"""Runs the test files side by side: `python3 -m tests`, or `python3 -m tests undo scan` for some of them.

They mostly wait for processes to start and stop, so this takes a fraction of
the time. `python3 -m unittest` runs the same tests one after another.
"""

import glob
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))


def run(name):
    started = time.time()
    done = subprocess.run([sys.executable, "-m", "unittest", "tests." + name], cwd=os.path.dirname(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return name, done.returncode, done.stdout.decode("utf-8", "replace"), time.time() - started


def main(wanted):
    names = sorted(os.path.basename(p)[:-3] for p in glob.glob(HERE + "/test_*.py"))
    names = [n for n in names if not wanted or any(w in n for w in wanted)]
    failed, started = [], time.time()
    with ThreadPoolExecutor(max(4, os.cpu_count() or 1)) as pool:
        for finished in as_completed([pool.submit(run, n) for n in names]):
            name, code, text, took = finished.result()
            print("%s  %-13s %5.1f s   %s" % ("FAIL" if code else "ok  ", name, took, text.strip().splitlines()[-1]), flush=True)
            if code:
                failed.append(name)
                print(text, flush=True)
    print("\n%d of %d files passed in %.0f s" % (len(names) - len(failed), len(names), time.time() - started))
    return 1 if failed or not names else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
