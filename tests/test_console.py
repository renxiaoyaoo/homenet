import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from apps.ops import app


class ConsoleDiagnosticsTest(unittest.TestCase):
    def device_result(self, devices, output, details=None):
        with (
            patch.object(app, "instance_device_details", return_value=details or {}),
            patch.object(app, "run_text_command", AsyncMock(return_value=output)),
        ):
            return asyncio.run(app.probe_devices({"devices": devices}))

    def test_known_mac_wins_over_recycled_address(self):
        result = self.device_result(
            [{"id": "laptop", "ip": "192.0.2.10", "macs": ["02:00:00:00:00:01"]}],
            "__LEASES__\n9999999999 02:00:00:00:00:02 192.0.2.10 Other *\n"
            "9999999999 02:00:00:00:00:01 192.0.2.20 Laptop *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:01 REACHABLE",
        )
        laptop = next(row for row in result["items"] if row["id"] == "laptop")
        self.assertEqual(laptop["current_ip"], "192.0.2.20")
        self.assertEqual(laptop["current_mac"], "02:00:00:00:00:01")

    def test_hostname_does_not_claim_another_mac(self):
        result = self.device_result(
            [{"id": "phone", "macs": ["02:00:00:00:00:01"], "hostnames": ["iPhone"]}],
            "__LEASES__\n9999999999 02:00:00:00:00:02 192.0.2.20 iPhone *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE",
        )
        phone = next(row for row in result["items"] if row["id"] == "phone")
        self.assertEqual(phone["current_mac"], "")
        self.assertEqual(result["summary"]["unknown_count"], 1)

    def test_lease_or_stale_neighbor_is_not_proof_of_online(self):
        for state in ("STALE", "FAILED", "INCOMPLETE"):
            with self.subTest(state=state):
                result = self.device_result(
                    [{"id": "laptop", "ip": "192.0.2.10", "macs": ["02:00:00:00:00:01"]}],
                    "__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.10 Laptop *\n__NEIGH__\n"
                    f"192.0.2.10 dev br-lan lladdr 02:00:00:00:00:01 {state}",
                )
                self.assertEqual(result["items"][0]["status"], "unknown")

    def test_router_probe_failure_is_not_online(self):
        with (
            patch.object(app, "instance_device_details", return_value={}),
            patch.object(app, "run_text_command", AsyncMock(side_effect=RuntimeError("unreachable"))),
        ):
            result = asyncio.run(app.probe_devices({"devices": [{"id": "openwrt-gateway"}]}))
        self.assertEqual(result["items"][0]["status"], "unknown")
        self.assertNotIn("router-probe", result["items"][0]["evidence"])

    def test_dynamic_device_does_not_inherit_metadata_address(self):
        result = self.device_result(
            [{"id": "phone", "ip": "192.0.2.10"}],
            "__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.20 Phone *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:01 REACHABLE",
            {"phone": {"id": "phone", "macs": ["02:00:00:00:00:01"]}},
        )
        self.assertEqual(result["items"][0]["ip"], "192.0.2.20")
        self.assertEqual(result["items"][0]["status"], "ok")

    def test_unknown_relay_client_keeps_lease_mac(self):
        result = self.device_result([], "__LEASES__\n"
            "9999999999 02:00:00:00:00:01 192.0.2.20 Phone *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE")
        self.assertEqual(result["items"][0]["current_mac"], "02:00:00:00:00:01")

    def test_relay_arp_is_not_proof_of_client_online(self):
        result = self.device_result(
            [{"id": "phone", "macs": ["02:00:00:00:00:01"]},
             {"id": "wrt-room", "macs": ["02:00:00:00:00:02"]}],
            "__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.20 Phone *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE")
        phone = next(row for row in result["items"] if row["id"] == "phone")
        self.assertTrue(phone["via_room_relay"])
        self.assertEqual(phone["current_mac"], "02:00:00:00:00:01")
        self.assertEqual(phone["status"], "unknown")

    def test_failed_neighbor_without_mac_is_retained(self):
        self.assertEqual(app.parse_neighbors("192.0.2.20 dev br-lan FAILED")["192.0.2.20"]["state"], "FAILED")

    def test_matching_lease_does_not_hide_neighbor_mac_conflict(self):
        result = self.device_result(
            [{"id": "phone", "macs": ["02:00:00:00:00:01"]}],
            "__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.20 Phone *\n__NEIGH__\n"
            "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE")
        self.assertEqual(result["items"][0]["status"], "warn")

    def test_relay_client_can_be_verified_by_ping(self):
        initial = ("__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.20 Phone *\n__NEIGH__\n"
                   "192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE")
        verified = "__ONLINE__192.0.2.20\n__PING_NEIGH__\n192.0.2.20 dev br-lan lladdr 02:00:00:00:00:02 REACHABLE"
        with (
            patch.object(app, "instance_device_details", return_value={}),
            patch.object(app, "run_text_command", AsyncMock(side_effect=[initial, verified])),
        ):
            result = asyncio.run(app.probe_devices({"devices": [
                {"id": "phone", "macs": ["02:00:00:00:00:01"]},
                {"id": "wrt-room", "macs": ["02:00:00:00:00:02"]},
            ]}))
        phone = next(row for row in result["items"] if row["id"] == "phone")
        self.assertEqual(phone["status"], "ok")
        self.assertIn("ping", phone["evidence"])

    def test_duplicate_hostname_is_not_a_unique_identity(self):
        result = self.device_result(
            [{"id": "phone", "hostnames": ["iPhone"]}],
            "__LEASES__\n9999999999 02:00:00:00:00:01 192.0.2.20 iPhone *\n"
            "9999999999 02:00:00:00:00:02 192.0.2.21 iPhone *\n__NEIGH__")
        self.assertEqual(result["summary"]["unknown_count"], 2)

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
