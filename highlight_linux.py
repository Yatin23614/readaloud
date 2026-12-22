"""Highlight the word being spoken inside the app you're reading from (Linux version).

Uses AT-SPI, the Linux accessibility API, to find where the selected text is on screen, then
puts a click-through yellow marker over the current word. The other app is never changed.

Works in apps that expose their text to AT-SPI (GNOME Text Editor, gedit, Firefox,
LibreOffice; Chrome needs --force-renderer-accessibility). Wayland apps aren't told where
they are on screen, so there the marker is off and reading works as usual.
"""
import bisect
import logging
import threading
import time

import linux_support as ls

log = logging.getLogger("readaloud")
MARK_COLOR, MARK_ALPHA = "#ffd60a", 0.38
MAX_GAP = 250  # characters a word may be from the previous one before we call it lost
MAX_NODES = 1500  # stop looking for the focused text after this many widgets


class SourceHighlighter:
    def __init__(self, root, reader) -> None:
        if ls.is_wayland():
            raise OSError("Wayland doesn't tell apps where their windows are")
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        self.Atspi = Atspi
        Atspi.init()
        Atspi.set_timeout(300, 1000)  # never hang on an app that doesn't answer
        self.root, self.reader = root, reader
        self.lock = threading.Lock()
        self.pending = None  # (text object, start, end) seen by capture()
        self.source = None  # the same, for the text being read now
        self.doc = None
        self.rects: list = []
        self._marks: list = []
        self._drawn: list = []
        self.see_through = ls.has_compositor()
        threading.Thread(target=self._worker, daemon=True, name="highlight").start()
        root.after(30, self._paint)

    # ------------------------------------------------ called from the hotkey thread
    def capture(self) -> bool:
        try:
            self.pending = self._find_selection()
        except Exception:
            log.debug("could not read the selection via AT-SPI", exc_info=True)
            self.pending = None
        return self.pending is not None

    def attach(self, doc) -> None:
        with self.lock:
            self.source, self.doc, self.pending = self.pending, doc, None
            self.rects = []

    # ------------------------------------------------ finding the text
    def _find_selection(self):
        """The selected text in the window in front. While the hotkey is held down, X takes the
        focus away and apps say they aren't active, so match the window's process as well."""
        A = self.Atspi
        pid = ls.active_window_pid()
        desktop = A.get_desktop(0)
        for _ in range(6):
            matched = False
            deadline = time.time() + 1.0
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                if not app:
                    continue
                same = bool(pid) and app.get_process_id() == pid
                for j in range(app.get_child_count()):
                    win = app.get_child_at_index(j)
                    if not win:
                        continue
                    win.clear_cache()  # nothing here processes AT-SPI events, so ask afresh
                    if same or win.get_state_set().contains(A.StateType.ACTIVE):
                        matched = True
                        found = self._selected_below(win, deadline)
                        if found:
                            return found
            if matched:  # looked in the right app; it doesn't expose a selection
                return None
            time.sleep(0.05)
        return None

    def _selected_below(self, win, deadline):
        A = self.Atspi
        todo, seen = [win], 0
        while todo and seen < MAX_NODES and time.time() < deadline:
            node = todo.pop()
            seen += 1
            try:
                if not node.get_state_set().contains(A.StateType.SHOWING):
                    continue
                text = node.get_text_iface()
                if text and A.Text.get_n_selections(text) > 0:
                    r = A.Text.get_selection(text, 0)
                    # U+FFFC marks an embedded child: the real text is further down
                    body = A.Text.get_text(text, r.start_offset, r.end_offset)
                    if body.replace("\ufffc", "").strip():
                        return text, min(r.start_offset, r.end_offset), max(r.start_offset, r.end_offset)
                todo += [node.get_child_at_index(k) for k in reversed(range(min(node.get_child_count(), 200)))]
            except Exception:
                continue  # the widget went away while we looked
        return None

    # ------------------------------------------------ following the speech
    def _worker(self) -> None:
        last, last_s0, content, at = None, -1, "", 0
        current = None
        while True:
            time.sleep(0.03)
            with self.lock:
                source, doc = self.source, self.doc
            r = self.reader
            if source is None or r.doc is not doc or r.state() == "idle":
                self.rects = []
                continue
            text, start, end = source
            try:
                if current is not source:
                    current, last, last_s0, at = source, None, -1, 0
                    content = self.Atspi.Text.get_text(text, start, end).lower()
                word = self._current_word()
                if word is None:
                    continue
                if word != last:
                    last = word
                    s0, s1 = word
                    if s0 < last_s0:
                        at = 0  # jumped back: search from the start again
                    last_s0 = s0
                    needle = doc.spoken[s0:s1].strip().lower()
                    i = content.find(needle, at, at + MAX_GAP + len(needle)) if needle else -1
                    if i < 0:
                        continue
                    at = i + len(needle)
                    self.rects = self._word_rects(text, start + i, start + at)
            except Exception:
                log.debug("highlight lookup failed", exc_info=True)
                self.rects = []

    def _word_rects(self, text, a: int, b: int) -> list:
        A = self.Atspi
        e = A.Text.get_range_extents(text, a, b, A.CoordType.SCREEN)
        if e.width <= 0 or e.height <= 0 or e.x < 0 or e.y < 0:
            return []
        return [(e.x, e.y, e.width, e.height)]

    def _current_word(self):
        import pygame

        r = self.reader
        p = r.playing
        if not p or p.sid != r.session or not p.words:
            return None
        i = bisect.bisect_right([w[0] for w in p.words], pygame.mixer.music.get_pos()) - 1
        return (p.words[i][2], p.words[i][3]) if i >= 0 else None

    # ------------------------------------------------ Tk main thread: draw the markers
    def _make_mark(self):
        import tkinter as tk

        m = tk.Toplevel(self.root)
        m.withdraw()
        m.overrideredirect(True)
        m.configure(bg=MARK_COLOR)
        m.update_idletasks()  # the opacity only sticks once the window exists
        if self.see_through:
            m.attributes("-alpha", MARK_ALPHA)
        ls.click_through(m)
        return m

    def _paint(self) -> None:
        try:
            rects = list(self.rects)
            if rects != self._drawn:
                self._drawn = rects
                while len(self._marks) < len(rects):
                    self._marks.append(self._make_mark())
                for i, m in enumerate(self._marks):
                    if i >= len(rects):
                        m.withdraw()
                        continue
                    x, y, w, h = rects[i]
                    if self.see_through:
                        m.geometry(f"{w + 4}x{h + 2}+{x - 2}+{y - 1}")
                    else:  # a solid block would hide the word, so underline it
                        m.geometry(f"{w}x3+{x}+{y + h - 1}")
                    m.deiconify()
                    m.lift()
        except Exception:
            log.exception("highlight paint failed")
        self.root.after(30, self._paint)
