"""UI-TARS inspired Desktop Operator: UI Automation element map, Windows OCR screen reader,
smooth mouse drag, and native UI-TARS action parser/executor.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

from kitsu import win_tools

CREATE_NO_WINDOW = 0x08000000


def _run_ps(script: str, timeout: int = 12) -> str:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout,
        )
        return (r.stdout or "").strip()
    except Exception:
        return ""


def inspect_ui_elements(window_title: str = "", max_items: int = 55) -> list[dict]:
    """Extract clickable controls (buttons, edits, tabs, links, menus) with exact (x, y) coords via Windows UIA."""
    lim = max(10, min(int(max_items), 100))
    safe_q = (window_title or "").replace("'", "").replace('"', "").strip()
    ps = f"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$target = $null
$q = '{safe_q}'.ToLower()
if ($q -ne '') {{
  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($w in $wins) {{
    try {{
      $n = $w.Current.Name
      if ($n -and $n.ToLower().Contains($q)) {{ $target = $w; break }}
    }} catch {{}}
  }}
}}
if (-not $target) {{
  try {{ $target = [System.Windows.Automation.AutomationElement]::FocusedElement }} catch {{}}
  if ($target) {{
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $cur = $target
    while ($cur -and $cur -ne $root) {{
      $parent = $walker.GetParent($cur)
      if ($parent -eq $root) {{ $target = $cur; break }}
      $cur = $parent
    }}
  }}
}}
if (-not $target) {{ $target = $root }}
$out = @()
$all = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$wanted = @('Button','Edit','TabItem','MenuItem','Hyperlink','ListItem','CheckBox','ComboBox','TreeItem')
foreach ($el in $all) {{
  if ($out.Count -ge {lim}) {{ break }}
  try {{
    $ct = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\\.',''
    if ($wanted -notcontains $ct) {{ continue }}
    $name = ($el.Current.Name -replace '[\\r\\n]+',' ').Trim()
    if (-not $name -or $name.Length -gt 80) {{ continue }}
    $r = $el.Current.BoundingRectangle
    if ($r.Width -lt 8 -or $r.Height -lt 8 -or [double]::IsInfinity($r.X)) {{ continue }}
    $out += [PSCustomObject]@{{
      name = $name
      type = $ct
      x = [int]($r.X + $r.Width / 2)
      y = [int]($r.Y + $r.Height / 2)
    }}
  }} catch {{}}
}}
$out | ConvertTo-Json -Compress
"""
    raw = _run_ps(ps, timeout=10)
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return [data]
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _ocr_image_winrt(png_path: Path) -> str:
    """Use built-in Windows 10/11 WinRT OcrEngine (zero external dependencies, 100% local)."""
    p = str(png_path).replace("'", "''")
    ps = f"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
function Await($op, $resType) {{
  $t = $asTaskGeneric.MakeGenericMethod($resType).Invoke($null, @($op))
  $t.Wait() | Out-Null
  return $t.Result
}}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{p}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {{ $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en-US')) }}
if ($engine) {{
  $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
  Write-Output $res.Text
}}
"""
    return _run_ps(ps, timeout=14)


def read_screen_text(window_title: str = "") -> str:
    """Read visible text on screen (or inside a target window) via UIA + Windows native OCR fallback."""
    safe_q = (window_title or "").replace("'", "").replace('"', "").strip()
    ps = f"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$target = $null
$q = '{safe_q}'.ToLower()
if ($q -ne '') {{
  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($w in $wins) {{
    try {{
      $n = $w.Current.Name
      if ($n -and $n.ToLower().Contains($q)) {{ $target = $w; break }}
    }} catch {{}}
  }}
}}
if (-not $target) {{
  try {{ $target = [System.Windows.Automation.AutomationElement]::FocusedElement }} catch {{}}
  if ($target) {{
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $cur = $target
    while ($cur -and $cur -ne $root) {{
      $parent = $walker.GetParent($cur)
      if ($parent -eq $root) {{ $target = $cur; break }}
      $cur = $parent
    }}
  }}
}}
$lines = New-Object System.Collections.Generic.List[string]
if ($target) {{
  $all = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($el in $all) {{
    if ($lines.Count -ge 120) {{ break }}
    try {{
      $ct = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\\.',''
      if (@('Text','Document','Edit','ListItem','HeaderItem','Hyperlink') -contains $ct) {{
        $txt = ($el.Current.Name -replace '[\\r\\n]+',' ').Trim()
        if ($txt.Length -ge 3 -and -not $lines.Contains($txt)) {{ $lines.Add($txt) }}
      }}
    }} catch {{}}
  }}
}}
($lines -join "`n")
"""
    uia_text = _run_ps(ps, timeout=9)
    if len(uia_text) >= 80:
        return uia_text[:3500]

    # Fallback: capture screenshot and run built-in Windows 10/11 WinRT OCR (works on PDFs, images, browsers!)
    try:
        img = win_tools.capture_screen_rgb()
        tmp = Path(tempfile.gettempdir()) / "kitsu_ocr_frame.png"
        img.save(str(tmp), format="PNG")
        ocr_text = _ocr_image_winrt(tmp)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        combined = "\n".join(x for x in (uia_text, ocr_text) if x).strip()
        if combined:
            return combined[:3500]
    except Exception:
        pass
    return uia_text[:3500] if uia_text else "Ekranda okunabilir metin bulunamadi."


def _parse_box(box_str: str) -> Optional[tuple[int, int]]:
    """Parse UI-TARS '(x,y)' or '(x1,y1,x2,y2)' in 0..1000 normalized or pixel coords -> (px, py)."""
    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", box_str or "")]
    if len(nums) < 2:
        return None
    if len(nums) >= 4:
        nx, ny = (nums[0] + nums[2]) * 0.5, (nums[1] + nums[3]) * 0.5
    else:
        nx, ny = nums[0], nums[1]
    sw, sh = win_tools.screen_size()
    if 0.0 <= nx <= 1000.0 and 0.0 <= ny <= 1000.0:
        return int(round(nx / 1000.0 * sw)), int(round(ny / 1000.0 * sh))
    return int(round(nx)), int(round(ny))


def parse_ui_tars_actions(text: str) -> list[tuple[str, dict]]:
    """Parse native ByteDance UI-TARS action lines like: Action: click(start_box='(420,510)')."""
    actions: list[tuple[str, dict]] = []
    pattern = re.compile(
        r"\b(click|left_double|right_single|drag|scroll|type|hotkey|wait|finished)\s*\((.*)\)",
        re.I,
    )
    for line in (text or "").splitlines():
        m = pattern.search(line)
        if not m:
            continue
        act = m.group(1).lower()
        raw_args = m.group(2)
        params: dict = {}
        for km in re.finditer(r"(\w+)\s*=\s*(['\"])(.*?)\2", raw_args):
            params[km.group(1).lower()] = km.group(3)
        actions.append((act, params))
    return actions


def execute_ui_tars_action(act: str, params: dict) -> str:
    """Execute one parsed UI-TARS action using Kitsu's Win32 SendInput tools."""
    if act == "click":
        pt = _parse_box(params.get("start_box", ""))
        if not pt:
            return "click icin koordinat bulunamadi."
        win_tools.mouse_click_px(pt[0], pt[1], "left", 1)
        return f"UI-TARS tiklandi: ({pt[0]}, {pt[1]})."
    if act == "left_double":
        pt = _parse_box(params.get("start_box", ""))
        if not pt:
            return "left_double icin koordinat bulunamadi."
        win_tools.mouse_click_px(pt[0], pt[1], "left", 2)
        return f"UI-TARS cift tiklandi: ({pt[0]}, {pt[1]})."
    if act == "right_single":
        pt = _parse_box(params.get("start_box", ""))
        if not pt:
            return "right_single icin koordinat bulunamadi."
        win_tools.mouse_click_px(pt[0], pt[1], "right", 1)
        return f"UI-TARS sag tiklandi: ({pt[0]}, {pt[1]})."
    if act == "drag":
        p1 = _parse_box(params.get("start_box", ""))
        p2 = _parse_box(params.get("end_box", ""))
        if not p1 or not p2:
            return "drag icin baslangic/bitis koordinati eksik."
        win_tools.mouse_drag_px(p1[0], p1[1], p2[0], p2[1])
        return f"Suruklendi: {p1} -> {p2}."
    if act == "scroll":
        pt = _parse_box(params.get("start_box", ""))
        if pt:
            win_tools.mouse_move_px(pt[0], pt[1])
            time.sleep(0.04)
        direction = params.get("direction", "down").lower()
        amt = 5 if direction in ("up", "yukari") else -5
        win_tools.mouse_scroll(amt)
        return f"Kaydirildi ({direction})."
    if act == "type":
        content = params.get("content", "")
        if content:
            win_tools.keyboard_type_unicode(content)
            return f"Yazildi: {content[:40]}"
        return "Yazilacak metin bos."
    if act == "hotkey":
        keys = [k.strip() for k in re.split(r"[\s+]+", params.get("key", "")) if k.strip()]
        if keys:
            win_tools.keyboard_hotkey(keys)
            return f"Kisayol uygulandi: {'+'.join(keys)}"
        return "Kisayol bos."
    if act == "wait":
        time.sleep(1.5)
        return "Beklendi."
    if act == "finished":
        return params.get("content", "Islem tamamlandi.")
    return f"Bilinmeyen UI-TARS aksiyonu: {act}"
