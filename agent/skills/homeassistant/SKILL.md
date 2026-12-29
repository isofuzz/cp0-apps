---
name: homeassistant
description: Control and query the user's Home Assistant (whatever it has today: lights, switches, plugs, climate, sensors, media, scripts, the weather) with the `ha` helper. Use for any home or device-control request, typed or spoken, like "turn off the <room> light", "what's the temperature", "is the <thing> on", "set <thing> to 5".
---

# Home Assistant

The house changes: devices, names and rooms come and go. Nothing about it is
written here; always look it up live with `ha` before acting. Names in quotes
below are placeholders, not real entities.

The helper is `~/.pi/agent/skills/homeassistant/ha` (call it `ha` below). It
reads `HOME_URL` from `~/.config/cp0/settings` and the token file itself; you
never need the token, never read or print `~/.config/cp0/tokens/ha-token`.

```
ha ls [WORDS] [--all]        what exists: "Name: state (entity_id, Area)"
ha get TARGET                one entity in detail (attributes, last change)
ha on|off|toggle TARGET      switch it; prints the new state
ha set TARGET VALUE          by domain: light brightness %, number, humidifier
                             target %, thermostat temp, fan %, volume 0-100, option
ha set TARGET ATTR VALUE     ATTR = brightness|kelvin|color|mode|preset|source
ha call DOMAIN.SERVICE [TARGET] [key=value ...]   anything else
ha say "SENTENCE"            HA's own built-in assistant (simple intents only)
ha areas                     the rooms
```

TARGET is an entity_id (several allowed) or plain words ("<room> lamp").
Exit 2 = ambiguous or no match: it prints the candidates; pick the one the user
meant and rerun with its entity_id, or `--all` when they meant all of them.

## How to work

1. Not sure what exists? `ha ls WORD` (a room, a kind of thing like "lamp" or
   "temperature") first. Never guess entity ids.
2. Act, then answer from the helper's output: it prints the state after the
   change. One short line back, e.g. "<Room> lamp is off." The reply is shown
   on a tiny screen and often spoken aloud: no ids, no lists, no markdown.
3. Questions ("what's the temperature", "is the <thing> on"): `ha get` or `ha ls` and
   answer with the value. Round numbers ("47 percent").
4. "The light" in a room means its main light, which may be a lamp on a smart
   plug (a `switch`), not an appliance's small indicator light. Check
   `ha ls <room>` and pick. "All the lights": look for a script (`ha ls all`)
   or use `--all`.
5. Unavailable/unknown means the device is offline: say so, don't retry in a loop.

## Ask first

Locks, alarms, garage doors, gates, covers, valves and sirens: the helper
refuses without `--yes` (exit 3). Ask the user in one line, and only rerun with
`--yes` after they say yes in this chat. Don't change automations, restart Home
Assistant or call admin services unless they asked for exactly that.

## Errors

- "unreachable": the server is down or this device is off the VPN/Wi-Fi.
- "refused the token": the token was revoked; the user re-issues it from the
  home-assistant repo (`scripts/ha-device-token.py`).
- "HOME_URL is not set": add it to `~/.config/cp0/settings`.
