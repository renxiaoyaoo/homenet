#!/bin/sh
set -eu

find_rule() {
  uci show firewall | sed -n "s/^\(firewall\.[^=]*\)\.name='$1'$/\1/p" | head -n 1
}

for name in \
  HomeNet-Allow-Pi-IPv6-Out \
  HomeNet-Block-LAN-IPv6-Out \
  HomeNet-Block-External-DNS \
  HomeNet-Block-External-DoT; do
  section="$(find_rule "$name")"
  [ -z "$section" ] || uci delete "$section"
done

# Restore the previous broad target only as an explicit rollback action.
for name in caddy-https-ipv6 caddy-http-ipv6 Allow-WireGuard-IPv6-to-LAN; do
  section="$(find_rule "$name")"
  [ -z "$section" ] || uci -q delete "$section.dest_ip"
done

uci commit firewall
/etc/init.d/firewall restart

echo "strict-egress: policy removed"
