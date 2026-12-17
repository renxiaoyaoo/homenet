#!/bin/sh
# ipv6-source-recovery.sh — event-driven, prefix-agnostic IPv6 source recovery (Pi).
#
# Replaces the temporary fixed-prefix script: instead of pinning the default
# route to one hard-coded address, this script enumerates the interface's
# current global addresses, probes each one with a bound source address, and
# demotes addresses that have lost upstream reachability while a usable
# address exists. It never hard-codes a prefix, an address index, or an IID,
# and it never removes the only usable address when probing fails.
#
# Triggered by the NetworkManager dispatcher (address/route changes) and by
# a short-interval systemd timer as a missed-event backstop. Idempotent:
# re-running with unchanged state performs no mutation.
#
# Configuration (environment or /etc/homenet/ipv6-source-recovery.conf):
#   IPV6_RECOVERY_IFACE          interface to watch (default: eth0)
#   IPV6_RECOVERY_PROBE_TARGETS  space-separated probe destinations
#                                (default: 2001:4860:4860::8888 2606:4700:4700::1111)
#   IPV6_RECOVERY_STATE_DIR      state directory (default: /var/lib/homenet)
#   IPV6_RECOVERY_IP_CMD / _PING_CMD: command overrides (used by tests)
set -eu

# The config file is sourced BEFORE deriving runtime variables, so
# file-based IPV6_RECOVERY_* overrides take effect. The path itself can
# be overridden for tests via IPV6_RECOVERY_CONFIG_FILE.
CONFIG_FILE="${IPV6_RECOVERY_CONFIG_FILE:-/etc/homenet/ipv6-source-recovery.conf}"
if [ -r "$CONFIG_FILE" ]; then
    # shellcheck disable=SC1090
    . "$CONFIG_FILE"
fi

IFACE="${IPV6_RECOVERY_IFACE:-eth0}"
STATE_DIR="${IPV6_RECOVERY_STATE_DIR:-/var/lib/homenet}"
STATE_FILE="$STATE_DIR/ipv6-source-recovery.state"
PROBE_TARGETS="${IPV6_RECOVERY_PROBE_TARGETS:-2001:4860:4860::8888 2606:4700:4700::1111}"
IP_CMD="${IPV6_RECOVERY_IP_CMD:-ip}"
PING_CMD="${IPV6_RECOVERY_PING_CMD:-ping}"

log() {
    level="$1"; shift
    msg="$*"
    if command -v logger >/dev/null 2>&1; then
        logger -t ipv6-source-recovery "$level: $msg"
    fi
    printf '%s [%s] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$level" "$msg" >&2
}

# list_candidates: print one "<address> <preferred|deprecated> <valid_lft>"
# line per current globally routable unicast address on $IFACE. No ordering
# assumption: the kernel's listing order is not an address index and is
# never used as one. Only 2000::/3 (first hex digit 2 or 3) qualifies:
# Linux reports unique-local addresses (fc00::/7) as scope global too,
# but a preferred ULA would fail the external probes and be wrongly
# deprecated, breaking LAN-only IPv6 traffic. Tentative (DAD still
# running) and dadfailed addresses are excluded entirely: a tentative
# address cannot answer probes yet, so failure-based deprecation would
# demote a healthy new address with no path back to preferred. The
# remaining valid lifetime is carried through so deprecation can
# preserve it (omitting valid_lft in `ip addr change` resets it to
# forever, so a retiring prefix would never expire).
list_candidates() {
    $IP_CMD -6 -o addr show dev "$IFACE" scope global 2>/dev/null | awk '
        $4 ~ /:/ {
            if ($0 ~ /(^| )(tentative|dadfailed)( |$)/) next
            addr = $4
            sub(/\/[0-9]+$/, "", addr)
            if (addr ~ /^[23]/) {
                state = ($0 ~ /deprecated/) ? "deprecated" : "preferred"
                valid = "forever"
                for (i = 1; i < NF; i++) {
                    if ($i == "valid_lft") {
                        valid = $(i+1)
                        sub(/sec$/, "", valid)
                    }
                }
                print addr " " state " " valid
            }
        }'
}

# probe_address <addr>: true when at least one probe target answers with
# this address bound as the source.
probe_address() {
    addr="$1"
    for target in $PROBE_TARGETS; do
        if $PING_CMD -6 -I "$addr" -c 1 -W 2 "$target" >/dev/null 2>&1; then
            return 0
        fi
    done
    return 1
}

# list_src_pins: print "<src-address>" for every default route carrying a
# src pin on $IFACE.
list_src_pins() {
    $IP_CMD -6 route show default dev "$IFACE" 2>/dev/null | awk '
        {
            for (i = 1; i <= NF; i++) {
                if ($i == "src" && $(i+1) ~ /:/) print $(i+1)
            }
        }'
}

# delete_src_pin <src>: replace default routes pinned to <src> with the
# same route minus the src pin, preserving all other attributes (via, dev,
# proto, metric, ...). Deleting the route would drop the default route
# entirely; replacing keeps the route and only clears the stale pin.
delete_src_pin() {
    stale="$1"
    $IP_CMD -6 route show default dev "$IFACE" 2>/dev/null | while read -r line; do
        case "$line" in
            *" src $stale"*)
                # Strip the src pin (middle or end of line), keep the rest.
                stripped=$(printf '%s' "$line" | sed -e "s/ src $stale / /g" -e "s/ src $stale\$//" -e 's/  */ /g')
                if [ -n "$stripped" ] && [ "$stripped" != "$line" ]; then
                    if $IP_CMD -6 route replace $stripped 2>/dev/null; then
                        log INFO "replaced stale default-route src pin $stale (kept route: $stripped)"
                    else
                        log WARN "could not replace src pin $stale; deprecation still applies"
                    fi
                fi
                ;;
        esac
    done
}

main() {
    if ! mkdir -p "$STATE_DIR" 2>/dev/null; then
        log WARN "cannot create state dir $STATE_DIR; continuing without state file"
        STATE_FILE=""
    fi

    # Serialize dispatcher and timer runs when flock exists; reconcile is
    # idempotent, so running unlocked is safe but wasteful.
    if command -v flock >/dev/null 2>&1 && [ -n "$STATE_FILE" ]; then
        exec 9>"$STATE_DIR/.lock"
        flock -n 9 || { log INFO "another reconcile is running; exiting"; exit 0; }
    fi

    candidates="$(list_candidates)"
    if [ -z "$candidates" ]; then
        log WARN "no global IPv6 addresses on $IFACE; nothing to do"
        exit 0
    fi

    reachable=""
    unreachable_preferred=""
    while read -r addr state valid_lft; do
        [ -n "$addr" ] || continue
        if probe_address "$addr"; then
            reachable="$reachable $addr"
        elif [ "$state" = "preferred" ]; then
            unreachable_preferred="$unreachable_preferred $addr|$valid_lft"
        fi
    done <<EOF
$candidates
EOF

    # Probe failure must never remove the only usable address: with no
    # reachable candidate, change nothing.
    reachable="$(printf '%s' "$reachable" | tr -s ' ' | sed 's/^ //')"
    if [ -z "$reachable" ]; then
        log WARN "no candidate source address answered probes; leaving all addresses untouched"
        exit 0
    fi

    chosen="$(printf '%s' "$reachable" | awk '{print $1}')"
    log INFO "usable source address: $chosen (reachable: $reachable)"

    # Demote preferred-but-unreachable addresses so kernel source selection
    # skips them. Already-deprecated addresses are left alone (idempotent).
    for entry in $unreachable_preferred; do
        addr="${entry%%|*}"
        valid_lft="${entry##*|}"
        # Preserve the remaining valid lifetime explicitly: omitting
        # valid_lft would reset it to forever.
        if $IP_CMD -6 addr change "$addr" dev "$IFACE" valid_lft "$valid_lft" preferred_lft 0 2>/dev/null; then
            log INFO "deprecated unreachable source address $addr"
        else
            log WARN "could not deprecate $addr"
        fi
    done

    # Clear stale temporary policy: default-route src pins pointing anywhere
    # except the chosen usable address (the old fixed-prefix script's pins
    # are removed here; RA refreshes cannot resurrect them).
    for pin in $(list_src_pins); do
        if [ "$pin" != "$chosen" ]; then
            delete_src_pin "$pin"
        fi
    done

    if [ -n "$STATE_FILE" ]; then
        printf 'chosen=%s\nreachable=%s\ntime=%s\n' \
            "$chosen" "$reachable" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" > "$STATE_FILE.tmp" \
            && chmod 600 "$STATE_FILE.tmp" && mv "$STATE_FILE.tmp" "$STATE_FILE"
    fi
    log INFO "reconcile done; chosen source $chosen"
}

main "$@"
