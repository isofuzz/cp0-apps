---
name: notes
description: Write to and read the user's Obsidian vault. Use for "add this to my notes under Research/x/specs.md", "append that to my Cardputer/doodad notes", "save this research", "make a note at ...", "take a note", "log ...", and for "my notes", "search my notes for ...", "read my note on ...", "what did I write about ...". `cp0-vault` (append / write / search / read). On a cloud model only Research/ is reachable; that is enforced by the vault.
---

# notes: the vault through cp0-vault

## Save research or text to a note (the main use)
```
cp0-vault append "Research/my-doodad/specs.md" --heading "Power" --body "TEXT"
cp0-vault write  "Research/my-doodad/specs.md" --heading "Specs" --body "TEXT"
```
- `append` adds a `## heading` section to the END of the note, and makes the note
  (and its folders) if it doesn't exist. Nothing already in the note changes.
  Use it whenever the user says "add to", "append", "put under", "save in" a note.
- `write` makes a new note. If that path already exists the vault keeps both (the
  new one lands as "specs (cardputer).md"), so for an existing note use `append`.
- Path: what the user said, vault-relative, ".md" optional. "my doodad notes" with
  no folder: `cp0-vault search doodad` or `cp0-vault list Research` first and
  pick the matching note; if there is none, make `Research/<topic>/<name>.md`.
- Body: what the user asked to save, written as clean notes: facts, numbers,
  units, one source line per source ("Source: <url>"). Short markdown is fine
  here (it's for Obsidian, not the screen). Don't invent anything.
  For long text: write it to ~/tmp/note.md with the write tool, then
  `--body-file ~/tmp/note.md`, then delete the file.
- Reply in one line: "Saved to Research/my-doodad/specs.md (Power)."

## Quick notes (local model only)
`cp0-notes new log --heading "buy solder" --body "Buy solder."` (today's log),
`cp0-notes new idea --title "..." --body "..."`. Always pass `--body`.

## Read (only when asked; reply with the gist in a few lines)
```
cp0-vault search WORDS      notes mentioning all the words (2-12 s)
cp0-vault read PATH|NAME    a note's text (first ~6 kB; --full for more)
cp0-vault list [FOLDER]     what's in a folder
cp0-vault recent            notes changed last
```
- Search first, read the one or two notes that fit, answer from them, name the note.
- Never put note text in a web search.

## Cloud model ("cloud model this turn" in the message)
Only `Research/...` paths work, for reading and writing; the vault refuses the
rest. Anything else (logs, ideas, other folders, todos, calendar): say it needs
the local model (alt), in one line. Don't try other ways around it.

Errors: "error: ... (offline)" = the vault isn't reachable; local writes still
queue and ship later. A local write says "queued"; a cloud write "saved in the vault".
