"""Pure-Python Model Context Protocol (MCP) Client for Kitsu.

Reads external server definitions from ~/.kitsu/mcp_servers.json (same format as
UI-TARS Desktop / Claude Desktop / Cursor) and supports both stdio and HTTP JSON-RPC 2.0.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import requests

from kitsu.config import config_dir

CREATE_NO_WINDOW = 0x08000000


def mcp_config_path() -> Path:
    return config_dir() / "mcp_servers.json"


def ensure_mcp_config() -> Path:
    p = mcp_config_path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        template = {
            "mcpServers": {
                "_example_disabled": {
                    "enabled": False,
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:/Users/Public"],
                    "env": {},
                }
            }
        }
        p.write_text(json.dumps(template, indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def load_mcp_servers() -> dict[str, dict]:
    p = ensure_mcp_config()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        raw = data.get("mcpServers") if isinstance(data, dict) else {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict] = {}
        for name, cfg in raw.items():
            if not isinstance(cfg, dict):
                continue
            if name.startswith("_") or cfg.get("enabled") is False:
                continue
            out[name] = cfg
        return out
    except Exception:
        return {}


def _stdio_rpc(cfg: dict, calls: list[dict], timeout: int = 18) -> list[dict]:
    cmd = str(cfg.get("command", "")).strip()
    args = [str(a) for a in (cfg.get("args") or [])]
    if not cmd:
        raise RuntimeError("MCP server 'command' eksik.")
    env = dict(os.environ)
    for k, v in (cfg.get("env") or {}).items():
        env[str(k)] = str(v)

    proc = subprocess.Popen(
        [cmd, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    payload = "\n".join(json.dumps(c, ensure_ascii=False) for c in calls) + "\n"
    try:
        out, _err = proc.communicate(input=payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _err = proc.communicate()
    results = []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            results.append(json.loads(line))
        except Exception:
            continue
    return results


def _http_rpc(url: str, method: str, params: dict, req_id: int = 1, headers: dict | None = None) -> dict:
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
    r = requests.post(url, json=body, headers=hdrs, timeout=15)
    r.raise_for_status()
    return r.json()


def list_mcp_tools(server_name: str = "") -> str:
    servers = load_mcp_servers()
    if not servers:
        return (
            f"Aktif MCP sunucusu yok. Eklemek icin {mcp_config_path()} dosyasini duzenle."
        )
    targets = {server_name: servers[server_name]} if server_name and server_name in servers else servers
    summary: dict[str, Any] = {}
    for name, cfg in targets.items():
        try:
            if cfg.get("url"):
                res = _http_rpc(str(cfg["url"]), "tools/list", {}, 1, cfg.get("headers"))
                tools = (res.get("result") or {}).get("tools") or []
            else:
                msgs = [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "kitsu", "version": "1.1"},
                        },
                    },
                    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                ]
                resps = _stdio_rpc(cfg, msgs)
                res = next((r for r in resps if r.get("id") == 2), {})
                tools = (res.get("result") or {}).get("tools") or []
            summary[name] = [
                {"name": t.get("name", ""), "description": str(t.get("description", ""))[:100]}
                for t in tools[:25]
            ]
        except Exception as e:
            summary[name] = {"error": str(e)[:120]}
    return json.dumps(summary, ensure_ascii=False)[:3000]


def call_mcp_tool(server_name: str, tool_name: str, arguments: dict | None = None) -> str:
    servers = load_mcp_servers()
    if server_name not in servers:
        return f"MCP sunucusu bulunamadi: {server_name}. Mevcut: {', '.join(servers.keys()) or 'yok'}"
    cfg = servers[server_name]
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if cfg.get("url"):
            res = _http_rpc(
                str(cfg["url"]),
                "tools/call",
                {"name": tool_name, "arguments": args},
                2,
                cfg.get("headers"),
            )
        else:
            msgs = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "kitsu", "version": "1.1"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": args},
                },
            ]
            resps = _stdio_rpc(cfg, msgs, timeout=25)
            res = next((r for r in resps if r.get("id") == 2), {})
        if "error" in res:
            return f"MCP hatasi: {res['error']}"
        content = (res.get("result") or {}).get("content")
        if isinstance(content, list):
            txt = "\n".join(str(c.get("text", c)) for c in content if isinstance(c, dict))
            return txt[:3000] if txt else json.dumps(content, ensure_ascii=False)[:3000]
        return json.dumps(res.get("result", res), ensure_ascii=False)[:3000]
    except Exception as e:
        return f"MCP cagri hatasi ({server_name}/{tool_name}): {e}"
