#!/bin/sh

TPROXY_PORT="7892"
REDIR_PORT="7893"
MARK="1"
LAN_IF="eth0"

append_bypass_rules() {
  table="$1"
  chain="$2"

  iptables -t "$table" -A "$chain" -d 0.0.0.0/8 -j RETURN
  iptables -t "$table" -A "$chain" -d 10.0.0.0/8 -j RETURN
  iptables -t "$table" -A "$chain" -d 127.0.0.0/8 -j RETURN
  iptables -t "$table" -A "$chain" -d 169.254.0.0/16 -j RETURN
  iptables -t "$table" -A "$chain" -d 172.16.0.0/12 -j RETURN
  iptables -t "$table" -A "$chain" -d 192.168.0.0/16 -j RETURN
  iptables -t "$table" -A "$chain" -d 224.0.0.0/4 -j RETURN
  iptables -t "$table" -A "$chain" -d 240.0.0.0/4 -j RETURN
  iptables -t "$table" -A "$chain" -m addrtype --dst-type LOCAL -j RETURN
}

case "$1" in
  start)
    iptables -t mangle -N MIHOMO 2>/dev/null
    iptables -t mangle -F MIHOMO
    append_bypass_rules mangle MIHOMO
    iptables -t mangle -A MIHOMO -p tcp -j RETURN
    iptables -t mangle -A MIHOMO -p udp -j TPROXY --on-ip 0.0.0.0 --on-port "$TPROXY_PORT" --tproxy-mark "$MARK"

    iptables -t nat -N MIHOMO_TCP 2>/dev/null
    iptables -t nat -F MIHOMO_TCP
    append_bypass_rules nat MIHOMO_TCP
    iptables -t nat -A MIHOMO_TCP -p tcp -j REDIRECT --to-ports "$REDIR_PORT"

    while iptables -t mangle -D PREROUTING -i "$LAN_IF" -j MIHOMO 2>/dev/null; do :; done
    iptables -t mangle -A PREROUTING -i "$LAN_IF" -j MIHOMO

    # Remove the one-off recovery rule used before this managed chain existed.
    while iptables -t nat -D PREROUTING -i "$LAN_IF" -p tcp -d 198.18.0.0/16 -j REDIRECT --to-ports "$REDIR_PORT" 2>/dev/null; do :; done
    while iptables -t nat -D PREROUTING -i "$LAN_IF" -p tcp -j MIHOMO_TCP 2>/dev/null; do :; done
    iptables -t nat -I PREROUTING 1 -i "$LAN_IF" -p tcp -j MIHOMO_TCP

    # Pi host itself resolves via AdGuard fake-IP; its own TCP to the fake-IP
    # range never enters PREROUTING, so redirect OUTPUT the same way.
    while iptables -t nat -D OUTPUT -p tcp -d 198.18.0.0/15 -j REDIRECT --to-ports "$REDIR_PORT" 2>/dev/null; do :; done
    iptables -t nat -A OUTPUT -p tcp -d 198.18.0.0/15 -j REDIRECT --to-ports "$REDIR_PORT"
    ;;

  stop)
    while iptables -t mangle -D PREROUTING -i "$LAN_IF" -j MIHOMO 2>/dev/null; do :; done
    iptables -t mangle -F MIHOMO 2>/dev/null
    iptables -t mangle -X MIHOMO 2>/dev/null
    while iptables -t nat -D PREROUTING -i "$LAN_IF" -p tcp -d 198.18.0.0/16 -j REDIRECT --to-ports "$REDIR_PORT" 2>/dev/null; do :; done
    while iptables -t nat -D PREROUTING -i "$LAN_IF" -p tcp -j MIHOMO_TCP 2>/dev/null; do :; done
    while iptables -t nat -D OUTPUT -p tcp -d 198.18.0.0/15 -j REDIRECT --to-ports "$REDIR_PORT" 2>/dev/null; do :; done
    iptables -t nat -F MIHOMO_TCP 2>/dev/null
    iptables -t nat -X MIHOMO_TCP 2>/dev/null
    ;;

  restart)
    "$0" stop
    "$0" start
    ;;

  *)
    echo "Usage: $0 {start|stop|restart}"
    exit 1
    ;;
esac
