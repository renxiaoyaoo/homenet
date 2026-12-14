#!/bin/sh
# Deliberately separate from proxy/DNS failover. Installation is opt-in because
# a WAN redial changes the incident scene and may interrupt otherwise usable LAN.
set -eu

ENABLED="${ENABLED:-0}"
FAILURES_REQUIRED="${FAILURES_REQUIRED:-5}"
INTERVAL="${INTERVAL:-60}"
COOLDOWN="${COOLDOWN:-1800}"
STATE="${STATE:-/tmp/wan-watchdog.state}"

[ "$ENABLED" = "1" ] || {
  logger -t wan-watchdog "disabled; monitoring must not redial WAN without explicit opt-in"
  exit 0
}

failures=0
last_redial=0
[ -r "$STATE" ] && read -r last_redial < "$STATE" || true

while true; do
  now="$(date +%s)"
  wan_up="$(ubus call network.interface.wan status 2>/dev/null | jsonfilter -e '@.up' 2>/dev/null || true)"
  if [ "$wan_up" != "true" ] || ping -c1 -W2 223.5.5.5 >/dev/null 2>&1 || ping -c1 -W2 119.29.29.29 >/dev/null 2>&1; then
    failures=0
  else
    failures=$((failures + 1))
  fi

  if [ "$failures" -ge "$FAILURES_REQUIRED" ] && [ $((now - last_redial)) -ge "$COOLDOWN" ]; then
    logger -t wan-watchdog "WAN up but both direct probes failed; performing explicit watchdog redial"
    ifdown wan
    sleep 2
    ifup wan
    last_redial="$now"
    failures=0
    printf '%s\n' "$last_redial" > "$STATE"
  fi
  sleep "$INTERVAL"
done
