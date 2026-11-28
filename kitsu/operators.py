"""Dedicated UI-TARS / Agent-TARS style Operators for Kitsu:
1. Browser Operator (CDP + HTTP DOM + Windows UIA hybrid)
2. Terminal / Code Agent Operator (structured stdout/stderr/exit_code feedback loop)
3. Android Phone ADB Operator (USB/Wi-Fi phone automation)
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

import requests

from kitsu import ui_tars_operator, win_tools

CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------------------
# 1. Browser Operator (DOM + Vision/UIA Hybrid)
# ---------------------------------------------------------------------------

def _cdp_tabs(port: int = 9222) -> list[dict]:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1.2)
        if r.status_code == 200 and isinstance(r.json(), list):
            return [t for t in r.json() if t.get("type") == "page"]
    except Exception:
        pass
    return []


def _strip_html(raw: str) -> tuple[str, list[dict]]:
    links: list[dict] = []
    for m in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', raw, re.S | re.I):
        href = html.unescape(m.group(1)).strip()
        txt = re.sub(r"<[^>]+>", " ", m.group(2))
        txt = " ".join(html.unescape(txt).split())
        if txt and href and not href.startswith("javascript:"):
            links.append({"text": txt[:70], "href": href[:180]})
            if len(links) >= 25:
                break
    cleaned = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    cleaned = re.sub(r"<[^>]+>", "\n", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [" ".join(ln.split()) for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if len(ln) >= 3]
    return "\n".join(lines)[:3200], links


def browser_action(
    action: str,
    url: str = "",
    text: str = "",
    value: str = "",
    port: int = 9222,
) -> str:
    """Control active browser or inspect web pages via CDP / HTTP DOM / Windows UIA."""
    act = (action or "").strip().lower()

    if act in ("open", "navigate", "goto"):
        u = url.strip()
        if not u:
            return "Acilacak URL bos."
        if not re.match(r"^https?://", u, re.I):
            u = "https://" + u
        win_tools.shell_open(u)
        return f"Tarayicida acildi: {u}"

    if act == "list_tabs":
        tabs = _cdp_tabs(port)
        if tabs:
            out = [{"title": t.get("title", ""), "url": t.get("url", "")} for t in tabs[:15]]
            return json.dumps(out, ensure_ascii=False)
        # Fallback: inspect browser TabItems via Windows UIA
        elems = ui_tars_operator.inspect_ui_elements("", max_items=40)
        tab_names = [e.get("name", "") for e in elems if e.get("type") == "TabItem"]
        if tab_names:
            return "Acik sekmeler: " + " | ".join(tab_names[:15])
        return "Aktif tarayici sekmesi okunamadi (tarayiciya odaklanin veya CDP 9222 acin)."

    if act in ("read_page", "extract_links"):
        u = url.strip()
        if not u:
            tabs = _cdp_tabs(port)
            if tabs:
                u = str(tabs[0].get("url", ""))
        if u:
            if not re.match(r"^https?://", u, re.I):
                u = "https://" + u
            try:
                r = requests.get(u, headers={"User-Agent": "Mozilla/5.0 Kitsu/1.1"}, timeout=10)
                body_txt, links = _strip_html(r.text)
                if act == "extract_links":
                    return json.dumps(links, ensure_ascii=False)[:3000]
                return body_txt or "Sayfa metni bos."
            except Exception as e:
                return f"Sayfa okunamadi: {e}"
        # No URL & no CDP: read currently visible browser window via UIA + OCR
        return ui_tars_operator.read_screen_text("")

    if act == "click_text":
        q = text.strip().lower()
        if not q:
            return "Tiklanacak metin bos."
        elems = ui_tars_operator.inspect_ui_elements("", max_items=70)
        for e in elems:
            name = str(e.get("name", "")).lower()
            if q in name:
                x, y = int(e.get("x", 0)), int(e.get("y", 0))
                if x > 0 and y > 0:
                    win_tools.mouse_click_px(x, y, "left", 1)
                    return f"Tarayicida tiklandi: '{e.get('name')}' ({x}, {y})."
        return f"Tarayicida '{text}' bulunamadi."

    if act == "fill_input":
        q = text.strip().lower()
        elems = ui_tars_operator.inspect_ui_elements("", max_items=70)
        target_el = None
        for e in elems:
            if e.get("type") == "Edit":
                if not q or q in str(e.get("name", "")).lower():
                    target_el = e
                    break
        if not target_el:
            return f"Giris kutusu bulunamadi ({text or 'Edit'})."
        x, y = int(target_el.get("x", 0)), int(target_el.get("y", 0))
        win_tools.mouse_click_px(x, y, "left", 1)
        time.sleep(0.12)
        win_tools.keyboard_hotkey(["ctrl", "a"])
        time.sleep(0.05)
        win_tools.keyboard_type_unicode(value)
        return f"Alan dolduruldu: '{target_el.get('name', 'Edit')}'."

    if act == "new_tab":
        win_tools.keyboard_hotkey(["ctrl", "t"])
        return "Yeni sekme acildi."
    if act == "close_tab":
        win_tools.keyboard_hotkey(["ctrl", "w"])
        return "Sekme kapatildi."
    if act == "back":
        win_tools.keyboard_hotkey(["alt", "left"])
        return "Geri gidildi."
    if act == "refresh":
        win_tools.keyboard_hotkey(["ctrl", "r"])
        return "Sayfa yenilendi."

    return f"Bilinmeyen tarayici aksiyonu: {action}"


# ---------------------------------------------------------------------------
# 2. Terminal / Code Agent Operator (Feedback Loop Ready)
# ---------------------------------------------------------------------------

def terminal_run(command: str, cwd: str = "", timeout: int = 45) -> str:
    """Run a shell command in background and return structured exit_code/stdout/stderr for self-healing agent loops."""
    cmd = (command or "").strip()
    if not cmd:
        return json.dumps({"exit_code": -1, "error": "Komut bos."}, ensure_ascii=False)
    work_dir = cwd.strip() if cwd and Path(cwd.strip()).exists() else None
    full = f"[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; {cmd}"
    lim = max(5, min(int(timeout), 120))
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", full],
            cwd=work_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
            timeout=lim,
        )
        res = {
            "exit_code": int(r.returncode),
            "stdout": (r.stdout or "").strip()[:2200],
            "stderr": (r.stderr or "").strip()[:1200],
        }
        return json.dumps(res, ensure_ascii=False)
    except subprocess.TimeoutExpired:
        return json.dumps({"exit_code": -2, "error": f"Zaman asimi ({lim}s)."}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"exit_code": -1, "error": str(e)}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 3. Android Phone ADB Operator
# ---------------------------------------------------------------------------

_ANDROID_APPS = {
    "whatsapp": "com.whatsapp",
    "instagram": "com.instagram.android",
    "youtube": "com.google.android.youtube",
    "chrome": "com.android.chrome",
    "spotify": "com.spotify.music",
    "telegram": "org.telegram.messenger",
    "tiktok": "com.zhiliaoapp.musically",
    "ayarlar": "com.android.settings",
    "settings": "com.android.settings",
    "kamera": "com.android.camera2",
    "camera": "com.android.camera2",
    "mesajlar": "com.google.android.apps.messaging",
    "messages": "com.google.android.apps.messaging",
    "haritalar": "com.google.android.apps.maps",
    "maps": "com.google.android.apps.maps",
}

_ANDROID_KEYS = {
    "home": "3",
    "back": "4",
    "geri": "4",
    "call": "5",
    "endcall": "6",
    "volume_up": "24",
    "ses_ac": "24",
    "volume_down": "25",
    "ses_kis": "25",
    "power": "26",
    "enter": "66",
    "recent": "187",
}


def _find_adb() -> Optional[str]:
    found = shutil.which("adb")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    home = str(Path.home())
    candidates = [
        Path(local_app) / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        Path(home) / "platform-tools" / "adb.exe",
        Path("C:/platform-tools/adb.exe"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def _run_adb(args: list[str], device: str = "", timeout: int = 12) -> tuple[int, str]:
    adb = _find_adb()
    if not adb:
        return -1, "ADB bulunamadi. Android platform-tools kurulu olmali."
    cmd = [adb]
    if device.strip():
        cmd += ["-s", device.strip()]
    cmd += args
    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout,
        )
        out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        return int(r.returncode), out
    except Exception as e:
        return -1, str(e)


def adb_action(
    action: str,
    target: str = "",
    x: int = 0,
    y: int = 0,
    x2: int = 0,
    y2: int = 0,
    text: str = "",
    device: str = "",
) -> str:
    """Control a USB or Wi-Fi connected Android phone via ADB."""
    act = (action or "").strip().lower()

    if act == "devices":
        code, out = _run_adb(["devices"], device="")
        return out if code == 0 else f"ADB hatasi: {out}"

    if act == "open_app":
        key = target.strip().lower()
        pkg = _ANDROID_APPS.get(key, target.strip())
        if "." not in pkg:
            code, pkgs = _run_adb(["shell", "pm", "list", "packages", key], device)
            m = re.search(r"package:([\w.]+)", pkgs)
            if m:
                pkg = m.group(1)
        code, out = _run_adb(
            ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"],
            device,
        )
        return f"Telefonda acildi: {pkg}" if code == 0 else f"Acilamadi ({pkg}): {out[:160]}"

    if act == "tap":
        code, out = _run_adb(["shell", "input", "tap", str(int(x)), str(int(y))], device)
        return f"Telefonda tiklandi: ({x}, {y})" if code == 0 else f"ADB tap hatasi: {out}"

    if act == "swipe":
        code, out = _run_adb(
            ["shell", "input", "swipe", str(int(x)), str(int(y)), str(int(x2)), str(int(y2)), "260"],
            device,
        )
        return f"Telefonda kaydirildi: ({x},{y}) -> ({x2},{y2})" if code == 0 else f"ADB swipe hatasi: {out}"

    if act == "type":
        safe = (text or "").replace(" ", "%s")
        code, out = _run_adb(["shell", "input", "text", safe], device)
        return f"Telefona yazildi: {text[:40]}" if code == 0 else f"ADB yazi hatasi: {out}"

    if act == "key":
        k = _ANDROID_KEYS.get(target.strip().lower(), target.strip() or "3")
        code, out = _run_adb(["shell", "input", "keyevent", k], device)
        return f"Telefon tusu basildi: {target}" if code == 0 else f"ADB tus hatasi: {out}"

    if act == "ui_dump":
        code, out = _run_adb(["shell", "uiautomator", "dump", "/sdcard/kitsu_ui.xml"], device)
        if code != 0:
            return f"UI dump hatasi: {out[:160]}"
        code2, xml_txt = _run_adb(["shell", "cat", "/sdcard/kitsu_ui.xml"], device)
        if code2 != 0:
            return f"XML okunamadi: {xml_txt[:160]}"
        nodes = []
        try:
            root = ET.fromstring(xml_txt)
            for n in root.iter("node"):
                lbl = (n.attrib.get("text") or n.attrib.get("content-desc") or "").strip()
                b = n.attrib.get("bounds", "")
                m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", b)
                if lbl and m:
                    cx = (int(m.group(1)) + int(m.group(3))) // 2
                    cy = (int(m.group(2)) + int(m.group(4))) // 2
                    nodes.append({"text": lbl[:50], "x": cx, "y": cy})
                    if len(nodes) >= 30:
                        break
        except Exception as e:
            return f"XML ayristirma hatasi: {e}"
        return json.dumps(nodes, ensure_ascii=False)[:3000]

    return f"Bilinmeyen ADB aksiyonu: {action}"
