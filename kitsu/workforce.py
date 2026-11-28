"""Hierarchical Planner, Multi-Agent Specialist Workforce Router, and Self-Evaluator.

Inspired by Simular Agent-S, FoundationAgents OpenManus, and Eigent Workforce.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from kitsu import memory_db, win_tools

_ROLES = {
    "document": "Sen Kitsu Belge Uzmanisin. document_read, document_create ve str_replace_editor kullanarak .docx/.xlsx/.csv/.pdf/.md dosyalarini oku veya uret.",
    "developer": "Sen Kitsu Kod Uzmanisin. terminal_run, str_replace_editor ve write_in_app kullanarak kodu duzenle, calistir ve hata varsa duzelt.",
    "browser": "Sen Kitsu Tarayici Uzmanisin. browser_action (open, read_page, extract_links, click_text, fill_input) ile web gorevini tamamla.",
    "desktop": "Sen Kitsu Masaustu Uzmanisin. observe_ui, act_ui, background_uia_action, open_app ve open_file ile Windows arayuzunu yonet.",
}


def route_specialist(subtask: str) -> str:
    low = (subtask or "").lower()
    if any(k in low for k in (".docx", ".xlsx", ".csv", ".pdf", "belge", "rapor", "word", "excel", "ozetle", "dosya olustur")):
        return "document"
    if any(k in low for k in ("python", "kod", "script", "terminal", "hata", "test", "git", "derle", "run")):
        return "developer"
    if any(k in low for k in ("http", "web", "tarayici", "site", "sekme", "link", "google", "youtube")):
        return "browser"
    return "desktop"


def _parse_plan_steps(raw: str) -> list[dict]:
    try:
        m = re.search(r"\[.*\]", raw, re.S)
        if m:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                out = []
                for it in arr[:6]:
                    if isinstance(it, dict) and it.get("step"):
                        role = str(it.get("role", "")).lower()
                        if role not in _ROLES:
                            role = route_specialist(str(it["step"]))
                        out.append({"role": role, "step": str(it["step"])})
                    elif isinstance(it, str) and it.strip():
                        out.append({"role": route_specialist(it), "step": it.strip()})
                if out:
                    return out
    except Exception:
        pass
    lines = [re.sub(r"^\s*\d+[\).:\-\s]+", "", ln).strip() for ln in raw.splitlines() if ln.strip()]
    return [{"role": route_specialist(ln), "step": ln} for ln in lines[:5] if len(ln) >= 4]


def run_planned_workforce(cfg, model: str, goal: str, tx, controller=None) -> str:
    """Break a complex goal into specialist subtasks, execute each, self-evaluate, and save recipe."""
    from kitsu import gui_agent
    from kitsu.lm_client import AgentEvent, call_lm_studio, extract_tool_calls

    ctrl = controller or gui_agent.ACTIVE_CONTROLLER
    ctrl.reset()

    tx.put(AgentEvent.StepProgress(1, 3, "Plan hazirlaniyor..."))
    tx.put(AgentEvent.State("thinking", "Planlaniyor..."))

    plan_msgs = [
        {
            "role": "system",
            "content": (
                "Gorevi en fazla 4 kisa alt adima bol. Sadece JSON dizi dondur: "
                '[{"role":"document"|"developer"|"browser"|"desktop","step":"kisa adim"}]'
            ),
        },
        {"role": "user", "content": goal},
    ]
    try:
        pdata = call_lm_studio(cfg, model, plan_msgs)
        praw = str((pdata.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
        plan = _parse_plan_steps(praw)
    except Exception as e:
        return f"Planlama hatasi: {e}"

    if not plan:
        plan = [{"role": route_specialist(goal), "step": goal}]

    results: list[str] = []
    recorded: list[dict] = []
    total = len(plan) + 1

    for idx, item in enumerate(plan, 1):
        if not ctrl.wait_if_paused():
            tx.put(AgentEvent.StepProgress(0, 0, ""))
            return "Planli gorev durduruldu."
        role = item["role"]
        step_txt = item["step"]
        tx.put(AgentEvent.StepProgress(idx, total, f"[{role}] {step_txt[:28]}"))
        tx.put(AgentEvent.State("acting", f"{role}: {step_txt[:24]}"))

        w_msgs = [
            {
                "role": "system",
                "content": (
                    f"{_ROLES[role]}\n"
                    "Gerekiyorsa tek bir ```tool_call\n{\"name\":\"...\",\"arguments\":{...}}\n``` blogu dondur, "
                    "yoksa 1 kisa cumle sonuc ver."
                ),
            },
            {
                "role": "user",
                "content": f"Ana Hedef: {goal}\nOnceki Sonuclar: {' | '.join(results[-3:]) or 'yok'}\nBu Adim: {step_txt}",
            },
        ]
        try:
            wdata = call_lm_studio(cfg, model, w_msgs)
            wraw = str((wdata.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
        except Exception as e:
            results.append(f"Adim {idx} hata: {e}")
            continue

        calls = extract_tool_calls(wraw)
        if calls:
            tname, targs = calls[0]
            sens = gui_agent.check_sensitive_action(tname, targs if isinstance(targs, dict) else {})
            if sens is not None and not ctrl.request_approval(tx, sens[0], sens[1]):
                results.append(f"Adim {idx} reddedildi.")
                break
            r = win_tools.execute_tool(tname, targs)
            rtxt = r[0] if isinstance(r, tuple) else str(r)
            tx.put(AgentEvent.ToolLog(f"{role}.{tname}", rtxt))
            results.append(rtxt[:180])
            recorded.append({"kind": "tool", "name": tname, "arguments": targs, "result": rtxt[:160]})
        else:
            results.append(wraw[:180])

    # Self-Evaluator pass
    tx.put(AgentEvent.StepProgress(total, total, "Dogrulaniyor..."))
    eval_msgs = [
        {
            "role": "system",
            "content": "Oz-degerlendiricisin. Sonuclara bakarak kullaniciya 1 kisa cumle (max 12 kelime) ozet ver. Emoji kullanma.",
        },
        {"role": "user", "content": f"Hedef: {goal}\nAdim Sonuclari:\n" + "\n".join(results)},
    ]
    summary = results[-1] if results else "Gorev tamamlandi."
    try:
        edata = call_lm_studio(cfg, model, eval_msgs)
        et = str((edata.get("choices") or [{}])[0].get("message", {}).get("content", "")).strip()
        if et:
            summary = et
    except Exception:
        pass

    if recorded:
        memory_db.save_agent_session(goal, "completed", 0, recorded)
    tx.put(AgentEvent.StepProgress(0, 0, ""))
    return summary
