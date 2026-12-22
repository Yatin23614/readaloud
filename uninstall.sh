#!/usr/bin/env bash
# Stops ReadAloud and removes what install.sh added for this user. Your settings in
# ~/.config/readaloud are kept unless you pass --purge. Delete this folder yourself afterwards.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
data="${XDG_DATA_HOME:-$HOME/.local/share}/readaloud"

"$HOME/.local/bin/readaloud" quit >/dev/null 2>&1 && echo "Stopped ReadAloud." || true
if [ -x "$data/venv/bin/python" ]; then
  "$data/venv/bin/python" "$here/linux_support.py" uninstall
fi
rm -rf "$data/venv"
rmdir "$data" 2>/dev/null || true
rm -f "$HOME/.local/bin/readaloud"
if [ "${1:-}" = "--purge" ]; then rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/readaloud"; fi
echo "Done. You can now delete $here"
