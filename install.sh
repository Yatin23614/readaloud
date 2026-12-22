#!/usr/bin/env bash
# Installs ReadAloud for the current user on Ubuntu (22.04 or newer) and other Debian-based systems.
#
#   ./install.sh                    install and start it
#   ./install.sh --start-at-login   also start it when you sign in
#   ./install.sh --no-start         install only
#
# System packages need sudo; everything else goes in your home folder. Run it as yourself.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
venv="${XDG_DATA_HOME:-$HOME/.local/share}/readaloud/venv"
bin="$HOME/.local/bin"
login="" start=1
for arg in "$@"; do
  case "$arg" in
    --start-at-login) login="--start-at-login" ;;
    --no-start) start=0 ;;
    *) sed -n '2,8p' "$0"; exit 2 ;;
  esac
done
if [ -n "${SUDO_USER:-}" ]; then
  echo "Run this without sudo. It asks for your password when it needs it." >&2
  exit 1
fi

packages=(python3-tk python3-venv python3-numpy python3-gi gir1.2-gtk-3.0 gir1.2-atspi-2.0
          gir1.2-ayatanaappindicator3-0.1 at-spi2-core xclip wl-clipboard libglib2.0-bin fonts-ubuntu)
missing=()
for p in "${packages[@]}"; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || missing+=("$p")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "Installing system packages: ${missing[*]}"
  echo "This can take a few minutes on a slow connection. Please let it finish."
  sudo=""; [ "$(id -u)" -eq 0 ] || sudo="sudo"
  $sudo apt-get update -qq || echo "Some package lists could not be refreshed; continuing."
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=5 install -y "${missing[@]}"
fi

# Use the system's own Python: Tk and the GNOME bindings are installed for that one, not for
# versions from pyenv, conda or a PPA.
python=""
for cand in /usr/bin/python3 /usr/bin/python3.1[0-9]; do
  if [ -x "$cand" ] && "$cand" -c 'import sys, tkinter, gi, ensurepip; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    python="$cand"; break
  fi
done
if [ -z "$python" ]; then
  echo "No system Python 3.10+ with Tk was found. ReadAloud needs Ubuntu 22.04 or newer." >&2
  exit 1
fi
echo "Using $("$python" --version) ($python)"

echo "Installing Python packages..."
# Keep a working environment, so that a failed update never breaks the installed app.
if ! "$venv/bin/python" -m pip --version >/dev/null 2>&1; then
  "$python" -m venv --clear --system-site-packages "$venv"
fi
tries=6
for try in $(seq "$tries"); do  # finished downloads are cached, so each try gets further
  if "$venv/bin/python" -m pip install --disable-pip-version-check --prefer-binary \
      --timeout 90 --retries 5 -r "$here/requirements.txt" 2>"$venv/pip-errors.log"; then
    break
  fi
  if [ "$try" -eq "$tries" ]; then
    tail -n 3 "$venv/pip-errors.log" >&2
    echo "The downloads kept failing. Check your internet and run this again; it continues where it stopped." >&2
    exit 1
  fi
  echo "The download was interrupted. Trying again ($((try + 1)) of $tries)..."
  sleep $((try * 2))
done

mkdir -p "$bin"
printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$venv/bin/python" "$here/ctl.py" > "$bin/readaloud"
chmod +x "$bin/readaloud"
"$venv/bin/python" "$here/linux_support.py" install $login

if [ "$start" -eq 1 ]; then
  if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    "$bin/readaloud" quit >/dev/null 2>&1 && sleep 1 || true  # replace a running older copy
    "$bin/readaloud" start
    echo "ReadAloud is running. Select text anywhere and press Ctrl+\`."
  else
    echo "No desktop session here, so ReadAloud was not started."
  fi
fi
echo "Installed. Open \"ReadAloud Settings\" from your apps, or press Ctrl+Alt+O."
case ":$PATH:" in *":$bin:"*) ;; *) echo "The 'readaloud' command works in new terminals after you sign in again." ;; esac
