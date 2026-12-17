"""ReadAloud: select text anywhere, press a hotkey, hear it in a Microsoft neural voice.

While reading, a floating window shows the text and highlights the word and sentence
being spoken. Markdown is cleaned up the way a chat app's read-aloud does it: no "#",
"**" or backticks are spoken, links become "link to example.com", and fenced code
blocks are announced ("Code block in Python, 12 lines") instead of read symbol by symbol.

Run:     pythonw readaloud.py               (background, hotkeys active)
         python  readaloud.py --voices en   (list voices whose name contains "en")
         python  readaloud.py --say "Hello"  (test the current voice and exit)

Settings live in config.json next to this file (edit them in readaloud_gui.py).
Note: the online engine sends the text being read to Microsoft's servers.
"""
import asyncio
import bisect
import io
import json
import logging
import os
import queue
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
import edge_tts  # noqa: E402
import keyboard  # noqa: E402
import pygame  # noqa: E402
import pyperclip  # noqa: E402

__version__ = "1.0.0"

FROZEN = bool(getattr(sys, "frozen", False))  # running as the packaged ReadAloud.exe
HERE = Path(__file__).resolve().parent
# The .exe unpacks to a temp folder each run, so its settings live in %APPDATA%\ReadAloud.
DATA_DIR = Path(os.environ.get("APPDATA", str(HERE))) / "ReadAloud" if FROZEN else HERE
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "readaloud.log"
LOCK_PORT = 47891  # single-instance lock + local control channel


def launch_cmd(settings: bool = False) -> list[str]:
    """Command line that starts the service (or the settings window) without a console."""
    if FROZEN:
        return [sys.executable] + (["--settings"] if settings else [])
    pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
    return [pythonw, str(HERE / ("readaloud_gui.py" if settings else "readaloud.py"))]


def make_shortcut(link: Path, settings: bool = False, description: str = "ReadAloud") -> None:
    """Create a Windows .lnk via PowerShell (EncodedCommand avoids all quoting problems)."""
    import base64
    import subprocess

    cmd = launch_cmd(settings)
    args = " ".join(f'"{a}"' if " " in a or a.endswith(".py") else a for a in cmd[1:])

    def q(s: str) -> str:
        return "'" + str(s).replace("'", "''") + "'"

    ps = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({q(link)});"
        f"$s.TargetPath={q(cmd[0])};$s.Arguments={q(args)};"
        f"$s.WorkingDirectory={q(DATA_DIR if FROZEN else HERE)};$s.Description={q(description)};"
        + (f"$s.IconLocation={q(sys.executable + ',0')};" if FROZEN else "")
        + "$s.Save()"
    )
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
        creationflags=0x08000000, check=False,
    )

DEFAULT_CONFIG = {
    "voice": "en-IN-NeerjaNeural",
    "favorite_voices": [
        "en-IN-NeerjaNeural",
        "en-IN-PrabhatNeural",
        "en-US-AvaMultilingualNeural",
        "en-US-AndrewMultilingualNeural",
        "en-GB-SoniaNeural",
        "hi-IN-SwaraNeural",
    ],
    "rate": "+0%",
    "pitch": "+0Hz",
    "volume": 1.0,
    "rate_step_percent": 10,
    "restore_clipboard": True,
    "announce_changes": True,
    "clean_markdown": True,
    "code_blocks": "announce",  # announce | skip | read
    "show_overlay": True,
    "highlight": "both",  # word | sentence | both | none
    "overlay_font_size": 13,
    "overlay_opacity": 0.96,
    "overlay_autohide_ms": 1500,
    "hotkeys": {
        "read_selection": "ctrl+alt+r",
        "read_clipboard": "ctrl+alt+shift+r",
        "stop": "ctrl+alt+s",
        "pause_resume": "ctrl+alt+p",
        "next_voice": "ctrl+alt+v",
        "faster": "ctrl+alt+page up",
        "slower": "ctrl+alt+page down",
        "open_settings": "ctrl+alt+o",
        "quit": "ctrl+alt+shift+q",
    },
}
OVERRIDABLE = ("voice", "rate", "pitch", "volume")

LANG_NAMES = {
    "py": "Python", "python": "Python", "js": "JavaScript", "javascript": "JavaScript",
    "ts": "TypeScript", "typescript": "TypeScript", "tsx": "TypeScript", "jsx": "JavaScript",
    "sh": "shell", "bash": "shell", "zsh": "shell", "shell": "shell", "console": "shell",
    "ps1": "PowerShell", "powershell": "PowerShell", "pwsh": "PowerShell",
    "c": "C", "cpp": "C plus plus", "c++": "C plus plus", "cs": "C sharp", "csharp": "C sharp",
    "java": "Java", "go": "Go", "rs": "Rust", "rust": "Rust", "rb": "Ruby", "ruby": "Ruby",
    "php": "PHP", "kt": "Kotlin", "kotlin": "Kotlin", "swift": "Swift", "sql": "SQL",
    "html": "HTML", "css": "CSS", "json": "JSON", "yaml": "YAML", "yml": "YAML",
    "toml": "TOML", "xml": "XML", "md": "Markdown", "markdown": "Markdown",
    "dockerfile": "Dockerfile", "diff": "diff", "r": "R", "lua": "Lua", "dart": "Dart",
}

logging.basicConfig(
    filename=LOG_PATH,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("readaloud")


# ---------------------------------------------------------------- config
def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            hotkeys = {**cfg["hotkeys"], **user.get("hotkeys", {})}
            cfg.update(user)
            cfg["hotkeys"] = hotkeys
        except (OSError, ValueError):
            log.exception("config.json is unreadable; using defaults")
    else:
        save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def update_config(**changes) -> dict:
    cfg = load_config()
    cfg.update(changes)
    save_config(cfg)
    return cfg


# ---------------------------------------------------------------- document model
@dataclass
class Seg:
    s0: int  # spoken-text range
    s1: int
    d0: int  # display-text range
    d1: int
    kind: str  # "text" | "code"


@dataclass
class Doc:
    spoken: str = ""
    display: str = ""
    segs: list = field(default_factory=list)  # Seg with non-empty spoken range
    code_ranges: list = field(default_factory=list)  # display ranges to style as code
    sentences: list = field(default_factory=list)  # spoken (a, b) spans
    chunks: list = field(default_factory=list)  # spoken (a, b) spans sent to TTS

    def add(self, spoken: str, display: str, kind: str) -> None:
        s0, d0 = len(self.spoken), len(self.display)
        self.spoken += spoken
        self.display += display
        if kind == "code":
            self.code_ranges.append((d0, len(self.display)))
        if spoken:
            self.segs.append(Seg(s0, len(self.spoken), d0, len(self.display), kind))

    def map_point(self, p: int) -> tuple[int, int]:
        starts = [s.s0 for s in self.segs]
        i = max(0, bisect.bisect_right(starts, p) - 1)
        if not self.segs:
            return (0, 0)
        seg = self.segs[i]
        if seg.kind == "code":
            return (seg.d0, seg.d1)
        d = min(seg.d0 + (p - seg.s0), max(seg.d0, seg.d1 - 1))
        return (d, d + 1)

    def map_range(self, a: int, b: int) -> tuple[int, int]:
        lo = self.map_point(a)[0]
        hi = self.map_point(max(a, b - 1))[1]
        return (lo, max(lo, hi))


FENCE = re.compile(
    r"^[ \t]*(`{3,}|~{3,})[ \t]*([\w+#.-]*)[^\n]*\n(.*?)(?:^[ \t]*\1[ \t]*$\n?|\Z)",
    re.M | re.S,
)


def clean_markdown(text: str) -> str:
    out = []
    for line in text.split("\n"):
        s = line
        if re.fullmatch(r"\s*([-*_]\s*){3,}", s):  # horizontal rule
            continue
        if re.fullmatch(r"\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*", s):  # table separator
            continue
        s = re.sub(r"^\s{0,3}#{1,6}\s+", "", s)  # headings
        s = re.sub(r"^\s*>\s?", "", s)  # quotes
        s = re.sub(r"^(\s*)[-*+]\s+\[[ xX]\]\s+", r"\1", s)  # task items
        s = re.sub(r"^(\s*)[-*+•]\s+", r"\1", s)  # bullets
        if s.strip().startswith("|"):  # table row -> "a, b, c."
            cells = [c.strip() for c in s.strip().strip("|").split("|")]
            s = ", ".join(c for c in cells if c) + "."
        out.append(s)
    t = "\n".join(out)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)  # images -> alt text
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)  # links -> link text
    t = re.sub(
        r"<?https?://(?:www\.)?([^/\s>)]+)[^\s>)]*>?",
        lambda m: "link to " + m.group(1),
        t,
    )
    t = re.sub(r"`([^`\n]+)`", r"\1", t)  # inline code
    t = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", t)  # bold
    t = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", t)  # *italic*
    t = re.sub(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])", r"\1", t)  # _italic_
    t = re.sub(r"~~(.+?)~~", r"\1", t)  # strikethrough
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t


def describe_code(code: str, lang: str) -> str:
    n = code.count("\n") + 1 if code.strip() else 0
    name = LANG_NAMES.get(lang.lower(), lang) if lang else ""
    what = f"Code block in {name}" if name else "Code block"
    return f"{what}, {n} line{'s' if n != 1 else ''}."


def build_doc(text: str, cfg: dict) -> Doc:
    # Tk indexes astral-plane characters (most emoji) differently from Python; drop them.
    text = "".join(ch for ch in text if ord(ch) < 0x10000).replace("\r\n", "\n").replace("\r", "\n")
    doc = Doc()
    clean = cfg.get("clean_markdown", True)
    mode = cfg.get("code_blocks", "announce")

    def prose(p: str) -> None:
        p = clean_markdown(p) if clean else p
        if p.strip():
            doc.add(p, p, "text")

    def sep() -> None:
        if doc.display and not doc.display.endswith("\n"):
            doc.add("\n", "\n", "text")

    pos = 0
    if clean:
        for m in FENCE.finditer(text):
            prose(text[pos:m.start()])
            code = m.group(3).rstrip("\n")
            spoken = {"announce": describe_code(code, m.group(2)), "skip": "", "read": code}.get(
                mode, describe_code(code, m.group(2))
            )
            sep()
            doc.add(spoken + ("\n" if spoken else ""), code + "\n", "code")
            pos = m.end()
    prose(text[pos:])
    doc.sentences = sentence_spans(doc.spoken)
    doc.chunks = pack_chunks(doc.spoken, doc.sentences)
    return doc


def sentence_spans(s: str) -> list[tuple[int, int]]:
    cuts = [m.end() for m in re.finditer(r"[.!?;:।]+[\"'”’)\]]*\s+|\n+", s)]
    spans, start = [], 0
    for c in cuts + [len(s)]:
        if c > start:
            if s[start:c].strip():
                spans.append((start, c))
            start = c
    return spans


def pack_chunks(s: str, sentences: list, first_max: int = 140, max_len: int = 1200) -> list:
    """Group sentences into TTS requests; the first is short so audio starts fast."""
    chunks: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = None

    def limit() -> int:
        return first_max if not chunks else max_len

    for a, b in sentences:
        while b - a > limit():  # very long sentence: cut at a space
            if cur:
                chunks.append(cur)
                cur = None
            cut = s.rfind(" ", a, a + limit())
            cut = cut if cut > a else a + limit()
            chunks.append((a, cut))
            a = cut
        if cur and b - cur[0] > limit():
            chunks.append(cur)
            cur = (a, b)
        else:
            cur = (cur[0], b) if cur else (a, b)
    if cur:
        chunks.append(cur)
    return [(a, b) for a, b in chunks if s[a:b].strip()]


def split_text(text: str, first_max: int = 140, max_len: int = 1200) -> list[str]:
    """Plain-text chunks (kept for --say and tests)."""
    s = re.sub(r"\s+", " ", text).strip()
    return [s[a:b].strip() for a, b in pack_chunks(s, sentence_spans(s), first_max, max_len)]


# ---------------------------------------------------------------- selection
def grab_selection(restore: bool) -> str:
    """Copy the current selection via Ctrl+C and return it, restoring the old clipboard."""
    deadline = time.time() + 2
    while time.time() < deadline and any(
        keyboard.is_pressed(k) for k in ("ctrl", "alt", "shift", "windows")
    ):
        time.sleep(0.02)
    try:
        old = pyperclip.paste()
    except pyperclip.PyperclipException:
        old = None
    sentinel = f"__readaloud_{time.time_ns()}__"
    pyperclip.copy(sentinel)
    keyboard.send("ctrl+c")
    text = ""
    for _ in range(30):
        time.sleep(0.02)
        cur = pyperclip.paste()
        if cur != sentinel:
            text = cur
            break
    if restore and old is not None:
        pyperclip.copy(old)
    elif text == "":
        pyperclip.copy(old or "")
    return text


# ---------------------------------------------------------------- speech
async def synthesize(text: str, cfg: dict) -> tuple[bytes, list]:
    """Return (mp3 bytes, [(offset_ms, duration_ms, word), ...])."""
    comm = edge_tts.Communicate(
        text, cfg["voice"], rate=cfg["rate"], pitch=cfg["pitch"], boundary="WordBoundary"
    )
    buf = bytearray()
    words = []
    async for part in comm.stream():
        if part["type"] == "audio":
            buf += part["data"]
        elif part["type"] == "WordBoundary":
            words.append((part["offset"] / 10_000, part["duration"] / 10_000, part["text"]))
    return bytes(buf), words


def locate_words(doc: Doc, a: int, b: int, words: list) -> list:
    """Map TTS word boundaries to spoken-text offsets: [(start_ms, end_ms, s0, s1)]."""
    out, cursor = [], a
    low = doc.spoken.lower()
    for off, dur, word in words:
        w = word.strip()
        if not w:
            continue
        i = low.find(w.lower(), cursor, b)
        if i < 0 or i - cursor > 80:
            continue
        out.append((off, off + dur, i, i + len(w)))
        cursor = i + len(w)
    return out


@dataclass
class Playing:
    sid: int
    chunk: tuple
    words: list  # [(start_ms, end_ms, s0, s1)]


class Reader:
    def __init__(self) -> None:
        pygame.mixer.init()
        self.session = 0
        self.paused = False
        self.active = None  # session id currently playing
        self.doc: Doc | None = None
        self.doc_sid = -1
        self.doc_cfg: dict = {}
        self.playing: Playing | None = None
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def stop(self) -> None:
        self.session += 1
        self.paused = False
        self.playing = None
        pygame.mixer.music.stop()

    def pause_resume(self) -> None:
        if self.paused:
            pygame.mixer.music.unpause()
            self.paused = False
        elif pygame.mixer.music.get_busy():
            pygame.mixer.music.pause()
            self.paused = True

    def state(self) -> str:
        if self.paused:
            return "paused"
        return "speaking" if self.active == self.session else "idle"

    def speak(self, text: str, cfg: dict, overlay: bool = True) -> None:
        self.stop()
        doc = build_doc(text, cfg)
        if not doc.chunks:
            return
        sid = self.session
        self.doc_cfg = {**cfg, "show_overlay": overlay and cfg.get("show_overlay", True)}
        self.doc, self.doc_sid = doc, sid
        audio_q: queue.Queue = queue.Queue(maxsize=3)
        threading.Thread(target=self._synth, args=(sid, doc, cfg, audio_q), daemon=True).start()
        threading.Thread(target=self._play, args=(sid, cfg, audio_q), daemon=True).start()

    def _put(self, q: queue.Queue, item, sid: int) -> bool:
        while sid == self.session:
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                pass
        return False

    def _synth(self, sid: int, doc: Doc, cfg: dict, q: queue.Queue) -> None:
        for a, b in doc.chunks:
            if sid != self.session:
                return
            try:
                fut = asyncio.run_coroutine_threadsafe(synthesize(doc.spoken[a:b], cfg), self.loop)
                data, words = fut.result(timeout=60)
            except Exception:
                log.exception("synthesis failed (voice=%s)", cfg.get("voice"))
                break
            if data and not self._put(q, (data, (a, b), locate_words(doc, a, b, words)), sid):
                return
        self._put(q, None, sid)

    def _play(self, sid: int, cfg: dict, q: queue.Queue) -> None:
        self.active = sid
        try:
            while sid == self.session:
                try:
                    item = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if item is None or sid != self.session:
                    return
                data, chunk, words = item
                buf = io.BytesIO(data)
                pygame.mixer.music.load(buf, "mp3")
                pygame.mixer.music.set_volume(max(0.0, min(1.0, float(cfg.get("volume", 1.0)))))
                pygame.mixer.music.play()
                self.playing = Playing(sid, chunk, words)
                while sid == self.session and (pygame.mixer.music.get_busy() or self.paused):
                    time.sleep(0.03)
        finally:
            if self.active == sid:
                self.active = None
                self.playing = None


# ---------------------------------------------------------------- overlay window
class Overlay:
    """Floating, non-activating window that shows the text and highlights speech."""

    BG, HEAD, FG, DIM = "#1f2430", "#151922", "#e6edf3", "#7d8590"

    def __init__(self, root, reader: Reader) -> None:
        import tkinter as tk

        self.tk = tk
        self.root = root
        self.reader = reader
        self.shown_sid = -1
        self.visible = False
        self.idle_since: float | None = None
        self.last_marks = None
        self.user_pos: tuple[int, int] | None = None

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=self.HEAD)

        head = tk.Frame(self.win, bg=self.HEAD)
        head.pack(fill="x")
        self.title = tk.Label(head, text="ReadAloud", bg=self.HEAD, fg=self.DIM, font=("Segoe UI", 9))
        self.title.pack(side="left", padx=10, pady=4)
        for sym, fn, tip in (("✕", self.close, "Stop and close"),
                             ("■", reader.stop, "Stop"),
                             ("⏯", reader.pause_resume, "Pause / resume")):
            b = tk.Label(head, text=sym, bg=self.HEAD, fg=self.FG, font=("Segoe UI Symbol", 11), padx=8, cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda e, f=fn: f())
            b.bind("<Enter>", lambda e, w=b: w.configure(fg="#ffd54f"))
            b.bind("<Leave>", lambda e, w=b: w.configure(fg=self.FG))
        for w in (head, self.title):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        body = tk.Frame(self.win, bg=self.BG)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body, wrap="word", bg=self.BG, fg=self.FG, relief="flat", bd=0,
            padx=16, pady=10, cursor="arrow", highlightthickness=0, spacing2=3,
        )
        sb = tk.Scrollbar(body, command=self.text.yview, width=10)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.configure(state="disabled")
        self._style(DEFAULT_CONFIG)
        self.root.after(40, self._tick)

    # ------------------------------------------------ window behaviour
    def _no_activate(self) -> None:
        """Keep focus (and the selection) in the app you're reading from."""
        try:
            import ctypes

            u = ctypes.windll.user32
            hwnd = u.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, ex | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW
        except (AttributeError, OSError):
            pass

    def _drag_start(self, e) -> None:
        self._dx, self._dy = e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y()

    def _drag_move(self, e) -> None:
        x, y = e.x_root - self._dx, e.y_root - self._dy
        self.win.geometry(f"+{x}+{y}")
        self.user_pos = (x, y)

    def close(self) -> None:
        self.reader.stop()
        self.hide()

    def hide(self) -> None:
        if self.visible:
            self.win.withdraw()
            self.visible = False

    def _place(self) -> None:
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        w = min(int(sw * 0.6), 980)
        h = min(int(sh * 0.3), 260)
        x, y = self.user_pos or ((sw - w) // 2, sh - h - 90)
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _style(self, cfg: dict) -> None:
        size = int(cfg.get("overlay_font_size", 13))
        self.text.configure(font=("Segoe UI", size))
        self.text.tag_configure("code", font=("Consolas", max(8, size - 2)), background="#0d1117",
                                foreground="#9cdcfe", lmargin1=28, lmargin2=28, rmargin=12)
        self.text.tag_configure("done", foreground=self.DIM)
        self.text.tag_configure("sentence", background="#2b3a55")
        self.text.tag_configure("word", background="#ffd54f", foreground="#111111")
        self.text.tag_configure("codeactive", background="#1c2b45")
        for t in ("done", "sentence", "codeactive", "word"):
            self.text.tag_raise(t)
        try:
            self.win.attributes("-alpha", float(cfg.get("overlay_opacity", 0.96)))
        except self.tk.TclError:
            pass

    # ------------------------------------------------ content + highlighting
    def _show(self, doc: Doc, cfg: dict) -> None:
        self._style(cfg)
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", doc.display)
        for a, b in doc.code_ranges:
            t.tag_add("code", f"1.0+{a}c", f"1.0+{b}c")
        t.configure(state="disabled")
        t.yview_moveto(0)
        self.title.configure(text=f"ReadAloud  ·  {cfg.get('voice', '')}")
        self.last_marks = None
        if not self.visible:
            self._place()
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._no_activate()
            self.visible = True

    def _tick(self) -> None:
        try:
            self._update()
        except Exception:
            log.exception("overlay update failed")
        self.root.after(40, self._tick)

    def _update(self) -> None:
        r = self.reader
        doc, cfg = r.doc, r.doc_cfg
        if doc is not None and r.doc_sid != self.shown_sid:
            self.shown_sid = r.doc_sid
            if cfg.get("show_overlay", True):
                self._show(doc, cfg)
            else:
                self.hide()
        if not self.visible or doc is None:
            return

        if r.state() == "idle":
            self.idle_since = self.idle_since or time.time()
            if time.time() - self.idle_since > int(cfg.get("overlay_autohide_ms", 1500)) / 1000:
                self.hide()
            return
        self.idle_since = None

        p = r.playing
        if not p or p.sid != r.session or r.doc_sid != p.sid:
            return
        pos = pygame.mixer.music.get_pos()
        if pos < 0:
            return
        s0, s1 = p.chunk[0], p.chunk[0]
        if p.words:
            starts = [w[0] for w in p.words]
            i = bisect.bisect_right(starts, pos) - 1
            if i >= 0:
                s0, s1 = p.words[i][2], p.words[i][3]
        else:
            s0, s1 = p.chunk
        marks = (s0, s1)
        if marks == self.last_marks:
            return
        self.last_marks = marks
        self._paint(doc, cfg, s0, s1)

    def _paint(self, doc: Doc, cfg: dict, s0: int, s1: int) -> None:
        t = self.text
        mode = cfg.get("highlight", "both")
        for tag in ("done", "sentence", "word", "codeactive"):
            t.tag_remove(tag, "1.0", "end")
        d0, d1 = doc.map_range(s0, max(s1, s0 + 1))
        t.tag_add("done", "1.0", f"1.0+{d0}c")
        seg_kind = next((g.kind for g in doc.segs if g.s0 <= s0 < g.s1), "text")
        if seg_kind == "code" and s1 > s0:
            t.tag_add("codeactive", f"1.0+{d0}c", f"1.0+{d1}c")
        else:
            if mode in ("sentence", "both"):
                k = bisect.bisect_right([a for a, _ in doc.sentences], s0) - 1
                if k >= 0:
                    a, b = doc.sentences[k]
                    sa, sb = doc.map_range(a, b)
                    t.tag_add("sentence", f"1.0+{sa}c", f"1.0+{sb}c")
            if mode in ("word", "both") and s1 > s0:  # s1 == s0: before the first word starts
                t.tag_add("word", f"1.0+{d0}c", f"1.0+{d1}c")
        t.see(f"1.0+{d1}c")


# ---------------------------------------------------------------- actions
def parse_rate(rate: str) -> int:
    m = re.fullmatch(r"\s*([+-]?\d+)\s*%\s*", rate or "")
    return int(m.group(1)) if m else 0


def friendly(voice: str) -> str:
    m = re.match(r"[a-z]{2}-[A-Z]{2}-(.+?)(?:Multilingual)?Neural$", voice)
    return m.group(1) if m else voice


class App:
    def __init__(self) -> None:
        self.reader = Reader()

    def announce(self, text: str) -> None:
        cfg = load_config()
        if cfg.get("announce_changes", True):
            self.reader.speak(text, cfg, overlay=False)

    def read_selection(self) -> None:
        cfg = load_config()
        text = grab_selection(cfg.get("restore_clipboard", True))
        if text.strip():
            self.reader.speak(text, cfg)
        else:
            log.info("nothing selected")

    def read_clipboard(self) -> None:
        cfg = load_config()
        try:
            text = pyperclip.paste()
        except pyperclip.PyperclipException:
            text = ""
        if text.strip():
            self.reader.speak(text, cfg)

    def next_voice(self) -> None:
        cfg = load_config()
        favs = cfg.get("favorite_voices") or [cfg["voice"]]
        idx = (favs.index(cfg["voice"]) + 1) % len(favs) if cfg["voice"] in favs else 0
        update_config(voice=favs[idx])
        self.announce(f"Voice: {friendly(favs[idx])}")

    def change_rate(self, direction: int) -> None:
        cfg = load_config()
        step = int(cfg.get("rate_step_percent", 10))
        new = max(-50, min(100, parse_rate(cfg["rate"]) + direction * step))
        update_config(rate=f"{new:+d}%")
        self.announce(f"Speed {new:+d} percent")

    @staticmethod
    def open_settings() -> None:
        import subprocess

        subprocess.Popen(
            launch_cmd(settings=True),
            cwd=str(DATA_DIR),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )

    def quit(self) -> None:
        self.reader.stop()
        log.info("quit")
        os._exit(0)


_hotkey_handles: list = []


def unbind_hotkeys() -> None:
    while _hotkey_handles:
        try:
            keyboard.remove_hotkey(_hotkey_handles.pop())
        except (KeyError, ValueError):
            pass


def bind_hotkeys(app: App) -> None:
    unbind_hotkeys()
    actions = {
        "read_selection": app.read_selection,
        "read_clipboard": app.read_clipboard,
        "stop": app.reader.stop,
        "pause_resume": app.reader.pause_resume,
        "next_voice": app.next_voice,
        "faster": lambda: app.change_rate(+1),
        "slower": lambda: app.change_rate(-1),
        "open_settings": app.open_settings,
        "quit": app.quit,
    }
    for name, combo in load_config()["hotkeys"].items():
        fn = actions.get(name)
        if not fn or not combo:
            continue

        def run(f=fn, n=name):
            def target():
                try:
                    f()
                except Exception:
                    log.exception("action %s failed", n)
            threading.Thread(target=target, daemon=True).start()

        try:
            _hotkey_handles.append(keyboard.add_hotkey(combo, run))
            log.info("hotkey %s -> %s", combo, name)
        except ValueError:
            log.error("invalid hotkey %r for %s; skipped", combo, name)


# ---------------------------------------------------------------- control channel
def send_command(msg: dict, timeout: float = 3.0) -> dict:
    """Send one JSON command to the running service; raises OSError if it isn't running."""
    with socket.create_connection(("127.0.0.1", LOCK_PORT), timeout=timeout) as s:
        s.sendall(json.dumps(msg).encode("utf-8"))
        s.shutdown(socket.SHUT_WR)
        data = b""
        while True:
            part = s.recv(65536)
            if not part:
                break
            data += part
    return json.loads(data.decode("utf-8") or "{}")


def handle_command(app: App, msg: dict) -> dict:
    cmd = msg.get("cmd")
    if cmd == "speak":
        cfg = load_config()
        overrides = msg.get("overrides") or {}
        cfg.update({k: v for k, v in overrides.items() if k in OVERRIDABLE})
        app.reader.speak(str(msg.get("text", "")), cfg, overlay=bool(msg.get("overlay", True)))
    elif cmd == "stop":
        app.reader.stop()
    elif cmd == "pause_resume":
        app.reader.pause_resume()
    elif cmd == "unbind":
        unbind_hotkeys()
    elif cmd == "rebind":
        bind_hotkeys(app)
    elif cmd == "quit":
        threading.Timer(0.2, app.quit).start()
    elif cmd != "status":
        return {"ok": False, "error": f"unknown command {cmd!r}"}
    return {"ok": True, "state": app.reader.state()}


def _serve_client(conn: socket.socket, app: App) -> None:
    with conn:
        conn.settimeout(3)
        try:
            data = b""
            while len(data) < 2_000_000:
                part = conn.recv(65536)
                if not part:
                    break
                data += part
            reply = handle_command(app, json.loads(data.decode("utf-8")))
        except Exception as exc:
            log.exception("bad command")
            reply = {"ok": False, "error": str(exc)}
        try:
            conn.sendall(json.dumps(reply).encode("utf-8"))
        except OSError:
            pass


def serve(sock: socket.socket, app: App) -> None:
    sock.listen(5)
    while True:
        conn, _ = sock.accept()
        threading.Thread(target=_serve_client, args=(conn, app), daemon=True).start()


# ---------------------------------------------------------------- entry
def main() -> None:
    args = sys.argv[1:]
    if args[:1] == ["--voices"]:
        flt = args[1].lower() if len(args) > 1 else ""
        for v in asyncio.run(edge_tts.list_voices()):
            if flt in v["ShortName"].lower():
                print(f'{v["ShortName"]:<40} {v["Gender"]}')
        return
    if args[:1] == ["--say"]:
        cfg = load_config()
        data, _ = asyncio.run(synthesize(" ".join(args[1:]) or "Hello, this is ReadAloud.", cfg))
        pygame.mixer.init()
        pygame.mixer.music.load(io.BytesIO(data), "mp3")
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            time.sleep(0.05)
        return

    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        log.info("already running; exiting")
        if FROZEN:  # double-clicking the exe again opens settings instead of doing nothing
            App.open_settings()
        return
    first_run = not CONFIG_PATH.exists()
    load_config()  # writes config.json on first run
    if FROZEN and first_run:
        programs = Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs"
        make_shortcut(programs / "ReadAloud.lnk", False, "Start ReadAloud (hotkey text-to-speech)")
        make_shortcut(programs / "ReadAloud Settings.lnk", True, "ReadAloud settings")
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    app = App()
    Overlay(root, app.reader)
    bind_hotkeys(app)
    threading.Thread(target=serve, args=(lock, app), daemon=True).start()
    log.info("ReadAloud %s started", __version__)
    if FROZEN and first_run:
        app.open_settings()  # show people it's running and how to use it
    root.mainloop()


if __name__ == "__main__":
    main()
