#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET="${ROOT_DIR}/mihomo/config.yaml"
TMP="${TARGET}.download"
BACKUP="${TARGET}.bak"
GEOSITE="${ROOT_DIR}/mihomo/GeoSite.dat"
GEOSITE_URL="${MIHOMO_GEOSITE_URL:-https://github.com/MetaCubeX/meta-rules-dat/releases/download/latest/geosite.dat}"
GEOSITE_MAX_AGE_DAYS="${MIHOMO_GEOSITE_MAX_AGE_DAYS:-7}"
ENV_FILE="${MIHOMO_UPDATE_ENV:-/home/pi/.config/secrets/mihomo-update.env}"
STATE_DIR="${ROOT_DIR}/maintenance/state/mihomo-config-update"
ETAG_FILE="${STATE_DIR}/config.etag"
HEADERS="${STATE_DIR}/headers"
LOCK_FILE="${STATE_DIR}/update.lock"
CHECK_ONLY=0
FORCE_RELOAD=0

cleanup() {
  rm -f "${TMP}" "${GEOSITE}.download"
}

trap cleanup EXIT

if [[ -f "${ENV_FILE}" ]]; then
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
fi

CONFIG_URL="${MIHOMO_CONFIG_URL:?set MIHOMO_CONFIG_URL}"
SECRET="${MIHOMO_SECRET:?set MIHOMO_SECRET}"

case "${1:-}" in
  --check)
    CHECK_ONLY=1
    ;;
  --force)
    FORCE_RELOAD=1
    ;;
esac

mkdir -p "${STATE_DIR}"

exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
  echo "mihomo config update already running"
  exit 0
fi

reload_mihomo() {
  curl -fsS -X PUT "http://127.0.0.1:9090/configs" \
    -H "Authorization: Bearer ${SECRET}" \
    -H "Content-Type: application/json" \
    -d '{"path":"/root/.config/mihomo/config.yaml"}' >/dev/null

  curl -fsS -X POST "http://127.0.0.1:9090/cache/dns/flush" \
    -H "Authorization: Bearer ${SECRET}" >/dev/null || true
}

refresh_custom_rule_providers() {
  local provider
  for provider in openai japan-ai my-ipv6 my-direct my-proxy my-home; do
    if ! curl -fsS --connect-timeout 5 --max-time 20 -X PUT \
      "http://127.0.0.1:9090/providers/rules/${provider}" \
      -H "Authorization: Bearer ${SECRET}" >/dev/null; then
      echo "rule provider refresh failed: ${provider}; scheduled refresh remains active" >&2
    fi
  done
}

refresh_self_proxy_provider() {
  if ! curl -fsS --connect-timeout 5 --max-time 30 -X PUT \
    "http://127.0.0.1:9090/providers/proxies/self" \
    -H "Authorization: Bearer ${SECRET}" >/dev/null; then
    echo "proxy provider refresh failed: self; scheduled refresh remains active" >&2
    return 1
  fi
}

ensure_geosite() {
  if [[ -s "${GEOSITE}" ]] && find "${GEOSITE}" -mtime -"${GEOSITE_MAX_AGE_DAYS}" -print -quit | grep -q .; then
    return
  fi

  if ! curl -fsSL --connect-timeout 20 --retry 3 -o "${GEOSITE}.download" "${GEOSITE_URL}"; then
    rm -f "${GEOSITE}.download"
    if [[ -s "${GEOSITE}" ]]; then
      echo "geosite update failed, keeping existing GeoSite.dat" >&2
      return
    fi
    return 1
  fi

  mv "${GEOSITE}.download" "${GEOSITE}"
}

if [[ "${FORCE_RELOAD}" == "1" ]]; then
  python3 "${ROOT_DIR}/maintenance/mihomo/apply-ops-routing-overlay.py" "${TARGET}"
  ensure_geosite
  reload_mihomo
  refresh_self_proxy_provider || true
  refresh_custom_rule_providers
  echo "mihomo config reloaded"
  exit 0
fi

curl_args=(
  -fsSL
  --connect-timeout 15
  --max-time 60
  --retry 2
  --retry-delay 2
  --retry-all-errors
  -D "${HEADERS}"
  -o "${TMP}"
)

if [[ "${CHECK_ONLY}" == "1" && -s "${ETAG_FILE}" ]]; then
  curl_args+=(-H "If-None-Match: $(cat "${ETAG_FILE}")")
fi

if ! status="$(curl -w '%{http_code}' "${curl_args[@]}" "${CONFIG_URL}")"; then
  if [[ -s "${TARGET}" ]]; then
    echo "mihomo config check failed, keeping existing config" >&2
    exit 0
  fi

  echo "mihomo config download failed and no existing config is available" >&2
  exit 1
fi

if [[ "${status}" == "304" ]]; then
  rm -f "${TMP}"
  echo "mihomo config unchanged"
  exit 0
fi

if [[ "${status}" != "200" ]]; then
  rm -f "${TMP}"
  echo "mihomo config download failed: HTTP ${status}" >&2
  exit 1
fi

etag="$(awk 'BEGIN{IGNORECASE=1} /^etag:/ {sub(/\r$/, "", $2); print $2; exit}' "${HEADERS}")"

python3 "${ROOT_DIR}/maintenance/mihomo/apply-ops-routing-overlay.py" "${TMP}"

if [[ "${CHECK_ONLY}" == "1" && -n "${etag}" && -s "${ETAG_FILE}" ]] && [[ "${etag}" == "$(cat "${ETAG_FILE}")" ]]; then
  rm -f "${TMP}"
  echo "mihomo config unchanged"
  exit 0
fi

if [[ -f "${TARGET}" ]] && cmp -s "${TMP}" "${TARGET}"; then
  if [[ -n "${etag}" ]]; then
    printf '%s\n' "${etag}" > "${ETAG_FILE}"
  fi

  rm -f "${TMP}"
  echo "mihomo config unchanged"
  exit 0
fi

cp "${TARGET}" "${BACKUP}"
mv "${TMP}" "${TARGET}"

python3 "${ROOT_DIR}/maintenance/mihomo/apply-ops-routing-overlay.py" "${TARGET}"

ensure_geosite

# Container was started under compose project "network"; plain docker-compose
# defaults the project to "homenet" and cannot see the service. Address the
# container by its fixed name instead (container_name: mihomo in docker-compose.yml).
if ! docker exec mihomo /mihomo -t -f /root/.config/mihomo/config.yaml; then
  mv "${BACKUP}" "${TARGET}"
  exit 1
fi

if ! reload_mihomo; then
  mv "${BACKUP}" "${TARGET}"
  reload_mihomo || true
  echo "mihomo reload failed, restored previous config" >&2
  exit 1
fi

refresh_self_proxy_provider || true
refresh_custom_rule_providers

rm -f "${BACKUP}"

if [[ -n "${etag}" ]]; then
  printf '%s\n' "${etag}" > "${ETAG_FILE}"
fi

echo "mihomo config updated"
