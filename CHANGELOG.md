# Changelog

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
