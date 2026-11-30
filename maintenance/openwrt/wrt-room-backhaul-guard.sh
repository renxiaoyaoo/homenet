#!/bin/sh
PATH=/sbin:/bin:/usr/sbin:/usr/bin

TAG=wrt-room-backhaul-guard
RADIO="${RADIO:-radio1}"
STA="${STA:-wlan1}"
FAILURES_REQUIRED="${FAILURES_REQUIRED:-3}"
COOLDOWN_SECONDS="${COOLDOWN_SECONDS:-900}"
BOOT_GRACE_SECONDS="${BOOT_GRACE_SECONDS:-180}"

STATE=/tmp/wrt-room-backhaul-guard.failures
LAST_RECOVERY=/tmp/wrt-room-backhaul-guard.last-recovery
LAST_RESULT=/tmp/wrt-room-backhaul-guard.last
LOCK=/tmp/wrt-room-backhaul-guard.lock

[ "$(uci -q get wireless.$RADIO.disabled)" = "1" ] && exit 0

TARGET="${TARGET:-$(ip -4 route show default 2>/dev/null | awk 'NR == 1 { print $3 }')}"
[ -n "$TARGET" ] || exit 0

uptime_seconds="$(cut -d. -f1 /proc/uptime 2>/dev/null)"
[ -n "$uptime_seconds" ] || exit 0
[ "$uptime_seconds" -lt "$BOOT_GRACE_SECONDS" ] && exit 0

mkdir "$LOCK" 2>/dev/null || exit 0
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

if iw dev "$STA" link 2>/dev/null | grep -q '^Connected to ' &&
    ping -c 1 -W 2 "$TARGET" >/dev/null 2>&1; then
    [ -s "$STATE" ] && echo 0 > "$STATE"
    exit 0
fi

failures="$(cat "$STATE" 2>/dev/null || echo 0)"
case "$failures" in
    ''|*[!0-9]*) failures=0 ;;
esac
failures=$((failures + 1))
echo "$failures" > "$STATE"

if [ "$failures" -eq 1 ]; then
    logger -t "$TAG" "backhaul health check failed; waiting for confirmation"
fi
[ "$failures" -lt "$FAILURES_REQUIRED" ] && exit 0

last_recovery="$(cat "$LAST_RECOVERY" 2>/dev/null || echo 0)"
case "$last_recovery" in
    ''|*[!0-9]*) last_recovery=0 ;;
esac
[ $((uptime_seconds - last_recovery)) -lt "$COOLDOWN_SECONDS" ] && exit 0

echo "$uptime_seconds" > "$LAST_RECOVERY"
echo 0 > "$STATE"
logger -t "$TAG" "backhaul failed $failures consecutive checks; restarting $RADIO"
wifi down "$RADIO"
sleep 5
wifi up "$RADIO"
sleep 10

if iw dev "$STA" link 2>/dev/null | grep -q '^Connected to ' &&
    ping -c 1 -W 2 "$TARGET" >/dev/null 2>&1; then
    echo "$(date): backhaul recovered" > "$LAST_RESULT"
    logger -t "$TAG" "backhaul recovered"
else
    echo "$(date): recovery attempted; backhaul still unavailable" > "$LAST_RESULT"
    logger -t "$TAG" "recovery attempted; backhaul still unavailable; cooldown active"
fi
