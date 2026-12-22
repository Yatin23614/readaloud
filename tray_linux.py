"""Top-bar icon for Ubuntu, run as its own small process so GTK and Tk never share one.

Started by readaloud.py; talks to it over the same localhost channel as everything else and
exits when the pipe on its standard input closes (that is, when ReadAloud ends).
"""
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as AI  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

import ctl  # noqa: E402

MENU = [("Read selected text", "read_selection"), ("Read clipboard", "read_clipboard"),
        ("Pause / resume", "pause_resume"), ("Stop reading", "stop"), None,
        ("Show reading bar", "show_bar"), ("Settings…", "open_settings"), None,
        ("Quit ReadAloud", "quit")]


def run(action: str) -> None:
    def worker() -> None:
        try:
            ctl.send({"cmd": "show_bar"} if action == "show_bar" else {"cmd": "action", "name": action})
        except OSError:
            pass
    threading.Thread(target=worker, daemon=True).start()


def main() -> None:
    ind = AI.Indicator.new("readaloud", str(ctl.HERE / "assets" / "readaloud.png"),
                           AI.IndicatorCategory.APPLICATION_STATUS)
    ind.set_status(AI.IndicatorStatus.ACTIVE)
    ind.set_title("ReadAloud")
    menu = Gtk.Menu()
    for item in MENU:
        mi = Gtk.SeparatorMenuItem() if item is None else Gtk.MenuItem(label=item[0])
        if item is not None:
            mi.connect("activate", lambda _w, a=item[1]: run(a))
        menu.append(mi)
    menu.show_all()
    ind.set_menu(menu)

    def wait_for_parent() -> None:
        sys.stdin.read()
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=wait_for_parent, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
