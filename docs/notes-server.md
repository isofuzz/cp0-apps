# Notes server (optional)

The `notes` app works with no server: notes are written to `~/notes-outbox` on the device and stay
there. If you run an Obsidian vault (or any folder of Markdown) on another machine, the app can ship
notes to it and read from it over ssh. The device never holds a copy of the vault.

Two ssh keys on the device, each locked on the server to one forced command (`command="..."` in
`authorized_keys`), so a stolen device can't do more than these verbs:

| key (device) | server command | does |
|---|---|---|
| `~/.ssh/cp0_notes_drop` (`NOTES_DROP_KEY`) | the write-only drop | `ping`; `put` with a JSON batch on stdin |
| `~/.ssh/cardputer-read` (`NOTES_READ_KEY`) | the read-only reader | `list`, `read`, `search`, `recent`, `find`, `ping` + one argument |

Settings: `NOTES_DROP_HOST` and `NOTES_READ_HOST` (`user@host`). Unset means that half is off.

## Drop protocol

`put` reads `{"items": [{"id": "...", "path": "Folder/Note.md", "data": "<base64>"}]}` and answers
`{"ok": ["id", ...], "rejected": {"id": "reason"}}`. The device deletes a file only after its id comes
back in `ok`; a rejected file moves to `~/notes-outbox/.rejected/`. The server must refuse paths that
escape the vault (`..`, absolute paths) and must never overwrite: a name clash becomes
`Name (cardputer).md`, and daily logs append.

## Reader protocol

One verb and one argument per call; the reply is JSON on stdout (max 4 MB), or `{"error": "..."}`
with exit 1 when the server refuses.

A reference server script is not published yet. `apps/notes/install.sh` registers the device keys
when you pass `VAULT=user@host` plus `DROP_CMD` / `READ_CMD`, the commands that install a key on your
server.
