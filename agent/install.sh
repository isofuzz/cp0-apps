#!/bin/sh
# Install the pi agent on the CardputerZero: the pi-rust binary (Rust port of
# pi), the launcher entry, the chat wrapper, context, settings and skills.
#
# pi-rust is a prebuilt aarch64-linux binary (glibc 2.28+), verified against a
# pinned minisign key by its own installer. It reuses ~/.pi/agent (settings,
# auth.json, models.json, skills, AGENTS.md), so there is no Node/npm anymore.
# The launcher entry needs sudo: SUDO_PW is fed to sudo -S (device sudo is
# passwordless, so an empty value is fine).
#
# Then, if a private overlay exists (CP0_SITE_AGENTS, default ../../site/agents;
# the doodad-site repo's agents/ folder, not part of this app):
#   AGENTS.md       -> ~/.pi/agent/AGENTS.md (pi loads it in every session)
#   skills/<name>/  -> ~/.pi/agent/skills/<name>/ (replaced). A skill's
#                      build-references.sh runs here first and is not copied.
set -e
HOST=${HOST:-cardputer}
DIR="$(cd "$(dirname "$0")" && pwd)"
SITE=${CP0_SITE_AGENTS:-"$DIR/../../site/agents"}

# pi-rust binary (prebuilt arm64; skipped if already installed). Needs minisign
# for signature verification and stages the ~25 MB download in ~ (the /tmp
# tmpfs is only 32 MB). --keep-existing-pi installs as `pi-rust`, leaving any
# `pi` alone; the chat wrapper calls `pi-rust` explicitly.
ssh "$HOST" 'export PATH=$HOME/.local/bin:$PATH
  if ! command -v pi-rust >/dev/null 2>&1; then
    command -v minisign >/dev/null 2>&1 || sudo apt-get install -y -q minisign
    mkdir -p ~/scratch/pi-install-tmp
    TMPDIR=~/scratch/pi-install-tmp \
      sh -c "curl -fsSL https://raw.githubusercontent.com/Dicklesworthstone/pi_agent_rust/main/install.sh | bash -s -- --keep-existing-pi"
  fi'

# launcher entry, chat wrapper, ~/AGENTS.md (+ ~/CLAUDE.md -> AGENTS.md).
# ~/AGENTS.md and ~/CLAUDE.md are only replaced when absent, when they are this
# installer's own copy (the cp0-agents-install marker line in agents/AGENTS.md)
# or already identical; anything else is moved aside to NAME.bak-<time> first.
ssh "$HOST" "mkdir -p ~/.local/bin ~/scratch ~/.pi/agent/skills ~/.pi/agent/sessions"
scp -q "$DIR/cp0-pi" "$HOST:.local/bin/"
scp -q "$DIR/AGENTS.md" "$HOST:scratch/cp0-agents-AGENTS.md"
scp -q "$DIR/pi.desktop" "$HOST:scratch/cp0-pi.desktop"
ssh "$HOST" 'chmod +x ~/.local/bin/cp0-pi
  MARK=cp0-agents-install; new=~/scratch/cp0-agents-AGENTS.md; stamp=$(date +%Y%m%d-%H%M%S)
  ours() { [ ! -e "$1" ] && [ ! -L "$1" ] || grep -q "$MARK" "$1" 2>/dev/null || cmp -s "$1" "$new"; }
  aside() { mv "$1" "$1.bak-$stamp" && echo "kept your existing $1 as $1.bak-$stamp"; }
  ours ~/AGENTS.md || aside ~/AGENTS.md || exit 1
  mv "$new" ~/AGENTS.md; new=~/AGENTS.md
  if [ -L ~/CLAUDE.md ] && [ "$(readlink ~/CLAUDE.md)" = AGENTS.md ]; then :
  elif ours ~/CLAUDE.md; then rm -f ~/CLAUDE.md
  else aside ~/CLAUDE.md || exit 1; fi
  ln -sf AGENTS.md ~/CLAUDE.md'
printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" ~/scratch/cp0-pi.desktop && sudo -S -p '' install -m644 ~/scratch/cp0-pi.desktop /usr/share/APPLaunch/applications/pi.desktop && rm ~/scratch/cp0-pi.desktop"

# system prompt (the wrapper appends it) + settings (pi-rust schema).
# NOTE: ~/.pi/agent/models.json (provider defs + API keys) and auth.json are set
# up on-device by the user; this installer never writes secrets. The cloud
# provider key in models.json must be "ollamacloud", NOT "ollama" -- pi-rust
# reserves "ollama" for a built-in local server (localhost), which would hang.
scp -q "$DIR/APPEND_SYSTEM.md" "$HOST:.pi/agent/APPEND_SYSTEM.md"
# the user's own notes (APPEND_USER.md, edited via the config portal / cp0-skill)
# are appended to the live prompt, same as `cp0-skill deploy append` does. They
# are resolved like the app and cp0-skill do: AGENT_USER_NOTES (a path on this
# machine; a path under your home is also copied to the same place under the
# device's home, a differing device copy kept aside; set AGENT_USER_NOTES in the
# device's settings to match), else a private overlay's copy ($SITE), else the
# blank template next to this script.
NOTES=${AGENT_USER_NOTES:-}
if [ -n "$NOTES" ] && [ -f "$NOTES" ]; then
  case "$NOTES" in
    "$HOME"/*)
      REL=${NOTES#"$HOME"/}
      scp -q "$NOTES" "$HOST:scratch/cp0-append-user.md"
      ssh "$HOST" "f=\"\$HOME/$REL\"; mkdir -p \"\$(dirname \"\$f\")\"
        if [ -f \"\$f\" ] && ! cmp -s \"\$f\" ~/scratch/cp0-append-user.md; then
          b=\"\$f.device-\$(date +%Y%m%d-%H%M%S)\"; cp -p \"\$f\" \"\$b\" && echo \"kept the device copy of your notes as \$b\"; fi
        cp ~/scratch/cp0-append-user.md \"\$f\"" ;;
    *) echo "note: AGENT_USER_NOTES is outside your home; not copied to the device" ;;
  esac
else
  NOTES="$SITE/APPEND_USER.md"; [ -s "$NOTES" ] || NOTES="$DIR/APPEND_USER.md"
fi
if [ -s "$NOTES" ]; then
  scp -q "$NOTES" "$HOST:scratch/cp0-append-user.md"
  ssh "$HOST" 'if grep -q "[^[:space:]]" ~/scratch/cp0-append-user.md 2>/dev/null; then { printf "\n\n"; cat ~/scratch/cp0-append-user.md; } >> ~/.pi/agent/APPEND_SYSTEM.md; fi'
fi
ssh "$HOST" 'rm -f ~/scratch/cp0-append-user.md'
# The overlay's model defaults win over the public ones.
SETTINGS_JSON="$SITE/settings.json"; [ -s "$SETTINGS_JSON" ] || SETTINGS_JSON="$DIR/settings.json"
scp -q "$SETTINGS_JSON" "$HOST:.pi/agent/settings.json"

# TUI theme: the cp0 house palette (black bg, white text, yellow accent). Drop
# the old TS-pi gx-retro theme, whose schema pi-rust rejects (a startup warning).
ssh "$HOST" "mkdir -p ~/.pi/agent/themes && rm -f ~/.pi/agent/themes/gx-retro.json"
scp -q "$DIR/themes/cp0.json" "$HOST:.pi/agent/themes/cp0.json"

# skills (pi-rust reads SKILL.md folders under ~/.pi/agent/skills)
# (sitrep is gone: its scans live in lanwatch/opsec, reached through the tools skill)
ssh "$HOST" "rm -rf ~/.pi/agent/skills/cardputer ~/.pi/agent/skills/security ~/.pi/agent/skills/knowledge ~/.pi/agent/skills/homeassistant ~/.pi/agent/skills/sitrep ~/.pi/agent/skills/tools ~/.pi/agent/skills/notes ~/.pi/agent/private-skills/notes ~/.local/bin/sitrep && mkdir -p ~/.pi/agent/skills/cardputer ~/.pi/agent/skills/security ~/.pi/agent/skills/knowledge ~/.pi/agent/skills/homeassistant ~/.pi/agent/skills/tools ~/.pi/agent/skills/notes"
scp -q "$DIR/skills/cardputer/"*.md "$HOST:.pi/agent/skills/cardputer/"
scp -q "$DIR/skills/security/SKILL.md" "$HOST:.pi/agent/skills/security/SKILL.md"
scp -q "$DIR/skills/knowledge/SKILL.md" "$HOST:.pi/agent/skills/knowledge/SKILL.md"
scp -q "$DIR/skills/homeassistant/SKILL.md" "$DIR/skills/homeassistant/ha" "$HOST:.pi/agent/skills/homeassistant/"
ssh "$HOST" "chmod +x ~/.pi/agent/skills/homeassistant/ha && ln -sf ~/.pi/agent/skills/homeassistant/ha ~/.local/bin/ha"
# tools: every app's CLI via cp0-tool. cp0-tool runs from the device's ~/apps
# clone (so `git pull` there updates it) and writes the per-folder files of the
# skill from the apps' own docstrings and the live home layout.
scp -q "$DIR/skills/tools/SKILL.md" "$DIR/skills/tools/recipes.txt" "$HOST:.pi/agent/skills/tools/"
ssh "$HOST" "ln -sf ~/apps/agents/cp0-tool ~/.local/bin/cp0-tool && ~/.local/bin/cp0-tool --refresh"
# cp0-skill: edit the agent's own skills/prompt by hand (source in this clone ->
# ~/.pi live copy). Runs from ~/apps like cp0-tool, so `git pull` updates it.
ssh "$HOST" "chmod +x ~/apps/agents/cp0-skill && ln -sf ~/apps/agents/cp0-skill ~/.local/bin/cp0-skill"
# notes: cp0-vault reads and writes the vault. Local turns: the notes reader's key and the
# outbox; cloud turns: ~/.ssh/cp0_research, which the vault confines to Research/
# (VAULT_RESEARCH_CMD below registers it on your notes server).
scp -q "$DIR/skills/notes/SKILL.md" "$HOST:.pi/agent/skills/notes/"
ssh "$HOST" 'ln -sf ~/apps/agents/cp0-vault ~/.local/bin/cp0-vault
  test -f ~/.ssh/cp0_research || ssh-keygen -q -t ed25519 -N "" -C cp0-research -f ~/.ssh/cp0_research'
# datasheets: cp0-tool datasheet needs pdftotext (cardputer repo system/pdf/install.sh)

# private skills: ~/.pi/agent/private-skills/<name>/, outside skills/ so pi never
# auto-discovers them. main.py adds `--skill` for each ONLY when the model is
# local; they must never reach a cloud model. Put your own in the site overlay
# ($SITE/private-skills/<name>/SKILL.md); none ship with the public apps.
for s in "$DIR"/private-skills/*/ "$SITE"/private-skills/*/; do
  [ -f "$s/SKILL.md" ] || continue
  n=$(basename "$s")
  ssh "$HOST" "rm -rf ~/.pi/agent/private-skills/$n && mkdir -p ~/.pi/agent/private-skills"
  scp -qr "${s%/}" "$HOST:.pi/agent/private-skills/$n"
done
# Optional: a notes server that confines the research key to one folder (VAULT=user@host).
if [ -n "${VAULT:-}" ] && [ -n "${VAULT_RESEARCH_CMD:-}" ]; then
  ssh "$HOST" 'cat ~/.ssh/cp0_research.pub' | ssh -o BatchMode=yes -o ConnectTimeout=8 "$VAULT" "$VAULT_RESEARCH_CMD" \
    || echo "note: couldn't register the cp0_research key on $VAULT"
fi

# site overlay
[ -d "$SITE" ] || exit 0
echo "site overlay: $SITE"
if [ -f "$SITE/AGENTS.md" ]; then
  scp -q "$SITE/AGENTS.md" "$HOST:.pi/agent/AGENTS.md"
fi
for s in "$SITE"/skills/*/; do
  [ -f "$s/SKILL.md" ] || continue
  n=$(basename "$s")
  if [ -f "$s/build-references.sh" ]; then sh "$s/build-references.sh"; fi
  ssh "$HOST" "rm -rf ~/.pi/agent/skills/$n"
  scp -qr "${s%/}" "$HOST:.pi/agent/skills/$n"
  ssh "$HOST" "rm -f ~/.pi/agent/skills/$n/build-references.sh"
done
