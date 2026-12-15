"""The pop-up: a small always-on-top window at the top centre of the screen that never
takes focus, plus the global hotkey and the Esc-twice stop.

- WS_EX_NOACTIVATE + WM_MOUSEACTIVATE -> MA_NOACTIVATE: clicking it leaves focus on the
  app being driven.
- WDA_EXCLUDEFROMCAPTURE: not in screenshots. The window has no title and no child
  controls (everything is drawn with GDI), and the companion's process is excluded from
  Windows-MCP's element list, so the agent does not see it.
- Stop acts on the click as the low-level mouse hook sees it, so it works even while the
  app the agent is clicking into holds the mouse capture. Buttons sit in a fixed row under
  the header; text updates below never move them.
- Allow, Unmute and Turn on ignore injected clicks: a click counts as a person's only when
  the low-level mouse hook saw its very button-up (same event time) without the injected
  flag. So the agent, whose clicks are all injected, cannot approve its own request or
  open the microphone by clicking the pop-up. Allow and Deny carry the ID of the request
  they were drawn for, so a click never answers a request that replaced it.
- Esc twice is read with Raw Input (RIDEV_INPUTSINK), so it works while another app has
  focus. Injected Esc presses (the agent's own) are ignored.

Runs its message loop on the main thread; other threads call `update()` and `close()`.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x8
WS_EX_TOOLWINDOW = 0x80
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x80000
WM_DESTROY = 0x2
WM_CLOSE = 0x10
WM_PAINT = 0xF
WM_ERASEBKGND = 0x14
WM_TIMER = 0x113
WM_HOTKEY = 0x312
WM_INPUT = 0xFF
WM_LBUTTONDOWN = 0x201
WM_LBUTTONUP = 0x202
WM_MOUSEACTIVATE = 0x21
WM_SETCURSOR = 0x20
WM_DPICHANGED = 0x2E0
WM_DISPLAYCHANGE = 0x7E
WM_SETTINGCHANGE = 0x1A
WM_APP = 0x8000
WM_APP_UPDATE = WM_APP + 1
WM_APP_STOP = WM_APP + 2  # posted by the mouse hook: a click on Stop
MA_NOACTIVATE = 3
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
LWA_ALPHA = 0x2
WDA_EXCLUDEFROMCAPTURE = 0x11
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
RIDEV_INPUTSINK = 0x100
RID_INPUT = 0x10000003
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 1
VK_ESCAPE = 0x1B
IMO_INJECTED = 2  # INPUT_MESSAGE_ORIGIN_ID in winuser.h
DT_LEFT, DT_RIGHT, DT_CENTER, DT_VCENTER, DT_SINGLELINE = 0x0, 0x2, 0x1, 0x4, 0x20
DT_WORDBREAK, DT_CALCRECT, DT_END_ELLIPSIS, DT_NOPREFIX = 0x10, 0x400, 0x8000, 0x800
TRANSPARENT = 1
IDC_HAND = 32649
IDC_ARROW = 32512
MONITOR_DEFAULTTOPRIMARY = 1


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", RECT), ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT), ("dwFlags", wintypes.DWORD),
                ("hwndTarget", wintypes.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD), ("hDevice", wintypes.HANDLE),
                ("wParam", wintypes.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wintypes.USHORT), ("Flags", wintypes.USHORT), ("Reserved", wintypes.USHORT),
                ("VKey", wintypes.USHORT), ("Message", wintypes.UINT), ("ExtraInformation", wintypes.ULONG)]


class RAWINPUTKB(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
LLMHF_INJECTED, LLMHF_LOWER_IL_INJECTED = 0x1, 0x2
WH_MOUSE_LL = 14


class INPUT_MESSAGE_SOURCE(ctypes.Structure):
    _fields_ = [("deviceType", wintypes.DWORD), ("originId", wintypes.DWORD)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD)]


def _proto(fn, res, *args):
    fn.restype = res
    fn.argtypes = list(args)


H, U, W, L = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
_proto(user32.DefWindowProcW, LRESULT, H, U, W, L)
_proto(user32.RegisterClassExW, wintypes.ATOM, ctypes.POINTER(WNDCLASSEXW))
_proto(user32.CreateWindowExW, H, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, H, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_proto(user32.ShowWindow, wintypes.BOOL, H, ctypes.c_int)
_proto(user32.SetWindowPos, wintypes.BOOL, H, H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, U)
_proto(user32.SetLayeredWindowAttributes, wintypes.BOOL, H, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD)
_proto(user32.SetWindowDisplayAffinity, wintypes.BOOL, H, wintypes.DWORD)
_proto(user32.GetWindowDisplayAffinity, wintypes.BOOL, H, ctypes.POINTER(wintypes.DWORD))
_proto(user32.PostMessageW, wintypes.BOOL, H, U, W, L)
_proto(user32.GetMessageW, wintypes.BOOL, ctypes.POINTER(MSG), H, U, U)
_proto(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(MSG))
_proto(user32.DispatchMessageW, LRESULT, ctypes.POINTER(MSG))
_proto(user32.PostQuitMessage, None, ctypes.c_int)
_proto(user32.DestroyWindow, wintypes.BOOL, H)
_proto(user32.BeginPaint, wintypes.HDC, H, ctypes.POINTER(PAINTSTRUCT))
_proto(user32.EndPaint, wintypes.BOOL, H, ctypes.POINTER(PAINTSTRUCT))
_proto(user32.GetClientRect, wintypes.BOOL, H, ctypes.POINTER(RECT))
_proto(user32.InvalidateRect, wintypes.BOOL, H, ctypes.POINTER(RECT), wintypes.BOOL)
_proto(user32.FillRect, ctypes.c_int, wintypes.HDC, ctypes.POINTER(RECT), wintypes.HBRUSH)
_proto(user32.DrawTextW, ctypes.c_int, wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), U)
_proto(user32.RegisterHotKey, wintypes.BOOL, H, ctypes.c_int, U, U)
_proto(user32.UnregisterHotKey, wintypes.BOOL, H, ctypes.c_int)
_proto(user32.SetTimer, ctypes.c_size_t, H, ctypes.c_size_t, U, wintypes.LPVOID)
_proto(user32.GetDpiForWindow, U, H)
_proto(user32.MonitorFromPoint, wintypes.HMONITOR, wintypes.POINT, wintypes.DWORD)
_proto(user32.GetMonitorInfoW, wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
_proto(user32.RegisterRawInputDevices, wintypes.BOOL, ctypes.POINTER(RAWINPUTDEVICE), U, U)
_proto(user32.GetRawInputData, U, wintypes.HANDLE, U, wintypes.LPVOID, ctypes.POINTER(U), U)
_proto(user32.GetCurrentInputMessageSource, wintypes.BOOL, ctypes.POINTER(INPUT_MESSAGE_SOURCE))
_proto(user32.LoadCursorW, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID)
_proto(user32.SetCursor, wintypes.HANDLE, wintypes.HANDLE)
_proto(user32.GetForegroundWindow, H)
_proto(user32.SetWindowsHookExW, wintypes.HHOOK, ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
_proto(user32.CallNextHookEx, LRESULT, wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_proto(user32.UnhookWindowsHookEx, wintypes.BOOL, wintypes.HHOOK)
_proto(user32.SetProcessDpiAwarenessContext, wintypes.BOOL, wintypes.HANDLE)
_proto(user32.GetWindowRect, wintypes.BOOL, H, ctypes.POINTER(RECT))
_proto(user32.GetMessageTime, ctypes.c_long)
_proto(user32.KillTimer, wintypes.BOOL, H, ctypes.c_size_t)
_proto(gdi32.CreateSolidBrush, wintypes.HBRUSH, wintypes.COLORREF)
_proto(gdi32.DeleteObject, wintypes.BOOL, wintypes.HGDIOBJ)
_proto(gdi32.SelectObject, wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ)
_proto(gdi32.SetTextColor, wintypes.COLORREF, wintypes.HDC, wintypes.COLORREF)
_proto(gdi32.SetBkMode, ctypes.c_int, wintypes.HDC, ctypes.c_int)
_proto(gdi32.CreateFontW, wintypes.HFONT, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
       wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR)
_proto(gdi32.CreateCompatibleDC, wintypes.HDC, wintypes.HDC)
_proto(gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, wintypes.HDC, ctypes.c_int, ctypes.c_int)
_proto(gdi32.BitBlt, wintypes.BOOL, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD)
_proto(gdi32.DeleteDC, wintypes.BOOL, wintypes.HDC)
_proto(gdi32.RoundRect, wintypes.BOOL, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, ctypes.c_int)
_proto(gdi32.CreatePen, wintypes.HPEN, ctypes.c_int, ctypes.c_int, wintypes.COLORREF)
_proto(gdi32.Ellipse, wintypes.BOOL, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
_proto(kernel32.GetModuleHandleW, wintypes.HMODULE, wintypes.LPCWSTR)
_proto(dwmapi.DwmSetWindowAttribute, ctypes.c_long, H, wintypes.DWORD, wintypes.LPCVOID, wintypes.DWORD)


def rgb(hex_color: str) -> int:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


BG = rgb("#1f2328")
FG = rgb("#e6edf3")
DIM = rgb("#9198a1")
COLORS = {
    "green": rgb("#3fb950"), "amber": rgb("#d29922"), "red": rgb("#f85149"), "blue": rgb("#4493f8"),
    "grey": rgb("#6e7681"), "fg": FG, "dim": DIM,
}
BUTTON_BG = {"normal": rgb("#30363d"), "danger": rgb("#da3633"), "primary": rgb("#238636"), "muted": rgb("#3d444d")}


@dataclass(frozen=True)
class Button:
    id: str  # allow | deny | mute | unmute | turn_off | turn_on | stop
    label: str
    kind: str = "normal"  # normal | danger | primary
    ref: str = ""  # allow/deny: the ID of the request this button answers


@dataclass(frozen=True)
class View:
    mic: str = ""  # "Listening", "Muted", ...
    mic_color: str = "grey"
    agent: str = ""
    agent_color: str = "grey"
    heard: str = ""
    heard_provisional: bool = False
    detail: str = ""  # current step or final answer
    permission: str = ""  # non-empty while Allow/Deny is shown
    hint: str = ""  # how to stop, while the agent acts
    warning: str = ""  # e.g. the microphone delivers silence
    buttons: tuple[Button, ...] = field(default_factory=tuple)


_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "strg": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}
_KEYS = {"space": 0x20, "leertaste": 0x20, "enter": 0x0D, "tab": 0x09, "pause": 0x13, "insert": 0x2D, "home": 0x24}


def parse_hotkey(text: str) -> tuple[int, int]:
    """"ctrl+alt+space" -> (modifiers, virtual key)."""
    mods, vk = 0, None
    for part in (p.strip().lower() for p in text.split("+")):
        if part in _MODS:
            mods |= _MODS[part]
        elif part in _KEYS:
            vk = _KEYS[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        else:
            raise ValueError(f"unknown key {part!r} in hotkey {text!r}")
    if vk is None:
        raise ValueError(f"hotkey {text!r} has no key")
    return mods, vk


class Overlay:
    def __init__(
        self,
        on_button: Callable[[Button, bool], None],
        on_hotkey: Callable[[], None],
        on_double_esc: Callable[[], None],
        hotkey: str = "ctrl+alt+space",
        accept_injected_esc: bool = False,
        width_dip: int = 560,
    ) -> None:
        self._on_button = on_button
        self._on_hotkey = on_hotkey
        self._on_double_esc = on_double_esc
        self._hotkey = hotkey
        self._accept_injected_esc = accept_injected_esc
        self._width_dip = width_dip
        self._view = View()
        self._lock = threading.Lock()
        self._buttons: list[tuple[RECT, Button]] = []
        self._last_esc = 0.0
        self._esc_down = False
        self.hwnd: int | None = None
        self.hotkey_ok = False
        self._ready = threading.Event()
        self._wndproc = WNDPROC(self._proc)  # keep a reference: the window calls it
        self._fonts: dict[str, int] = {}
        self._dpi = 96
        self.injected_allow_ignored = 0
        # Left-button-ups seen by the low-level mouse hook: event time -> injected. Windows-MCP's
        # clicks, like every SendInput click, carry LLMHF_INJECTED; a person's do not.
        self._mouse_hook = None
        self._hook_proc = HOOKPROC(self._low_level_mouse)
        self._left_ups: dict[int, bool] = {}
        self.clicks_seen = 0  # left-button-ups the hook saw over the pop-up (diagnostics)
        self.clicks_missed = 0  # ...that reached the window but hit no button

    # --- thread-safe API ----------------------------------------------------------------
    def update(self, view: View) -> None:
        with self._lock:
            self._view = view
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_UPDATE, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def wait_ready(self, timeout: float = 10) -> bool:
        return self._ready.wait(timeout)

    def button_screen_rect(self, button_id: str) -> tuple[int, int, int, int] | None:
        """Screen rectangle of a button (for the test scenario's synthetic clicks)."""
        if not self.hwnd:
            return None
        wr = RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(wr))
        for rect, b in list(self._buttons):
            if b.id == button_id:
                return wr.left + rect.left, wr.top + rect.top, wr.left + rect.right, wr.top + rect.bottom
        return None

    def window_rect(self) -> tuple[int, int, int, int]:
        wr = RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(wr))
        return wr.left, wr.top, wr.right, wr.bottom

    def capture_excluded(self) -> bool:
        aff = wintypes.DWORD()
        return bool(self.hwnd and user32.GetWindowDisplayAffinity(self.hwnd, ctypes.byref(aff)) and aff.value == WDA_EXCLUDEFROMCAPTURE)

    # --- main-thread loop ---------------------------------------------------------------
    def run(self) -> None:
        user32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4))  # per-monitor v2
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.lpszClassName = "OwcVoicePopup"
        user32.RegisterClassExW(ctypes.byref(wc))
        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED,
            "OwcVoicePopup", "", WS_POPUP, 0, 0, 10, 10, None, None, hinst, None,
        )
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.hwnd = hwnd
        user32.SetLayeredWindowAttributes(hwnd, 0, 242, LWA_ALPHA)
        if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
            log.warning("could not exclude the pop-up from screen capture")
        corner = ctypes.c_int(2)  # DWMWCP_ROUND (Windows 11)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
        self._dpi = user32.GetDpiForWindow(hwnd) or 96
        self._make_fonts()
        mods, vk = parse_hotkey(self._hotkey)
        self.hotkey_ok = bool(user32.RegisterHotKey(hwnd, 1, mods | MOD_NOREPEAT, vk))
        if not self.hotkey_ok:
            log.warning("hotkey %s is taken by another program", self._hotkey)
        rid = RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
        if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(RAWINPUTDEVICE)):
            log.warning("raw keyboard input unavailable: Esc-twice will not work")
        user32.SetTimer(hwnd, 1, 2000, None)  # keep on top of later topmost windows
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_proc, hinst, 0)
        if not self._mouse_hook:
            log.warning("mouse hook unavailable: Allow will refuse every click (fails safe)")
        self._layout_and_place()
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        self._ready.set()
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None

    # --- drawing ------------------------------------------------------------------------
    def _px(self, dip: float) -> int:
        return int(round(dip * self._dpi / 96))

    def _make_fonts(self) -> None:
        for f in self._fonts.values():
            gdi32.DeleteObject(f)
        mk = lambda pt, weight: gdi32.CreateFontW(-self._px(pt * 96 / 72), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")  # noqa: E731
        self._fonts = {"head": mk(10.5, 600), "body": mk(10, 400), "small": mk(9, 400), "button": mk(9.5, 600)}

    def _measure(self, hdc, text: str, font: str, width: int, max_lines: int) -> int:
        gdi32.SelectObject(hdc, self._fonts[font])
        r = RECT(0, 0, width, 0)
        user32.DrawTextW(hdc, text, -1, ctypes.byref(r), DT_WORDBREAK | DT_CALCRECT | DT_NOPREFIX)
        line = RECT(0, 0, width, 0)
        user32.DrawTextW(hdc, "Ag", -1, ctypes.byref(line), DT_SINGLELINE | DT_CALCRECT)
        return min(r.bottom, (line.bottom - line.top) * max_lines)

    def _rows(self, hdc, view: View, width: int) -> list[tuple[str, str, int, int, str]]:
        """(text, font, color, height, kind) for each row below the header."""
        rows = []
        if view.warning:
            rows.append((view.warning, "body", COLORS["amber"], self._measure(hdc, view.warning, "body", width, 2), "text"))
        if view.heard:
            text = ("… " if view.heard_provisional else "") + "„" + view.heard + "“"
            rows.append((text, "body", DIM if view.heard_provisional else FG, self._measure(hdc, text, "body", width, 2), "text"))
        if view.permission:
            rows.append((view.permission, "body", FG, self._measure(hdc, view.permission, "body", width - self._px(16), 8) + self._px(12), "permission"))
        if view.detail:
            rows.append((view.detail, "small", DIM, self._measure(hdc, view.detail, "small", width, 3), "text"))
        if view.hint:
            rows.append((view.hint, "small", DIM, self._measure(hdc, view.hint, "small", width, 2), "text"))
        return rows

    def _layout_and_place(self) -> None:
        hwnd = self.hwnd
        if not hwnd:
            return
        with self._lock:
            view = self._view
        width = self._px(self._width_dip)
        pad = self._px(12)
        screen_dc = user32.GetDC(hwnd) if hasattr(user32, "GetDC") else None
        hdc = gdi32.CreateCompatibleDC(screen_dc)
        rows = self._rows(hdc, view, width - 2 * pad)
        gdi32.DeleteDC(hdc)
        if screen_dc:
            user32.ReleaseDC(hwnd, screen_dc)
        # Header, the button row, then the text rows (see _paint).
        height = (pad + self._px(22) + self._px(6) + self._px(30) + self._px(8)
                  + sum(r[3] + self._px(6) for r in rows) - (self._px(6) if rows else 0) + pad)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(user32.MonitorFromPoint(wintypes.POINT(0, 0), MONITOR_DEFAULTTOPRIMARY), ctypes.byref(mi))
        work = mi.rcWork
        x = work.left + (work.right - work.left - width) // 2
        y = work.top + self._px(8)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        user32.InvalidateRect(hwnd, None, False)

    def _paint(self, hwnd) -> None:
        ps = PAINTSTRUCT()
        hdc_win = user32.BeginPaint(hwnd, ctypes.byref(ps))
        client = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(client))
        w, h = client.right, client.bottom
        hdc = gdi32.CreateCompatibleDC(hdc_win)
        bmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        old_bmp = gdi32.SelectObject(hdc, bmp)
        with self._lock:
            view = self._view
        brush = gdi32.CreateSolidBrush(BG)
        user32.FillRect(hdc, ctypes.byref(client), brush)
        gdi32.DeleteObject(brush)
        gdi32.SetBkMode(hdc, TRANSPARENT)
        pad = self._px(12)
        inner = w - 2 * pad
        y = pad
        # Header: microphone state on the left, agent state on the right.
        dot = self._px(10)
        self._dot(hdc, pad, y + self._px(6), dot, COLORS.get(view.mic_color, DIM))
        self._text(hdc, view.mic, "head", FG, RECT(pad + dot + self._px(8), y, pad + inner // 2, y + self._px(22)), DT_SINGLELINE | DT_VCENTER)
        self._text(hdc, view.agent, "head", COLORS.get(view.agent_color, DIM),
                   RECT(pad + inner // 2, y, pad + inner, y + self._px(22)), DT_SINGLELINE | DT_VCENTER | DT_RIGHT | DT_END_ELLIPSIS)
        y += self._px(22) + self._px(6)
        # Buttons right under the header, right-aligned, Stop always the rightmost: the rows
        # below grow downwards, so no text update ever moves a button under a pointer.
        self._buttons = []
        bh = self._px(30)
        x = pad + inner
        gdi32.SelectObject(hdc, self._fonts["button"])
        for b in reversed(view.buttons):
            m = RECT(0, 0, 0, 0)
            user32.DrawTextW(hdc, b.label, -1, ctypes.byref(m), DT_SINGLELINE | DT_CALCRECT)
            bw = max(self._px(72), m.right + self._px(24))
            r = RECT(x - bw, y, x, y + bh)
            fill = gdi32.CreateSolidBrush(BUTTON_BG.get(b.kind, BUTTON_BG["normal"]))
            pen = gdi32.CreatePen(0, 1, BUTTON_BG.get(b.kind, BUTTON_BG["normal"]))
            old_b, old_p = gdi32.SelectObject(hdc, fill), gdi32.SelectObject(hdc, pen)
            gdi32.RoundRect(hdc, r.left, r.top, r.right, r.bottom, self._px(8), self._px(8))
            gdi32.SelectObject(hdc, old_b)
            gdi32.SelectObject(hdc, old_p)
            gdi32.DeleteObject(fill)
            gdi32.DeleteObject(pen)
            self._text(hdc, b.label, "button", FG, r, DT_SINGLELINE | DT_VCENTER | DT_CENTER)
            self._buttons.append((r, b))
            x -= bw + self._px(8)
        y += bh + self._px(8)
        for text, font, color, height, kind in self._rows(hdc, view, inner):
            if kind == "permission":
                b = gdi32.CreateSolidBrush(rgb("#3a2d0f"))
                user32.FillRect(hdc, ctypes.byref(RECT(pad, y, pad + inner, y + height)), b)
                gdi32.DeleteObject(b)
                self._text(hdc, text, font, FG, RECT(pad + self._px(8), y + self._px(6), pad + inner - self._px(8), y + height - self._px(6)),
                           DT_WORDBREAK | DT_END_ELLIPSIS)
            else:
                self._text(hdc, text, font, color, RECT(pad, y, pad + inner, y + height), DT_WORDBREAK | DT_END_ELLIPSIS)
            y += height + self._px(6)
        gdi32.BitBlt(hdc_win, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)
        gdi32.SelectObject(hdc, old_bmp)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(hdc)
        user32.EndPaint(hwnd, ctypes.byref(ps))

    def _text(self, hdc, text: str, font: str, color: int, rect: RECT, flags: int) -> None:
        gdi32.SelectObject(hdc, self._fonts[font])
        gdi32.SetTextColor(hdc, color)
        user32.DrawTextW(hdc, text, -1, ctypes.byref(rect), flags | DT_NOPREFIX)

    def _dot(self, hdc, x: int, y: int, size: int, color: int) -> None:
        b, p = gdi32.CreateSolidBrush(color), gdi32.CreatePen(0, 1, color)
        ob, op = gdi32.SelectObject(hdc, b), gdi32.SelectObject(hdc, p)
        gdi32.Ellipse(hdc, x, y, x + size, y + size)
        gdi32.SelectObject(hdc, ob)
        gdi32.SelectObject(hdc, op)
        gdi32.DeleteObject(b)
        gdi32.DeleteObject(p)

    def _button_at(self, lparam: int) -> Button | None:
        x = ctypes.c_short(lparam & 0xFFFF).value
        y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
        for r, b in self._buttons:
            if r.left <= x < r.right and r.top <= y < r.bottom:
                return b
        return None

    # --- window procedure ---------------------------------------------------------------
    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if msg == WM_PAINT:
                self._paint(hwnd)
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_APP_STOP:
                stop = next((b for _, b in self._buttons if b.id == "stop"), None)
                if stop is not None:
                    self._on_button(stop, bool(wparam))
                return 0
            if msg == WM_APP_UPDATE:
                self._layout_and_place()
                return 0
            if msg == WM_LBUTTONUP:
                b = self._button_at(lparam)
                if b is not None and b.id == "stop" and self._mouse_hook:
                    return 0  # the mouse hook already acted on it
                if b is not None:
                    injected = self._click_was_injected(user32.GetMessageTime() & 0xFFFFFFFF)
                    if b.id == "allow" and injected:
                        self.injected_allow_ignored += 1
                        log.warning("ignored an injected click on Allow (only a person may approve)")
                    else:
                        self._on_button(b, injected)
                else:
                    self.clicks_missed += 1
                    log.info("click on the pop-up at (%d,%d) hit no button", lparam & 0xFFFF, (lparam >> 16) & 0xFFFF)
                return 0
            if msg == WM_SETCURSOR:
                pass
            if msg == WM_HOTKEY:
                self._on_hotkey()
                return 0
            if msg == WM_INPUT:
                self._raw_input(lparam)
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            if msg == WM_TIMER:
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                return 0
            if msg == WM_DPICHANGED:
                self._dpi = wparam & 0xFFFF
                self._make_fonts()
                self._layout_and_place()
                return 0
            if msg in (WM_DISPLAYCHANGE, WM_SETTINGCHANGE):
                self._layout_and_place()
            if msg == WM_CLOSE:
                if self._mouse_hook:
                    user32.UnhookWindowsHookEx(self._mouse_hook)
                    self._mouse_hook = None
                user32.UnregisterHotKey(hwnd, 1)
                user32.KillTimer(hwnd, 1)
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("pop-up window procedure failed on message %#x", msg)
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _low_level_mouse(self, code, wparam, lparam):
        if code >= 0 and wparam == WM_LBUTTONUP:
            data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            self._left_ups[data.time] = bool(data.flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))
            if self.hwnd:
                left, top, right, bottom = self.window_rect()
                if left <= data.pt.x < right and top <= data.pt.y < bottom:
                    self.clicks_seen += 1
                    x, y = data.pt.x - left, data.pt.y - top
                    # Stop acts from here, not from the window's own message: while an app
                    # holds the mouse capture (the agent clicking into it) that message goes
                    # to the app, but every click passes this hook.
                    if any(b.id == "stop" and r.left <= x < r.right and r.top <= y < r.bottom for r, b in self._buttons):
                        user32.PostMessageW(self.hwnd, WM_APP_STOP, int(bool(data.flags & LLMHF_INJECTED)), 0)
            while len(self._left_ups) > 16:
                del self._left_ups[next(iter(self._left_ups))]
        return user32.CallNextHookEx(self._mouse_hook, code, wparam, lparam)

    def _click_was_injected(self, event_time: int) -> bool:
        """Whether the button-up being handled came from SendInput. Unknown counts as injected."""
        src = INPUT_MESSAGE_SOURCE()
        if user32.GetCurrentInputMessageSource(ctypes.byref(src)) and src.originId == IMO_INJECTED:
            return True
        # The hook runs on this thread before the message is posted, so the same event is there.
        return self._left_ups.pop(event_time, True)

    def _raw_input(self, lparam) -> None:
        data = RAWINPUTKB()
        size = U(ctypes.sizeof(data))
        if user32.GetRawInputData(wintypes.HANDLE(lparam), RID_INPUT, ctypes.byref(data), ctypes.byref(size),
                                  ctypes.sizeof(RAWINPUTHEADER)) == 0xFFFFFFFF:
            return
        if data.header.dwType != RIM_TYPEKEYBOARD or data.keyboard.VKey != VK_ESCAPE:
            return
        up = bool(data.keyboard.Flags & RI_KEY_BREAK)
        if up:
            self._esc_down = False
            return
        if self._esc_down:
            return  # auto-repeat
        self._esc_down = True
        injected = not data.header.hDevice  # SendInput carries no device
        if injected and not self._accept_injected_esc:
            return
        now = time.monotonic()
        if now - self._last_esc < 0.8:
            self._last_esc = 0.0
            log.info("Esc twice (%s)", "injected" if injected else "keyboard")
            self._on_double_esc()
        else:
            self._last_esc = now


_proto(user32.GetDC, wintypes.HDC, H)
_proto(user32.ReleaseDC, ctypes.c_int, H, wintypes.HDC)
