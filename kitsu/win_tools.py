"""Windows tool layer for Kitsu (port of src/win_tools.rs)."""
from __future__ import annotations

import base64
import ctypes
import dataclasses
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from . import app_indexer
from . import memory_db

CREATE_NO_WINDOW = 0x08000000

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

LRESULT = ctypes.c_ssize_t

# ---------------------------------------------------------------- dedup
_DEDUP: dict[str, float] = {}
_DEDUP_LOCK = threading.Lock()


def is_duplicate_recent(key: str, cooldown_sec: float) -> bool:
    now = time.monotonic()
    with _DEDUP_LOCK:
        prev = _DEDUP.get(key)
        if prev is not None and now - prev < cooldown_sec:
            return True
        _DEDUP[key] = now
    return False


# ---------------------------------------------------------------- basics
def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass


shell32.ShellExecuteW.argtypes = [
    wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
    wintypes.LPCWSTR, ctypes.c_int,
]
shell32.ShellExecuteW.restype = ctypes.c_void_p


def shell_open(target: str) -> tuple[bool, str]:
    """Returns (ok, error_message). Mirrors Rust Result<(), String>."""
    res = shell32.ShellExecuteW(None, "open", target, None, None, 1)
    code = res or 0
    if code <= 32:
        return False, f"Windows baslatma hatasi (kod {code})"
    return True, ""


def screen_size() -> tuple[int, int]:
    return max(user32.GetSystemMetrics(0), 1), max(user32.GetSystemMetrics(1), 1)


def norm_to_px(x: float, y: float) -> tuple[int, int]:
    sw, sh = screen_size()
    nx = min(max(float(x), 0.0), 1000.0)
    ny = min(max(float(y), 0.0), 1000.0)
    return round(nx / 1000.0 * (sw - 1)), round(ny / 1000.0 * (sh - 1))


# ---------------------------------------------------------------- capture
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]


def capture_screen_rgb():
    """Returns a PIL RGB Image of the primary screen. Raises RuntimeError."""
    from PIL import Image

    w, h = screen_size()
    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise RuntimeError("GetDC basarisiz")
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbm = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
    old = gdi32.SelectObject(hdc_mem, hbm)
    try:
        if not gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, 0x00CC0020):
            try:
                from PIL import ImageGrab
                return ImageGrab.grab().convert("RGB")
            except Exception:
                raise RuntimeError("BitBlt basarisiz")
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc_mem, hbm, 0, h, buf, ctypes.byref(bmi), 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def capture_screen_jpeg_b64(max_width: int = 1280, quality: int = 76) -> tuple[str, int, int]:
    """Returns (b64, original_w, original_h). Raises RuntimeError."""
    from PIL import Image

    img = capture_screen_rgb()
    ow, oh = img.size
    if ow > max_width:
        nh = max(int(oh * (max_width / ow)), 1)
        img = img.resize((max_width, nh), Image.BILINEAR)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=quality)
    return base64.b64encode(out.getvalue()).decode("ascii"), ow, oh


# ---------------------------------------------------------------- SendInput
ULONG_PTR = ctypes.c_size_t

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT


def _send(inputs: list) -> None:
    n = len(inputs)
    if n == 0:
        return
    arr = (INPUT * n)(*inputs)
    user32.SendInput(n, arr, ctypes.sizeof(INPUT))


def _mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
    i = INPUT()
    i.type = INPUT_MOUSE
    i.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _key_input(vk: int, scan: int, flags: int) -> INPUT:
    i = INPUT()
    i.type = INPUT_KEYBOARD
    i.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def mouse_move_px(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def mouse_click_px(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    sw, sh = screen_size()
    ax = int(x * 65535.0 / max(sw - 1, 1))
    ay = int(y * 65535.0 / max(sh - 1, 1))
    if button == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    mouse_move_px(x, y)
    time.sleep(0.03)
    total = max(int(clicks), 1)
    base = MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE
    for i in range(total):
        _send([_mouse_input(ax, ay, 0, base | down), _mouse_input(ax, ay, 0, base | up)])
        if i + 1 < total:
            time.sleep(0.065)


def mouse_scroll(amount: int) -> None:
    _send([_mouse_input(0, 0, int(amount), MOUSEEVENTF_WHEEL)])


def mouse_drag_px(x1: int, y1: int, x2: int, y2: int, duration: float = 0.35) -> None:
    """Smooth left-button drag from (x1, y1) to (x2, y2) in screen pixels."""
    ax1, ay1 = _abs_coords(x1, y1)
    base = MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_MOVE
    _send([_mouse_input(ax1, ay1, 0, base)])
    time.sleep(0.03)
    _send([_mouse_input(ax1, ay1, 0, base | MOUSEEVENTF_LEFTDOWN)])
    steps = max(8, int(duration / 0.02))
    for i in range(1, steps + 1):
        f = i / steps
        cx = int(round(x1 + (x2 - x1) * f))
        cy = int(round(y1 + (y2 - y1) * f))
        ax, ay = _abs_coords(cx, cy)
        _send([_mouse_input(ax, ay, 0, base)])
        time.sleep(duration / steps)
    ax2, ay2 = _abs_coords(x2, y2)
    _send([_mouse_input(ax2, ay2, 0, base | MOUSEEVENTF_LEFTUP)])


_VK_NAMES = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "space": 0x20,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "super": 0x5B, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "f5": 0x74,
}


def vk_from_name(name: str) -> Optional[int]:
    s = (name or "").strip().lower()
    if s in _VK_NAMES:
        return _VK_NAMES[s]
    if len(s) == 1 and s.isascii() and s.isalnum():
        return ord(s.upper())
    return None


def _send_key_vk(vk: int) -> None:
    _send([_key_input(int(vk), 0, 0), _key_input(int(vk), 0, KEYEVENTF_KEYUP)])


def keyboard_press(key: str) -> None:
    vk = vk_from_name(key)
    if vk is None:
        return
    _send([_key_input(vk, 0, 0), _key_input(vk, 0, KEYEVENTF_KEYUP)])


def keyboard_hotkey(keys: list[str]) -> None:
    vks = [v for v in (vk_from_name(k) for k in keys) if v is not None]
    if not vks:
        return
    seq = [_key_input(v, 0, 0) for v in vks]
    seq += [_key_input(v, 0, KEYEVENTF_KEYUP) for v in reversed(vks)]
    _send(seq)


def keyboard_type_unicode(text: str) -> None:
    for ch in text:
        if ch == "\n":
            keyboard_press("enter")
            continue
        if ch == "\t":
            keyboard_press("tab")
            continue
        raw = ch.encode("utf-16-le")
        for k in range(0, len(raw), 2):
            code = int.from_bytes(raw[k:k + 2], "little")
            _send([
                _key_input(0, code, KEYEVENTF_UNICODE),
                _key_input(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
            ])
        time.sleep(0.008)


# ---------------------------------------------------------------- windows
@dataclasses.dataclass
class WinInfo:
    hwnd: int
    pid: int
    class_name: str
    title: str
    active: bool
    rect: list  # [left, top, right, bottom]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

SW_MAXIMIZE, SW_MINIMIZE, SW_RESTORE = 3, 6, 9
WM_CLOSE = 0x0010

_HIDDEN_TITLES = {"Kitsu", "KitsuToast"}


def enum_windows() -> list[WinInfo]:
    fg = user32.GetForegroundWindow()
    out: list[WinInfo] = []

    def cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if not title or title in _HIDDEN_TITLES:
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if (r.right - r.left) < 60 or (r.bottom - r.top) < 40:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append(WinInfo(
                hwnd=hwnd or 0, pid=pid.value, class_name=cls.value, title=title,
                active=(hwnd == fg), rect=[r.left, r.top, r.right, r.bottom],
            ))
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def active_window_title() -> str:
    for w in enum_windows():
        if w.active:
            return w.title
    return "Masaustu"


def _hwnd(h: int):
    return wintypes.HWND(h)


# ---------------------------------------------------------------- paths / files
def _known_dir(name: str) -> Path:
    home = Path.home()
    p = home / name
    return p


def resolve_path(raw: str) -> Path:
    t = (raw or "").strip().strip('"').strip("'")
    low = t.lower()
    home = Path.home()
    desktop = _known_dir("Desktop")
    downloads = _known_dir("Downloads")
    documents = _known_dir("Documents")
    aliases = [
        ("desktop", desktop), ("masaustu", desktop), ("masa\u00fcst\u00fc", desktop),
        ("downloads", downloads), ("indirilenler", downloads),
        ("documents", documents), ("belgeler", documents), ("home", home),
    ]
    for k, base in aliases:
        if low == k:
            return base
        if low.startswith(k + "\\") or low.startswith(k + "/"):
            return base / t[len(k) + 1:]
    return Path(t)


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def send_to_recycle_bin(path) -> bool:
    FO_DELETE = 0x0003
    flags = 0x0040 | 0x0010 | 0x0004 | 0x0400  # ALLOWUNDO|NOCONFIRMATION|SILENT|NOERRORUI
    # pFrom must be double-null terminated; ctypes adds one null, we add another.
    buf = ctypes.create_unicode_buffer(str(path) + "\0\0")
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
    op.pTo = None
    op.fFlags = flags
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    res = shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


# ---------------------------------------------------------------- system info
def get_default_apps_json() -> dict:
    import winreg

    keys = [
        ("default_browser_https", r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"),
        ("default_pdf", r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.pdf\UserChoice"),
        ("default_mp3", r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp3\UserChoice"),
        ("default_mp4", r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp4\UserChoice"),
    ]
    out: dict[str, str] = {}
    for label, sub in keys:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                val, _ = winreg.QueryValueEx(k, "ProgId")
                out[label] = str(val)
        except OSError:
            pass
    return out


def _run_hidden(args, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, creationflags=CREATE_NO_WINDOW, capture_output=True, **kw)


def _spawn_hidden(args, **kw):
    return subprocess.Popen(args, creationflags=CREATE_NO_WINDOW, **kw)


def get_detailed_system_info_json() -> dict:
    import psutil

    psutil.cpu_percent(None)
    time.sleep(0.12)
    cpu = psutil.cpu_percent(None)
    vm = psutil.virtual_memory()
    sw, sh = screen_size()
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))

    disks = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts.lower():
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        disks.append({
            "drive": part.mountpoint,
            "free_gb": round(u.free / 1073741824.0 * 10.0) / 10.0,
            "total_gb": round(u.total / 1073741824.0 * 10.0) / 10.0,
        })

    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            mi = p.info.get("memory_info")
            procs.append((mi.rss if mi else 0, p.info.get("name") or "", p.info["pid"]))
        except Exception:
            continue
    procs.sort(key=lambda t: t[0], reverse=True)
    top_ram = [
        {"name": n, "pid": pid, "ram_mb": round(m / 1048576.0)} for m, n, pid in procs[:5]
    ]

    gpu = None
    try:
        r = _run_hidden([
            "nvidia-smi",
            "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ], timeout=5)
        if r.returncode == 0:
            line = r.stdout.decode("utf-8", "replace").splitlines()[0]
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 5:
                gpu = {
                    "name": parts[0], "util_pct": parts[1], "vram_used_mb": parts[2],
                    "vram_total_mb": parts[3], "temp_c": parts[4],
                }
    except Exception:
        gpu = None

    return {
        "screen": f"{sw}x{sh}",
        "mouse_px": [pt.x, pt.y],
        "active_window": active_window_title(),
        "cpu_percent": round(cpu * 10.0) / 10.0,
        "ram_used_gb": round(vm.used / 1073741824.0 * 100.0) / 100.0,
        "ram_total_gb": round(vm.total / 1073741824.0 * 100.0) / 100.0,
        "gpu": gpu,
        "disks": disks,
        "top_ram": top_ram,
    }


# ---------------------------------------------------------------- app launch
def _field(obj: Any, name: str, default: str = "") -> Any:
    if isinstance(obj, dict):
        v = obj.get(name, default)
    else:
        v = getattr(obj, name, default)
    return default if v is None else v


def _launch_appsfolder(app_id: str) -> None:
    try:
        _spawn_hidden(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
    except Exception:
        pass


def smart_open_app(target: str) -> str:
    t = (target or "").strip().strip('"').strip("'")
    if not t:
        return "Hata: target bos."
    if os.path.exists(t):
        ok, err = shell_open(t)
        return f"Acildi: {t}" if ok else err
    app = app_indexer.find_best_app(t, True)
    if app:
        name = _field(app, "name")
        exe = str(_field(app, "exe"))
        launch = str(_field(app, "launch"))
        app_id = str(_field(app, "app_id"))
        is_uwp = "windowsapps" in exe.lower()
        if is_uwp and app_id:
            _launch_appsfolder(app_id)
            return f"Windows uygulamasi acildi: {name}"
        if launch and os.path.exists(launch) and shell_open(launch)[0]:
            return f"Yerel uygulama acildi: {name}"
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen([exe], cwd=str(Path(exe).parent))
                return f"Yerel EXE acildi: {name}"
            except Exception:
                pass
            if shell_open(exe)[0]:
                return f"Yerel uygulama acildi: {name}"
        if app_id:
            _launch_appsfolder(app_id)
            return f"Windows uygulamasi acildi: {name}"
    ok, err = shell_open(t)
    return f"Acildi: {t}" if ok else f"Uygulama acilamadi ({t}): {err}"


def play_youtube(query: str) -> str:
    q = (query or "").strip()
    if not q:
        return "Hata: YouTube sorgusu bos."
    enc = urllib.parse.quote(q, safe="")
    search_url = f"https://www.youtube.com/results?search_query={enc}"
    watch_url = search_url
    try:
        import requests

        resp = requests.get(
            search_url, timeout=6,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        m = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', resp.text)
        if m:
            watch_url = f"https://www.youtube.com/watch?v={m.group(1)}"
    except Exception:
        pass
    shell_open(watch_url)
    return f"YouTube varsayilan tarayicida acildi: {q} ({watch_url})"


def find_ui_element_center(query: str) -> Optional[tuple[int, int, str]]:
    clean = (query or "").replace("'", " ").strip()
    if not clean:
        return None
    ps = r"""
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        $q = '__Q__'.ToLower()
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        $cond = [System.Windows.Automation.Condition]::TrueCondition
        $hit = $null
        function Search-Tree($el, $depth) {
            if ($depth -gt 5 -or $script:hit -ne $null) { return }
            try {
                $name = $el.Current.Name
                if ($name -and $name.ToLower().Contains($q)) {
                    $r = $el.Current.BoundingRectangle
                    if ($r.Width -gt 2 -and $r.Height -gt 2 -and -not [double]::IsInfinity($r.Left)) {
                        $cx = [int]($r.Left + $r.Width / 2)
                        $cy = [int]($r.Top + $r.Height / 2)
                        $script:hit = "$cx|$cy|$name"
                        return
                    }
                }
                $children = $el.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
                $n = [Math]::Min($children.Count, 80)
                for ($i = 0; $i -lt $n; $i++) {
                    Search-Tree $children[$i] ($depth + 1)
                    if ($script:hit -ne $null) { return }
                }
            } catch {}
        }
        $fg = [System.Windows.Automation.AutomationElement]::FocusedElement
        if ($fg) { Search-Tree $fg 0 }
        if ($hit -eq $null) { Search-Tree $root 0 }
        if ($hit) { Write-Output $hit }
    """.replace("__Q__", clean)
    try:
        r = _run_hidden(["powershell", "-NoProfile", "-Command", ps], timeout=60)
    except Exception:
        return None
    txt = r.stdout.decode("utf-8", "replace").strip()
    parts = txt.split("|", 2)
    if len(parts) == 3:
        try:
            return int(parts[0]), int(parts[1]), parts[2]
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------- discord
def ensure_discord_focused() -> Optional[WinInfo]:
    def find_dc():
        for w in enum_windows():
            l = w.title.lower()
            if "discord" in l and "firefox" not in l and "chrome" not in l:
                return w
        return None

    win = find_dc()
    if win is None:
        smart_open_app("Discord")
        for _ in range(14):
            time.sleep(0.45)
            win = find_dc()
            if win is not None:
                break
    if win is None:
        return None
    h = _hwnd(win.hwnd)
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    user32.SetForegroundWindow(h)
    time.sleep(0.42)
    return win


def discord_action(args: dict) -> str:
    w = ensure_discord_focused()
    if w is None:
        return "Masaustu Discord penceresi bulunamadi."
    act = str(args.get("action") or "join_voice").lower()

    def strip_p(k: str) -> str:
        v = args.get(k)
        v = v.strip() if isinstance(v, str) else ""
        return v.lstrip("#@*!").strip()

    srv, vch, tch, frn = strip_p("server"), strip_p("voice_channel"), strip_p("channel"), strip_p("friend")
    msg = args.get("message")
    msg = msg.strip() if isinstance(msg, str) else ""

    if act == "toggle_mute":
        keyboard_hotkey(["ctrl", "shift", "m"])
        return "Discord mikrofon sessize alma/acma uygulandi."

    def quick_switch(q: str) -> None:
        keyboard_hotkey(["ctrl", "k"])
        time.sleep(0.36)
        keyboard_hotkey(["ctrl", "a"])
        keyboard_type_unicode(q)
        time.sleep(0.55)
        keyboard_press("enter")
        time.sleep(0.6)

    def focus_chat_box() -> None:
        l, _t, r, b = w.rect
        mouse_click_px(l + int((r - l) * 0.55), b - 38, "left", 1)
        time.sleep(0.18)

    if act == "send_dm":
        if not frn:
            return "Hata: Arkadas adi belirtilmedi."
        quick_switch(f"@{frn}")
        if msg:
            focus_chat_box()
            keyboard_type_unicode(msg)
            time.sleep(0.12)
            keyboard_press("enter")
            return f"Discord'da '{frn}' kisisine mesaj gonderildi."
        return f"Discord'da '{frn}' sohbeti acildi."
    if act == "send_channel_message":
        if srv:
            quick_switch(f"*{srv}")
        if tch:
            quick_switch(f"#{tch}")
        if msg:
            focus_chat_box()
            keyboard_type_unicode(msg)
            time.sleep(0.12)
            keyboard_press("enter")
            return f"Discord sohbetine yazildi: {msg}"
        return f"Discord kanali acildi: {tch if tch else srv}"
    if act == "open_server":
        if srv:
            quick_switch(f"*{srv}")
            return f"Discord '{srv}' sunucusu acildi."
        return "Discord one getirildi."
    if act == "leave_voice":
        hit = find_ui_element_center("Disconnect") or find_ui_element_center("Kes")
        if hit:
            mouse_click_px(hit[0], hit[1], "left", 1)
            return "Discord sesli sohbetten cikildi."
        return "Discord'da baglantiyi kes butonu bulunamadi."
    if srv:
        quick_switch(f"*{srv}")
    if vch:
        quick_switch(f"!{vch}")
        return f"Discord '{vch}' sesli kanalina katilindi."
    quick_switch("!")
    return "Discord sesli sohbetine katilma komutu uygulandi."


# ---------------------------------------------------------------- dispatcher
def _jsonable(o: Any) -> Any:
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return dataclasses.asdict(o)
    if hasattr(o, "_asdict"):
        return o._asdict()
    if hasattr(o, "__dict__"):
        return dict(vars(o))
    return str(o)


def _compact(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), default=_jsonable)


def _s(args: dict, key: str, default: str = "") -> str:
    v = args.get(key)
    return v if isinstance(v, str) else default


def _num(args: dict, key: str, default: float) -> float:
    v = args.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return default
    return float(v)


def _rm_err(e: Exception) -> str:
    return str(e)


def _execute_inner(name: str, args: dict) -> tuple[str, Optional[str]]:
    if name == "open_app":
        t = _s(args, "target")
        if is_duplicate_recent(f"open_app:{t.lower()}", 5.0):
            return f"Uygulama zaten az once acildi: {t}", None
        return smart_open_app(t), None

    if name == "discord_action":
        key = "discord:" + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        if is_duplicate_recent(key, 4.0):
            return "Bu Discord islemi zaten az once yapildi.", None
        return discord_action(args), None

    if name == "play_youtube":
        q = _s(args, "query")
        if is_duplicate_recent(f"yt:{q.lower()}", 5.0):
            return f"YouTube zaten az once acildi: {q}", None
        return play_youtube(q), None

    if name == "web_search":
        q = _s(args, "query")
        site = _s(args, "site", "google")
        enc = urllib.parse.quote(q, safe="")
        urls = {
            "youtube": f"https://www.youtube.com/results?search_query={enc}",
            "wikipedia": f"https://tr.wikipedia.org/w/index.php?search={enc}",
            "maps": f"https://www.google.com/maps/search/{enc}",
            "spotify": f"https://open.spotify.com/search/{enc}",
        }
        shell_open(urls.get(site, f"https://www.google.com/search?q={enc}"))
        return f"Varsayilan tarayicida arama acildi ({site}): {q}", None

    if name == "find_and_click":
        q = _s(args, "query")
        act = _s(args, "action", "move")
        hit = find_ui_element_center(q)
        if not hit:
            return f"Ekranda '{q}' bulunamadi.", None
        cx, cy, matched = hit
        if act == "click":
            mouse_click_px(cx, cy, "left", 1)
            return f"'{matched}' uzerine tiklandi ({cx}, {cy}).", None
        if act == "double_click":
            mouse_click_px(cx, cy, "left", 2)
            return f"'{matched}' cift tiklanarak acildi ({cx}, {cy}).", None
        if act == "right_click":
            mouse_click_px(cx, cy, "right", 1)
            return f"'{matched}' sag tiklandi ({cx}, {cy}).", None
        mouse_move_px(cx, cy)
        return f"Fare '{matched}' uzerine getirildi ({cx}, {cy}).", None

    if name == "capture_screen":
        try:
            b64, w, h = capture_screen_jpeg_b64(1280, 76)
            return f"Ekran goruntusu alindi ({w}x{h}).", b64
        except Exception as e:
            return f"Ekran goruntusu hatasi: {e}", None

    if name == "save_screenshot":
        p = resolve_path(_s(args, "path", "Desktop"))
        try:
            if p.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                p.mkdir(parents=True, exist_ok=True)
                p = p / f"ekran_goruntusu_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
            fmt = "JPEG" if p.suffix.lower() in (".jpg", ".jpeg") else "PNG"
            capture_screen_rgb().save(str(p), format=fmt)
            return f"Ekran goruntusu kaydedildi: {p}", None
        except Exception as e:
            return f"Ekran kaydetme hatasi: {e}", None

    if name == "inspect_ui_elements":
        from kitsu import ui_tars_operator
        wt = _s(args, "window_title") or _s(args, "app_title")
        lim = int(_num(args, "max_items", 50))
        els = ui_tars_operator.inspect_ui_elements(wt, max_items=lim)
        return _compact(els), None

    if name == "read_screen_text":
        from kitsu import ui_tars_operator
        wt = _s(args, "window_title") or _s(args, "app_title")
        return ui_tars_operator.read_screen_text(wt), None

    if name == "mouse_drag":
        x1, y1 = int(_num(args, "x1", 0)), int(_num(args, "y1", 0))
        x2, y2 = int(_num(args, "x2", 0)), int(_num(args, "y2", 0))
        mouse_drag_px(x1, y1, x2, y2)
        return f"Fare suruklendi: ({x1},{y1}) -> ({x2},{y2}).", None

    if name == "write_in_app":
        txt = _s(args, "text") or _s(args, "code") or _s(args, "content")
        app_t = _s(args, "app_title") or _s(args, "window") or _s(args, "target")
        nf = bool(args.get("new_file", False))
        sv = bool(args.get("save", False))
        ent = bool(args.get("press_enter", False))
        return write_in_app(txt, app_t, new_file=nf, save=sv, press_enter=ent), None

    if name == "system_control":
        act = _s(args, "action")
        st = int(_num(args, "steps", 5))
        return system_control(act, st), None

    if name == "open_file":
        raw = _s(args, "path") or _s(args, "name") or _s(args, "target")
        p = resolve_path(raw) if raw else None
        if p is not None and p.exists():
            if is_duplicate_recent(f"open_file:{str(p).lower()}", 4.0):
                return f"Zaten az once acildi: {p.name}", None
            if p.is_dir():
                subprocess.Popen(["explorer.exe", str(p)])
            else:
                ok, err = shell_open(str(p))
                if not ok:
                    return f"Acilamadi ({p.name}): {err}", None
            return f"Acildi: {p.name}", None
        # Fuzzy search on Desktop if exact path wasn't given
        hit = find_desktop_item(raw)
        if hit is not None:
            if is_duplicate_recent(f"open_file:{str(hit).lower()}", 4.0):
                return f"Zaten az once acildi: {hit.name}", None
            if hit.is_dir():
                subprocess.Popen(["explorer.exe", str(hit)])
            else:
                ok, err = shell_open(str(hit))
                if not ok:
                    return f"Acilamadi ({hit.name}): {err}", None
            return f"Masaustunden acildi: {hit.name}", None
        return f"Dosya bulunamadi: {raw}", None

    if name == "open_folder":
        p = resolve_path(_s(args, "path", "Desktop"))
        if is_duplicate_recent(f"open_folder:{str(p).lower()}", 5.0):
            return f"Klasor zaten az once acildi: {p}", None
        if p.exists():
            try:
                subprocess.Popen(["explorer.exe", str(p)])
            except Exception:
                pass
            return f"Klasor acildi: {p}", None
        return f"Klasor bulunamadi: {p}", None

    if name == "close_folder":
        q = _s(args, "title").lower()
        closed = 0
        for w in enum_windows():
            if w.class_name == "CabinetWClass" and (not q or q in w.title.lower()):
                user32.PostMessageW(_hwnd(w.hwnd), WM_CLOSE, 0, 0)
                closed += 1
        return f"{closed} klasor penceresi kapatildi.", None

    if name == "create_folder":
        p = resolve_path(_s(args, "path"))
        try:
            p.mkdir(parents=True, exist_ok=True)
            return f"Klasor olusturuldu: {p}", None
        except Exception as e:
            return f"Klasor olusturma hatasi: {e}", None

    if name == "delete_path":
        p = resolve_path(_s(args, "path"))
        perm = args.get("permanent") is True
        if not p.exists():
            return f"Yol bulunamadi: {p}", None
        if not perm:
            if send_to_recycle_bin(p):
                return f"Geri Donusum Kutusu'na gonderildi: {p}", None
            return "Silme islemi basarisiz.", None
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            return f"Kalici silindi: {p}", None
        except Exception as e:
            return f"Silme hatasi: {e}", None

    if name == "list_directory":
        p = resolve_path(_s(args, "path", "Desktop"))
        try:
            items = []
            with os.scandir(p) as it:
                for e in it:
                    items.append(e.name)
                    if len(items) >= 80:
                        break
            return _compact({"path": str(p), "items": items}), None
        except Exception as e:
            return f"Klasor okuma hatasi: {e}", None

    if name == "read_file_text":
        p = resolve_path(_s(args, "path"))
        try:
            with open(p, "r", encoding="utf-8") as f:
                return f.read()[:6000], None
        except Exception as e:
            return f"Dosya okuma hatasi: {e}", None

    if name == "write_file_text":
        p = resolve_path(_s(args, "path"))
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(_s(args, "content"))
            return f"Dosyaya yazildi: {p}", None
        except Exception as e:
            return f"Dosya yazma hatasi: {e}", None

    if name == "list_windows":
        wins = [
            {"title": w.title, "pid": w.pid, "active": w.active}
            for w in enum_windows()[:25]
        ]
        return _compact(wins), None

    if name == "window_action":
        q = _s(args, "title").lower()
        act = _s(args, "action", "focus")
        for w in enum_windows():
            if q in w.title.lower():
                h = _hwnd(w.hwnd)
                if act == "close":
                    user32.PostMessageW(h, WM_CLOSE, 0, 0)
                elif act == "minimize":
                    user32.ShowWindow(h, SW_MINIMIZE)
                elif act == "maximize":
                    user32.ShowWindow(h, SW_MAXIMIZE)
                elif act == "restore":
                    user32.ShowWindow(h, SW_RESTORE)
                else:
                    if user32.IsIconic(h):
                        user32.ShowWindow(h, SW_RESTORE)
                    user32.SetForegroundWindow(h)
                return f"Pencere ({act}): {w.title}", None
        return f"'{q}' penceresi bulunamadi.", None

    if name == "list_processes":
        import psutil

        sort_by = _s(args, "sort_by", "memory")
        limit = int(min(max(_num(args, "limit", 15), 1), 60))
        plist = list(psutil.process_iter(["pid", "name", "memory_info"]))
        if sort_by == "cpu":
            for p in plist:
                try:
                    p.cpu_percent(None)
                except Exception:
                    pass
            time.sleep(0.25)
        rows = []
        for p in plist:
            try:
                mi = p.info.get("memory_info")
                cpu = p.cpu_percent(None) if sort_by == "cpu" else 0.0
                rows.append((mi.rss if mi else 0, cpu, p.info.get("name") or "", p.info["pid"]))
            except Exception:
                continue
        if sort_by == "cpu":
            rows.sort(key=lambda r: r[1], reverse=True)
        else:
            rows.sort(key=lambda r: r[0], reverse=True)
        out = [
            {"pid": pid, "name": n, "ram_mb": round(m / 1048576.0), "cpu": round(c)}
            for m, c, n, pid in rows[:limit]
        ]
        return _compact(out), None

    if name == "kill_process":
        import psutil

        t = _s(args, "target").strip()
        killed = 0
        if t.isdigit():
            try:
                psutil.Process(int(t)).kill()
                killed += 1
            except Exception:
                pass
        else:
            low = t.lower()
            for p in psutil.process_iter(["name"]):
                try:
                    if low in (p.info.get("name") or "").lower():
                        p.kill()
                        killed += 1
                except Exception:
                    continue
        return f"{killed} surec sonlandirildi ({t}).", None

    if name == "list_installed_apps":
        f = _s(args, "filter_name")
        lim = int(_num(args, "limit", 50))
        apps = memory_db.query_installed_apps(f, lim)
        try:
            return _compact(list(apps)), None
        except Exception:
            return "[]", None

    if name == "get_default_apps":
        return _compact(get_default_apps_json()), None
    if name == "get_system_info":
        return _compact(get_detailed_system_info_json()), None

    if name == "mouse_move":
        px, py = norm_to_px(_num(args, "x", 500.0), _num(args, "y", 500.0))
        mouse_move_px(px, py)
        return f"Fare ({px}, {py}) konumuna tasindi.", None

    if name == "mouse_click":
        px, py = norm_to_px(_num(args, "x", 500.0), _num(args, "y", 500.0))
        mouse_click_px(px, py, _s(args, "button", "left"), int(_num(args, "clicks", 1)))
        return f"Fare ({px}, {py}) tiklandi.", None

    if name == "mouse_scroll":
        amt = int(_num(args, "amount", -360))
        mouse_scroll(amt)
        return f"Fare {amt} kaydirildi.", None

    if name == "keyboard_type":
        keyboard_type_unicode(_s(args, "text"))
        if args.get("press_enter") is True:
            keyboard_press("enter")
        return "Metin yazildi.", None

    if name == "keyboard_press":
        k = _s(args, "key", "enter")
        keyboard_press(k)
        return f"Tusa basildi: {k}", None

    if name == "keyboard_hotkey":
        keys = args.get("keys")
        keys = [k for k in keys if isinstance(k, str)] if isinstance(keys, list) else []
        keyboard_hotkey(keys)
        return f"Kisayol: {'+'.join(keys)}", None

    if name == "run_powershell":
        cmd = _s(args, "command")
        full = f"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {cmd}"
        try:
            r = _run_hidden(["powershell", "-NoProfile", "-Command", full], timeout=120)
            out = r.stdout.decode("utf-8", "replace").strip()
            err = r.stderr.decode("utf-8", "replace").strip()
            combined = out if not err else f"{out}\nERR: {err}"
            return combined[:3000], None
        except Exception as e:
            return f"PowerShell hatasi: {e}", None

    if name == "clipboard_get":
        try:
            import pyperclip

            t = pyperclip.paste()
            return (t if t else "(pano bos)"), None
        except Exception:
            return "(pano bos)", None

    if name == "clipboard_set":
        try:
            import pyperclip

            pyperclip.copy(_s(args, "text"))
        except Exception:
            pass
        return "Panoya kopyalandi.", None

    if name == "query_memory":
        return memory_db.query_memory_summary(_s(args, "topic", "all"), _s(args, "search")), None

    if name == "learn_fact":
        content = _s(args, "content")
        memory_db.save_learned_memory(_s(args, "category", "tercih"), content)
        return f"Kalici hafizaya ogrenildi: {content}", None

    if name == "create_skill":
        sname = _s(args, "name")
        desc = _s(args, "description", sname)
        steps = args.get("steps")
        if steps is None:
            steps = []
        memory_db.save_custom_skill(sname, desc, steps)
        return f"Yeni beceri kaydedildi: {sname}", None

    if name == "run_skill":
        sname = _s(args, "name")
        got = memory_db.get_custom_skill(sname)
        if got:
            n, steps = got
            logs = []
            if isinstance(steps, list):
                for st in steps:
                    if not isinstance(st, dict):
                        continue
                    tn = st.get("name") if isinstance(st.get("name"), str) else ""
                    ta = st.get("arguments") if isinstance(st.get("arguments"), dict) else {}
                    if tn and tn != "run_skill":
                        r, _ = execute_tool(tn, ta)
                        logs.append(r)
            return f"'{n}' becerisi calistirildi: {' | '.join(logs)}", None
        return f"'{sname}' becerisi bulunamadi.", None

    if name == "replay_workflow":
        wname = _s(args, "name")
        repeat = max(1, min(int(_num(args, "repeat", 1)), 200))
        got = memory_db.get_workflow(wname)
        if got:
            n, steps = got
            ran = replay_workflow_steps(steps, repeat=repeat)
            return f"'{n}' makrosu ({len(steps)} adim x {ran} tur) uygulandi.", None
        return f"'{wname}' makrosu bulunamadi.", None

    if name == "wait":
        sec = min(max(_num(args, "seconds", 1.0), 0.1), 30.0)
        time.sleep(sec)
        return f"{sec:.1f} sn beklendi.", None

    if name == "browser_action":
        from kitsu import operators
        res = operators.browser_action(
            action=_s(args, "action", "open"),
            url=_s(args, "url", ""),
            text=_s(args, "text", ""),
            value=_s(args, "value", ""),
            port=int(_num(args, "port", 9222)),
        )
        return res, None

    if name == "terminal_run":
        from kitsu import operators
        res = operators.terminal_run(
            command=_s(args, "command", ""),
            cwd=_s(args, "cwd", ""),
            timeout=int(_num(args, "timeout", 45)),
        )
        return res, None

    if name == "adb_action":
        from kitsu import operators
        res = operators.adb_action(
            action=_s(args, "action", "devices"),
            target=_s(args, "target", ""),
            x=int(_num(args, "x", 0)),
            y=int(_num(args, "y", 0)),
            x2=int(_num(args, "x2", 0)),
            y2=int(_num(args, "y2", 0)),
            text=_s(args, "text", ""),
            device=_s(args, "device", ""),
        )
        return res, None

    if name == "mcp_list_tools":
        from kitsu import mcp_client
        return mcp_client.list_mcp_tools(_s(args, "server", "")), None

    if name == "mcp_call_tool":
        from kitsu import mcp_client
        return mcp_client.call_mcp_tool(
            _s(args, "server", ""),
            _s(args, "tool", ""),
            args.get("arguments") if isinstance(args.get("arguments"), dict) else {},
        ), None

    if name == "list_sessions":
        lim = int(_num(args, "limit", 12))
        return _compact(memory_db.list_agent_sessions(lim)), None

    if name == "replay_session":
        from kitsu import gui_agent
        q = _s(args, "query", "") or _s(args, "id", "")
        return gui_agent.replay_agent_session(q), None

    if name == "observe_ui":
        from kitsu import som_engine
        return som_engine.observe_ui(_s(args, "query", ""), _s(args, "window_title", "")), None

    if name == "act_ui":
        from kitsu import som_engine
        return som_engine.act_ui(
            _s(args, "instruction", ""),
            _s(args, "window_title", ""),
            bool(args.get("background", False)),
        ), None

    if name == "extract_structured":
        from kitsu import som_engine
        flds = args.get("fields") if isinstance(args.get("fields"), list) else None
        return som_engine.extract_structured(_s(args, "window_title", ""), flds), None

    if name == "background_uia_action":
        from kitsu import som_engine
        return som_engine.background_uia_action(
            _s(args, "window_title", ""),
            _s(args, "element_name", ""),
            _s(args, "action", "invoke"),
            _s(args, "value", ""),
        ), None

    if name == "str_replace_editor":
        from kitsu import workspace_tools
        return workspace_tools.str_replace_editor(
            command=_s(args, "command", "view"),
            path=_s(args, "path", ""),
            old_str=_s(args, "old_str", ""),
            new_str=_s(args, "new_str", ""),
            start_line=int(_num(args, "start_line", 1)),
            end_line=int(_num(args, "end_line", 120)),
            insert_line=int(_num(args, "insert_line", 1)),
        ), None

    if name == "document_read":
        from kitsu import workspace_tools
        return workspace_tools.document_read(_s(args, "path", "")), None

    if name == "document_create":
        from kitsu import workspace_tools
        return workspace_tools.document_create(
            _s(args, "path", ""),
            _s(args, "content", ""),
            _s(args, "title", ""),
        ), None

    if name == "schedule_task":
        from kitsu import workspace_tools
        return workspace_tools.schedule_task(
            label=_s(args, "label", ""),
            prompt=_s(args, "prompt", ""),
            delay_minutes=_num(args, "delay_minutes", 0.0),
            at_hhmm=_s(args, "at_hhmm", ""),
            interval_minutes=_num(args, "interval_minutes", 0.0),
        ), None

    if name == "list_scheduled_tasks":
        return _compact(memory_db.list_scheduled_tasks()), None

    if name == "cancel_scheduled_task":
        ok = memory_db.cancel_scheduled_task(int(_num(args, "id", 0)))
        return ("Zamanlanmis gorev iptal edildi." if ok else "Gorev bulunamadi."), None

    return f"Bilinmeyen arac: {name}", None


def replay_workflow_steps(steps: list, repeat: int = 1, stop_event=None) -> int:
    """Replay recorded mouse click & scroll steps. Press ESC or set stop_event to abort immediately."""
    u32 = ctypes.windll.user32
    loops = 0
    infinite = repeat <= 0
    while infinite or loops < repeat:
        if stop_event is not None and stop_event.is_set():
            break
        if (u32.GetAsyncKeyState(0x1B) & 0x8000) != 0:
            break
        for st in steps:
            if stop_event is not None and stop_event.is_set():
                return loops
            if (u32.GetAsyncKeyState(0x1B) & 0x8000) != 0:
                return loops
            x = int(_field(st, "x_px", 0))
            y = int(_field(st, "y_px", 0))
            btn = str(_field(st, "button", "left"))
            delta = int(_field(st, "scroll_delta", 0))
            delay = min(max(float(_field(st, "delay_sec", 0.5)), 0.15), 30.0)

            # Wait in small 50ms slices so ESC/stop responds instantaneously
            waited = 0.0
            while waited < delay:
                if (stop_event is not None and stop_event.is_set()) or (u32.GetAsyncKeyState(0x1B) & 0x8000) != 0:
                    return loops
                dt = min(0.05, delay - waited)
                time.sleep(dt)
                waited += dt

            if btn in ("scroll_down", "scroll_up"):
                mouse_move_px(x, y)
                time.sleep(0.04)
                amt = delta if delta != 0 else (-3 if btn == "scroll_down" else 3)
                mouse_scroll(amt)
            elif btn == "move":
                mouse_move_px(x, y)
            else:
                mouse_click_px(x, y, btn, 1)
        loops += 1
    return loops


def _norm_filename(s: str) -> tuple[str, str]:
    """Normalize Turkish chars and strip hyphens/underscores/punctuation -> (spaced, compact)."""
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    low = s.translate(tr_map).lower()
    spaced = re.sub(r"[^a-z0-9]+", " ", low).strip()
    compact = spaced.replace(" ", "")
    return spaced, compact


def find_desktop_item(query: str) -> Optional[Path]:
    """Fuzzy-match a file, folder, or shortcut ignoring hyphens/underscores/dots (Desktop -> Downloads -> Documents)."""
    from kitsu.config import desktop_dir, download_dir, home_dir
    q_spaced, _ = _norm_filename(query)
    if not q_spaced:
        return None
    wants_pdf = "pdf" in q_spaced.split()
    noise_words = {
        "masaustundeki", "masaustunden", "masaustunde", "masaustu", "desktop",
        "dosyasini", "dosyayi", "dosya", "klasorunu", "klasoru", "klasor",
        "oyununu", "oyunu", "kisayolunu", "kisayolu", "acabilir", "misin",
        "acar", "ac", "baslat", "calistir", "goster", "onu", "bana", "pdf",
        "belgesini", "belgeyi", "belge", "olan", "ile", "baslayan", "bul",
    }
    q_words = [w for w in q_spaced.split() if w not in noise_words and (len(w) >= 2 or w.isdigit())]
    if not q_words:
        return None
    q_clean = " ".join(q_words)
    q_compact = "".join(q_words)
    q_nums = re.findall(r"\d+", q_clean)

    search_roots = [
        (desktop_dir(), 15),           # highest priority: Desktop
        (download_dir(), 5),           # fallback: Downloads
        (home_dir() / "Documents", 0), # fallback: Documents
    ]
    best_score, best_path = 0, None
    for root, bonus in search_roots:
        try:
            entries = list(root.iterdir())
        except Exception:
            continue
        for p in entries:
            n_spaced, n_compact = _norm_filename(p.stem)
            f_spaced, f_compact = _norm_filename(p.name)
            # If the user asked for a specific number (e.g. "lab 7"), require that number in the filename!
            if q_nums:
                file_nums = re.findall(r"\d+", n_spaced)
                if not all(num in file_nums for num in q_nums):
                    continue
            score = 0
            if q_compact == n_compact or q_compact == f_compact:
                score = 100
            elif n_spaced.startswith(q_clean) or n_compact.startswith(q_compact):
                score = 90
            elif q_clean in n_spaced or q_compact in n_compact or q_compact in f_compact:
                score = 80
            elif all(w in n_spaced or w in n_compact for w in q_words):
                score = 74
            elif len(q_words) >= 2 and sum(1 for w in q_words if w in n_spaced or w in n_compact) >= len(q_words) - 1:
                score = 58
            if score > 0:
                ext_bonus = 6 if (wants_pdf and p.suffix.lower() == ".pdf") else (3 if p.suffix.lower() in (".pdf", ".docx", ".xlsx", ".pptx", ".txt") else 0)
                total = score + bonus + ext_bonus
                if total > best_score:
                    best_score, best_path = total, p
    return best_path if best_score >= 60 else None


def write_in_app(text: str, app_title: str = "", new_file: bool = False, save: bool = False, press_enter: bool = False) -> str:
    """Focus a target app (e.g. VS Code, Editor, Terminal, Browser) and paste code/text directly inside it."""
    if not text:
        return "Yazilacak metin bos."
    target_win = None
    q = (app_title or "").strip().lower()
    skip = {"kitsu", "kitsu - ayarlar", "kitsutoast", "kitsudrop", "kitsutargetframe", "program manager"}
    for w in enum_windows():
        tl = w.title.strip().lower()
        if tl in skip or tl.startswith("kitsu"):
            continue
        if q and q in tl:
            target_win = w
            break
        if not q and target_win is None and (w.rect[2] - w.rect[0]) >= 160:
            target_win = w

    is_terminal = False
    if target_win is not None:
        h = _hwnd(target_win.hwnd)
        if user32.IsIconic(h):
            user32.ShowWindow(h, SW_RESTORE)
        user32.SetForegroundWindow(h)
        time.sleep(0.22)
        l, t, r, b = target_win.rect
        tl = target_win.title.lower()
        is_terminal = any(k in tl for k in ("komut", "cmd", "powershell", "terminal", "bash", "conhost"))
        # Click inside the editor/content area (offset right for VS Code sidebar)
        if "visual studio code" in tl or "vscode" in tl or "cursor" in tl:
            cx = l + int((r - l) * 0.58)
            cy = t + int((b - t) * 0.45)
        else:
            cx = (l + r) // 2
            cy = t + int((b - t) * 0.50)
        mouse_click_px(cx, cy, "left", 1)
        time.sleep(0.10)
        if new_file and not is_terminal:
            keyboard_hotkey(["ctrl", "n"])
            time.sleep(0.25)

    # Classic Windows CMD / PowerShell handles Unicode SendInput typing much more reliably than Ctrl+V
    if is_terminal:
        keyboard_type_unicode(text)
    else:
        try:
            import pyperclip
            pyperclip.copy(text)
            time.sleep(0.06)
            keyboard_hotkey(["ctrl", "v"])
        except Exception:
            keyboard_type_unicode(text)

    if press_enter:
        time.sleep(0.06)
        keyboard_press("enter")
    if save:
        time.sleep(0.12)
        keyboard_hotkey(["ctrl", "s"])

    where = target_win.title[:40] if target_win else "aktif pencere"
    return f"'{where}' icine yazildi ({len(text)} karakter)."


def system_control(action: str, steps: int = 5) -> str:
    """Direct Windows system controls (volume, media, Start menu, This PC, Regedit, Windows Update, Settings, etc.)."""
    act = (action or "").strip().lower()
    n = max(1, min(int(steps or 5), 50))

    # Audio & Media keys via Win32 SendInput
    if act == "volume_up":
        for _ in range(n):
            _send_key_vk(0xAF)  # VK_VOLUME_UP
            time.sleep(0.02)
        return "Ses acildi."
    if act == "volume_down":
        for _ in range(n):
            _send_key_vk(0xAE)  # VK_VOLUME_DOWN
            time.sleep(0.02)
        return "Ses kisildi."
    if act == "volume_mute":
        _send_key_vk(0xAD)  # VK_VOLUME_MUTE
        return "Ses susturma degistirildi."
    if act == "volume_max":
        for _ in range(30):
            _send_key_vk(0xAF)
        return "Ses en yuksek seviyeye getirildi."
    if act == "media_play_pause":
        _send_key_vk(0xB3)
        return "Medya oynat/duraklat uygulandi."
    if act == "media_next":
        _send_key_vk(0xB0)
        return "Sonraki parcaya gecildi."
    if act == "media_prev":
        _send_key_vk(0xB1)
        return "Onceki parcaya donuldu."

    # Windows shell shortcuts & system utilities
    if act == "start_menu":
        _send_key_vk(VK_LWIN)
        return "Windows Baslat menusu acildi."
    if act == "show_desktop":
        keyboard_hotkey(["win", "d"])
        return "Masaustu gosterildi."
    if act == "lock_pc":
        user32.LockWorkStation()
        return "Bilgisayar kilitlendi."
    if act == "this_pc":
        subprocess.Popen(["explorer.exe", "shell:MyComputerFolder"])
        return "Bu Bilgisayar acildi."
    if act == "recycle_bin":
        subprocess.Popen(["explorer.exe", "shell:RecycleBinFolder"])
        return "Geri Donusum Kutusu acildi."
    if act == "regedit":
        shell_open("regedit.exe")
        return "Kayit Defteri (Regedit) acildi."
    if act == "task_manager":
        shell_open("taskmgr.exe")
        return "Gorev Yoneticisi acildi."
    if act == "control_panel":
        subprocess.Popen(["control.exe"])
        return "Denetim Masasi acildi."
    if act == "device_manager":
        shell_open("devmgmt.msc")
        return "Aygit Yoneticisi acildi."
    if act == "services":
        shell_open("services.msc")
        return "Windows Hizmetleri acildi."
    if act == "windows_update":
        shell_open("ms-settings:windowsupdate-action")
        return "Windows Update acildi ve guncellemeler denetleniyor."
    if act == "windows_settings":
        shell_open("ms-settings:")
        return "Windows Ayarlari acildi."
    if act == "sound_settings":
        shell_open("ms-settings:sound")
        return "Ses ayarlari acildi."
    if act == "display_settings":
        shell_open("ms-settings:display")
        return "Ekran ayarlari acildi."
    if act == "network_settings":
        shell_open("ms-settings:network")
        return "Ag ayarlari acildi."
    if act == "bluetooth_settings":
        shell_open("ms-settings:bluetooth")
        return "Bluetooth ayarlari acildi."
    if act == "sleep_pc":
        ctypes.windll.powrprof.SetSuspendState(False, True, False)
        return "Bilgisayar uyku moduna alindi."

    return f"Bilinmeyen sistem komutu: {action}"


def execute_tool(name: str, args: Optional[dict] = None) -> tuple[str, Optional[str]]:
    """Runs a tool. Returns (result_str, optional_image_b64)."""
    if not isinstance(args, dict):
        args = {}
    try:
        res = _execute_inner(name, args)
    except Exception as e:
        res = (f"Arac hatasi ({name}): {e}", None)
    ok = not res[0].startswith("Hata") and "hatasi" not in res[0]
    try:
        memory_db.log_action(name, args, res[0])
        memory_db.record_tool_stat(name, ok, "" if ok else res[0])
    except Exception:
        pass
    return res
