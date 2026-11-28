"""Workspace & Productivity Tools inspired by Claude Computer-Use, Eigent, and OpenWork:
1. Precision File Editor (str_replace_editor + undo)
2. Pure-Python Document Agent (.docx, .xlsx, .csv, .pdf read & create)
3. Local Background Scheduler (one-shot & recurring reminders/tasks)
4. SKILL.md Markdown Skill Loader (~/.kitsu/skills/)
"""
from __future__ import annotations

import csv
import datetime
import io
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Callable, Optional

from kitsu import memory_db
from kitsu.config import config_dir, desktop_dir

# ---------------------------------------------------------------------------
# 1. Precision File Editor (str_replace_editor + Undo)
# ---------------------------------------------------------------------------

_UNDO_STACK: dict[str, list[str]] = {}


def _resolve_path(path_str: str) -> Path:
    p = Path(path_str.strip()).expanduser()
    if not p.is_absolute():
        cand = desktop_dir() / p
        if cand.exists() or str(path_str).lower().startswith("desktop"):
            return cand
    return p


def str_replace_editor(
    command: str,
    path: str,
    old_str: str = "",
    new_str: str = "",
    start_line: int = 1,
    end_line: int = 120,
    insert_line: int = 1,
) -> str:
    """Precision text/code editor with view, str_replace, insert, and undo."""
    cmd = (command or "view").strip().lower()
    p = _resolve_path(path)
    key = str(p.resolve()) if p.exists() else str(p)

    if cmd == "view":
        if not p.exists():
            return f"Dosya bulunamadi: {p}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, int(start_line))
        e = min(len(lines), max(s, int(end_line)))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
        return "\n".join(numbered)[:3200] or "(dosya bos)"

    if cmd == "undo":
        stack = _UNDO_STACK.get(key)
        if not stack:
            return f"Geri alinacak degisiklik yok: {p.name}"
        prev = stack.pop()
        p.write_text(prev, encoding="utf-8")
        return f"Son degisiklik geri alindi: {p.name}"

    if cmd == "str_replace":
        if not p.exists():
            return f"Dosya bulunamadi: {p}"
        if not old_str:
            return "old_str bos olamaz."
        text = p.read_text(encoding="utf-8", errors="replace")
        cnt = text.count(old_str)
        if cnt == 0:
            return f"Hedef metin dosyada bulunamadi: {p.name}"
        _UNDO_STACK.setdefault(key, []).append(text)
        _UNDO_STACK[key] = _UNDO_STACK[key][-10:]
        updated = text.replace(old_str, new_str, 1)
        p.write_text(updated, encoding="utf-8")
        return f"Guncellendi ({p.name}, 1 eslesme degistirildi)."

    if cmd == "insert":
        text = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
        _UNDO_STACK.setdefault(key, []).append(text)
        lines = text.splitlines()
        idx = max(0, min(len(lines), int(insert_line) - 1))
        lines.insert(idx, new_str)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"Satir {idx + 1} konumuna eklendi: {p.name}"

    return f"Bilinmeyen editor komutu: {command}"


# ---------------------------------------------------------------------------
# 2. Pure-Python Document Agent (.docx, .xlsx, .csv, .pdf)
# ---------------------------------------------------------------------------

def _read_docx(p: Path) -> str:
    with zipfile.ZipFile(p, "r") as z:
        xml_bytes = z.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paras = []
    for para in root.iter():
        if para.tag.endswith("}p"):
            txt = "".join(t.text for t in para.iter() if t.tag.endswith("}t") and t.text)
            if txt.strip():
                paras.append(txt.strip())
    return "\n".join(paras)


def _read_xlsx(p: Path) -> str:
    with zipfile.ZipFile(p, "r") as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            sroot = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
        sheet_name = next((n for n in z.namelist() if n.startswith("xl/worksheets/sheet")), None)
        if not sheet_name:
            return "(Excel sayfasi bos)"
        root = ET.fromstring(z.read(sheet_name))
        rows_out = []
        for row in root.iter():
            if not row.tag.endswith("}row"):
                continue
            vals = []
            for c in row:
                if not c.tag.endswith("}c"):
                    continue
                t_attr = c.attrib.get("t", "")
                v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                if v_el is None or v_el.text is None:
                    vals.append("")
                elif t_attr == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                    vals.append(shared[int(v_el.text)])
                else:
                    vals.append(v_el.text)
            if any(vals):
                rows_out.append(" | ".join(vals))
            if len(rows_out) >= 60:
                break
        return "\n".join(rows_out)


def _read_pdf_basic(p: Path) -> str:
    data = p.read_bytes()
    chunks = re.findall(rb"\(([^()]{3,200})\)", data)
    texts = []
    for c in chunks[:250]:
        s = c.decode("latin-1", errors="ignore").strip()
        if sum(ch.isalnum() or ch.isspace() for ch in s) >= len(s) * 0.7:
            texts.append(s)
    return " ".join(texts)


def document_read(path: str) -> str:
    """Read .docx, .xlsx, .csv, .txt, .md, or .pdf directly without opening Office."""
    p = _resolve_path(path)
    if not p.exists():
        from kitsu import win_tools
        found = win_tools.find_desktop_item(path)
        if found and found.exists():
            p = found
        else:
            return f"Belge bulunamadi: {path}"
    ext = p.suffix.lower()
    try:
        if ext == ".docx":
            txt = _read_docx(p)
        elif ext == ".xlsx":
            txt = _read_xlsx(p)
        elif ext == ".csv":
            with p.open("r", encoding="utf-8", errors="replace", newline="") as f:
                rows = list(csv.reader(f))[:60]
            txt = "\n".join(" | ".join(r) for r in rows)
        elif ext == ".pdf":
            txt = _read_pdf_basic(p)
        else:
            txt = p.read_text(encoding="utf-8", errors="replace")
        return txt[:3400] if txt.strip() else f"Belgede okunabilir metin bulunamadi ({p.name})."
    except Exception as e:
        return f"Belge okuma hatasi ({p.name}): {e}"


def _write_minimal_docx(p: Path, title: str, content: str) -> None:
    def _esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    lines = ([title] if title else []) + content.splitlines()
    p_xml = "".join(f"<w:p><w:r><w:t>{_esc(ln)}</w:t></w:r></w:p>" for ln in lines)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}</w:body></w:document>"
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct_xml)
        z.writestr("_rels/.rels", rels_xml)
        z.writestr("word/document.xml", doc_xml)


def document_create(path: str, content: str, title: str = "") -> str:
    """Create a .docx, .md, .csv, or .txt document directly on Desktop or target path."""
    p = _resolve_path(path)
    if not p.is_absolute():
        p = desktop_dir() / p
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if p.suffix.lower() == ".docx":
            _write_minimal_docx(p, title, content)
        else:
            full = f"# {title}\n\n{content}" if title and p.suffix.lower() == ".md" else content
            p.write_text(full, encoding="utf-8")
        return f"Belge olusturuldu: {p}"
    except Exception as e:
        return f"Belge olusturma hatasi: {e}"


# ---------------------------------------------------------------------------
# 3. Local Scheduler (Background Reminders & Timed Automations)
# ---------------------------------------------------------------------------

def schedule_task(
    label: str,
    prompt: str,
    delay_minutes: float = 0.0,
    at_hhmm: str = "",
    interval_minutes: float = 0.0,
) -> str:
    now = int(time.time())
    run_at = now + max(10, int(float(delay_minutes) * 60)) if delay_minutes > 0 else now + 60
    if at_hhmm and re.match(r"^\d{1,2}:\d{2}$", at_hhmm.strip()):
        hh, mm = map(int, at_hhmm.strip().split(":"))
        dt_now = datetime.datetime.now()
        target = dt_now.replace(hour=hh % 24, minute=mm % 60, second=0, microsecond=0)
        if target <= dt_now:
            target += datetime.timedelta(days=1)
        run_at = int(target.timestamp())
    iv_sec = max(0, int(float(interval_minutes) * 60))
    tid = memory_db.add_scheduled_task(label or prompt[:40], prompt, run_at, iv_sec)
    t_str = datetime.datetime.fromtimestamp(run_at).strftime("%H:%M")
    rec = f" (her {int(interval_minutes)} dk)" if iv_sec > 0 else ""
    return f"Zamanlandi (#{tid}): {label or prompt[:40]} -> {t_str}{rec}"


class LocalScheduler:
    """Lightweight background daemon thread polling due tasks every 5 seconds."""

    def __init__(self, on_due: Callable[[dict], None]):
        self._on_due = on_due
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "LocalScheduler":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                due = memory_db.pop_due_scheduled_tasks()
                for item in due:
                    self._on_due(item)
            except Exception:
                pass
            self._stop.wait(5.0)


# ---------------------------------------------------------------------------
# 4. SKILL.md Markdown Skill Loader (~/.kitsu/skills/)
# ---------------------------------------------------------------------------

def skills_dir() -> Path:
    d = config_dir() / "skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_markdown_skills() -> list[dict]:
    """Load custom user skills from ~/.kitsu/skills/*.md and ~/.kitsu/skills/*/SKILL.md."""
    root = skills_dir()
    found: list[dict] = []
    candidates = list(root.glob("*.md")) + list(root.glob("*/SKILL.md"))
    for p in candidates[:25]:
        try:
            body = p.read_text(encoding="utf-8", errors="replace").strip()
            if not body:
                continue
            name = p.parent.name if p.name.upper() == "SKILL.MD" else p.stem
            first_line = body.splitlines()[0].lstrip("# ").strip()
            found.append({"name": name, "title": first_line[:80], "path": str(p), "body": body[:1400]})
        except Exception:
            continue
    return found


def match_markdown_skill_context(user_text: str) -> str:
    """Return matching SKILL.md instructions if user prompt references a skill name or keyword."""
    skills = load_markdown_skills()
    if not skills:
        return ""
    low = (user_text or "").lower()
    hits = []
    for sk in skills:
        nm = sk["name"].lower().replace("-", " ").replace("_", " ")
        if nm in low or any(w in low for w in nm.split() if len(w) >= 4):
            hits.append(f"[SKILL: {sk['name']}]\n{sk['body']}")
    if hits:
        return "\n\n".join(hits[:2])
    # Always expose available skill names compactly
    names = ", ".join(s["name"] for s in skills[:10])
    return f"Yuklu SKILL.md becerileri: {names}"
