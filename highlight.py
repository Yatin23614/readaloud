"""Highlight the word being spoken inside the app you're reading from.

Uses Windows UI Automation (the accessibility API) to find where the selected text is on
screen, then puts a see-through, click-through yellow marker over the current word. The
other app is never changed: nothing is typed, clicked or re-selected in it.

Works in apps that expose their text to UI Automation (Word, Notepad, WordPad, Edge,
Chrome, most text boxes). Where an app doesn't, reading works as usual, just without the
in-app marker.
"""
import logging
import queue
import threading
import time

log = logging.getLogger("readaloud")

TEXT_PATTERN = 10014  # UIA_TextPatternId
START, END = 0, 1  # TextPatternRangeEndpoint
MAX_GAP = 250  # characters a word may be from the previous one before we call it lost
MARK_COLOR, MARK_ALPHA = "#ffd60a", 0.38  # soft highlighter yellow, rounded (glass style)


class SourceHighlighter:
    def __init__(self, root, reader) -> None:
        self.root = root
        self.reader = reader
        self._req: queue.Queue = queue.Queue()
        self.doc = None  # the Doc being read from the source app
        self.rects: list = []  # screen rectangles of the current word (written by the worker)
        self._marks: list = []
        self._drawn: list = []
        self.src_root = 0  # top-level window of the app being read from
        threading.Thread(target=self._worker, daemon=True, name="highlight").start()
        root.after(30, self._paint)

    # ------------------------------------------------ called from the hotkey thread
    def capture(self, timeout: float = 2.0) -> bool:
        """Remember the focused app's selected text range. True if the app supports it."""
        reply: queue.Queue = queue.Queue()
        self._req.put(("capture", reply))
        try:
            return reply.get(timeout=timeout)
        except queue.Empty:
            return False

    def attach(self, doc) -> None:
        self._req.put(("attach", doc))

    # ------------------------------------------------ worker thread (owns all COM objects)
    def _worker(self) -> None:
        try:
            import sys

            if "comtypes" not in sys.modules:
                sys.coinit_flags = 0  # COINIT_MULTITHREADED for this (importing) thread
            import comtypes
            import comtypes.client

            try:
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            except OSError:
                pass  # this thread was already initialized by importing comtypes: fine
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as U

            self.U = U
            self.uia = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
        except Exception:
            log.exception("UI Automation unavailable; in-app highlighting is off")
            while True:  # keep answering so capture() never waits for nothing
                kind, arg = self._req.get()
                if kind == "capture":
                    arg.put(False)

        sel = pending = None
        pending_root = 0
        last = None  # range of the last word found
        last_key = last_s0 = None
        while True:
            try:
                while True:
                    kind, arg = self._req.get_nowait()
                    if kind == "capture":
                        try:
                            import ctypes

                            pending_root = ctypes.windll.user32.GetForegroundWindow()
                            pending = self._selection_range()
                        except Exception:
                            log.exception("could not read the selection via UI Automation")
                            pending = None
                        arg.put(pending is not None)
                    elif kind == "attach":
                        sel, self.doc, pending = pending, arg, None
                        self.src_root = pending_root
                        last = last_key = last_s0 = None
                        self.rects = []
            except queue.Empty:
                pass

            r = self.reader
            if sel is None or self.doc is None or r.doc is not self.doc:
                if self.doc is not None and r.doc is not self.doc:
                    sel, self.doc = None, None  # something else is being read now
                self.rects = []
                time.sleep(0.05)
                continue
            if r.state() == "idle":
                self.rects = []
                time.sleep(0.05)
                continue

            word = self._current_word()
            if word and word != last_key:
                last_key = word
                s0, s1 = word
                if last_s0 is not None and s0 < last_s0:
                    last = None  # jumped back: search from the start again
                last_s0 = s0
                try:
                    found = self._find(sel, last, self.doc.spoken[s0:s1].strip())
                    if found is not None:
                        last = found
                        self.rects = self._rects(found)
                except Exception:
                    log.debug("highlight lookup failed", exc_info=True)
            time.sleep(0.03)

    def _current_word(self):
        import bisect

        import pygame

        r = self.reader
        p = r.playing
        if not p or p.sid != r.session or not p.words:
            return None
        i = bisect.bisect_right([w[0] for w in p.words], pygame.mixer.music.get_pos()) - 1
        return (p.words[i][2], p.words[i][3]) if i >= 0 else None

    def _selected_in(self, el):
        """The non-empty selected text range of el's text pattern, or None."""
        try:
            pat = el.GetCurrentPattern(TEXT_PATTERN)
        except Exception:
            return None
        if not pat:
            return None
        sels = pat.QueryInterface(self.U.IUIAutomationTextPattern).GetSelection()
        if sels and sels.Length > 0:
            rng = sels.GetElement(0)
            if rng.GetText(2000).strip():
                return rng
        return None

    def _selection_range(self):
        import ctypes

        uia = self.uia
        # 1) the focused control, or a parent of it (e.g. a browser's document)
        el = uia.GetFocusedElement()
        walker = uia.ControlViewWalker
        for _ in range(8):
            if not el:
                break
            rng = self._selected_in(el)
            if rng is not None:
                return rng
            try:
                el = walker.GetParentElement(el)
            except Exception:
                break
        # 2) any text control in the foreground window that has a selection
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if hwnd:
            win = uia.ElementFromHandle(hwnd)
            has_text = uia.CreatePropertyCondition(30040, True)  # IsTextPatternAvailable
            is_doc = uia.CreatePropertyCondition(30003, 50030)  # ControlType == Document
            # documents first (web pages, chat apps, editors), then a few other text controls
            for cond, limit in ((uia.CreateAndCondition(has_text, is_doc), 20), (has_text, 40)):
                found = win.FindAll(4, cond)  # TreeScope_Descendants
                for i in range(min(found.Length, limit) if found else 0):
                    rng = self._selected_in(found.GetElement(i))
                    if rng is not None:
                        return rng
        return None

    def _find(self, sel, last, word: str):
        if not word:
            return None
        search = sel.Clone()
        if last is not None:
            search.MoveEndpointByRange(START, last, END)
        found = search.FindText(word, False, True)  # forward, ignore case
        if not found:
            return None
        gap = search.Clone()
        gap.MoveEndpointByRange(END, found, START)
        if len(gap.GetText(MAX_GAP + 50)) > MAX_GAP:  # too far ahead: probably the wrong word
            return None
        return found

    @staticmethod
    def _rects(rng) -> list:
        vals = list(rng.GetBoundingRectangles() or [])
        out = []
        for i in range(0, len(vals) - 3, 4):
            x, y, w, h = (int(round(v)) for v in vals[i:i + 4])
            if w > 0 and h > 0:
                out.append((x, y, w, h))
        return out

    # ------------------------------------------------ Tk main thread: draw the markers
    def _make_mark(self):
        import ctypes
        import tkinter as tk

        m = tk.Toplevel(self.root)
        m.withdraw()
        m.overrideredirect(True)
        m.attributes("-topmost", True)
        m.attributes("-alpha", MARK_ALPHA)
        m.configure(bg=MARK_COLOR)
        m.update_idletasks()
        try:  # click-through, never takes focus, not in the taskbar
            u = ctypes.windll.user32
            hwnd = u.GetParent(m.winfo_id()) or m.winfo_id()
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x08000000 | 0x80)
        except (AttributeError, OSError):
            pass
        try:
            import glass

            glass.round_corners(m, small=True)
        except Exception:
            pass
        return m

    def _uncovered(self, rect) -> bool:
        """True if the app being read is what's actually visible at this word (not covered)."""
        import ctypes
        import ctypes.wintypes as wt

        if not self.src_root:
            return True
        x, y, w, h = rect
        u = ctypes.windll.user32
        # markers are click-through, so WindowFromPoint looks straight past them
        hit = u.WindowFromPoint(wt.POINT(x + w // 2, y + h // 2))
        return bool(hit) and u.GetAncestor(hit, 2) == self.src_root  # GA_ROOT

    def _paint(self) -> None:
        try:
            rects = [r for r in self.rects if self._uncovered(r)]
            if rects != self._drawn:
                self._drawn = rects
                while len(self._marks) < len(rects):
                    self._marks.append(self._make_mark())
                for i, m in enumerate(self._marks):
                    if i < len(rects):
                        x, y, w, h = rects[i]
                        m.geometry(f"{w + 4}x{h + 2}+{x - 2}+{y - 1}")
                        m.deiconify()
                        m.attributes("-topmost", True)
                    else:
                        m.withdraw()
        except Exception:
            log.exception("highlight paint failed")
        self.root.after(30, self._paint)
