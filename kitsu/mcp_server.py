"""Kitsu MCP Server (stdio JSON-RPC 2.0).

Allows external coding agents (Cursor, VS Code, Claude Code) to control Windows,
read documents, inspect UIA elements, and run local automations through Kitsu.
Run with: python -m kitsu.mcp_server
"""
from __future__ import annotations

import json
import sys

from kitsu import memory_db, win_tools

_EXPOSED_TOOLS = [
    {"name": "open_app", "description": "Open a Windows app by name", "inputSchema": {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}},
    {"name": "open_file", "description": "Open a file or folder by path or Desktop name", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "inspect_ui_elements", "description": "List clickable Windows UIA controls with (x, y) coords", "inputSchema": {"type": "object", "properties": {"window_title": {"type": "string"}}}},
    {"name": "read_screen_text", "description": "Read visible screen text via UIA + Windows OCR", "inputSchema": {"type": "object", "properties": {"window_title": {"type": "string"}}}},
    {"name": "observe_ui", "description": "Observe numbered UI elements matching a query", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "window_title": {"type": "string"}}}},
    {"name": "act_ui", "description": "Execute a cached or UIA-matched click by natural language", "inputSchema": {"type": "object", "properties": {"instruction": {"type": "string"}, "window_title": {"type": "string"}, "background": {"type": "boolean"}}, "required": ["instruction"]}},
    {"name": "background_uia_action", "description": "Invoke/set_value on a UI element without moving the mouse cursor", "inputSchema": {"type": "object", "properties": {"window_title": {"type": "string"}, "element_name": {"type": "string"}, "action": {"type": "string"}, "value": {"type": "string"}}, "required": ["element_name"]}},
    {"name": "document_read", "description": "Read .docx, .xlsx, .csv, .pdf, or text files directly", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "document_create", "description": "Create .docx, .md, .csv, or .txt documents", "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "title": {"type": "string"}}, "required": ["path", "content"]}},
    {"name": "str_replace_editor", "description": "View, str_replace, insert, or undo edits in a file", "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}, "path": {"type": "string"}, "old_str": {"type": "string"}, "new_str": {"type": "string"}}, "required": ["command", "path"]}},
    {"name": "browser_action", "description": "Control browser tabs, pages, links, and forms", "inputSchema": {"type": "object", "properties": {"action": {"type": "string"}, "url": {"type": "string"}, "text": {"type": "string"}, "value": {"type": "string"}}, "required": ["action"]}},
    {"name": "terminal_run", "description": "Run a PowerShell command and return structured exit_code/stdout/stderr", "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}, "cwd": {"type": "string"}}, "required": ["command"]}},
]


def handle_rpc(req: dict) -> dict | None:
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kitsu-mcp-server", "version": "1.1.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _EXPOSED_TOOLS}}
    if method == "tools/call":
        tname = str(params.get("name", ""))
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        res = win_tools.execute_tool(tname, targs)
        txt = res[0] if isinstance(res, tuple) else str(res)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": txt}]},
        }
    if req_id is None:
        return None
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}}


def main() -> None:
    memory_db.init_db()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_rpc(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as e:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": str(e)}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
