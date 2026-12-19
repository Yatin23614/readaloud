"""ReadAloud Settings: control playback and edit voice, sound and hotkeys.

Run with:  pythonw readaloud_gui.py   (or press Ctrl+Alt+O while ReadAloud is running)
"""
import asyncio
import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import edge_tts
import keyboard

import readaloud as ra

VOICE_CACHE = ra.DATA_DIR / "voices_cache.json"
STARTUP_LNK = Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\Startup\ReadAloud.lnk"
GUI_LOCK_PORT = ra.LOCK_PORT + 1
DEFAULT_PREVIEW = "Hello! This is how I sound when reading your text."

ACTION_LABELS = {
    "read_selection": "Read selected text",
    "read_clipboard": "Read clipboard",
    "pause_resume": "Pause / resume",
    "stop": "Stop",
    "next_voice": "Next favorite voice",
    "faster": "Faster",
    "slower": "Slower",
    "open_settings": "Open this window",
    "quit": "Quit ReadAloud",
}


import glass  # noqa: E402

# colours for the plain-Tk widgets (text box, lists, tooltips) in each theme
DARK = {"field": "#1f1f23", "fg": "#f5f5f7", "border": "#3a3a40", "accent": "#57c8ff",
        "hint": "#a1a1aa", "ok": "#4ade80", "bad": "#f87171", "select": "#264f78", "pin_off": "#8a8a90"}
LIGHT = {"field": "#ffffff", "fg": "#1c1c1e", "border": "#c8c8cc", "accent": "#0067c0",
         "hint": "#666666", "ok": "#1a7f37", "bad": "#b42318", "select": "#cce4f7", "pin_off": "#8a8a8a"}

PLACEHOLDER = "Type or paste text here, then press Read (Ctrl+Enter)."
STICKY_MESSAGES = {"Unsaved changes"}


class Tooltip:
    """Small hover hint. `text` may be a callable so it can show live values (e.g. hotkeys)."""

    def __init__(self, widget, text) -> None:
        self.widget, self.text, self.tip, self.job = widget, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _=None) -> None:
        self.job = self.widget.after(450, self._show)

    def _show(self) -> None:
        self.job = None
        text = self.text() if callable(self.text) else self.text
        if not text:
            return
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.attributes("-topmost", True)
        tw.geometry(f"+{x}+{y}")
        tk.Label(tw, text=text, bg="#1f2430", fg="#e6edf3", font=("Segoe UI", 9),
                 padx=8, pady=4, justify="left").pack()

    def _hide(self, _=None) -> None:
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


def pretty_combo(combo: str) -> str:
    return "+".join(p.strip().capitalize() for p in combo.split("+")) if combo else ""


def has_modifier(combo: str) -> bool:
    parts = [p.strip() for p in combo.split("+")]
    if len(parts) == 1 and re.fullmatch(r"f\d{1,2}", parts[0]):
        return True
    return any(m in p for p in parts for m in ("ctrl", "alt", "windows"))


def parse_hz(value: str) -> int:
    m = re.fullmatch(r"\s*([+-]?\d+)\s*Hz\s*", value or "")
    return int(m.group(1)) if m else 0


class SettingsApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._ui_q: queue.Queue = queue.Queue()
        self.cfg = ra.load_config()
        self.cfg_mtime = self._mtime()
        self.voices: list[dict] = []
        self.filtered: list[str] = []
        self.running = False
        self.dirty = False
        self._loading = False
        self.recording: str | None = None
        self.hotkey_vars: dict[str, tk.StringVar] = {}
        self.record_buttons: dict[str, ttk.Button] = {}

        root.title(f"ReadAloud Settings  ·  v{ra.__version__}")
        geo = self.cfg.get("settings_geometry") or ""
        root.geometry(geo if re.fullmatch(r"\d+x\d+[+-]-?\d+[+-]-?\d+", geo) else "780x660")
        root.minsize(680, 580)
        style = ttk.Style()
        self.dark = glass.system_dark()
        self.pal = DARK if self.dark else LIGHT
        try:  # Windows 11 "Sun Valley" theme, following the system light/dark setting
            import sv_ttk

            sv_ttk.set_theme("dark" if self.dark else "light")
        except Exception:
            try:
                style.theme_use("vista")
            except tk.TclError:
                pass
            self.pal = LIGHT
            self.dark = False
        glass.mica(root, self.dark)  # Mica title bar on Windows 11
        style.configure(".", font=("Segoe UI", 10))
        style.configure("TLabelframe.Label", font=("Segoe UI Semibold", 10))
        style.configure("TNotebook.Tab", padding=(16, 6))
        style.configure("Hint.TLabel", foreground=self.pal["hint"])
        self.on_top = bool(self.cfg.get("settings_on_top", False))
        self._msg_job = None

        self.status_var = tk.StringVar(value="Checking…")
        self.msg_var = tk.StringVar()
        self.voice_var = tk.StringVar()
        self.rate_var = tk.IntVar()
        self.pitch_var = tk.IntVar()
        self.volume_var = tk.IntVar()
        self.step_var = tk.IntVar()
        self.restore_var = tk.BooleanVar()
        self.announce_var = tk.BooleanVar()
        self.startup_var = tk.BooleanVar(value=STARTUP_LNK.exists())
        self.preview_var = tk.StringVar(value=DEFAULT_PREVIEW)
        self.markdown_var = tk.BooleanVar()
        self.code_var = tk.StringVar()
        self.overlay_var = tk.BooleanVar()
        self.style_var = tk.StringVar()
        self.inapp_var = tk.BooleanVar()
        self._rate_job = None
        self.highlight_var = tk.StringVar()
        self.font_var = tk.IntVar()

        nb = ttk.Notebook(root)
        self._build_control(nb)
        self._build_voice(nb)
        self._build_hotkeys(nb)
        self._build_options(nb)

        bar = ttk.Frame(root, padding=(10, 8))
        bar.pack(side="bottom", fill="x")  # packed before the tabs so it's never squeezed off-screen
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        bg = style.lookup("TFrame", "background") or root.cget("bg")
        self.pin = tk.Canvas(bar, width=22, height=22, bg=bg, highlightthickness=0, cursor="hand2")
        self.pin.pack(side="left")
        self.pin_label = ttk.Label(bar, cursor="hand2")
        self.pin_label.pack(side="left", padx=(2, 12))
        for w in (self.pin, self.pin_label):
            w.bind("<Button-1>", lambda e: self.toggle_on_top())
            Tooltip(w, "Keep this window above other windows")
        ttk.Label(bar, textvariable=self.msg_var, style="Hint.TLabel").pack(side="left")
        self.save_btn = ttk.Button(bar, text="Save & apply", command=self.save, default="active",
                                   style="Accent.TButton" if self._has_style("Accent.TButton") else "TButton")
        self.save_btn.pack(side="right")
        Tooltip(self.save_btn, "Ctrl+S")
        self.revert_btn = ttk.Button(bar, text="Revert", command=self.revert)
        self.revert_btn.pack(side="right", padx=6)
        self._apply_on_top()
        self.msg_var.trace_add("write", self._msg_changed)

        root.bind_all("<Control-s>", lambda e: self.save())
        root.bind_all("<Control-Return>", lambda e: (self.read_text(), "break")[1])
        root.bind("<Escape>", lambda e: self.command("stop", quiet=True))

        for var in (self.voice_var, self.rate_var, self.pitch_var, self.volume_var, self.step_var,
                    self.restore_var, self.announce_var, self.startup_var, self.markdown_var,
                    self.code_var, self.overlay_var, self.style_var, self.inapp_var,
                    self.highlight_var, self.font_var,
                    *self.hotkey_vars.values()):
            var.trace_add("write", self._changed)
        self.rate_var.trace_add("write", self._rate_live)

        self._fill_from_config()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._drain_ui()
        threading.Thread(target=self._load_voices, daemon=True).start()
        self._poll()

    # ------------------------------------------------------------ thread -> UI hand-off
    def _ui(self, fn) -> None:
        """Queue fn to run on the Tk main thread (Tk must not be touched from workers)."""
        self._ui_q.put(fn)

    def _drain_ui(self) -> None:
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass
        self.root.after(50, self._drain_ui)

    # ------------------------------------------------------------ layout
    def _build_control(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Control")

        svc = ttk.LabelFrame(f, text="Background service", padding=10)
        svc.pack(fill="x")
        self.status_label = ttk.Label(svc, textvariable=self.status_var, font=("Segoe UI", 10, "bold"))
        self.status_label.pack(side="left")
        ttk.Button(svc, text="Stop service", command=self.stop_service).pack(side="right")
        ttk.Button(svc, text="Restart", command=self.restart_service).pack(side="right", padx=6)
        ttk.Button(svc, text="Start", command=self.start_service).pack(side="right")

        box = ttk.LabelFrame(f, text="Read text (uses the voice and sound settings shown, even before saving)", padding=10)
        box.pack(fill="both", expand=True, pady=(10, 0))
        wrap = ttk.Frame(box)
        wrap.pack(fill="both", expand=True)
        self.text = tk.Text(wrap, height=10, wrap="word", font=("Segoe UI", 11), undo=True,
                            relief="flat", padx=10, pady=8, highlightthickness=1,
                            highlightbackground=self.pal["border"], highlightcolor=self.pal["accent"],
                            bg=self.pal["field"], fg=self.pal["fg"], insertbackground=self.pal["fg"],
                            selectbackground=self.pal["select"], selectforeground=self.pal["fg"])
        sb = ttk.Scrollbar(wrap, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.text.tag_configure("placeholder", foreground="#8a8a8a")
        self._show_placeholder()
        self.text.bind("<FocusIn>", self._clear_placeholder)
        self.text.bind("<FocusOut>", lambda e: self._show_placeholder())
        # widget-level so the Text class binding doesn't also insert a newline
        self.text.bind("<Control-Return>", lambda e: (self.read_text(), "break")[1])

        row = ttk.Frame(box)
        row.pack(fill="x", pady=(8, 0))
        hk = lambda name: (lambda: pretty_combo(self.hotkey_vars[name].get()) and
                           f"Hotkey anywhere: {pretty_combo(self.hotkey_vars[name].get())}")
        for text, cmd, tip in (
            ("▶  Read", self.read_text, lambda: "Ctrl+Enter"),
            ("Read clipboard", self.read_clipboard, hk("read_clipboard")),
            ("⏯  Pause / resume", lambda: self.command("pause_resume"), hk("pause_resume")),
            ("■  Stop", lambda: self.command("stop"), lambda: "Esc (in this window)" + (
                f"\nHotkey anywhere: {pretty_combo(self.hotkey_vars['stop'].get())}"
                if self.hotkey_vars["stop"].get() else "")),
        ):
            b = ttk.Button(row, text=text, command=cmd)
            b.pack(side="left", padx=(0, 6))
            Tooltip(b, tip)
        clear = ttk.Button(row, text="Clear", command=self._clear_text)
        clear.pack(side="right")

        sel = ttk.LabelFrame(f, text="Read selected text in any app", padding=10)
        sel.pack(fill="x", pady=(10, 0))
        ttk.Label(sel, style="Hint.TLabel", wraplength=470, justify="left",
                  text="Pin the reading bar on screen, then select text anywhere and press its ▶ "
                       "button (or your Read selected text hotkey).").pack(side="left")
        bar_btn = ttk.Button(sel, text="Show reading bar", command=self.show_bar)
        bar_btn.pack(side="right")
        Tooltip(bar_btn, lambda: "Hotkey: " + pretty_combo(self.hotkey_vars["read_selection"].get())
                if self.hotkey_vars["read_selection"].get() else "")

    def _build_voice(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Voice")
        f.columnconfigure(0, weight=3)
        f.columnconfigure(1, weight=2)
        f.rowconfigure(1, weight=1)

        top = ttk.Frame(f)
        top.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(top, text="Current voice:").pack(side="left")
        ttk.Label(top, textvariable=self.voice_var, font=("Segoe UI", 10, "bold")).pack(side="left", padx=6)

        # all voices
        lf = ttk.LabelFrame(f, text="All voices", padding=8)
        lf.grid(row=1, column=0, sticky="nsew", pady=8, padx=(0, 6))
        flt = ttk.Frame(lf)
        flt.pack(fill="x")
        ttk.Label(flt, text="Language").pack(side="left")
        self.locale_var = tk.StringVar(value=self.cfg["voice"][:5])
        self.locale_box = ttk.Combobox(flt, textvariable=self.locale_var, width=9, state="readonly")
        self.locale_box.pack(side="left", padx=4)
        self.locale_box.bind("<<ComboboxSelected>>", lambda e: self._filter_voices())
        ttk.Label(flt, text="Search").pack(side="left", padx=(6, 2))
        self.search_var = tk.StringVar()
        search = ttk.Entry(flt, textvariable=self.search_var, width=12)
        search.pack(side="left", fill="x", expand=True)
        search.bind("<Return>", lambda e: self._use_first_match())
        Tooltip(search, "Type part of a name, e.g. \"Neerja\". Enter uses the first match.")
        self.search_var.trace_add("write", lambda *a: self._filter_voices())

        lw = ttk.Frame(lf)
        lw.pack(fill="both", expand=True, pady=6)
        self.voice_list = tk.Listbox(lw, height=12, exportselection=False, font=("Segoe UI", 10),
                                     **self._list_style())
        vsb = ttk.Scrollbar(lw, command=self.voice_list.yview)
        self.voice_list.configure(yscrollcommand=vsb.set)
        self.voice_list.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.voice_list.insert("end", "Loading voices…")
        self.voice_list.bind("<Double-Button-1>", lambda e: self.use_voice(self._selected(self.voice_list, self.filtered)))

        b = ttk.Frame(lf)
        b.pack(fill="x")
        ttk.Button(b, text="Use", command=lambda: self.use_voice(self._selected(self.voice_list, self.filtered))).pack(side="left")
        ttk.Button(b, text="Preview", command=lambda: self.preview(self._selected(self.voice_list, self.filtered))).pack(side="left", padx=4)
        ttk.Button(b, text="★ Add to favorites", command=self.add_favorite).pack(side="left")

        # favorites
        ff = ttk.LabelFrame(f, text="Favorites (Ctrl+Alt+V cycles these)", padding=8)
        ff.grid(row=1, column=1, sticky="nsew", pady=8)
        self.fav_list = tk.Listbox(ff, height=12, exportselection=False, font=("Segoe UI", 10),
                                   **self._list_style())
        self.fav_list.pack(fill="both", expand=True)
        self.fav_list.bind("<Double-Button-1>", lambda e: self.use_voice(self._fav_selected()))
        fb = ttk.Frame(ff)
        fb.pack(fill="x", pady=(6, 0))
        for text, cmd in (("Use", lambda: self.use_voice(self._fav_selected())),
                          ("Preview", lambda: self.preview(self._fav_selected())),
                          ("↑", lambda: self.move_favorite(-1)),
                          ("↓", lambda: self.move_favorite(1)),
                          ("Remove", self.remove_favorite)):
            ttk.Button(fb, text=text, command=cmd, width=8 if len(text) > 1 else 3).pack(side="left", padx=(0, 3))

        # sound
        sf = ttk.LabelFrame(f, text="Sound", padding=8)
        sf.grid(row=2, column=0, columnspan=2, sticky="ew")
        self._slider(sf, 0, "Speed", self.rate_var, -50, 100, "", 0, fmt=ra.speed_text)
        presets = ttk.Frame(sf)
        presets.grid(row=1, column=1, columnspan=3, sticky="w", padx=6, pady=(0, 4))
        self.speed_buttons = {}
        for s in ra.SPEEDS:
            pct = round((s - 1) * 100)
            b = ttk.Button(presets, text=ra.speed_text(pct), width=6,
                           command=lambda p=pct: self.rate_var.set(p))
            b.pack(side="left", padx=(0, 3))
            self.speed_buttons[pct] = b
        ttk.Label(presets, text="live", style="Hint.TLabel").pack(side="left", padx=6)
        for b in self.speed_buttons.values():
            Tooltip(b, "Changes the speed right away, even in the middle of reading")
        self._slider(sf, 2, "Pitch", self.pitch_var, -50, 50, " Hz", 0)
        self._slider(sf, 3, "Volume", self.volume_var, 0, 100, "%", 100)
        ttk.Label(sf, text="Preview text").grid(row=4, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(sf, textvariable=self.preview_var).grid(row=4, column=1, sticky="ew", padx=6, pady=(6, 0))
        ttk.Button(sf, text="Preview", command=lambda: self.preview(self.voice_var.get())).grid(row=4, column=2, columnspan=2, pady=(6, 0))

    def _slider(self, parent, row, label, var, lo, hi, unit, default, fmt=None) -> None:
        parent.columnconfigure(1, weight=1)
        ttk.Label(parent, text=label, width=8).grid(row=row, column=0, sticky="w")
        scale = ttk.Scale(parent, from_=lo, to=hi, orient="horizontal",
                          command=lambda v: var.set(int(round(float(v)))))
        scale.grid(row=row, column=1, sticky="ew", padx=6, pady=2)
        value = ttk.Label(parent, width=8, anchor="e")
        value.grid(row=row, column=2)

        def sync(*_):
            v = var.get()
            value.config(text=fmt(v) if fmt else (f"{v:+d}" if lo < 0 else f"{v}") + unit)
            if abs(scale.get() - v) >= 1:
                scale.set(v)

        var.trace_add("write", sync)
        sync()
        ttk.Button(parent, text="Reset", width=6, command=lambda: var.set(default)).grid(row=row, column=3, padx=(6, 0))

    def _build_hotkeys(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Hotkeys")
        ttk.Label(
            f,
            text="Click Record, then press the new key combination and let go. Esc cancels. "
                 "Hotkeys are paused while recording and take effect when you press Save & apply.",
            wraplength=640, justify="left",
        ).grid(row=0, column=0, columnspan=5, sticky="w", pady=(0, 12))
        for i, (name, label) in enumerate(ACTION_LABELS.items(), start=1):
            var = tk.StringVar()
            self.hotkey_vars[name] = var
            ttk.Label(f, text=label).grid(row=i, column=0, sticky="w", pady=4)
            ttk.Entry(f, textvariable=var, width=28, state="readonly").grid(row=i, column=1, padx=8)
            btn = ttk.Button(f, text="Record", width=12, command=lambda n=name: self.record(n))
            btn.grid(row=i, column=2)
            self.record_buttons[name] = btn
            ttk.Button(f, text="Clear", width=7, command=lambda v=var: v.set("")).grid(row=i, column=3, padx=4)
            ttk.Button(f, text="Default", width=8,
                       command=lambda n=name, v=var: v.set(ra.DEFAULT_CONFIG["hotkeys"].get(n, ""))).grid(row=i, column=4)

    def _build_options(self, nb: ttk.Notebook) -> None:
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Options")
        ttk.Checkbutton(f, text="Start ReadAloud when I sign in to Windows", variable=self.startup_var).pack(anchor="w", pady=3)
        ttk.Checkbutton(f, text="Restore my clipboard after reading a selection (text only)", variable=self.restore_var).pack(anchor="w", pady=3)
        ttk.Checkbutton(f, text="Announce voice and speed changes out loud", variable=self.announce_var).pack(anchor="w", pady=3)
        row = ttk.Frame(f)
        row.pack(anchor="w", pady=8)
        ttk.Label(row, text="Faster / Slower hotkey step (%)").pack(side="left")
        ttk.Spinbox(row, from_=1, to=50, width=5, textvariable=self.step_var).pack(side="left", padx=6)

        rd = ttk.LabelFrame(f, text="Reading", padding=10)
        rd.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(rd, text="Clean up Markdown (don't speak #, **, backticks; say \"link to …\" for URLs)",
                        variable=self.markdown_var).grid(row=0, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Label(rd, text="Code blocks").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Combobox(rd, textvariable=self.code_var, state="readonly", width=34,
                     values=["announce", "skip", "read"]).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Label(rd, style="Hint.TLabel",
                  text="announce = say “Code block in Python, 12 lines”;  skip = silent;  read = read the code"
                  ).grid(row=2, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(rd, text="Highlight each word inside the app I'm reading from (Word, Notepad, "
                                 "Edge, Chrome and most apps)",
                        variable=self.inapp_var).grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Checkbutton(rd, text="Show the reading window while reading",
                        variable=self.overlay_var).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Label(rd, text="Window style").grid(row=4, column=0, sticky="w", pady=2)
        ttk.Combobox(rd, textvariable=self.style_var, state="readonly", width=34,
                     values=["compact", "full"]).grid(row=4, column=1, sticky="w", padx=6)
        ttk.Label(rd, style="Hint.TLabel",
                  text="compact = small control bar (pause, stop, speed, pin) at the bottom, no text;  "
                       "full = shows the text with highlighting").grid(row=5, column=0, columnspan=2, sticky="w")
        ttk.Label(rd, text="Highlight (full)").grid(row=6, column=0, sticky="w", pady=2)
        ttk.Combobox(rd, textvariable=self.highlight_var, state="readonly", width=34,
                     values=["both", "word", "sentence", "none"]).grid(row=6, column=1, sticky="w", padx=6)
        ttk.Label(rd, text="Window font size").grid(row=7, column=0, sticky="w", pady=2)
        ttk.Spinbox(rd, from_=9, to=28, width=5, textvariable=self.font_var).grid(row=7, column=1, sticky="w", padx=6)

        ttk.Separator(f).pack(fill="x", pady=10)
        b = ttk.Frame(f)
        b.pack(anchor="w")
        ttk.Button(b, text="Open settings folder", command=lambda: os.startfile(ra.DATA_DIR)).pack(side="left")
        ttk.Button(b, text="Open log", command=self.open_log).pack(side="left", padx=6)
        ttk.Button(b, text="Refresh voice list", command=lambda: threading.Thread(
            target=self._load_voices, kwargs={"refresh": True}, daemon=True).start()).pack(side="left")
        ttk.Label(
            f, style="Hint.TLabel", wraplength=640, justify="left",
            text="Privacy: the text you read is sent to Microsoft's online speech service to make the audio.",
        ).pack(anchor="w", pady=(16, 0))

    # ------------------------------------------------------------ config <-> widgets
    def _mtime(self) -> float:
        try:
            return ra.CONFIG_PATH.stat().st_mtime
        except OSError:
            return 0.0

    def _changed(self, *_) -> None:
        if not self._loading:
            self.dirty = True
            self.msg_var.set("Unsaved changes")
            self._update_buttons()

    def _rate_live(self, *_) -> None:
        """Speed changed here: mark the matching preset, and apply it to what's being read now."""
        try:
            pct = int(self.rate_var.get())
        except (tk.TclError, ValueError):
            return
        for p, b in getattr(self, "speed_buttons", {}).items():
            b.state(["pressed"] if p == pct else ["!pressed"])
        if self._loading:  # filled from config.json, not changed by the user
            return
        if self._rate_job:
            self.root.after_cancel(self._rate_job)
        # wait until the slider stops moving, so we don't restart the audio for every step
        self._rate_job = self.root.after(350, lambda: self.command("set_rate", quiet=True, rate=f"{pct:+d}%"))

    @staticmethod
    def _has_style(name: str) -> bool:
        try:
            return bool(ttk.Style().layout(name))
        except tk.TclError:
            return False

    def _list_style(self) -> dict:
        p = self.pal
        return {"bg": p["field"], "fg": p["fg"], "selectbackground": p["select"],
                "selectforeground": p["fg"], "highlightthickness": 1, "relief": "flat", "bd": 0,
                "highlightbackground": p["border"], "highlightcolor": p["accent"],
                "activestyle": "none"}

    def _update_buttons(self) -> None:
        state = ["!disabled"] if self.dirty else ["disabled"]
        for b in (getattr(self, "save_btn", None), getattr(self, "revert_btn", None)):
            if b is not None:
                b.state(state)

    def _msg_changed(self, *_) -> None:
        """Messages fade after a few seconds; 'Unsaved changes' stays until saved."""
        if self._msg_job:
            self.root.after_cancel(self._msg_job)
            self._msg_job = None
        msg = self.msg_var.get()
        if msg and msg not in STICKY_MESSAGES:
            self._msg_job = self.root.after(
                5000, lambda: self.msg_var.set("Unsaved changes" if self.dirty else ""))

    # ------------------------------------------------------------ stay on top (pin)
    def _apply_on_top(self) -> None:
        self.root.attributes("-topmost", self.on_top)
        ra.draw_pin(self.pin, self.on_top, self.pal["accent"] if self.on_top else self.pal["pin_off"])
        self.pin_label.configure(text="On top" if self.on_top else "Pin on top",
                                 foreground=self.pal["accent"] if self.on_top else self.pal["hint"])

    def toggle_on_top(self) -> None:
        self.on_top = not self.on_top
        self._apply_on_top()
        ra.update_config(settings_on_top=self.on_top)
        self.cfg_mtime = self._mtime()  # our own write: don't reload the form
        self.msg_var.set("Window stays on top" if self.on_top else "Window no longer stays on top")

    # ------------------------------------------------------------ read box placeholder
    def _has_placeholder(self) -> bool:
        return bool(self.text.tag_ranges("placeholder"))

    def _show_placeholder(self) -> None:
        if not self.text.get("1.0", "end-1c").strip():
            self.text.delete("1.0", "end")
            self.text.insert("1.0", PLACEHOLDER, "placeholder")

    def _clear_placeholder(self, _=None) -> None:
        if self._has_placeholder():
            self.text.delete("1.0", "end")

    def _clear_text(self) -> None:
        self.text.delete("1.0", "end")
        self.text.focus_set()

    def _use_first_match(self) -> None:
        if self.filtered:
            self.voice_list.selection_clear(0, "end")
            self.voice_list.selection_set(0)
            self.use_voice(self.filtered[0])

    def _fill_from_config(self) -> None:
        self._loading = True
        c = self.cfg
        self.voice_var.set(c["voice"])
        self.rate_var.set(ra.parse_rate(c["rate"]))
        self.pitch_var.set(parse_hz(c["pitch"]))
        self.volume_var.set(int(round(float(c.get("volume", 1.0)) * 100)))
        self.step_var.set(int(c.get("rate_step_percent", 10)))
        self.restore_var.set(bool(c.get("restore_clipboard", True)))
        self.announce_var.set(bool(c.get("announce_changes", True)))
        self.startup_var.set(STARTUP_LNK.exists())
        self.markdown_var.set(bool(c.get("clean_markdown", True)))
        self.code_var.set(c.get("code_blocks", "announce"))
        self.overlay_var.set(bool(c.get("show_overlay", True)))
        self.style_var.set(c.get("overlay_style", "compact"))
        self.inapp_var.set(bool(c.get("highlight_in_app", True)))
        self.highlight_var.set(c.get("highlight", "both"))
        self.font_var.set(int(c.get("overlay_font_size", 13)))
        self.fav_list.delete(0, "end")
        for v in c.get("favorite_voices", []):
            self.fav_list.insert("end", v)
        for name, var in self.hotkey_vars.items():
            var.set(c["hotkeys"].get(name, ""))
        self._loading = False
        self.dirty = False
        self._update_buttons()

    def _collect(self) -> dict:
        return {
            "voice": self.voice_var.get(),
            "favorite_voices": list(self.fav_list.get(0, "end")),
            "rate": f"{self.rate_var.get():+d}%",
            "pitch": f"{self.pitch_var.get():+d}Hz",
            "volume": round(self.volume_var.get() / 100, 2),
            "rate_step_percent": max(1, min(50, int(self.step_var.get() or 10))),
            "restore_clipboard": self.restore_var.get(),
            "announce_changes": self.announce_var.get(),
            "clean_markdown": self.markdown_var.get(),
            "code_blocks": self.code_var.get() or "announce",
            "show_overlay": self.overlay_var.get(),
            "overlay_style": self.style_var.get() or "compact",
            "highlight_in_app": self.inapp_var.get(),
            "highlight": self.highlight_var.get() or "both",
            "overlay_font_size": max(9, min(28, int(self.font_var.get() or 13))),
            "hotkeys": {n: v.get() for n, v in self.hotkey_vars.items()},
        }

    def _overrides(self, voice: str | None = None) -> dict:
        return {
            "voice": voice or self.voice_var.get(),
            "rate": f"{self.rate_var.get():+d}%",
            "pitch": f"{self.pitch_var.get():+d}Hz",
            "volume": self.volume_var.get() / 100,
        }

    def save(self) -> None:
        combos = [v.get() for v in self.hotkey_vars.values() if v.get()]
        dupes = sorted({c for c in combos if combos.count(c) > 1})
        if dupes:
            messagebox.showerror("Duplicate hotkeys", "These are used more than once:\n" + "\n".join(dupes))
            return
        cfg = ra.load_config()
        cfg.update(self._collect())
        ra.save_config(cfg)
        self.cfg = cfg
        self.cfg_mtime = self._mtime()
        self._set_startup(self.startup_var.get())
        self.dirty = False
        self._update_buttons()
        if self.running:
            self.command("rebind", quiet=True)
            self.msg_var.set("Saved and applied")
        else:
            self.msg_var.set("Saved. Start the service to use the hotkeys.")

    def revert(self) -> None:
        self.cfg = ra.load_config()
        self.cfg_mtime = self._mtime()
        self._fill_from_config()
        self.msg_var.set("Reverted to saved settings")

    def _set_startup(self, enabled: bool) -> None:
        if enabled and not STARTUP_LNK.exists():
            ra.make_shortcut(STARTUP_LNK, settings=False, description="Start ReadAloud at sign-in")
        elif not enabled and STARTUP_LNK.exists():
            STARTUP_LNK.unlink()

    # ------------------------------------------------------------ voices
    def _load_voices(self, refresh: bool = False) -> None:
        try:
            if VOICE_CACHE.exists() and not refresh:
                voices = json.loads(VOICE_CACHE.read_text(encoding="utf-8"))
            else:
                raw = asyncio.run(edge_tts.list_voices())
                voices = sorted(
                    ({"name": v["ShortName"], "gender": v["Gender"], "locale": v["Locale"]} for v in raw),
                    key=lambda v: v["name"],
                )
                VOICE_CACHE.write_text(json.dumps(voices), encoding="utf-8")
        except Exception as exc:  # network down etc.
            err = str(exc)
            self._ui(lambda: self.msg_var.set(f"Could not load voices: {err}"))
            return
        self._ui(lambda: self._voices_loaded(voices))

    def _voices_loaded(self, voices: list[dict]) -> None:
        self.voices = voices
        locales = sorted({v["locale"] for v in voices})
        self.locale_box["values"] = ["All", *locales]
        if self.locale_var.get() not in locales:
            self.locale_var.set("All")
        self._filter_voices()

    def _filter_voices(self) -> None:
        if not self.voices:
            return
        loc = self.locale_var.get()
        q = self.search_var.get().strip().lower()
        items = [v for v in self.voices
                 if (loc == "All" or v["locale"] == loc) and q in v["name"].lower()]
        self.filtered = [v["name"] for v in items]
        self.voice_list.delete(0, "end")
        for v in items:
            self.voice_list.insert("end", f'{v["name"]}   ({v["gender"]})')

    def _selected(self, listbox: tk.Listbox, names: list[str]) -> str | None:
        sel = listbox.curselection()
        if not sel or sel[0] >= len(names):
            self.msg_var.set("Select a voice first")
            return None
        return names[sel[0]]

    def _fav_selected(self) -> str | None:
        return self._selected(self.fav_list, list(self.fav_list.get(0, "end")))

    def use_voice(self, voice: str | None) -> None:
        if voice:
            self.voice_var.set(voice)

    def add_favorite(self) -> None:
        voice = self._selected(self.voice_list, self.filtered)
        if voice and voice not in self.fav_list.get(0, "end"):
            self.fav_list.insert("end", voice)
            self._changed()

    def move_favorite(self, delta: int) -> None:
        sel = self.fav_list.curselection()
        if not sel:
            return
        i, j = sel[0], sel[0] + delta
        if 0 <= j < self.fav_list.size():
            item = self.fav_list.get(i)
            self.fav_list.delete(i)
            self.fav_list.insert(j, item)
            self.fav_list.selection_set(j)
            self._changed()

    def remove_favorite(self) -> None:
        sel = self.fav_list.curselection()
        if sel:
            self.fav_list.delete(sel[0])
            self._changed()

    # ------------------------------------------------------------ service
    def command(self, cmd: str, quiet: bool = False, **extra) -> dict | None:
        try:
            return ra.send_command({"cmd": cmd, **extra}, timeout=2)
        except (OSError, ValueError):
            if not quiet:
                self.msg_var.set("ReadAloud isn't running. Click Start on the Control tab.")
            return None

    def speak(self, text: str, voice: str | None = None, overlay: bool = True) -> None:
        if not text.strip():
            return
        msg = {"cmd": "speak", "text": text, "overrides": self._overrides(voice), "overlay": overlay}
        try:
            ra.send_command(msg, timeout=2)
        except OSError:
            self.msg_var.set("Starting ReadAloud…")
            self.start_service()
            self.root.after(2500, lambda: self._retry(msg))

    def _retry(self, msg: dict) -> None:
        try:
            ra.send_command(msg, timeout=2)
            self.msg_var.set("")
        except OSError:
            self.msg_var.set("Could not reach ReadAloud. See the log on the Options tab.")

    def preview(self, voice: str | None) -> None:
        if voice:
            self.speak(self.preview_var.get() or DEFAULT_PREVIEW, voice, overlay=False)

    def read_text(self) -> None:
        if self._has_placeholder() or not self.text.get("1.0", "end-1c").strip():
            self.msg_var.set("Type or paste some text first")
            self.text.focus_set()
            return
        self.speak(self.text.get("1.0", "end"))

    def show_bar(self) -> None:
        if self.command("show_bar") is not None:
            self.msg_var.set("Reading bar pinned. Select text in any app and press its ▶")

    def read_clipboard(self) -> None:
        try:
            self.speak(self.root.clipboard_get())
        except tk.TclError:
            self.msg_var.set("The clipboard has no text")

    def start_service(self) -> None:
        if self.running:
            return
        subprocess.Popen(
            ra.launch_cmd(), cwd=str(ra.DATA_DIR),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        self.msg_var.set("Started")

    def stop_service(self) -> None:
        if self.command("quit") is not None:
            self.msg_var.set("Stopped")

    def restart_service(self) -> None:
        self.command("quit", quiet=True)
        self.running = False
        self.root.after(1200, self.start_service)

    def _poll(self) -> None:
        def worker():
            try:
                state = ra.send_command({"cmd": "status"}, timeout=0.5).get("state", "idle")
                running = True
            except (OSError, ValueError):
                state, running = None, False
            self._ui(lambda: self._show_status(running, state))

        threading.Thread(target=worker, daemon=True).start()
        m = self._mtime()
        if m != self.cfg_mtime and not self.dirty and not self.recording:
            # the service changed config.json (e.g. Ctrl+Alt+V or speed hotkeys)
            self.cfg = ra.load_config()
            self.cfg_mtime = m
            self._fill_from_config()
        self.root.after(1000, self._poll)

    def _show_status(self, running: bool, state: str | None) -> None:
        self.running = running
        if running:
            self.status_var.set(f"● Running  ·  {state}")
            self.status_label.configure(foreground=self.pal["ok"])
        else:
            self.status_var.set("○ Not running")
            self.status_label.configure(foreground=self.pal["bad"])

    # ------------------------------------------------------------ hotkey recording
    def record(self, name: str) -> None:
        if self.recording:
            return
        self.recording = name
        self.record_buttons[name].configure(text="Press keys…")
        self.msg_var.set("Press the new combination, then let go (Esc cancels)")
        self.command("unbind", quiet=True)

        def worker():
            try:
                combo = keyboard.read_hotkey(suppress=False)
            except Exception:
                combo = None
            self._ui(lambda: self._recorded(name, combo))

        threading.Thread(target=worker, daemon=True).start()

    def _recorded(self, name: str, combo: str | None) -> None:
        self.recording = None
        self.record_buttons[name].configure(text="Record")
        self.command("rebind", quiet=True)
        if not combo or combo == "esc":
            self.msg_var.set("Recording cancelled")
            return
        if not has_modifier(combo) and not messagebox.askyesno(
            "No modifier key",
            f"“{combo}” has no Ctrl, Alt or Windows key, so it will fire while you type "
            "in other apps.\n\nUse it anyway?",
        ):
            self.msg_var.set("Recording cancelled")
            return
        for other, var in self.hotkey_vars.items():
            if other != name and var.get() == combo:
                messagebox.showwarning("Already used", f"{combo} is already used for “{ACTION_LABELS[other]}”.")
                return
        self.hotkey_vars[name].set(combo)

    # ------------------------------------------------------------ misc
    def open_log(self) -> None:
        if ra.LOG_PATH.exists():
            os.startfile(ra.LOG_PATH)
        else:
            self.msg_var.set("No log yet")

    def on_close(self) -> None:
        if self.recording:
            self.command("rebind", quiet=True)
        if self.dirty:
            answer = messagebox.askyesnocancel("Unsaved changes", "Save your changes before closing?")
            if answer is None:
                return
            if answer:
                self.save()
        try:
            if self.root.state() == "normal":
                ra.update_config(settings_geometry=self.root.geometry())  # reopen where it was
        except (OSError, tk.TclError):
            pass
        self.root.destroy()


def main() -> None:
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", GUI_LOCK_PORT))  # one settings window at a time
    except OSError:
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        # Own taskbar identity, so the taskbar shows the ReadAloud logo instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ReadAloud.Settings")
    except (AttributeError, OSError):
        pass
    root = tk.Tk()
    icon = Path(getattr(sys, "_MEIPASS", ra.HERE)) / "assets" / "readaloud.ico"
    if icon.exists():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass
    SettingsApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
