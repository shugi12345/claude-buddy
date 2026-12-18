#!/usr/bin/env bash
# Claude Buddy installer for Debian / Ubuntu (and other apt-based Linux).
#
#   From a download:   ./install.sh
#   One line:          curl -fsSL https://raw.githubusercontent.com/shugi12345/claude-buddy/main/install.sh | bash
#
# Options: --yes (accept the defaults, no questions)  --full-control / --no-full-control
#          --autostart  --no-model  --no-launch  --dir <path> (default ~/.local/share/claude-buddy)
#
# Installs for your user only. sudo is used once for system packages and, if you agree, once for the
# "full control" permissions (see below). Safe to run again: it updates what's there.
set -euo pipefail

REPO="shugi12345/claude-buddy"
APP="${CLAUDE_BUDDY_DIR:-$HOME/.local/share/claude-buddy}"
BIN="$HOME/.local/bin"
YES=0; FULL=""; AUTOSTART=""; MODEL=1; LAUNCH=1
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --full-control) FULL=1 ;;
    --no-full-control) FULL=0 ;;
    --autostart) AUTOSTART=1 ;;
    --no-model) MODEL=0 ;;
    --no-launch) LAUNCH=0 ;;
    --dir) APP="$2"; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
  shift
done

c_or=$'\e[38;5;208m'; c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_dim=$'\e[2m'; c_0=$'\e[0m'
say()  { printf '  %s\n' "$*"; }
section() { printf '\n%s== %s ==%s\n' "$c_or" "$*" "$c_0"; }
ok()   { printf '  %s%s%s\n' "$c_ok" "$*" "$c_0"; }
warn() { printf '  %s%s%s\n' "$c_warn" "$*" "$c_0"; }
die()  { printf '\n  %s%s%s\n\n' "$c_err" "$*" "$c_0"; exit 1; }
# questions work even when this script is piped into bash
ask() {  # ask "question" default(y|n)
  local q="$1" def="$2" a
  if [ "$YES" = 1 ] || [ ! -r /dev/tty ]; then [ "$def" = y ]; return; fi
  local hint="[Y/n]"; [ "$def" = n ] && hint="[y/N]"
  read -r -p "  $q $hint " a </dev/tty || a=""
  a="${a:-$def}"; [[ "$a" =~ ^[Yy] ]]
}
SUDO=""
need_sudo() {
  if [ "$(id -u)" = 0 ]; then SUDO=""; return 0; fi
  command -v sudo >/dev/null || die "This step needs admin rights but 'sudo' isn't installed. Ask your admin to run: $*"
  SUDO="sudo"
}

printf '\n%s  Claude Buddy setup%s\n' "$c_or" "$c_0"
say "${c_dim}A voice screen helper that uses your Claude subscription through Claude Code.${c_0}"

# ------------------------------------------------------------------ where are the app files?
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo "")"
TMP=""
if [ -z "$SRC" ] || [ ! -d "$SRC/claudebuddy" ]; then
  section "Downloading Claude Buddy"
  command -v curl >/dev/null || die "Please install curl first:  sudo apt install curl"
  TMP="$(mktemp -d)"
  URL="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" | grep -o '"tarball_url": *"[^"]*"' | head -1 | cut -d'"' -f4 || true)"
  [ -n "$URL" ] || URL="https://github.com/$REPO/archive/refs/heads/main.tar.gz"
  curl -fsSL "$URL" | tar -xz -C "$TMP" || die "Download failed - check your internet connection."
  SRC="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -1)"
  [ -d "$SRC/claudebuddy" ] || die "The download didn't contain Claude Buddy."
fi
trap '[ -n "$TMP" ] && rm -rf "$TMP"' EXIT

# ------------------------------------------------------------------ system check
. /etc/os-release 2>/dev/null || true
if ! command -v apt-get >/dev/null; then
  warn "This installer is made for Debian/Ubuntu (apt). On ${PRETTY_NAME:-this system} install the equivalents of:"
  warn "python3 + venv, PyGObject with Atspi, PortAudio, espeak-ng, xclip, wl-clipboard, python3-evdev, python3-xlib"
  ask "Continue anyway?" n || exit 1
fi
SESSION="${XDG_SESSION_TYPE:-}"; [ -z "$SESSION" ] && { [ -n "${WAYLAND_DISPLAY:-}" ] && SESSION=wayland || SESSION=x11; }
DESKTOP="$(printf '%s' "${XDG_CURRENT_DESKTOP:-unknown}" | tr '[:upper:]' '[:lower:]')"
say "System: ${PRETTY_NAME:-Linux}, desktop: $DESKTOP ($SESSION)"

# ------------------------------------------------------------------ system packages
if command -v apt-get >/dev/null; then
  section "System packages"
  PKGS="python3 python3-venv python3-pip python3-gi gir1.2-atspi-2.0 at-spi2-core python3-evdev python3-xlib
        libportaudio2 libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-keysyms1 libxcb-shape0
        libxcb-xinerama0 libxcb-randr0 libxcb-render-util0 libxcb-image0 libegl1 libgl1 libfontconfig1
        libdbus-1-3 espeak-ng xclip wl-clipboard fonts-comic-neue fonts-noto-color-emoji curl xdg-utils"
  case "$DESKTOP" in *gnome*) PKGS="$PKGS gnome-shell-extension-appindicator" ;; esac
  missing=""
  for p in $PKGS; do dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"; done
  if [ -n "$missing" ]; then
    say "Installing:$missing"
    need_sudo apt-get install$missing
    $SUDO apt-get update -qq || warn "apt-get update had problems (continuing)"
    # shellcheck disable=SC2086
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing \
      || die "Installing system packages failed. Run: sudo apt-get install$missing"
  fi
  ok "System packages ready."
fi

# ------------------------------------------------------------------ app files
section "Installing Claude Buddy to $APP"
mkdir -p "$APP" "$BIN"
if [ "$(cd "$SRC" && pwd)" != "$(mkdir -p "$APP" && cd "$APP" && pwd)" ]; then
  rm -rf "$APP/claudebuddy"
  cp -r "$SRC/claudebuddy" "$APP/"
  for f in run.pyw requirements.txt install.sh uninstall.sh buddy.png LICENSE README.md CHANGELOG.md; do
    [ -e "$SRC/$f" ] && cp "$SRC/$f" "$APP/"
  done
  find "$APP/claudebuddy" -name '__pycache__' -prune -exec rm -rf {} +
fi
chmod +x "$APP/install.sh" "$APP/uninstall.sh" 2>/dev/null || true

PY=python3
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "Python 3.10 or newer is needed."
if [ ! -x "$APP/.venv/bin/python" ]; then
  say "Creating Claude Buddy's private Python environment..."
  "$PY" -m venv --system-site-packages "$APP/.venv" || die "Couldn't create the Python environment (is python3-venv installed?)"
fi
VPY="$APP/.venv/bin/python"
say "Installing components (first time: a few minutes, about 400 MB)..."
"$VPY" -m pip install --disable-pip-version-check -q --upgrade pip >/dev/null 2>&1 || true
"$VPY" -m pip install --disable-pip-version-check -q -r "$APP/requirements.txt" \
  || die "Installing components failed - check your internet connection and run the installer again."
if command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
  say "NVIDIA graphics card found - adding fast speech recognition (about 1 GB)..."
  "$VPY" -m pip install --disable-pip-version-check -q nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" \
    || warn "(GPU add-on failed - speech recognition will use the processor instead)"
fi
ok "Components ready."

if [ "$MODEL" = 1 ] && [ "${BUDDY_SETUP_SKIP_MODEL:-0}" != 1 ]; then
  say "Downloading the speech recognition model (about 1.6 GB, one time)..."
  "$VPY" -c "import sys; sys.path.insert(0, '$APP'); from claudebuddy.stt import Transcriber; t=Transcriber('large-v3-turbo','auto'); t._load(); print('  speech model ready on', t.device)" \
    || warn "(The model will download the first time you talk instead.)"
fi

# ------------------------------------------------------------------ launcher, menu entry, icon, uninstaller
cat > "$BIN/claude-buddy" <<EOF
#!/bin/sh
exec "$VPY" "$APP/run.pyw" "\$@"
EOF
chmod +x "$BIN/claude-buddy"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
mkdir -p "$ICON_DIR" "$HOME/.local/share/applications"
[ -f "$APP/buddy.png" ] && cp "$APP/buddy.png" "$ICON_DIR/claude-buddy.png"
cat > "$HOME/.local/share/applications/claude-buddy.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Claude Buddy
Comment=Voice screen helper for your Claude subscription
Exec=$BIN/claude-buddy
Icon=claude-buddy
Terminal=false
Categories=Utility;Accessibility;
StartupNotify=false
Actions=Talk;Quit;

[Desktop Action Talk]
Name=Start / stop talking
Exec=$BIN/claude-buddy --talk

[Desktop Action Quit]
Name=Quit
Exec=$BIN/claude-buddy --quit
EOF
command -v update-desktop-database >/dev/null && update-desktop-database -q "$HOME/.local/share/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
ok "Added Claude Buddy to your app menu (command: claude-buddy)."
case ":$PATH:" in *":$BIN:"*) ;; *) warn "Note: $BIN isn't on your PATH yet; it will be after you log out and in." ;; esac

# ------------------------------------------------------------------ full control (input permissions)
section "Hold-to-talk, shake-to-stop and 'do it for me'"
IN_GROUP=0; id -nG "$USER" | tr ' ' '\n' | grep -qx input && IN_GROUP=1
RULE=/etc/udev/rules.d/70-claude-buddy-uinput.rules
if [ "$IN_GROUP" = 1 ] && [ -f "$RULE" ]; then
  ok "Already set up."
  FULL=1
else
  say "Linux doesn't let normal apps notice keys you hold or move the mouse for you. Buddy needs that for:"
  say " - holding Ctrl+Super to talk, from any app"
  say " - shaking the mouse to stop it, and noticing when you take over"
  say " - clicking and typing for you on Wayland desktops (like GNOME on Debian)"
  say "To allow it, your user joins the 'input' group and gets access to the virtual keyboard/mouse device."
  say "${c_warn}Be aware: any program running as you could then also read keyboard input.${c_0}"
  say "Without it, Buddy still works: chat window, explanations and step-by-step guides, and a"
  say "keyboard shortcut you press once to start talking and again to stop."
  if [ -z "$FULL" ]; then if ask "Allow full control?" y; then FULL=1; else FULL=0; fi; fi
  if [ "$FULL" = 1 ]; then
    need_sudo usermod -aG input "$USER"
    $SUDO usermod -aG input "$USER"
    printf 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"\n' | $SUDO tee "$RULE" >/dev/null
    printf 'uinput\n' | $SUDO tee /etc/modules-load.d/claude-buddy.conf >/dev/null
    $SUDO modprobe uinput 2>/dev/null || true
    $SUDO udevadm control --reload-rules 2>/dev/null || true
    $SUDO udevadm trigger --name-match=uinput 2>/dev/null || $SUDO udevadm trigger 2>/dev/null || true
    ok "Done. ${c_warn}Log out and back in once${c_ok} so it takes effect."
  fi
fi

# a talk shortcut that works without full control (GNOME): Ctrl+Alt+Space toggles listening
if [ "$FULL" != 1 ] && [[ "$DESKTOP" == *gnome* ]] && command -v gsettings >/dev/null; then
  KB=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/claude-buddy-talk/
  cur="$(gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings 2>/dev/null || echo '@as []')"
  if [[ "$cur" != *claude-buddy-talk* ]]; then
    new="$(printf '%s' "$cur" | sed -e "s/@as \[\]/[]/" -e "s#\]\$#, '$KB']#" -e "s#\[, #[#")"
    gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "$new" 2>/dev/null || true
  fi
  S="org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$KB"
  gsettings set "$S" name 'Claude Buddy: start/stop talking' 2>/dev/null || true
  gsettings set "$S" command "$BIN/claude-buddy --talk" 2>/dev/null || true
  gsettings set "$S" binding '<Control><Alt>space' 2>/dev/null || true
  ok "Shortcut added: press Ctrl+Alt+Space to start talking, press it again to send."
fi

# ------------------------------------------------------------------ desktop integration
if [[ "$DESKTOP" == *gnome* ]] && command -v gsettings >/dev/null; then
  # apps like Chrome and VS Code only share their buttons with Buddy when this is on
  gsettings set org.gnome.desktop.interface toolkit-accessibility true 2>/dev/null || true
  if command -v gnome-extensions >/dev/null; then
    gnome-extensions enable ubuntu-appindicators@ubuntu.com 2>/dev/null \
      && ok "Turned on GNOME's tray icons (AppIndicator extension) so Buddy's icon shows in the top bar." \
      || say "To see Buddy's tray icon in GNOME's top bar, turn on 'AppIndicator and KStatusNotifierItem Support' in the Extensions app after logging in again."
  fi
fi

if [ -z "$AUTOSTART" ]; then if ask "Start Claude Buddy automatically when you log in?" y; then AUTOSTART=1; else AUTOSTART=0; fi; fi
AS="$HOME/.config/autostart/claude-buddy.desktop"
if [ "$AUTOSTART" = 1 ]; then
  mkdir -p "$(dirname "$AS")"
  printf '[Desktop Entry]\nType=Application\nName=Claude Buddy\nExec=%s\nIcon=claude-buddy\nX-GNOME-Autostart-enabled=true\n' "$BIN/claude-buddy" > "$AS"
  ok "Claude Buddy will start when you log in (turn off in its Settings)."
fi

# ------------------------------------------------------------------ Claude Code
section "Claude Code"
export PATH="$HOME/.local/bin:$HOME/.claude/local:$PATH"
if ! command -v claude >/dev/null; then
  say "Claude Code isn't installed. It's what lets Claude Buddy use your Claude subscription."
  say "Installing it with Anthropic's official installer (https://claude.ai/install.sh)..."
  curl -fsSL https://claude.ai/install.sh | bash || warn "Claude Code install failed. See https://docs.claude.com/en/docs/claude-code/setup"
fi
if command -v claude >/dev/null; then
  ok "Claude Code: $(claude --version 2>/dev/null | head -1)"
  st="$(claude auth status --text 2>&1 | head -3 || true)"
  [ -n "$st" ] && say "$st"
  say "If you're not signed in, Buddy shows a Sign in button. Choose your Claude account"
  say "(Pro or Max subscription) - NOT the API Console, which bills separately."
fi

# ------------------------------------------------------------------ done
section "Done"
if [ "$FULL" = 1 ] && [ "$IN_GROUP" = 0 ]; then
  ok "Log out and back in, then hold Ctrl+Super, ask a question out loud, and let go."
elif [ "$FULL" = 1 ]; then
  ok "Hold Ctrl+Super, ask a question out loud, and let go."
else
  ok "Open Claude Buddy from your app menu. Press Ctrl+Alt+Space to talk (again to send), or type in its window."
fi
say "Uninstall any time with: $APP/uninstall.sh"
if [ "$LAUNCH" = 1 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }; then
  "$BIN/claude-buddy" --quit >/dev/null 2>&1 || true
  sleep 1
  nohup "$BIN/claude-buddy" >/dev/null 2>&1 &
  say "Claude Buddy is starting."
fi
echo
