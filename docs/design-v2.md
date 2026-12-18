# Claude Buddy v2 — voice-first screen explainer & guide

Goal: HeyClicky's way of working (hold a key, talk, a buddy cursor answers out loud and points), on the user's Claude
membership only, plus two things HeyClicky doesn't do:
1. **Explainers** — "how does Kubernetes work?" dims the screen and builds a fresh diagram, piece by piece, in sync with the spoken explanation.
2. **Hands-on guides that notice what you did** — "how do I change my wallpaper?" points at one thing at a time. When you actually do it, that highlight disappears, the app takes a new screenshot of what happened, and continues by itself until the task is done.

Own name and look; nothing copied from HeyClicky's branding or art.

Settled with the user: hold a key combo to talk · English + Hebrew, auto-detected, answered in the same language · free voice
engines (local Whisper + Edge neural voices, Windows voices when offline) · explainers draw over the dimmed screen.


---

## 1. How it feels (the interaction loop)

| State | Trigger | What you see / hear |
|---|---|---|
| **Idle** | – | Small orange buddy cursor beside the mouse (can be hidden; then it appears only during an interaction) |
| **Listening** | Hold **Ctrl+Win** (changeable) | Buddy shows a live sound wave; mic on only while held |
| **Transcribing** | Release | Wave turns into dots (~0.3–1.5 s) |
| **Thinking** | Text sent to Claude | Spinner ring on the buddy. Too-short/empty speech → "didn't catch that" chime, back to idle |
| **Speaking** | First sentence ready | Spoken answer starts while Claude is still writing. Optional caption bubble shows the current sentence. The buddy flies to whatever is being talked about |
| **Explaining** | Claude chose an explainer | Screen dims, diagram builds in step with the speech. Stays until click / Esc / next push-to-talk |
| **Guiding** | Claude chose a guide | Highlight on the one thing to do + small step bar ("Step 2 · Click *Personalization* · Next · Stop"). Waits for you to do it |

- **Interrupt anytime:** pressing push-to-talk stops speech, cancels Claude, clears pointers and starts listening (like HeyClicky). Esc stops everything.
- **Tap instead of hold:** a quick tap of the combo (<250 ms) opens the text chat (the v1 panel, kept as the secondary way in).
- Text chat answers use the same pipeline: spoken + drawn, with text in the panel.

## 2. Voice in (speech-to-text)

- **Hotkey:** low-level keyboard hook (`WH_KEYBOARD_LL`) on its own thread. Needed because "hold Ctrl+Win" is modifier-only, which `RegisterHotKey` can't do.
  - The callback only flips a flag and posts a Qt signal. Windows silently removes hooks that block for more than ~300 ms.
  - **Start-menu fix:** releasing Win after a combo normally opens Start. Inject a harmless key (VK 0xE8) before Win's key-up, the same trick AutoHotkey uses.
  - Default Ctrl+Win (same as the HeyClicky Windows port). Alternatives in settings: Right-Alt hold, F-key hold. Ctrl+Alt+Space is taken on this PC.
- **Mic:** `sounddevice` at 16 kHz mono, opened on key-down (WASAPI opens in ~50 ms), closed on key-up.
  - Keep a 300 ms tail after release so last words aren't cut.
  - RMS levels drive the sound wave.
  - No mic / blocked by privacy settings → spoken + shown error with a button that opens `ms-settings:privacy-microphone`.
- **Recognition:** `faster-whisper`.
  - Default: **large-v3-turbo** on the **NVIDIA GPU** (float16, ~0.2–0.4 s for a 5 s clip). Fallback: CPU int8 (~1.5–2.5 s on a modern CPU).
  - Built-in Silero VAD (`vad_filter=True`) trims silence and rejects empty recordings.
  - **Hebrew + English:** run `detect_language` and restrict the choice to {he, en}, then transcribe in that language. Hebrew sentences with English tech words ("Kubernetes", "pod") come out fine with turbo.
  - Optional setting: ivrit-ai's Hebrew fine-tune of turbo, for better Hebrew.
  - `initial_prompt` = the last answer's key terms, to help with names.
  - Model loads at startup in the background ("warming up the ear…" on first run). Models live in `ClaudeBuddy\models` on D:.
  - **Risk:** the RTX 50-series (Blackwell) needs recent CUDA 12.8+ builds of CTranslate2. If the GPU fails to load, the app quietly uses the CPU and logs why. Install pulls `nvidia-cublas-cu12` + `nvidia-cudnn-cu12` (~1 GB) only if a GPU is found.

## 3. Voice out (text-to-speech) and timing

- **Engine:** `edge-tts` (Microsoft's free neural voices; needs internet).
  - Voices: `he-IL-HilaNeural` / `he-IL-AvriNeural`; `en-US-AvaMultilingualNeural` / `en-US-AndrewNeural` (pick in settings).
  - Language per sentence by script detection, so a Hebrew answer that mentions "Kubernetes" stays in the Hebrew voice.
  - Offline / failure → Windows voices (SAPI), with a one-time notice.
- **Sentence streaming:** Claude's spoken text is cut into sentences as it streams in.
  - The first sentence goes out as soon as it ends; later ones are merged to ≥ 60 characters so speech sounds natural.
  - Sentence *k+1* is synthesized while *k* plays.
  - First audio about **1.5–2.5 s after Claude starts writing**.
- **Playback:** MP3 → PCM with `miniaudio`, played through a `sounddevice` output stream. Owning playback gives an exact "now playing sample N" clock, which drives drawing sync. Barge-in = stop stream + clear queue.
- **The timeline:** everything Claude sends becomes one ordered queue of `speech chunk` and `draw command` items. The player runs a draw command the moment playback reaches it, so a box appears exactly when the sentence about it starts. Edge-tts word-boundary events allow mid-sentence timing where a command sits mid-sentence.

## 4. What Claude sends back (the stream protocol)

Claude still runs as one warm `claude -p` process per conversation, on the membership. The text it streams is line-based:
- **Spoken text** = plain lines.
- **Commands** = lines starting with `@`: `@name {json}`.

The parser handles half-received lines, broken JSON (drops just that command and logs it), and stray markdown (stripped before speaking).

```
@mode explain
Kubernetes is a manager that keeps your apps running on a bunch of computers.
@scene {"title":"How Kubernetes works","layout":"layers",
        "groups":[{"id":"cp","label":"Control plane"},{"id":"w","label":"Worker nodes"}],
        "nodes":[{"id":"you","label":"You","icon":"🧑‍💻"},
                 {"id":"api","label":"API server","in":"cp"},{"id":"sched","label":"Scheduler","in":"cp"},
                 {"id":"etcd","label":"etcd","sub":"the cluster's memory","in":"cp"},
                 {"id":"n1","label":"Node 1","in":"w"},{"id":"pod","label":"Pod","sub":"your container","in":"w"}],
        "edges":[{"id":"e1","from":"you","to":"api","label":"kubectl apply"},
                 {"id":"e2","from":"api","to":"etcd"},{"id":"e3","from":"sched","to":"n1","label":"places pods"},
                 {"id":"e4","from":"n1","to":"pod"}]}
You describe what you want, and send it to the API server.
@show you,e1,api
The API server writes that wish down in etcd, the cluster's memory.
@show etcd,e2 @focus etcd
...
```

**Three kinds of answer:**

1. **Answer** (most questions): short spoken reply, optional `@point {"x","y","text":"Save","label":"save button","screen":1}`. The buddy flies there as that sentence plays. Same style rules as HeyClicky: speak like a person, 1–3 sentences unless asked for depth, no lists or markdown, spell out abbreviations, point when it helps, never for general-knowledge questions.
2. **Explain:** `@mode explain`, then **one `@scene` line that declares the whole diagram up front** (nothing visible yet), then speech with `@show ids` / `@focus id` / `@note {"near":id,"text"}` / `@scene` (next scene). Declaring it all first means the app can lay it out once and nothing jumps around as pieces appear. One intro sentence comes *before* `@scene`, so speech starts immediately.
3. **Guide:** `@mode guide` + `@plan {"goal":"Change wallpaper","steps_est":4}`, then **exactly one** `@step` per turn:
   ```
   @step {"n":1,"action":"click","x":212,"y":640,"text":"Personalization","screen":1,
          "expect":"Personalization page opens"}
   ```
   - Actions: `click | double_click | right_click | type | key | scroll | drag | look`. `type` adds `"type_text"`; `key` adds `"keys":"ctrl+s"`.
   - When the goal is reached: `@done {"summary":"..."}`. To ask the user something: `@ask`.

## 5. Explainer canvas (the app does the layout)

- **Window:** a separate full-screen window on the cursor's monitor. It is *not* click-through (a click dismisses it) and is excluded from screenshots. Background: screen dimmed to ~80% dark with a soft vignette.
- **Layout engine** (`layout.py`, pure Python, unit-tested). Claude gives *meaning*; the app gives *positions*.
  - **Layered graph layout** (simplified Sugiyama, the standard method for drawing flow diagrams):
    1. break cycles with DFS
    2. ranks = longest path
    3. order within a rank by the barycenter method (put each node near the average position of its neighbours), 4 sweeps
    4. coordinates on a grid
  - Direction: `layers` (top→down), `flow` (left→right), `hub` (one center, others in a ring), `timeline` (one row), `compare` (2–3 columns side by side).
  - **Groups** are laid out as one block, with their members gridded inside.
  - Node size comes from measured text (min font 18 px at 100% scaling, wraps at ~22 characters), then everything is scaled to fit 90% of the screen.
  - Edges are curves with arrowheads, labels at the middle on a dark pill. Routing that dodges boxes is "good enough", not perfect.
  - Limits: ≤ 14 nodes per scene. Bigger topics become several scenes, which the prompt tells Claude to do.
- **Animation:**
  - Nodes: pop in (scale 0.9→1 + fade, 250 ms).
  - Edges: "draw on" along their path (400 ms) once both ends are visible.
  - `@focus`: glow on that node, the others dim slightly, and the buddy flies to it.
  - Scene change: fade out / in.
- **Text:** Hebrew labels are right-to-left automatically (Qt's direction auto-detection); the layout direction stays the same. A caption bar at the bottom shows the spoken sentence (toggle).
- **Afterwards:** a small "↻ replay · ✕ close" corner control. Push-to-talk while it's open asks a follow-up about the same diagram (e.g. "what's etcd again?").

## 6. Guide mode — noticing when you did the step (the new core)

**Showing a step**
1. Claude's (x, y) is mapped to real screen pixels.
2. **Snap** to the real UI element by its visible text (the v1 snapping, ~50 ms).
3. If snapping fails and the action is a click: **zoom-refine**. A second, small warm `claude -p` process (Haiku) gets a full-resolution 500×500 crop around the guess and returns the exact center of "Personalization". It runs while the step is being spoken; the highlight glides to the refined spot (~2–3 s).
4. The highlight ring, the step bar and the buddy point at the target while the instruction is spoken.

**Detecting it's done** — `stepwatch.py`, armed after the step is shown:

| Action | "Done" when |
|---|---|
| click / double / right click | A mouse button-down of that kind (low-level mouse hook) lands inside the target box, padded by max(12 px, 25% of its size). Without a snapped box: within 45 px of the point |
| key | The matching key combo is pressed (from the keyboard hook) |
| type | You type ≥ 1 character and then press Enter/Tab or click elsewhere; or say "next" |
| scroll | Wheel events + the screen changed |
| drag | Button-down near the start and button-up ≥ 30 px away |
| look | Nothing to do — the next step comes right after the speech ends |

**What happens on "done"**
1. **The step's highlight is removed immediately.**
2. Wait for the screen to **settle**: grab small grayscale frames (1/8 size, ~20 ms each) every 100 ms; settled = 2 frames in a row with < 0.5% pixel change. At least 300 ms, at most 4 s (slow page loads).
3. Take a screenshot and send it automatically: "Step 1 done (clicked *Personalization*). Here's the screen now — next step, or `@done`." A short "okay…" sound plays so the wait doesn't feel dead.

**Clicking somewhere else** (off target): wait for it to settle.
- If the screen changed a lot: tell Claude "user clicked *<UIA name of what was under the click>* instead; here's the screen now; re-plan from here". It adapts, e.g. "no worries — now click …".
- If nothing changed (focus click, misclick): ignore it.

**Commands without Claude:** "next / skip / back / repeat / stop", and Hebrew "הבא / דלג / חזור / שוב / עצור", spoken via push-to-talk or the step-bar buttons. "back" sends a back request to Claude with a fresh screenshot.

**Safety:**
- Our own windows (step bar, panel) are ignored by the detectors.
- At most 25 steps.
- If Claude repeats the same step while the screen didn't change, it says it can't see the change and offers "next".
- After 3 minutes idle: a gentle spoken "still with me?". After 10 minutes: the guide ends quietly.

**Hooks:** one hook thread hosts both low-level hooks (mouse + keyboard), installed only while listening or guiding (plus the push-to-talk key watch). Callbacks never block.

## 7. What Claude sees each turn

- **Screens:** the monitor under the mouse ("primary focus") plus any other monitors (downscaled, labelled `screen2`…), each with its pixel size. Same downscaling as v1 (≤ 1568 px edge / 1.15 MP).
- **Context:** where the mouse is in image coordinates, the active window's title and program, the spoken language, and guide state (goal, step n, last action).
- **Privacy guard:** if the active window looks like a password manager, bank, or login page (title patterns, in English and Hebrew, editable), no screenshot is sent, and it says so out loud.
- **Memory:** the conversation continues in the warm process.
  - A new conversation starts after 10 minutes idle, on "new topic", or when the model/settings change. This also stops old screenshots from piling up.
  - The next process is pre-started, so a reset doesn't cost a cold start.
- **Models:** Sonnet for answers, explainers and guide steps (accuracy matters). Haiku only for zoom-refine. Opus optional in settings.

## 8. The system prompt (outline; full text written in phase 1)

- **Who:** a warm helper beside the cursor. Answers are *spoken*: natural sentences, 1–3 by default, no markdown or lists, spell out abbreviations, don't read code aloud, never "simply/just". Reply in the language the user spoke (natural Hebrew for Hebrew).
- **Pick a mode:**
  - *answer* by default
  - *explain* when they ask how/why something works or for a concept, whether or not it's on screen
  - *guide* when they want to *do* something in an app on screen
- **Protocol:** commands on their own lines; coordinates in the given image's pixels; `@point` / `@step` always carry the exact visible `text` of the target; one `@step` per turn; `@scene` declared in full before any `@show`; ≤ 14 nodes per scene; short labels (1–3 words) with an optional `sub`.
- **Examples:** one per mode (Kubernetes explainer, wallpaper guide, "what's this icon?" answer), plus an off-script recovery.

## 9. Screen pieces (UI)

- **Buddy:** an orange cursor offset (+30, +22) from the mouse; states: wave, dots, spinner, talking pulse. Overlay redraws at 30 fps only near the buddy (dirty rectangles), and only while visible.
- **Caption bubble:** under the buddy (answer/guide) or bottom bar (explain). Toggle.
- **Step bar:** small pill at the top center; buttons Next / Back / Stop. Takes clicks, never steals focus.
- **Text chat panel:** the v1 panel restyled. Shows the transcript of what you said and what it answered (also useful for copy and paste).
- **Tray menu:** Talk settings · Voices · Show buddy always · Captions · New topic · Sign in · Quit.
- **First run, in order:**
  1. Sign in to Claude
  2. Mic test ("say something" → shows the words)
  3. Download speech model (progress bar)
  4. Pick voices (preview)
  5. Try it: "hold Ctrl+Win and ask: how does the internet work?"

## 10. Errors

Every error is spoken briefly *and* shown:
- not signed in → Sign in button
- usage limit → says when it resets
- no internet → Edge voices off, Windows voices on
- Claude crash → restart quietly, retry once
- mic missing
- model download failed (resumes)
- GPU problem → CPU

Logs: `%APPDATA%\ClaudeBuddy\claudebuddy.log`.

## 11. Files

Kept or adapted from v1: `claude_client.py`, `capture.py`, `snap.py`, `overlay.py` (buddy + pointer layer), `panel.py`, `config.py`, `winutil.py`, `app.py`.

New:
- `hooks.py` — low-level keyboard/mouse hooks, push-to-talk, Start-menu fix
- `audio_in.py` — mic + levels
- `stt.py` — Whisper, he/en detection
- `tts.py` — Edge + SAPI, sentence chunker
- `player.py` — sample clock + timeline
- `protocol.py` — `@` command parser
- `layout.py` — diagram layout
- `canvas.py` — explainer window
- `stepwatch.py` — completion + settle detection
- `stepbar.py`
- `refine.py` — Haiku zoom-refine
- `prompts.py`
- `onboarding.py`

New dependencies: `faster-whisper`, `sounddevice`, `numpy`, `edge-tts`, `miniaudio` (+ CUDA libraries if a GPU is found). `Install.cmd` installs them; the speech model downloads on first run (~1.6 GB turbo fp16).

## 12. Build order (each phase ends in something you can try)

1. **Talk & listen** — push-to-talk hook, mic, Whisper (GPU/CPU), Claude, Edge speech with sentence streaming, buddy states, captions, `@point` with snapping.
   *Try:* hold Ctrl+Win, "what's this button?" → spoken answer + buddy flies to it. Hebrew too.
2. **Explainers** — protocol parser, timeline sync, layout engine, canvas animations, scenes.
   *Try:* "how does Kubernetes work?" / "איך עובד DNS?"
3. **Guides** — `@step`, step bar, stepwatch (hooks + settle), auto-continue, off-script re-plan, voice commands, zoom-refine.
   *Try:* "how do I change my wallpaper?" in Windows Settings, done by actually clicking.
4. **Polish** — first-run onboarding, privacy guard, multi-monitor, settings, installer, error paths, performance.

## 13. Testing

- **Unit:**
  - protocol parser (split lines, broken JSON, markdown noise)
  - sentence chunker (Hebrew/English/mixed, numbers like "3.5")
  - layout (no overlaps, fits screen, same input → same output, groups)
  - stepwatch with synthetic mouse/keyboard/frame events (hit, near miss, off-target + change, off-target no change, settle timeout)
  - push-to-talk state machine (tap vs hold, Win-key fix)
- **Scripted fake Claude (`--mock`):** replays recorded explain/guide streams, so the timing, canvas and step flow can be tested without an account.
- **Manual script:**
  - Kubernetes explainer (EN)
  - DNS explainer (HE)
  - wallpaper guide clicking along
  - guide where you click the wrong thing
  - interrupt mid-speech
  - offline
  - signed-out

## 14. Honest risks

- **Waiting between steps:** each guide step costs one Claude turn (~4–7 s with a screenshot). The "okay…" cue, speaking the first sentence early, and the warm process help, but it won't feel instant. This is the biggest UX limit, and it comes from using the membership through Claude Code rather than a faster direct connection.
- **Pointing in apps that don't expose buttons to Windows:** snapping works in Windows Settings, Office and most desktop apps; partly in Chrome/Electron; not in games. Zoom-refine covers the rest at a cost of 2–3 s.
- **NVIDIA GPU support in CTranslate2** (see section 2) — CPU fallback is still OK.
- **Edge voices** are a free, unofficial use of Microsoft's service; they could change. The Windows-voice fallback is built in.
- **Untested so far:** none of the real-Claude behaviour can be tested until the Claude Code CLI on this PC is signed in (one click in the app).
