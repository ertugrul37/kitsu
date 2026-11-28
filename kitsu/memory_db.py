"""SQLite memory store (port of src/memory_db.rs)."""
import json
import sqlite3
import threading
import time
from dataclasses import dataclass, asdict, fields
from pathlib import Path
from typing import Any, Optional

from .config import config_dir, desktop_dir

_DB_LOCK = threading.RLock()


@dataclass
class AppEntry:
    name: str = ""
    source: str = ""
    exe: str = ""
    launch: str = ""
    app_id: str = ""
    version: str = ""
    publisher: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "AppEntry":
        names = {f.name for f in fields(cls)}
        return cls(**{k: (v or "") for k, v in d.items() if k in names})


@dataclass
class WorkflowStep:
    x_px: int = 0
    y_px: int = 0
    button: str = "left"
    window_title: str = ""
    delay_sec: float = 0.0
    scroll_delta: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "WorkflowStep":
        return cls(
            int(d.get("x_px", 0)),
            int(d.get("y_px", 0)),
            str(d.get("button", "left")),
            str(d.get("window_title", "")),
            float(d.get("delay_sec", 0.5)),
            int(d.get("scroll_delta", 0)),
        )


def db_path() -> Path:
    return config_dir() / "kitsu_memory.db"


def now_ts() -> int:
    return int(time.time())


def _connect() -> sqlite3.Connection:
    config_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path()), timeout=30)
    try:
        conn.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;")
    except sqlite3.Error:
        pass
    return conn


_SCHEMA = """
CREATE TABLE IF NOT EXISTS installed_apps (
    name_lower TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT,
    exe TEXT,
    launch TEXT,
    app_id TEXT,
    version TEXT,
    publisher TEXT,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_apps_exe ON installed_apps(exe);

CREATE TABLE IF NOT EXISTS desktop_items (
    path TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_lower TEXT NOT NULL,
    item_type TEXT NOT NULL,
    size_kb REAL,
    x_px INTEGER,
    y_px INTEGER,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS system_facts (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS action_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    tool_name TEXT NOT NULL,
    args_json TEXT,
    result_summary TEXT
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    window_title TEXT NOT NULL,
    process_name TEXT,
    duration_sec INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS workflows (
    name_lower TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS learned_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    content TEXT NOT NULL UNIQUE,
    importance INTEGER DEFAULT 1,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_skills (
    name_lower TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    use_count INTEGER DEFAULT 0,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_stats (
    tool_name TEXT PRIMARY KEY,
    success_count INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0,
    last_error TEXT,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_ms INTEGER DEFAULT 0,
    steps_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_cache (
    cache_key TEXT PRIMARY KEY,
    window_hint TEXT NOT NULL,
    intent TEXT NOT NULL,
    action_json TEXT NOT NULL,
    hit_count INTEGER DEFAULT 1,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    prompt TEXT NOT NULL,
    run_at INTEGER NOT NULL,
    interval_sec INTEGER DEFAULT 0,
    enabled INTEGER DEFAULT 1,
    created_at INTEGER NOT NULL
);
"""


def _jdumps(v: Any) -> str:
    # compact like serde_json::Value::to_string
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def _run(fn, default=None):
    """Run fn(conn) under the lock with a fresh connection; swallow errors."""
    with _DB_LOCK:
        try:
            conn = _connect()
        except Exception:
            return default
        try:
            result = fn(conn)
            conn.commit()
            return result
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return default
        finally:
            conn.close()


def init_db() -> None:
    _run(lambda c: c.executescript(_SCHEMA))


def upsert_installed_apps(apps: list) -> int:
    ts = now_ts()

    def f(conn):
        conn.execute("DELETE FROM installed_apps")
        count = 0
        for a in apps:
            if not a.name.strip():
                continue
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO installed_apps "
                    "(name_lower, name, source, exe, launch, app_id, version, publisher, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (a.name.lower(), a.name, a.source, a.exe, a.launch,
                     a.app_id, a.version, a.publisher, ts))
                count += 1
            except sqlite3.Error:
                pass
        return count

    return _run(f, 0)


_APP_COLS = "name, source, exe, launch, app_id, version, publisher"


def _row_to_app(r) -> AppEntry:
    return AppEntry(r[0], r[1] or "", r[2] or "", r[3] or "", r[4] or "",
                    r[5] or "", r[6] or "")


def query_installed_apps(search: str, limit: int) -> list:
    lim = max(1, min(int(limit), 2000))

    def f(conn):
        if not search.strip():
            rows = conn.execute(
                f"SELECT {_APP_COLS} FROM installed_apps ORDER BY name_lower ASC LIMIT ?",
                (lim,)).fetchall()
        else:
            like = f"%{search.strip().lower()}%"
            rows = conn.execute(
                f"SELECT {_APP_COLS} FROM installed_apps "
                "WHERE name_lower LIKE ?1 OR LOWER(COALESCE(exe,'')) LIKE ?1 "
                "OR LOWER(COALESCE(publisher,'')) LIKE ?1 "
                "ORDER BY name_lower ASC LIMIT ?2", (like, lim)).fetchall()
        return [_row_to_app(r) for r in rows]

    return _run(f, [])


def count_installed_apps() -> int:
    return _run(lambda c: c.execute("SELECT COUNT(*) FROM installed_apps").fetchone()[0], 0)


def sync_desktop_items() -> int:
    try:
        desktop = desktop_dir()
        entries = list(desktop.iterdir())
    except Exception:
        return 0
    ts = now_ts()
    rows = []
    for p in entries:
        name = p.name
        try:
            if p.is_dir():
                itype = "folder"
            elif p.suffix.lower() in (".lnk", ".url"):
                itype = "shortcut"
            else:
                itype = "file"
            size_kb = p.stat().st_size / 1024.0
        except OSError:
            size_kb = None
            itype = "file"
        rows.append((str(p), name, name.lower(), itype, size_kb))

    def f(conn):
        conn.execute("DELETE FROM desktop_items")
        count = 0
        for p, n, nl, it, sz in rows:
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO desktop_items "
                    "(path, name, name_lower, item_type, size_kb, updated_at) VALUES (?,?,?,?,?,?)",
                    (p, n, nl, it, sz, ts))
                count += 1
            except sqlite3.Error:
                pass
        return count

    return _run(f, 0)


def query_desktop_items(search: str, limit: int) -> list:
    lim = max(1, min(int(limit), 200))

    def f(conn):
        if not search.strip():
            cur = conn.execute(
                "SELECT name, item_type, path, size_kb FROM desktop_items "
                "ORDER BY item_type, name_lower LIMIT ?", (lim,))
        else:
            like = f"%{search.strip().lower()}%"
            cur = conn.execute(
                "SELECT name, item_type, path, size_kb FROM desktop_items "
                "WHERE name_lower LIKE ? ORDER BY item_type, name_lower LIMIT ?",
                (like, lim))
        return [{"name": r[0], "type": r[1], "path": r[2], "size_kb": r[3]}
                for r in cur.fetchall()]

    return _run(f, [])


def set_system_fact(key: str, val: Any) -> None:
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO system_facts (key, value_json, updated_at) VALUES (?,?,?)",
        (key, _jdumps(val), now_ts())))


def get_system_facts() -> dict:
    def f(conn):
        out = {}
        for k, v in conn.execute("SELECT key, value_json FROM system_facts").fetchall():
            try:
                out[k] = json.loads(v)
            except Exception:
                out[k] = v
        return out

    return _run(f, {})


def log_action(tool_name: str, args: Any, result: str) -> None:
    short = result[:360]

    def f(conn):
        conn.execute(
            "INSERT INTO action_history (ts, tool_name, args_json, result_summary) VALUES (?,?,?,?)",
            (now_ts(), tool_name, _jdumps(args), short))
        conn.execute(
            "DELETE FROM action_history WHERE id NOT IN "
            "(SELECT id FROM action_history ORDER BY id DESC LIMIT 200)")

    _run(f)


def log_activity(window_title: str, duration_sec: int) -> None:
    title = window_title.strip()
    if not title or title == "Kitsu":
        return

    def f(conn):
        conn.execute(
            "INSERT INTO activity_log (ts, window_title, process_name, duration_sec) VALUES (?,?,'',?)",
            (now_ts(), title[:200], int(duration_sec)))
        conn.execute(
            "DELETE FROM activity_log WHERE id NOT IN "
            "(SELECT id FROM activity_log ORDER BY id DESC LIMIT 500)")

    _run(f)


def save_workflow(name: str, steps: list) -> None:
    clean = name.strip()
    if not clean or not steps:
        return
    payload = _jdumps([s.to_dict() if hasattr(s, "to_dict") else dict(s) for s in steps])
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO workflows (name_lower, name, steps_json, updated_at) VALUES (?,?,?,?)",
        (clean.lower(), clean, payload, now_ts())))


def get_workflow(name: str) -> Optional[tuple]:
    q = name.strip().lower()
    like = f"%{q}%"

    def f(conn):
        row = conn.execute(
            "SELECT name, steps_json FROM workflows WHERE name_lower = ? OR name_lower LIKE ? LIMIT 1",
            (q, like)).fetchone()
        if not row:
            return None
        try:
            return (row[0], [WorkflowStep.from_dict(d) for d in json.loads(row[1])])
        except Exception:
            return None

    return _run(f, None)


def list_workflows() -> list:
    def f(conn):
        out = []
        for name, sj in conn.execute("SELECT name, steps_json FROM workflows ORDER BY updated_at DESC").fetchall():
            try:
                cnt = len(json.loads(sj))
            except Exception:
                cnt = 0
            out.append((name, cnt))
        return out

    return _run(f, [])


def delete_workflow(name: str) -> None:
    q = name.strip().lower()
    if q:
        _run(lambda c: c.execute("DELETE FROM workflows WHERE name_lower = ?", (q,)))


def save_learned_memory(category: str, content: str) -> None:
    cat = category.strip().lower()[:40]
    txt = content.strip()[:280]
    if not txt:
        return
    _run(lambda c: c.execute(
        "INSERT INTO learned_memories (category, content, importance, updated_at) "
        "VALUES (?, ?, 2, ?) ON CONFLICT(content) DO UPDATE SET "
        "importance = importance + 1, updated_at = excluded.updated_at",
        (cat or "tercih", txt, now_ts())))


def save_custom_skill(name: str, desc: str, steps: Any) -> None:
    clean = name.strip()
    if not clean:
        return
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO custom_skills "
        "(name_lower, name, description, steps_json, use_count, updated_at) VALUES (?,?,?,?,0,?)",
        (clean.lower(), clean, desc, _jdumps(steps), now_ts())))


def get_custom_skill(name: str) -> Optional[tuple]:
    q = name.strip().lower()
    like = f"%{q}%"

    def f(conn):
        row = conn.execute(
            "SELECT name, steps_json FROM custom_skills WHERE name_lower = ? OR name_lower LIKE ? LIMIT 1",
            (q, like)).fetchone()
        if not row:
            return None
        n, s = row
        conn.execute(
            "UPDATE custom_skills SET use_count = use_count + 1, updated_at = ? WHERE name_lower = ?",
            (now_ts(), n.lower()))
        try:
            return (n, json.loads(s))
        except Exception:
            return None

    return _run(f, None)


def record_tool_stat(tool_name: str, ok: bool, err: str) -> None:
    _run(lambda c: c.execute(
        "INSERT INTO tool_stats (tool_name, success_count, error_count, last_error, updated_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT(tool_name) DO UPDATE SET "
        "success_count = success_count + excluded.success_count, "
        "error_count = error_count + excluded.error_count, "
        "last_error = CASE WHEN excluded.last_error != '' THEN excluded.last_error "
        "ELSE tool_stats.last_error END, updated_at = excluded.updated_at",
        (tool_name, 1 if ok else 0, 0 if ok else 1, err[:200], now_ts())))


def build_self_learning_context() -> str:
    def f(conn):
        parts = []
        rows = conn.execute(
            "SELECT category, content FROM learned_memories "
            "ORDER BY importance DESC, updated_at DESC LIMIT 8").fetchall()
        if rows:
            lines = "\n".join(f"- [{c}] {t}" for c, t in rows)
            parts.append(f"Ogrenilmis Tercihler:\n{lines}")
        rows = conn.execute(
            "SELECT name, description FROM custom_skills "
            "ORDER BY use_count DESC, updated_at DESC LIMIT 8").fetchall()
        if rows:
            lines = "\n".join(f"- {n}: {d}" for n, d in rows)
            parts.append(f"Kayitli Ozel Beceriler (run_skill):\n{lines}")
        return "\n".join(parts)

    return _run(f, "")


def save_agent_session(goal: str, status: str, duration_ms: int, steps: list) -> int:
    def f(conn):
        cur = conn.execute(
            "INSERT INTO agent_sessions (ts, goal, status, duration_ms, steps_json) VALUES (?,?,?,?,?)",
            (now_ts(), goal[:240], status[:40], max(0, int(duration_ms)), _jdumps(steps)),
        )
        return int(cur.lastrowid or 0)

    return _run(f, 0)


def list_agent_sessions(limit: int = 15) -> list[dict]:
    lim = max(1, min(int(limit), 100))

    def f(conn):
        rows = conn.execute(
            "SELECT id, ts, goal, status, duration_ms, steps_json "
            "FROM agent_sessions ORDER BY id DESC LIMIT ?",
            (lim,),
        ).fetchall()
        out = []
        for sid, ts, goal, status, dur, sj in rows:
            try:
                st = json.loads(sj)
                sc = len(st) if isinstance(st, list) else 0
            except Exception:
                sc = 0
            out.append({
                "id": sid, "ts": ts, "goal": goal,
                "status": status, "duration_ms": dur, "step_count": sc,
            })
        return out

    return _run(f, [])


def get_agent_session(query: str) -> Optional[dict]:
    q = str(query or "").strip()

    def f(conn):
        row = None
        if q.isdigit():
            row = conn.execute(
                "SELECT id, ts, goal, status, duration_ms, steps_json FROM agent_sessions WHERE id = ?",
                (int(q),),
            ).fetchone()
        if not row and q:
            row = conn.execute(
                "SELECT id, ts, goal, status, duration_ms, steps_json FROM agent_sessions "
                "WHERE LOWER(goal) LIKE ? ORDER BY id DESC LIMIT 1",
                (f"%{q.lower()}%",),
            ).fetchone()
        if not row and not q:
            row = conn.execute(
                "SELECT id, ts, goal, status, duration_ms, steps_json FROM agent_sessions ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        try:
            steps = json.loads(row[5])
        except Exception:
            steps = []
        return {
            "id": row[0], "ts": row[1], "goal": row[2],
            "status": row[3], "duration_ms": row[4], "steps": steps,
        }

    return _run(f, None)


def get_cached_action(cache_key: str) -> Optional[dict]:
    k = cache_key.strip().lower()

    def f(conn):
        row = conn.execute(
            "SELECT action_json FROM action_cache WHERE cache_key = ?", (k,)
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE action_cache SET hit_count = hit_count + 1, updated_at = ? WHERE cache_key = ?",
            (now_ts(), k),
        )
        try:
            return json.loads(row[0])
        except Exception:
            return None

    return _run(f, None)


def save_cached_action(cache_key: str, window_hint: str, intent: str, action: dict) -> None:
    _run(lambda c: c.execute(
        "INSERT OR REPLACE INTO action_cache (cache_key, window_hint, intent, action_json, hit_count, updated_at) "
        "VALUES (?,?,?,?,1,?)",
        (cache_key.strip().lower(), window_hint[:100], intent[:160], _jdumps(action), now_ts()),
    ))


def delete_cached_action(cache_key: str) -> None:
    _run(lambda c: c.execute("DELETE FROM action_cache WHERE cache_key = ?", (cache_key.strip().lower(),)))


def add_scheduled_task(label: str, prompt: str, run_at: int, interval_sec: int = 0) -> int:
    def f(conn):
        cur = conn.execute(
            "INSERT INTO scheduled_tasks (label, prompt, run_at, interval_sec, enabled, created_at) "
            "VALUES (?,?,?,?,1,?)",
            (label[:100], prompt[:400], int(run_at), max(0, int(interval_sec)), now_ts()),
        )
        return int(cur.lastrowid or 0)

    return _run(f, 0)


def list_scheduled_tasks() -> list[dict]:
    def f(conn):
        rows = conn.execute(
            "SELECT id, label, prompt, run_at, interval_sec, enabled FROM scheduled_tasks "
            "WHERE enabled = 1 ORDER BY run_at ASC LIMIT 30"
        ).fetchall()
        return [
            {"id": r[0], "label": r[1], "prompt": r[2], "run_at": r[3], "interval_sec": r[4]}
            for r in rows
        ]

    return _run(f, [])


def pop_due_scheduled_tasks() -> list[dict]:
    now = now_ts()

    def f(conn):
        rows = conn.execute(
            "SELECT id, label, prompt, run_at, interval_sec FROM scheduled_tasks "
            "WHERE enabled = 1 AND run_at <= ?",
            (now,),
        ).fetchall()
        due = []
        for tid, label, prompt, run_at, iv in rows:
            due.append({"id": tid, "label": label, "prompt": prompt, "interval_sec": iv})
            if iv and iv > 0:
                conn.execute("UPDATE scheduled_tasks SET run_at = ? WHERE id = ?", (now + iv, tid))
            else:
                conn.execute("UPDATE scheduled_tasks SET enabled = 0 WHERE id = ?", (tid,))
        return due

    return _run(f, [])


def cancel_scheduled_task(task_id: int) -> bool:
    def f(conn):
        cur = conn.execute("UPDATE scheduled_tasks SET enabled = 0 WHERE id = ?", (int(task_id),))
        return cur.rowcount > 0

    return bool(_run(f, False))


def query_memory_summary(topic: str, search: str) -> str:
    t = topic.strip().lower()
    out: dict = {}
    if t in ("all", "desktop"):
        out["desktop_items"] = query_desktop_items(search, 40)
    if t in ("all", "apps"):
        out["installed_apps_total"] = count_installed_apps()
        out["installed_apps"] = [a.to_dict() for a in query_installed_apps(search, 40)]
    if t in ("all", "system", "defaults"):
        facts = get_system_facts()
        if t == "defaults":
            out["default_apps"] = facts.get("default_apps")
        else:
            out["system_facts"] = facts
    if t in ("all", "history", "activity", "workflows", "learned", "skills"):
        def f(conn):
            if t in ("all", "history"):
                out["recent_actions"] = [
                    {"tool": a, "result": b} for a, b in conn.execute(
                        "SELECT tool_name, result_summary FROM action_history "
                        "ORDER BY id DESC LIMIT 10")]
            if t in ("all", "activity"):
                out["user_activity"] = [
                    {"window": a, "sec": b} for a, b in conn.execute(
                        "SELECT window_title, duration_sec FROM activity_log "
                        "ORDER BY id DESC LIMIT 15")]
            if t in ("all", "workflows"):
                out["workflows"] = [r[0] for r in conn.execute(
                    "SELECT name FROM workflows ORDER BY updated_at DESC LIMIT 20")]
            if t in ("all", "learned"):
                out["learned_memories"] = [
                    {"category": a, "content": b} for a, b in conn.execute(
                        "SELECT category, content FROM learned_memories "
                        "ORDER BY importance DESC LIMIT 20")]
            if t in ("all", "skills"):
                out["custom_skills"] = [
                    {"name": a, "description": b, "uses": c} for a, b, c in conn.execute(
                        "SELECT name, description, use_count FROM custom_skills "
                        "ORDER BY use_count DESC LIMIT 20")]
            if t in ("all", "sessions"):
                out["agent_sessions"] = list_agent_sessions(12)
        _run(f)
    return _jdumps(out)
