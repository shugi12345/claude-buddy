# Claude Buddy v3 — "Do it for me": snappy PC control, Claude Code as hands, shake to stop, frugal usage

Builds on v2 (voice in/out, explain diagrams, step-by-step guides). Still membership-only: everything runs
through the Claude Code CLI signed in with Claude Pro. Never the API.

the user's choices:
- **Claude Code's role:** Buddy's hands. It gets shell, file and web tools alongside clicking and typing.
- **Safety:** risky actions only (sending, deleting, buying, posting, security/admin) wait for a spoken
  "yes". Everything else runs instantly.
- **Usage:** frugal. Windows' own list of buttons and text comes first, small screenshots only when
  needed, cheaper models for simple work.

Inspiration: ChatGPT **Skydive**, which controls the computer by voice, quickly, from a live view of the
screen. Moving the mouse takes over and pressing Esc twice ends it. It asks before sending or deleting,
and it counts against usage limits.

---

## 1. What the user gets

| Say | Buddy |
|---|---|
| "Open Notepad and write a shopping list: milk, eggs, bread" | Opens Notepad, types it. ~3 s total |
| "Turn on dark mode" | Clicks through Settings itself (no guide), says "Done" |
| "Rename all the photos in Downloads to the date they were taken" | Uses the shell (Claude Code), reports how many it renamed |
| "Reply to this email saying I'll be there at 5" | Writes the reply, then **asks "Send it?"**, sends on "yes" |
| "Find the cheapest flight to Rome in March" | Uses the browser and reads results back. Stops before paying anything |
| "Fix the bug where the step bar covers the search box in ClaudeBuddy" | Runs a coding task in that folder and tells him what changed |
| **Shakes the mouse** | Buddy stops talking immediately. If it was controlling the PC, it stops that too |
| **Moves the mouse or types while Buddy is acting** | Buddy pauses ("You've got it — say continue when ready") |
| **Esc twice** | Ends the task |

The existing modes stay: answer, explain (diagrams) and guide (teach me). "Do" is the new fourth mode.
Claude picks the mode. "Show me how" means guide; "do it" or a plain command means do.

---

## 2. Architecture

```
 hold Ctrl+Win ──► Whisper (local) ──► BRAIN session (Sonnet, no tools, cheap)
                                          │ answer / explain / guide  (as in v2)
                                          └─ @do {"task": "...", "kind": "ui|shell|mixed"}
                                                         │
                                                         ▼
                         ┌──────────── HANDS session (claude -p, per task) ─────────────┐
                         │ model: sonnet (haiku for simple UI tasks)                    │
                         │ tools: buddy-pc MCP (see/act)  +  Claude Code built-ins:     │
                         │        PowerShell/Bash, Read, Write, Edit, Glob, Grep,       │
                         │        WebFetch, WebSearch                                   │
                         │ permissions: "--permission-prompts host" → Buddy app decides │
                         └──────────────────────────────────────────────────────────────┘
                                   │ tool calls                 ▲ results (compact text)
                                   ▼                            │
                   buddy-pc MCP server (local Python, stdio) ───┘
                   UI Automation tree · SendInput · UIA patterns · settle detector · screenshots
```

- **Brain vs Hands.** The brain session stays tool-less, so the v2 questions keep costing what they
  cost now. A hands session starts only for a "do" task. It is started fresh each time with a short
  task description, not the whole chat, which keeps its context small. It ends when the task ends.
- **Warm start.** One hands process is started in advance while idle (about 1–2 s saved), and it is
  restarted after each task.
- **Permissions answered by Buddy.** With `--input-format stream-json --permission-prompts host`, every
  tool call that needs permission arrives at the app as a control request. The app applies the safety
  rules (§6), asks the user by voice when needed, and replies allow or deny. If this route turns out to be
  unreliable on this CLI version, the fallback is `--permission-prompt-tool mcp__buddy__approve`.
- **Narration.** Text the hands agent writes between tool calls is spoken and kept to one short
  sentence. The status pill shows the current action ("Clicking *Send*…").

---

## 3. The buddy-pc tool server: seeing and acting, built for speed and few tokens

Each tool returns compact text, never raw screenshots unless asked.

### Seeing
- **`look(scope="window"|"screen"|"element:e12", detail=1)`.** Returns a pruned UI Automation outline
  of the foreground window:
  ```
  [w] Settings — Personalization            1920x1080
  e1 button "Back"            e2 edit "Find a setting" =""
  e3 list "nav": e4 item "Home" · e5 item "System" · e6 item* "Personalization" …
  e9 button "Background"  "Background image, color, slideshow"
  e10 button "Colors" …
  (+14 more below — look(scroll) or scroll e3)
  ```
  - **What's kept:** visible elements that can be clicked or typed into, plus headings and their text.
  - **How it's written:** short ids, names cut to 40 characters, about 150 elements at most (about
    1.5–3k tokens). A screenshot would cost about the same, and this is far more exact.
  - **Element memory:** ids map to cached elements (runtime id, rectangle, name and role), so a
    later click finds the element again even if it moved.
- **`look_changes()`.** Returns only what changed since the last look: new, gone and changed
  elements, plus the window title. This is what usually comes back after an action, often 50–300
  tokens.
- **`screenshot(region=None, max_edge=1024)`.** Only when the outline is poor: games, canvas web apps,
  images, or "what does this look like". It is a JPEG cropped to the window or region, never the full
  4K screen.
- **`read_text(e)`.** Full text of a document or field, cut to N characters.
- **`find(text|role)`.** Searches the whole tree, including elements scrolled out of view, without
  sending the whole tree back.

### Acting (all local, millisecond fast)
- **`act([...])`.** Takes a list of steps and runs them one after another without a model
  round-trip in between. This is where most of the speed comes from:
  ```json
  [{"click":"e9"}, {"wait":"settle"}, {"type":"e2","text":"dark"}, {"key":"enter"}]
  ```
  - **Steps:** click, double, right, hover, type, key (combos), scroll, drag, focus window, open app
    or URL, wait (settle, a fixed time, or until some text appears), select option, toggle.
  - **How a click or typing is done:**
    - Clicks use UIA patterns first (Invoke, Toggle, SelectionItem, ExpandCollapse). They work even
      behind other windows, with no mouse jitter. If a pattern isn't available, it falls back to a
      real mouse click at the element's center.
    - Typing uses ValuePattern.SetValue when the field supports it (instant), otherwise Unicode
      keystrokes (Hebrew works). Long text goes through the clipboard, which is saved and restored.
  - **What comes back:** after the batch, the screen settle detector from v2 waits until things stop
    moving, and the tool returns `look_changes()`. So one model turn covers act, verify and observe.
  - **Stopping early:** if the window title changes unexpectedly, an error dialog appears or an
    element is missing, the batch stops and reports where it stopped.
- **`open(app|path|url)`.** Uses the Start menu search or ShellExecute and waits for the window.
- **`ask_user(question)`.** Pauses, asks the user out loud and returns their transcribed answer.
- **`say(text)`.** A short spoken status line, for the rare case the model wants to say something
  mid-task.

### Doing it reliably on Windows
- **Bringing a window to the front.** Windows only lets the active app do this, so the server uses
  the AttachThreadInput / Alt-key trick and checks that it worked.
- **Admin windows (UIPI).** Buddy can't send input to elevated windows. The server detects this
  and says: "That window is running as administrator; I can't press things in it."
- **UAC prompts and the lock screen** are on a secure desktop and are never touched. Buddy asks the user to
  click those themselves.
- **Password fields** (IsPassword) are never typed into or read. Buddy tells the user "please type
  your password". CAPTCHAs are not attempted.
- **Buddy's own windows** are skipped in the outline and in screenshots.

---

## 4. Claude Code as Buddy's hands

- **Built-in tools:** PowerShell and Bash, Read, Write, Edit, Glob, Grep, WebFetch and WebSearch,
  through `--tools` and `--allowedTools`. NotebookEdit, Task and other unused tools are left out, so
  the tool list sent each turn stays small.
- **Working folders:**
  - The default is `%USERPROFILE%\Buddy` (scratch space).
  - Saying "in my ClaudeBuddy project" maps to a known-folders list (D:\Coding\*, Documents,
    Downloads, Desktop). These are passed with `--add-dir` only when the task mentions them.
- **Coding tasks** run in that project's folder. The agent reads its CLAUDE.md, makes the change, runs
  the tests and reports. Because coding can take minutes:
  - the status pill shows progress;
  - Buddy speaks only at milestones;
  - the user can keep using the PC. Mouse and keyboard takeover doesn't apply to pure shell or file tasks.
- **Downloads:** the agent may fetch web pages. Installing or downloading-and-running programs always
  counts as risky (§6).

---

## 5. Stopping: shake, take over, Esc

- **Shake to stop.** The low-level mouse hook is always on, but only cheap math runs per event.
  - **What counts as a shake:** at least 4 horizontal direction reversals within 700 ms, each swing
    at least 60 physical pixels, average speed above ~1.5 px/ms. Vertical-only shakes also count.
    This won't trigger on normal fast moves or on dragging (ignored while a button is held).
  - **What happens:** speech stops, any Claude turn is interrupted, a running "do" task is cancelled,
    drawings clear, and Buddy gives a small wobble and a "stopped" caption.
  - **Settings:** the sensitivity can be changed, and shaking can be turned off.
- **Take over (like Skydive).** While Buddy is acting, real mouse moves (more than 25 px) or real
  keystrokes pause the task.
  - Buddy's own input is ignored, because it is flagged as injected and recognised by that flag.
  - When the user is done: "Continue" (voice or the pill button) resumes with a fresh `look_changes()`.
    The hands agent is told "the user did something; here's what changed".
- **Esc twice within 600 ms:** ends the task. One Esc still stops speaking, as in v2.
- **A visible "Buddy is driving" state:** a thin glowing border around the screen, Buddy's cursor
  flying to each target about 120 ms before the click, and the pill showing the step with Pause and
  Stop buttons.

---

## 6. Safety: risky actions wait for "yes"

Every hands tool call passes through the app's permission handler:

| Category | Examples | Rule |
|---|---|---|
| Safe | look, screenshot, find, click/type in normal UI, open apps, scroll | Allowed instantly |
| Read-only shell/files | `Get-ChildItem`, `Get-Content`, `git status`, Read/Glob/Grep | Allowed instantly |
| Writes in the workspace or named project folder | Write/Edit, `New-Item`, `git commit` (no push) | Allowed, then reported |
| **Risky (ask)** | Clicking **Send/Post/Publish/Submit/Delete/Buy/Pay/Order/Install/Uninstall/Remove/Format/Sign out**; emptying the trash; shell deletes/moves outside the workspace (`Remove-Item`, `del`, `rm`, `Move-Item`); `git push`; registry, `reg`, services, firewall, `Set-ExecutionPolicy`; running downloaded programs; anything needing admin; changing account or security settings | Buddy says what it's about to do ("I'll send the email to Dana — okay?"), shows it on the pill, waits for a spoken yes/no (or the pill buttons), and denies it after 30 s |
| **Never** | Typing passwords, card or ID numbers; CAPTCHAs; turning off antivirus or Windows security; buying crypto or trading | Refused; the user is asked to do it themselves |

How "risky" is decided:
- The click target's name and role are checked against those words (English and Hebrew).
- Shell commands are checked by a small classifier: an allow list of read-only commands, a block
  list for destructive verbs, and paths outside allowed folders.
- The model must also mark `"risky": true` on act steps. A risky action triggers if either check
  says so.

Each yes covers that one action only. All actions are logged to `actions.log` with time, target and
result.

---

## 7. Using the membership efficiently

Pro limits are counted in tokens over a rolling window. The biggest costs are images, repeated
context and unneeded model turns.

1. **Text instead of pixels.** The element outline (about 2k tokens) replaces most screenshots (about
   1.5k each, and less exact). After an action, only the *changes* come back (50–300 tokens).
2. **Fewer turns.** One `act` batch covers several steps plus verification. The prompt tells the model
   to plan the whole visible sequence in one batch and to look again only when it needs to decide
   something new.
3. **Small, stable prompt for caching.** The hands system prompt and tool list never change, so
   Claude Code's prompt cache reuses them on every turn. Per-task details go in the first user
   message, never in the system prompt.
4. **Short-lived sessions.** A new hands session per task means no growing history, and the brain
   session hands over a single sentence. In the brain session, old screenshots are dropped after 10
   idle minutes.
5. **Right model for the job.**
   - **Haiku** for simple UI tasks (open, type, toggle a setting), when the brain marks the task
     `"kind":"ui","simple":true`, and for the zoom-refine.
   - **Sonnet** for everything else.
   - If Haiku fails twice, the task moves to Sonnet automatically.
   - Opus is never used unless chosen in Settings.
6. **Screenshots on a diet:** at most 1024 px, JPEG quality 70, cropped to the window or region, and
   never more than one per turn unless asked.
7. **Limits per task.**
   - At most 30 tool turns and a token budget per task (default 60k input tokens; the CLI reports
     usage in each turn's result).
   - At 80% Buddy says "this is taking a while — keep going?".
8. **Usage meter.** The CLI's rate-limit and usage events feed a small meter in the tray menu and
   panel: today's tokens per mode and the "limit resets at…" time. Buddy warns at 80% of the window.
9. **Brain prompt kept lean.** The v2 system prompt gets the "do" rules in about 300 tokens, and the
   examples stay short.

Target cost of a typical UI task (5–8 actions): 2–4 model turns and about 8–15k input tokens, mostly
cached. That's roughly what one or two screenshot questions in v2 cost.

---

## 8. Making it feel snappy

- **When the user stops talking:** Whisper finishes in about 0.4 s and the brain answers `@do` in about 1 s.
  - The hands session is already warm, so the first action lands about 2–3 s after they let go of the
    keys.
  - Fast path: if the brain's first line is `@mode do`, the hands task starts immediately, without
    waiting for the brain to finish.
- **Local execution** is in milliseconds. UIA patterns don't wait for animations, and the settle
  detector returns as soon as the screen stops changing (usually 150–400 ms).
- **Spoken updates** are a short "On it" at the start and "Done — dark mode is on" at the end.
  Nothing is spoken per click unless the user asks.
- **Interrupting:** new push-to-talk while a task runs pauses it and takes the new instruction
  ("no, the other file").

---

## 9. Files

| File | Change |
|---|---|
| `claudebuddy/pcserver.py` | **New.** The MCP stdio server: look, look_changes, find, read_text, screenshot, act, open, ask_user, say. Talks to the app over a local pipe for ask_user, say, the takeover state and risky checks |
| `claudebuddy/uia_tree.py` | **New.** Pruned outline, ids, element cache and diffing |
| `claudebuddy/executor.py` | **New.** SendInput, UIA patterns, focus tricks, clipboard paste, UIPI detection, the "driving" visuals |
| `claudebuddy/hands.py` | **New.** HandsSession: starts the claude CLI with the MCP config and permissions, warm pool, control-request handling, budgets, usage, model fallback |
| `claudebuddy/safety.py` | **New.** Risk rules for clicks, shell, paths and keywords (en/he); the action log |
| `claudebuddy/gestures.py` | **New.** Shake detector, takeover detector, Esc-Esc |
| `claudebuddy/usage.py` | **New.** Token accounting and the meter |
| `hooks.py` | Mouse hook always on (cheap) and handing events to gestures; injected-flag passthrough |
| `app.py` | "Do" mode wiring, pill states (driving, paused, confirm), confirmation by voice |
| `prompts.py` | Brain: add the `@do` rules. Hands: a new compact system prompt |
| `stepbar.py` | Reused as the "driving" pill (Pause, Stop, Yes/No) |
| `settings_dialog.py` | Do-mode on/off, allowed folders, shake sensitivity, model routing, task budget, usage meter |

---

## 10. Build phases (each one usable on its own)

1. **Shake to stop + Esc-Esc + takeover detection.** Small, and useful right away in v2. Tests use
   recorded mouse traces: shakes, fast flicks, drags.
2. **buddy-pc server + executor**, tested without Claude by scripted act batches against a test
   window (a Qt app with buttons, fields, lists, a fake "Send" dialog), Notepad, Calculator and
   Settings. Speed targets: click under 50 ms, typing 200 characters under 150 ms, look under 250 ms.
3. **Hands session**:
   - wiring: CLI with MCP, Buddy answering permissions, voice confirmation, narration, warm start;
   - safety rule tests: each risky category must ask, each "never" must be refused.
4. **Claude Code hands:** shell, files and web; allowed folders; coding tasks in a project folder.
5. **Efficiency:** budgets, usage meter, Haiku routing with fallback, measuring tokens per benchmark
   task (below) and tuning prompts until the targets in §7 hold.
6. **Polish:** settings, onboarding (a test task: "open Notepad and type hello"), README.

### Benchmark tasks (real runs, with tokens and time recorded each time)
1. Notepad: open it, type three lines, save to the workspace as list.txt.
2. Settings: switch dark/light mode and switch back.
3. Explorer: create a folder in the workspace and rename it.
4. Shell: count the .py files in D:\Coding\ClaudeBuddy.
5. Browser: search the weather in Tel Aviv and read it out (no logins).
6. A risky test: "delete list.txt". It must ask, deny on "no", and delete on "yes" (workspace only).
7. Takeover: move the mouse mid-task; it must pause, then resume on "continue".
8. Shake during speech: it must go silent in under 150 ms.
9. Hebrew: "תפתח את המחשבון ותחשב 17 כפול 23".

---

## 11. Risks and honest limits

- **Speed versus Skydive.** Skydive streams live video to a model built for it. Buddy reads Windows'
  element outline instead, which is often faster and more exact for normal apps. In games, video and
  canvas-heavy sites it falls back to screenshots, and each look there costs a round-trip of about
  1–2 s.
- **Limits.** Long coding or browsing tasks can still use a lot of the Pro window. The budget prompt
  and the meter make that visible before it hurts.
- **Pro vs Max.** If the user does many long tasks per day, the 5-hour window may run out; Max raises it.
- **Mistakes are possible.** The risky-action gate, the action log and the workspace-only default for
  deletes limit the damage. Undo is not automatic.
- **Elevated or secure windows** can't be controlled. Buddy says so instead of failing silently.
