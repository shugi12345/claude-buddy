#!/usr/bin/env bash
# Remove Claude Buddy (installed by install.sh). Your settings stay unless you agree to remove them.
set -uo pipefail
APP="${CLAUDE_BUDDY_DIR:-$HOME/.local/share/claude-buddy}"
ask() { local a; [ -r /dev/tty ] || return 1; read -r -p "  $1 [y/N] " a </dev/tty || a=""; [[ "$a" =~ ^[Yy] ]]; }

echo
echo "  Removing Claude Buddy..."
"$HOME/.local/bin/claude-buddy" --quit >/dev/null 2>&1 || true
sleep 1
rm -f "$HOME/.local/bin/claude-buddy" "$HOME/.local/share/applications/claude-buddy.desktop" \
      "$HOME/.local/share/icons/hicolor/256x256/apps/claude-buddy.png" "$HOME/.config/autostart/claude-buddy.desktop"
if command -v gsettings >/dev/null; then
  KB=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/claude-buddy-talk/
  cur="$(gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings 2>/dev/null || echo '')"
  if [[ "$cur" == *claude-buddy-talk* ]]; then
    new="$(printf '%s' "$cur" | sed -e "s#, '$KB'##" -e "s#'$KB', ##" -e "s#'$KB'##")"
    [ "$new" = "[]" ] && new="@as []"
    gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "$new" 2>/dev/null || true
  fi
fi
rm -rf "$APP"
echo "  Claude Buddy is removed."

if [ -d "$HOME/.config/ClaudeBuddy" ] && ask "Also delete your Buddy settings, logs and action log (~/.config/ClaudeBuddy)?"; then
  rm -rf "$HOME/.config/ClaudeBuddy"
fi
RULE=/etc/udev/rules.d/70-claude-buddy-uinput.rules
if [ -f "$RULE" ] && ask "Also undo the 'full control' permissions (needs your password)?"; then
  sudo rm -f "$RULE" /etc/modules-load.d/claude-buddy.conf
  sudo gpasswd -d "$USER" input >/dev/null 2>&1 || true
  sudo udevadm control --reload-rules 2>/dev/null || true
  echo "  Done (log out and back in to finish)."
fi
echo "  Claude Code itself is still installed; remove it separately if you want."
echo
