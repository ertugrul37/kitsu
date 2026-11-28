"""Multi-step visual GUIAgent loop, Human-in-the-Loop Safety Gate, and Session Replay.

Inspired by ByteDance UI-TARS Desktop GUIAgent architecture, 100% pure Python.
"""
from __future__ import annotations

import base64
import ctypes
import io
import re
import threading
import time
import uuid
from typing import Optional

from kitsu import memory_db, ui_tars_operator, win_tools


class AgentController:
    """Thread-safe Pause / Resume / Abort (ESC) and Human-in-the-Loop approval controller."""

    def __init__(self):
        self._pause_ev = threading.Event()
        self._stop_ev = threading.Event()
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[threading.Event, list]] = {}

    def reset(self) -> None:
        self._pause_ev.clear()
        self._stop_ev.clear()
        with self._lock:
            for ev, box in self._pending.values():
                box.append(False)
                ev.set()
            self._pending.clear()

    def pause(self) -> None:
        self._pause_ev.set()

    def resume(self) -> None:
        self._pause_ev.clear()

    @property
    def is_paused(self) -> bool:
        return self._pause_ev.is_set()

    def stop(self) -> None:
        self._stop_ev.set()
        self._pause_ev.clear()
        with self._lock:
            for ev, box in self._pending.values():
                box.append(False)
                ev.set()
            self._pending.clear()

    def is_stopped(self) -> bool:
        if self._stop_ev.is_set():
            return True
        try:
            if (ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000) != 0:
                self._stop_ev.set()
                return True
        except Exception:
            pass
        return False

    def wait_if_paused(self) -> bool:
        """Block while paused; return False if aborted during pause."""
        while self._pause_ev.is_set():
            if self.is_stopped():
                return False
            time.sleep(0.08)
        return not self.is_stopped()

    def request_approval(self, tx, title: str, detail: str, timeout: float = 45.0) -> bool:
        """Emit ApprovalRequest to UI and wait for user click (Onayla / Reddet)."""
        from kitsu.lm_client import AgentEvent

        req_id = uuid.uuid4().hex[:8]
        ev = threading.Event()
        box: list[bool] = []
        with self._lock:
            self._pending[req_id] = (ev, box)
        tx.put(AgentEvent.ApprovalRequest(req_id, title, detail))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if ev.wait(0.1):
                break
            if self.is_stopped():
                break
        with self._lock:
            self._pending.pop(req_id, None)
        return bool(box and box[0] is True)

    def resolve_approval(self, req_id: str, approved: bool) -> None:
        with self._lock:
            item = self._pending.get(req_id)
            if item:
                ev, box = item
                box.append(bool(approved))
                ev.set()


# Global active controller shared between UI notch buttons and worker threads
ACTIVE_CONTROLLER = AgentController()

_DANGEROUS_PS_RE = re.compile(
    r"\b(remove-item|rm\s+-rf|del\s+/|format-volume|stop-computer|restart-computer|"
    r"shutdown|reg\s+delete|clear-disk|taskkill\s+/f|stop-process)\b",
    re.I,
)


def check_sensitive_action(tool_name: str, args: dict) -> Optional[tuple[str, str]]:
    """Return (title, detail) if action requires explicit human confirmation, else None."""
    t = (tool_name or "").strip().lower()
    a = args if isinstance(args, dict) else {}

    if t == "delete_path":
        path = str(a.get("path", ""))
        perm = " (KALICI)" if a.get("permanent") else ""
        return (f"Dosya Silme Onayi{perm}", f"Silinecek yol: {path[:90]}")

    if t == "kill_process":
        return ("Islem Sonlandirma Onayi", f"Kapatilacak surec: {a.get('target', '')}")

    if t == "system_control":
        act = str(a.get("action", "")).lower()
        if act in ("regedit", "sleep_pc", "lock_pc"):
            return ("Sistem Islem Onayi", f"Calistirilacak sistem komutu: {act}")

    if t == "run_powershell" or t == "terminal_run":
        cmd = str(a.get("command", ""))
        if _DANGEROUS_PS_RE.search(cmd):
            return ("Terminal Komut Onayi", f"Kritik komut: {cmd[:95]}")

    if t == "discord_action":
        act = str(a.get("action", "")).lower()
        if act in ("send_dm", "send_channel_message"):
            target = a.get("friend") or f"{a.get('server', '')}/{a.get('channel', '')}"
            msg = str(a.get("message", ""))[:60]
            return ("Mesaj Gonderme Onayi", f"Discord ({target}): {msg}")

    if t == "ui_tars.click":
        lbl = str(a.get("label", "")).lower()
        if any(k in lbl for k in ("sil", "delete", "satin al", "buy", "ode", "pay", "gonder", "send")):
            return ("Kritik Tiklama Onayi", f"Tiklanacak hedef: {lbl[:80]}")

    return None


def _capture_jpeg_b64(max_w: int = 1280) -> str:
    """Capture current screen as compact base64 JPEG data URL for fast local VLM inference."""
    img = win_tools.capture_screen_rgb()
    w, h = img.size
    if w > max_w:
        nh = max(1, int(h * (max_w / float(w))))
        img = img.resize((max_w, nh))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=72)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


_GUI_LOOP_SYSTEM = """Sen Kitsu GUIAgent'sin. Ekranda numarali [1],[2],[3] Set-of-Mark kutularini gorerek adim adim Windows gorevini tamamlarsin.
Her turda yalnizca TEK bir aksiyon uret ve hedefin gerceklesip gerceklesmedigini bir sonraki ekran goruntusunden dogrula.
Numarali kutu varsa click_id(id='12') kullan (en yuksek dogruluk). Yoksa 0..1000 koordinat ver.
Format:
Thought: <1 kisa cumle gozlem>
Action: click_id(id='12') | click(start_box='(x,y)') | left_double(start_box='(x,y)') | right_single(start_box='(x,y)') | drag(start_box='(x1,y1)', end_box='(x2,y2)') | scroll(start_box='(x,y)', direction='down'|'up') | type(content='...') | hotkey(key='ctrl+l') | wait() | finished(content='kisa sonuc')
Gorev tamamlaninca mutlaka Action: finished(content='...') dondur."""


def _emit_click_marker(tx, act: str, params: dict) -> None:
    from kitsu.lm_client import AgentEvent

    if act in ("click", "left_double", "right_single", "drag", "scroll"):
        pt = ui_tars_operator._parse_box(params.get("start_box", ""))
        if pt:
            tx.put(AgentEvent.ClickMarker(pt[0], pt[1], act))


def run_visual_gui_task(
    cfg,
    model: str,
    goal: str,
    tx,
    controller: Optional[AgentController] = None,
    max_steps: int = 8,
) -> str:
    """Visual multi-step GUIAgent loop: Screenshot -> Predict -> Confirm -> Highlight -> Act -> Verify."""
    from kitsu.lm_client import AgentEvent, call_lm_studio

    ctrl = controller or ACTIVE_CONTROLLER
    ctrl.reset()
    t0 = time.monotonic()
    recorded_steps: list[dict] = []
    step_history: list[str] = []
    status = "completed"
    final_msg = "Gorsel gorev tamamlandi."

    lim = max(1, min(int(max_steps), 12))
    for step in range(1, lim + 1):
        if not ctrl.wait_if_paused():
            status = "aborted"
            final_msg = "Gorev kullanici tarafindan durduruldu."
            break

        tx.put(AgentEvent.StepProgress(step, lim, "Ekran analiz ediliyor..."))
        tx.put(AgentEvent.State("watching", f"Adim {step}/{lim}: Ekran okunuyor"))

        active_win = win_tools.active_window_title()
        from kitsu import som_engine
        try:
            img_url, som_map = som_engine.capture_som_annotated("", max_items=35)
        except Exception:
            som_map = {}
            try:
                img_url = _capture_jpeg_b64()
            except Exception:
                img_url = ""
        elem_lines = "\n".join(
            f"[{eid}] ({e.get('type','')}) {e.get('name','')} @ ({e.get('x',0)},{e.get('y',0)})"
            for eid, e in list(som_map.items())[:25]
        )
        hist_txt = "\n".join(step_history[-5:]) if step_history else "(henuz adim yok)"

        user_text = (
            f"Hedef: {goal}\n"
            f"Aktif Pencere: {active_win}\n"
            f"Onceki Adimlar:\n{hist_txt}\n"
            f"Tiklanabilir UI Elemanlari:\n{elem_lines or '(yok)'}\n"
            "Siradaki tek aksiyonu ver."
        )
        if img_url:
            user_content = [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": img_url}},
            ]
        else:
            user_content = user_text

        msgs = [
            {"role": "system", "content": _GUI_LOOP_SYSTEM},
            {"role": "user", "content": user_content},
        ]

        try:
            data = call_lm_studio(cfg, model, msgs)
            content = str((data.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
        except Exception as e:
            status = "error"
            final_msg = f"VLM hatasi: {e}"
            break

        actions = ui_tars_operator.parse_ui_tars_actions(content)
        m_cid = re.search(r"\bclick_id\s*\(\s*(?:id\s*=\s*)?['\"]?(\d+)['\"]?\s*\)", content, re.I)
        if m_cid and int(m_cid.group(1)) in som_map:
            el = som_map[int(m_cid.group(1))]
            act, params = "click_som", {"id": int(m_cid.group(1)), "x": el["x"], "y": el["y"], "name": el["name"]}
        elif not actions:
            final_msg = content[:140] if content else "Aksiyon uretilemedi."
            break
        else:
            act, params = actions[0]
        if act == "finished":
            final_msg = params.get("content", "Gorev tamamlandi.")
            recorded_steps.append({"kind": "ui_tars", "act": act, "params": params, "result": final_msg})
            break

        # Human-in-the-loop safety gate
        sens = check_sensitive_action(f"ui_tars.{act}", {"label": content[:80], **params})
        if sens is not None:
            tx.put(AgentEvent.StepProgress(step, lim, "Onay bekleniyor..."))
            if not ctrl.request_approval(tx, sens[0], sens[1]):
                status = "rejected"
                final_msg = "Kritik islem reddedildi."
                break

        if not ctrl.wait_if_paused():
            status = "aborted"
            final_msg = "Gorev durduruldu."
            break

        tx.put(AgentEvent.StepProgress(step, lim, f"{act} uygulaniyor..."))
        tx.put(AgentEvent.State("acting", f"Adim {step}/{lim}: {act}"))
        if act == "click_som":
            tx.put(AgentEvent.ClickMarker(int(params["x"]), int(params["y"]), f"#{params['id']}"))
            time.sleep(0.18)
            win_tools.mouse_click_px(int(params["x"]), int(params["y"]), "left", 1)
            res = f"SoM #{params['id']} tiklandi: {params.get('name','')}"
        else:
            _emit_click_marker(tx, act, params)
            time.sleep(0.18)
            res = ui_tars_operator.execute_ui_tars_action(act, params)
        tx.put(AgentEvent.ToolLog(f"gui_agent.{act}", res))
        step_history.append(f"{step}. {act}({params}) -> {res}")
        recorded_steps.append({"kind": "ui_tars", "act": act, "params": params, "result": res})
        time.sleep(0.55)

    dur_ms = int((time.monotonic() - t0) * 1000)
    if recorded_steps:
        memory_db.save_agent_session(goal, status, dur_ms, recorded_steps)
    tx.put(AgentEvent.StepProgress(0, 0, ""))
    return final_msg


def replay_agent_session(
    query: str,
    tx=None,
    controller: Optional[AgentController] = None,
) -> str:
    """Replay a previously recorded multi-step agent session from SQLite."""
    from kitsu.lm_client import AgentEvent

    sess = memory_db.get_agent_session(query)
    if not sess:
        return "Kayitli ajan oturumu bulunamadi."
    steps = sess.get("steps") or []
    if not steps:
        return f"'{sess['goal']}' oturumunda tekrarlanacak adim yok."

    ctrl = controller or ACTIVE_CONTROLLER
    ctrl.reset()
    ran = 0
    total = len(steps)
    for idx, st in enumerate(steps, 1):
        if not ctrl.wait_if_paused():
            if tx:
                tx.put(AgentEvent.StepProgress(0, 0, ""))
            return f"Tekrar oynatma durduruldu ({ran}/{total} adim)."
        kind = st.get("kind", "ui_tars")
        if kind == "ui_tars":
            act = st.get("act", "")
            params = st.get("params") or {}
            if act == "finished":
                continue
            if tx:
                tx.put(AgentEvent.StepProgress(idx, total, f"Tekrar: {act}"))
                _emit_click_marker(tx, act, params)
            time.sleep(0.18)
            ui_tars_operator.execute_ui_tars_action(act, params)
            ran += 1
            time.sleep(0.45)
        elif kind == "tool":
            tname = st.get("name", "")
            targs = st.get("arguments") or {}
            if tname:
                if tx:
                    tx.put(AgentEvent.StepProgress(idx, total, f"Tekrar: {tname}"))
                win_tools.execute_tool(tname, targs)
                ran += 1
                time.sleep(0.35)
    if tx:
        tx.put(AgentEvent.StepProgress(0, 0, ""))
    return f"'{sess['goal']}' oturumu tekrarlandi ({ran} adim)."
