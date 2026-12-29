"""Draw every figure: runs each figsrc/<name>.py (except fig.py and this file)."""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for fn in sorted(os.listdir(HERE)):
    if fn.endswith(".py") and fn not in ("fig.py", "build.py"):
        runpy.run_path(os.path.join(HERE, fn), run_name="__main__")
        print("drew", fn[:-3])
