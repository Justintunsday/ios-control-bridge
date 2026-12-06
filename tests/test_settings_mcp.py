import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ios_control_bridge.settings_mcp import respond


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
        get, set_ = listed["result"]["tools"]
        self.assertIn("voiceover", set_["inputSchema"]["properties"]["setting"]["enum"])
        self.assertIn("flashlight", set_["inputSchema"]["properties"]["setting"]["enum"])
        self.assertIn("wifi", get["inputSchema"]["properties"]["setting"]["enum"])
        self.assertNotIn("wifi", set_["inputSchema"]["properties"]["setting"]["enum"])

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
