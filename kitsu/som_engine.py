"""Set-of-Mark (SoM) visual tagging, Zero-LLM Action Cache, Background UIA Invoke,
and semantic observe / act / extract primitives.

Inspired by OmniParser, Midscene, Stagehand, and Cua — 100% pure Python, zero heavy ML deps.
"""
from __future__ import annotations

import base64
import io
import json
import re
from typing import Optional

from PIL import ImageDraw, ImageFont

from kitsu import memory_db, ui_tars_operator, win_tools


def _norm_key(window_hint: str, intent: str) -> str:
    w = re.sub(r"[^a-z0-9]+", "_", (window_hint or "any").lower()).strip("_")[:40]
    i = re.sub(r"[^a-z0-9]+", "_", (intent or "").lower()).strip("_")[:80]
    return f"{w}::{i}"


# ---------------------------------------------------------------------------
# 1. Set-of-Mark (SoM) Numbered Screenshot Annotator
# ---------------------------------------------------------------------------

def capture_som_annotated(window_title: str = "", max_items: int = 40) -> tuple[str, dict[int, dict]]:
    """Capture screen and draw crisp [1], [2], ... numbered markers on clickable UIA elements.
    Returns (base64_jpeg_data_url, {id: {name, type, x, y}}).
    """
    elems = ui_tars_operator.inspect_ui_elements(window_title, max_items=max_items)
    try:
        img = win_tools.capture_screen_rgb()
    except Exception:
        from PIL import Image
        sw, sh = win_tools.screen_size()
        img = Image.new("RGB", (max(640, sw), max(480, sh)), (16, 12, 10))
    sw, sh = img.size
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 14)
    except Exception:
        font = ImageFont.load_default()

    id_map: dict[int, dict] = {}
    for idx, el in enumerate(elems, 1):
        x = int(el.get("x", 0))
        y = int(el.get("y", 0))
        if not (0 < x < sw and 0 < y < sh):
            continue
        id_map[idx] = {"id": idx, "name": el.get("name", ""), "type": el.get("type", ""), "x": x, "y": y}
        tag = str(idx)
        bx1, by1 = max(0, x - 14), max(0, y - 10)
        bx2, by2 = min(sw - 1, x + 14), min(sh - 1, y + 10)
        draw.rectangle([bx1, by1, bx2, by2], fill=(245, 118, 28), outline=(255, 240, 200), width=2)
        draw.text((bx1 + 4, by1 + 1), tag, fill=(255, 255, 255), font=font)

    if sw > 1280:
        nh = max(1, int(sh * (1280.0 / sw)))
        img = img.resize((1280, nh))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}", id_map


# ---------------------------------------------------------------------------
# 2. Background UIA Invoke (Zero Cursor Hijacking)
# ---------------------------------------------------------------------------

def background_uia_action(
    window_title: str,
    element_name: str,
    action: str = "invoke",
    value: str = "",
) -> str:
    """Click a button or set text in a window via UIA InvokePattern/ValuePattern without moving the mouse."""
    w_q = (window_title or "").replace("'", "").replace('"', "").strip()
    e_q = (element_name or "").replace("'", "").replace('"', "").strip()
    val_q = (value or "").replace("'", "''")
    act = (action or "invoke").strip().lower()
    if not e_q:
        return "Hedef UI eleman adi bos."

    ps = f"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$target = $null
$wq = '{w_q}'.ToLower()
if ($wq -ne '') {{
  foreach ($w in $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)) {{
    try {{ if ($w.Current.Name -and $w.Current.Name.ToLower().Contains($wq)) {{ $target = $w; break }} }} catch {{}}
  }}
}}
if (-not $target) {{ $target = $root }}
$eq = '{e_q}'.ToLower()
$found = $null
foreach ($el in $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)) {{
  try {{
    $n = $el.Current.Name
    if ($n -and $n.ToLower().Contains($eq)) {{ $found = $el; break }}
  }} catch {{}}
}}
if (-not $found) {{ Write-Output 'NOT_FOUND'; exit }}
$act = '{act}'
if ($act -eq 'set_value') {{
  $pat = $null
  if ($found.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pat)) {{
    $pat.SetValue('{val_q}')
    Write-Output ('SET_OK:' + $found.Current.Name)
  }} else {{
    Write-Output 'NO_VALUE_PATTERN'
  }}
}} else {{
  $pat = $null
  if ($found.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {{
    $pat.Invoke()
    Write-Output ('INVOKE_OK:' + $found.Current.Name)
  }} elseif ($found.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) {{
    $pat.Select()
    Write-Output ('SELECT_OK:' + $found.Current.Name)
  }} elseif ($found.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) {{
    $pat.Toggle()
    Write-Output ('TOGGLE_OK:' + $found.Current.Name)
  }} else {{
    Write-Output 'NO_INVOKE_PATTERN'
  }}
}}
"""
    out = ui_tars_operator._run_ps(ps, timeout=10)
    if out.startswith(("INVOKE_OK:", "SELECT_OK:", "TOGGLE_OK:", "SET_OK:")):
        return f"Arka planda uygulandi (fare hareket etmedi): {out}"
    return f"Arka plan UIA basarisiz ({out or 'zaman asimi'})."


# ---------------------------------------------------------------------------
# 3. Semantic observe / act (Zero-LLM Cached) / extract
# ---------------------------------------------------------------------------

def observe_ui(query: str = "", window_title: str = "") -> str:
    """Return structured numbered UI elements matching optional query without clicking."""
    elems = ui_tars_operator.inspect_ui_elements(window_title, max_items=60)
    q = (query or "").strip().lower()
    out = []
    for idx, el in enumerate(elems, 1):
        name = str(el.get("name", ""))
        if q and q not in name.lower() and q not in str(el.get("type", "")).lower():
            continue
        out.append({"id": idx, "name": name, "type": el.get("type", ""), "x": el.get("x", 0), "y": el.get("y", 0)})
        if len(out) >= 25:
            break
    return json.dumps(out, ensure_ascii=False)


def act_ui(instruction: str, window_title: str = "", background: bool = False) -> str:
    """Semantic single-step UI action with Zero-LLM SQLite action cache + UIA matching."""
    win = window_title.strip() or win_tools.active_window_title()
    key = _norm_key(win, instruction)

    # 1) Zero-LLM Cache Hit (<50ms)
    cached = memory_db.get_cached_action(key)
    if cached and isinstance(cached, dict):
        if background and cached.get("name"):
            bg_res = background_uia_action(win, str(cached["name"]), "invoke")
            if "Arka planda uygulandi" in bg_res:
                return f"[Onbellek] {bg_res}"
        cx, cy = int(cached.get("x", 0)), int(cached.get("y", 0))
        if cx > 0 and cy > 0:
            win_tools.mouse_click_px(cx, cy, "left", 1)
            return f"[Onbellek] Tiklandi: {cached.get('name', instruction)} ({cx}, {cy})."

    # 2) Live UIA Element Match + Cache Save
    elems = ui_tars_operator.inspect_ui_elements(window_title, max_items=65)
    tokens = [t for t in re.split(r"\W+", instruction.lower()) if len(t) >= 2]
    best, best_score = None, 0
    for el in elems:
        nm = str(el.get("name", "")).lower()
        score = sum(2 if t in nm.split() else (1 if t in nm else 0) for t in tokens)
        if score > best_score:
            best_score, best = score, el

    if not best or best_score == 0:
        return f"'{instruction}' icin eslesen UI elemani bulunamadi."

    memory_db.save_cached_action(key, win, instruction, best)
    if background:
        bg_res = background_uia_action(win, str(best.get("name", "")), "invoke")
        if "Arka planda uygulandi" in bg_res:
            return bg_res

    bx, by = int(best.get("x", 0)), int(best.get("y", 0))
    win_tools.mouse_click_px(bx, by, "left", 1)
    return f"Tiklandi: '{best.get('name')}' ({bx}, {by})."


def extract_structured(window_title: str = "", fields: Optional[list[str]] = None) -> str:
    """Extract clean structured text/key-value data from active window or page."""
    raw = ui_tars_operator.read_screen_text(window_title)
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    wanted = [str(f).strip().lower() for f in (fields or []) if str(f).strip()]
    if not wanted:
        return json.dumps(
            {"window": window_title or win_tools.active_window_title(), "line_count": len(lines), "lines": lines[:40]},
            ensure_ascii=False,
        )[:3200]
    matched: dict[str, list[str]] = {w: [] for w in wanted}
    for ln in lines:
        low = ln.lower()
        for w in wanted:
            if w in low and len(matched[w]) < 8:
                matched[w].append(ln)
    return json.dumps({"window": window_title or win_tools.active_window_title(), "extracted": matched}, ensure_ascii=False)[:3200]
