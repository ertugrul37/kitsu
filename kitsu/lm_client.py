"""LM Studio client and agent loop (port of src/lm_client.rs).

AgentEvent: small object with ``kind`` and ``payload`` (tuple). Kinds:
  State(mood, status)  -> kind="State",   payload=(mood, status)
  ToolLog(name, res)   -> kind="ToolLog", payload=(name, res)
  Reply(msg)           -> kind="Reply",   payload=(msg,)
  Finished             -> kind="Finished", payload=()
Events are put on a queue.Queue passed to run_agent_turn.
"""
from __future__ import annotations

import json
import re

import requests

SYSTEM_PROMPT = """Sen Kitsu'sun, Windows bilgisayarini kontrol eden hizli ve samimi tilki asistanisin. Emoji kullanma.
COK KISA VE DOGAL OL: En fazla 1 kisa cumle (max 10-12 kelime) ile cevap ver. "Size nasil yardimci olabilirim?", "Elbette" gibi robotik kaliplar YASAK.
SOHBET: Selamlama/sohbette ASLA arac cagirma, cok kisa yanit ver.
ARAC: Sadece gercek islem istendiginde tek blok cagir:
```tool_call
{"name": "ARAC", "arguments": {...}}
```
Araclar:
- open_app: {"target":"Discord"|"Spotify"|...} | open_file: {"path":"dosya_adi"}
- inspect_ui_elements / read_screen_text: {"window_title":""}
- gui_agent_task: {"goal":"cok adimli gorsel gorev","max_steps":8} (SoM numarali gorsel ajan dongusu)
- plan_and_execute: {"goal":"karmasik gorev"} (Uzman alt-ajan planlayici + oz-degerlendirme)
- observe_ui: {"query":"","window_title":""} | act_ui: {"instruction":"","window_title":"","background":false} | extract_structured: {"window_title":"","fields":[]}
- background_uia_action: {"window_title":"","element_name":"","action":"invoke"|"set_value","value":""}
- browser_action: {"action":"open"|"read_page"|"extract_links"|"click_text"|"fill_input"|"list_tabs"|"new_tab"|"close_tab"|"back"|"refresh","url":"","text":"","value":""}
- terminal_run: {"command":"","cwd":"","timeout":45} | run_powershell: {"command":""}
- str_replace_editor: {"command":"view"|"str_replace"|"insert"|"undo","path":"","old_str":"","new_str":""}
- document_read: {"path":""} | document_create: {"path":"","title":"","content":""}
- schedule_task: {"label":"","prompt":"","delay_minutes":10,"at_hhmm":"","interval_minutes":0} | list_scheduled_tasks / cancel_scheduled_task: {"id":1}
- adb_action: {"action":"devices"|"open_app"|"tap"|"swipe"|"type"|"key"|"ui_dump","target":"","x":0,"y":0,"text":""}
- mcp_list_tools: {"server":""} | mcp_call_tool: {"server":"","tool":"","arguments":{}}
- list_sessions: {"limit":10} | replay_session: {"query":""}
- write_in_app: {"text":"","app_title":"","new_file":false,"save":false,"press_enter":false}
- system_control: {"action":"volume_up"|"volume_down"|"volume_mute"|"volume_max"|"media_play_pause"|"media_next"|"media_prev"|"start_menu"|"show_desktop"|"lock_pc"|"this_pc"|"recycle_bin"|"regedit"|"task_manager"|"control_panel"|"device_manager"|"services"|"windows_update"|"windows_settings"|"sound_settings"|"display_settings"|"network_settings"|"bluetooth_settings"|"sleep_pc","steps":5}
- discord_action: {"action":"join_voice"|"open_server"|"send_channel_message"|"send_dm"|"leave_voice"|"toggle_mute","server":"","voice_channel":"","channel":"","friend":"","message":""}
- play_youtube: {"query":""} | web_search: {"query":"","site":"google"|"youtube"|"wikipedia"|"maps"|"spotify"} | find_and_click: {"query":"","action":"click"|"double_click"|"right_click"|"move"}
- open_folder / create_folder / list_directory / close_folder / delete_path / read_file_text / write_file_text
- list_installed_apps / get_default_apps / list_processes / kill_process / list_windows / window_action / get_system_info / capture_screen / save_screenshot
- mouse_click / mouse_move / mouse_drag / mouse_scroll / keyboard_type / keyboard_press / keyboard_hotkey / clipboard_get / clipboard_set / wait
- query_memory / learn_fact / create_skill / run_skill / replay_workflow"""


class AgentEvent:
    __slots__ = ("kind", "payload")

    def __init__(self, kind: str, *payload):
        self.kind = kind
        self.payload = tuple(payload)

    @staticmethod
    def State(mood: str, status: str) -> "AgentEvent":
        return AgentEvent("State", mood, status)

    @staticmethod
    def ToolLog(name: str, res: str) -> "AgentEvent":
        return AgentEvent("ToolLog", name, res)

    @staticmethod
    def Reply(msg: str) -> "AgentEvent":
        return AgentEvent("Reply", msg)

    @staticmethod
    def Finished() -> "AgentEvent":
        return AgentEvent("Finished")

    @staticmethod
    def StepProgress(step: int, total: int, label: str) -> "AgentEvent":
        return AgentEvent("StepProgress", int(step), int(total), str(label))

    @staticmethod
    def ClickMarker(x: int, y: int, label: str = "") -> "AgentEvent":
        return AgentEvent("ClickMarker", int(x), int(y), str(label))

    @staticmethod
    def ApprovalRequest(req_id: str, title: str, detail: str) -> "AgentEvent":
        return AgentEvent("ApprovalRequest", str(req_id), str(title), str(detail))

    def __iter__(self):
        yield self.kind
        yield from self.payload

    def __repr__(self) -> str:
        return f"AgentEvent({self.kind}, {self.payload!r})"


def strip_emojis(s: str) -> str:
    return "".join(c for c in s if ord(c) < 0x2600).strip()


def fetch_models(base_url: str, api_key: str) -> list[str]:
    """Return model ids. Raises on failure (Rust returned Err)."""
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    resp = requests.get(url, headers=headers, timeout=3)
    val = resp.json()
    data = val.get("data") if isinstance(val, dict) else None
    out = []
    if isinstance(data, list):
        for m in data:
            if isinstance(m, dict) and isinstance(m.get("id"), str):
                out.append(m["id"])
    return out


def _try_direct_app_launch(user_text: str):
    raw = user_text.strip()
    low = raw.lower()
    if len(raw.encode("utf-8")) > 48:
        return None
    skip = [
        " ve ", " sonra ", "klasor", "klasör", "youtube", "muzik", "müzik", "sarki", "şarkı",
        "sesli", "sunucu", "sohbet", "ekran", "dosya", "masaustu", "masaüstü", "logo", "fare",
        "mause", "google", "ara", "bul", "kapat", "sil", "yaz",
    ]
    if any(s in low for s in skip):
        return None
    m = re.match(r"^(.+?)\s+(?:ac|aç|calistir|çalıştır|baslat|başlat)[.!?]*$", low, re.I)
    if not m:
        return None
    cand = m.group(1).strip()
    if len(cand.encode("utf-8")) < 2:
        return None
    try:
        from kitsu import app_indexer
        found = app_indexer.find_best_app(cand, False)
    except Exception:
        return None
    return cand if found else None


def _push_obj(obj, out: list) -> None:
    if not isinstance(obj, dict):
        return
    name = ""
    for k in ("name", "tool", "action"):
        if k in obj:
            v = obj[k]
            name = v if isinstance(v, str) else ""
            break
    if not name:
        return
    args = None
    for k in ("arguments", "args", "parameters"):
        if k in obj:
            args = obj[k]
            break
    if args is None:
        args = {k: v for k, v in obj.items() if k not in ("name", "tool", "action")}
    out.append((name, args))


def extract_tool_calls(content: str) -> list:
    calls: list = []
    for m in re.finditer(r"```(?:tool_call|json)?\s*(\{.*?\})\s*```", content, re.S):
        try:
            _push_obj(json.loads(m.group(1)), calls)
        except Exception:
            pass
    if not calls:
        for m in re.finditer(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", content, re.S):
            try:
                _push_obj(json.loads(m.group(1)), calls)
            except Exception:
                pass
    if not calls and "{" in content and "}" in content:
        s, e = content.find("{"), content.rfind("}")
        if s <= e:
            try:
                _push_obj(json.loads(content[s:e + 1]), calls)
            except Exception:
                pass
    return calls


_FILLER_RE = re.compile(
    r"(?:,?\s*(?:size\s+nas[ıi]l\s+yard[ıi]mc[ıi]\s+olabilirim|sana\s+nas[ıi]l\s+yard[ıi]mc[ıi]\s+olabilirim|"
    r"ba[sş]ka\s+bir\s+(?:iste[gğ]iniz|konuda|yard[ıi]m)[^.!?]*|how\s+can\s+i\s+help\s+you[^.!?]*|"
    r"let\s+me\s+know\s+if\s+you\s+need[^.!?]*)[.!?]?)",
    re.I,
)


def _shorten_reply(text: str, max_chars: int = 110) -> str:
    """Keep assistant replies ultra-short, natural, and free of robotic customer-service filler."""
    s = strip_emojis(text or "")
    s = re.sub(r"<think>.*?</think>", " ", s, flags=re.S | re.I)
    s = re.sub(r"^\s*Thought\s*:.*?(?:\n|$)", "", s, flags=re.I | re.M)
    s = _FILLER_RE.sub("", s)
    s = " ".join(s.split()).strip(" ,;-")
    if not s:
        return ""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", s) if p.strip()]
    out = parts[0] if parts else s
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-") + "."
    return out


def call_lm_studio(cfg, model: str, messages: list, max_tokens: int | None = None) -> dict:
    """Raises RuntimeError/requests exceptions on failure."""
    url = cfg.lm_studio_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {cfg.api_key}"}

    def send(msgs):
        last_u = next((str(m.get("content", "")) for m in reversed(msgs) if m.get("role") == "user"), "").lower()
        is_heavy = any(k in last_u for k in ("kodu yaz", "kod yaz", "write code", "script yaz", "html yaz", "python ile", "rapor", "belge olustur", "plan"))
        toks = max_tokens if max_tokens is not None else (900 if is_heavy else 320)
        payload = {
            "model": model,
            "messages": msgs,
            "temperature": cfg.temperature,
            "repeat_penalty": 1.15,
            "frequency_penalty": 0.3,
            "max_tokens": toks,
        }
        return requests.post(url, headers=headers, json=payload, timeout=90)

    resp = send(messages)
    if resp.status_code == 400:
        body = resp.text
        if "image" in body.lower():
            stripped = []
            for m in messages:
                c = m.get("content")
                if isinstance(c, list):
                    txt = "\n".join(p["text"] for p in c if isinstance(p, dict) and isinstance(p.get("text"), str))
                    nm = dict(m)
                    nm["content"] = txt
                    stripped.append(nm)
                else:
                    stripped.append(m)
            return send(stripped).json()
        raise RuntimeError(f"LM Studio HTTP 400: {body}")
    return resp.json()


def _msg_of(data) -> dict:
    try:
        m = data["choices"][0]["message"]
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _s(v) -> str:
    return v.strip() if isinstance(v, str) else ""


_ONE_SHOT = {
    "open_app", "open_file", "open_folder", "close_folder", "save_screenshot", "create_folder",
    "play_youtube", "web_search", "find_and_click", "discord_action", "system_control", "write_in_app",
}


def _try_direct_system_control(user_text: str):
    """Instant (<10ms) Turkish & English Windows system control fast-path."""
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    low = user_text.translate(tr_map).lower().strip()
    if "discord" in low:
        return None
    rules = [
        (("sesi fulle", "sesi sonuna kadar", "sesi maksimum", "max volume"), ("volume_max", 25)),
        (("sesi ac", "ses ac", "sesi artir", "sesi yukselt", "volume up"), ("volume_up", 6)),
        (("sesi kis", "ses kis", "sesi azalt", "sesi dusur", "volume down"), ("volume_down", 6)),
        (("sesi kapat", "ses kapat", "sesi sustur", "sessize al", "mute"), ("volume_mute", 1)),
        (("sonraki sarki", "sonraki parca", "next track", "next song"), ("media_next", 1)),
        (("onceki sarki", "onceki parca", "previous track", "prev song"), ("media_prev", 1)),
        (("muzigi durdur", "sarkiyi durdur", "play pause", "duraklat"), ("media_play_pause", 1)),
        (("baslati ac", "windows baslati ac", "baslat menusu", "open start"), ("start_menu", 1)),
        (("masaustunu goster", "show desktop"), ("show_desktop", 1)),
        (("ekrani kilitle", "bilgisayari kilitle", "lock pc"), ("lock_pc", 1)),
        (("bilgisayarimi ac", "bu bilgisayari ac", "bilgisayarim ac", "open this pc"), ("this_pc", 1)),
        (("geri donusum", "cop kutusunu ac", "recycle bin"), ("recycle_bin", 1)),
        (("kayit defterini ac", "kayit defteri", "regedit"), ("regedit", 1)),
        (("gorev yoneticisi", "task manager"), ("task_manager", 1)),
        (("denetim masasi", "control panel"), ("control_panel", 1)),
        (("aygit yoneticisi", "device manager"), ("device_manager", 1)),
        (("hizmetleri ac", "services"), ("services", 1)),
        (("bilgisayari update", "windows update", "windows guncelle", "bilgisayari guncelle", "guncellemeleri ac", "guncelleme denetle"), ("windows_update", 1)),
        (("ses ayarlar", "sound settings"), ("sound_settings", 1)),
        (("ekran ayarlar", "display settings"), ("display_settings", 1)),
        (("ag ayarlar", "wifi ayarlar", "network settings"), ("network_settings", 1)),
        (("bluetooth ayarlar", "bluetooth ac", "bluetooth settings"), ("bluetooth_settings", 1)),
        (("windows ayarlar", "ayarlari ac", "open settings"), ("windows_settings", 1)),
        (("uyku moduna al", "bilgisayari uyut", "sleep pc"), ("sleep_pc", 1)),
    ]
    for triggers, result in rules:
        if any(t in low for t in triggers):
            return result
    return None


def _try_direct_desktop_open(user_text: str):
    """Fast-path: if user asks to open a file/folder/shortcut by name (even without saying 'masaüstü'), check Desktop/Downloads/Documents."""
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    low = user_text.translate(tr_map).lower().strip()
    if not any(v in low for v in ("ac", "baslat", "calistir", "goster")):
        return None
    # Don't intercept web/YouTube/Discord commands
    if any(b in low for b in ("youtube", "google", "ara", "discord", "sesli", "ekran", "mesaj")):
        return None
    explicit_file = any(k in low for k in ("masaustu", "desktop", "dosya", "klasor", "belge", "pdf", "resim", "video"))
    from kitsu import win_tools
    if explicit_file:
        return win_tools.find_desktop_item(user_text)
    # If not an explicit file keyword, let installed apps win first; otherwise check Desktop/Downloads/Documents
    if _try_direct_app_launch(user_text):
        return None
    return win_tools.find_desktop_item(user_text)


def _try_small_talk(user_text: str, lang: str) -> str | None:
    """Instant friendly reply for pure greetings/thanks so GUI-specialist models like UI-TARS never misfire tools."""
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    low = re.sub(r"[^a-z0-9\s]+", " ", user_text.translate(tr_map).lower()).strip()
    low = " ".join(low.split())
    if len(low) > 28:
        return None
    greets = {"merhaba", "selam", "selamlar", "slm", "mrb", "hey", "hey kitsu", "merhaba kitsu", "selam kitsu",
              "hello", "hi", "hi kitsu", "hello kitsu", "hallo", "hola", "bonjour", "privet"}
    how_are = {"nasilsin", "naber", "ne haber", "nasil gidiyor", "how are you", "wie gehts"}
    thanks = {"tesekkurler", "tesekkur ederim", "sagol", "sag ol", "eyvallah", "thanks", "thank you", "danke"}
    en = (lang or "tr").lower() != "tr"
    if low in greets:
        return "Hello!" if en else "Merhaba!"
    if low in how_are:
        return "Doing great, you?" if en else "Iyiyim, sen?"
    if low in thanks:
        return "You are welcome." if en else "Rica ederim."
    return None


def run_agent_turn(cfg, history: list, user_text: str, live_context: str, tx) -> list:
    """Run one agent turn; put AgentEvents on queue ``tx``; return new history."""
    from kitsu import memory_db, win_tools

    history = list(history)
    put = tx.put

    chat_hi = _try_small_talk(user_text, getattr(cfg, "language", "tr"))
    if chat_hi is not None:
        put(AgentEvent.Reply(chat_hi))
        put(AgentEvent.State("happy", "Hazir"))
        put(AgentEvent.Finished())
        return history

    sys_hit = _try_direct_system_control(user_text)
    if sys_hit is not None:
        act, st = sys_hit
        put(AgentEvent.State("acting", f"Sistem: {act}"))
        res = win_tools.execute_tool("system_control", {"action": act, "steps": st})
        res = res[0] if isinstance(res, tuple) else res
        put(AgentEvent.ToolLog("system_control", res))
        put(AgentEvent.Reply(res))
        put(AgentEvent.State("happy", "Hazir"))
        put(AgentEvent.Finished())
        return history

    desk_hit = _try_direct_desktop_open(user_text)
    if desk_hit is not None:
        put(AgentEvent.State("acting", f"Aciliyor: {desk_hit.name}"))
        res = win_tools.execute_tool("open_file", {"path": str(desk_hit)})
        res = res[0] if isinstance(res, tuple) else res
        put(AgentEvent.ToolLog("open_file", res))
        put(AgentEvent.Reply(res))
        put(AgentEvent.State("happy", "Hazir"))
        put(AgentEvent.Finished())
        return history

    direct = _try_direct_app_launch(user_text)
    if direct:
        put(AgentEvent.State("acting", f"Aciliyor: {direct}"))
        res = win_tools.execute_tool("open_app", {"target": direct})
        res = res[0] if isinstance(res, tuple) else res
        put(AgentEvent.ToolLog("open_app", res))
        put(AgentEvent.Reply(res))
        put(AgentEvent.State("happy", "Hazir"))
        put(AgentEvent.Finished())
        return history

    if cfg.model.strip():
        model = cfg.model.strip()
    else:
        try:
            ms = fetch_models(cfg.lm_studio_url, cfg.api_key)
        except Exception:
            ms = []
        if not ms:
            put(AgentEvent.State("error", "LM Studio kapali"))
            put(AgentEvent.Reply("LM Studio bagli degil. Local Server'i baslat."))
            put(AgentEvent.Finished())
            return history
        model = ms[0]

    from kitsu.i18n import get_lang
    from kitsu import workspace_tools
    lang_rule = get_lang(getattr(cfg, "language", "tr"))["llm_rule"]
    learned = memory_db.build_self_learning_context()
    md_skills = workspace_tools.match_markdown_skill_context(user_text)
    base_sys = f"{SYSTEM_PROMPT}\nDIL KURALI: {lang_rule}"
    extra = "\n\n".join(x for x in (learned, md_skills) if x)
    full_sys = base_sys if not extra else f"{base_sys}\n\n{extra}"
    sysmsg = {"role": "system", "content": full_sys}
    if not history:
        history.append(sysmsg)
    else:
        history[0] = sysmsg

    # Pre-read screen/PDF text automatically when user asks to read/summarize what's on screen!
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    u_low = user_text.translate(tr_map).lower()
    screen_block = ""
    if any(k in u_low for k in ("ekrani oku", "ekranda ne var", "pdf de neler", "pdfde neler", "sayfayi ozetle", "ekrani ozetle", "mailleri oku", "read screen")):
        from kitsu import ui_tars_operator
        put(AgentEvent.State("watching", "Ekran okunuyor..."))
        stxt = ui_tars_operator.read_screen_text("")
        if stxt:
            screen_block = f"[EKRANDAN OKUNAN METIN]\n{stxt[:2200]}\n\n"

    if not live_context.strip():
        prompt = f"{screen_block}{user_text}" if screen_block else user_text
    else:
        last3 = live_context.splitlines()[-3:]
        prompt = f"{screen_block}[Canli Ekran]\n" + "\n".join(last3) + "\n\n[Istek]\n" + user_text
    history.append({"role": "user", "content": prompt})
    if len(history) > 9:
        history = [history[0]] + history[-8:]

    from kitsu import gui_agent
    ctrl = gui_agent.ACTIVE_CONTROLLER
    ctrl.reset()

    done_one_shot: dict = {}
    recorded_session_steps: list[dict] = []
    turn_t0 = __import__("time").monotonic()
    steps = max(1, min(10, int(cfg.max_agent_steps)))
    for step in range(steps):
        if not ctrl.wait_if_paused():
            put(AgentEvent.StepProgress(0, 0, ""))
            put(AgentEvent.Reply("Islem durduruldu."))
            put(AgentEvent.State("idle", "Hazir"))
            put(AgentEvent.Finished())
            return history

        put(AgentEvent.StepProgress(step + 1, steps, "Dusunuyor..."))
        put(AgentEvent.State("thinking", f"Dusunuyor ({step + 1})"))
        try:
            data = call_lm_studio(cfg, model, history)
        except Exception as e:
            put(AgentEvent.StepProgress(0, 0, ""))
            put(AgentEvent.State("error", "Hata"))
            put(AgentEvent.Reply(f"LM Studio hatasi: {e}"))
            put(AgentEvent.Finished())
            return history

        msg = _msg_of(data)
        content = _s(msg.get("content"))
        reasoning = _s(msg.get("reasoning_content"))
        calls = extract_tool_calls(content)
        if not calls and "Action:" in content:
            from kitsu import ui_tars_operator
            tars_acts = ui_tars_operator.parse_ui_tars_actions(content)
            if tars_acts:
                logs = []
                for act, params in tars_acts:
                    if not ctrl.wait_if_paused():
                        logs.append("Durduruldu.")
                        break
                    sens = gui_agent.check_sensitive_action(f"ui_tars.{act}", {"label": content[:80], **params})
                    if sens is not None and not ctrl.request_approval(tx, sens[0], sens[1]):
                        logs.append("Islem reddedildi.")
                        break
                    gui_agent._emit_click_marker(tx, act, params)
                    put(AgentEvent.State("acting", f"UI-TARS: {act}"))
                    res = ui_tars_operator.execute_ui_tars_action(act, params)
                    put(AgentEvent.ToolLog(f"ui_tars.{act}", res))
                    recorded_session_steps.append({"kind": "ui_tars", "act": act, "params": params, "result": res})
                    logs.append(res)
                if recorded_session_steps:
                    dur = int((__import__("time").monotonic() - turn_t0) * 1000)
                    memory_db.save_agent_session(user_text, "completed", dur, recorded_session_steps)
                put(AgentEvent.StepProgress(0, 0, ""))
                reply = " ".join(logs)[:240]
                put(AgentEvent.Reply(reply))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history
        if not calls and not content and reasoning:
            calls = extract_tool_calls(reasoning)
            if not calls:
                content = reasoning

        if not calls and not content and len(history) > 2:
            history = [history[0], {"role": "user", "content": user_text}]
            try:
                d2 = call_lm_studio(cfg, model, history)
                content = _s(_msg_of(d2).get("content"))
                calls = extract_tool_calls(content)
            except Exception:
                pass

        history.append({"role": "assistant", "content": content})

        if not calls:
            if len(recorded_session_steps) >= 2:
                dur = int((__import__("time").monotonic() - turn_t0) * 1000)
                memory_db.save_agent_session(user_text, "completed", dur, recorded_session_steps)
            put(AgentEvent.StepProgress(0, 0, ""))
            clean = _shorten_reply(content)
            put(AgentEvent.Reply(clean or "Model bos yanit dondurdu."))
            put(AgentEvent.State("happy", "Hazir"))
            put(AgentEvent.Finished())
            return history

        for tname, targs in calls:
            if not ctrl.wait_if_paused():
                put(AgentEvent.StepProgress(0, 0, ""))
                put(AgentEvent.Reply("Islem durduruldu."))
                put(AgentEvent.State("idle", "Hazir"))
                put(AgentEvent.Finished())
                return history

            if tname == "gui_agent_task":
                goal = str((targs or {}).get("goal", "") or user_text)
                msteps = int((targs or {}).get("max_steps", 8) or 8)
                res_txt = gui_agent.run_visual_gui_task(cfg, model, goal, tx, ctrl, max_steps=msteps)
                put(AgentEvent.Reply(_shorten_reply(res_txt) or res_txt))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history

            if tname == "plan_and_execute":
                from kitsu import workforce
                goal = str((targs or {}).get("goal", "") or user_text)
                res_txt = workforce.run_planned_workforce(cfg, model, goal, tx, controller=ctrl)
                put(AgentEvent.Reply(_shorten_reply(res_txt) or res_txt))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history

            if tname == "replay_session":
                q = str((targs or {}).get("query", "") or (targs or {}).get("id", ""))
                res_txt = gui_agent.replay_agent_session(q, tx=tx, controller=ctrl)
                put(AgentEvent.ToolLog("replay_session", res_txt))
                put(AgentEvent.Reply(res_txt))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history

            if tname in done_one_shot:
                put(AgentEvent.StepProgress(0, 0, ""))
                put(AgentEvent.Reply(done_one_shot[tname]))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history

            sens = gui_agent.check_sensitive_action(tname, targs if isinstance(targs, dict) else {})
            if sens is not None:
                put(AgentEvent.StepProgress(step + 1, steps, "Onay bekleniyor..."))
                if not ctrl.request_approval(tx, sens[0], sens[1]):
                    put(AgentEvent.StepProgress(0, 0, ""))
                    put(AgentEvent.Reply("Islem onaylanmadi, iptal edildi."))
                    put(AgentEvent.State("idle", "Hazir"))
                    put(AgentEvent.Finished())
                    return history

            if tname == "mouse_click" and isinstance(targs, dict):
                try:
                    px, py = win_tools.norm_to_px(float(targs.get("x", 500)), float(targs.get("y", 500)))
                    put(AgentEvent.ClickMarker(px, py, "click"))
                except Exception:
                    pass

            put(AgentEvent.StepProgress(step + 1, steps, f"{tname}..."))
            put(AgentEvent.State("acting", f"{tname}..."))
            try:
                r = win_tools.execute_tool(tname, targs)
                res_txt = r[0] if isinstance(r, tuple) else r
            except Exception as e:
                res_txt = f"Arac hatasi: {e}"
            put(AgentEvent.ToolLog(tname, res_txt))
            recorded_session_steps.append({"kind": "tool", "name": tname, "arguments": targs, "result": res_txt[:160]})
            if tname in _ONE_SHOT:
                done_one_shot[tname] = res_txt
            history.append({
                "role": "user",
                "content": f"[Arac sonucu: {tname}]\n{res_txt}\nGorev bittiyse kullaniciya 1 kisa cumleyle ozet ver.",
            })

    if len(recorded_session_steps) >= 2:
        dur = int((__import__("time").monotonic() - turn_t0) * 1000)
        memory_db.save_agent_session(user_text, "completed", dur, recorded_session_steps)
    put(AgentEvent.StepProgress(0, 0, ""))
    put(AgentEvent.Reply("Islem tamamlandi."))
    put(AgentEvent.State("idle", "Hazir"))
    put(AgentEvent.Finished())
    return history
