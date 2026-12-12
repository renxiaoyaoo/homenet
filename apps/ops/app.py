import asyncio
import ipaddress
import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp
import yaml
from aiohttp import web

INSTANCE_DIR = Path(os.getenv("HOMENET_INSTANCE_DIR", "/homenet-instance")).resolve()
HOMENET_TOOL = Path(os.getenv("HOMENET_TOOL", "/tools/homenet.py")).resolve()
MIHOMO_URL = os.getenv("MIHOMO_URL", "http://127.0.0.1:9090").rstrip("/")
MIHOMO_HTTP_PROXY = os.getenv("MIHOMO_HTTP_PROXY", "http://127.0.0.1:7890")
MIHOMO_CONFIG = os.getenv("MIHOMO_CONFIG", "/mihomo-config.yaml")
MIHOMO_RUNTIME_CONFIG = os.getenv("MIHOMO_RUNTIME_CONFIG", "/root/.config/mihomo/config.yaml")
MIHOMO_CONFIG_WRITE = Path(os.getenv("MIHOMO_CONFIG_WRITE", "/mihomo-config/config.yaml")).resolve()
APPLE_HOME_HUB_IP = os.getenv("APPLE_HOME_HUB_IP", "").strip()
ROUTING_RULES_STORE = Path(os.getenv("ROUTING_RULES_STORE", "/runtime/routing/rules.json")).resolve()
ROUTING_AUDIT_LOG = Path(os.getenv("ROUTING_AUDIT_LOG", "/runtime/routing/audit.jsonl")).resolve()
ROUTING_RULE_DIR = Path(os.getenv("ROUTING_RULE_DIR", "/mihomo-rules")).resolve()
REFRESH = float(os.getenv("REFRESH", "60"))
NETWORK_DIAGNOSTICS_INTERVAL = float(os.getenv("NETWORK_DIAGNOSTICS_INTERVAL", "300"))
PORT = int(os.getenv("PORT", "9999"))
ROUTING_WRITE_ENABLED = os.getenv("HOMENET_ROUTING_WRITE_ENABLED", "0") == "1"
OPENWRT_HOST = os.getenv("OPENWRT_HOST", "192.168.50.1")
OPENWRT_USER = os.getenv("OPENWRT_USER", "root")
ROOM_AP_IP = os.getenv("ROOM_AP_IP", "192.168.50.2")
ROOM_AP_LOCAL_IP = os.getenv("ROOM_AP_LOCAL_IP", "192.168.51.1")
HOMENET_SERVER_IP = os.getenv("HOMENET_SERVER_IP", "127.0.0.1")
OPENWRT_WAN_INTERFACE = os.getenv("OPENWRT_WAN_INTERFACE", "wan")
MAC_STUDIO_SSH_HOST = os.getenv("MAC_STUDIO_SSH_HOST", "").strip()
MAC_STUDIO_SSH_USER = os.getenv("MAC_STUDIO_SSH_USER", "").strip()

STATE: dict[str, Any] = {
    "ok": False,
    "updated_at": 0,
    "errors": [],
    "metadata": {},
    "instance": {"site": {}, "networks": {}, "wifi": {}, "devices": [], "services": []},
    "home_services": [],
    "ports": [],
    "devices": [],
    "foundation_checks": {"ok": False, "checks": []},
    "network_diagnostics": {"ok": False, "checks": [], "summary": ""},
    "console": {"severity": "unknown", "headline": "Waiting for data", "layers": [], "entries": [], "unmanaged_ports": []},
}

ROUTING_POLICIES = {
    "DIRECT": {"provider": "ops-routing-direct", "label": "DIRECT"},
    "PROXY": {"provider": "ops-routing-proxy", "label": "PROXY"},
    "OPENAI": {"provider": "ops-routing-openai", "label": "OPENAI"},
    "JAPAN-AI": {"provider": "ops-routing-japan-ai", "label": "JAPAN-AI"},
    "IPV6-NODES": {"provider": "ops-routing-ipv6", "label": "IPV6-NODES"},
}
ROUTING_DURATIONS = {"1h": 3600, "today": 86400, "7d": 604800, "forever": None}
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9*_.-]+(?<!-)$", re.I)
IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
MIHOMO_SECRET_RE = re.compile(r"^\s*secret\s*:\s*(.*?)\s*$")


def add_error(message: str) -> None:
    now = time.strftime("%H:%M:%S")
    STATE["errors"] = ([f"{now} {message}"] + STATE.get("errors", []))[:8]


async def run_json_command(args: list[str], timeout: float = 12) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("timeout")
    if proc.returncode != 0:
        detail = (err or out).decode(errors="replace").strip()[:240]
        raise RuntimeError(detail or f"exit {proc.returncode}")
    return json.loads(out.decode())


async def run_text_command(args: list[str], timeout: float = 8) -> str:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("timeout")
    if proc.returncode != 0:
        detail = (err or out).decode(errors="replace").strip()[:240]
        raise RuntimeError(detail or f"exit {proc.returncode}")
    return out.decode(errors="replace")


async def load_metadata() -> dict[str, Any]:
    return await run_json_command(["python", str(HOMENET_TOOL), "metadata", "--instance", str(INSTANCE_DIR)])


def instance_from_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "site": metadata.get("site") or {},
        "networks": metadata.get("networks") or {},
        "wifi": metadata.get("wifi") or {},
        "devices": metadata.get("devices") or [],
        "services": metadata.get("service_directory") or [],
        "remote_ingress": metadata.get("remote_ingress") or [],
    }


def service_local_url(metadata: dict[str, Any], service_id: str) -> str:
    for service in metadata.get("service_directory") or []:
        if isinstance(service, dict) and service.get("id") == service_id:
            return str(service.get("local_url") or "")
    return ""


def instance_device_details() -> dict[str, dict[str, Any]]:
    try:
        doc = yaml.safe_load((INSTANCE_DIR / "devices.yaml").read_text(encoding="utf-8")) or {}
    except OSError:
        return {}
    devices = doc.get("devices") if isinstance(doc, dict) else []
    if not isinstance(devices, list):
        return {}
    return {
        str(device.get("id")): device
        for device in devices
        if isinstance(device, dict) and device.get("id")
    }


def service_ports(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for port in metadata.get("port_inventory") or []:
        if not isinstance(port, dict):
            continue
        rows.append({
            "service_key": str(port.get("service_id") or ""),
            "module_enabled": port.get("module_enabled"),
            "host": str(port.get("host") or ""),
            "port": str(port.get("port") or ""),
            "proto": str(port.get("proto") or "tcp"),
            "service": port.get("service") or port.get("service_id") or "",
            "owner": port.get("owner") or "",
            "scope": port.get("scope") or "",
            "note": port.get("note") or "",
        })
    return sorted(rows, key=lambda item: (item["host"], int(str(item["port"] or "0").split("-", 1)[0] or 0), item["proto"]))


def attach_ports(services: list[dict[str, Any]], ports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_service: dict[str, list[dict[str, Any]]] = {}
    for port in ports:
        public_port = {k: v for k, v in port.items() if k != "service_key"}
        by_service.setdefault(port.get("service_key", ""), []).append(public_port)
    for service in services:
        service["ports"] = by_service.get(service.get("key", ""), [])
    return services


def proc_address_is_loopback(value: str) -> bool:
    address = value.rsplit(":", 1)[0]
    try:
        raw = bytes.fromhex(address)
        if len(raw) == 4:
            packed = raw[::-1]
        elif len(raw) == 16:
            packed = b"".join(raw[index:index + 4][::-1] for index in range(0, 16, 4))
        else:
            return False
        return ipaddress.ip_address(packed).is_loopback
    except ValueError:
        return False


def tcp_ports_from_proc(paths: tuple[str, ...] = ("/proc/net/tcp", "/proc/net/tcp6"), include_loopback: bool = True) -> set[int]:
    ports: set[int] = set()
    for path in paths:
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) >= 4 and parts[3] == "0A" and (include_loopback or not proc_address_is_loopback(parts[1])):
                try:
                    ports.add(int(parts[1].rsplit(":", 1)[1], 16))
                except ValueError:
                    pass
    return ports


def udp_ports_from_proc(paths: tuple[str, ...] = ("/proc/net/udp", "/proc/net/udp6")) -> set[int]:
    ports: set[int] = set()
    for path in paths:
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) >= 2:
                try:
                    ports.add(int(parts[1].rsplit(":", 1)[1], 16))
                except ValueError:
                    pass
    return ports


async def probe_http(session: aiohttp.ClientSession, service: dict[str, Any]) -> dict[str, Any]:
    started = time.time()
    url = service.get("local_url") or ""
    try:
        async with session.get(url, allow_redirects=False) as resp:
            await resp.read()
            status = "ok" if resp.status < 400 or resp.status in {401, 403} else ("warn" if resp.status < 500 else "bad")
            detail = f"HTTP {resp.status}"
    except Exception as exc:
        status = "bad"
        detail = type(exc).__name__
    return {
        "key": service.get("id"),
        "name": service.get("name") or service.get("id"),
        "kind": service.get("category") or "other",
        "role": service.get("role") or "",
        "href": service.get("remote_url") or "",
        "local_href": service.get("local_url") or "",
        "status": status,
        "latency_ms": round((time.time() - started) * 1000),
        "detail": detail,
    }


async def probe_tcp(service: dict[str, Any], port: dict[str, Any]) -> dict[str, Any]:
    started = time.time()
    host = port.get("host") or service.get("host") or "127.0.0.1"
    raw_port = str(port.get("port") or "0").split("-", 1)[0]
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, int(raw_port)), timeout=1.3)
        writer.close()
        await writer.wait_closed()
        status = "ok"
        detail = f"tcp/{raw_port} open"
    except Exception as exc:
        status = "bad"
        detail = f"tcp/{raw_port} {type(exc).__name__}"
    return {
        "key": service.get("id"),
        "name": service.get("name") or service.get("id"),
        "kind": service.get("category") or "other",
        "role": service.get("role") or "",
        "href": service.get("remote_url") or "",
        "local_href": service.get("local_url") or "",
        "status": status,
        "latency_ms": round((time.time() - started) * 1000),
        "detail": detail,
    }


def base_service(service: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": service.get("id"),
        "name": service.get("name") or service.get("id"),
        "kind": service.get("category") or "other",
        "role": service.get("role") or "",
        "href": service.get("remote_url") or "",
        "local_href": service.get("local_url") or "",
        "status": "tracked",
        "latency_ms": 0,
        "detail": f"{service.get('runtime', 'runtime')} · {service.get('host', '')}".strip(" ·"),
    }


def severity(status: str) -> int:
    return {"bad": 4, "down": 4, "warn": 3, "unknown": 2, "tracked": 1, "ok": 0}.get(status or "unknown", 2)


def merge_services(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row.get("key") or row.get("name")
        if key not in merged:
            merged[key] = {**merged.get(key, {}), **row}
            continue
        current_status = str(merged[key].get("status") or "")
        incoming_status = str(row.get("status") or "")
        replaces_placeholder = current_status in {"", "unknown", "tracked"} and incoming_status not in {"", "unknown", "tracked"}
        if replaces_placeholder or severity(incoming_status) > severity(current_status):
            merged[key] = {**merged[key], **row}
    return sorted(merged.values(), key=lambda item: (item.get("kind", ""), item.get("name", "")))


async def probe_services(metadata: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    services = [service for service in metadata.get("service_directory") or [] if service.get("module_enabled") is not False]
    ports = [port for port in service_ports(metadata) if port.get("module_enabled") is not False]
    rows = [base_service(service) for service in services if isinstance(service, dict)]
    service_by_id = {service.get("id"): service for service in services if isinstance(service, dict)}
    timeout = aiohttp.ClientTimeout(total=2.5)
    connector = aiohttp.TCPConnector(ssl=False)
    tasks = []
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "HomeNetConsole/1.0"}, connector=connector) as session:
        for service in services:
            if not isinstance(service, dict):
                continue
            url = service.get("local_url") or ""
            if urlparse(url).scheme in {"http", "https"}:
                tasks.append(probe_http(session, service))
            else:
                first_tcp = next((p for p in ports if p.get("service_key") == service.get("id") and "tcp" in str(p.get("proto", ""))), None)
                # A bare connect-and-close makes sshd log a failed handshake every minute.
                # Local listeners and the router's real SSH diagnostic cover port 22.
                if first_tcp and str(first_tcp.get("port") or "").split("-", 1)[0] != "22":
                    tasks.append(probe_tcp(service, first_tcp))
        for result in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(result, Exception):
                add_error(f"service probe failed: {type(result).__name__}: {result}")
            else:
                rows.append(result)

    tcp_listen = tcp_ports_from_proc()
    udp_listen = udp_ports_from_proc()
    for port in ports:
        service = service_by_id.get(port.get("service_key")) or {}
        proto = str(port.get("proto") or "")
        try:
            port_num = int(str(port.get("port") or "0").split("-", 1)[0])
        except ValueError:
            continue
        if "udp" in proto and "tcp" not in proto:
            rows.append({
                **base_service(service),
                "status": "ok" if port_num in udp_listen else "tracked",
                "detail": f"udp/{port_num} {'listening' if port_num in udp_listen else 'declared'}",
            })
        elif "tcp" in proto and port_num in tcp_listen:
            rows.append({**base_service(service), "status": "ok", "detail": f"tcp/{port_num} listening"})

    return attach_ports(merge_services(rows), ports), ports


def service_status(services: list[dict[str, Any]], key: str) -> str:
    for service in services:
        if service.get("key") == key:
            return str(service.get("status") or "unknown")
    return "unknown"


def worst(statuses: list[str]) -> str:
    return max(statuses or ["unknown"], key=severity)


def domain_status(statuses: list[str]) -> str:
    normalized = [status or "unknown" for status in statuses]
    if any(status in {"bad", "down"} for status in normalized):
        return "bad"
    if any(status == "warn" for status in normalized):
        return "warn"
    if all(status in {"ok", "tracked"} for status in normalized):
        return "ok"
    if any(status == "ok" for status in normalized) and all(status in {"ok", "tracked", "unknown"} for status in normalized):
        return "ok"
    return "unknown"


def layer(layer_id: str, title: str, status: str, detail: str, next_action: str, entry: str = "") -> dict[str, Any]:
    return {"id": layer_id, "title": title, "status": status, "detail": detail, "next_action": next_action, "entry": entry}


def check(check_id: str, title: str, status: str, detail: str, next_action: str = "", entry: str = "") -> dict[str, Any]:
    return {"id": check_id, "title": title, "status": status, "detail": detail, "next_action": next_action, "entry": entry}


def parse_ping_summary(text: str) -> dict[str, float | int | None]:
    packet_loss = None
    avg = None
    max_rtt = None
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s*packet loss", text)
    if loss_match:
        packet_loss = float(loss_match.group(1))
    rtt_match = re.search(r"(?:rtt|round-trip).*?=\s*([\d.]+)/([\d.]+)/([\d.]+)", text)
    if rtt_match:
        avg = float(rtt_match.group(2))
        max_rtt = float(rtt_match.group(3))
    return {"loss": packet_loss, "avg": avg, "max": max_rtt}


def ping_status(summary: dict[str, float | int | None], warn_ms: float, bad_ms: float) -> str:
    loss = float(summary.get("loss") or 0)
    avg = summary.get("avg")
    max_rtt = summary.get("max")
    if loss >= 30:
        return "bad"
    if loss > 0:
        return "warn"
    if avg is not None and float(avg) >= bad_ms:
        return "bad"
    if avg is not None and float(avg) >= warn_ms:
        return "warn"
    if max_rtt is not None and float(max_rtt) >= bad_ms * 2:
        return "warn"
    return "ok"


def parse_station_dump(text: str) -> list[dict[str, Any]]:
    stations: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        station = re.match(r"^Station\s+([0-9a-f:]+)", line.strip(), re.I)
        if station:
            if current:
                stations.append(current)
            current = {"mac": normalize_mac(station.group(1))}
            continue
        if not current:
            continue
        signal = re.search(r"signal:\s*(-?\d+)", line)
        if signal:
            current["signal"] = int(signal.group(1))
        inactive = re.search(r"inactive time:\s*(\d+)", line)
        if inactive:
            current["inactive_ms"] = int(inactive.group(1))
        tx = re.search(r"tx bitrate:\s*([\d.]+)", line)
        if tx:
            current["tx_mbps"] = float(tx.group(1))
        rx = re.search(r"rx bitrate:\s*([\d.]+)", line)
        if rx:
            current["rx_mbps"] = float(rx.group(1))
    if current:
        stations.append(current)
    return stations


def mac_suffix(mac: str) -> str:
    normalized = normalize_mac(mac)
    return normalized[-8:] if normalized else ""


def device_names_by_mac(metadata: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for device in metadata.get("devices") or []:
        if not isinstance(device, dict):
            continue
        name = str(device.get("name") or device.get("id") or "")
        for mac in device.get("macs") or []:
            result[normalize_mac(str(mac))] = name
    for device_id, detail in instance_device_details().items():
        name = str(detail.get("name") or device_id)
        for mac in detail.get("macs") or []:
            result[normalize_mac(str(mac))] = name
    return result


def weak_wifi_items(
    stations: list[dict[str, Any]],
    names: dict[str, str],
    threshold: int = -82,
    max_inactive_ms: int = 5_000,
) -> list[dict[str, Any]]:
    weak = []
    for station in stations:
        signal = station.get("signal")
        inactive_ms = int(station.get("inactive_ms") or 0)
        if signal is None or inactive_ms > max_inactive_ms:
            continue
        if int(signal) <= threshold:
            mac = str(station.get("mac") or "")
            weak.append({
                "mac": mac,
                "label": names.get(mac) or mac_suffix(mac),
                "signal": signal,
                "tx_mbps": station.get("tx_mbps"),
                "rx_mbps": station.get("rx_mbps"),
                "inactive_ms": inactive_ms,
            })
    return weak


def first_problem(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((item for item in sorted(items, key=lambda item: severity(str(item.get("status") or "unknown")), reverse=True) if item.get("status") in {"bad", "down", "warn", "unknown"}), None)


def expected_wifi(metadata: dict[str, Any], key: str) -> str:
    wifi = metadata.get("wifi") or {}
    item = wifi.get(key) if isinstance(wifi, dict) else {}
    return str((item or {}).get("ssid") or "")


def expected_wifi_items(metadata: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    wifi = metadata.get("wifi") or {}
    if not isinstance(wifi, dict):
        return []
    rows = []
    for key, item in wifi.items():
        if not isinstance(item, dict):
            continue
        ssid = str(item.get("ssid") or "")
        band = str(item.get("band") or "")
        purpose = str(item.get("purpose") or "")
        rows.append((str(key), ssid, band, purpose))
    return rows


def router_ssh_args(remote_command: str) -> list[str]:
    return [
        "ssh",
        "-F",
        "none",
        "-i",
        "/root/.ssh/id_ed25519",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=3",
        "-o",
        "StrictHostKeyChecking=accept-new",
        f"{OPENWRT_USER}@{OPENWRT_HOST}",
        remote_command,
    ]


def extract_block(text: str, start: str, end: str | None = None) -> str:
    if start not in text:
        return ""
    value = text.split(start, 1)[1]
    if end and end in value:
        value = value.split(end, 1)[0]
    return value.strip()


def uci_has_enabled_ssid(wireless_text: str, ssid: str) -> bool:
    if not ssid or ssid not in wireless_text:
        return False
    sections = wireless_text.split("\nwireless.")
    for section in sections:
        if f".ssid='{ssid}'" in section or f'.ssid="{ssid}"' in section or f".ssid={ssid}" in section:
            return ".disabled='1'" not in section and '.disabled="1"' not in section and ".disabled=1" not in section
    return False


def parse_radio_check(radio_text: str, radio_id: str, title: str, action: str) -> dict[str, Any]:
    try:
        parsed_radio = json.loads(radio_text)
        radio = parsed_radio.get(radio_id, parsed_radio) if isinstance(parsed_radio, dict) else {}
        radio_up = bool(radio.get("up")) and not bool(radio.get("disabled")) and not bool((radio.get("config") or {}).get("disabled")) and not bool(radio.get("retry_setup_failed"))
        interfaces = radio.get("interfaces") if isinstance(radio, dict) else []
        active_ssids = []
        for iface in interfaces if isinstance(interfaces, list) else []:
            config = iface.get("config") or {}
            ssid = config.get("ssid")
            if ssid and not config.get("disabled"):
                active_ssids.append(str(ssid))
        detail = f"{radio_id} up={radio.get('up')} disabled={radio.get('disabled') or (radio.get('config') or {}).get('disabled')} ssids={len(active_ssids)}"
        return check(radio_id, title, "ok" if radio_up else "bad", detail, action)
    except Exception:
        return check(radio_id, title, "warn", f"wifi status {radio_id} 返回无法解析。", "进入 OpenWrt 查看无线页面和系统日志。")


def parse_wan_check(wan_text: str) -> dict[str, Any]:
    try:
        wan = json.loads(wan_text)
        up = bool(wan.get("up"))
        pending = bool(wan.get("pending"))
        available = wan.get("available")
        l3_device = wan.get("l3_device") or wan.get("device") or ""
        ipv4 = wan.get("ipv4-address") or []
        ipv6 = wan.get("ipv6-address") or []
        has_addr = bool(ipv4 or ipv6)
        status = "ok" if up and has_addr else ("warn" if up or pending or available else "bad")
        detail = f"{OPENWRT_WAN_INTERFACE} up={up} addr4={len(ipv4)} addr6={len(ipv6)} dev={l3_device or 'none'}"
        return check("wan-link", "WAN / 拨号", status, detail, "WAN 异常时先看 OpenWrt 接口、PPPoE 和光猫。")
    except Exception:
        return check("wan-link", "WAN / 拨号", "warn", f"ifstatus {OPENWRT_WAN_INTERFACE} 返回无法解析。", "进入 OpenWrt 查看接口状态。")


def parse_dnsmasq_check(text: str) -> dict[str, Any]:
    normalized = text.lower()
    enabled = "enabled" in normalized
    running = "running" in normalized
    status = "ok" if enabled and running else ("warn" if enabled else "bad")
    detail = "dnsmasq enabled/running" if status == "ok" else f"dnsmasq {'enabled' if enabled else 'disabled'} / {'running' if running else 'not running'}"
    return check("router-dhcp", "DHCP / 路由 DNS", status, detail, "如果设备拿不到 IP 或显示无网络，先看 dnsmasq。")


def parse_dhcp_declines(text: str) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines() if "DHCPDECLINE" in line.upper()]
    if not lines:
        return check("dhcp-address-conflicts", "DHCP 地址冲突", "ok", "最近 100 条路由日志未发现 DHCPDECLINE。")
    clients = sorted({
        match.group(1).lower()
        for line in lines
        if (match := re.search(r"\b([0-9a-f]{2}(?::[0-9a-f]{2}){5})\b", line, re.I))
    })
    client_detail = f"，涉及 {len(clients)} 个客户端" if clients else ""
    return check(
        "dhcp-address-conflicts",
        "DHCP 地址冲突",
        "warn",
        f"最近 100 条路由日志发现 {len(lines)} 次 DHCPDECLINE{client_detail}。",
        "设备连上 Wi-Fi 但无法上网时，先检查卧室 relayd 邻居缓存；只清理异常缓存，不重置主路由。",
    )


def parse_wifi_errors(text: str) -> dict[str, Any]:
    events = [line.strip() for line in text.splitlines() if line.strip()]
    if not events:
        return check("wifi-errors", "近期无线错误", "ok", "当前路由日志未见关键无线失败。")
    return check(
        "wifi-errors",
        "近期无线错误",
        "warn",
        f"当前路由日志发现 {len(events)} 条关键无线失败。",
        "先查看 OpenWrt 系统日志；若反复出现 group key handshake failure，再检查 AP 和客户端兼容性。",
    )


def normalize_mac(value: str) -> str:
    return str(value or "").strip().lower()


def parse_dhcp_leases(text: str) -> dict[str, dict[str, Any]]:
    leases: dict[str, dict[str, Any]] = {}
    now = int(time.time())
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            expires_at = int(parts[0])
        except ValueError:
            expires_at = 0
        mac, ip, hostname = normalize_mac(parts[1]), parts[2], parts[3]
        leases[ip] = {
            "ip": ip,
            "mac": mac,
            "hostname": "" if hostname == "*" else hostname,
            "expires_at": expires_at,
            "active": expires_at == 0 or expires_at > now,
        }
    return leases


def parse_neighbors(text: str) -> dict[str, dict[str, Any]]:
    neighbors: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        ip = parts[0]
        mac = ""
        if "lladdr" in parts:
            index = parts.index("lladdr")
            if index + 1 < len(parts):
                mac = normalize_mac(parts[index + 1])
        state = parts[-1] if parts[-1].isupper() else ""
        neighbors[ip] = {"ip": ip, "mac": mac, "state": state}
    return neighbors


def ip_sort_key(value: str) -> tuple[int, int, int, int]:
    try:
        return tuple(int(part) for part in value.split("."))  # type: ignore[return-value]
    except Exception:
        return (999, 999, 999, 999)


async def probe_devices(metadata: dict[str, Any]) -> dict[str, Any]:
    details = instance_device_details()
    devices = []
    for item in metadata.get("devices") or []:
        if not isinstance(item, dict):
            continue
        device_id = str(item.get("id") or "")
        detail = details.get(device_id)
        devices.append({**item, **detail, "ip": detail.get("ip", "")} if detail else dict(item))
    for device_id, detail in details.items():
        if not any(str(item.get("id") or "") == device_id for item in devices):
            devices.append(detail)
    room_macs = {
        normalize_mac(mac)
        for device in devices
        if device.get("id") == "wrt-room"
        for mac in device.get("macs") or []
    }
    command = "echo __LEASES__; cat /tmp/dhcp.leases 2>/dev/null; echo __NEIGH__; ip neigh show 2>/dev/null"
    try:
        text = await run_text_command(router_ssh_args(command), timeout=8)
        leases = parse_dhcp_leases(extract_block(text, "__LEASES__", "__NEIGH__"))
        neighbors = parse_neighbors(extract_block(text, "__NEIGH__"))
        probe_ok = True
    except Exception as exc:
        add_error(f"device probe failed: {type(exc).__name__}: {exc}")
        leases, neighbors, probe_ok = {}, {}, False

    responded: set[str] = set()
    targets = []
    if probe_ok:
        for ip in sorted(set(leases) | {str(device.get("ip") or "") for device in devices}):
            try:
                address = ipaddress.ip_address(ip)
            except ValueError:
                continue
            neighbor = neighbors.get(ip) or {}
            if address.version == 4 and address.is_private and (neighbor.get("state") != "REACHABLE" or neighbor.get("mac") in room_macs):
                targets.append(ip)
        # One bounded batch inside the existing sampling cycle; no new daemon.
        if targets:
            command = " ".join(f"(ping -c 1 -W 1 {ip} >/dev/null 2>&1 && echo __ONLINE__{ip}) &" for ip in targets[:64])
            command += " wait; echo __PING_NEIGH__; ip neigh show 2>/dev/null"
            try:
                result = await run_text_command(router_ssh_args(command), timeout=6)
                responded = {line.removeprefix("__ONLINE__").strip() for line in result.splitlines() if line.startswith("__ONLINE__")}
                if "__PING_NEIGH__" in result:
                    neighbors = parse_neighbors(extract_block(result, "__PING_NEIGH__"))
            except Exception:
                pass  # Retain unknown status when reachability cannot be verified.

    leases_by_mac = {
        normalize_mac(str(lease.get("mac") or "")): lease
        for lease in leases.values()
        if normalize_mac(str(lease.get("mac") or ""))
    }
    rows = []
    seen_ips: set[str] = set()
    for device in devices:
        declared_ip = str(device.get("ip") or "")
        expected_macs = {normalize_mac(mac) for mac in device.get("macs") or []}
        expected_hosts = {str(host).strip().lower() for host in device.get("hostnames") or [] if str(host).strip()}
        # A name or recycled address must not override a known device identity.
        matches = [value for mac, value in leases_by_mac.items() if mac in expected_macs]
        matches.sort(key=lambda value: (not value.get("active"), value.get("ip") != declared_ip, value.get("ip", "")))
        lease = matches[0] if matches else {}
        if not lease and not expected_macs:
            lease = leases.get(declared_ip) or {}
            named = [value for value in leases.values() if str(value.get("hostname") or "").lower() in expected_hosts]
            if not lease and len(named) == 1:
                lease = named[0]
        current_ip = str(lease.get("ip") or declared_ip)
        if declared_ip:
            seen_ips.add(declared_ip)
        if current_ip:
            seen_ips.add(current_ip)
        neighbor = neighbors.get(current_ip) or {}
        address_lease = leases.get(current_ip) or {}
        address_conflict = bool(expected_macs and address_lease and address_lease.get("mac") not in expected_macs)
        lease_mac = normalize_mac(str(lease.get("mac") or ""))
        neighbor_mac = normalize_mac(str(neighbor.get("mac") or ""))
        current_mac = neighbor_mac or lease_mac
        lease_matches = bool(lease_mac and (not expected_macs or lease_mac in expected_macs))
        neighbor_matches = bool(neighbor_mac and (not expected_macs or neighbor_mac in expected_macs))
        via_room = bool(neighbor_mac and neighbor_mac in room_macs and lease_matches and device.get("id") != "wrt-room")
        if via_room and lease_mac:
            current_mac = lease_mac
        evidence = []
        if lease:
            evidence.append("DHCP")
        if neighbor:
            evidence.append(f"neighbor {neighbor.get('state') or 'seen'}")
        if current_ip in responded:
            evidence.append("ping")
        device_id = str(device.get("id") or "")
        presence = str(device.get("presence") or "")
        expected = bool(device.get("expected", True))
        reachable = neighbor.get("state") == "REACHABLE" or current_ip in responded
        failed = neighbor.get("state") in {"FAILED", "INCOMPLETE"}
        if declared_ip == OPENWRT_HOST or device_id == "openwrt-gateway":
            status = "ok" if probe_ok else "unknown"
            detail = "在线，主路由 SSH 读取成功" if probe_ok else "主路由探测失败，在线状态未确认"
            if probe_ok and "router-probe" not in evidence:
                evidence.append("router-probe")
        elif declared_ip in {"127.0.0.1", "localhost"}:
            status = "ok"
            detail = "在线，本机运行环境"
            evidence.append("local")
        elif declared_ip == HOMENET_SERVER_IP or device_id == "raspberrypi":
            status = "ok"
            detail = "在线，Console 正在此设备运行"
            if "local-runtime" not in evidence:
                evidence.append("local-runtime")
        elif not probe_ok:
            status, detail = "unknown", "无法读取主路由 DHCP/neighbor 证据。"
        elif address_conflict:
            status, detail = "warn", "声明地址被其他 MAC 使用，不能据此确认本设备在线"
        elif neighbor_mac and expected_macs and not neighbor_matches and not via_room:
            status, detail = "warn", "当前邻居 MAC 与设备声明不一致，不能仅凭 DHCP 租约确认身份"
        elif failed:
            status, detail = "unknown", "邻居解析失败，当前无法确认在线"
        elif (lease_matches or neighbor_matches) and not reachable:
            status, detail = "unknown", "只有租约或邻居缓存，当前在线状态待确认"
        elif via_room:
            status = "ok" if current_ip in responded else "unknown"
            detail = "在线，经卧室中继，连通验证通过" if current_ip in responded else "已分配地址，经卧室中继；代理 ARP 不能证明终端在线"
            if declared_ip and current_ip and current_ip != declared_ip:
                status = "warn"
                detail += f"；当前租约 IP 为 {current_ip}，与声明地址不同"
        elif declared_ip and lease_matches and current_ip and current_ip != declared_ip:
            status = "warn"
            detail = f"在线，当前 IP 为 {current_ip}，等待重新获取固定地址"
        elif neighbor_matches or lease_matches:
            status = "ok"
            detail = "在线"
        elif current_mac and expected_macs and current_mac not in expected_macs:
            status = "warn"
            detail = "IP 当前 MAC 与声明不一致"
        elif reachable:
            status = "ok"
            detail = "在线，未声明 MAC"
        elif not expected:
            status = "tracked"
            detail = "保留设备，当前未在线"
        elif presence in {"optional", "intermittent"}:
            status = "sleeping"
            detail = "未发现当前在线证据"
        else:
            status = "offline"
            detail = "未在线"
        rows.append({
            "id": device_id or device.get("id"),
            "name": device.get("name") or device.get("id"),
            "role": device.get("role") or "",
            "network": device.get("network") or "",
            "ip": declared_ip or current_ip,
            "current_ip": current_ip,
            "expected": expected,
            "presence": presence,
            "expected_macs": sorted(expected_macs),
            "current_mac": current_mac,
            "lease_mac": lease_mac,
            "neighbor_mac": neighbor_mac,
            "hostname": lease.get("hostname") or (device.get("hostnames") or [""])[0],
            "neighbor_state": neighbor.get("state") or "",
            "status": status,
            "detail": detail,
            "evidence": evidence,
            "via_room_relay": via_room,
        })

    for ip, lease in leases.items():
        if ip in seen_ips:
            continue
        neighbor = neighbors.get(ip) or {}
        rows.append({
            "id": f"unknown-{ip}",
            "name": lease.get("hostname") or "未知设备",
            "role": "DHCP lease",
            "network": "",
            "ip": ip,
            "expected": False,
            "presence": "",
            "expected_macs": [],
            "current_mac": lease.get("mac") or neighbor.get("mac") or "",
            "lease_mac": lease.get("mac") or "",
            "neighbor_mac": neighbor.get("mac") or "",
            "hostname": lease.get("hostname") or "",
            "neighbor_state": neighbor.get("state") or "",
            "status": "warn",
            "detail": "DHCP 中存在，设备身份待确认" if neighbor.get("state") == "REACHABLE" else "DHCP 中存在，身份和在线状态待确认",
            "evidence": ["DHCP"] + ([f"neighbor {neighbor.get('state')}"] if neighbor else []),
            "via_room_relay": False,
        })

    unknown_rows = [row for row in rows if str(row.get("id") or "").startswith("unknown-")]
    return {
        "ok": probe_ok,
        "updated_at": time.time(),
        "summary": {
            "total": len(rows),
            "online": sum(1 for row in rows if row["status"] == "ok"),
            "attention": sum(1 for row in rows if row["status"] in {"warn", "offline"}),
            "standby": sum(1 for row in rows if row["status"] in {"sleeping", "tracked"}),
            "unknown_count": len(unknown_rows),
            "unknown_names": [
                str(row.get("name") or "未知设备") for row in unknown_rows
            ],
        },
        "items": sorted(rows, key=lambda row: ip_sort_key(str(row.get("ip") or ""))),
    }


async def probe_foundation_checks(metadata: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    command = (
        "echo __WAN__; "
        f"ifstatus {OPENWRT_WAN_INTERFACE} 2>/dev/null || ubus call network.interface.{OPENWRT_WAN_INTERFACE} status 2>/dev/null || true; "
        "echo __RADIO0__; "
        "wifi status radio0 2>/dev/null; "
        "echo __RADIO1__; "
        "wifi status radio1 2>/dev/null; "
        "echo __WIRELESS__; "
        "uci show wireless 2>/dev/null | grep -E \"\\.ssid=|\\.network=|\\.disabled=|\\.mode=|\\.device=\"; "
        "echo __DNSMASQ__; "
        "(/etc/init.d/dnsmasq enabled >/dev/null 2>&1 && echo enabled || echo disabled); "
        "/etc/init.d/dnsmasq status 2>/dev/null || true; "
        "echo __WIFI_ERRORS__; "
        "logread 2>/dev/null | grep -E 'group key handshake failed|GROUP_KEY_HANDSHAKE_TIMEOUT|retry_setup_failed|Failed to start hostapd' | tail -n 20 || true; "
        "echo __DHCP_DECLINES__; "
        "logread 2>/dev/null | tail -n 100 | grep -i 'DHCPDECLINE' | tail -n 20 || true; "
        "echo __IPV6_POLICY__; "
        "ip -6 rule 2>/dev/null | grep 'fwmark.*lookup 100' || true; "
        "echo __ROOM__; "
        f"ping -c 1 -W 1 {ROOM_AP_IP} >/dev/null 2>&1 && echo up || echo down"
    )
    try:
        text = await run_text_command(router_ssh_args(command), timeout=8)
    except Exception as exc:
        detail = f"主路由 SSH 只读探测失败：{type(exc).__name__}"
        return {
            "ok": False,
            "updated_at": time.time(),
            "checks": [
                check("router-probe", "主路由基础探测", "warn", detail, "先确认 OpenWrt SSH 是否可达。"),
                check("room-ap", "卧室 WRT", "unknown", f"未能通过主路由 ping {ROOM_AP_IP}。", "主路由探测恢复后再看卧室 WRT。", f"http://{ROOM_AP_IP}/"),
            ],
            "room_side_entry": f"http://{ROOM_AP_LOCAL_IP}/",
        }

    wan_text = extract_block(text, "__WAN__", "__RADIO0__")
    radio0_text = extract_block(text, "__RADIO0__", "__RADIO1__")
    radio_text = extract_block(text, "__RADIO1__", "__WIRELESS__")
    wireless_text = extract_block(text, "__WIRELESS__", "__DNSMASQ__")
    dnsmasq_text = extract_block(text, "__DNSMASQ__", "__WIFI_ERRORS__")
    wifi_errors_text = extract_block(text, "__WIFI_ERRORS__", "__DHCP_DECLINES__")
    dhcp_declines_text = extract_block(text, "__DHCP_DECLINES__", "__IPV6_POLICY__")
    ipv6_policy_text = extract_block(text, "__IPV6_POLICY__", "__ROOM__")
    room_text = extract_block(text, "__ROOM__")

    checks.append(parse_wan_check(wan_text))
    checks.append(parse_dnsmasq_check(dnsmasq_text))
    checks.append(parse_radio_check(radio0_text, "radio0", "主路由 2.4G radio", "IoT、Ops 或部分设备异常时，先看 2.4G radio。"))
    checks.append(parse_radio_check(radio_text, "radio1", "主路由 5G radio", "5G 异常时，先重启无线或查看 OpenWrt wireless 日志。"))
    checks.append(parse_wifi_errors(wifi_errors_text))
    checks.append(parse_dhcp_declines(dhcp_declines_text))
    checks.append(check(
        "ipv6-native-route",
        "IPv6 原生直连",
        "bad" if ipv6_policy_text.strip() else "ok",
        "检测到遗留 IPv6 fwmark 规则。" if ipv6_policy_text.strip() else "真实 IPv6 不经过旁路 TProxy；国外域名继续使用 Fake-IP 代理。",
        "运行主路由 mihomo-policy-on 清理遗留 IPv6 策略路由。",
    ))

    for wifi_key, ssid, band, purpose in expected_wifi_items(metadata):
        title = {
            "main": "主 Wi-Fi",
            "relay_5g": "卧室回程",
            "ops": "检修 Wi-Fi",
            "iot": "IoT Wi-Fi",
            "guest": "访客 Wi-Fi",
        }.get(wifi_key, f"Wi-Fi {wifi_key}")
        action = {
            "main": "主 SSID 没广播会导致日常设备断网。",
            "relay_5g": "回程 SSID 没广播会导致卧室 WRT 掉线。",
            "ops": "检修 Wi-Fi 没广播会影响故障时用设备进 Pi。",
            "iot": "IoT Wi-Fi 没广播会影响智能家居和摄像头。",
            "guest": "访客 Wi-Fi 没广播只影响访客网络。",
        }.get(wifi_key, purpose or "检查 OpenWrt wireless。")
        check_id = f"wifi-{wifi_key}"
        if not ssid:
            checks.append(check(check_id, title, "unknown", "实例未声明 SSID。", "检查 instance wifi 定义。"))
        elif uci_has_enabled_ssid(wireless_text, ssid):
            checks.append(check(check_id, title, "ok", f"{ssid} 已启用 · {band or 'band unknown'}"))
        else:
            checks.append(check(check_id, title, "bad", f"{ssid} 未在 OpenWrt wireless 中启用或未找到。", action))

    room_up = room_text.splitlines()[-1].strip() == "up" if room_text.splitlines() else False
    checks.append(check("room-ap", "卧室 WRT", "ok" if room_up else "bad", f"{ROOM_AP_IP} {'可达' if room_up else '不可达'}。", "卧室 WRT 不可达时，先看回程 SSID 和设备供电。", f"http://{ROOM_AP_IP}/"))

    return {
        "ok": not any(item.get("status") in {"bad", "down", "warn"} for item in checks),
        "updated_at": time.time(),
        "checks": checks,
        "room_side_entry": f"http://{ROOM_AP_LOCAL_IP}/",
    }


async def timed_http_probe(session: aiohttp.ClientSession, probe_id: str, label: str, url: str, warn_ms: int, bad_ms: int, next_action: str, proxy: str | None = None) -> dict[str, Any]:
    started = time.time()
    try:
        async with session.get(url, allow_redirects=True, proxy=proxy) as resp:
            await resp.read()
            elapsed = round((time.time() - started) * 1000)
            if resp.status >= 500 or elapsed >= bad_ms:
                status = "bad"
            elif resp.status >= 400 or elapsed >= warn_ms:
                status = "warn"
            else:
                status = "ok"
            return check(probe_id, label, status, f"HTTP {resp.status} · {elapsed} ms", next_action)
    except Exception as exc:
        return check(probe_id, label, "bad", f"{type(exc).__name__}", next_action)


async def mihomo_snapshot() -> dict[str, Any]:
    secret = load_mihomo_secret()
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    timeout = aiohttp.ClientTimeout(total=3)
    result: dict[str, Any] = {"ok": False, "groups": [], "connections": 0, "top_chains": [], "apple_home_hub": []}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(f"{MIHOMO_URL}/proxies") as resp:
            resp.raise_for_status()
            proxies = await resp.json()
        proxy_map = proxies.get("proxies") or {}
        for name, item in proxy_map.items():
            if isinstance(item, dict) and isinstance(item.get("all"), list):
                result["groups"].append({"name": name, "type": item.get("type"), "now": item.get("now")})
        try:
            async with session.get(f"{MIHOMO_URL}/connections") as resp:
                connections = await resp.json()
            rows = connections.get("connections") or []
            result["connections"] = len(rows)
            chains: dict[str, int] = {}
            for row in rows:
                chain = ">".join(row.get("chains") or []) or "unknown"
                chains[chain] = chains.get(chain, 0) + 1
                metadata = row.get("metadata") or {}
                host = str(metadata.get("host") or "").lower()
                if APPLE_HOME_HUB_IP and metadata.get("sourceIP") == APPLE_HOME_HUB_IP and (
                    host.endswith("push.apple.com") or host.endswith("icloud.com")
                ):
                    result["apple_home_hub"].append({
                        "host": host,
                        "port": str(metadata.get("destinationPort") or ""),
                        "network": metadata.get("network") or "",
                        "chain": chain,
                    })
            result["top_chains"] = [
                {"chain": chain, "count": count}
                for chain, count in sorted(chains.items(), key=lambda item: item[1], reverse=True)[:6]
            ]
        except Exception:
            pass
    result["ok"] = True
    return result


async def probe_network_diagnostics(metadata: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    facts: dict[str, Any] = {}
    names = device_names_by_mac(metadata)
    relay_ssid = expected_wifi(metadata, "relay_5g")
    relay_station_command = (
        "for iface in $(iw dev 2>/dev/null | awk '$1 == \"Interface\" {print $2}'); do "
        f"iw dev \"$iface\" info 2>/dev/null | grep -Fq -- {shlex.quote('ssid ' + relay_ssid)} || continue; "
        "iw dev \"$iface\" station dump 2>/dev/null; done"
    ) if relay_ssid else "true"
    command = (
        "echo __PING_CN__; ping -c 4 -W 2 223.5.5.5 2>/dev/null || true; "
        "echo __PING_CF__; ping -c 4 -W 2 1.1.1.1 2>/dev/null || true; "
        "echo __MAIN_5G__; iw dev wlan1 station dump 2>/dev/null || true; "
        f"echo __RELAY__; {relay_station_command}"
    )
    mihomo_entry = service_local_url(metadata, "mihomo")
    try:
        text = await run_text_command(router_ssh_args(command), timeout=12)
        cn = parse_ping_summary(extract_block(text, "__PING_CN__", "__PING_CF__"))
        cf = parse_ping_summary(extract_block(text, "__PING_CF__", "__MAIN_5G__"))
        checks.append(check(
            "wan-domestic",
            "国内直连",
            ping_status(cn, 50, 150),
            f"223.5.5.5 avg={cn.get('avg') if cn.get('avg') is not None else '?'} ms loss={cn.get('loss') if cn.get('loss') is not None else '?'}%",
            "国内直连异常时先查宽带/WAN，不要先改代理。",
        ))
        cf_status = ping_status(cf, 180, 350)
        checks.append(check(
            "wan-foreign-ip",
            "国外基础 IP",
            "ok" if cf_status == "warn" else cf_status,
            f"1.1.1.1 avg={cf.get('avg') if cf.get('avg') is not None else '?'} ms loss={cf.get('loss') if cf.get('loss') is not None else '?'}%",
            "这个只作为参考；家庭网络是否异常主要看国内直连、Google/GitHub 代理路径和 DNS/Proxy。",
        ))
        main_weak = weak_wifi_items(parse_station_dump(extract_block(text, "__MAIN_5G__", "__RELAY__")), names)
        relay_stations = parse_station_dump(extract_block(text, "__RELAY__"))
        relay_weak = weak_wifi_items(relay_stations, names, threshold=-72)
        facts["main_weak_clients"] = main_weak
        facts["relay_weak_clients"] = relay_weak
        if main_weak:
            detail = ", ".join(f"{item['label']} {item['signal']}dBm/{item.get('tx_mbps') or '?'}Mbps" for item in main_weak[:4])
            checks.append(check("wifi-weak-clients", "弱 Wi-Fi 客户端", "warn", detail, "设备在卧室却挂主路由弱信号时，先开关 Wi-Fi 或手动重连。"))
        else:
            checks.append(check("wifi-weak-clients", "弱 Wi-Fi 客户端", "ok", "主路由 5G 未发现明显弱客户端。"))
        if relay_weak:
            detail = ", ".join(f"{item['label']} {item['signal']}dBm" for item in relay_weak[:3])
            checks.append(check("wifi-room-backhaul", "卧室回程质量", "warn", detail, "卧室整体慢时，优先考虑 WRT Room 与主路由之间的回程信号。"))
        elif relay_stations:
            signal = relay_stations[0].get("signal")
            checks.append(check("wifi-room-backhaul", "卧室回程质量", "ok", f"WRT Room 当前 {signal}dBm，回程连接正常。"))
        else:
            checks.append(check("wifi-room-backhaul", "卧室回程质量", "warn", "未读取到 WRT Room 回程客户端。", "确认实例声明的无线回程已关联。"))
    except Exception as exc:
        checks.append(check("router-speed-probe", "路由侧测速证据", "warn", f"{type(exc).__name__}: {exc}", "主路由 SSH 探测失败时先确认 OpenWrt 可达。"))

    timeout = aiohttp.ClientTimeout(total=15)
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "HomeNetConsole/1.0"}, connector=connector) as session:
        checks.extend(await asyncio.gather(
            timed_http_probe(session, "http-domestic", "国内网站", "https://www.baidu.com", 800, 2000, "国内网站慢时先看 WAN/DNS。"),
            timed_http_probe(session, "http-google", "Google 代理路径", "https://www.google.com", 2500, 6000, "Google 慢而国内正常时，先看 Mihomo 当前节点。", proxy=MIHOMO_HTTP_PROXY),
            timed_http_probe(session, "http-github", "GitHub 代理路径", "https://github.com", 3500, 8000, "GitHub 慢通常是代理节点或规则链路问题。", proxy=MIHOMO_HTTP_PROXY),
            timed_http_probe(session, "http-openai-route", "OpenAI 访问", "https://chatgpt.com", 3500, 9000, "检查该域名实际命中的规则与出口。", proxy=MIHOMO_HTTP_PROXY),
            timed_http_probe(session, "http-japan-ai-route", "出口检测站访问", "https://cleanip.io/who-am-i", 6000, 14000, "检测站失败不代表全部 AI 网站故障；检查该域名实际命中的规则与出口。", proxy=MIHOMO_HTTP_PROXY),
            return_exceptions=False,
        ))

    if MAC_STUDIO_SSH_HOST:
        try:
            studio_target = f"{MAC_STUDIO_SSH_USER}@{MAC_STUDIO_SSH_HOST}" if MAC_STUDIO_SSH_USER else MAC_STUDIO_SSH_HOST
            client_text = await run_text_command([
                "ssh", "-F", "none", "-i", "/root/.ssh/id_ed25519", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "-o", "StrictHostKeyChecking=accept-new", studio_target,
                "curl --noproxy '*' -sS -o /dev/null -w 'domestic:%{http_code}:%{time_total}\\n' --max-time 8 https://www.baidu.com; "
                "curl --noproxy '*' -sS -o /dev/null -w 'proxy:%{http_code}:%{time_total}\\n' --max-time 10 https://www.google.com/generate_204; "
                "curl --noproxy '*' -sS -o /dev/null -w 'apple:%{http_code}:%{time_total}\\n' --max-time 8 http://captive.apple.com/hotspot-detect.html",
            ], timeout=15)
            values = {line.split(":", 1)[0]: line.split(":", 1)[1] for line in client_text.splitlines() if ":" in line}
            domestic = values.get("domestic", "")
            proxy = values.get("proxy", "")
            apple = values.get("apple", "")
            status = "ok" if all(value.startswith(("200:", "204:")) for value in (domestic, proxy, apple)) else "bad"
            checks.append(check("studio-transparent-path", "Studio 真实客户端路径", status, f"domestic={domestic or '?'}; proxy={proxy or '?'}; apple={apple or '?'}", "普通客户端失败时检查 DHCP、DNS、透明代理和 Apple 联网检测，不以 Pi 显式代理探测代替。"))
        except Exception as exc:
            checks.append(check("studio-transparent-path", "Studio 真实客户端路径", "unknown", f"{type(exc).__name__}: Studio 可能休眠或 SSH 不可用。", "这不是网络失败证据；唤醒 Studio 后重测。"))

    try:
        mihomo = await mihomo_snapshot()
        facts["mihomo"] = mihomo
        group_text = ", ".join(f"{item['name']}={item.get('now')}" for item in mihomo.get("groups", [])[:5])
        conn_count = int(mihomo.get("connections") or 0)
        status = "warn" if conn_count >= 300 else "ok"
        checks.append(check("mihomo-current", "Mihomo 当前出口", status, f"{group_text}; connections={conn_count}", "外网慢时查看对应规则的代理组及当前节点。", mihomo_entry))
        if APPLE_HOME_HUB_IP:
            apns = [
                row for row in mihomo.get("apple_home_hub", [])
                if str(row.get("host") or "").endswith("push.apple.com")
                and str(row.get("port") or "") in {"443", "5223"}
            ]
            proxied = [row for row in apns if str(row.get("chain") or "").upper() != "DIRECT"]
            if proxied:
                routes = ", ".join(f"{row['host']}:{row['port']} via {row['chain']}" for row in proxied[:3])
                checks.append(check("apple-home-hub-apns", "Apple 家庭中枢远程链路", "bad", routes, "APNs 被代理会导致手机流量下家庭 App 无法控制；检查 push.apple.com 的 DIRECT 规则及优先级。"))
            elif apns:
                checks.append(check("apple-home-hub-apns", "Apple 家庭中枢远程链路", "ok", f"{apns[0]['host']}:{apns[0]['port']} via DIRECT"))
            else:
                checks.append(check("apple-home-hub-apns", "Apple 家庭中枢远程链路", "unknown", "当前采样未发现 Apple TV 的 APNs 长连接，不能据此判定故障。", "仅当家庭 App 同时显示中枢离线时，再检查 Apple TV 和 push.apple.com 的 DIRECT 规则。"))
    except Exception as exc:
        checks.append(check("mihomo-current", "Mihomo 当前出口", "warn", f"{type(exc).__name__}", "无法读取控制器时进入 Mihomo Dashboard。", mihomo_entry))

    by_id = {item.get("id"): item for item in checks}
    domestic_ok = str((by_id.get("wan-domestic") or {}).get("status")) == "ok" and str((by_id.get("http-domestic") or {}).get("status")) == "ok"
    foreign_failures = [by_id[key] for key in ["http-google", "http-github", "http-openai-route", "http-japan-ai-route"] if str((by_id.get(key) or {}).get("status")) in {"bad", "down"}]
    room_warn = str((by_id.get("wifi-room-backhaul") or {}).get("status")) == "warn"
    weak_clients = str((by_id.get("wifi-weak-clients") or {}).get("status")) == "warn"
    mihomo_detail = str((by_id.get("mihomo-current") or {}).get("detail") or "")
    if domestic_ok and foreign_failures:
        verdict_title = "部分国外访问异常"
        failed_names = "、".join(str(item.get("label") or item.get("title") or item["id"]) for item in foreign_failures)
        detail = f"国内直连正常；异常探测：{failed_names}。具体错误见对应检测项，不能据此认定全部国外网站不可用。"
        if room_warn:
            detail += " 卧室回程偏弱，会叠加影响卧室设备。"
        next_action = "打开 Mihomo，核对异常域名实际命中的规则、代理组及出口。"
        summary = next_action
        verdict_status = "bad"
    elif room_warn or weak_clients:
        verdict_title = "卧室无线可能慢"
        detail = "外网没有明显全局超时，但无线链路有弱信号证据。"
        next_action = "如果是在卧室慢，先确认设备连的是 WRT Room 覆盖的 Wi-Fi；必要时重连 Wi-Fi，不要先改代理。"
        summary = next_action
        verdict_status = "warn"
    elif not domestic_ok:
        verdict_title = "宽带/WAN/DNS 可能异常"
        detail = "国内直连或国内网站也异常，问题优先在宽带、WAN、DNS 或主路由。"
        next_action = "先看 OpenWrt WAN、PPPoE、dnsmasq 和 AdGuard，不要先切代理节点。"
        summary = next_action
        verdict_status = "bad"
    else:
        verdict_title = "网络正常"
        detail = "国内、国外、Wi-Fi、代理核心证据正常。"
        next_action = "当前不用处理；如果某个单独网站慢，用分流页给它临时指定出口。"
        summary = detail
        verdict_status = "ok"
    if mihomo_detail and verdict_status != "ok":
        detail += f" 当前出口：{mihomo_detail}"
    checks.insert(0, check("network-verdict", verdict_title, verdict_status, detail, next_action, mihomo_entry if foreign_bad else ""))
    return {
        "ok": not any(item.get("status") in {"bad", "down", "warn"} for item in checks),
        "updated_at": time.time(),
        "summary": summary,
        "checks": checks,
        "facts": facts,
    }


def build_console(metadata: dict[str, Any], services: list[dict[str, Any]], ports: list[dict[str, Any]], foundation_checks: dict[str, Any] | None = None, network_diagnostics: dict[str, Any] | None = None) -> dict[str, Any]:
    gateway = domain_status([service_status(services, "openwrt-luci"), service_status(services, "openwrt-ssh")])
    foundation_checks = foundation_checks or {"checks": []}
    foundation_items = list(foundation_checks.get("checks") or [])
    foundation_by_id = {item.get("id"): item for item in foundation_items}
    wifi_keys = ["radio0", "radio1", "wifi-errors", "dhcp-address-conflicts", "wifi-main", "wifi-relay_5g", "wifi-iot", "wifi-guest", "wifi-ops"]
    wifi_status = domain_status([str((foundation_by_id.get(key) or {}).get("status") or "unknown") for key in wifi_keys])
    wifi_problem = first_problem([foundation_by_id.get(key) for key in wifi_keys if foundation_by_id.get(key)] or [])
    room_probe = str((foundation_by_id.get("room-ap") or {}).get("status") or "unknown")
    room = domain_status([service_status(services, "wrt-room-luci"), service_status(services, "wrt-room-ssh"), room_probe])
    network_diagnostics = network_diagnostics or {"checks": []}
    network_items = list(network_diagnostics.get("checks") or [])
    network_by_id = {item.get("id"): item for item in network_items}
    proxy_status = domain_status([str((network_by_id.get(key) or {}).get("status") or "unknown") for key in ["http-google", "http-github", "http-openai-route", "http-japan-ai-route", "mihomo-current"]])
    dns_proxy = domain_status([service_status(services, "adguard"), service_status(services, "mihomo"), proxy_status])
    runtime = domain_status([service_status(services, key) for key in ["homenet-ops", "adguard", "mihomo", "home-assistant", "uptime-kuma", "cloudflared", "wireguard"]])
    remote = domain_status([service_status(services, key) for key in ["cloudflared", "wireguard", "caddy", "ddns-go"]])
    rescue = domain_status([service_status(services, "homenet-ops"), service_status(services, "pi-ssh"), str((foundation_by_id.get("wifi-ops") or {}).get("status") or "unknown")])
    wan_probe = str((foundation_by_id.get("wan-link") or {}).get("status") or "unknown")
    gateway = domain_status([gateway, wan_probe, str((foundation_by_id.get("router-dhcp") or {}).get("status") or "unknown")])
    room_detail = str((foundation_by_id.get("room-ap") or {}).get("detail") or "卧室覆盖由 WRT Room 承担。")

    layers = [
        layer("rescue-path", "检修入口", "ok" if rescue == "ok" else "warn", "HomeNet Ops 是唯一入口；Ops Wi-Fi 和 Studio/MBP 是主网中断时的接入方式。", "打开 HomeNet Ops 的排障页。"),
        layer("gateway-wan", "主路由 / WAN", gateway, "OpenWrt LuCI/SSH 是基础入口。", "如果这里异常，先查 OpenWrt WAN、DHCP、接口和防火墙。"),
        layer("main-wifi-5g", "Wi-Fi / Radio", wifi_status, str((wifi_problem or {}).get("detail") or "2.4G、5G 和声明的 SSID 已检查。"), "Wi-Fi 异常时先看 OpenWrt wireless/radio，不改 DNS/Proxy。"),
        layer("room-ap", "卧室 WRT", room, room_detail, "卧室慢时先查 WRT Room 回程和管理入口，不做全网重构。", f"http://{ROOM_AP_IP}/"),
        layer("dns-proxy", "DNS / Proxy", dns_proxy, "AdGuard 负责 DNS，Mihomo 负责代理和分流。", "国内慢看 DIRECT/DNS，国外慢看 Mihomo 节点组和规则。"),
        layer("server-runtime", "Pi 服务", runtime, "Pi 承载 DNS、Proxy、HA、Kuma、WireGuard、Console 等服务。", "多个服务一起异常时先查 Docker/systemd/端口。"),
        layer("remote-access", "外部回家", remote, "外部入口由 Cloudflare、WireGuard、Caddy、DDNS 共同承担。", "本地入口正常后，再查 Cloudflare/WireGuard/Caddy。"),
    ]

    active = next((item for item in layers if item["status"] in {"bad", "down", "warn"}), None)
    overall = "bad" if any(item["status"] in {"bad", "down"} for item in layers) else ("warn" if active else "ok")
    declared_tcp = {
        int(str(port.get("port") or "0").split("-", 1)[0])
        for port in ports
        if "tcp" in str(port.get("proto", "")) and str(port.get("port") or "0").split("-", 1)[0].isdigit()
    }
    unmanaged = sorted(tcp_ports_from_proc(include_loopback=False) - declared_tcp)
    entries = []
    for key in ["homenet-ops", "openwrt-luci", "wrt-room-luci", "mihomo", "adguard", "home-assistant", "uptime-kuma", "wireguard"]:
        service = next((item for item in services if item.get("key") == key), None)
        if service:
            entries.append({
                "id": key,
                "label": service.get("name"),
                "name": service.get("name"),
                "status": service.get("status"),
                "local_href": service.get("local_href"),
                "href": service.get("href"),
                "role": service.get("role"),
            })

    return {
        "ok": overall == "ok",
        "severity": overall,
        "headline": "关键链路正常" if overall == "ok" else f"先看：{active['title'] if active else '当前状态'}",
        "active_problem": active,
        "layers": layers,
        "entries": entries,
        "foundation_checks": foundation_items,
        "network_diagnostics": network_items,
        "network_diagnostics_summary": network_diagnostics.get("summary") or "",
        "room_side_entry": foundation_checks.get("room_side_entry") or f"http://{ROOM_AP_LOCAL_IP}/",
        "unmanaged_ports": unmanaged[:16],
        "unmanaged_port_count": len(unmanaged),
        "current_error_count": len(STATE.get("errors") or []),
        "updated_at": time.time(),
        "model": "public HomeNet core + private instance",
        "source_of_truth": "instance metadata + live service probes",
    }


def network_diagnostics_stale() -> bool:
    diagnostics = STATE.get("network_diagnostics") or {}
    updated_at = float(diagnostics.get("updated_at") or 0)
    return not diagnostics.get("checks") or time.time() - updated_at >= NETWORK_DIAGNOSTICS_INTERVAL


async def refresh_state(probe_network: bool = True) -> None:
    STATE["errors"] = []
    try:
        metadata = await load_metadata()
        services, ports = await probe_services(metadata)
        foundation_checks = await probe_foundation_checks(metadata)
        network_diagnostics = (
            await probe_network_diagnostics(metadata)
            if probe_network and network_diagnostics_stale()
            else STATE.get("network_diagnostics") or {"ok": False, "checks": [], "summary": "等待网络诊断。"}
        )
        devices = await probe_devices(metadata)
        STATE.update({
            "ok": True,
            "metadata": {"schema": metadata.get("schema"), "profile": metadata.get("profile")},
            "instance": instance_from_metadata(metadata),
            "home_services": services,
            "ports": [{k: v for k, v in port.items() if k != "service_key"} for port in ports],
            "devices": devices,
            "foundation_checks": foundation_checks,
            "network_diagnostics": network_diagnostics,
            "console": build_console(metadata, services, ports, foundation_checks, network_diagnostics),
            "updated_at": time.time(),
        })
    except Exception as exc:
        add_error(f"refresh failed: {type(exc).__name__}: {exc}")
        STATE["ok"] = False
        STATE["updated_at"] = time.time()


def normalize_target(raw: str) -> dict[str, str]:
    value = (raw or "").strip()
    if not value:
        raise ValueError("empty target")
    parsed = urlparse(value if "://" in value else f"//{value}")
    host = (parsed.hostname or value.split("/", 1)[0]).lower().strip().rstrip(".")
    if IPV4_RE.fullmatch(host):
        return {"kind": "ip", "value": host, "rule": f"IP-CIDR,{host}/32,no-resolve"}
    if ":" in host:
        return {"kind": "ip6", "value": host, "rule": f"IP-CIDR6,{host}/128,no-resolve"}
    host = host.replace("www.", "", 1)
    if host.startswith("*."):
        host = host[2:]
    if not DOMAIN_RE.fullmatch(host) or "." not in host:
        raise ValueError("target must be a domain name or IP address")
    return {"kind": "domain", "value": host, "rule": f"DOMAIN-SUFFIX,{host}"}


def read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def routing_store() -> dict[str, Any]:
    data = read_json(ROUTING_RULES_STORE, {})
    return {
        "entries": [item for item in data.get("entries", []) if isinstance(item, dict)],
        "permanent_candidates": [item for item in data.get("permanent_candidates", []) if isinstance(item, dict)],
    }


def save_routing_store(data: dict[str, Any]) -> None:
    write_json(ROUTING_RULES_STORE, {
        "schema": "homenet.routing-rules.v1",
        "updated_at": time.time(),
        "entries": sorted(data.get("entries") or [], key=lambda item: (item.get("policy", ""), item.get("value", ""))),
        "permanent_candidates": sorted(data.get("permanent_candidates") or [], key=lambda item: (item.get("policy", ""), item.get("value", ""))),
    })


def audit_routing(action: str, status: str, item: dict[str, Any] | None = None, detail: str = "") -> None:
    ROUTING_AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "action": action,
        "status": status,
        "policy": (item or {}).get("policy"),
        "kind": (item or {}).get("kind"),
        "value": (item or {}).get("value"),
        "detail": detail[:240],
    }
    with ROUTING_AUDIT_LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(record, ensure_ascii=False) + "\n")


def active_entries(data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    now = time.time()
    data = data or routing_store()
    active = [item for item in data.get("entries", []) if not item.get("expires_at") or float(item["expires_at"]) > now]
    if len(active) != len(data.get("entries", [])):
        save_routing_store({**data, "entries": active})
    return active


def candidate_entries(data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    return (data or routing_store()).get("permanent_candidates", [])


def rules_yaml(rules: list[str]) -> str:
    return "payload:\n" + "".join(f"  - {json.dumps(rule, ensure_ascii=False)}\n" for rule in rules)


def write_runtime_rules(entries: list[dict[str, Any]]) -> None:
    ROUTING_RULE_DIR.mkdir(parents=True, exist_ok=True)
    grouped = {meta["provider"]: [] for meta in ROUTING_POLICIES.values()}
    for item in entries:
        meta = ROUTING_POLICIES.get(str(item.get("policy")))
        if meta and item.get("rule"):
            grouped[meta["provider"]].append(str(item["rule"]))
    for provider, rules in grouped.items():
        (ROUTING_RULE_DIR / f"{provider}.yaml").write_text(rules_yaml(rules), encoding="utf-8")


def load_mihomo_secret() -> str:
    try:
        for line in Path(MIHOMO_CONFIG).read_text(encoding="utf-8").splitlines():
            match = MIHOMO_SECRET_RE.match(line)
            if match:
                value = match.group(1).strip()
                return value[1:-1] if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0] else value
    except OSError:
        pass
    return os.getenv("MIHOMO_SECRET", "")


def ensure_overlay() -> None:
    if not MIHOMO_CONFIG_WRITE.exists():
        return
    config = yaml.safe_load(MIHOMO_CONFIG_WRITE.read_text(encoding="utf-8")) or {}
    providers = config.setdefault("rule-providers", {})
    rules = config.setdefault("rules", [])
    overlay = []
    for policy in ["DIRECT", "OPENAI", "JAPAN-AI", "IPV6-NODES", "PROXY"]:
        provider = ROUTING_POLICIES[policy]["provider"]
        providers[provider] = {"type": "file", "behavior": "classical", "format": "yaml", "path": f"./rules/{provider}.yaml"}
        overlay.append(f"RULE-SET,{provider},{policy}")
    config["rules"] = overlay + [rule for rule in rules if rule not in overlay]
    MIHOMO_CONFIG_WRITE.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")


async def reload_mihomo() -> tuple[bool, str]:
    secret = load_mihomo_secret()
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    timeout = aiohttp.ClientTimeout(total=5)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.put(f"{MIHOMO_URL}/configs", json={"path": MIHOMO_RUNTIME_CONFIG}) as resp:
            detail = await resp.text()
            return resp.status < 300, detail[:240]


async def apply_routing() -> tuple[bool, str]:
    write_runtime_rules(active_entries())
    try:
        ensure_overlay()
        return await reload_mihomo()
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


async def apply_routing_change(before: dict[str, Any], after: dict[str, Any], action: str, item: dict[str, Any]) -> tuple[bool, str]:
    save_routing_store(after)
    ok, detail = await apply_routing()
    if ok:
        audit_routing(action, "applied", item, detail)
        return True, detail
    save_routing_store(before)
    rollback_ok, rollback_detail = await apply_routing()
    audit_routing(action, "rolled-back" if rollback_ok else "rollback-failed", item, f"apply={detail}; rollback={rollback_detail}")
    return False, f"apply failed and {'rollback succeeded' if rollback_ok else 'rollback failed'}: {detail}"


async def api_state(request: web.Request) -> web.Response:
    return web.json_response(STATE)


async def api_health(request: web.Request) -> web.Response:
    console = STATE.get("console") or {}
    checks = [
        {
            "status": layer.get("status"),
            "title": layer.get("title"),
            "detail": layer.get("detail"),
        }
        for layer in console.get("layers", [])
    ]
    checks.extend(
        {
            "status": item.get("status"),
            "title": item.get("title"),
            "detail": item.get("detail"),
        }
        for item in (console.get("network_diagnostics") or [])
    )
    return web.json_response({
        "ok": bool(console.get("ok")),
        "updated_at": console.get("updated_at") or STATE.get("updated_at"),
        "checks": checks,
        "errors": STATE.get("errors") or [],
    })


async def healthz(request: web.Request) -> web.Response:
    """Process liveness only; /api/health remains the dependency health view."""
    return web.json_response({"ok": True})


async def api_routing_rules(request: web.Request) -> web.Response:
    data = routing_store()
    return web.json_response({
        "ok": True,
        "write_enabled": ROUTING_WRITE_ENABLED,
        "policies": [{"id": key, "label": meta["label"]} for key, meta in ROUTING_POLICIES.items()],
        "durations": list(ROUTING_DURATIONS.keys()),
        "entries": active_entries(data),
        "permanent_candidates": candidate_entries(data),
        "updated_at": time.time(),
    })


async def api_routing_add(request: web.Request) -> web.Response:
    if not ROUTING_WRITE_ENABLED:
        return web.json_response({"ok": False, "error": "HomeNet Ops is read-only; use the reviewed CLI/Git workflow."}, status=403)
    try:
        payload = await request.json()
        target = normalize_target(str(payload.get("target") or ""))
        policy = str(payload.get("policy") or "PROXY").upper()
        if policy not in ROUTING_POLICIES:
            raise ValueError(f"unsupported policy {policy}")
        permanent = bool(payload.get("permanent"))
        duration = str(payload.get("duration") or "1h")
        if not permanent and duration not in ROUTING_DURATIONS:
            raise ValueError(f"unsupported duration {duration}")
    except (json.JSONDecodeError, ValueError) as exc:
        return web.json_response({"ok": False, "error": str(exc)}, status=400)

    now = time.time()
    item = {
        "id": f"temporary:{policy}:{target['value']}",
        "scope": "temporary",
        "policy": policy,
        "kind": target["kind"],
        "value": target["value"],
        "rule": target["rule"],
        "duration": duration,
        "created_at": now,
        "expires_at": None if permanent else (None if ROUTING_DURATIONS[duration] is None else now + int(ROUTING_DURATIONS[duration] or 0)),
    }
    data = routing_store()
    if permanent:
        candidate = {**item, "id": f"permanent-pending:{policy}:{target['value']}", "status": "pending"}
        candidates = [row for row in candidate_entries(data) if row.get("id") != candidate["id"]]
        save_routing_store({**data, "permanent_candidates": [*candidates, candidate]})
        audit_routing("candidate-add", "saved", candidate)
        return web.json_response({"ok": True, "entries": active_entries(), "permanent_candidates": candidate_entries(), "detail": "permanent candidate created"})

    entries = [row for row in active_entries(data) if row.get("id") != item["id"]]
    ok, detail = await apply_routing_change(data, {**data, "entries": [*entries, item]}, "rule-add", item)
    return web.json_response({"ok": ok, "detail": detail, "entries": active_entries(), "permanent_candidates": candidate_entries()}, status=200 if ok else 502)


async def api_routing_delete(request: web.Request) -> web.Response:
    if not ROUTING_WRITE_ENABLED:
        return web.json_response({"ok": False, "error": "HomeNet Ops is read-only; use the reviewed CLI/Git workflow."}, status=403)
    rule_id = request.match_info["rule_id"]
    data = routing_store()
    source = next((row for row in active_entries(data) if row.get("id") == rule_id), {"value": rule_id})
    after = {**data, "entries": [row for row in active_entries(data) if row.get("id") != rule_id]}
    ok, detail = await apply_routing_change(data, after, "rule-delete", source)
    return web.json_response({"ok": ok, "detail": detail, "entries": active_entries(), "permanent_candidates": candidate_entries()}, status=200 if ok else 502)


async def api_routing_promote(request: web.Request) -> web.Response:
    if not ROUTING_WRITE_ENABLED:
        return web.json_response({"ok": False, "error": "HomeNet Ops is read-only; use the reviewed CLI/Git workflow."}, status=403)
    rule_id = request.match_info["rule_id"]
    data = routing_store()
    source = next((row for row in active_entries(data) if row.get("id") == rule_id), None)
    if not source:
        return web.json_response({"ok": False, "error": "rule not found"}, status=404)
    candidate = {**source, "id": f"permanent-pending:{source.get('policy')}:{source.get('value')}", "status": "pending"}
    candidates = [row for row in candidate_entries(data) if row.get("id") != candidate["id"]]
    save_routing_store({**data, "permanent_candidates": [*candidates, candidate]})
    audit_routing("candidate-promote", "saved", candidate)
    return web.json_response({"ok": True, "entries": active_entries(), "permanent_candidates": candidate_entries()})


async def api_permanent_delete(request: web.Request) -> web.Response:
    if not ROUTING_WRITE_ENABLED:
        return web.json_response({"ok": False, "error": "HomeNet Ops is read-only; use the reviewed CLI/Git workflow."}, status=403)
    candidate_id = request.match_info["candidate_id"]
    data = routing_store()
    source = next((row for row in candidate_entries(data) if row.get("id") == candidate_id), {"value": candidate_id})
    save_routing_store({**data, "permanent_candidates": [row for row in candidate_entries(data) if row.get("id") != candidate_id]})
    audit_routing("candidate-delete", "saved", source)
    return web.json_response({"ok": True, "entries": active_entries(), "permanent_candidates": candidate_entries()})


async def events(request: web.Request) -> web.StreamResponse:
    response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "Connection": "keep-alive"})
    await response.prepare(request)
    try:
        while True:
            await response.write(f"data: {json.dumps(STATE, ensure_ascii=False)}\n\n".encode())
            await asyncio.sleep(REFRESH)
    except (asyncio.CancelledError, ConnectionError, ConnectionResetError, OSError):
        pass
    return response


async def index(request: web.Request) -> web.Response:
    html = (Path(__file__).with_name("static") / "index.html").read_text(encoding="utf-8")
    return web.Response(text=html, content_type="text/html")


async def sampler(app: web.Application) -> None:
    while True:
        await refresh_state()
        await asyncio.sleep(REFRESH)


async def on_startup(app: web.Application) -> None:
    await refresh_state(probe_network=False)
    app["sampler"] = asyncio.create_task(sampler(app))


async def on_cleanup(app: web.Application) -> None:
    app["sampler"].cancel()
    await asyncio.gather(app["sampler"], return_exceptions=True)


app = web.Application()
app.on_startup.append(on_startup)
app.on_cleanup.append(on_cleanup)
app.router.add_get("/api/state", api_state)
app.router.add_get("/api/health", api_health)
app.router.add_get("/healthz", healthz)
app.router.add_get("/events", events)
app.router.add_get("/api/routing-rules", api_routing_rules)
app.router.add_post("/api/routing-rules", api_routing_add)
app.router.add_delete("/api/routing-rules/{rule_id:.+}", api_routing_delete)
app.router.add_post("/api/routing-rules/{rule_id:.+}/promote", api_routing_promote)
app.router.add_delete("/api/routing-permanent/{candidate_id:.+}", api_permanent_delete)
app.router.add_static("/assets/", Path(__file__).with_name("static") / "assets")
app.router.add_get("/{tail:.*}", index)

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=PORT)
