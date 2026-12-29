# agents: pi (Rust) on the CardputerZero

The pi coding agent on the device, as **pi-rust** — the Rust port of pi
(Dicklesworthstone/pi_agent_rust). The home screen's **agent** is a screen app
(`main.py`, cp0 SDK) that drives `pi-rust -p`, with the **camera** and **voice**
as inputs; a short system prompt; and skills for the hardware, the security
toolkit and the offline library. The older text chat (`cp0-pi`, for the
terminal) and the full TUI (`pi-rust`) are still installed.

## The agent app (`main.py`)
- Backends (models, voice, build hosts, what cloud turns can't read) come from
  `~/.config/cp0/agent-providers.toml`: see [SETUP.md](SETUP.md) and
  `agent-providers.example.toml`. This README describes this device's own setup.
- `tab` opens a live viewfinder; `space` takes the photo, which then waits for
  your question (typed or spoken) and goes with it (shrunk to 768 px, kept in
  `~/.cache/cp0-agent`, not synced). Hidden when the current model can't see
  images (`input` in models.json).
- `space` on an empty line records from the mic: the chat becomes a live
  waveform that says "hearing you" when it picks you up; `space` again sends.
  Recordings stay in memory (never on the card). Speech is turned into text by
  the voice front's `/v1/device/transcribe` (else a Whisper server, `AGENT_STT_URL`), so every
  model can take it; with neither, talk is hidden. pi gets `[voice] …`.
- **Input modes, `ctrl` switches** (kept in `~/.config/cp0/agent.json`, the
  title shows it):
  - `type` (default): as above, space-to-talk sends what you said at once.
  - `dictate`: space, speak, space: the words land in the line to fix up,
    `enter` sends; the answer is text.
  - `talk`: a spoken conversation, push-to-talk. Space starts a take (the
    red dot, LISTENING and the beep wait until the mic really delivers sound,
    0.23-0.37 s after start; a live level meter shows it hears you), space
    again sends it; after the answer it waits for space again. Optional:
    `AGENT_TALK_SILENCE=0.8` ends a take after that much quiet,
    `AGENT_TALK_FOLLOWUP=1` listens 5 s for more after a spoken answer.
    The take streams to the voice front's `/v1/device/transcribe` while you
    talk (chunked `audio/L16`, from the moment the mic opens, levelled as it
    goes; `sdk/python/voiceapi.py`), so the words are back ~0.35-0.5 s after
    the second space. A copy stays in memory: if the stream fails it goes the
    old way (`AGENT_STT_URL`). Then it's an ordinary pi turn with the model
    you picked and all its tools (no routing, no other brain): pi says "on
    it" (a `/speak` clip made once per run), is asked to open with a short
    answer written for the ear, the whole answer shows as text and the first
    paragraph is read out through `/v1/device/speak` after a cleanup for
    speech (`for_ear`: no markdown, links, MACs or emoji; IPs, units and
    symbols as words). The voice front's own chat brain (`/talk`, `/text`),
    its background jobs and its music are not used. Speech comes as Ogg Opus
    (~8 kB a sentence instead of 70-110 kB of WAV) decoded in-process with
    libopusfile via ctypes (wav16 without it; `VOICE_AUDIO` overrides).
  - Where speech runs (`shift+alt` or `/voice pc|gpu-box`, kept in
    `agent.json` as `voice_host`; setting `VOICE_HOST`): `pc` (default, the
    gaming PC's GPU; the front falls back to the GPU box when the PC is asleep or
    in a game) or `gpu-box` (CPU, slower). Sent as `X-Voice-Host` on every
    voice request (proposed by the voice side) plus `X-Voice-Engine: gpu-box`
    (live today) when it's the GPU box. The title says it for a few seconds when
    you enter talk mode or flip it: `voice · pc`, `voice · gpu-box` (`stt pc
    · tts gpu-box` if the front reports a split).
  - Hands-free (talk mode, `shift+space` or `/handsfree`; off by default,
    kept in `agent.json` as `hands_free`): the mic stays open and a small
    voice detector starts the takes. 20 ms frames: level against a room
    floor it follows (~-75 dBFS here) plus a high-band ratio that turns away
    hiss, fans and clicks; 80 ms of voice in 120 ms starts a take with the
    0.3 s before it, 0.9 s of quiet ends it (`AGENT_HF_SILENCE`). Takes with
    under 0.4 s of voice, or that come back empty or as a Whisper
    hallucination, are dropped without a word. Half-duplex: it only listens
    while the app is idle and silent (no answer playing, nothing
    typed) and 0.3 s after that, so it never hears itself. Space still
    talks by hand, and cuts an answer short. The title says `hands-free`,
    the hint `listening`; the screen stays on while it's on; leaving talk
    mode or the app closes the mic. ~3% of a core while listening.
    `AGENT_HANDS_FREE=1` turns it on
    for one run (tests) without saving.
  - Which mic: chosen fresh for every take (`voiceapi.voice_source()`), so a
    headset that connected since is used: a Bluetooth headset's mic, then a
    USB mic (`alsa_input.usb-*`), then the built-in codec (the 3.5 mm jack's
    mic is a port on it). The Bluetooth mic counts only while Settings >
    bluetooth > headphones is on, and only WirePlumber's headset loopback
    node `bluez_input.<AA:BB:..>` of a device BlueZ has bonded, connected,
    not blocked and in the Handsfree/Headset role (a phone's A2DP stream,
    also named `bluez_input.*`, never). Recording from it moves the headset
    to its 8 kHz call profile only while the take runs, back to music ~2 s
    after; the screen says `bt mic`, and the take starts at its first real
    sound (the call link sends ~0.5-1 s of silence first), so no word is
    cut. Hands-free never listens through Bluetooth unless `/btmic` (or
    `AGENT_HANDS_FREE_BT=1`; kept in `agent.json` as `hands_free_bt`) opts
    in: with no key press nothing would tell you a headset mic is open, and
    it keeps the headset in call quality the whole time hands-free listens.
  - Photo questions in talk mode: "what is this", "what am I looking at",
    "read this", "what does this say", "describe this"... (`VISUAL`) say "let
    me look", take one frame and send it with the words as an ordinary pi
    turn (shrunk to 768 px like a `tab` photo; every model in the list sees).
    The camera opens in the background when a talk take starts
    (`EarlyCam`, ~23 MB and ~12% CPU while open; `AGENT_LOOK_EARLY=0` turns
    it off), so the frame is ready 0.1 s after the words instead of ~2.7 s;
    it closes as soon as the words aren't a photo question. `tab` works in
    talk mode too: viewfinder, space takes the photo, space again asks.
  - `VOICE_WAKE=no` (setting; `CP0_VOICE_WAKE=no` for a test) sends
    `X-Voice-Wake: no` on every voice-front request and skips `/wake`, so
    nothing wakes the gaming PC. `VOICE_PUSH=no` (`CP0_VOICE_PUSH=no`) sends
    `X-Voice-Push: no`. Use both for every test.
  - A take that gives nothing says why in the chat (mic not open yet, only
    room noise, no words came back); `/takes` lists the last 20 (memory
    only): length, loudest and room level in dBFS, seconds of speech, mic
    start time, STT engine, result. This mic sits at about -78 dBFS in a
    quiet room; "hearing you" is -58 dBFS. Takes are sent whole (minus the
    mic's opening 0.1 s): trimming them to the loud parts lost quiet words.
  - `AGENT_STT_URL`/`AGENT_STT_MODEL` take comma lists: a fast GPU server
    first, an always-on one last; a server that fails is skipped for 2 min.
  - Measuring on the device without sound (and with `CP0_VOICE_WAKE=no`): `AGENT_MUTE=1` (null sinks),
    `AGENT_FAKE_MIC=take.wav` (a recording instead of the mic),
    `AGENT_TALK_LOG=1` (timing and take lines on stderr), with
    `CP0_HEADLESS=1 AGENT_REAL=1`.
- The screen redraws only when something on it changed: a frame is ~110 ms
  of the Zero's CPU, and redrawing every tick starved the threads that fetch
  and play answers.
- pi runs in JSON stream mode: the chat shows what it's doing (thinking, which
  tool it runs) and the answer as it's written; markdown is cleaned for the
  small screen. `enter` on an empty line reads the last answer full screen.
- Reading answers aloud is optional and off by default (voice in, text out).
  `/speak` turns it on for answers to spoken questions, `/speak on` for every
  answer, `/speak off` again; default from `AGENT_SPEAK` (off|auto|always). It
  uses a TTS server (`AGENT_TTS_URL`, OpenAI `/v1/audio/speech`, e.g. Kokoro on
  speaches; `AGENT_TTS_MODEL`, `AGENT_TTS_VOICE`); `esc` stops it, `space` talks back. `AGENT_THINKING` (default `low`) keeps replies quick.
- Never left hanging: pi runs in its own systemd user scope and writes to a
  file, so switching apps (which freezes the app's cgroup) doesn't pause it and
  the answer is there when you come back; the screen stays on while it works;
  a busy local model says so ("qwen's server is busy, waiting · esc, then alt").
  `--max-time 300` and `--max-tool-iterations 25` cap a runaway turn
  (`AGENT_MAX_TIME`, `AGENT_MAX_STEPS`); the prompt asks for answers in
  seconds and every turn done within 1-2 minutes.
- **One agent, the brain you pick** (`alt` cycles, `AGENT_MODELS`; the
  title shows "model · place"): `qwen · gpu-box` (Qwen on the GPU box, the default
  every time the app opens, in every mode), `gemma · pc` (Gemma 12B on the
  gaming PC, fast), `glm · cloud` (GLM 5.4 on Ollama Cloud). Whichever is
  picked gets the same toolset (cp0-tool, search, datasheets, notes, HA).
  Nothing is handed between models behind your back, and a pick isn't saved
  as pi's default (the flasher and the TUI stay on Qwen).
  - Gemma is a pi provider (`gemma/gemma-12b`) the app adds to
    `~/.pi/agent/models.json` itself (`voiceapi.ensure_gemma`, only when it
    differs): through the voice front's proxy (`/v1/device/llm/v1`, the
    device token in that turn's own environment as `CP0_VOICE_TOKEN`, named
    in models.json's `apiKey`) once the proxy answers, until then the PC's
    llama-server over the mesh (`AGENT_GEMMA_URL`, default
    `http://100.64.0.1:8090/v1`, no key). 16k context, so long chats get
    compacted sooner. Its state comes from `/v1/device/llm/status` (or a
    plain `/models` probe): the title says `gemma · asleep` / `gaming`.
    Nothing wakes the PC until you ask gemma something: then `/wake`, the
    message waits ("waking the gaming PC for gemma", up to 90 s, `alt` sends
    it to the next model instead, `esc` drops it); in a game it says so and
    doesn't run. All shapes in one place: `sdk/python/voiceapi.py`.
  - A model whose server is down: the turn says "the GPU box isn't available
    right now. alt picks another model." (spoken in talk mode); nothing
    switches by itself.
  - the GPU box's Qwen is shared with homelab batch jobs. If its server is
    already busy when you send, the status says so at once ("qwen4 is busy,
    you're next") and **alt** hands the waiting question to the next model
    in one key (nothing ran yet, so it's asked once, cleanly). A cloud model
    that never starts answering is retried once after 40 s.
  - Privacy split as before: GLM turns run with the personal files hidden
    (mount namespace), no location, no private skills, and can't read the
    voice token.
  - The engine is shared with the flasher: `sdk/python/cp0agent.py` (model
    list, the pi `Turn`, busy checks, cloud hiding); `main.py` adds the
    location prompt, the gemma key and the hidden-file extras.
- Who answered: each reply ends with a tiny dim label, "model · place".
- Time and place. Every pi prompt ends with the local date, time, weekday
  and timezone (`[sent Tuesday 2026-12-22 23:40 EST (UTC-05:00,
  America/New_York)]`), for every model; it goes in the message, not the
  system prompt, so a local model's prompt cache survives. Location goes to
  local turns only: a GPS fix from gpsd (:2947, checked in the background
  at most once a minute) or the `LOCATION` setting (`cp0.location()`),
  rounded to ~100 m, in a per-run system prompt file under /run/user that
  cloud turns can't see (it's in the cloud hide list). Cloud turns get no
  location at all. Voice front requests carry `X-Voice-Time` (ISO 8601
  with offset) and, with a fix or `LOCATION`, `X-Voice-Location:
  lat,lon[,acc_m]`; the SDK's `voiceapi` sends the time only.
- Personal data stays home. Skills in `~/.pi/agent/private-skills/` are given
  to local models only (`assistant`: todo, calendar through the local
  Assistant). Notes go through `cp0-vault` (`notes` skill): `append PATH`
  adds a section to the end of a note (made if missing), `write PATH` a new
  note, plus `search|read|list|recent`. A local turn reaches the whole vault
  (reads: `notes/vaultread.py` with `~/.ssh/cardputer-read`; writes: the
  outbox that `cp0-notes sync` ships). A cloud turn reaches **Research/ only**,
  enforced on the vault: its key `~/.ssh/cp0_research` can only run
  `cardputer-research` there (server side: docs/notes-server.md
  ), which runs the drop and the reader with `--scope Research`;
  the full keys and the outbox are hidden from cloud turns. Cloud writes go
  straight to the drop. A cloud turn's prompt ends with a
  `[cloud model this turn: ...]` line (`CLOUD_NOTE`) saying so.
  On a cloud model's turn pi runs in a private mount namespace (`sudo unshare`)
  where the notes clone, radio chat logs, personal chats, those skills and the
  Assistant key are hidden (`CLOUD_HIDE`, add more with `AGENT_CLOUD_HIDE`);
  if hiding fails the turn isn't sent. A chat that used personal data moves to
  `sessions-private/` and starts fresh when switched to a cloud model.
- `alt` switches between the models in `AGENT_MODELS` (first = default); `/model`
  lists them all. The title says `local` or `cloud` for where the model runs.
- Settings in `~/.config/cp0/settings`: `AGENT_MODELS`
  (`provider/model,provider/model`), `AGENT_STT_URL`, `AGENT_STT_MODEL`, `AGENT_STT_PROMPT` (words Whisper should know: your server and room names).
- Preview off the device (pi, mic and STT faked): `tools/cp0-preview apps/agents`.

Why Rust: a prebuilt ~7 MB native binary, ~0.01 s cold start (vs ~5.7 s for the
old Node pi), native subagents, and it reuses the existing `~/.pi/agent` config
and skills — so no Node/npm on the device.

## One-time setup on the device
- `minisign` (`sudo apt install minisign`) — the pi-rust installer verifies the
  release against a pinned key. `install.sh` installs it if missing.
- `~/.pi/agent/models.json` with your providers and keys (mode 600, not in this
  repo). The cloud provider must be keyed **`ollamacloud`**, not `ollama`:
  pi-rust reserves `ollama` for a built-in *local* server (localhost), so a
  provider named `ollama` pointing at the cloud hangs on a dead local port.
  Entry shape (per provider): `{ "api": "openai-completions", "baseUrl": "...",
  "apiKey": "...", "models": [...] }` under a top-level `"providers"` object.
  A local GPU box is just another provider — e.g. `baseUrl
  http://your-gpu-host:8089/v1`; the wrapper sets a 300 s request timeout so its
  cold model-load isn't cut off.
- If your servers use a private CA, install it with `update-ca-certificates`.

## Install
`SUDO_PW=... ./install.sh` (`HOST` defaults to `cardputer`) does, on the device:
- installs the `pi-rust` binary (prebuilt aarch64-linux, skipped if present);
- the `agent` launcher entry (runs `~/apps/agents/run`, so this repo must be
  cloned at `~/apps`), `cp0-pi` into `~/.local/bin`, and `~/AGENTS.md`
  (with `~/CLAUDE.md` linked to it);
- `~/.pi/agent/APPEND_SYSTEM.md` (short system prompt; the wrapper appends it
  with `--append-system-prompt`) and `settings.json` (default model: a local Qwen, `gpu-box/qwen4-35b-a3b`);
- the skills `cardputer`, `security` and `knowledge` into `~/.pi/agent/skills`.

`cp0-pi` (the text chat, run it from the shell) is a raw-key line editor for the 45x10 terminal. Esc quits (or cancels
a running answer); `/new` `/model` `/tui` `/secret`. Each turn runs `pi-rust -p
--yolo --session <file>` so tools work and context carries across turns.

## Known gaps vs the old Node pi
- **Web search / fetch** are `cp0-tool search "query"` and `cp0-tool fetch URL`
  (`webtools.py`, stdlib only, run through bash): the homelab's SearXNG
  (`SEARXNG_URL`; default its mesh-only port over plain HTTP, since TLS costs the
  Zero 1-2 s), top 5 results in ~1-2 s with a 5 s cap; a page as text, ~7 kB,
  8 s cap, no JS. Queries with MACs, private IPs or `.vault`/`.mesh` names are
  refused. PDFs: `cp0-tool pdf URL|PATH|PART` (alias `datasheet`; a part name
  like `BMI270` searches for its datasheet and prefers the maker's own PDF; `pdftools.py`,
  `pdftotext -layout` from poppler-utils, cardputer repo `system/pdf/install.sh`):
  a map of the sections with pdf page numbers (datasheet sections first),
  `--find "words"` for the matching pages' lines and table rows (~7 kB; it also
  tries the usual datasheet names, e.g. CHIP_ID for WHO_AM_I), `--pages A-B`;
  20 MB cap; text cached by URL hash in `~/tmp/cp0-pdf` (12 h, 30 MB), the PDF
  deleted.
- Reusable from other apps: `import webtools` (`search(q, n)`, `fetch(url,
  limit, find)` -> dicts, `WebError`) and `import pdftools` (`load(src)` -> Doc,
  `toc(doc)`, `find(doc, words)`, `pages(doc, a, b)` -> dicts, `format_toc` /
  `format_find` for the CLI text, `find_pdf(part)` -> URL, `PdfError`). Both stdlib only.
  pi-rust's own `web_search` (keyless DuckDuckGo/Startpage scraping) is
  left out of `--tools`. The old TS `search.ts` / `fetch.ts` stay in
  `extensions/` for reference only (not deployed).
- **TUI theme**: the `gx-retro` theme uses TS pi's schema and pi-rust rejects it
  (harmless stderr warning, suppressed in the chat; only affects `/tui`).

## Site overlay
Notes about your own network, servers and kit don't belong in this app. Keep
them in `site/agents/` at the repo root (private, not part of the app). If it
exists, `install.sh` installs it on top:
- `site/agents/AGENTS.md` goes to `~/.pi/agent/AGENTS.md`, loaded every session.
- each `site/agents/skills/<name>/` goes to `~/.pi/agent/skills/<name>/`,
  replacing what was there. A `build-references.sh` runs on this computer first
  and is not copied to the device.
