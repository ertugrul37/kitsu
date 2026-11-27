"""Live screen watcher (port of src/live_watcher.rs).

LiveWatcherHandle.start(cfg) spawns a daemon thread. Attributes (guarded by
``lock``): latest_preview (LivePreviewFrame or None), status (str),
observations (collections.deque of (time_str, text), max 12), latest_toast
(str or None). Needs win_tools.capture_screen_rgb() (PIL image, or
(w, h, rgb_bytes)) and win_tools.active_window_title().
"""
from __future__ import annotations

import base64
import io
import threading
import time
from collections import deque
from dataclasses import dataclass

import requests
from PIL import Image

from kitsu.lm_client import fetch_models, strip_emojis


@dataclass
class LivePreviewFrame:
    width: int
    height: int
    rgba: bytes
    active_window: str


def _to_image(cap) -> Image.Image:
    if isinstance(cap, Image.Image):
        return cap.convert("RGB")
    if isinstance(cap, (tuple, list)) and len(cap) == 3:
        w, h, data = cap
        return Image.frombytes("RGB", (int(w), int(h)), bytes(data))
    raise TypeError("unsupported screen capture result")


class LiveWatcherHandle:
    def __init__(self):
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self.latest_preview = None
        self.status = "Canli izleme baslatildi"
        self.observations = deque(maxlen=16)
        self.latest_toast = None
        self._thread = None

    @classmethod
    def start(cls, cfg) -> "LiveWatcherHandle":
        h = cls()
        h._thread = threading.Thread(target=h._run, args=(cfg,), daemon=True)
        h._thread.start()
        return h

    def set_paused(self, paused: bool) -> None:
        (self._paused.set if paused else self._paused.clear)()

    def stop(self) -> None:
        self._stop.set()

    def timeline_text(self) -> str:
        with self.lock:
            return "\n".join(f"[{t}] {o}" for t, o in self.observations)

    def _set_status(self, s: str) -> None:
        with self.lock:
            self.status = s

    def _run(self, cfg) -> None:
        from kitsu import win_tools

        prev_gray = None
        last_win = ""
        last_ai = time.monotonic() - 10
        vision = [True]
        cached_model = cfg.model
        interval = min(15.0, max(2.0, float(cfg.live_watch_interval_sec)))

        while not self._stop.is_set():
            try:
                rgb = _to_image(win_tools.capture_screen_rgb())
            except Exception:
                rgb = None
            if rgb is not None:
                try:
                    active_win = win_tools.active_window_title()
                    thumb = rgb.resize((220, 124), Image.NEAREST).convert("RGBA")
                    with self.lock:
                        self.latest_preview = LivePreviewFrame(220, 124, thumb.tobytes(), active_win)

                    small = rgb.resize((64, 36), Image.NEAREST)
                    gray = bytes((p[0] * 30 + p[1] * 59 + p[2] * 11) // 100 for p in small.getdata())
                    if prev_gray is None:
                        diff = 100.0
                    else:
                        diff = sum(abs(a - b) for a, b in zip(prev_gray, gray)) / max(len(gray), 1)
                    win_changed = active_win != last_win

                    if (not self._paused.is_set()
                            and time.monotonic() - last_ai >= interval
                            and (prev_gray is None or diff >= 2.2 or win_changed)):
                        prev_gray = gray
                        last_win = active_win
                        last_ai = time.monotonic()
                        if not cached_model:
                            try:
                                ms = fetch_models(cfg.lm_studio_url, cfg.api_key)
                                if ms:
                                    cached_model = ms[0]
                            except Exception:
                                pass
                        if cached_model:
                            self._set_status("Canli analiz ediliyor...")
                            obs = _analyze_live_frame(cfg, cached_model, rgb, active_win, vision)
                            if obs:
                                clean = strip_emojis(obs)
                                if clean:
                                    ts = time.strftime("%H:%M:%S")
                                    with self.lock:
                                        if len(self.observations) >= 12:
                                            self.observations.popleft()
                                        self.observations.append((ts, clean))
                                        self.latest_toast = clean
                                        self.status = ("Canli izleniyor (Vision)"
                                                       if vision[0] and cfg.vision_enabled
                                                       else "Canli izleniyor (Aktif Pencere)")
                    elif prev_gray is None:
                        prev_gray = gray
                except Exception:
                    pass
            self._stop.wait(0.9)
        self._set_status("Kapali")


def _content_of(resp):
    try:
        c = resp.json()["choices"][0]["message"]["content"]
        return c if isinstance(c, str) else None
    except Exception:
        return None


def _analyze_live_frame(cfg, model, rgb, active_win, vision_flag):
    url = cfg.lm_studio_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    sys_msg = ("Sen kullanicinin ekranini canli izleyen yardimcisin. Emoji kullanma. "
               "Sadece 2 kisa satir yaz:\nKonum: <uygulama/sayfa>\nYardim: <kisa faydali oneri>")
    if not cfg.live_watch_goal.strip():
        goal = (f"Aktif pencere: {active_win}. Nerede oldugunu ve ne yaptigini "
                "analiz edip kisa yardimci oneri yaz.")
    else:
        goal = f"Aktif pencere: {active_win}. Hedef: {cfg.live_watch_goal}"

    if cfg.vision_enabled and vision_flag[0]:
        try:
            buf = io.BytesIO()
            rgb.resize((960, 540), Image.BILINEAR).save(buf, "JPEG", quality=70)
            b64 = base64.b64encode(buf.getvalue()).decode()
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": sys_msg},
                    {"role": "user", "content": [
                        {"type": "text", "text": goal},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                    ]},
                ],
                "temperature": 0.25,
                "max_tokens": 120,
            }
            resp = requests.post(url, headers=headers, json=payload, timeout=20)
            if resp.status_code == 400:
                vision_flag[0] = False
            else:
                return _content_of(resp)
        except Exception:
            pass

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": goal},
        ],
        "temperature": 0.25,
        "max_tokens": 110,
    }
    try:
        return _content_of(requests.post(url, headers=headers, json=payload, timeout=20))
    except Exception:
        return None
