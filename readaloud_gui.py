"""ReadAloud Settings: control playback and edit voice, sound and hotkeys.

Run with:  pythonw readaloud_gui.py   (python3 on Linux; or press Ctrl+Alt+O while
ReadAloud is running)
"""
import asyncio
import json
import os
import queue
import re
import socket
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import edge_tts

import icons
import readaloud as ra
import voice_prompt

if ra.LINUX:
    import linux_support
else:
    import keyboard

VOICE_CACHE = ra.DATA_DIR / "voices_cache.json"
STARTUP_LNK = linux_support.AUTOSTART if ra.LINUX else (
    Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\Startup\ReadAloud.lnk")
GUI_LOCK_PORT = ra.LOCK_PORT + 1
DEFAULT_PREVIEW = "Hello! This is how I sound when reading your text."
# previews in the voice's own language; an English sentence tells you little about a Tamil voice
PREVIEWS = {
    "en-IN": "Namaste! This is how I sound when reading your text.",
    "hi-IN": "नमस्ते! यह आपके टेक्स्ट के लिए मेरी आवाज़ है।",
    "ta-IN": "வணக்கம்! உங்கள் உரையை நான் இப்படித்தான் வாசிப்பேன்.",
    "te-IN": "నమస్కారం! మీ పాఠాన్ని నేను ఇలా చదువుతాను.",
    "bn-IN": "নমস্কার! আমি আপনার লেখা এভাবে পড়ে শোনাব।",
    "mr-IN": "नमस्कार! तुमचा मजकूर मी असा वाचून दाखवेन.",
    "gu-IN": "નમસ્તે! હું તમારું લખાણ આ રીતે વાંચીશ.",
    "kn-IN": "ನಮಸ್ಕಾರ! ನಿಮ್ಮ ಪಠ್ಯವನ್ನು ನಾನು ಹೀಗೆ ಓದುತ್ತೇನೆ.",
    "ml-IN": "നമസ്കാരം! നിങ്ങളുടെ വാചകം ഞാൻ ഇങ്ങനെ വായിക്കും.",
    "ur-IN": "السلام علیکم! آپ کی تحریر کے لیے یہ میری آواز ہے۔",
}
INDIAN, EVERYTHING = "All Indian voices", "All languages"
PROMPT_EXAMPLES = ("calm Indian woman", "deep older Indian man", "cheerful Hindi woman", "slow Tamil storyteller")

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
        "hint": "#a1a1aa", "ok": "#4ade80", "bad": "#f87171", "select": "#264f78", "nav_on": "#33333a", "nav_hover": "#28282d"}
LIGHT = {"field": "#ffffff", "fg": "#1c1c1e", "border": "#c8c8cc", "accent": "#0067c0",
         "hint": "#666666", "ok": "#1a7f37", "bad": "#b42318", "select": "#cce4f7", "nav_on": "#e4e8f0", "nav_hover": "#eeeff3"}

PAGES = [("Read", "speaker"), ("Voice", "voice"), ("Hotkeys", "keyboard"), ("Options", "options")]
TITLES = [("Read", "Read something aloud"), ("Voice", "Choose a voice"), ("Hotkeys", "Hotkeys"),
          ("Options", "Options")]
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
        tk.Label(tw, text=text, bg="#1f2430", fg="#e6edf3", font=glass.ui_font(tw, 9),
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


def voice_label(name: str) -> str:
    """'en-IN-NeerjaExpressiveNeural' -> 'Neerja Expressive'"""
    short = ra.friendly(name)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", short)


def language_label(name: str) -> str:
    """'hi-IN' or 'hi-IN-SwaraNeural' -> 'Hindi'"""
    locale = "-".join(name.split("-")[:2])
    return voice_prompt.LOCALE_NAMES.get(locale, locale)


class SettingsApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._ui_q: queue.Queue = queue.Queue()
        self.cfg = ra.load_config()
        self.cfg_mtime = self._mtime()
        self.voices: list[dict] = []
        self.filtered: list[str] = []
        self.favs: list[str] = []
        self.found: voice_prompt.Match | None = None  # what "Describe a voice" came up with
        self.service_error = ""
        self.running = False
        self.dirty = False
        self._loading = False
        self.recording: str | None = None
        self.hotkey_vars: dict[str, tk.StringVar] = {}
        self.record_buttons: dict[str, ttk.Button] = {}

        root.title(f"ReadAloud Settings  ·  v{ra.__version__}")
        geo = self.cfg.get("settings_geometry") or ""
        root.geometry(geo if re.fullmatch(r"\d+x\d+[+-]-?\d+[+-]-?\d+", geo) else f"940x{min(740, root.winfo_screenheight() - 100)}")
        root.minsize(860, 620)
        style = ttk.Style()
        self.dark = glass.system_dark()
        self.pal = DARK if self.dark else LIGHT
        try:  # Windows 11 "Sun Valley" theme, following the system light/dark setting
            import sv_ttk

            sv_ttk.set_theme("dark" if self.dark else "light")
            # sv_ttk resets fonts and colours on every style change, undoing ours: apply its colours
            # once, then detach it
            root.update()
            root.unbind_class(root.winfo_class(), "<<ThemeChanged>>")
            root.tk.call("configure_colors")
        except Exception:
            try:
                style.theme_use("vista")
            except tk.TclError:
                pass
            self.pal = LIGHT
            self.dark = False
        glass.mica(root, self.dark)  # Mica title bar on Windows 11
        self.ui = lambda size, strong=False: glass.ui_font(root, size, strong)
        style.configure(".", font=self.ui(10))
        for name in ("TButton", "Accent.TButton", "Nav.TButton", "Toggle.TButton"):
            style.configure(name, font=self.ui(10))
        style.configure("TLabelframe.Label", font=self.ui(10, True))
        style.configure("Title.TLabel", font=self.ui(17, True))
        style.configure("Voice.TLabel", font=self.ui(15, True))
        style.configure("Treeview", font=self.ui(10), rowheight=28)
        style.configure("Heading.TLabel", font=self.ui(10, True))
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
        self.markdown_var = tk.BooleanVar()
        self.code_var = tk.StringVar()
        self.overlay_var = tk.BooleanVar()
        self.style_var = tk.StringVar()
        self.inapp_var = tk.BooleanVar()
        self._rate_job = None
        self.highlight_var = tk.StringVar()
        self.font_var = tk.IntVar()

        self.prompt_var = tk.StringVar()
        self.found_var = tk.StringVar(value="Try one of the examples, or write your own.")
        self.now_name = tk.StringVar()
        self.now_detail = tk.StringVar()

        self._build_sidebar()
        main = ttk.Frame(root)
        main.pack(side="left", fill="both", expand=True)
        bar = ttk.Frame(main, padding=(20, 10))
        bar.pack(side="bottom", fill="x")  # packed before the pages so it's never squeezed off-screen
        self.pages: dict[str, ttk.Frame] = {}
        self.holder = ttk.Frame(main)
        self.holder.pack(fill="both", expand=True)
        self._build_hotkeys(self._page("Hotkeys"))  # first: the other pages mention the hotkeys
        self._build_control(self._page("Read"))
        self._build_voice(self._page("Voice"))
        self._build_options(self._page("Options"))
        self.show_page(PAGES[0][0])

        ttk.Label(bar, textvariable=self.msg_var, style="Hint.TLabel").pack(side="left")
        self.save_btn = ttk.Button(bar, text="Save & apply", command=self.save, default="active",
                                   style="Accent.TButton" if self._has_style("Accent.TButton") else "TButton")
        self.save_btn.pack(side="right")
        Tooltip(self.save_btn, "Ctrl+S")
        self.revert_btn = ttk.Button(bar, text="Revert", command=self.revert)
        self.revert_btn.pack(side="right", padx=6)
        self._apply_on_top()
        self.msg_var.trace_add("write", self._msg_changed)

        for i, (name, _) in enumerate(PAGES, start=1):
            root.bind_all(f"<Alt-Key-{i}>", lambda e, n=name: self.show_page(n))
        root.bind_all("<Control-s>", lambda e: self.save())
        root.bind_all("<Control-Return>", lambda e: (self.read_text(), "break")[1])
        root.bind("<Escape>", self._escape)

        for var in (self.voice_var, self.rate_var, self.pitch_var, self.volume_var, self.step_var,
                    self.restore_var, self.announce_var, self.startup_var, self.markdown_var,
                    self.code_var, self.overlay_var, self.style_var, self.inapp_var,
                    self.highlight_var, self.font_var,
                    *self.hotkey_vars.values()):
            var.trace_add("write", self._changed)
        self.rate_var.trace_add("write", self._rate_live)
        self.voice_var.trace_add("write", self._voice_changed)

        self._fill_from_config()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._drain_ui()
        threading.Thread(target=self._load_voices, daemon=True).start()
        self._poll()

    def _escape(self, e) -> str | None:
        if self.recording and ra.LINUX:
            return self._record_key(e)
        self.command("stop", quiet=True)
        return None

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
    def _build_sidebar(self) -> None:
        side = ttk.Frame(self.root, padding=(12, 18, 12, 14), width=196)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        ttk.Separator(self.root, orient="vertical").pack(side="left", fill="y")

        brand = ttk.Frame(side)
        brand.pack(fill="x", padx=6, pady=(0, 18))
        logo = ra.HERE / "assets" / "readaloud-36.png"
        if logo.exists():
            self.logo = tk.PhotoImage(master=self.root, file=str(logo))
            ttk.Label(brand, image=self.logo).pack(side="left", padx=(0, 10))
        ttk.Label(brand, text="ReadAloud", font=self.ui(13, True)).pack(side="left")

        self.nav: dict[str, tk.Label] = {}
        for i, (name, icon) in enumerate(PAGES, start=1):
            row = tk.Label(side, text="   " + name, compound="left", anchor="w", padx=12, pady=9,
                           image=icons.photo(self.root, icon, 18, self.pal["hint"]),
                           font=self.ui(11), cursor="hand2", takefocus=1, highlightthickness=1)
            row.icon = icon
            row.pack(fill="x", pady=1)
            for event in ("<Button-1>", "<Return>", "<space>"):
                row.bind(event, lambda e, n=name: self.show_page(n))
            row.bind("<Enter>", lambda e, n=name: self._paint_nav(n, hover=True))
            row.bind("<Leave>", lambda e, n=name: self._paint_nav(n))
            Tooltip(row, f"Alt+{i}")
            self.nav[name] = row

        self.pin = ttk.Label(side, cursor="hand2", compound="left")
        self.pin.pack(side="bottom", anchor="w", padx=6, pady=(12, 0))
        self.pin.bind("<Button-1>", lambda e: self.toggle_on_top())
        Tooltip(self.pin, "Keep this window above other windows")
        svc = ttk.Frame(side)
        svc.pack(side="bottom", fill="x")
        ttk.Button(svc, text="Restart", command=self.restart_service).pack(side="right", fill="x", expand=True)
        self.power = ttk.Button(svc, text="Start", command=self.toggle_service)
        self.power.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.status_label = ttk.Label(side, textvariable=self.status_var, font=self.ui(10, True))
        self.status_label.pack(side="bottom", anchor="w", padx=6, pady=(0, 8))

    def _page(self, name: str) -> ttk.Frame:
        f = ttk.Frame(self.holder, padding=(20, 16, 20, 0))
        ttk.Label(f, text=dict(TITLES)[name], style="Title.TLabel").pack(anchor="w", pady=(0, 10))
        self.pages[name] = f
        inner = ttk.Frame(f)
        inner.pack(fill="both", expand=True)
        return inner

    def show_page(self, name: str) -> None:
        self.current = name
        for n, f in self.pages.items():
            if n == name:
                f.pack(fill="both", expand=True)
            else:
                f.pack_forget()
        for n in self.nav:
            self._paint_nav(n)

    def _paint_nav(self, name: str, hover: bool = False) -> None:
        row, on = self.nav[name], name == self.current
        base = ttk.Style().lookup("TFrame", "background") or self.root.cget("bg")
        bg = self.pal["nav_on"] if on else self.pal["nav_hover"] if hover else base
        fg = self.pal["fg"] if on or hover else self.pal["hint"]
        row.configure(bg=bg, fg=fg, font=self.ui(11, on), highlightbackground=bg,
                      highlightcolor=self.pal["accent"],
                      image=icons.photo(self.root, row.icon, 18, self.pal["accent"] if on else fg))

    def _icon_button(self, parent, text: str, icon: str, command, accent: bool = False):
        style = "Accent.TButton" if accent and self._has_style("Accent.TButton") else "TButton"
        on_accent = "#000000" if self.dark else "#ffffff"
        return ttk.Button(parent, text=text, command=command, style=style, compound="left",
                          image=icons.photo(self.root, icon, 16, on_accent if style != "TButton" else self.pal["fg"]))

    def _build_control(self, f: ttk.Frame) -> None:
        sel = ttk.LabelFrame(f, text="In any app", padding=12)
        sel.pack(side="bottom", fill="x", pady=(12, 0))
        bar_btn = ttk.Button(sel, text="Show reading bar", command=self.show_bar)
        bar_btn.pack(side="right", padx=(12, 0))
        self.anywhere = ttk.Label(sel, wraplength=430, justify="left")
        self.anywhere.pack(side="left")
        self.hotkey_vars["read_selection"].trace_add("write", lambda *a: self._anywhere_text())
        self._anywhere_text()

        row = ttk.Frame(f)
        row.pack(side="bottom", fill="x", pady=(10, 0))
        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True)
        self.text = tk.Text(wrap, height=8, wrap="word", font=self.ui(12), undo=True,
                            relief="flat", padx=14, pady=12, highlightthickness=1, spacing2=3,
                            highlightbackground=self.pal["border"], highlightcolor=self.pal["accent"],
                            bg=self.pal["field"], fg=self.pal["fg"], insertbackground=self.pal["fg"],
                            selectbackground=self.pal["select"], selectforeground=self.pal["fg"])
        sb = ttk.Scrollbar(wrap, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("placeholder", foreground=self.pal["hint"])
        self._show_placeholder()
        self.text.bind("<FocusIn>", self._clear_placeholder)
        self.text.bind("<FocusOut>", lambda e: self._show_placeholder())
        # widget-level so the Text class binding doesn't also insert a newline
        self.text.bind("<Control-Return>", lambda e: (self.read_text(), "break")[1])

        hk = lambda name: (lambda: pretty_combo(self.hotkey_vars[name].get()) and
                           f"Hotkey anywhere: {pretty_combo(self.hotkey_vars[name].get())}")
        for text, icon, cmd, tip in (
            ("Read", "play", self.read_text, lambda: "Ctrl+Enter"),
            ("Pause / resume", "pause", lambda: self.command("pause_resume"), hk("pause_resume")),
            ("Stop", "stop", lambda: self.command("stop"), lambda: "Esc (in this window)" + (
                f"\nHotkey anywhere: {pretty_combo(self.hotkey_vars['stop'].get())}"
                if self.hotkey_vars["stop"].get() else "")),
        ):
            b = self._icon_button(row, text, icon, cmd, accent=icon == "play")
            b.pack(side="left", padx=(0, 8))
            Tooltip(b, tip)
        ttk.Button(row, text="Clear", command=self._clear_text).pack(side="right")
        clip = ttk.Button(row, text="Read clipboard", command=self.read_clipboard)
        clip.pack(side="right", padx=8)
        Tooltip(clip, hk("read_clipboard"))

    def _anywhere_text(self) -> None:
        combo = pretty_combo(self.hotkey_vars["read_selection"].get())
        self.anywhere.configure(text=(f"Select text and press {combo}. " if combo else "") +
                                "Or keep the reading bar on screen and press its play button.")

    def _build_voice(self, f: ttk.Frame) -> None:
        f.columnconfigure(0, weight=3, uniform="v")
        f.columnconfigure(1, weight=2, uniform="v")
        f.rowconfigure(1, weight=1)

        # describe a voice
        df = ttk.LabelFrame(f, text="Describe the voice you want", padding=12)
        df.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        line = ttk.Frame(df)
        line.pack(fill="x")
        entry = ttk.Entry(line, textvariable=self.prompt_var, font=self.ui(11))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        entry.bind("<Return>", lambda e: self.find_voice())
        ttk.Button(line, text="Find voice", command=self.find_voice).pack(side="left")
        chips = ttk.Frame(df)
        chips.pack(fill="x", pady=(8, 0))
        for i, example in enumerate(PROMPT_EXAMPLES):
            chip = tk.Label(chips, text=example, font=self.ui(9), padx=10, pady=4, cursor="hand2",
                            bg=self.pal["nav_on"], fg=self.pal["fg"])
            chip.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 6), pady=(0, 6))
            chip.bind("<Button-1>", lambda e, x=example: (self.prompt_var.set(x), self.find_voice()))
        ttk.Label(df, textvariable=self.found_var, style="Hint.TLabel", wraplength=370,
                  justify="left").pack(anchor="w", pady=(4, 0))

        # the voice in use
        nf = ttk.LabelFrame(f, text="Your voice", padding=12)
        nf.grid(row=0, column=1, sticky="nsew")
        ttk.Label(nf, textvariable=self.now_name, style="Voice.TLabel").pack(anchor="w")
        ttk.Label(nf, textvariable=self.now_detail, style="Hint.TLabel").pack(anchor="w", pady=(2, 10))
        self._icon_button(nf, "Listen", "play", lambda: self.preview(self.voice_var.get()),
                          accent=True).pack(anchor="w")

        # all voices
        lf = ttk.LabelFrame(f, text="All voices", padding=10)
        lf.grid(row=1, column=0, sticky="nsew", pady=10, padx=(0, 10))
        flt = ttk.Frame(lf)
        flt.pack(fill="x")
        self.locale_var = tk.StringVar(value=INDIAN)
        self.locale_box = ttk.Combobox(flt, textvariable=self.locale_var, width=19, state="readonly",
                                       values=[INDIAN, EVERYTHING])
        self.locale_box.pack(side="left", padx=(0, 8))
        self.locale_box.bind("<<ComboboxSelected>>", lambda e: self._filter_voices())
        self.search_var = tk.StringVar()
        ttk.Label(flt, text="Search").pack(side="left", padx=(0, 6))
        search = ttk.Entry(flt, textvariable=self.search_var, width=10)
        search.pack(side="left", fill="x", expand=True)
        search.bind("<Return>", lambda e: self._use_first_match())
        Tooltip(search, "Type part of a name, e.g. \"Neerja\". Enter uses the first match.")
        self.search_var.trace_add("write", lambda *a: self._filter_voices())
        b = ttk.Frame(lf)
        b.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(b, text="Use", command=lambda: self.use_voice(self._picked())).pack(side="left")
        ttk.Button(b, text="Listen", command=lambda: self.preview(self._picked())).pack(side="left", padx=6)
        ttk.Button(b, text="Add to favorites", command=self.add_favorite).pack(side="left")
        self.voice_list = self._voice_table(lf, lambda: self.use_voice(self._picked()))
        self.voice_list.insert("", "end", iid="loading", values=("Loading voices…", "", ""))

        # favorites
        ff = ttk.LabelFrame(f, text="Favorites", padding=10)
        ff.grid(row=1, column=1, sticky="nsew", pady=10)
        self.fav_hint = ttk.Label(ff, style="Hint.TLabel")
        self.fav_hint.pack(anchor="w", pady=(0, 6))
        self.hotkey_vars["next_voice"].trace_add("write", lambda *a: self._fav_text())
        self._fav_text()
        fb = ttk.Frame(ff)
        fb.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(fb, text="Use", width=5, command=lambda: self.use_voice(self._fav_selected())).pack(side="left")
        ttk.Button(fb, text="Remove", width=7, command=self.remove_favorite).pack(side="left", padx=6)
        for icon, delta, tip in (("up", -1, "Move up"), ("down", 1, "Move down")):
            m = ttk.Button(fb, image=icons.photo(self.root, icon, 16, self.pal["fg"]),
                           command=lambda d=delta: self.move_favorite(d))
            m.pack(side="left", padx=(0, 4))
            Tooltip(m, tip)
        self.fav_list = self._voice_table(ff, lambda: self.use_voice(self._fav_selected()), gender=False)

        # sound
        sf = ttk.LabelFrame(f, text="Sound", padding=(12, 6))
        sf.grid(row=2, column=0, columnspan=2, sticky="ew")
        presets = ttk.Frame(sf)
        presets.grid(row=0, column=1, columnspan=3, sticky="w", padx=6, pady=(2, 2))
        self.speed_buttons = {}
        for s in (0.1, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            pct = round((s - 1) * 100)
            b = ttk.Button(presets, text=ra.speed_text(pct), width=5,
                           command=lambda p=pct: self.rate_var.set(p))
            b.pack(side="left", padx=(0, 4))
            self.speed_buttons[pct] = b
            Tooltip(b, "Changes the speed right away, even in the middle of reading")
        self._slider(sf, 1, "Speed", self.rate_var, ra.MIN_RATE, ra.MAX_RATE, "", 0, fmt=ra.speed_text)
        self._slider(sf, 2, "Pitch", self.pitch_var, -50, 50, " Hz", 0)
        self._slider(sf, 3, "Volume", self.volume_var, 0, 100, "%", 100)

    def _voice_table(self, parent, on_use, gender: bool = True) -> ttk.Treeview:
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, pady=(8 if gender else 0, 0))
        cols = {"name": 150, "language": 130, "gender": 70} if gender else {"name": 90, "language": 160}
        tv = ttk.Treeview(wrap, columns=list(cols), show="", selectmode="browse", height=4)
        for c, w in cols.items():
            tv.column(c, width=w, minwidth=50)
        sb = ttk.Scrollbar(wrap, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        tv.pack(side="left", fill="both", expand=True)
        tv.bind("<Double-Button-1>", lambda e: on_use())
        tv.bind("<Return>", lambda e: on_use())
        return tv

    def _slider(self, parent, row, label, var, lo, hi, unit, default, fmt=None) -> None:
        parent.columnconfigure(1, weight=1)
        ttk.Label(parent, text=label, width=8).grid(row=row, column=0, sticky="w")
        scale = ttk.Scale(parent, from_=lo, to=hi, orient="horizontal",
                          command=lambda v: var.set(int(round(float(v)))))
        for event, step in (("<MouseWheel>", None), ("<Button-4>", 1), ("<Button-5>", -1)):
            scale.bind(event, lambda e, n=step: var.set(  # scroll over a slider to move it
                max(lo, min(hi, var.get() + 10 * (n or (1 if e.delta > 0 else -1))))))
        scale.grid(row=row, column=1, sticky="ew", padx=6, pady=3)
        value = ttk.Label(parent, width=7, anchor="e")
        value.grid(row=row, column=2)

        def sync(*_):
            v = var.get()
            value.config(text=fmt(v) if fmt else (f"{v:+d}" if lo < 0 else f"{v}") + unit)
            if abs(scale.get() - v) >= 1:
                scale.set(v)

        var.trace_add("write", sync)
        sync()
        reset = ttk.Label(parent, text="Reset", foreground=self.pal["accent"], cursor="hand2")
        reset.grid(row=row, column=3, padx=(10, 0))
        reset.bind("<Button-1>", lambda e: var.set(default))

    def _build_hotkeys(self, f: ttk.Frame) -> None:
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
            shown = tk.StringVar()  # "Ctrl+Alt+R" on screen, "ctrl+alt+r" in the config
            var.trace_add("write", lambda *a, v=var, s=shown: s.set(pretty_combo(v.get()) or "Not set"))
            ttk.Entry(f, textvariable=shown, width=24, state="readonly").grid(row=i, column=1, padx=8)
            btn = ttk.Button(f, text="Record", width=12, command=lambda n=name: self.record(n))
            btn.grid(row=i, column=2)
            self.record_buttons[name] = btn
            ttk.Button(f, text="Clear", width=7, command=lambda v=var: v.set("")).grid(row=i, column=3, padx=4)
            ttk.Button(f, text="Default", width=8,
                       command=lambda n=name, v=var: v.set(ra.DEFAULT_CONFIG["hotkeys"].get(n, ""))).grid(row=i, column=4)

    def _build_options(self, f: ttk.Frame) -> None:
        ttk.Checkbutton(f, text="Start ReadAloud when I sign in", variable=self.startup_var).pack(anchor="w", pady=3)
        if not ra.LINUX:  # on Linux the clipboard isn't used for selections
            ttk.Checkbutton(f, text="Restore my clipboard after reading a selection (text only)",
                            variable=self.restore_var).pack(anchor="w", pady=3)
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
        ttk.Checkbutton(rd, text="Highlight each word inside the app I'm reading from",
                        variable=self.inapp_var).grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Checkbutton(rd, text="Show the reading window while reading",
                        variable=self.overlay_var).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 2))
        ttk.Label(rd, text="Window style").grid(row=4, column=0, sticky="w", pady=2)
        ttk.Combobox(rd, textvariable=self.style_var, state="readonly", width=34,
                     values=["compact", "full"]).grid(row=4, column=1, sticky="w", padx=6)
        ttk.Label(rd, style="Hint.TLabel",
                  text="compact = small control bar;  full = also shows the text with highlighting").grid(row=5, column=0, columnspan=2, sticky="w")
        ttk.Label(rd, text="Highlight (full)").grid(row=6, column=0, sticky="w", pady=2)
        ttk.Combobox(rd, textvariable=self.highlight_var, state="readonly", width=34,
                     values=["both", "word", "sentence", "none"]).grid(row=6, column=1, sticky="w", padx=6)
        ttk.Label(rd, text="Window font size").grid(row=7, column=0, sticky="w", pady=2)
        ttk.Spinbox(rd, from_=9, to=28, width=5, textvariable=self.font_var).grid(row=7, column=1, sticky="w", padx=6)

        ttk.Separator(f).pack(fill="x", pady=10)
        b = ttk.Frame(f)
        b.pack(anchor="w")
        ttk.Button(b, text="Open settings folder", command=lambda: self.open_path(ra.DATA_DIR)).pack(side="left")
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
            b.configure(style="Accent.TButton" if p == pct and self._has_style("Accent.TButton") else "TButton")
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
        color = self.pal["accent"] if self.on_top else self.pal["hint"]
        self.pin.configure(text="  On top" if self.on_top else "  Pin on top", foreground=color,
                           image=icons.photo(self.root, "pinned" if self.on_top else "pin", 16, color))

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
        self.favs = list(dict.fromkeys(c.get("favorite_voices", [])))
        self._show_favorites()
        self._voice_changed()
        for name, var in self.hotkey_vars.items():
            var.set(c["hotkeys"].get(name, ""))
        self._loading = False
        self.dirty = False
        self._update_buttons()

    def _collect(self) -> dict:
        return {
            "voice": self.voice_var.get(),
            "favorite_voices": list(self.favs),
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
        locales = {v["locale"] for v in voices}
        indian = sorted((x for x in locales if x.endswith("-IN")), key=language_label)
        rest = sorted((x for x in locales if not x.endswith("-IN")), key=language_label)
        self.locales = {}
        for loc in indian + rest:
            name = language_label(loc)
            self.locales[name if name == loc else f"{name} ({loc})"] = loc
        self.locale_box["values"] = [INDIAN, EVERYTHING, *self.locales]
        self._filter_voices()

    def _filter_voices(self) -> None:
        if not self.voices:
            return
        choice = self.locale_var.get()
        q = self.search_var.get().strip().lower()
        if q and choice == INDIAN:  # a search from the starting view looks everywhere
            choice = EVERYTHING
        loc = self.locales.get(choice)

        def wanted(v: dict) -> bool:
            if choice == INDIAN and not v["locale"].endswith("-IN"):
                return False
            if loc and v["locale"] != loc:
                return False
            return q in f'{v["name"]} {voice_label(v["name"])} {language_label(v["name"])}'.lower()

        items = [v for v in self.voices if wanted(v)]
        if choice == INDIAN:  # Indian English and Hindi first
            order = list(voice_prompt.LOCALE_NAMES)
            items.sort(key=lambda v: (order.index(v["locale"]) if v["locale"] in order else 99, v["name"]))
        self.filtered = [v["name"] for v in items]
        self.voice_list.delete(*self.voice_list.get_children())
        for v in items:
            self.voice_list.insert("", "end", iid=v["name"], values=(
                voice_label(v["name"]), language_label(v["name"]), v["gender"]))

    def _picked(self) -> str | None:
        sel = self.voice_list.selection()
        if not sel or sel[0] not in self.filtered:
            self.msg_var.set("Select a voice first")
            return None
        return sel[0]

    def _fav_selected(self) -> str | None:
        sel = self.fav_list.selection()
        if not sel:
            self.msg_var.set("Select a favorite first")
            return None
        return sel[0]

    def _voice_changed(self, *_) -> None:
        v = self.voice_var.get()
        known = {x["name"]: x["gender"] for x in self.voices or voice_prompt.INDIAN_VOICES}
        self.now_name.set(voice_label(v))
        self.now_detail.set("  ·  ".join(x for x in (language_label(v), known.get(v, "")) if x))

    def use_voice(self, voice: str | None) -> None:
        if voice:
            self.voice_var.set(voice)

    def find_voice(self) -> None:
        """Describe a voice: pick the closest one, set speed and pitch, and let it speak."""
        prompt = self.prompt_var.get().strip()
        if not prompt:
            self.found_var.set("Describe the voice first, for example “calm Indian woman”.")
            return
        m = voice_prompt.match(prompt, self.voices)
        self.found = m
        if m is None:
            self.found_var.set("I didn't recognise that. Mention a language, man or woman, and words "
                               "like calm, deep, slow, young or cheerful.")
            return
        self.voice_var.set(m.voice)
        self.rate_var.set(m.rate)
        self.pitch_var.set(m.pitch)
        self.found_var.set(f"{voice_label(m.voice)}, {language_label(m.voice)}, {m.gender.lower()}. "
                           f"Speed {ra.speed_text(m.rate)}, pitch {m.pitch:+d} Hz. "
                           "Save & apply to keep it.")
        if self._rate_job:  # the preview already uses the new speed; don't restart it
            self.root.after_cancel(self._rate_job)
            self._rate_job = None
        self.preview(m.voice)

    def _fav_text(self) -> None:
        combo = pretty_combo(self.hotkey_vars["next_voice"].get())
        self.fav_hint.configure(text=f"{combo} switches between these" if combo else "Your quick picks")

    def _show_favorites(self, select: str | None = None) -> None:
        self.fav_list.delete(*self.fav_list.get_children())
        for v in self.favs:
            self.fav_list.insert("", "end", iid=v, values=(voice_label(v), language_label(v)))
        if select:
            self.fav_list.selection_set(select)
            self.fav_list.see(select)

    def add_favorite(self) -> None:
        voice = self._picked()
        if voice and voice not in self.favs:
            self.favs.append(voice)
            self._show_favorites(voice)
            self._changed()

    def move_favorite(self, delta: int) -> None:
        voice = self._fav_selected()
        if not voice:
            return
        i = self.favs.index(voice)
        j = i + delta
        if 0 <= j < len(self.favs):
            self.favs[i], self.favs[j] = self.favs[j], self.favs[i]
            self._show_favorites(voice)
            self._changed()

    def remove_favorite(self) -> None:
        voice = self._fav_selected()
        if voice:
            self.favs.remove(voice)
            self._show_favorites()
            self._changed()

    # ------------------------------------------------------------ service
    def command(self, cmd: str, quiet: bool = False, **extra) -> dict | None:
        try:
            return ra.send_command({"cmd": cmd, **extra}, timeout=2)
        except (OSError, ValueError):
            if not quiet:
                self.msg_var.set("ReadAloud isn't running. Click Start on the left.")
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
            self.msg_var.set("Could not reach ReadAloud. See the log on the Options page.")

    def preview(self, voice: str | None) -> None:
        if voice:
            locale = "-".join(voice.split("-")[:2])
            self.speak(PREVIEWS.get(locale, DEFAULT_PREVIEW), voice, overlay=False)

    def read_text(self) -> None:
        if self._has_placeholder() or not self.text.get("1.0", "end-1c").strip():
            self.msg_var.set("Type or paste some text first")
            self.text.focus_set()
            return
        self.speak(self.text.get("1.0", "end"))

    def show_bar(self) -> None:
        if self.command("show_bar") is not None:
            self.msg_var.set("Reading bar pinned. Select text in any app and press its play button")

    def read_clipboard(self) -> None:
        text = ra.get_clipboard()
        if text.strip():
            self.speak(text)
        else:
            self.msg_var.set("The clipboard has no text")

    def start_service(self) -> None:
        if self.running:
            return
        ra.spawn(ra.launch_cmd())
        self.msg_var.set("Started")

    def stop_service(self) -> None:
        if self.command("quit") is not None:
            self.msg_var.set("Stopped")

    def toggle_service(self) -> None:
        if self.running:
            self.stop_service()
        else:
            self.start_service()

    def restart_service(self) -> None:
        self.command("quit", quiet=True)
        self.running = False
        self.root.after(1200, self.start_service)

    def _poll(self) -> None:
        def worker():
            try:
                reply = ra.send_command({"cmd": "status"}, timeout=0.5)
                state, error, running = reply.get("state", "idle"), reply.get("error", ""), True
            except (OSError, ValueError):
                state, error, running = None, "", False
            self._ui(lambda: self._show_status(running, state, error))

        threading.Thread(target=worker, daemon=True).start()
        m = self._mtime()
        if m != self.cfg_mtime and not self.dirty and not self.recording:
            # the service changed config.json (e.g. Ctrl+Alt+V or speed hotkeys)
            self.cfg = ra.load_config()
            self.cfg_mtime = m
            self._fill_from_config()
        self.root.after(1000, self._poll)

    def _show_status(self, running: bool, state: str | None, error: str = "") -> None:
        self.running = running
        words = {"idle": "Ready", "speaking": "Reading", "paused": "Paused"}
        self.status_var.set("●  " + (words.get(state, "Ready") if running else "Not running"))
        self.status_label.configure(foreground=self.pal["ok" if running else "bad"])
        self.power.configure(text="Stop" if running else "Start")
        if error != self.service_error:
            self.service_error = error
            if error:
                self.msg_var.set(error)

    # ------------------------------------------------------------ hotkey recording
    def record(self, name: str) -> None:
        if self.recording:
            return
        self.recording = name
        self.record_buttons[name].configure(text="Press keys…")
        self.msg_var.set("Press the new combination, then let go (Esc cancels)")
        self.command("unbind", quiet=True)
        if ra.LINUX:  # this window has the focus, so Tk sees the keys itself
            self.root.focus_set()
            self.root.grab_set()  # keep clicks and other shortcuts out until it's done
            self._record_bind = self.root.bind("<KeyPress>", self._record_key)
            return

        def worker():
            try:
                combo = keyboard.read_hotkey(suppress=False)
            except Exception:
                combo = None
            self._ui(lambda: self._recorded(name, combo))

        threading.Thread(target=worker, daemon=True).start()

    def _record_key(self, e) -> str:
        combo = linux_support.combo_from_event(e.state, e.keysym)
        if combo:
            self.root.unbind("<KeyPress>", self._record_bind)
            self.root.grab_release()
            name = self.recording
            self.root.after_idle(lambda: self._recorded(name, combo))
        return "break"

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
    @staticmethod
    def open_path(path: Path) -> None:
        if ra.LINUX:
            ra.spawn(["xdg-open", str(path)])
        else:
            os.startfile(path)

    def open_log(self) -> None:
        if ra.LOG_PATH.exists():
            self.open_path(ra.LOG_PATH)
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
        if ra.LINUX:  # otherwise the port can stay busy for a minute after closing
            lock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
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
    root = tk.Tk(className="ReadAloudSettings")
    icon = Path(getattr(sys, "_MEIPASS", ra.HERE)) / "assets" / "readaloud.ico"
    if ra.LINUX:
        lock.listen(1)
        root.iconphoto(True, tk.PhotoImage(file=str(icon.with_name("readaloud.png"))))
    elif icon.exists():
        try:
            root.iconbitmap(default=str(icon))
        except tk.TclError:
            pass
    SettingsApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
