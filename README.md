# Claude Buddy

A voice-first screen helper for **Windows and Linux** that runs on your **Claude membership** (Pro/Max)
through Claude Code. No API key and no paid API.

**Hold Ctrl+Win (Ctrl+Super on Linux), ask out loud, let go.** Buddy answers out loud and draws on your screen.

| You ask | Buddy does |
|---|---|
| "What's this button?" / "What does this error mean?" | Answers, and an orange cursor flies to the thing it's talking about |
| "How does Kubernetes work?" / "איך עובד DNS?" | Opens a small **sketch tab** in the corner and **sketches a hand-drawn diagram**, box by box, as it explains |
| "How do I change my wallpaper?" | **Walks you through it on your real screen**, one highlighted step at a time. When you click the highlighted thing, the highlight disappears, Buddy looks at the new screen and gives the next step, until it's done |
| "Turn on dark mode" / "Write a shopping list in Notepad" / "Rename the photos in my Downloads by date" | **Does it for you**: clicks, types, opens apps, runs commands and edits files, quickly, while telling you what it's doing |

English and Hebrew, both directions. Buddy answers in the language you spoke.

> Claude Buddy is an independent, open-source project. It is not made by, endorsed by or affiliated
> with Anthropic. It uses the official Claude Code CLI with your own Claude account.

## Install on Windows

1. Download **ClaudeBuddy-Setup-1.1.0.exe** from the
   [latest release](https://github.com/shugi12345/claude-buddy/releases/latest) and run it.
   - No administrator rights needed.
   - It installs Python 3.12 if you don't have it, Claude Buddy's components, and the speech model
     (about 1.6 GB; plus about 1 GB of GPU add-ons on NVIDIA PCs).
   - It installs [Claude Code](https://docs.claude.com/en/docs/claude-code/setup) if it's missing.
   - A window shows progress. The first install takes a few minutes.
   - Windows SmartScreen may warn about an unknown publisher because the installer isn't code-signed:
     click **More info → Run anyway**.
2. Sign in once if Claude Buddy asks. Click **Sign in** and choose your Claude account (Pro or Max),
   **not** the API Console, which bills separately. You can also run `claude auth login --claudeai`.
3. Look for the orange icon in the tray (bottom-right). Hold **Ctrl+Win** and talk.

**Requirements:** Windows 10/11 64-bit, a Claude Pro or Max membership, a microphone, and about 4 GB of
disk space. An NVIDIA GPU makes speech recognition faster but isn't required.

**Uninstall:** Settings → Apps → Claude Buddy. Your settings and logs stay in `%APPDATA%\ClaudeBuddy`;
delete that folder too if you want them gone.

**From source:** clone the repo and double-click `Install.cmd` (same setup, run in place). To build the
installer, run `installer\build.cmd` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)).

## Install on Linux (Debian / Ubuntu)

Run this in a terminal (or download the release, unpack it and run `./install.sh`):

```bash
curl -fsSL https://raw.githubusercontent.com/shugi12345/claude-buddy/main/install.sh | bash
```

- Installs for your user only, into `~/.local/share/claude-buddy`, with an app-menu entry and the
  `claude-buddy` command. It asks for your password once for system packages.
- It downloads the speech model (about 1.6 GB, plus about 1 GB of GPU add-ons on NVIDIA PCs) and installs
  [Claude Code](https://docs.claude.com/en/docs/claude-code/setup) if it's missing.
- **"Full control" (optional, asked during install):** Linux doesn't let normal apps notice keys you hold
  or move the mouse for you. If you allow it, your user joins the `input` group and gets access to the
  virtual keyboard/mouse device; log out and in once afterwards. Be aware that any program running as
  you could then also read keyboard input. Without it, press **Ctrl+Alt+Space** to start talking and
  again to send (GNOME; on other desktops bind a shortcut to `claude-buddy --talk`), or type in the chat.
- Uninstall: `~/.local/share/claude-buddy/uninstall.sh`.

**What works where:**

| | X11 session | Wayland (default on Debian 13 GNOME) |
|---|---|---|
| Voice, chat, sketch-tab explanations | ✓ | ✓ |
| Hold-to-talk, shake to stop, take-over | ✓ | ✓ with "full control", otherwise the Ctrl+Alt+Space toggle |
| Screenshots | ✓ instant | ✓ through the desktop's screenshot service (slower, about 0.5-1 s; GNOME may ask once) |
| Pointing at the exact button | ✓ | Approximate: apps don't tell Wayland apps where their buttons are |
| Guide mode noticing your click | ✓ | Notices a click but not where, so it checks the screen to see if the step happened |
| Do it for me | ✓ | ✓ with "full control"; buttons are pressed through accessibility, so a few may not work |

Tested on Debian 13 with an X11 desktop. The Wayland-specific parts couldn't be tested on a real GNOME
desktop yet: please report problems in the issues. For tray icons on GNOME, the installer turns on the
AppIndicator extension.

## Using it

- **Talk:** hold **Ctrl+Win**, speak, release. Press it again while Buddy is talking to interrupt.
- **Type instead:** tap Ctrl+Win quickly (or press Ctrl+Alt+Q) to open the chat window.
- **Dictate into another app:** "write in Claude Code: …" or "type in the chat: …" types your words there
  as they are (it doesn't press Enter unless you say "send").
- **Stop and clear everything:** shake the mouse (stops talking and any task, and clears the drawings, the sketch tab and the guide), or press Esc.
- **Do it for me:** ask Buddy to *do* something. A pill at the bottom shows what it's doing and the screen
  edge glows orange.
  - **Take over** any time: just move the mouse or type. Buddy pauses; say "continue" (המשך) or press
    Continue when you're done.
  - **Stop the task:** Esc twice, say "stop", or press ✕.
  - **Risky steps wait for you:** sending, posting, deleting, buying, installing, or changing files
    outside the folders you allowed. Buddy asks out loud; say "yes" or "no" (כן / לא). No answer means no.
  - **Never done by Buddy:** typing passwords, card or ID numbers, solving CAPTCHAs, turning off
    antivirus or Windows security, or pressing anything in "run as administrator" windows. It asks you to
    do those yourself.
  - Every action is written to `actions.log` (Settings → Open the action log).
- **Sketch tab:** drag it by its top bar, resize it from the corner, double-click the top bar (or ⤢) to
  make it big, ↻ to replay, ✕ or Esc to close. It never steals your keyboard, so you can keep working.
  Hold Ctrl+Win to ask a follow-up ("what does etcd do exactly?").
  - **What it can draw:** boxes in different shapes (rounded, circle, diamond for decisions, database,
    cloud, document), arrows with labels, groups, **tables** (comparisons), **numbered lists** (steps),
    **bar charts** and **code snippets**, laid out as a flow, layers, a timeline, side-by-side, a hub,
    a **cycle** or a **stack**. Tables, lists and charts appear one row at a time as Buddy talks, and the
    row being discussed is highlighted.
  - **Zoom:** big diagrams don't shrink until they're unreadable: the tab zooms in on whatever Buddy is
    talking about and glides along, with a small map of the whole picture in the corner. Scroll to zoom,
    drag to look around, double-click to switch between "whole picture" and "full size", or use
    − + ⊡ in the top bar. After you zoom yourself, **▶ Follow along** hands the camera back to Buddy.
- **Explanations stay with their program:** pointers, guide highlights and the sketch tab belong to the
  program you asked about. Switch to another program and they hide; come back and they return; move the
  window and they move with it; close it and they're gone.
- **Guides:** a bar at the top shows the current step, with back, repeat, **Next** (if you did the step in
  a way Buddy didn't notice, such as with a keyboard shortcut) and stop. You can also say "next", "back",
  "repeat" or "stop" (הבא, חזור, שוב, עצור). If you click something other than the highlighted step and
  the screen changes, Buddy notices and adapts.

## How it works

- **Ears:** your voice is transcribed on your own PC with Whisper (on the NVIDIA card if you have one,
  about half a second).
- **Brain:** the screenshot and your question go to Claude through the Claude Code CLI on your
  membership. Claude replies with spoken sentences plus small drawing instructions (`@scene`, `@show`,
  `@point`, `@step`…).
- **Mouth:** Microsoft Edge's free neural voices (English and Hebrew). If they're unreachable it uses the
  built-in Windows voices. Speech starts while Claude is still writing.
- **Drawing:** Claude only says *what* is in a diagram (a few short-labelled boxes and arrows, one idea
  per sketch); the app lays it out so boxes never overlap, picks the direction that fits the tab, routes
  arrows around boxes, and sketches it with a pencil look. For
  pointing, the app asks Windows' accessibility system for the real button with that name, so highlights
  sit exactly on it. If it can't find the button, it takes a second, zoomed-in look.
- **Noticing a step:** the app watches clicks and keys (only while a guide step is waiting) and waits
  for the screen to stop changing before taking the next screenshot.
- **Hands (doing things):** a separate, short-lived Claude Code session gets a small tool server
  (`buddy-pc`) that reads windows as compact text (the Settings page is about 460 tokens, versus thousands
  for a screenshot) and clicks and types through Windows directly. It takes a screenshot only when the
  text isn't enough. It also has Claude Code's own shell, file and web tools; every risky one goes
  through Buddy's safety check first.
- **Saving your limit:** quick click-and-type jobs use Haiku with no shell tools; bigger ones use
  Sonnet. Each task starts fresh, so old conversation isn't re-sent. Steps are done in batches, and only
  what changed is sent back. Your claude.ai connectors aren't loaded, which saved about 70k tokens per
  step in testing. Typical tasks in testing used 6k–25k input tokens, mostly cached. The tray icon's
  tooltip shows how much of your 5-hour window you've used, and Buddy warns you at 80%.
- Buddy's own windows are invisible to screenshots, so it never sees its own drawings.

## Privacy

- Screenshots go only to Claude, the same as pasting them into claude.ai.
- No screenshot is taken while the active window title looks private (password, bank, login…); you
  can change that list in Settings.
- Audio never leaves your PC; speech recognition is local.

## Settings (tray icon → Settings)

Talk keys, microphone (virtual mics like Steam's are skipped automatically), speech-recognition model
(there's a Hebrew-tuned one), voices and speed, captions, the always-visible cursor, pointer precision,
the privacy filter, Claude model (sonnet recommended), and start with Windows.
**Doing things for you:** on/off, shake-to-stop and its sensitivity, the models for tasks and quick
tasks, how many steps before Buddy checks in, how long it waits for yes/no, and folders Buddy may edit
without asking (its own `%USERPROFILE%\Buddy` folder is always allowed).

## Troubleshooting

- **"Not signed in":** click Sign in, or run `claude auth login --claudeai`.
- **Usage limit reached:** that's your membership's limit; Buddy tells you when it resets.
- **It doesn't hear me:** check the microphone in Settings. Bluetooth headsets switch to low-quality
  "hands-free" audio while the mic is on; a separate mic sounds better.
- **Ctrl+Win does nothing:** another app may own it; pick other keys in Settings (e.g. RightAlt or F8).
- **A highlight is in the wrong place:** this happens in games and some web apps where Windows can't see
  the buttons. Say "next" after doing the step yourself.
- **Buddy can't click something:** in games, some web apps and admin windows, Windows doesn't expose
  the buttons. Buddy falls back to a screenshot (slower), or asks you to do that step.
- **It keeps pausing while doing a task:** you moved the mouse, which counts as taking over. Keep your
  hand off the mouse, or say "continue".
- **Linux: Ctrl+Super does nothing:** you skipped "full control", or haven't logged out and in since.
  Run the installer again, or use Ctrl+Alt+Space / `claude-buddy --talk`.
- **Linux: Buddy can't see buttons in Chrome or VS Code:** they only share them when accessibility is on
  (the installer turns on GNOME's `toolkit-accessibility`; restart those apps once).
- **Linux: no tray icon on GNOME:** turn on "AppIndicator and KStatusNotifierItem Support" in the
  Extensions app. Opening Claude Buddy from the app menu again shows its window.
- **Logs:** tray → Open log folder (`claudebuddy.log`, `pcserver.log`, `actions.log`); on Linux they're
  in `~/.config/ClaudeBuddy`.
- **Try it without using your plan:** `Start Claude Buddy.cmd --mock` (Linux: `claude-buddy --mock`).

## Tests

```
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.venv\Scripts\python.exe tests\engine_check.py                     (clicking/typing engine, no Claude)
.venv\Scripts\python.exe tests\hands_check.py "task" [simple]      (one real task)
.venv\Scripts\python.exe tests\do_flow_check.py <out-folder>       (full app: do / confirm / take over)
.venv\Scripts\python.exe tests\flow_check.py <out-folder>          (mock end-to-end)
.venv\Scripts\python.exe tests\real_guide_check.py <out-folder>    (real Claude + Windows Settings)
.venv\Scripts\python.exe tests\real_explain_check.py <out-folder>  (real Claude + voice)
```

Design notes: [docs/design-v2.md](docs/design-v2.md) (voice, explainers, guides) and
[docs/design-v3.md](docs/design-v3.md) (doing things for you, safety, token use).

## License

[MIT](LICENSE)
