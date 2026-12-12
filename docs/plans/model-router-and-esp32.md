# Plan: Raya's model router and ESP32 home control

Written 12 Dec 2026. Two pieces of work, each in small steps that can ship on their own.

## Part A: a model router ("Raya's brain")

### What we want

Raya should pick the right model for each job on its own, the way Arkemis does, and not
only fall back when Gemini breaks. A quick question goes to a fast model, a hard
multi-step screen task goes to a strong one, and when a provider is slow or out of
quota the work moves elsewhere without the user noticing.

### What stays fixed

The live voice stays on Gemini Live (3.8 Live, falling back to 3.1 Flash Live). Nothing
free does real-time speech with tools as well. The router decides the model for the work
*behind* each request.

### What Arkemis does (from its packaged app)

- A small, fast **decision model** reads each turn and picks a **route** (web, shopping,
  weather, apps, device, computer, office) with a confidence score.
- Each route maps to a **kit** of tools. Only the kits a turn needs are loaded.
- Below a confidence of 0.55 it doesn't guess: it falls back to loading every kit.
- The decision has a hard 1.5 s deadline, so routing never makes Raya slower than not
  routing.

### Where Raya calls models today

Ten files call Gemini directly, each with its own client and model names:
`computer_agent`, `web_search`, `approval`, `youtube_video`, `code_helper`, `dev_agent`,
`computer_control`, `computer_settings`, `file_processor` and `flight_finder`, with
model names in `memory/config_manager.py`. When Gemini returns 429 (quota) or 503/504
(overloaded), each one copes alone or fails. The computer agent has a short Gemini-only
fallback list.

### Design

1. **One entry point.** `brain.ask(job, messages, needs=..., deadline=...)` in
   `core/brain.py`. Every tool calls this instead of Gemini directly. `needs` says what
   the job requires: vision (screenshots), tool calls, long context, fast answer.
2. **Tiers, not single models.**

   | Tier | Used for | Candidates (free) |
   |---|---|---|
   | 0: no model | open app, volume, time, simple matches | local rules |
   | 1: fast | approval replies, short summaries, picking a route | Gemini Flash-Lite, NVIDIA small models, Groq |
   | 2: strong | computer agent with screenshots, web answers | Gemini Flash, an NVIDIA vision model |
   | 3: heavy | coding (`dev_agent`, `code_helper`), long research | Gemini Pro, a large NVIDIA reasoning model |

3. **A router that picks the tier.** Rules first (cheap and instant), then a tier-1 model
   for the cases rules can't tell, under a 1.5 s deadline, with a safe default when
   unsure. That's Arkemis's pattern. Signals: the kind of job, how many steps it will
   probably take, whether it needs vision, and how long the input is.
4. **A health tracker that moves work.** Every call records latency and errors per
   provider and model.
   - A 429 puts that model on cooldown until its quota resets.
   - A model whose recent median latency is high gets used less.
   - For short, latency-critical jobs, if the first model hasn't answered within its
     deadline, the next one is asked in parallel and the first answer wins ("hedging").
5. **Providers behind one interface.** Gemini (google-genai SDK) and NVIDIA
   (OpenAI-compatible endpoint), with Groq optional. Keys stay in `config/api_keys.json`,
   loaded at runtime and never printed.
6. **Visible decisions.** A `[Brain]` log line per call: job, chosen model, why, time
   taken. Later, a small panel in Raya's UI.

### Steps

1. `core/brain.py` with Gemini and NVIDIA providers and the health tracker. Move the
   computer agent onto it first, since it hurts most today.
2. The router (rules plus a fast decision model) and hedging for short jobs.
3. Move `web_search`, `approval`, summaries and the rest onto `brain.ask`.
4. A bench that fakes Gemini being slow or out of quota and checks Raya switches
   (extends `tools/voice_e2e.py`). Tune the thresholds from real logs.
5. Later: Arkemis-style tool kits for the voice session, so Gemini Live sees only the
   tools a request needs. That means a smaller prompt and fewer wrong tool picks.

### Things to accept

- Screenshots from the computer agent go to whichever provider answers, not only Google.
- NVIDIA's free key allows about 40 requests a minute. One key is plenty for one person.
  NVIDIA says getting around the limit (for example with extra accounts) breaks its
  terms.

## Part B: ESP32 integration

### What we want

"Raya, turn on the fan", "Raya, what's the temperature in my room?" Raya controls
devices and reads sensors on the ESP32s at home, by voice, fast, and on the home network
even if the internet is down.

### What exists

- The owner says the ESP32 home automation is live and linked to Raya. Raya's repo has
  no device code yet, so the current link lives somewhere else.
  **Needed from the owner:** the board, what it controls, where its firmware is, and how
  Raya talks to it today.
- `~/Downloads/dht_esp32.ino`: an ESP32 with a DHT22 temperature/humidity sensor and an
  OLED, logging to ThingSpeak. It has the Wi-Fi password and ThingSpeak write key typed
  into the sketch. Move those to a `secrets.h` that git ignores before the sketch goes
  into any repo.

### Design

1. **How Raya talks to devices.**
   - One or two devices: each ESP32 runs a tiny HTTP server on the home Wi-Fi, found by
     name (for example `raya-bedroom.local`), with `/status` and `/set`.
   - More devices: an MQTT broker on the Mac (mosquitto). ESP32s publish sensor readings
     and listen for commands.
   - Both work offline and answer in well under a second on the local network.
2. **A device registry.** `config/devices.json`: name, room, type (light, fan, sensor,
   lock), how to reach it, and spoken aliases ("bedroom light", "my fan").
3. **A `home_device` tool for Raya** (the "device" kit): on, off, set a level, read.
   Names are matched like apps are now, so misheard names still work.
4. **Safety.** A shared secret token on every device request, home network only. Locks,
   doors and anything that heats get an approval card. Lights and fans don't.
5. **Sensors in conversation.** Raya reads the latest values on request. Later, alerts
   ("the room is 34 °C") reuse the existing system-monitor alert path.

### Steps

1. Registry plus HTTP control for one relay and one sensor read, end to end by voice.
2. MQTT for several devices, with live status in Raya's UI.
3. Simple automations and alerts (temperature, "turn the fan off at 1 am").
4. Later: an ESP32-S3 with a microphone and speaker as a Raya "satellite" in another
   room, with the wake word on the device and audio streamed to the Mac. A bigger
   project of its own.

## Open questions for the owner

1. Which free providers besides NVIDIA, if any (Groq is the next best)?
2. The current ESP32 setup: board, what it switches, firmware location, how it reaches
   Raya today.
3. Should device commands work when Raya is asleep, through the wake word as now, or
   also from a phone?
