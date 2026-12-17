#!/bin/sh
# Fixture tests for maintenance/ipv6/ipv6-source-recovery.sh.
# Uses fake `ip` / `ping` commands on PATH; never touches the real machine.
# Fixture addresses use only the documentation prefix 2001:db8::/32.
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Resolve the script under test and the code files case 6 scans.
if [ -f "$SCRIPT_DIR/../maintenance/ipv6/ipv6-source-recovery.sh" ]; then
    # Repo layout (tests/ -> maintenance/ipv6/ + maintenance/systemd/).
    SCRIPT="$SCRIPT_DIR/../maintenance/ipv6/ipv6-source-recovery.sh"
    CODE_FILES="$SCRIPT_DIR/../maintenance/ipv6/ipv6-source-recovery.sh \
$SCRIPT_DIR/../maintenance/ipv6/90-ipv6-source-recovery \
$SCRIPT_DIR/../maintenance/systemd/ipv6-source-recovery.service \
$SCRIPT_DIR/../maintenance/systemd/ipv6-source-recovery.timer"
elif [ -f "$SCRIPT_DIR/ipv6-source-recovery.sh" ]; then
    # Draft layout: everything in this one folder.
    SCRIPT="$SCRIPT_DIR/ipv6-source-recovery.sh"
    CODE_FILES="$SCRIPT_DIR/ipv6-source-recovery.sh \
$SCRIPT_DIR/90-ipv6-source-recovery \
$SCRIPT_DIR/ipv6-source-recovery.service \
$SCRIPT_DIR/ipv6-source-recovery.timer"
else
    echo "script under test not found" >&2; exit 1
fi

PASS=0; FAIL=0
ok()   { PASS=$((PASS+1)); printf 'ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL %s\n' "$1"; }

# --- fixture harness: fake ip/ping driven by files in $FIXDIR ---
setup_fixture() {
    FIXDIR="$(mktemp -d)"
    mkdir -p "$FIXDIR/bin" "$FIXDIR/state"
    # addresses file: "<addr> <preferred|deprecated|tentative|dadfailed> [valid_lft]" per line
    # reachable file: one reachable <addr> per line
    # pins file: one pinned <src> per line (default-route src pins)
    cat > "$FIXDIR/bin/ip" <<'EOF'
#!/bin/sh
# Fake ip: reads $FIXTURE_DIR/addresses, $FIXTURE_DIR/pins; logs mutations.
case "$*" in
  *"-6 -o addr show"*)
    while read -r addr state vlft; do
      [ -n "$addr" ] || continue
      case "$state" in
        deprecated|tentative|dadfailed) flag="$state" ;;
        *) flag="" ;;
      esac
      printf '2: eth0 inet6 %s/64 scope global dynamic %s valid_lft %s preferred_lft 3600sec\n' "$addr" "$flag" "${vlft:-7200sec}"
    done < "$FIXTURE_DIR/addresses"
    ;;
  *"-6 route show default"*)
    while read -r src; do
      [ -n "$src" ] || continue
      printf 'default via 2001:db8::1 dev eth0 proto ra metric 1024 src %s\n' "$src"
    done < "$FIXTURE_DIR/pins"
    ;;
  *"-6 addr change"*)
    echo "mutation: $*" >> "$FIXTURE_DIR/mutations.log"
    ;;
  *"-6 route replace"*)
    echo "mutation: $*" >> "$FIXTURE_DIR/mutations.log"
    ;;
  *"-6 route del"*)
    echo "mutation: $*" >> "$FIXTURE_DIR/mutations.log"
    ;;
esac
EOF
    cat > "$FIXDIR/bin/ping" <<'EOF'
#!/bin/sh
# Fake ping: succeeds iff the -I address is listed in $FIXTURE_DIR/reachable.
addr=""
prev=""
for a in "$@"; do
  [ "$prev" = "-I" ] && addr="$a"
  prev="$a"
done
grep -qx "$addr" "$FIXTURE_DIR/reachable" 2>/dev/null
EOF
    chmod 755 "$FIXDIR/bin/ip" "$FIXDIR/bin/ping"
    : > "$FIXDIR/mutations.log"
}

run_script() {
    FIXTURE_DIR="$FIXDIR" PATH="$FIXDIR/bin:$PATH" \
    IPV6_RECOVERY_IFACE=eth0 \
    IPV6_RECOVERY_STATE_DIR="$FIXDIR/state" \
    IPV6_RECOVERY_PROBE_TARGETS="2001:db8::53 2001:db8::54" \
    sh "$SCRIPT" 2>"$FIXDIR/stderr.log"
}

# run_script_with_config <config-file>: like run_script but WITHOUT the
# IPV6_RECOVERY_STATE_DIR env override, so the config file's value is used.
run_script_with_config() {
    FIXTURE_DIR="$FIXDIR" PATH="$FIXDIR/bin:$PATH" \
    IPV6_RECOVERY_IFACE=eth0 \
    IPV6_RECOVERY_PROBE_TARGETS="2001:db8::53 2001:db8::54" \
    IPV6_RECOVERY_CONFIG_FILE="$1" \
    sh "$SCRIPT" 2>"$FIXDIR/stderr.log"
}

teardown_fixture() { rm -rf "$FIXDIR"; }

# 1. Old+new coexist, old unreachable, new reachable: old deprecated, pin cleared.
setup_fixture
printf '2001:db8::a preferred\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
printf '2001:db8::b\n' > "$FIXDIR/reachable"
printf '2001:db8::a\n' > "$FIXDIR/pins"
run_script
grep -q "addr change 2001:db8::a" "$FIXDIR/mutations.log" && ok "1 deprecates unreachable old address" || bad "1 deprecates unreachable old address"
grep -q "addr change 2001:db8::a dev eth0 valid_lft 7200 preferred_lft 0" "$FIXDIR/mutations.log" && ok "1 deprecation preserves remaining valid_lft" || bad "1 deprecation preserves remaining valid_lft"
grep -q "route replace default via 2001:db8::1 dev eth0 proto ra metric 1024" "$FIXDIR/mutations.log" && ok "1 replaces stale src pin (route kept, src removed)" || bad "1 replaces stale src pin (route kept, src removed)"
if grep -q "route del" "$FIXDIR/mutations.log"; then bad "1 must not delete the default route"; else ok "1 does not delete the default route"; fi
grep -q "2001:db8::b" "$FIXDIR/state/ipv6-source-recovery.state" 2>/dev/null && ok "1 records chosen reachable address" || bad "1 records chosen reachable address"
teardown_fixture

# 2. Only one address, probe fails: nothing mutated.
setup_fixture
printf '2001:db8::a preferred\n' > "$FIXDIR/addresses"
: > "$FIXDIR/reachable"; : > "$FIXDIR/pins"
run_script
[ ! -s "$FIXDIR/mutations.log" ] && ok "2 probe failure leaves only address untouched" || bad "2 probe failure leaves only address untouched"
teardown_fixture

# 3. Repeated run is idempotent: second run mutates nothing.
setup_fixture
printf '2001:db8::a preferred\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
printf '2001:db8::b\n' > "$FIXDIR/reachable"
printf '2001:db8::a\n' > "$FIXDIR/pins"
run_script
# Simulate the applied state: old is now deprecated, pin gone.
printf '2001:db8::a deprecated\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
: > "$FIXDIR/pins"
: > "$FIXDIR/mutations.log"
run_script
[ ! -s "$FIXDIR/mutations.log" ] && ok "3 second run is a no-op" || bad "3 second run is a no-op"
teardown_fixture

# 4. All probes fail with two addresses: nothing mutated.
setup_fixture
printf '2001:db8::a preferred\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
: > "$FIXDIR/reachable"; : > "$FIXDIR/pins"
run_script
[ ! -s "$FIXDIR/mutations.log" ] && ok "4 all-probes-fail changes nothing" || bad "4 all-probes-fail changes nothing"
teardown_fixture

# 5. No global addresses at all: exits 0, nothing mutated.
setup_fixture
: > "$FIXDIR/addresses"; : > "$FIXDIR/reachable"; : > "$FIXDIR/pins"
run_script
rc=$?
[ "$rc" = "0" ] && [ ! -s "$FIXDIR/mutations.log" ] && ok "5 no addresses is a clean no-op" || bad "5 no addresses is a clean no-op"
teardown_fixture

# 6. No real prefix / ordinal / fixed global address in code or unit files.
# (Scoped to code/config only: the README/PLAN prose may mention '@2' as
# something to remove, and this test file itself spells the pattern out.)
# shellcheck disable=SC2086
if grep -E '2408:|bb1[45]:|::3e2|@2|ipv6reg' $CODE_FILES >/dev/null 2>&1; then
  bad "6 code/unit files contain a real prefix, ordinal, or fixed global address"
else
  ok "6 code/unit files contain no real prefix, ordinal, or fixed global address"
fi

# 7. Config file overrides take effect: a config that sets STATE_DIR must
# move the state file there (proves the file is sourced before variables
# are derived, not after).
setup_fixture
printf '2001:db8::a preferred\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
printf '2001:db8::b\n' > "$FIXDIR/reachable"
: > "$FIXDIR/pins"
mkdir -p "$FIXDIR/cfgstate"
printf 'IPV6_RECOVERY_STATE_DIR=%s\n' "$FIXDIR/cfgstate" > "$FIXDIR/recovery.conf"
run_script_with_config "$FIXDIR/recovery.conf"
if [ -f "$FIXDIR/cfgstate/ipv6-source-recovery.state" ] && grep -q "2001:db8::b" "$FIXDIR/cfgstate/ipv6-source-recovery.state"; then
  ok "7 config file STATE_DIR override takes effect"
else
  bad "7 config file STATE_DIR override takes effect"
fi
if [ -f "$FIXDIR/state/ipv6-source-recovery.state" ]; then
  bad "7 config override must not also write the default state dir"
else
  ok "7 config override does not write the default state dir"
fi
teardown_fixture

# 8. Unique-local address is never a candidate: a preferred ULA (fd00::/7)
# is scope global on Linux, but it is not an Internet source. With a
# reachable public address present, the ULA must not be deprecated (it
# would fail the external probes) and must not become the recorded source.
setup_fixture
printf '2001:db8::b preferred\nfd00::1 preferred\n' > "$FIXDIR/addresses"
printf '2001:db8::b\n' > "$FIXDIR/reachable"
: > "$FIXDIR/pins"
run_script
if grep -q "fd00::1" "$FIXDIR/mutations.log"; then bad "8 ULA must not be deprecated"; else ok "8 ULA is not deprecated"; fi
grep -q "2001:db8::b" "$FIXDIR/state/ipv6-source-recovery.state" 2>/dev/null && ok "8 public address is recorded as source" || bad "8 public address is recorded as source"
teardown_fixture

# 9. Tentative (DAD running) and dadfailed addresses are never candidates:
# a tentative new address cannot answer probes yet, so with a reachable
# old address present it must not be deprecated.
setup_fixture
printf '2001:db8::a preferred\n2001:db8::b tentative\n2001:db8::c dadfailed\n' > "$FIXDIR/addresses"
printf '2001:db8::a\n' > "$FIXDIR/reachable"
: > "$FIXDIR/pins"
run_script
if grep -q "addr change" "$FIXDIR/mutations.log"; then bad "9 tentative/dadfailed must not be deprecated"; else ok "9 tentative/dadfailed are not deprecated"; fi
grep -q "2001:db8::a" "$FIXDIR/state/ipv6-source-recovery.state" 2>/dev/null && ok "9 reachable address is recorded as source" || bad "9 reachable address is recorded as source"
teardown_fixture

# 10. Deprecating an address with valid_lft forever keeps forever explicit
# (not omitted, not converted to a finite value).
setup_fixture
printf '2001:db8::a preferred forever\n2001:db8::b preferred\n' > "$FIXDIR/addresses"
printf '2001:db8::b\n' > "$FIXDIR/reachable"
: > "$FIXDIR/pins"
run_script
grep -q "addr change 2001:db8::a dev eth0 valid_lft forever preferred_lft 0" "$FIXDIR/mutations.log" && ok "10 deprecation preserves valid_lft forever" || bad "10 deprecation preserves valid_lft forever"
teardown_fixture

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[ "$FAIL" = "0" ]
