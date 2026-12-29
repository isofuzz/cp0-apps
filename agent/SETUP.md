# Setting up the agent app with your own backends

The agent app (and the flasher's workbench) is pi (`pi-rust`) with a screen,
a camera and a microphone. What it talks to is yours to choose, in one file:

    ~/.config/cp0/agent-providers.toml

Start from `agent-providers.example.toml` in this folder. Every table is
optional. With no file at all the app still runs: models come from pi's own
`~/.pi/agent/models.json` (pi's default model first) and speech from the
older settings in `~/.config/cp0/settings` (`VOICE_URL`, `AGENT_STT_URL`,
`AGENT_TTS_URL`). The module that reads it is `sdk/python/cp0providers.py`.

## Models (`[[model]]`)

The models `alt` cycles through and `shift+alt` lists, in order. The first
one is the default every time the app opens. `id` is `provider/model` as pi
knows it.

| field | what it changes |
|---|---|
| `label`, `place` | the "label · place" shown in the title, under every answer and in the picker (`qwen · compute`). `place` goes through `[places]`, so you name your machines once. |
| `cloud` | `true`: the turn runs with your private files hidden (mount namespace, `[privacy]`), without your location and without private skills; the model is told its notes are off. Default: worked out from the URL (a private, mesh or loopback address is local). |
| `vision` | `false`: the camera still takes photos, but a photo question says "<model> can't see images" and isn't sent. Default: `input` in models.json. |
| `tools` | `false`: chat only (`--no-tools`), for models without tool calling. |
| `thinking` | how hard the model reasons before it answers: `off`, `minimal`, `low`, `medium`, `high`. Higher is smarter and slower. Default: the `AGENT_THINKING` setting, else `low`. |
| `kind = "openai"` + `base_url` | a plain OpenAI-compatible server pi doesn't know: the app adds it to models.json on start (only when something differs). `fallback_url` is used while `base_url` answers 404. `context` (tokens) lets pi compact long chats in time. |
| `token_file`, `key_env` | a bearer token for that server, read from the file and put in that model's turns only, as the environment variable pi reads (`key_env`). Never in argv, never in models.json, hidden from cloud turns. |
| `status_url`, `wake` | a model on a machine that sleeps: the title says `asleep` / `gaming`, and asking it wakes the host (`wake = "voice"`: the voice front's `/wake`; or a URL to POST to) and holds the message until it's up (`alt` sends it to the next model instead). Nothing wakes it otherwise. |

## Voice (`[voice]`)

| `kind` | what you get |
|---|---|
| `"none"` (or nothing configured) | type mode only; dictate and talk are hidden. |
| `"openai"` | `stt_url`: a Whisper-style `/v1/audio/transcriptions` (comma list: the first that answers); `tts_url`: an OpenAI `/v1/audio/speech` (e.g. speaches with Kokoro). Takes go up when you release space. No TTS: dictate works, talk answers stay text. |
| `"voice-front"` | a server with the handheld API (`/v1/device/transcribe`, `/speak`, `/ping`, `/wake`, bearer `token_file`): takes stream while you talk (the words are back ~0.4 s after release), answers come as Opus. `[[voice.hosts]]` lists where speech may run (sent as `X-Voice-Host`, plus that host's `headers`); with two or more, the picker shows them in dictate and talk mode and the title says `voice · <label>` for a moment. |

`vocabulary` (any kind with a voice front): a short comma list of names and jargon your speech-to-text should expect (`"Meshtastic, LoRa, I2C"`), sent as `X-Voice-Prompt`, at most 200 characters.

Talk mode is the same agent by voice: whatever model you picked answers with
all its tools; the answer shows in full and is read out (code and tables stay on screen).

## Privacy (`[privacy]`)

Everything here switches off cleanly when it's not set.

- `cloud_hide`: paths a cloud turn can't read even with a shell (your notes,
  chat logs, keys). pi's private sessions and private skills are always on the
  list. Needs passwordless `sudo unshare`; if hiding fails the turn isn't sent.
- `private_skills`: a folder of skills given to local models only (default
  `~/.pi/agent/private-skills`, skipped if it doesn't exist).
- `markers`: words in a tool call that mean the chat touched personal data;
  such a chat moves to `sessions-private` and won't continue on a cloud model.
- `cloud_note`: what a cloud model is told about what's switched off.
- Location (GPS via gpsd, or the `LOCATION` setting) goes to local models
  only, never to cloud ones.

## Build hosts (`[[builder]]`, the flasher)

Servers running the `arduino-build` image; the first is the default, a host
that doesn't answer falls through to the next. Without any: the setting
`FLASHER_BUILDERS`, else `http://localhost:8095`.

## Checking it

    python3 -c "import cp0providers as p; print(p.model_order(), p.voice()['kind'], p.privacy()['cloud_hide'])"

Settings still win where they exist (`AGENT_MODELS`, `FLASHER_MODELS`,
`VOICE_HOST`), so an old setup keeps working while you move it over.
