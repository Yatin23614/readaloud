"""Windows 11 "glass" helpers for Tk windows (Liquid Glass inspired).

- acrylic(): real blur of whatever is behind the window, with a tint. Pixels the window
  paints pure black (#000000) show the glass; any other colour is drawn on top of it.
- round_corners() / border(): rounded window corners and a thin light rim (the glass edge).
- mica(): the Windows 11 Mica backdrop (used for the settings window's title bar).
All calls fail quietly on older Windows, leaving the normal look.
"""
import ctypes
import sys
import tkinter as tk
import tkinter.font as tkfont

WINDOWS = sys.platform == "win32"
GLASS_KEY = "#000000"  # paint this colour where the glass should show

# Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10) share these code points
ICON = {
    "play": "\ue768", "pause": "\ue769", "stop": "\ue71a", "close": "\ue711",
    "pin": "\ue718", "pinned": "\ue840", "minus": "\ue738", "plus": "\ue710",
}


class _ACCENT(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class _WCAD(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]


def hwnd_of(win) -> int:
    win.update_idletasks()
    u = ctypes.windll.user32
    return u.GetParent(win.winfo_id()) or win.winfo_id()


def _dwm(hwnd: int, attr: int, value: int) -> bool:
    v = ctypes.c_int(value)
    try:
        return ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4) == 0
    except (AttributeError, OSError):
        return False


def acrylic(win, rgb: str = "#1c1c22", alpha: int = 0x8c) -> bool:
    """Blur-behind glass with a tint (rgb, alpha 0-255)."""
    if not WINDOWS:
        return False
    try:
        r, g, b = int(rgb[1:3], 16), int(rgb[3:5], 16), int(rgb[5:7], 16)
        acc = _ACCENT(4, 2, (alpha << 24) | (b << 16) | (g << 8) | r, 0)  # ACRYLICBLURBEHIND
        data = _WCAD(19, ctypes.cast(ctypes.pointer(acc), ctypes.c_void_p), ctypes.sizeof(acc))
        return bool(ctypes.windll.user32.SetWindowCompositionAttribute(hwnd_of(win), ctypes.byref(data)))
    except (AttributeError, OSError):
        return False


def round_corners(win, small: bool = False) -> bool:
    if not WINDOWS:
        return False
    return _dwm(hwnd_of(win), 33, 3 if small else 2)  # DWMWA_WINDOW_CORNER_PREFERENCE


def border(win, rgb: str) -> bool:
    if not WINDOWS:
        return False
    r, g, b = int(rgb[1:3], 16), int(rgb[3:5], 16), int(rgb[5:7], 16)
    return _dwm(hwnd_of(win), 34, (b << 16) | (g << 8) | r)  # DWMWA_BORDER_COLOR (COLORREF)


def mica(win, dark: bool) -> None:
    if not WINDOWS:
        return
    h = hwnd_of(win)
    _dwm(h, 20, 1 if dark else 0)  # DWMWA_USE_IMMERSIVE_DARK_MODE (title bar)
    _dwm(h, 38, 2)  # DWMWA_SYSTEMBACKDROP_TYPE = Mica


_family: str | None = None


def ui_family(root: tk.Misc) -> str:
    """The desktop's own interface font: Segoe UI on Windows, Ubuntu's font on Ubuntu."""
    global _family
    if WINDOWS:
        return "Segoe UI"
    if _family is None:
        have = set(tkfont.families(root))
        _family = next((f for f in ("Ubuntu", "Ubuntu Sans", "Cantarell", "Noto Sans", "DejaVu Sans")
                        if f in have), "TkDefaultFont")
    return _family


def ui_font(root: tk.Misc, size: int, strong: bool = False) -> tuple:
    if WINDOWS:
        return ("Segoe UI Semibold" if strong else "Segoe UI", size)
    return (ui_family(root), size, "bold") if strong else (ui_family(root), size)


def mono_family(root: tk.Misc) -> str:
    if WINDOWS:
        return "Consolas"
    have = set(tkfont.families(root))
    return next((f for f in ("Ubuntu Mono", "Ubuntu Sans Mono", "DejaVu Sans Mono") if f in have), "TkFixedFont")


def system_dark() -> bool:
    if not WINDOWS:
        import linux_support

        return linux_support.prefers_dark()
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def icon_font(root: tk.Misc, size: int = 12) -> tuple:
    families = set(tkfont.families(root))
    for name in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if name in families:
            return (name, size)
    return ("Segoe UI Symbol", size)


def has_icon_font(root: tk.Misc) -> bool:
    return icon_font(root)[0] != "Segoe UI Symbol"
