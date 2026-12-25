# Changelog

## 1.2.0 - 2026-12-25

- Much faster voice: starts after the first clause, uses the quicker version of the same Ava voice (the Multilingual one is still in Settings), no gaps between sentences.
- Bad internet: slow requests are retried in parallel, the built-in voice steps in, answers resume after a drop, captions say when the connection is slow, screenshots upload smaller.
- The mic, screenshots and uploads no longer freeze the interface; the screenshot is taken while your words are recognised.
- Speech recognition is faster and starts without internet.
- Smooth sketches and chat, and Buddy no longer slows down the mouse.
- "Do it for me": faster looking, opening and waiting; choosing from a drop-down works in more apps.
- Tests: `python tests/run_all.py` (add `--live` for real clicks in a test window).
- **New README** with GIFs recorded from the app: sketching, tables, follow-along zoom and a step-by-step
  guide, plus a gallery of everything the sketch tab can draw. `tools/make_media.py` re-records them.
- The sketch tab picks its diagram direction from its real size when you've resized it or made it big.

## 1.1.0 - 2026-12-18

- **Richer sketches:** tables, numbered/bulleted lists, bar charts and code snippets; box shapes
  (rounded, circle, diamond, database, cloud, document); new "cycle" and "stack" layouts. Rows, items
  and bars appear one by one and the one being talked about is highlighted. Hebrew tables read right to left.
- **Zoom that keeps text readable:** big diagrams zoom in on what's being explained and glide along
  (with a small overview map); scroll to zoom, drag to look around, double-click, − + ⊡ buttons,
  "Follow along" to hand control back.
- **Faster replies:** Buddy starts speaking from the first slice of audio instead of waiting for the
  whole sentence (~0.4 s sooner), and warms up the voice connection at start-up and when you press the
  talk key (the first answer after a pause starts ~2.5 s sooner). Each answer's timings are logged.
- **Smoother:** shaking the mouse (and anything else that clears) fades the drawings, sketch tab,
  captions, bars and cursor out instead of cutting them.

- **Linux (Debian/Ubuntu):** new `install.sh` installer (per-user; sudo only for system packages and the
  optional "full control" permissions) with an app-menu entry, uninstaller and optional autostart.
  See the README's Linux section for what works on X11 and on Wayland.
- **Sketch tab:** explanations open in a large floating whiteboard in the middle of the screen instead of
  dimming the whole screen, drawn smoothly at 60 fps. Drag it, resize it, make it big, replay it; it never
  takes your keyboard.
- **Explanations stay with their program:** pointers, guide highlights and the sketch tab hide when you
  switch to another program, come back with it, follow it when it moves and close when it closes.
  Captions always stay on top of everything Buddy draws, and labels and notes keep clear of each other.
- **Clearer chat window:** your questions in bubbles, each reply labelled (answer, sketch, guide, doing it)
  and split into short paragraphs, guide steps listed one per line.
- **Steady task pill:** the status dot pulses in place instead of blinking, so the text no longer jumps.
- **Buddy's cursor only appears when it's needed:** while you talk, while it thinks or points, and during a
  guide or task (Settings can keep it always on).
- **Shake the mouse to clear everything:** stops talking and any task, and removes drawings, the sketch
  tab and the guide.
- **Guide fixes:** after a step, Buddy waits until you've stopped clicking before it looks, so steps that
  need two clicks are seen correctly; and a guide always ends with "✓ Done" instead of staying open.
- **"Write this in Claude Code / ChatGPT / the chat":** Buddy types your words there exactly instead of
  trying to do what they say, and it never changes its own program files.
- **Microphones and speakers** plugged in or switched while Buddy runs are picked up automatically.
- **Hand-drawn diagrams:** pencil outlines, marker fills and handwriting labels, drawn in as they're
  spoken; the part being discussed gets circled in orange marker.
- **Clearer diagrams:** Claude gets concrete rules (one idea per sketch, 3-8 short-labelled boxes, every box
  connected); the layout picks the direction that fits, makes room for arrow labels and routes arrows
  around boxes, with backward arrows drawn as side loops.
- **Simpler chat window:** title, new chat, settings and close; the conversation; a text box.

## 1.0.0 - 2026-12-18

First public release.

- **Voice:** hold Ctrl+Win to talk, in English or Hebrew. Speech recognition runs on your own PC
  (Whisper, using an NVIDIA GPU when there is one). Answers are spoken aloud with Edge neural voices,
  falling back to the built-in Windows voices.
- **Answer mode:** Buddy's cursor flies to the thing it's talking about, landing on the real button
  through Windows UI Automation.
- **Explain mode:** dims the screen and draws a new diagram, revealing each part as it's spoken.
- **Guide mode:** one highlighted step at a time. Each highlight clears when you click it, then Buddy
  takes a new screenshot and gives the next step.
- **Do mode:** Buddy controls the PC (click, type, open apps, shell, files, web) through Claude Code
  and the `buddy-pc` tool server.
  - Moving the mouse or typing pauses Buddy so you can take over. Esc twice stops the task.
  - Shaking the mouse makes Buddy stop talking.
  - Risky actions need a spoken "yes". Password, payment and CAPTCHA steps are left to you.
  - Every action is written to an action log.
- **Usage:** frugal by design. Windows are read as compact text, quick jobs use Haiku, and claude.ai
  connectors are kept out of the session. The tray shows a usage meter, with a warning at 80%.
- **Install:** Windows installer (per-user, no admin), with an uninstaller and Start menu and desktop
  shortcuts.
