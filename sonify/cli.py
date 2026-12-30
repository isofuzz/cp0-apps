#!/usr/bin/env python3
"""sonify from a shell. `python3 cli.py selftest` runs the headless checks on
simulated hardware: the octave sound on every source, and the near-field probe
engine on a fake circuit board."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv):
    if argv[:1] != ["selftest"]:
        print("usage: cli.py selftest")
        return 2
    import probe
    import sources
    fails = sources.selftest() + probe.selftest()
    print("sonify selftest: %s" % ("ok" if not fails else "FAIL\n  " + "\n  ".join(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
