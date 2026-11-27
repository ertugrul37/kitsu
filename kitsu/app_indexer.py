"""Installed app indexer (port of src/app_indexer.rs)."""
import json
import os
import re
import string
import subprocess
import threading
import winreg
from pathlib import Path
from typing import Optional

from . import memory_db
from .config import desktop_dir, download_dir
from .memory_db import AppEntry

CREATE_NO_WINDOW = 0x08000000

_APPS_CACHE: list = []
_CACHE_LOCK = threading.Lock()

SKIP_EXE_WORDS = [
    "unins", "uninstall", "setup", "installer", "crash", "crashpad", "reporter", "helper",
    "updater", "update", "elevat", "service", "daemon", "redist", "vcredist", "dxsetup",
    "conhost", "werfault", "python", "pip", "git-", "bash",
]

_SKIP_DIRS = {"windows", "temp", "tmp", "cache", "caches", "node_modules", ".git",
              ".venv", "locales", "resources"}


def _is_good_exe(path: Path) -> bool:
    low = path.name.lower()
    if not low.endswith(".exe"):
        return False
    if any(w in low for w in SKIP_EXE_WORDS):
        return False
    try:
        return path.stat().st_size >= 80_000
    except OSError:
        return False


def _walk_exes(directory: Path, depth: int, max_depth: int, out: list) -> None:
    if depth > max_depth:
        return
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for e in entries:
        try:
            is_dir = e.is_dir()
        except OSError:
            continue
        p = Path(e.path)
        if is_dir:
            if depth < max_depth:
                dname = e.name.lower()
                if dname in _SKIP_DIRS or dname.startswith("."):
                    continue
                _walk_exes(p, depth + 1, max_depth, out)
        elif _is_good_exe(p):
            out.append(p)


def _walk_shortcuts(directory: Path, depth: int, max_depth: int, out: list) -> None:
    if depth > max_depth:
        return
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for e in entries:
        p = Path(e.path)
        try:
            if e.is_dir() and depth < max_depth:
                _walk_shortcuts(p, depth + 1, max_depth, out)
            elif e.is_file() and p.suffix.lower() == ".lnk":
                out.append(p)
        except OSError:
            continue


def _reg_val(key, name, default=""):
    try:
        v = winreg.QueryValueEx(key, name)[0]
        return v if isinstance(v, str) else default
    except OSError:
        return default


def _enum_subkeys(key):
    i = 0
    while True:
        try:
            yield winreg.EnumKey(key, i)
        except OSError:
            return
        i += 1


def scan_all_apps() -> list:
    by_key: dict = {}

    def upsert(entry: AppEntry) -> None:
        name = entry.name.strip()
        if len(name.encode("utf-8")) < 2:
            return
        k = name.lower()
        ex = by_key.get(k)
        if ex is not None:
            for fld in ("exe", "launch", "app_id", "version", "publisher"):
                if not getattr(ex, fld) and getattr(entry, fld):
                    setattr(ex, fld, getattr(entry, fld))
        else:
            by_key[k] = entry

    # 1. Registry App Paths
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
        except OSError:
            continue
        with key:
            for sk_name in _enum_subkeys(key):
                try:
                    with winreg.OpenKey(key, sk_name) as sk:
                        exe_val = _reg_val(sk, "")
                except OSError:
                    continue
                clean = exe_val.strip().strip('"')
                if clean and os.path.exists(clean):
                    stem = Path(sk_name).stem or sk_name
                    upsert(AppEntry(name=stem, source="app_paths", exe=clean))

    # 2. Start Menu & Desktop .lnk shortcuts
    shortcuts: list = []
    pd = os.environ.get("PROGRAMDATA")
    if pd:
        _walk_shortcuts(Path(pd) / r"Microsoft\Windows\Start Menu\Programs", 0, 4, shortcuts)
    ad = os.environ.get("APPDATA")
    if ad:
        _walk_shortcuts(Path(ad) / r"Microsoft\Windows\Start Menu\Programs", 0, 4, shortcuts)
    _walk_shortcuts(desktop_dir(), 0, 0, shortcuts)
    for sp in shortcuts:
        low = sp.name.lower()
        if any(w in low for w in ("uninstall", "kaldir", "readme", "license")):
            continue
        upsert(AppEntry(name=sp.stem, source="start_menu", launch=str(sp)))

    # 3. Real .exe scan
    roots: list = []
    for var, d in (("PROGRAMFILES", 3), ("PROGRAMFILES(X86)", 3),
                   ("LOCALAPPDATA", 3), ("APPDATA", 2)):
        v = os.environ.get(var)
        if v:
            roots.append((Path(v), d))
    roots.append((desktop_dir(), 2))
    roots.append((download_dir(), 2))
    for letter in string.ascii_uppercase:
        mp = Path(f"{letter}:\\")
        if not mp.exists():
            continue
        for sub in ("Games", "Oyunlar", "SteamLibrary\\steamapps\\common",
                    "Epic Games", "Riot Games"):
            cand = mp / sub
            if cand.exists():
                roots.append((cand, 3))

    exes: list = []
    for r, d in roots:
        _walk_exes(r, 0, d, exes)
    for exe in exes:
        stem = exe.stem
        exe_str = str(exe)
        k = stem.lower()
        ex = by_key.get(k)
        if ex is not None:
            if not ex.exe or exe_str > ex.exe:
                ex.exe = exe_str
        else:
            upsert(AppEntry(name=stem, source="exe_scan", exe=exe_str))

    # 4. Windows Store / StartApps
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
             "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
            capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=60)
        if res.returncode == 0:
            txt = res.stdout.decode("utf-8", errors="replace").lstrip("\ufeff")
            val = json.loads(txt)
            arr = val if isinstance(val, list) else ([val] if isinstance(val, dict) else [])
            for item in arr:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("Name") or "").strip()
                app_id = str(item.get("AppID") or "").strip()
                if name and app_id:
                    upsert(AppEntry(name=name, source="start_apps", app_id=app_id))
    except Exception:
        pass

    # 5. Registry Uninstall metadata
    for hive, path in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ):
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with key:
            for sk_name in _enum_subkeys(key):
                try:
                    with winreg.OpenKey(key, sk_name) as sk:
                        name = _reg_val(sk, "DisplayName", None)
                        if name is None:
                            continue
                        version = _reg_val(sk, "DisplayVersion")
                        publisher = _reg_val(sk, "Publisher")
                except OSError:
                    continue
                upsert(AppEntry(name=name, source="registry",
                                version=version, publisher=publisher))

    apps = sorted(by_key.values(), key=lambda a: a.name.lower())
    memory_db.upsert_installed_apps(apps)
    with _CACHE_LOCK:
        _APPS_CACHE[:] = apps
    return list(apps)


def get_indexed_apps() -> list:
    with _CACHE_LOCK:
        if _APPS_CACHE:
            return list(_APPS_CACHE)
    db_apps = memory_db.query_installed_apps("", 2000)
    if db_apps:
        with _CACHE_LOCK:
            _APPS_CACHE[:] = db_apps
        return list(db_apps)
    return scan_all_apps()


_URL_RE = re.compile(r"^https?://(?:www\.)?([a-z0-9-]+)\.[a-z]{2,}(?:/.*)?$")


def normalize_query(q: str) -> str:
    s = q.strip().strip('"').strip("'").lower()
    m = _URL_RE.match(s)
    if m:
        return m.group(1)
    while s.endswith(".exe"):
        s = s[:-4]
    s = s.strip()
    for suffix in ("'u", "'\u00fc", "'\u0131", "'i", "\u2019u", "\u2019\u00fc", "\u2019\u0131", "\u2019i"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s


_ALIASES = {
    "diskord": "discord", "diskort": "discord", "diskordu": "discord", "discordu": "discord",
    "spotifay": "spotify", "stim": "steam", "vatsap": "whatsapp",
    "pabci": "pubg", "pabg": "pubg", "krom": "chrome", "fayrfoks": "firefox",
    "vscode": "code", "vs code": "code", "visual studio code": "code",
    "not defteri": "notepad", "hesap makinesi": "calculator",
    "gorev yoneticisi": "taskmgr", "g\u00f6rev y\u00f6neticisi": "taskmgr",
    "dosya gezgini": "explorer", "word": "winword", "powerpoint": "powerpnt",
}


def _has_launcher(a: AppEntry) -> bool:
    return bool(a.exe or a.launch or a.app_id)


def find_best_app(query: str, allow_rescan: bool = True) -> Optional[AppEntry]:
    q = normalize_query(query)
    if not q:
        return None
    alias = _ALIASES.get(q, q)
    apps = get_indexed_apps()

    for target in (q, alias):
        for a in apps:
            if _has_launcher(a) and a.name.lower() == target:
                return a
        for a in apps:
            if a.exe and Path(a.exe).stem.lower() == target:
                return a

    for target in (q, alias):
        for a in apps:
            if _has_launcher(a) and a.name.lower().startswith(target):
                return a

    subs = [a for a in apps if _has_launcher(a)
            and (q in a.name.lower() or alias in a.name.lower())]
    if subs:
        subs.sort(key=lambda a: (0 if a.exe else 1, len(a.name.encode("utf-8"))))
        return subs[0]

    if allow_rescan:
        scan_all_apps()
        return find_best_app(query, False)
    return None
