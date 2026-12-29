# Headless app CLIs: the cp0 JSON convention

To RUN them, use `cp0-tool APP CMD` and the `tools` skill: it lists every app's
commands by launcher folder, generated from the CLIs themselves (`cp0-tool
--refresh`). This file is for WRITING or fixing one.

## The convention (every `apps/<app>/cli.py`)
- The module docstring is the documentation: indented command lines like
  `    cp0-<app> scan [--secs N]   # what it returns, how long it takes`, then a
  paragraph on sample vs real mode and safety. `cp0-tool --refresh` turns those
  lines into the agent's skill files, so keep them accurate and short; deeper
  indented lines continue a command's comment.
- One JSON object on stdout, nothing else: `{"ok": true, ...}` on success,
  `{"ok": false, "error": "..."}` on failure, non-zero exit on failure. Use
  `ensure_ascii=False`. Keep the default output short (counts, a summary line,
  flagged items); put full lists behind a flag like `--all`. Small models read this.
- The logic lives in a UI-free module (`<app>.py`, `backend.py`, `reader.py`...).
  The CLI only calls it and never draws.
- Sample vs real: the CLI sets `CP0_HEADLESS=1`. The shared gate is "fake when
  headless and `CP0_REAL` isn't 1" (or `CP0_FAKE=1` forces the sample).
  `cp0-tool` sets `CP0_REAL=1`; a few older CLIs instead document "run with
  `CP0_HEADLESS=0`" for real hardware, and `cp0-tool` honours that sentence.
- Anything that transmits, types, or changes a real device refuses without
  `--yes`. Attack steps (spoofing, deauth, evil twin, keystroke injection) stay
  out of the CLI entirely, or the CLI is sample-only: the real action lives
  behind the app's on-screen confirm.
- A `selftest` subcommand: headless assertions, touches nothing.
- Shared LAN helpers (arp-scan with vendors, NetBIOS names, quick port check):
  `sdk/python/lanscan.py`.
