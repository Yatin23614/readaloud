"""A notification-area ("system tray") icon for Windows, using only ctypes.

    tray = SysTray("MyApp", "assets/myapp.ico",
                   [("Open MyApp", show), None, ("Quit", quit)],   # None = separator
                   on_click=show)
    tray.start()                                   # runs its own message loop on a thread
    tray.notify("MyApp", "Still running in the background.")
    tray.stop()                                    # removes the icon; call before os._exit

Left-click runs on_click (or opens the menu if there is none); right-click opens the menu.
The first menu item is shown in bold as the default action. Callbacks run on the tray's
thread, so hand any GUI work to your GUI thread (for tkinter, put it on a queue).
New icons appear in the taskbar's hidden-icons (^) area; people can drag them out.
"""
from __future__ import annotations

import atexit
import ctypes
import sys
import threading
import traceback
from ctypes import wintypes as wt
from typing import Callable, Sequence

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_NULL, WM_DESTROY, WM_CLOSE, WM_CONTEXTMENU = 0x0000, 0x0002, 0x0010, 0x007B
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
WM_TRAY = 0x8000 + 1  # WM_APP + 1
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_USER = 0x4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x80, 0x100
IMAGE_ICON, LR_LOADFROMFILE, SM_CXSMICON, IDI_APPLICATION = 1, 0x10, 49, 32512


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.SetMenuDefaultItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND,
                                  ctypes.c_void_p]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wt.HICON
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE


class SysTray:
    def __init__(self, name: str, icon_path=None, menu: Sequence = (),
                 on_click: Callable[[], object] | None = None, tooltip: str | None = None) -> None:
        self.name = name
        self.tooltip = (tooltip or name)[:127]
        self.icon_path = str(icon_path) if icon_path else None
        self.menu = list(menu)
        self.on_click = on_click
        self.hwnd = None
        self.hicon = None
        self._added = False
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._proc = WNDPROC(self._wndproc)  # keep a reference: Windows calls it later
        self._class = f"SysTray.{name}.{id(self)}"
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    # ------------------------------------------------ public
    def start(self) -> "SysTray":
        threading.Thread(target=self._run, name=f"{self.name} tray", daemon=True).start()
        self._ready.wait(5)
        atexit.register(self.stop)
        return self

    def stop(self) -> None:
        self._remove()
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def notify(self, title: str, text: str) -> None:
        """Show a Windows notification from the tray icon."""
        with self._lock:
            if not self._added:
                return
            nid = self._nid(NIF_INFO)
            nid.szInfo = text[:255]
            nid.szInfoTitle = title[:63]
            nid.dwInfoFlags = NIIF_USER
            nid.hBalloonIcon = self.hicon
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ------------------------------------------------ internals
    def _nid(self, flags: int = 0) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        return nid

    def _add(self) -> None:
        with self._lock:
            nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = self.hicon
            nid.szTip = self.tooltip
            self._added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def _remove(self) -> None:
        with self._lock:
            if self._added:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                self._added = False

    def _load_icon(self):
        if self.icon_path:
            size = user32.GetSystemMetrics(SM_CXSMICON) or 16
            h = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, size, size, LR_LOADFROMFILE)
            if h:
                return h
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _run(self) -> None:
        try:
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = self._class
            user32.RegisterClassW(ctypes.byref(wc))
            # A normal (never shown) window rather than a message-only one, so it receives the
            # "TaskbarCreated" broadcast and can put the icon back if Explorer restarts.
            self.hwnd = user32.CreateWindowExW(0, self._class, self.name, 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if self.hwnd:
                self.hicon = self._load_icon()
                self._add()
        finally:
            self._ready.set()
        if not self.hwnd:
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            event = lparam & 0xFFFF
            if event == WM_LBUTTONUP:
                if self.on_click:
                    self._call(self.on_click)
                else:
                    self._show_menu()
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu()
            return 0
        if msg == self._taskbar_created and msg:
            self._add()
            return 0
        if msg == WM_CLOSE:
            self._remove()
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self) -> None:
        if not self.menu:
            return
        hmenu = user32.CreatePopupMenu()
        try:
            for i, item in enumerate(self.menu, start=1):
                if item is None:
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                else:
                    user32.AppendMenuW(hmenu, MF_STRING, i, item[0])
            if self.menu[0] is not None:
                user32.SetMenuDefaultItem(hmenu, 1, 0)
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)  # so the menu closes when you click elsewhere
            cmd = user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                        pt.x, pt.y, 0, self.hwnd, None)
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(hmenu)
        if cmd and self.menu[cmd - 1] is not None:
            self._call(self.menu[cmd - 1][1])

    @staticmethod
    def _call(fn) -> None:
        try:
            fn()
        except Exception:  # a failing menu action must not take the tray down
            if sys.stderr:
                traceback.print_exc()
