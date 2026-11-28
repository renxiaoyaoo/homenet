import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from apps.ops import app


class ConsoleDiagnosticsTest(unittest.TestCase):
    def test_room_backhaul_uses_design_threshold(self) -> None:
        stations = [{"mac": "02:00:00:00:00:01", "signal": -77, "inactive_ms": 10}]
        result = app.weak_wifi_items(stations, {}, threshold=-72)
        self.assertEqual(len(result), 1)

    def test_routing_write_is_rejected_when_disabled(self) -> None:
        with patch.object(app, "ROUTING_WRITE_ENABLED", False):
            response = asyncio.run(app.api_routing_add(None))
        self.assertEqual(response.status, 403)
        self.assertFalse(json.loads(response.body)["ok"])

    def test_failed_routing_change_rolls_back_store_and_runtime(self) -> None:
        before = {"entries": [{"id": "old"}], "permanent_candidates": []}
        after = {"entries": [{"id": "new"}], "permanent_candidates": []}
        item = {"value": "example.com", "policy": "PROXY"}
        with (
            patch.object(app, "save_routing_store") as save,
            patch.object(app, "apply_routing", AsyncMock(side_effect=[(False, "reload failed"), (True, "restored")])),
            patch.object(app, "audit_routing") as audit,
        ):
            ok, detail = asyncio.run(app.apply_routing_change(before, after, "rule-add", item))
        self.assertFalse(ok)
        self.assertIn("rollback succeeded", detail)
        self.assertEqual([call.args[0] for call in save.call_args_list], [after, before])
        self.assertEqual(audit.call_args.args[1], "rolled-back")

    def test_wifi_errors_reports_group_key_failure(self) -> None:
        result = app.parse_wifi_errors("hostapd: WPA: group key handshake failed")
        self.assertEqual(result["status"], "warn")
        self.assertIn("1", result["detail"])

    def test_wifi_errors_ok_without_events(self) -> None:
        result = app.parse_wifi_errors("")
        self.assertEqual(result["status"], "ok")

    def test_dhcp_declines_warns_on_recent_conflicts(self) -> None:
        result = app.parse_dhcp_declines("dnsmasq-dhcp: DHCPDECLINE(br-lan) 192.0.2.10 02:00:00:00:00:01")
        self.assertEqual(result["status"], "warn")
        self.assertIn("1 次", result["detail"])

    def test_dhcp_declines_ok_without_events(self) -> None:
        result = app.parse_dhcp_declines("")
        self.assertEqual(result["status"], "ok")

    def test_successful_refresh_clears_stale_errors(self) -> None:
        app.STATE["errors"] = ["stale"]
        empty_checks = {"ok": True, "checks": []}
        empty_devices = {"ok": True, "items": [], "summary": {}}
        with (
            patch.object(app, "load_metadata", AsyncMock(return_value={})),
            patch.object(app, "probe_services", AsyncMock(return_value=([], []))),
            patch.object(app, "probe_foundation_checks", AsyncMock(return_value=empty_checks)),
            patch.object(app, "probe_network_diagnostics", AsyncMock(return_value=empty_checks)),
            patch.object(app, "probe_devices", AsyncMock(return_value=empty_devices)),
            patch.object(app, "build_console", return_value={}),
        ):
            asyncio.run(app.refresh_state())
        self.assertEqual(app.STATE["errors"], [])

    def test_dynamic_device_is_matched_by_mac(self) -> None:
        metadata = {
            "devices": [{
                "id": "phone",
                "name": "Phone",
                "macs": ["02:00:00:00:00:01"],
                "presence": "optional",
            }]
        }
        router_output = "\n".join([
            "__LEASES__",
            "9999999999 02:00:00:00:00:01 192.0.2.216 iPhone *",
            "__NEIGH__",
            "192.0.2.216 dev br-lan lladdr 02:00:00:00:00:01 REACHABLE",
        ])
        with (
            patch.object(app, "instance_device_details", return_value={}),
            patch.object(app, "run_text_command", AsyncMock(return_value=router_output)),
        ):
            result = asyncio.run(app.probe_devices(metadata))

        self.assertEqual(result["summary"]["unknown_count"], 0)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["id"], "phone")
        self.assertEqual(result["items"][0]["ip"], "192.0.2.216")
        self.assertEqual(result["items"][0]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
