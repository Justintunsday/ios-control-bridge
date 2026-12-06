import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ios_control_bridge.settings_mcp import respond
from ios_control_bridge.registry import OPERATIONS


def request(method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


class SettingsMCPTests(unittest.TestCase):
    def test_stdio_catalog_supports_voiceover_and_keeps_network_read_only(self):
        protocol = request("initialize", protocolVersion="2024-11-05")
        catalog = request("tools/list")
        server = subprocess.run([sys.executable, "-B", str(ROOT / "bin/iosctl-settings-mcp")],
                                input=protocol + "\n" + catalog + "\n", capture_output=True,
                                encoding="utf-8", timeout=5, check=True)
        initialized, listed = map(json.loads, server.stdout.splitlines())
        self.assertEqual(initialized["result"]["protocolVersion"], "2024-11-05")
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        get, set_ = tools["get_setting"], tools["set_setting"]
        self.assertIn("voiceover", set_["inputSchema"]["properties"]["setting"]["enum"])
        self.assertIn("flashlight", set_["inputSchema"]["properties"]["setting"]["enum"])
        self.assertIn("wifi", get["inputSchema"]["properties"]["setting"]["enum"])
        self.assertNotIn("wifi", set_["inputSchema"]["properties"]["setting"]["enum"])

    def test_every_implemented_operation_has_a_direct_tool(self):
        listed = respond(request("tools/list"))["result"]["tools"]
        names = {tool["name"] for tool in listed}
        aliases = {"settings.get": "get_setting", "settings.set": "set_setting"}
        self.assertEqual(names, {"capabilities"} | {
            aliases.get(op.name, op.name.replace(".", "_")) for op in OPERATIONS if op.implemented
        })

    def test_capabilities_identify_tool_and_report_unavailable_adapter(self):
        with patch("ios_control_bridge.settings_mcp.catalog", return_value=[
            {"name": "alarms.list", "runtime": {"ready_to_query": False, "reason": "native_helper_missing"}},
        ]) as catalog:
            reply = respond(request("tools/call", name="capabilities",
                                    arguments={"service": "alarms"}))["result"]
        catalog.assert_called_once_with("alarms")
        row = json.loads(reply["content"][0]["text"])["data"]["operations"][0]
        self.assertEqual(row["tool"], "alarms_list")
        self.assertFalse(row["runtime"]["ready_to_query"])

    def test_service_tools_use_the_verified_registry_boundary(self):
        arguments = {"hour": 7, "minute": 30, "title": "Wake up"}
        reply = {"status": "error", "reason": "native_process_timeout"}
        with patch("ios_control_bridge.settings_mcp.invoke", return_value=reply) as invoke:
            answer = respond(request("tools/call", name="alarms_create", arguments=arguments))["result"]
        invoke.assert_called_once_with("alarms.create", arguments)
        self.assertTrue(answer["isError"])
        self.assertEqual(json.loads(answer["content"][0]["text"]), reply)

    def test_partial_readback_is_a_tool_error(self):
        value = {"status": "partial", "reason": "readback_mismatch"}
        with patch("ios_control_bridge.settings_mcp.invoke", return_value=value) as invoke:
            result = respond(request("tools/call", name="set_setting",
                                     arguments={"setting": "voiceover", "value": True}))["result"]
        invoke.assert_called_once_with("settings.set", {"setting": "voiceover", "value": True})
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), value)

    def test_unknown_tool_is_rejected_without_device_calls(self):
        with patch("ios_control_bridge.settings_mcp.invoke") as invoke:
            response = respond(request("tools/call", name="shell"))
        self.assertEqual(response["error"]["code"], -32602)
        invoke.assert_not_called()
