"""Linux (Ubuntu) counterparts of the Windows-only parts of ReadAloud.

- get_selection():   the text highlighted in any app, read from the PRIMARY selection, so no
                     keys are simulated and the clipboard is left alone
- make_hotkeys():    global hotkeys without root. X11: key grabs. GNOME on Wayland (Ubuntu's
                     default session): GNOME custom shortcuts, because Wayland doesn't let an
                     app listen for keys
- shape helpers:     rounded and click-through windows (X11 SHAPE extension, also via XWayland)
- desktop entries:   the app menu and start-at-login files
"""
from __future__ import annotations

import ast
import json
import logging
import os
import select
import shutil
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger("readaloud")
HERE = Path(__file__).resolve().parent


def is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"


def is_gnome() -> bool:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    return "GNOME" in desktop or "UNITY" in desktop


# ---------------------------------------------------------------- selection
def _output(cmd: list[str], timeout: float = 1.5) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""


def _selection(name: str) -> str:
    """name: "primary" (highlighted text) or "clipboard"."""
    # xclip first, on Wayland too: it goes through XWayland and never takes the focus,
    # while wl-paste may have to open a window for a moment on GNOME.
    text = _output(["xclip", "-selection", name, "-o", "-target", "UTF8_STRING"])
    if not text.strip() and is_wayland() and shutil.which("wl-paste"):
        text = _output(["wl-paste", "--no-newline", *(["--primary"] if name == "primary" else [])])
    return text


def get_selection() -> str:
    return _selection("primary")


def get_clipboard() -> str:
    return _selection("clipboard")


# ---------------------------------------------------------------- hotkeys
MODIFIERS = ("ctrl", "alt", "shift", "windows")
# our name (as the `keyboard` package spells it on Windows) -> X11 keysym name
KEYSYMS = {
    "page up": "Page_Up", "page down": "Page_Down", "space": "space", "enter": "Return",
    "esc": "Escape", "tab": "Tab", "backspace": "BackSpace", "delete": "Delete",
    "insert": "Insert", "home": "Home", "end": "End", "up": "Up", "down": "Down",
    "left": "Left", "right": "Right", "-": "minus", "=": "equal", ",": "comma", ".": "period",
    "/": "slash", ";": "semicolon", "'": "apostrophe", "[": "bracketleft",
    "]": "bracketright", "\\": "backslash", "`": "grave", "plus": "plus",
}
NAMES = {v.lower(): k for k, v in KEYSYMS.items()} | {"prior": "page up", "next": "page down"}


def split_combo(combo: str) -> tuple[list[str], str]:
    """'ctrl+alt+page up' -> (['ctrl', 'alt'], 'Page_Up'). ValueError if it isn't a hotkey."""
    parts = [p.strip().lower() for p in combo.split("+")]
    mods = [m for m in MODIFIERS if m in parts]
    keys = [p for p in parts if p not in MODIFIERS]
    if len(keys) != 1 or not keys[0]:
        raise ValueError(f"not a valid hotkey: {combo!r}")
    key = keys[0]
    if key in KEYSYMS:
        return mods, KEYSYMS[key]
    if len(key) == 1:
        return mods, key
    if key[0] == "f" and key[1:].isdigit():
        return mods, key.upper()
    raise ValueError(f"unknown key {key!r} in {combo!r}")


def accelerator(combo: str) -> str:
    """'ctrl+alt+r' -> '<Control><Alt>r', the way GNOME writes shortcuts."""
    mods, key = split_combo(combo)
    names = {"ctrl": "<Control>", "alt": "<Alt>", "shift": "<Shift>", "windows": "<Super>"}
    return "".join(names[m] for m in mods) + key


def combo_from_event(state: int, keysym: str) -> str | None:
    """Turn a Tk <KeyPress> into our spelling; None while only modifiers are held."""
    k = keysym.lower()
    if k.startswith(("control", "alt", "shift", "super", "meta", "caps", "num_lock", "iso_", "hyper")):
        return None
    if k == "escape":
        return "esc"
    mods = [m for m, bit in (("ctrl", 0x4), ("alt", 0x8), ("shift", 0x1), ("windows", 0x40)) if state & bit]
    name = NAMES.get(k, k)
    try:
        split_combo("+".join([*mods, name]))
    except ValueError:
        return None
    return "+".join([*mods, name])


class X11Hotkeys:
    """Grab key combinations on the X server. No root needed, and the app in front of you
    never sees them. Closing the connection releases every grab."""

    def __init__(self, bindings: dict) -> None:
        from Xlib import X, XK, display, error

        self.X = X
        self.failed: list[str] = []
        self.d = display.Display()
        self.map: dict[tuple[int, int], object] = {}
        root = self.d.screen().root
        masks = {"ctrl": X.ControlMask, "alt": X.Mod1Mask, "shift": X.ShiftMask, "windows": X.Mod4Mask}
        for combo, fn in bindings.items():
            try:
                mods, key = split_combo(combo)
                code = self.d.keysym_to_keycode(XK.string_to_keysym(key))
                if not code:
                    raise ValueError(f"no such key on this keyboard: {key}")
            except ValueError as exc:
                log.error("hotkey %r skipped: %s", combo, exc)
                self.failed.append(combo)
                continue
            mask = 0
            for m in mods:
                mask |= masks[m]
            taken = error.CatchError(error.BadAccess)
            for lock in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):  # Caps / Num Lock on
                root.grab_key(code, mask | lock, False, X.GrabModeAsync, X.GrabModeAsync, onerror=taken)
            self.d.sync()
            if taken.get_error():
                log.error("hotkey %s is already used by another program", combo)
                self.failed.append(combo)
                continue
            self.map[(code, mask)] = fn
        self._r, self._w = os.pipe()
        self._thread = threading.Thread(target=self._run, daemon=True, name="hotkeys")
        self._thread.start()

    def _run(self) -> None:
        X = self.X
        care = X.ControlMask | X.Mod1Mask | X.ShiftMask | X.Mod4Mask
        try:
            while True:
                while self.d.pending_events():
                    e = self.d.next_event()
                    if e.type == X.KeyPress:
                        fn = self.map.get((e.detail, e.state & care))
                        if fn:
                            fn()
                ready, _, _ = select.select([self.d.fileno(), self._r], [], [])
                if self._r in ready:
                    break
        except Exception:
            log.exception("hotkey listener stopped")
        finally:
            self.d.close()
            os.close(self._r)

    def stop(self) -> None:
        if self._w is not None:
            os.close(self._w)  # wakes the thread, which closes the connection
            self._w = None
            self._thread.join(2)


GS_LIST = "org.gnome.settings-daemon.plugins.media-keys"
GS_ITEM = GS_LIST + ".custom-keybinding"
GS_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/readaloud-"


def _gsettings(*args: str) -> str:
    r = subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise OSError(r.stderr.strip() or "gsettings failed")
    return r.stdout.strip()


def _gnome_paths() -> list[str]:
    raw = _gsettings("get", GS_LIST, "custom-keybindings")
    return list(ast.literal_eval(raw.removeprefix("@as ")))


class GnomeHotkeys:
    """Custom shortcuts in GNOME Settings > Keyboard, each running `ctl.py <action>`.
    Only entries whose path starts with GS_PATH are touched; your own shortcuts are kept."""

    def __init__(self, actions: dict) -> None:
        self.failed: list[str] = []
        self.clear()
        paths = []
        for action, combo in actions.items():
            try:
                acc = accelerator(combo)
            except ValueError as exc:
                log.error("hotkey %r skipped: %s", combo, exc)
                self.failed.append(combo)
                continue
            path = f"{GS_PATH}{action.replace('_', '-')}/"
            where = f"{GS_ITEM}:{path}"
            for key, value in (("name", f"ReadAloud: {action.replace('_', ' ')}"),
                               ("command", f'"{sys.executable}" "{HERE / "ctl.py"}" {action}'),
                               ("binding", acc)):
                _gsettings("set", where, key, json.dumps(value, ensure_ascii=False))  # gsettings wants it quoted
            paths.append(path)
        _gsettings("set", GS_LIST, "custom-keybindings", str(_gnome_paths() + paths))

    @staticmethod
    def clear() -> None:
        paths = _gnome_paths()
        ours = [p for p in paths if p.startswith(GS_PATH)]
        if ours:
            keep = [p for p in paths if p not in ours]
            _gsettings("set", GS_LIST, "custom-keybindings", str(keep) if keep else "[]")
            for p in ours:
                _gsettings("reset-recursively", f"{GS_ITEM}:{p}")

    def stop(self) -> None:
        self.clear()


def make_hotkeys(bindings: dict):
    """bindings: {action: (combo, callback)}. Returns an object with stop() and .failed."""
    if not is_wayland():
        return X11Hotkeys({combo: fn for combo, fn in bindings.values()})
    if is_gnome() and shutil.which("gsettings"):
        return GnomeHotkeys({action: combo for action, (combo, _) in bindings.items()})
    raise OSError("this Wayland desktop has no way to set global hotkeys for you. In its keyboard "
                  "settings, add a shortcut that runs:  readaloud read_selection")


# ---------------------------------------------------------------- window shapes
_shape_display = None


def _x_window(win):
    """The X window (outermost one Tk made) behind a Tk toplevel."""
    global _shape_display
    from Xlib import display

    if _shape_display is None:
        _shape_display = display.Display()
    d = _shape_display
    win.update_idletasks()
    w = d.create_resource_object("window", win.winfo_id())
    root = d.screen().root.id
    parent = w.query_tree().parent
    return d, (parent if parent and parent.id != root else w)


def rounded_rects(w: int, h: int, r: int) -> list[tuple[int, int, int, int]]:
    """A rounded rectangle as a list of (x, y, w, h) strips."""
    r = max(0, min(r, w // 2, h // 2))
    out = [(0, r, w, h - 2 * r)] if h > 2 * r else []
    for i in range(r):
        inset = r - int((r * r - (r - i - 0.5) ** 2) ** 0.5 + 0.5)
        out += [(inset, i, w - 2 * inset, 1), (inset, h - 1 - i, w - 2 * inset, 1)]
    return out


def round_window(win, radius: int, width: int, height: int) -> bool:
    try:
        from Xlib.ext import shape

        d, w = _x_window(win)
        w.shape_rectangles(shape.SO.Set, shape.SK.Bounding, 0, 0, 0, rounded_rects(width, height, radius))
        d.sync()
        return True
    except Exception:
        log.debug("rounded corners unavailable", exc_info=True)
        return False


def click_through(win) -> bool:
    try:
        from Xlib.ext import shape

        d, w = _x_window(win)
        w.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [])
        d.sync()
        return True
    except Exception:
        log.debug("click-through unavailable", exc_info=True)
        return False


def active_window_pid() -> int:
    """Process id of the app in front, or 0 if the window manager doesn't say."""
    try:
        from Xlib import X, display

        d = display.Display()
        try:
            active = d.screen().root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            win = d.create_resource_object("window", active.value[0])
            return int(win.get_full_property(d.intern_atom("_NET_WM_PID"), X.AnyPropertyType).value[0])
        finally:
            d.close()
    except Exception:
        return 0


def has_compositor() -> bool:
    """Can windows be see-through here? (Always on Ubuntu's desktop; not on bare window managers.)"""
    try:
        from Xlib import display

        d = display.Display()
        try:
            return bool(d.get_selection_owner(d.intern_atom("_NET_WM_CM_S0")))
        finally:
            d.close()
    except Exception:
        return False


def prefers_dark() -> bool:
    out = _output(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"])
    if "dark" in out:
        return True
    return "dark" in _output(["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"]).lower()


# ---------------------------------------------------------------- desktop entries
def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


APPS = data_home() / "applications"
AUTOSTART = config_home() / "autostart" / "readaloud.desktop"


def desktop_entry(cmd: list[str], name: str, comment: str, wm_class: str = "") -> str:
    def quote(s: str) -> str:
        for ch in '\\"`$':
            s = s.replace(ch, "\\" + ch)
        return '"' + s.replace("%", "%%") + '"'

    return "\n".join([
        "[Desktop Entry]", "Type=Application", f"Name={name}", f"Comment={comment}",
        "Exec=" + " ".join(quote(c) for c in cmd), f"Icon={HERE / 'assets' / 'readaloud.png'}",
        "Terminal=false", "Categories=Utility;Accessibility;",
        *([f"StartupWMClass={wm_class}"] if wm_class else []), "",
    ])


def write_entry(path: Path, settings: bool) -> None:
    import readaloud as ra

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(desktop_entry(
        ra.launch_cmd(settings), "ReadAloud Settings" if settings else "ReadAloud",
        "Voices, hotkeys and options" if settings else "Read selected text aloud",
        "ReadAloudSettings" if settings else ""), encoding="utf-8")


def install_menu() -> None:
    write_entry(APPS / "readaloud.desktop", False)
    write_entry(APPS / "readaloud-settings.desktop", True)


def uninstall_menu() -> None:
    for p in (APPS / "readaloud.desktop", APPS / "readaloud-settings.desktop", AUTOSTART):
        p.unlink(missing_ok=True)
    try:
        GnomeHotkeys.clear()
    except (OSError, subprocess.TimeoutExpired):
        pass  # not GNOME: nothing to clean up


if __name__ == "__main__":  # used by install.sh and uninstall.sh
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "install":
        install_menu()
        if "--start-at-login" in sys.argv:
            write_entry(AUTOSTART, False)
    elif action == "uninstall":
        uninstall_menu()
    else:
        sys.exit("usage: linux_support.py install [--start-at-login] | uninstall")
