#!/bin/sh
set -eu

ENV_FILE="${ENV_FILE:-/root/strict-egress.env}"

if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  . "$ENV_FILE"
fi

PI_MAC="${PI_MAC:?set PI_MAC in $ENV_FILE}"
PI_PUBLIC_HOST="${PI_PUBLIC_HOST:-}"
PI_PUBLIC_IPV6="${PI_PUBLIC_IPV6:-}"
DNS_SERVER="${DNS_SERVER:-1.1.1.1}"

if [ -n "$PI_PUBLIC_HOST" ]; then
  resolved="$(nslookup "$PI_PUBLIC_HOST" "$DNS_SERVER" 2>/dev/null |
    awk '/^Address [0-9]+: / && $3 ~ /:/ { print $3; exit }')"
  if [ -z "$resolved" ]; then
    echo "strict-egress: no IPv6 answer for $PI_PUBLIC_HOST" >&2
    exit 1
  fi
  PI_PUBLIC_IPV6="$resolved"
fi

: "${PI_PUBLIC_IPV6:?set PI_PUBLIC_HOST or PI_PUBLIC_IPV6 in $ENV_FILE}"

case "$PI_PUBLIC_IPV6" in
  *:*) ;;
  *)
    echo "strict-egress: PI_PUBLIC_IPV6 is not an IPv6 address" >&2
    exit 1
    ;;
esac

find_rule() {
  uci show firewall | sed -n "s/^\(firewall\.[^=]*\)\.name='$1'$/\1/p" | head -n 1
}

changed=0

ensure_rule() {
  section="$(find_rule "$1")"
  if [ -z "$section" ]; then
    section="firewall.$(uci add firewall rule)"
    uci set "$section.name=$1"
    changed=1
  fi
  printf '%s\n' "$section"
}

set_rule_option() {
  current="$(uci -q get "$1.$2" || true)"
  if [ "$current" != "$3" ]; then
    uci set "$1.$2=$3"
    changed=1
  fi
}

# Refuse a partially applied policy if a required public rule was renamed or
# removed. No firewall state has been changed at this point.
for name in caddy-https-ipv6 caddy-http-ipv6 Allow-WireGuard-IPv6-to-LAN; do
  if [ -z "$(find_rule "$name")" ]; then
    echo "strict-egress: required firewall rule not found: $name" >&2
    exit 1
  fi
done

# A DNS answer is accepted only when the router currently associates it with
# the configured Pi MAC. This prevents a poisoned/stale AAAA from widening or
# redirecting the inbound allow rules.
ping6 -c 1 -W 1 "$PI_PUBLIC_IPV6" >/dev/null 2>&1 || true
if ! ip -6 neigh show "$PI_PUBLIC_IPV6" dev br-lan |
  grep -qi "lladdr $PI_MAC"; then
  echo "strict-egress: resolved IPv6 is not associated with the Pi MAC" >&2
  exit 1
fi

# The Pi owns the public IPv6 services and must retain outbound IPv6 for DDNS,
# ACME, Cloudflare Tunnel, WireGuard replies, and ordinary service traffic.
section="$(ensure_rule 'HomeNet-Allow-Pi-IPv6-Out')"
set_rule_option "$section" family ipv6
set_rule_option "$section" src lan
set_rule_option "$section" dest wan
set_rule_option "$section" src_mac "$PI_MAC"
set_rule_option "$section" proto all
set_rule_option "$section" target ACCEPT

# Daily LAN clients use the IPv4 fake-IP/TProxy path. Blocking their native
# IPv6 forwarding closes the bypass without disabling the router or Pi IPv6.
section="$(ensure_rule 'HomeNet-Block-LAN-IPv6-Out')"
set_rule_option "$section" family ipv6
set_rule_option "$section" src lan
set_rule_option "$section" dest wan
set_rule_option "$section" proto all
set_rule_option "$section" target REJECT

# Clients receive the router as DNS. Refuse external plain DNS and DoT so a
# local resolver cannot silently bypass AdGuard/Mihomo policy.
section="$(ensure_rule 'HomeNet-Block-External-DNS')"
set_rule_option "$section" family any
set_rule_option "$section" src lan
set_rule_option "$section" dest wan
set_rule_option "$section" proto 'tcp udp'
set_rule_option "$section" dest_port 53
set_rule_option "$section" target REJECT

section="$(ensure_rule 'HomeNet-Block-External-DoT')"
set_rule_option "$section" family any
set_rule_option "$section" src lan
set_rule_option "$section" dest wan
set_rule_option "$section" proto 'tcp udp'
set_rule_option "$section" dest_port 853
set_rule_option "$section" target REJECT

# Existing public IPv6 rules must target only the Pi rather than every global
# IPv6 address on the LAN.
for name in caddy-https-ipv6 caddy-http-ipv6 Allow-WireGuard-IPv6-to-LAN; do
  section="$(find_rule "$name")"
  set_rule_option "$section" dest_ip "$PI_PUBLIC_IPV6"
done

if [ "$changed" = "0" ]; then
  echo "strict-egress: policy unchanged"
  exit 0
fi

uci commit firewall
/etc/init.d/firewall restart

echo "strict-egress: IPv6 and DNS egress policy enabled"
