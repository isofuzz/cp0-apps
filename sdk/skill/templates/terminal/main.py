#!/usr/bin/env python3
"""__LABEL__: a text app in the launcher terminal (45 columns x 10 rows). input()/print()."""
print("__LABEL__")
while True:
    try:
        line = input("> ").strip()
    except EOFError:
        break
    if line in ("q", "quit", ""):
        break
    print("you said:", line)
