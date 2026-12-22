"""ReadAloud: select text anywhere, press a hotkey, hear it in a Microsoft neural voice.

While reading, a floating window shows the text and highlights the word and sentence
being spoken. Markdown is cleaned up the way a chat app's read-aloud does it: no "#",
"**" or backticks are spoken, links become "link to example.com", and fenced code
blocks are announced ("Code block in Python, 12 lines") instead of read symbol by symbol.

Works on Windows and on Linux (Ubuntu); the Linux-only parts are in linux_support.py.

Run:     pythonw readaloud.py               (background, hotkeys active; python3 on Linux)
         python  readaloud.py --voices en   (list voices whose name contains "en")
         python  readaloud.py --say "Hello"  (test the current voice and exit)

Settings live in config.json, next to this file on Windows and in ~/.config/readaloud on
Linux (edit them in readaloud_gui.py).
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
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path

os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
import edge_tts  # noqa: E402
import pygame  # noqa: E402

import glass  # noqa: E402
import icons  # noqa: E402

LINUX = sys.platform.startswith("linux")
if LINUX:
    import linux_support
else:
    import keyboard
    import pyperclip

__version__ = "1.1.0"

FROZEN = bool(getattr(sys, "frozen", False))  # running as the packaged ReadAloud.exe
HERE = Path(__file__).resolve().parent
# The .exe unpacks to a temp folder each run, so its settings live in %APPDATA%\ReadAloud.
if LINUX:
    DATA_DIR = linux_support.config_home() / "readaloud"
else:
    DATA_DIR = Path(os.environ.get("APPDATA", str(HERE))) / "ReadAloud" if FROZEN else HERE
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "readaloud.log"
LOCK_PORT = 47891  # single-instance lock + local control channel


def launch_cmd(settings: bool = False) -> list[str]:
    """Command line that starts the service (or the settings window) without a console."""
    if FROZEN:
        return [sys.executable] + (["--settings"] if settings else [])
    python = sys.executable if LINUX else str(Path(sys.executable).with_name("pythonw.exe"))
    return [python, str(HERE / ("readaloud_gui.py" if settings else "readaloud.py"))]


def spawn(cmd: list[str]) -> None:
    """Start a program that keeps running on its own after this one ends."""
    if LINUX:
        subprocess.Popen(cmd, cwd=str(DATA_DIR), start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(cmd, cwd=str(DATA_DIR),
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def make_shortcut(link: Path, settings: bool = False, description: str = "ReadAloud") -> None:
    """Create a Windows .lnk via PowerShell (EncodedCommand avoids all quoting problems)."""
    import base64

    cmd = launch_cmd(settings)
    args = " ".join(f'"{a}"' if " " in a or a.endswith(".py") else a for a in cmd[1:])

    def q(s: str) -> str:
        return "'" + str(s).replace("'", "''") + "'"

    ps = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({q(link)});"
        f"$s.TargetPath={q(cmd[0])};$s.Arguments={q(args)};"
        f"$s.WorkingDirectory={q(DATA_DIR if FROZEN else HERE)};$s.Description={q(description)};"
        + (f"$s.IconLocation={q(sys.executable + ',0')};" if FROZEN
           else f"$s.IconLocation={q(str(HERE / 'assets' / 'readaloud.ico') + ',0')};")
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
    "highlight_in_app": True,  # mark the spoken word inside the app you read from (UI Automation)
    "overlay_style": "compact",  # compact: small control bar only | full: text with highlighting
    "overlay_pinned": False,  # pinned: the reading window stays open and on top after reading ends
    "settings_on_top": False,
    "hotkeys": {
        "read_selection": "ctrl+`",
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
    doc.chunks = pack_chunks(doc.spoken, doc.sentences, max_len=chunk_len(cfg.get("rate", "")))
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


def pack_chunks(s: str, sentences: list, first_max: int = 140, max_len: int = 450) -> list:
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


def split_text(text: str, first_max: int = 140, max_len: int = 450) -> list[str]:
    """Plain-text chunks (kept for --say and tests)."""
    s = re.sub(r"\s+", " ", text).strip()
    return [s[a:b].strip() for a, b in pack_chunks(s, sentence_spans(s), first_max, max_len)]


# ---------------------------------------------------------------- selection
def grab_selection(restore: bool) -> str:
    """Copy the current selection via Ctrl+C and return it, restoring the old clipboard.
    (Linux hands over the selection directly, so the clipboard isn't touched there.)"""
    if LINUX:
        return linux_support.get_selection()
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


def get_clipboard() -> str:
    if LINUX:
        return linux_support.get_clipboard()
    try:
        return pyperclip.paste()
    except pyperclip.PyperclipException:
        return ""


# ---------------------------------------------------------------- speech
def web_proxy() -> str | None:
    """The proxy from https_proxy (college and office networks); edge-tts doesn't look itself."""
    if urllib.request.proxy_bypass_environment("speech.platform.bing.com"):
        return None
    proxy = urllib.request.getproxies_environment().get("https", "")
    return proxy if proxy.startswith("http://") else None


async def synthesize(text: str, cfg: dict) -> tuple[bytes, list]:
    """Return (mp3 bytes, [(offset_ms, duration_ms, word), ...])."""
    comm = edge_tts.Communicate(
        text, cfg["voice"], rate=f"{max(-50, parse_rate(cfg['rate'])):+d}%", pitch=cfg["pitch"], boundary="WordBoundary",
        proxy=web_proxy(),
    )
    buf = bytearray()
    words = []
    async for part in comm.stream():
        if part["type"] == "audio":
            buf += part["data"]
        elif part["type"] == "WordBoundary":
            words.append((part["offset"] / 10_000, part["duration"] / 10_000, part["text"]))
    factor = slow_factor(cfg["rate"])
    if buf and factor > 1:
        return await asyncio.to_thread(slow_audio, bytes(buf), words, factor)
    return bytes(buf), words


def slow_factor(rate: str) -> float:
    """How much longer to make the audio after the service has done its slowest, 0.5x."""
    return max(1.0, 0.5 / max(0.1, 1 + parse_rate(rate) / 100))


def slow_audio(mp3: bytes, words: list, factor: float) -> tuple[bytes, list]:
    from slow import slow_wav

    freq, size, channels = pygame.mixer.get_init()
    if size != -16:
        raise RuntimeError(f"unexpected sound format {size}")
    wav = slow_wav(pygame.mixer.Sound(io.BytesIO(mp3)).get_raw(), freq, channels, factor)
    return wav, [(off * factor, dur * factor, word) for off, dur, word in words]


def chunk_len(rate: str) -> int:
    """Characters per request: shorter when slowed down, so sound starts soon and stays small."""
    return round(450 / slow_factor(rate))


TRIES = 3
FETCH_TIMEOUT = 45  # seconds for one piece of text


def is_unreadable(exc: Exception) -> bool:
    """The service answered but had nothing to say (e.g. Hindi script with an English voice)."""
    return type(exc) is edge_tts.exceptions.NoAudioReceived  # its subclasses are dropped connections


def explain_error(exc: Exception) -> str:
    if isinstance(exc, ImportError):
        return "Speeds below 0.5× need one more package. Run install.sh again."
    if is_unreadable(exc):
        return "This voice can't read that text. Try a voice for its language."
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, FutureTimeout)):
        return "The voice service is too slow right now. Press play to try again."
    if getattr(exc, "status", None) == 403 or isinstance(exc, edge_tts.exceptions.SkewAdjustmentError):
        return "The voice service refused the request. Check this computer's date and time."
    if isinstance(exc, OSError):  # includes aiohttp's connection errors
        return "Can't connect to the voice service. Check your internet, VPN or firewall."
    return f"The voice service had a problem ({type(exc).__name__}). Press play to try again."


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
        self.error = ""  # why the last reading failed, for the reading bar and settings window
        self.doc: Doc | None = None
        self.doc_sid = -1
        self.doc_cfg: dict = {}
        self.start_pos = 0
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
        self._start(doc, {**cfg, "show_overlay": overlay and cfg.get("show_overlay", True)}, doc.chunks)

    def _start(self, doc: Doc, cfg: dict, chunks: list) -> None:
        self.stop()
        self.error = ""
        sid = self.session
        self.doc_cfg = cfg
        self.doc, self.doc_sid = doc, sid
        self.start_pos = chunks[0][0] if chunks else 0  # where this session begins in the text
        audio_q: queue.Queue = queue.Queue(maxsize=3)
        threading.Thread(target=self._synth, args=(sid, doc, chunks, cfg, audio_q), daemon=True).start()
        threading.Thread(target=self._play, args=(sid, cfg, audio_q), daemon=True).start()

    def position(self) -> int:
        """Spoken-text offset of the word being read now (where a live change resumes)."""
        p = self.playing
        if not p or p.sid != self.session:
            # new audio not started yet (e.g. speed pressed twice quickly): stay where we were
            return self.start_pos
        if p.words:
            i = bisect.bisect_right([w[0] for w in p.words], pygame.mixer.music.get_pos()) - 1
            if i >= 0:
                return p.words[i][2]
        return p.chunk[0]

    def progress(self) -> float:
        """How much of the text has been read, 0 to 1."""
        if self.doc is None or not self.doc.spoken or self.state() == "idle":
            return 0.0
        return min(1.0, self.position() / len(self.doc.spoken))

    def set_rate(self, rate: str) -> bool:
        """Change speed while reading: re-synthesize from the current word. False if idle."""
        if self.doc is None or self.state() == "idle":
            return False
        doc, pos = self.doc, self.position()
        sents = [(max(a, pos), b) for a, b in doc.sentences if b > pos]
        chunks = pack_chunks(doc.spoken, sents, max_len=chunk_len(rate))
        if not chunks:
            return False
        log.info("live speed %s from offset %d", rate, pos)
        self._start(doc, {**self.doc_cfg, "rate": rate}, chunks)
        return True

    def _put(self, q: queue.Queue, item, sid: int) -> bool:
        while sid == self.session:
            try:
                q.put(item, timeout=0.5)
                return True
            except queue.Full:
                pass
        return False

    def _fetch(self, sid: int, text: str, cfg: dict) -> tuple[bytes, list]:
        """Audio for one piece of text. The service drops requests now and then, so try again."""
        for attempt in range(1, TRIES + 1):
            fut = asyncio.run_coroutine_threadsafe(synthesize(text, cfg), self.loop)
            try:
                return fut.result(timeout=FETCH_TIMEOUT)
            except Exception as exc:
                fut.cancel()
                if attempt == TRIES or sid != self.session or is_unreadable(exc):
                    raise
                log.warning("voice service: attempt %d failed (%s: %s); trying again",
                            attempt, type(exc).__name__, exc)
                time.sleep(0.5 * attempt)
        raise AssertionError("unreachable")

    def _synth(self, sid: int, doc: Doc, chunks: list, cfg: dict, q: queue.Queue) -> None:
        for a, b in chunks:
            if sid != self.session:
                return
            try:
                data, words = self._fetch(sid, doc.spoken[a:b], cfg)
            except Exception as exc:
                log.exception("synthesis failed (voice=%s)", cfg.get("voice"))
                if sid == self.session:
                    self.error = explain_error(exc)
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
                pygame.mixer.music.load(buf, "wav" if data[:4] == b"RIFF" else "mp3")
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
# The online voices do 0.5x to 2x; slower than that is made here (see slow.py).
SPEEDS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]  # the - and + buttons
FINE_SPEEDS = [round(k / 10, 1) for k in range(1, 21)]  # the mouse wheel and the list
MIN_RATE, MAX_RATE = -90, 100


def speed_text(rate_pct: int) -> str:
    """+50 -> '1.5×'"""
    return f"{1 + rate_pct / 100:.2f}".rstrip("0").rstrip(".") + "×"


def speed_to_rate(x: float) -> str:
    """1.5 -> '+50%'"""
    return f"{max(MIN_RATE, min(MAX_RATE, round((x - 1) * 100))):+d}%"


def next_speed(rate_pct: int, direction: int, speeds: list = SPEEDS) -> float:
    x = 1 + rate_pct / 100
    if direction > 0:
        return next((s for s in speeds if s > x + 1e-6), speeds[-1])
    return next((s for s in reversed(speeds) if s < x - 1e-6), speeds[0])


class Overlay:
    """Floating, non-activating window that shows the text and highlights speech."""

    # glass bar on top (functional layer); the full window's text area stays solid (content layer)
    BG, HEAD, FG, DIM, ACCENT = "#1c1c22", "#16161c", "#f5f5f7", "#a1a1aa", "#ffd60a"

    def __init__(self, root, reader: Reader, on_read=None) -> None:
        import tkinter as tk

        self.tk = tk
        self.root = root
        self.reader = reader
        self.on_read = on_read  # reads the current selection (the ▶ button when idle)
        self.want_show = False  # set from other threads (tray menu); handled in _tick
        self.shown_sid = -1
        self.visible = False
        self.idle_since: float | None = None
        self.last_marks = None
        self.user_pos: tuple[int, int] | None = None
        self.speed_list = None  # the open list of speeds
        self._new_rate: str | None = None  # chosen, but not applied yet
        self._rate_job = None
        self.pinned = bool(load_config().get("overlay_pinned", False))

        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        # Liquid-Glass-style bar: real blur of what's behind it, tinted dark so the white
        # controls stay readable. Falls back to a solid bar where Windows can't do acrylic.
        if glass.acrylic(self.win, "#16161c", 0x99):
            self.HEAD = glass.GLASS_KEY
            glass.round_corners(self.win)
            glass.border(self.win, "#5c5c66")  # thin light rim, like the edge of glass
        if LINUX:
            self.win.bind("<Configure>", self._round)
            self._shape = None
        self.win.configure(bg=self.HEAD)
        self.icons = glass.has_icon_font(root)
        self.ifont = glass.icon_font(root, 12)

        head = tk.Frame(self.win, bg=self.HEAD)
        head.pack(fill="x")
        self.head = head
        self.title = tk.Label(head, text="ReadAloud", bg=self.HEAD, fg=self.DIM, font=glass.ui_font(root, 10, True))
        self.title.pack(side="left", padx=(16, 10), pady=9)
        self._head_button(head, "close", self.close, padx=(2, 12))
        self._head_button(head, "stop", reader.stop)
        self.play = self._head_button(head, "play", self._play_pressed)
        self._divider(head)
        # pin: keep the bar open and on top after reading ends
        self.pin = self._head_button(head, "pin", self.toggle_pin)
        self._divider(head)
        # live speed: − 1.5× +   (click the number for a list; mouse wheel also works)
        self._head_button(head, "plus", lambda: self.step_speed(+1))
        self.speed = tk.Label(head, text="1×", bg=self.HEAD, fg=self.ACCENT, width=5,
                              font=glass.ui_font(root, 11, True), cursor="hand2")
        self.speed.pack(side="right")
        self.speed.bind("<Button-1>", self._speed_menu)
        self._head_button(head, "minus", lambda: self.step_speed(-1))
        for w in (head, *head.winfo_children()):  # scroll anywhere on the bar
            w.bind("<MouseWheel>", lambda e: self.step_speed(1 if e.delta > 0 else -1, FINE_SPEEDS))
            w.bind("<Button-4>", lambda e: self.step_speed(+1, FINE_SPEEDS))  # the wheel on Linux
            w.bind("<Button-5>", lambda e: self.step_speed(-1, FINE_SPEEDS))
        self._draw_pin()
        self._play_state = None
        self.compact = True
        for w in (head, self.title):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        # how far through the text we are
        self.bar = tk.Canvas(self.win, height=3, bg=self.HEAD, highlightthickness=0, bd=0)
        self.bar.pack(fill="x")
        self.bar_fill = self.bar.create_rectangle(0, 0, 0, 3, fill=self.ACCENT, width=0)

        self.body = body = tk.Frame(self.win, bg=self.BG)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body, wrap="word", bg=self.BG, fg=self.FG, relief="flat", bd=0,
            padx=16, pady=10, cursor="arrow", highlightthickness=0, spacing2=3,
        )
        sb = tk.Scrollbar(body, command=self.text.yview, width=10, bg="#4a4a55", troughcolor=self.BG,
                          activebackground="#6a6a75", bd=0, highlightthickness=0, elementborderwidth=0)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.configure(state="disabled")
        self.body.pack_forget()  # matches self.compact = True; _show() repacks it for "full"
        self.shown_doc: Doc | None = None
        self._style(DEFAULT_CONFIG)
        self.root.after(40, self._tick)
        if self.pinned:  # pinned last time: be there from the start, ready to read
            self.root.after(600, self.show_bar)

    # ------------------------------------------------ window behaviour
    def _no_activate(self, win=None) -> None:
        """Keep focus (and the selection) in the app you're reading from."""
        if LINUX:
            return  # windows without a frame never take focus on X11
        try:
            import ctypes

            u = ctypes.windll.user32
            hwnd = u.GetParent((win or self.win).winfo_id()) or (win or self.win).winfo_id()
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, ex | 0x08000000 | 0x00000080)  # NOACTIVATE | TOOLWINDOW
        except (AttributeError, OSError):
            pass

    def _round(self, e) -> None:
        if e.widget is self.win and self._shape != (e.width, e.height):
            self._shape = (e.width, e.height)
            linux_support.round_window(self.win, 16, e.width, e.height)

    def _drag_start(self, e) -> None:
        self._dx, self._dy = e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y()

    def _drag_move(self, e) -> None:
        x, y = e.x_root - self._dx, e.y_root - self._dy
        self.win.geometry(f"+{x}+{y}")
        self.user_pos = (x, y)

    def _set_icon(self, b, name: str, color: str) -> None:
        """Windows' own icon font where there is one, else our drawn icons."""
        b.icon = name
        if self.icons:
            b.configure(text=glass.ICON[name], fg=color)
        else:
            b.configure(image=icons.photo(self.root, name, 20, color))

    def _head_button(self, head, name: str, fn, padx=(2, 2)):
        b = self.tk.Label(head, bg=self.HEAD, font=self.ifont, padx=9, bd=0, cursor="hand2")
        self._set_icon(b, name, self.FG)
        b.pack(side="right", padx=padx)
        b.bind("<Button-1>", lambda e: fn())
        b.bind("<Enter>", lambda e: self._set_icon(b, b.icon, self.ACCENT))
        b.bind("<Leave>", lambda e: self._set_icon(b, b.icon, self._rest_color(b)))
        return b

    def _rest_color(self, b) -> str:
        return self.ACCENT if (b is getattr(self, "pin", None) and self.pinned) else self.FG

    def _divider(self, head) -> None:
        self.tk.Frame(head, bg="#3a3a44", width=1, height=20).pack(side="right", padx=6)

    def _play_pressed(self) -> None:
        """▶ with nothing playing reads the selected text; otherwise pause / resume."""
        if self.reader.state() == "idle" and self.on_read:
            # the bar never takes focus, so the app with the selection is still active
            threading.Thread(target=self.on_read, daemon=True).start()
        else:
            self.reader.pause_resume()

    def show_bar(self) -> None:
        """Show the bar while idle (pinned), ready to read a selection with ▶."""
        self.title.configure(text=self._title_text())
        if not self.visible:
            self._place()
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._no_activate()
            self.visible = True

    def _sync_play(self) -> None:
        state = "pause" if self.reader.state() == "speaking" else "play"
        if state != self._play_state:
            self._play_state = state
            self._set_icon(self.play, state, self.FG)

    # ------------------------------------------------ live speed
    def _rate_pct(self) -> int:
        rate = self._new_rate or (self.reader.doc_cfg or {}).get("rate") or load_config().get("rate", "+0%")
        return parse_rate(rate)

    def _refresh_speed(self) -> None:
        self.speed.configure(text=speed_text(self._rate_pct()))

    def step_speed(self, direction: int, speeds: list = SPEEDS) -> None:
        self.set_speed(next_speed(self._rate_pct(), direction, speeds))

    def set_speed(self, x: float) -> None:
        """Show the new speed at once; apply it when the scrolling or clicking pauses."""
        self._new_rate = speed_to_rate(x)
        self._refresh_speed()
        if self._rate_job:
            self.root.after_cancel(self._rate_job)
        self._rate_job = self.root.after(300, self._apply_speed)

    def _apply_speed(self) -> None:
        rate, self._new_rate, self._rate_job = self._new_rate, None, None
        if not self.reader.set_rate(rate):  # idle: just remember it for next time
            self.reader.doc_cfg = {**(self.reader.doc_cfg or {}), "rate": rate}
        self._refresh_speed()
        try:
            update_config(rate=rate)
        except OSError:
            log.exception("could not save speed")

    def _speed_menu(self, _=None) -> None:
        """A small scrolling list of speeds above the number; click the number again to close."""
        if self.speed_list is not None:
            self._close_speeds()
            return
        tk = self.tk
        self.speed_list = pop = tk.Toplevel(self.root)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.attributes("-topmost", True)
        pop.configure(bg="#3a3a44")
        lb = tk.Listbox(pop, height=7, width=7, font=glass.ui_font(self.root, 11), bg="#1c1c22", fg="#f5f5f7",
                        selectbackground=self.ACCENT, selectforeground="#111111", activestyle="none",
                        justify="center", relief="flat", bd=0, highlightthickness=0, exportselection=False)
        sb = tk.Scrollbar(pop, command=lb.yview, width=10, bg="#4a4a55", troughcolor="#1c1c22",
                          activebackground="#6a6a75", bd=0, highlightthickness=0, elementborderwidth=0)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=(0, 1), pady=1)
        lb.pack(side="left", padx=(1, 0), pady=1)
        speeds = FINE_SPEEDS[::-1]  # fastest on top
        lb.insert("end", *[speed_text(round((s - 1) * 100)) for s in speeds])
        now = 1 + self._rate_pct() / 100
        current = min(range(len(speeds)), key=lambda k: abs(speeds[k] - now))
        lb.selection_set(current)
        lb.yview(max(0, current - 3))
        for event, step in (("<Button-4>", -2), ("<Button-5>", 2)):  # the wheel on Linux
            lb.bind(event, lambda e, n=step: (lb.yview_scroll(n, "units"), "break")[1])

        def choose(e) -> None:
            k = lb.nearest(e.y)
            self._close_speeds()
            self.set_speed(speeds[k])

        lb.bind("<ButtonRelease-1>", choose)
        lb.bind("<Motion>", lambda e: (lb.selection_clear(0, "end"), lb.selection_set(lb.nearest(e.y))))
        pop.update_idletasks()
        w, h = pop.winfo_reqwidth(), pop.winfo_reqheight()
        x = self.speed.winfo_rootx() + (self.speed.winfo_width() - w) // 2
        y = self.win.winfo_rooty() - h - 6
        if y < 0:  # the bar was dragged to the top of the screen
            y = self.win.winfo_rooty() + self.win.winfo_height() + 6
        pop.geometry(f"{w}x{h}+{x}+{y}")
        pop.deiconify()
        self._no_activate(pop)
        self._speeds_seen = time.time()
        self._watch_speeds()

    def _watch_speeds(self) -> None:
        """Close the list once the pointer has been away from it and the bar for a moment."""
        pop = self.speed_list
        if pop is None:
            return
        px, py = self.root.winfo_pointerxy()
        near = any(w.winfo_rootx() - 12 <= px <= w.winfo_rootx() + w.winfo_width() + 12
                   and w.winfo_rooty() - 12 <= py <= w.winfo_rooty() + w.winfo_height() + 12
                   for w in (pop, self.win))
        if near:
            self._speeds_seen = time.time()
        if not self.visible or time.time() - self._speeds_seen > 1.2:
            self._close_speeds()
        else:
            self.root.after(150, self._watch_speeds)

    def _close_speeds(self) -> None:
        if self.speed_list is not None:
            self.speed_list.destroy()
            self.speed_list = None

    def _draw_pin(self) -> None:
        self._set_icon(self.pin, "pinned" if self.pinned else "pin", self._rest_color(self.pin))

    def _title_text(self) -> str:
        if self.reader.error:
            return self.reader.error
        if self.reader.doc is None:  # nothing read yet: say how to start
            return "ReadAloud  ·  select text, then press ▶"
        voice = (self.reader.doc_cfg or {}).get("voice", "")
        voice = friendly(voice) if voice else ""
        base = f"ReadAloud  ·  {voice}" if voice else "ReadAloud"
        return base + ("  ·  pinned" if self.pinned else "")

    def toggle_pin(self) -> None:
        self.pinned = not self.pinned
        self._draw_pin()
        self.title.configure(text=self._title_text())
        self.idle_since = None  # unpinning while idle: start the auto-hide countdown afresh
        try:
            update_config(overlay_pinned=self.pinned)
        except OSError:
            log.exception("could not save pin state")

    def close(self) -> None:
        self.reader.stop()
        self.hide()

    def hide(self) -> None:
        if self.visible:
            self.win.withdraw()
            self.visible = False

    def _place(self) -> None:
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        if self.compact:  # just the control bar, low on the screen, clear of the text you selected
            self.win.update_idletasks()
            w = max(420, self.head.winfo_reqwidth() + 16)
            h = self.head.winfo_reqheight() + 3
            x, y = self.user_pos or ((sw - w) // 2, sh - h - 70)
        else:
            w = min(int(sw * 0.6), 980)
            h = min(int(sh * 0.3), 260)
            x, y = self.user_pos or ((sw - w) // 2, sh - h - 90)
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _style(self, cfg: dict) -> None:
        size = int(cfg.get("overlay_font_size", 13))
        self.text.configure(font=glass.ui_font(self.root, size))
        self.text.tag_configure("code", font=(glass.mono_family(self.root), max(8, size - 2)), background="#0d1117",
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
        compact = cfg.get("overlay_style", "compact") != "full"
        if compact != self.compact:
            self.compact = compact
            if compact:
                self.body.pack_forget()
            else:
                self.body.pack(fill="both", expand=True)
            if self.visible:
                self._place()
        self._refresh_speed()
        self._style(cfg)
        t = self.text
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", doc.display)
        for a, b in doc.code_ranges:
            t.tag_add("code", f"1.0+{a}c", f"1.0+{b}c")
        t.configure(state="disabled")
        t.yview_moveto(0)
        self.title.configure(text=self._title_text())
        self.last_marks = None
        if not self.visible:
            self._place()
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._no_activate()
            self.visible = True

    def _tick(self) -> None:
        try:
            if self.want_show:
                self.want_show = False
                if not self.pinned:
                    self.toggle_pin()
                self.show_bar()
            if self.visible:
                self._sync_play()
                self.bar.coords(self.bar_fill, 0, 0, self.bar.winfo_width() * self.reader.progress(), 3)
                title = self._title_text()
                if title != self.title.cget("text"):
                    self.title.configure(text=title, fg="#ff9f8f" if self.reader.error else self.DIM)
                    if self.compact:
                        self._place()
            self._update()
        except Exception:
            log.exception("overlay update failed")
        self.root.after(40, self._tick)

    def _update(self) -> None:
        r = self.reader
        doc, cfg = r.doc, r.doc_cfg
        if doc is not None and r.doc_sid != self.shown_sid:
            self.shown_sid = r.doc_sid
            if doc is self.shown_doc and self.visible:
                # same text restarted at a new speed: keep the window as it is
                self._refresh_speed()
                self.last_marks = None
            elif cfg.get("show_overlay", True):
                self.shown_doc = doc
                self._show(doc, cfg)
            else:
                self.hide()
        if doc is None and self.visible and not self.pinned:
            self.hide()  # idle bar shown via the pin, then unpinned
        if not self.visible or doc is None:
            return

        if r.state() == "idle":
            if self.pinned:  # pinned: stay open (and on top) until unpinned or closed
                return
            self.idle_since = self.idle_since or time.time()
            wait = max(6000, int(cfg.get("overlay_autohide_ms", 1500))) if r.error \
                else int(cfg.get("overlay_autohide_ms", 1500))  # leave time to read an error
            if time.time() - self.idle_since > wait / 1000:
                self.hide()
            return
        self.idle_since = None
        if self.compact:  # no text shown, nothing to highlight
            return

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
        self.highlighter = None  # SourceHighlighter, set in main() once Tk exists
        self.overlay = None  # the reading bar, set in main()

    def show_bar(self) -> None:
        """Pin the reading bar on screen so its ▶ can read a selection (tray menu)."""
        if self.overlay is not None:
            self.overlay.want_show = True  # picked up on the Tk thread

    def announce(self, text: str) -> None:
        cfg = load_config()
        if cfg.get("announce_changes", True):
            self.reader.speak(text, cfg, overlay=False)

    def read_selection(self) -> None:
        cfg = load_config()
        hl = self.highlighter if cfg.get("highlight_in_app", True) else None
        in_app = bool(hl and hl.capture())  # while the source app still has focus
        text = grab_selection(cfg.get("restore_clipboard", True))
        if text.strip():
            self.reader.speak(text, cfg)
            if in_app:
                hl.attach(self.reader.doc)
        else:
            log.info("nothing selected")

    def read_clipboard(self) -> None:
        cfg = load_config()
        text = get_clipboard()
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
        new = max(MIN_RATE, min(MAX_RATE, parse_rate(cfg["rate"]) + direction * step))
        update_config(rate=f"{new:+d}%")
        if self.reader.set_rate(f"{new:+d}%"):  # reading now: change speed live, no announcement
            return
        self.announce(f"Speed {speed_text(new)}")

    @staticmethod
    def open_settings() -> None:
        spawn(launch_cmd(settings=True))

    def quit(self) -> None:
        self.reader.stop()
        unbind_hotkeys()
        if _tray is not None:
            _tray.stop()
        log.info("quit")
        os._exit(0)


_hotkey_handles: list = []
_hotkeys = None  # Linux: the active hotkey backend
_hotkey_error = ""  # shown in the settings window
_tray = None  # the notification-area icon, once the service is running


class LinuxTray:
    """Runs tray_linux.py; it exits when the pipe to it closes, even if we crash."""

    def __init__(self) -> None:
        with open(LOG_PATH, "ab") as out:
            self.proc = subprocess.Popen([sys.executable, str(HERE / "tray_linux.py")], cwd=str(HERE),
                                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=out)

    def stop(self) -> None:
        self.proc.stdin.close()


def start_tray(app: App) -> None:
    """Icon in the taskbar's hidden icons (^): click for Settings, right-click for the menu."""
    global _tray
    if LINUX:
        _tray = LinuxTray()
        return
    from systray import SysTray

    def background(fn):  # menu actions run off the tray thread, like hotkeys do
        def run():
            def target():
                try:
                    fn()
                except Exception:
                    log.exception("tray action failed")
            threading.Thread(target=target, daemon=True).start()
        return run

    hotkey = load_config()["hotkeys"].get("read_selection") or "a hotkey"
    _tray = SysTray(
        "ReadAloud", HERE / "assets" / "readaloud.ico",
        [("Settings…", background(app.open_settings)),
         ("Show reading bar", background(app.show_bar)),
         ("Read clipboard", background(app.read_clipboard)),
         ("Pause / resume", background(app.reader.pause_resume)),
         ("Stop reading", background(app.reader.stop)),
         None,
         ("Quit ReadAloud", background(app.quit))],
        on_click=background(app.open_settings),
        tooltip=f"ReadAloud: select text and press {hotkey.title()}",
    ).start()


def unbind_hotkeys() -> None:
    global _hotkeys
    if LINUX:
        if _hotkeys is not None:
            try:
                _hotkeys.stop()
            except (OSError, subprocess.TimeoutExpired):
                log.exception("could not remove the hotkeys")
            _hotkeys = None
        return
    while _hotkey_handles:
        try:
            keyboard.remove_hotkey(_hotkey_handles.pop())
        except (KeyError, ValueError):
            pass


def hotkey_actions(app: App) -> dict:
    return {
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


def bind_hotkeys(app: App) -> None:
    global _hotkeys, _hotkey_error
    unbind_hotkeys()
    _hotkey_error = ""
    actions = hotkey_actions(app)
    bindings = {}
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

        if LINUX:
            bindings[name] = (combo, run)
            continue
        try:
            _hotkey_handles.append(keyboard.add_hotkey(combo, run))
            log.info("hotkey %s -> %s", combo, name)
        except ValueError:
            log.error("invalid hotkey %r for %s; skipped", combo, name)
    if LINUX:
        try:
            _hotkeys = linux_support.make_hotkeys(bindings)
            if _hotkeys.failed:
                _hotkey_error = "Already used by another program: " + ", ".join(_hotkeys.failed)
            log.info("hotkeys: %s, %d set", type(_hotkeys).__name__, len(bindings) - len(_hotkeys.failed))
        except Exception as exc:
            log.exception("hotkeys unavailable")
            _hotkey_error = f"Hotkeys are off: {exc}"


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
    elif cmd == "action":  # a hotkey action by name (Linux shortcuts, tray, command line)
        fn = hotkey_actions(app).get(str(msg.get("name")))
        if fn is None:
            return {"ok": False, "error": f"unknown action {msg.get('name')!r}"}
        if msg["name"] == "quit":  # answer first
            threading.Timer(0.2, fn).start()
        else:
            fn()
    elif cmd == "show_bar":  # settings window: put the reading bar (with ▶) on screen
        app.show_bar()
    elif cmd == "set_rate":  # live speed change from the settings window
        rate = speed_to_rate(1 + parse_rate(str(msg.get("rate", ""))) / 100)
        return {"ok": True, "live": app.reader.set_rate(rate), "state": app.reader.state()}
    elif cmd == "unbind":
        unbind_hotkeys()
    elif cmd == "rebind":
        bind_hotkeys(app)
    elif cmd == "quit":
        threading.Timer(0.2, app.quit).start()
    elif cmd != "status":
        return {"ok": False, "error": f"unknown command {cmd!r}"}
    return {"ok": True, "state": app.reader.state(), "error": app.reader.error or _hotkey_error}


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
        pygame.mixer.init()
        data, _ = asyncio.run(synthesize(" ".join(args[1:]) or "Hello, this is ReadAloud.", cfg))
        pygame.mixer.music.load(io.BytesIO(data), "wav" if data[:4] == b"RIFF" else "mp3")
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            time.sleep(0.05)
        return

    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if LINUX:  # otherwise the port stays busy for a minute after a restart
        lock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
        lock.listen(5)  # with SO_REUSEADDR only a listening socket keeps a second copy out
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

    root = tk.Tk(className="ReadAloud")
    root.withdraw()
    app = App()
    app.overlay = Overlay(root, app.reader, on_read=app.read_selection)
    try:
        if LINUX:
            from highlight_linux import SourceHighlighter
        else:
            from highlight import SourceHighlighter

        app.highlighter = SourceHighlighter(root, app.reader)
    except Exception:
        log.exception("in-app highlighting unavailable")
    bind_hotkeys(app)
    try:
        start_tray(app)
    except Exception:
        log.exception("tray icon unavailable")
    threading.Thread(target=serve, args=(lock, app), daemon=True).start()
    log.info("ReadAloud %s started", __version__)
    if (FROZEN or LINUX) and first_run:
        app.open_settings()  # show people it's running and how to use it
    root.mainloop()


if __name__ == "__main__":
    main()
