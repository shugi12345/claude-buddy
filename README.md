<div align="center">

<img src="buddy.png" width="88" alt="Claude Buddy icon">

# Claude Buddy

**Hold a key, ask your computer anything out loud. Buddy looks at your screen, answers, sketches it out, walks you through it, or just does it for you.**

Runs on your existing **Claude Pro / Max subscription** through Claude Code. No API key, no extra billing.

[![Latest release](https://img.shields.io/github/v/release/shugi12345/claude-buddy?color=d97757&label=download)](https://github.com/shugi12345/claude-buddy/releases/latest)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4)
![Linux](https://img.shields.io/badge/Linux-Debian%20%7C%20Ubuntu-e95420)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Install](#install) · [What it does](#what-it-does) · [Controls](#controls) · [Safety](#safety) · [How it works](#how-it-works) · [Troubleshooting](#troubleshooting)

<br>

<img src="docs/media/sketch-kubernetes.gif" width="860" alt="Buddy sketching how Kubernetes works, box by box, while explaining it">

<sub><i>"How does Kubernetes work?" Buddy draws the picture while it talks.</i></sub>

</div>

---

## What it does

Hold **Ctrl+Win**, speak, let go. Buddy answers out loud, in English or Hebrew, in whatever language you spoke.

| You say | Buddy |
|---|---|
| *"What does this error mean?"* | Explains it, and its orange cursor flies to the thing it's talking about |
| *"How does DNS work?"* | Opens a **sketch tab** and draws a hand-sketched diagram as it explains |
| *"How do I make this page landscape?"* | **Walks you through it on your real screen**, one highlighted step at a time |
| *"Turn on dark mode"* | **Does it for you**: clicks, types, opens apps, while telling you what it's doing |

### 🎨 Explains with a sketch

Ask "how does X work?" or "X or Y?" and Buddy sketches the answer on a small whiteboard in the middle of your screen. Boxes, arrows and rows appear one by one **in sync with the voice**, and the part it's talking about gets circled or highlighted.

<div align="center">
<img src="docs/media/sketch-table.gif" width="860" alt="A comparison table of SQL and NoSQL filling in row by row, with the row being discussed highlighted">
<br><sub><i>Comparisons become tables. Each row appears as Buddy reaches it.</i></sub>
</div>

### 🔍 Big pictures stay readable

Big diagrams don't shrink until the text is tiny. Buddy **zooms in on what it's talking about and glides along**, with a mini-map of the whole thing in the corner. Scroll to zoom, drag to look around, and press **▶ Follow along** to hand the camera back.

<div align="center">
<img src="docs/media/sketch-zoom.gif" width="860" alt="The sketch tab following an explanation of a web request from step to step, then zooming out to the whole picture">
</div>

### 🧭 Walks you through it, step by step

Buddy highlights the exact button. When **you** click it, the highlight disappears, Buddy looks at the new screen and shows the next step, until it's done. Click something else and it adapts.

<div align="center">
<img src="docs/media/guide.gif" width="820" alt="Buddy guiding through Layout, Orientation, Landscape in a document editor, one highlighted step at a time">
<br><sub><i>The editor in this clip is a stand-in drawn by the recording script. Buddy works with your real apps.</i></sub>
</div>

### 🤖 Or just does it for you

Say what you want done: "turn on dark mode", "write a shopping list in Notepad", "rename the photos in Downloads by date". Buddy clicks, types, opens apps, runs commands and edits files, quickly, while a pill at the bottom says what it's doing.

- **Move the mouse and you take over.** Buddy pauses; say "continue" when you're done.
- **Risky steps wait for your spoken "yes"**: sending, posting, deleting, buying, installing.
- **Dictate into other apps**: "write in Claude Code: …" types your words there exactly as you said them.

### 🖼️ Everything it can draw

<table>
<tr>
<td width="50%"><img src="docs/media/sketch-shapes.png" alt="Flow with circle, cloud, diamond, database and document shapes"><br><sub><b>Flows</b> with shapes: rounded, circle, diamond for decisions, database, cloud, document</sub></td>
<td width="50%"><img src="docs/media/sketch-bars.png" alt="Hand-drawn bar chart of page-load time"><br><sub><b>Bar charts</b>, hand-shaded, growing in as Buddy talks</sub></td>
</tr>
<tr>
<td><img src="docs/media/sketch-cycle.png" alt="The water cycle drawn as a loop"><br><sub><b>Cycles</b> for loops and feedback</sub></td>
<td><img src="docs/media/sketch-stack.png" alt="The web stack drawn as layers"><br><sub><b>Stacks</b> for layers</sub></td>
</tr>
<tr>
<td><img src="docs/media/sketch-code.png" alt="A browser box pointing at a small code snippet"><br><sub><b>Code snippets</b>, revealed line by line</sub></td>
<td><img src="docs/media/chat.png" width="300" alt="The chat window with questions in bubbles and labelled answers"><br><sub><b>A chat window</b> when you'd rather type: tap Ctrl+Win</sub></td>
</tr>
</table>

Also: **tables**, **numbered lists**, **groups**, **timelines**, **side-by-side** and **hub** layouts, and sticky notes. Hebrew sketches read right to left.

---

## Install

### Windows 10 / 11

1. Download the **ClaudeBuddy-Setup** installer (.exe) from the [latest release](https://github.com/shugi12345/claude-buddy/releases/latest) and run it.
2. If asked, **sign in** with your Claude account (Pro or Max). Choose the Claude account, **not** the API Console, which bills separately.
3. Find the orange icon in the tray, hold **Ctrl+Win** and talk.

<details>
<summary><b>What the installer does, requirements, uninstalling</b></summary>

- No administrator rights needed.
- Installs Python 3.12 if you don't have it, Claude Buddy's components, and the speech model (about 1.6 GB, plus about 1 GB of GPU add-ons on NVIDIA PCs). The first install takes a few minutes, with a progress window.
- Installs [Claude Code](https://docs.claude.com/en/docs/claude-code/setup) if it's missing.
- SmartScreen may warn about an unknown publisher because the installer isn't code-signed: click **More info → Run anyway**.
- **Needs:** Windows 10/11 64-bit, a Claude Pro or Max subscription, a microphone, about 4 GB of disk. An NVIDIA GPU makes speech recognition faster but isn't required.
- **Uninstall:** Settings → Apps → Claude Buddy. Settings and logs stay in `%APPDATA%\ClaudeBuddy`; delete that folder too if you want them gone.
- **From source:** clone the repo and double-click `Install.cmd`. To build the installer, run `installer\build.cmd` (needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)).
- You can also sign in from a terminal: `claude auth login --claudeai`.

</details>

### Linux (Debian / Ubuntu)

```bash
curl -fsSL https://raw.githubusercontent.com/shugi12345/claude-buddy/main/install.sh | bash
```

Or download the Linux archive from the [latest release](https://github.com/shugi12345/claude-buddy/releases/latest), unpack it and run `./install.sh`.

<details>
<summary><b>Linux details: what's installed, "full control", X11 vs Wayland</b></summary>

- Installs for your user only, into `~/.local/share/claude-buddy`, with an app-menu entry and a `claude-buddy` command. It asks for your password once, for system packages.
- Downloads the speech model (about 1.6 GB, plus about 1 GB of GPU add-ons on NVIDIA PCs) and installs Claude Code if it's missing.
- **"Full control" (optional, asked during install):** Linux doesn't let normal apps notice keys you hold or move the mouse for you. If you allow it, your user joins the `input` group and gets the virtual keyboard/mouse device; log out and in once afterwards. Be aware that any program running as you could then also read keyboard input. Without it, press **Ctrl+Alt+Space** to start talking and again to send (GNOME; elsewhere bind a shortcut to `claude-buddy --talk`), or type in the chat.
- Uninstall: `~/.local/share/claude-buddy/uninstall.sh`.

| | X11 session | Wayland (default on Debian 13 GNOME) |
|---|---|---|
| Voice, chat, sketch tab | ✓ | ✓ |
| Hold-to-talk, shake to stop, take-over | ✓ | ✓ with "full control", otherwise the Ctrl+Alt+Space toggle |
| Screenshots | ✓ instant | ✓ through the desktop's screenshot service (about 0.5–1 s; GNOME may ask once) |
| Pointing at the exact button | ✓ | Approximate: apps don't tell Wayland apps where their buttons are |
| Guide mode noticing your click | ✓ | Notices a click but not where, so it checks the screen to see whether the step happened |
| Explanations hiding when you switch programs | ✓ | — (Wayland apps can't see which window is in front) |
| Do it for me | ✓ | ✓ with "full control"; buttons are pressed through accessibility, so a few may not work |

Tested on Debian 13 with an X11 desktop. The Wayland parts haven't been tested on a real GNOME desktop yet, so please [report problems](https://github.com/shugi12345/claude-buddy/issues). For tray icons on GNOME, the installer turns on the AppIndicator extension.

</details>

> [!TIP]
> Want to look around first without using any of your plan? Run it in practice mode:
> `Start Claude Buddy.cmd --mock` (Linux: `claude-buddy --mock`).

---

## Controls

| To… | Do this |
|---|---|
| Ask something | Hold **Ctrl+Win** (Linux: Ctrl+Super), speak, release |
| Interrupt Buddy | Hold Ctrl+Win again while it's talking |
| Type instead | Tap Ctrl+Win quickly, or **Ctrl+Alt+Q** |
| **Stop and clear everything** | **Shake the mouse**, or press **Esc** |
| Take over a task | Just move the mouse or type; say "continue" to hand it back |
| Stop a task | Esc twice, say "stop", or press ✕ on the pill |
| Move through a guide | Say "next", "back", "repeat", "stop" (הבא, חזור, שוב, עצור), or use the bar at the top |
| Zoom a sketch | Scroll; drag to pan; double-click for whole picture ↔ full size; **− + ⊡** in its top bar |
| Make the sketch tab big / replay it | Double-click its top bar or **⤢**; **↻** to replay |

Explanations belong to the program you asked about: switch to another program and they hide, come back and they return, close the program and they're gone. The sketch tab never steals your keyboard, so you can keep working and ask follow-ups.

---

## Safety

> [!IMPORTANT]
> **Buddy never** types passwords, card or ID numbers, solves CAPTCHAs, turns off antivirus or Windows security, presses anything in "run as administrator" windows, or changes its own program or settings. It asks you to do those yourself.

- **Risky steps wait for a spoken "yes"**, one yes per action: sending, posting, deleting, buying, installing, or changing files outside the folders you allowed. No answer means no.
- **You can always take over** by moving the mouse, and shaking it stops everything.
- **Every action is logged** to `actions.log` (Settings → Open the action log).

### Privacy

- Screenshots go only to Claude, the same as pasting them into claude.ai.
- No screenshot is taken while the active window's title looks private (password, bank, login…). You can edit that list in Settings.
- Your voice never leaves your PC: speech recognition runs locally.

---

## How it works

```
 you hold Ctrl+Win ──► Whisper (on your PC) ──► Claude Code CLI (your subscription)
                                                     │  spoken sentences + drawing commands
                                                     ▼
                 voice (Edge neural voices) ◄── Buddy ──► sketch tab · pointers · guides · hands
```

<details>
<summary><b>The details</b></summary>

- **Ears:** your voice is transcribed on your own PC with Whisper (on an NVIDIA card if you have one, about 0.2–0.5 s).
- **Brain:** the screenshot and your question go to Claude through a warm, long-running `claude -p` session on your subscription. Claude replies with spoken sentences plus small drawing commands (`@scene`, `@show`, `@focus`, `@point`, `@step`…) that run in time with the voice.
- **Mouth:** Microsoft Edge's free neural voices, streamed so Buddy starts speaking from the first chunk of audio. If they're unreachable it uses the built-in system voices.
- **Drawing:** Claude only says *what* goes in the picture; the app lays it out so boxes never overlap, routes arrows around boxes, keeps notes off other things, and sketches it with a pencil look.
- **Pointing:** the app asks the accessibility system for the real button with that name, so highlights sit exactly on it. If it can't find it, it takes a second, zoomed-in look.
- **Noticing a step:** while a guide step is waiting, the app watches clicks and keys and waits until you've stopped for about a second before looking again, so double-clicks and quick sequences count as one.
- **Hands:** a separate, short-lived Claude Code session gets a small tool server (`buddy-pc`) that reads windows as compact text (a Settings page is about 460 tokens, versus thousands for a screenshot) and clicks and types directly. It takes a screenshot only when the text isn't enough. Every risky tool call goes through Buddy's safety check first.
- **Saving your limit:** quick jobs use Haiku, bigger ones Sonnet. Each task starts fresh, steps are batched, and only what changed is sent back. Your claude.ai connectors aren't loaded, which saved about 70k tokens per step in testing. Typical tasks used 6k–25k input tokens, mostly cached. The tray tooltip shows how much of your 5-hour window you've used, and Buddy warns you at 80%.
- Buddy's own windows are invisible to screenshots, so it never sees its own drawings.

Design notes: [docs/design-v2.md](docs/design-v2.md) (voice, explainers, guides) and [docs/design-v3.md](docs/design-v3.md) (doing things, safety, token use).

</details>

---

## Settings

Tray icon → **Settings**: talk keys, microphone, speech model (including a Hebrew-tuned one), voices and speed, captions, the cursor, pointer precision, the privacy filter, Claude model (Sonnet recommended), and start with Windows.

**Doing things for you:** on/off, shake-to-stop and its sensitivity, models for tasks and quick tasks, how many steps before Buddy checks in, how long it waits for yes/no, and the folders Buddy may edit without asking (its own `%USERPROFILE%\Buddy` folder is always allowed).

Plug in a new mic or headset while Buddy is running and it switches over on its own.

---

## Troubleshooting

<details>
<summary><b>Common problems</b></summary>

- **"Not signed in":** click Sign in, or run `claude auth login --claudeai`.
- **Usage limit reached:** that's your subscription's limit; Buddy tells you when it resets.
- **It doesn't hear me:** check the microphone in Settings. Bluetooth headsets switch to low-quality "hands-free" audio while the mic is on; a separate mic sounds better.
- **Ctrl+Win does nothing:** another app may own it; pick other keys in Settings (e.g. RightAlt or F8).
- **A highlight is in the wrong place:** happens in games and some web apps where the system can't see the buttons. Do the step yourself and say "next".
- **Buddy can't click something:** in games, some web apps and admin windows, buttons aren't exposed. Buddy falls back to a screenshot (slower), or asks you to do that step.
- **It keeps pausing during a task:** you moved the mouse, which counts as taking over. Keep your hand off it, or say "continue".
- **Linux: Ctrl+Super does nothing:** you skipped "full control", or haven't logged out and in since. Run the installer again, or use Ctrl+Alt+Space / `claude-buddy --talk`.
- **Linux: Buddy can't see buttons in Chrome or VS Code:** they only share them when accessibility is on (the installer turns on GNOME's `toolkit-accessibility`; restart those apps once).
- **Linux: no tray icon on GNOME:** turn on "AppIndicator and KStatusNotifierItem Support" in the Extensions app.
- **Logs:** tray → Open log folder (`claudebuddy.log`, `pcserver.log`, `actions.log`); on Linux they're in `~/.config/ClaudeBuddy`.

</details>

---

## Development

<details>
<summary><b>Tests and the README's media</b></summary>

```
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.venv\Scripts\python.exe tests\engine_check.py                     (clicking/typing engine, no Claude)
.venv\Scripts\python.exe tests\hands_check.py "task" [simple]      (one real task)
.venv\Scripts\python.exe tests\do_flow_check.py <out-folder>       (full app: do / confirm / take over)
.venv\Scripts\python.exe tests\flow_check.py <out-folder>          (practice-mode end-to-end)
.venv\Scripts\python.exe tests\real_guide_check.py <out-folder>    (real Claude + Windows Settings)
.venv\Scripts\python.exe tests\real_explain_check.py <out-folder>  (real Claude + voice)
```

The GIFs and pictures in this README are recorded from the real app in practice mode, with no Claude calls. Only Buddy's own windows are captured. To re-record them after changing the look:

```
.venv\Scripts\python.exe tools\make_media.py            (all of them, into docs\media)
.venv\Scripts\python.exe tools\make_media.py guide      (just one: kubernetes, table, zoom, guide, stills)
```

</details>

---

<div align="center">

Claude Buddy is an independent open-source project. It is not made by, endorsed by or affiliated with Anthropic. It uses the official Claude Code CLI with your own Claude account.

[MIT License](LICENSE)

</div>
