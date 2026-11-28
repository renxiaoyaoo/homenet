#!/bin/sh
set -eu

# Deliberately small, local-only escape hatch for a broken Pi/DNS/proxy path.
# It never touches WAN, Wi-Fi, LAN addressing, DHCP leases, or firmware.

STATE_DIR="${STATE_DIR:-/root/homenet-rescue}"
BACKUP_DIR="$STATE_DIR/before-direct"
MARKER="$STATE_DIR/direct.active"
WATCHDOG="${WATCHDOG:-mihomo-watchdog}"
DIRECT_DNS="${DIRECT_DNS:-119.29.29.29 223.5.5.5}"

find_firewall_rule() {
  uci show firewall 2>/dev/null |
    sed -n "s/^\(firewall\.[^=]*\)\.name='$1'$/\1/p" |
    head -n 1
}

policy_off() {
  if [ -x /root/mihomo-policy-off.sh ]; then
    /root/mihomo-policy-off.sh
    return
  fi

  iptables -t mangle -D PREROUTING -i br-lan -j MIHOMO_POLICY 2>/dev/null || true
  iptables -t mangle -F MIHOMO_POLICY 2>/dev/null || true
  iptables -t mangle -X MIHOMO_POLICY 2>/dev/null || true
  while ip rule del fwmark 0x1 table 100 2>/dev/null; do :; done
  ip route flush table 100 2>/dev/null || true
}

save_current() {
  mkdir -p "$BACKUP_DIR"
  cp /etc/config/dhcp "$BACKUP_DIR/dhcp"
  cp /etc/config/firewall "$BACKUP_DIR/firewall"
  if /etc/init.d/$WATCHDOG enabled >/dev/null 2>&1; then
    : > "$BACKUP_DIR/watchdog-was-enabled"
  else
    rm -f "$BACKUP_DIR/watchdog-was-enabled"
  fi
  date -Iseconds > "$BACKUP_DIR/created-at"
}

remove_strict_egress() {
  changed=0
  for name in \
    HomeNet-Allow-Pi-IPv6-Out \
    HomeNet-Block-LAN-IPv6-Out \
    HomeNet-Block-External-DNS \
    HomeNet-Block-External-DoT; do
    section="$(find_firewall_rule "$name")"
    if [ -n "$section" ]; then
      uci delete "$section"
      changed=1
    fi
  done
  if [ "$changed" = 1 ]; then
    uci commit firewall
    /etc/init.d/firewall restart
  fi
}

set_direct_dns() {
  uci -q delete dhcp.@dnsmasq[0].server
  for server in $DIRECT_DNS; do
    uci add_list dhcp.@dnsmasq[0].server="$server"
  done
  uci set dhcp.@dnsmasq[0].noresolv='1'
  uci commit dhcp
  /etc/init.d/dnsmasq restart
}

show_status() {
  if [ -e "$MARKER" ]; then
    echo "mode=direct"
  else
    echo "mode=normal"
  fi
  if iptables -t mangle -S PREROUTING 2>/dev/null | grep -q MIHOMO_POLICY; then
    echo "proxy_policy=on"
  else
    echo "proxy_policy=off"
  fi
  if /etc/init.d/$WATCHDOG enabled >/dev/null 2>&1; then
    echo "watchdog=enabled"
  else
    echo "watchdog=disabled"
  fi
  if ping -c 1 -W 2 223.5.5.5 >/dev/null 2>&1; then
    echo "direct_probe=ok"
  else
    echo "direct_probe=failed"
  fi
}

direct_mode() {
  mkdir -p "$STATE_DIR"
  if [ ! -e "$MARKER" ]; then
    save_current
    : > "$MARKER"
  fi

  /etc/init.d/$WATCHDOG stop >/dev/null 2>&1 || true
  /etc/init.d/$WATCHDOG disable >/dev/null 2>&1 || true
  policy_off
  remove_strict_egress
  set_direct_dns

  echo "HomeNet emergency direct mode enabled. WAN, Wi-Fi and LAN were not changed."
  show_status
}

normal_mode() {
  if [ ! -e "$MARKER" ] || [ ! -s "$BACKUP_DIR/dhcp" ] || [ ! -s "$BACKUP_DIR/firewall" ]; then
    echo "No saved pre-direct state; refusing to guess." >&2
    exit 1
  fi

  cp "$BACKUP_DIR/dhcp" /etc/config/dhcp
  cp "$BACKUP_DIR/firewall" /etc/config/firewall
  /etc/init.d/firewall restart
  /etc/init.d/dnsmasq restart
  rm -f /tmp/mihomo-watchdog.state

  if [ -e "$BACKUP_DIR/watchdog-was-enabled" ]; then
    /etc/init.d/$WATCHDOG enable
    /etc/init.d/$WATCHDOG start
  fi
  rm -f "$MARKER"

  echo "HomeNet state before emergency direct mode restored."
  show_status
}

case "${1:-status}" in
  direct) direct_mode ;;
  normal) normal_mode ;;
  status) show_status ;;
  *) echo "Usage: $0 {direct|normal|status}" >&2; exit 2 ;;
esac
