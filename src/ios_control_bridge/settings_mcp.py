"""Expose the fixed iosctl device and system adapters over local MCP stdio."""
import json
import sys

from . import __version__
from .mcp_parameters import INPUTS, arguments
from .registry import OPERATIONS, catalog, invoke
from .result import result
from .settings import SUPPORTED_SETTINGS, WRITABLE_SETTINGS

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

SETTINGS_TOOLS = {"settings.get": "get_setting", "settings.set": "set_setting"}
TOOL_OPERATIONS = {
    SETTINGS_TOOLS.get(operation.name, operation.name.replace(".", "_")): operation
    for operation in OPERATIONS if operation.implemented
}

TOOLS = {
    "get_setting": {
        "name": "get_setting",
        "description": "Read an iPhone setting directly. Use flashlight for the torch (手电筒/手電筒) "
                       "and voiceover for VoiceOver (旁白).",
        "inputSchema": {
            "type": "object",
            "properties": {"setting": {"type": "string", "enum": list(SUPPORTED_SETTINGS)}},
            "required": ["setting"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "set_setting": {
        "name": "set_setting",
        "description": "Change and verify an iPhone setting directly. For 打开/关闭手电筒 or turn on/off the "
                       "torch, set flashlight to true/false. Use voiceover for VoiceOver (旁白). "
                       "Use this tool before UI automation for supported settings. Report success only for verified.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "setting": {"type": "string", "enum": list(WRITABLE_SETTINGS)},
                "value": {
                    "description": "Boolean for flashlight, voiceover, low_power and orientation_lock. "
                                   "Number from 0 to 1 for volume and brightness.",
                    "anyOf": [{"type": "boolean"}, {"type": "number", "minimum": 0, "maximum": 1}],
                },
            },
            "required": ["setting", "value"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False,
        },
    },
}

TOOLS["capabilities"] = {
    "name": "capabilities",
    "description": "Discover direct iPhone system APIs and their current readiness. Covers settings, alarms, "
                   "calendars, reminders, Siri language, Live Activities, browser, weather, files and installed "
                   "app adapters. An unavailable capability cannot be verified through this API.",
    "inputSchema": arguments(service={
        "type": "string", "enum": sorted({op.name.split(".")[0] for op in OPERATIONS}),
    }),
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}
for tool_name, operation in TOOL_OPERATIONS.items():
    if tool_name in TOOLS:
        continue
    description = operation.summary
    annotations = {"readOnlyHint": not operation.mutates}
    if operation.mutates:
        description += ". Run only for an explicit user request specifying the intended change."
        annotations["destructiveHint"] = operation.name not in ("alarms.set_enabled", "browser.open", "siri.language.set")
    TOOLS[tool_name] = {
        "name": tool_name, "description": description,
        "inputSchema": INPUTS.get(operation.name, {"type": "object"}), "annotations": annotations,
    }


def _capabilities(params):
    service = params.get("service")
    if set(params) - {"service"} or (service is not None and
                                   service not in TOOLS["capabilities"]["inputSchema"]["properties"]["service"]["enum"]):
        return result("capabilities", "error", reason="invalid_service")
    rows = catalog(service)
    names = {operation.name: name for name, operation in TOOL_OPERATIONS.items()}
    for row in rows:
        row["tool"] = names.get(row["name"])
    return result("capabilities", "verified", data={"operations": rows},
                  source="declared_catalog+runtime_probe", complete=True)


def _dispatch(method, params):
    if method == "initialize":
        version = params.get("protocolVersion")
        return {"protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {}}, "serverInfo": {"name": "ioscontrol", "version": __version__},
                "instructions": "Use ioscontrol for iPhone actions and queries. Check capabilities if the operation "
                                "is unclear. When the direct adapter is unavailable, report its status. "
                                "A partial or unavailable result does not confirm a change."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": list(TOOLS.values())}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            raise ValueError("Unknown tool")
        args = params.get("arguments", {})
        if not isinstance(args, dict):
            raise ValueError("Expected tool arguments to be an object")
        value = _capabilities(args) if name == "capabilities" else invoke(TOOL_OPERATIONS[name].name, args)
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                "isError": value["status"] != "verified"}
    raise LookupError("Method not found")


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def respond(line):
    try:
        request = json.loads(line)
    except ValueError:
        return _error(None, -32700, "Parse error")
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Invalid request")
    if "id" not in request:
        return None
    request_id = request["id"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "Expected an object")
    try:
        value = _dispatch(request.get("method"), params)
    except LookupError:
        return _error(request_id, -32601, "Method not found")
    except ValueError as error:
        return _error(request_id, -32602, str(error))
    except (OSError, OverflowError, TypeError):
        return _error(request_id, -32603, "Direct adapter error")
    return {"jsonrpc": "2.0", "id": request_id, "result": value}


def main():
    for line in sys.stdin:
        response = respond(line)
        if response is not None:
            print(json.dumps(response, ensure_ascii=True, allow_nan=False), flush=True)
    return 0
