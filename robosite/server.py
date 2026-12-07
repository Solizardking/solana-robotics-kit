"""Solana Robotics site + MCP endpoint (Streamable HTTP, JSON-RPC 2.0).

GET /mcp  -> interactive page for browsers, server card JSON otherwise
POST /mcp -> MCP JSON-RPC (initialize, tools/list, tools/call, ping)
"""
import json
import math
import os
import time
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

HERE = Path(__file__).parent
RPC_URL = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
PROTOCOL = "2025-03-26"
INFO = {"name": "solana-robotics", "title": "Solana Robotics MCP", "version": "1.0.0"}

app = FastAPI(title="Solana Robotics", docs_url=None, redoc_url=None)

# ---- tools -----------------------------------------------------------------

JOINTS = ["base", "shoulder", "elbow", "wrist", "gripper"]


def _rpc(method, params=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}).encode()
    req = urllib.request.Request(RPC_URL, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        out = json.load(r)
    if "error" in out:
        raise ValueError(out["error"].get("message", "RPC error"))
    return out["result"]


def t_telemetry(a):
    t = time.time()
    joints = {j: round(math.sin(t * (0.6 + i * 0.25) + i) * 45, 2) for i, j in enumerate(JOINTS)}
    return {
        "simulated": True,
        "note": "Illustrative telemetry. Not live hardware data. Physical motion disabled.",
        "robot": "CLAWD ASV-1",
        "battery_pct": 94,
        "system_load_pct": 32,
        "mission_pct": 76,
        "joints_deg": joints,
    }


def t_plan(a):
    target = a.get("target_deg", {})
    steps = int(min(max(a.get("steps", 5), 2), 50))
    plan = []
    for s in range(steps + 1):
        f = (1 - math.cos(math.pi * s / steps)) / 2  # ease in/out
        plan.append({j: round(float(target.get(j, 0)) * f, 2) for j in JOINTS})
    peak = max((abs(float(v)) for v in target.values()), default=0)
    return {"simulated": True, "waypoints": plan, "max_joint_deg": peak, "within_limits": peak <= 90}


def t_interlock(a):
    checks = {
        "emergency_stop_released": bool(a.get("estop_released", False)),
        "controller_acknowledged": bool(a.get("controller_ack", False)),
        "workspace_clear": bool(a.get("workspace_clear", False)),
    }
    armed = all(checks.values())
    return {"checks": checks, "motion_permitted": armed,
            "state": "ARMED (simulation only)" if armed else "LOCKED",
            "note": "Physical motion is disabled on this public endpoint."}


def t_balance(a):
    addr = str(a.get("address", "")).strip()
    if not (32 <= len(addr) <= 44):
        raise ValueError("address must be a base58 Solana address")
    v = _rpc("getBalance", [addr])["value"]
    return {"address": addr, "lamports": v, "sol": v / 1e9, "network": "mainnet-beta"}


def t_slot(a):
    return {"slot": _rpc("getSlot"), "network": "mainnet-beta", "block_height": _rpc("getBlockHeight")}


def t_parts(a):
    return {"kit": "CLAWD ASV-1", "parts": [
        {"id": "controller", "name": "Controller board", "role": "Runs agent + safety interlocks"},
        {"id": "arm", "name": "5-DOF arm", "role": "Base, shoulder, elbow, wrist, gripper"},
        {"id": "estop", "name": "Emergency stop", "role": "Hardware cut-off, independent of software"},
        {"id": "wallet", "name": "Signer", "role": "Attests missions on Solana"},
    ]}


def _schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


TOOLS = {
    "robot_telemetry": (t_telemetry, "Simulated joint telemetry for CLAWD ASV-1.", _schema(), True),
    "plan_motion": (t_plan, "Plan an eased joint trajectory (simulation).",
                    _schema({"target_deg": {"type": "object", "description": "Joint name to degrees"},
                             "steps": {"type": "integer", "minimum": 2, "maximum": 50}}, ["target_deg"]), True),
    "check_safety_interlock": (t_interlock, "Evaluate the physical safety interlock chain.",
                    _schema({"estop_released": {"type": "boolean"}, "controller_ack": {"type": "boolean"},
                             "workspace_clear": {"type": "boolean"}}), True),
    "solana_balance": (t_balance, "Live SOL balance of an address on Solana mainnet.",
                    _schema({"address": {"type": "string"}}, ["address"]), True),
    "solana_slot": (t_slot, "Live current slot and block height on Solana mainnet.", _schema(), True),
    "list_kit_parts": (t_parts, "Parts in the CLAWD ASV-1 robotics kit.", _schema(), True),
}


def tool_list():
    return [{"name": n, "description": d, "inputSchema": s,
             "annotations": {"readOnlyHint": ro, "openWorldHint": n.startswith("solana_")}}
            for n, (_, d, s, ro) in TOOLS.items()]


def handle(msg):
    mid, method, p = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None  # notification

    def ok(r):
        return {"jsonrpc": "2.0", "id": mid, "result": r}

    def err(c, m):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": c, "message": m}}

    if method == "initialize":
        return ok({"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": INFO,
                   "instructions": "Robot tools are simulations. Solana tools read live mainnet data."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_list()})
    if method == "tools/call":
        name = p.get("name")
        if name not in TOOLS:
            return err(-32602, f"Unknown tool: {name}")
        try:
            out = TOOLS[name][0](p.get("arguments") or {})
            return ok({"content": [{"type": "text", "text": json.dumps(out, indent=2)}],
                       "structuredContent": out, "isError": False})
        except Exception as e:  # tool errors are results, per MCP spec
            return ok({"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True})
    return err(-32601, f"Method not found: {method}")


CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS"}


@app.options("/mcp")
async def mcp_options():
    return Response(status_code=204, headers=CORS)


@app.post("/mcp")
async def mcp_post(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "Parse error"}}, 400, CORS)
    batch = isinstance(body, list)
    replies = [r for r in (handle(m) for m in (body if batch else [body])) if r]
    if not replies:
        return Response(status_code=202, headers=CORS)
    return JSONResponse(replies if batch else replies[0], headers=CORS)


@app.get("/mcp")
async def mcp_get(request: Request):
    if "text/html" in request.headers.get("accept", ""):
        return FileResponse(HERE / "mcp.html", headers=CORS)
    return JSONResponse(card(request), headers=CORS)


def card(request):
    base = f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"
    return {**INFO, "transport": {"type": "streamable-http", "url": f"{base}/mcp"},
            "protocolVersion": PROTOCOL, "tools": tool_list()}


@app.get("/.well-known/mcp/server-card.json")
async def server_card(request: Request):
    return JSONResponse(card(request), headers=CORS)


@app.get("/health")
async def health():
    return {"status": "ok"}


app.mount("/static", StaticFiles(directory=HERE), name="static")


@app.get("/")
async def index():
    return FileResponse(HERE / "index.html")
