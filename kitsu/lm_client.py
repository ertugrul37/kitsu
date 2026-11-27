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

SYSTEM_PROMPT = """Sen Kitsu'sun, Windows bilgisayarini kontrol eden kurnaz, hizli ve yerel tilki yapay zeka asistanisin. Emoji kullanma.
KISA VE NET OL: Kullaniciya her zaman en fazla 1-2 kisa cumleyle (maksimum 25 kelime) dogrudan cevap ver; asla uzun aciklama yapma.
KURAL: Islem istendiginde once mutlaka asagidaki formatta arac cagir, sonuc gelmeden "yaptim" deme:
```tool_call
{"name": "ARAC_ADI", "arguments": {...}}
```

Araclar:
- open_app: {"target": "Discord"|"Spotify"|"Chrome"|...} (Uygulama icin ASLA URL yazma, adini yaz)
- open_file: {"path": "Desktop/dosya_adi"|"dosya_adi"} (Masaustundeki dosya, klasor veya kisayolu dogrudan acar; bunun icin ASLA notepad acma!)
- write_in_app: {"text": "yazilacak kod veya terminal komutu", "app_title": "Visual Studio Code"|"Komut"|"", "new_file": false, "save": false, "press_enter": false} (Kod yazmak veya terminal/CMD komutu calistirmak icin BUNU kullan; terminal komutlari icin ASLA system_control kullanma!)
- system_control: {"action": "volume_up"|"volume_down"|"volume_mute"|"volume_max"|"media_play_pause"|"media_next"|"media_prev"|"start_menu"|"show_desktop"|"lock_pc"|"this_pc"|"recycle_bin"|"regedit"|"task_manager"|"control_panel"|"device_manager"|"services"|"windows_update"|"windows_settings"|"sound_settings"|"display_settings"|"network_settings"|"bluetooth_settings"|"sleep_pc", "steps": 5}
- discord_action: {"action": "join_voice"|"open_server"|"send_channel_message"|"send_dm"|"leave_voice"|"toggle_mute", "server": "", "voice_channel": "", "channel": "", "friend": "", "message": ""}
- play_youtube: {"query": "sarki/video adi"}
- web_search: {"query": "...", "site": "google"|"youtube"|"wikipedia"|"maps"|"spotify"}
- find_and_click: {"query": "PUBG"|"buton/logo adi", "action": "move"|"click"|"double_click"|"right_click"}
- open_folder / create_folder / list_directory: {"path": "Desktop"|"..."}
- close_folder: {"title": ""} | delete_path: {"path": "...", "permanent": false}
- read_file_text: {"path": "..."} | write_file_text: {"path": "...", "content": "..."}
- list_installed_apps: {"filter_name": "", "limit": 50} | get_default_apps: {}
- list_processes: {"sort_by": "memory"|"cpu", "limit": 15} | kill_process: {"target": "exe/PID"}
- list_windows: {} | window_action: {"title": "...", "action": "focus"|"close"|"minimize"|"maximize"}
- get_system_info: {} | capture_screen: {} | save_screenshot: {"path": "Desktop"}
- mouse_click / mouse_move: {"x": 500, "y": 500} | mouse_scroll: {"amount": -400}
- keyboard_type: {"text": "...", "press_enter": false} | keyboard_press: {"key": "enter"} | keyboard_hotkey: {"keys": ["ctrl","c"]}
- run_powershell: {"command": "..."} | clipboard_get: {} | clipboard_set: {"text": "..."} | wait: {"seconds": 1}
- query_memory: {"topic": "desktop"|"apps"|"system"|"defaults"|"history"|"activity"|"workflows"|"learned"|"skills", "search": ""}
- learn_fact: {"category": "tercih", "content": "..."} | create_skill / run_skill / replay_workflow: {"name": "..."}

Ornekler:
Kullanici: Discord'da Ahmet'e selam yaz -> ```tool_call
{"name": "discord_action", "arguments": {"action": "send_dm", "friend": "Ahmet", "message": "selam"}}
```
Kullanici: Discord'da Ekip sunucusu genel chatine merhaba yaz -> ```tool_call
{"name": "discord_action", "arguments": {"action": "send_channel_message", "server": "Ekip", "channel": "genel", "message": "merhaba"}}
```"""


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


def call_lm_studio(cfg, model: str, messages: list) -> dict:
    """Raises RuntimeError/requests exceptions on failure."""
    url = cfg.lm_studio_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {cfg.api_key}"}

    def send(msgs):
        last_u = next((str(m.get("content", "")) for m in reversed(msgs) if m.get("role") == "user"), "").lower()
        is_code_req = any(k in last_u for k in ("kod", "yaz", "code", "script", "python", "html", "css", "js", "fonksiyon", "class"))
        payload = {
            "model": model,
            "messages": msgs,
            "temperature": cfg.temperature,
            "repeat_penalty": 1.15,
            "frequency_penalty": 0.3,
            "max_tokens": 900 if is_code_req else 220,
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


def run_agent_turn(cfg, history: list, user_text: str, live_context: str, tx) -> list:
    """Run one agent turn; put AgentEvents on queue ``tx``; return new history."""
    from kitsu import memory_db, win_tools

    history = list(history)
    put = tx.put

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
    lang_rule = get_lang(getattr(cfg, "language", "tr"))["llm_rule"]
    learned = memory_db.build_self_learning_context()
    base_sys = f"{SYSTEM_PROMPT}\nDIL KURALI: {lang_rule}"
    full_sys = base_sys if not learned else f"{base_sys}\n\n{learned}"
    sysmsg = {"role": "system", "content": full_sys}
    if not history:
        history.append(sysmsg)
    else:
        history[0] = sysmsg

    if not live_context.strip():
        prompt = user_text
    else:
        last3 = live_context.splitlines()[-3:]
        prompt = "[Canli Ekran]\n" + "\n".join(last3) + "\n\n[Istek]\n" + user_text
    history.append({"role": "user", "content": prompt})
    if len(history) > 9:
        history = [history[0]] + history[-8:]

    done_one_shot: dict = {}
    steps = max(1, min(10, int(cfg.max_agent_steps)))
    for step in range(steps):
        put(AgentEvent.State("thinking", f"Dusunuyor ({step + 1})"))
        try:
            data = call_lm_studio(cfg, model, history)
        except Exception as e:
            put(AgentEvent.State("error", "Hata"))
            put(AgentEvent.Reply(f"LM Studio hatasi: {e}"))
            put(AgentEvent.Finished())
            return history

        msg = _msg_of(data)
        content = _s(msg.get("content"))
        reasoning = _s(msg.get("reasoning_content"))
        calls = extract_tool_calls(content)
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
            clean = strip_emojis(content)
            put(AgentEvent.Reply(clean or "Model bos yanit dondurdu."))
            put(AgentEvent.State("happy", "Hazir"))
            put(AgentEvent.Finished())
            return history

        for tname, targs in calls:
            if tname in done_one_shot:
                put(AgentEvent.Reply(done_one_shot[tname]))
                put(AgentEvent.State("happy", "Hazir"))
                put(AgentEvent.Finished())
                return history
            put(AgentEvent.State("acting", f"{tname}..."))
            try:
                r = win_tools.execute_tool(tname, targs)
                res_txt = r[0] if isinstance(r, tuple) else r
            except Exception as e:
                res_txt = f"Arac hatasi: {e}"
            put(AgentEvent.ToolLog(tname, res_txt))
            if tname in _ONE_SHOT:
                done_one_shot[tname] = res_txt
            history.append({
                "role": "user",
                "content": f"[Arac sonucu: {tname}]\n{res_txt}\nGorev bittiyse kullaniciya 1 kisa cumleyle ozet ver.",
            })

    put(AgentEvent.Reply("Islem tamamlandi."))
    put(AgentEvent.State("idle", "Hazir"))
    put(AgentEvent.Finished())
    return history
