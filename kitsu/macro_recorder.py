"""Explicit user-toggled mouse-only macro recorder (clicks + scroll wheel, zero keyboard hooks)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
import time

from kitsu import win_tools
from kitsu.memory_db import WorkflowStep

WH_MOUSE_LL = 14
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MOUSEWHEEL = 0x020A
WM_QUIT = 0x0012

LRESULT = ctypes.c_ssize_t


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MouseMacroRecorder:
    """Records mouse clicks and scroll-wheel events ONLY while explicitly started."""

    def __init__(self):
        self.steps: list[WorkflowStep] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._tid: int = 0
        self._running = False
        self._last_ts = time.monotonic()

    @property
    def active(self) -> bool:
        return self._running

    def step_count(self) -> int:
        with self._lock:
            return len(self.steps)

    def start(self) -> None:
        if self._running:
            return
        with self._lock:
            self.steps = []
        self._last_ts = time.monotonic()
        self._running = True
        self._thread = threading.Thread(target=self._run_hook, daemon=True)
        self._thread.start()

    def stop(self) -> list[WorkflowStep]:
        self._running = False
        if self._tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._tid = 0
        with self._lock:
            return list(self.steps)

    def _run_hook(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._tid = kernel32.GetCurrentThreadId()

        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]

        def _proc(nCode, wParam, lParam):
            if nCode >= 0 and self._running:
                if wParam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MOUSEWHEEL):
                    info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    x, y = int(info.pt.x), int(info.pt.y)
                    # Ignore clicks on Kitsu's own top notch bar
                    if y >= 56 or wParam == WM_MOUSEWHEEL:
                        now = time.monotonic()
                        delay = round(min(30.0, max(0.15, now - self._last_ts)), 2)
                        self._last_ts = now
                        title = win_tools.active_window_title()
                        if wParam == WM_LBUTTONDOWN:
                            step = WorkflowStep(x, y, "left", title, delay, 0)
                        elif wParam == WM_RBUTTONDOWN:
                            step = WorkflowStep(x, y, "right", title, delay, 0)
                        else:
                            delta_raw = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                            ticks = int(round(delta_raw / 120.0)) or (-1 if delta_raw < 0 else 1)
                            btn = "scroll_up" if ticks > 0 else "scroll_down"
                            step = WorkflowStep(x, y, btn, title, delay, ticks)
                        with self._lock:
                            self.steps.append(step)
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        cb = HOOKPROC(_proc)
        hook = user32.SetWindowsHookExW(WH_MOUSE_LL, cb, None, 0)
        if not hook:
            self._running = False
            return
        msg = wintypes.MSG()
        try:
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook)
            self._running = False
