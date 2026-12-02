#!/usr/bin/env bash
#
# Educational Security Simulation - AAP Automated IP Blocking
#
# Runs from the host against playground-app (via kubectl port-forward) to
# demonstrate Datadog App and API Protection (AAP) Automated Attacker Blocking:
#   Phase 1: Send security scanner traffic from a dedicated attacker IP (11.51.100.0/24)
#   Phase 2: Poll with clean requests until attacker IP receives HTTP 403 while
#            an independent RFC 5737 benign IP continues receiving HTTP 200
#
# SAFETY:
#   - Dedicated test org ONLY (NEVER run against org2 or production orgs)
#   - Restricted IP ranges only:
#       Attacker: 11.51.100.1  - 11.51.100.254  (synthetic X-Forwarded-For test range inside 11.0.0.0/8; RFC 5737 is safeguarded by AAP)
#       Benign:   203.0.113.1  - 203.0.113.254  (RFC 5737 TEST-NET-3)
#
# Prerequisites:
#   - ./assets/aap-blocking/create-rule.sh (creates 15-min block_ip rule)
#   - kubectl port-forward -n playground deployments/playground-app 5000:5000

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARED_LIB="${SCRIPT_DIR}/../../assets/aap-blocking/lib.sh"
if [ -f "$SHARED_LIB" ]; then
    # shellcheck source=../../assets/aap-blocking/lib.sh
    source "$SHARED_LIB"
else
    readonly AAP_ATTACKER_IP_PREFIX="11.51.100"
    readonly AAP_BENIGN_IP_PREFIX="203.0.113"
fi

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[1;34m'
CYAN='\033[0;36m'
NC='\033[0m'

TARGET="${PLAYGROUND_TARGET:-http://localhost:5000}"
ATTACKER_IP="${ATTACKER_IP:-}"
BENIGN_IP="${BENIGN_IP:-}"
ATTEMPTS=20
INTERVAL=10
TIMEOUT=600
NO_CLEANUP=false
DD_SITE="${DD_SITE:-datadoghq.com}"
case "$DD_SITE" in
    datadoghq.com|us3.datadoghq.com|us5.datadoghq.com|datadoghq.eu|ap1.datadoghq.com|ap2.datadoghq.com|ddog-gov.com|datad0g.com)
        ;;
    *)
        echo "Error: DD_SITE '${DD_SITE}' is not a supported Datadog site." >&2
        echo "Supported sites: datadoghq.com, us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, ddog-gov.com, datad0g.com" >&2
        exit 1
        ;;
esac

random_octet() {
    echo $(( (RANDOM % 254) + 1 ))
}

validate_attacker_ip() {
    local ip="$1"
    local escaped_prefix="${AAP_ATTACKER_IP_PREFIX//./\.}"
    local attacker_re="^${escaped_prefix}\.([1-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-4])$"
    if [[ ! "$ip" =~ $attacker_re ]]; then
        printf '%b\n' "${RED}Error: Attacker IP '${ip}' is outside allowed attacker range (${AAP_ATTACKER_IP_PREFIX}.1-254; RFC 5737 ranges are safeguarded by AAP).${NC}" >&2
        exit 1
    fi
}

validate_rfc5737_benign_ip() {
    local ip="$1"
    local escaped_prefix="${AAP_BENIGN_IP_PREFIX//./\.}"
    local benign_re="^${escaped_prefix}\.([1-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-4])$"
    if [[ ! "$ip" =~ $benign_re ]]; then
        printf '%b\n' "${RED}Error: Benign IP '${ip}' is outside allowed RFC 5737 TEST-NET-3 range (${AAP_BENIGN_IP_PREFIX}.1-254).${NC}" >&2
        exit 1
    fi
}

validate_positive_int() {
    local name="$1"
    local val="$2"
    if [[ ! "$val" =~ ^[1-9][0-9]*$ ]]; then
        printf '%b\n' "${RED}Error: ${name} must be a positive integer (got '${val}').${NC}" >&2
        exit 1
    fi
}

resolve_dd_app_host() {
    local site="$1"
    case "$site" in
        datadoghq.com|datadoghq.eu|ddog-gov.com)
            echo "app.${site}"
            ;;
        app.*)
            echo "$site"
            ;;
        *)
            echo "$site"
            ;;
    esac
}

show_help() {
    cat <<EOF
Usage: $0 [OPTIONS]

Trigger AAP automated IP blocking against playground-app using a synthetic
X-Forwarded-For attacker IP (${AAP_ATTACKER_IP_PREFIX}.0/24 inside 11.0.0.0/8; RFC 5737 is safeguarded by AAP)
and poll until the attacker IP receives HTTP 403 while an RFC 5737 benign IP
(${AAP_BENIGN_IP_PREFIX}.0/24) continues receiving HTTP 200.

OPTIONS:
  -t, --target URL        Target base URL (default: http://localhost:5000)
  --attacker-ip IP        Attacker IP in ${AAP_ATTACKER_IP_PREFIX}.1-254 (default: random)
  --benign-ip IP          Benign IP in ${AAP_BENIGN_IP_PREFIX}.1-254 (default: random)
  --attempts N            Phase 1 scanner requests (default: 20)
  --interval SECONDS      Phase 2 poll interval in seconds (default: 10)
  --timeout SECONDS       Phase 2 max wait time in seconds (default: 600)
  --no-cleanup            Skip best-effort denylist cleanup via Datadog API
  -h, --help              Show this help message

ENVIRONMENT VARIABLES:
  DD_SITE                 Datadog site for links/cleanup (default: datadoghq.com)
  DD_API_KEY              Optional; with DD_APP_KEY, enables denylist cleanup
  DD_APP_KEY              Optional; with DD_API_KEY, enables denylist cleanup
  PLAYGROUND_TARGET       Default for --target
  ATTACKER_IP             Default for --attacker-ip
  BENIGN_IP               Default for --benign-ip

EXAMPLES:
  $0
  $0 --target http://localhost:5000 --attempts 20 --timeout 600
  $0 --attacker-ip ${AAP_ATTACKER_IP_PREFIX}.42 --benign-ip ${AAP_BENIGN_IP_PREFIX}.42 --no-cleanup
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        -t|--target)
            TARGET="${2:?--target requires a value}"
            shift 2
            ;;
        --attacker-ip)
            ATTACKER_IP="${2:?--attacker-ip requires a value}"
            shift 2
            ;;
        --benign-ip)
            BENIGN_IP="${2:?--benign-ip requires a value}"
            shift 2
            ;;
        --attempts)
            ATTEMPTS="${2:?--attempts requires a value}"
            shift 2
            ;;
        --interval)
            INTERVAL="${2:?--interval requires a value}"
            shift 2
            ;;
        --timeout)
            TIMEOUT="${2:?--timeout requires a value}"
            shift 2
            ;;
        --no-cleanup)
            NO_CLEANUP=true
            shift
            ;;
        -h|--help)
            show_help
            exit 0
            ;;
        *)
            echo "Error: Unknown option: $1" >&2
            show_help >&2
            exit 1
            ;;
    esac
done

if ! command -v curl >/dev/null 2>&1; then
    printf '%b\n' "${RED}Error: curl is required.${NC}" >&2
    exit 1
fi

validate_positive_int "--attempts" "$ATTEMPTS"
validate_positive_int "--interval" "$INTERVAL"
validate_positive_int "--timeout" "$TIMEOUT"

if [ -z "$ATTACKER_IP" ]; then
    ATTACKER_IP="${AAP_ATTACKER_IP_PREFIX}.$(random_octet)"
fi
if [ -z "$BENIGN_IP" ]; then
    BENIGN_IP="${AAP_BENIGN_IP_PREFIX}.$(random_octet)"
fi

validate_attacker_ip "$ATTACKER_IP"
validate_rfc5737_benign_ip "$BENIGN_IP"

DD_APP_HOST="$(resolve_dd_app_host "$DD_SITE")"
UNBLOCK_URL="https://${DD_APP_HOST}/security/appsec/investigate/attackers?column=count&fromUser=false&group=ip&ipAttacker=${ATTACKER_IP}&paused=true"
DENYLIST_URL="https://${DD_APP_HOST}/security/appsec/denylist"
SIGNALS_URL="https://${DD_APP_HOST}/security?query=purpose%3Aaab-e2e-test"
TRACES_URL="https://${DD_APP_HOST}/security/appsec/investigate/traces?query=%40appsec.blocked%3Atrue%20%40http.client_ip%3A${ATTACKER_IP}"

printf '%b\n' "${YELLOW}============================================================================${NC}"
printf '%b\n' "${YELLOW}WARNING: Dedicated test org ONLY — NEVER run against org2 or production.${NC}"
printf '%b\n' "${YELLOW}AAP automated blocking writes to the org-wide denylist (2,500 cap/type).${NC}"
printf '%b\n' "${YELLOW}============================================================================${NC}"
echo ""
printf '%b\n' "${CYAN}Target:       ${TARGET}${NC}"
printf '%b\n' "${CYAN}Attacker IP:  ${ATTACKER_IP} (synthetic test range ${AAP_ATTACKER_IP_PREFIX}.0/24)${NC}"
printf '%b\n' "${CYAN}Benign IP:    ${BENIGN_IP} (RFC 5737 TEST-NET-3)${NC}"
printf '%b\n' "${CYAN}Phase 1:      ${ATTEMPTS} scanner requests (1s pause)${NC}"
printf '%b\n' "${CYAN}Phase 2:      Poll every ${INTERVAL}s up to ${TIMEOUT}s${NC}"
echo ""

http_get_status() {
    local ip="$1"
    local ua="$2"
    local code
    code="$(curl -sS -o /dev/null -w "%{http_code}" \
        --connect-timeout 5 \
        --max-time 10 \
        -H "X-Forwarded-For: ${ip}" \
        -A "$ua" \
        "$TARGET" 2>/dev/null || true)"
    if [[ "$code" =~ ^[0-9]{3}$ ]]; then
        printf '%s\n' "$code"
    else
        printf '000\n'
    fi
}

# Echoes "<http_code> <is_appsec_block:true|false>"
http_probe_block() {
    local ip="$1"
    local ua="$2"
    local headers_file body_file code is_block content_type body_lower
    headers_file="$(mktemp)"
    body_file="$(mktemp)"

    code="$(curl -sS -D "$headers_file" -o "$body_file" -w "%{http_code}" \
        --connect-timeout 5 \
        --max-time 10 \
        -H "X-Forwarded-For: ${ip}" \
        -A "$ua" \
        "$TARGET" 2>/dev/null || true)"
    if ! [[ "$code" =~ ^[0-9]{3}$ ]]; then
        code="000"
    fi

    is_block="false"
    if [ "$code" = "403" ]; then
        content_type="$(grep -i '^content-type:' "$headers_file" | tail -n 1 | tr '[:upper:]' '[:lower:]' || true)"
        if [ -z "$content_type" ] || [[ "$content_type" == *"text/html"* ]] || [[ "$content_type" == *"application/json"* ]]; then
            body_lower="$(tr '[:upper:]' '[:lower:]' < "$body_file")"
            local has_title=false has_dd_attr=false
            if [[ "$body_lower" == *"you've been blocked"* ]] || \
               [[ "$body_lower" == *"you&#39;ve been blocked"* ]] || \
               [[ "$body_lower" == *"you&#x27;ve been blocked"* ]] || \
               [[ "$body_lower" == *"you&apos;ve been blocked"* ]]; then
                has_title=true
            fi
            local html_attr_re='security[[:space:]]+provided[[:space:]]+by[[:space:]]+<a[^>]*>[[:space:]]*datadog[[:space:]]*</a>'
            if [[ "$body_lower" == *"security provided by datadog"* ]] || \
               [[ "$body_lower" =~ $html_attr_re ]]; then
                has_dd_attr=true
            fi
            if [ "$has_title" = "true" ] && [ "$has_dd_attr" = "true" ]; then
                is_block="true"
            fi
        fi
    fi

    rm -f "$headers_file" "$body_file"
    printf '%s %s\n' "$code" "$is_block"
}

printf '%b\n' "${BLUE}[Pre-flight] Checking baseline reachability at ${TARGET} for both IPs...${NC}"
preflight_benign="$(http_get_status "$BENIGN_IP" "playground-preflight/1.0")"
if [ "$preflight_benign" = "000" ]; then
    printf '%b\n' "${RED}✗ Cannot reach ${TARGET}.${NC}" >&2
    echo "Hint: Start port-forwarding first:" >&2
    echo "  kubectl port-forward -n playground deployments/playground-app 5000:5000" >&2
    exit 1
fi
if [ "$preflight_benign" != "200" ]; then
    printf '%b\n' "${RED}✗ Pre-flight failed: benign IP ${BENIGN_IP} returned HTTP ${preflight_benign} (expected 200).${NC}" >&2
    exit 1
fi

preflight_attacker="$(http_get_status "$ATTACKER_IP" "playground-preflight/1.0")"
if [ "$preflight_attacker" = "000" ]; then
    printf '%b\n' "${RED}✗ Cannot reach ${TARGET} for attacker IP ${ATTACKER_IP}.${NC}" >&2
    exit 1
fi
if [ "$preflight_attacker" = "403" ]; then
    printf '%b\n' "${RED}✗ Pre-flight failed: attacker IP ${ATTACKER_IP} is already blocked (HTTP 403) before Phase 1.${NC}" >&2
    echo "Pick a different --attacker-ip in ${AAP_ATTACKER_IP_PREFIX}.1-254 or unblock it first:" >&2
    echo "  ${UNBLOCK_URL}" >&2
    exit 1
fi
if [ "$preflight_attacker" != "200" ]; then
    printf '%b\n' "${RED}✗ Pre-flight failed: attacker IP ${ATTACKER_IP} returned HTTP ${preflight_attacker} (expected 200).${NC}" >&2
    exit 1
fi
printf '%b\n' "${GREEN}✓ Baseline verified: attacker (${ATTACKER_IP}) and benign (${BENIGN_IP}) both returned HTTP 200.${NC}"
echo ""

# ----------------------------------------------------------------------------
# Phase 1: Generate security scanner traffic from attacker IP
# ----------------------------------------------------------------------------
printf '%b\n' "${BLUE}[Phase 1] Sending ${ATTEMPTS} security scanner requests from ${ATTACKER_IP}...${NC}"
for i in $(seq 1 "$ATTEMPTS"); do
    status="$(http_get_status "$ATTACKER_IP" "dd-test-scanner-log")"
    printf "  [%2d/%d] X-Forwarded-For: %s | UA: dd-test-scanner-log -> HTTP %s\n" "$i" "$ATTEMPTS" "$ATTACKER_IP" "$status"
    if [ "$i" -lt "$ATTEMPTS" ]; then
        sleep 1
    fi
done
echo ""

# ----------------------------------------------------------------------------
# Phase 2: Poll until attacker=403 and benign=200
# ----------------------------------------------------------------------------
printf '%b\n' "${BLUE}[Phase 2] Polling every ${INTERVAL}s (timeout ${TIMEOUT}s) for automated IP block...${NC}"
printf '%b\n' "${CYAN}Expecting: attacker (${ATTACKER_IP}) -> HTTP 403, benign (${BENIGN_IP}) -> HTTP 200 (typical wait: 1-3 min)${NC}"

start_epoch="$(date +%s)"
blocked=false
plain_403_seen=false

while true; do
    now_epoch="$(date +%s)"
    elapsed=$((now_epoch - start_epoch))

    read -r attacker_status attacker_is_appsec_block <<< "$(http_probe_block "$ATTACKER_IP" "playground-clean-probe/1.0")"
    benign_status="$(http_get_status "$BENIGN_IP" "playground-clean-probe/1.0")"

    printf "  [+%3ds] attacker (%s) -> HTTP %s (appsec_block=%s) | benign (%s) -> HTTP %s\n" \
        "$elapsed" "$ATTACKER_IP" "$attacker_status" "$attacker_is_appsec_block" "$BENIGN_IP" "$benign_status"

    if [ "$attacker_status" = "403" ] && [ "$attacker_is_appsec_block" = "true" ] && [ "$benign_status" = "200" ]; then
        blocked=true
        break
    fi

    if [ "$attacker_status" = "403" ] && [ "$attacker_is_appsec_block" != "true" ]; then
        plain_403_seen=true
        printf '%b\n' "${YELLOW}Warning: Attacker IP ${ATTACKER_IP} returned HTTP 403 without Datadog AppSec block markers (origin/proxy 403 is not treated as an AAP automated block); continuing to poll...${NC}"
    fi

    if [ "$benign_status" = "403" ]; then
        printf '%b\n' "${YELLOW}Warning: Benign IP ${BENIGN_IP} also received HTTP 403 — check whether DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for is set on playground-app.${NC}"
    fi

    if [ "$elapsed" -ge "$TIMEOUT" ]; then
        break
    fi

    remaining=$((TIMEOUT - elapsed))
    sleep_for="$INTERVAL"
    if [ "$remaining" -lt "$sleep_for" ]; then
        sleep_for="$remaining"
    fi
    sleep "$sleep_for"
done

echo ""
if [ "$blocked" != "true" ]; then
    printf '%b\n' "${RED}✗ Timed out after ${TIMEOUT}s waiting for Datadog AppSec block on attacker=${ATTACKER_IP} (403) and benign=${BENIGN_IP} (200).${NC}" >&2
    if [ "$plain_403_seen" = "true" ]; then
        printf '%b\n' "${YELLOW}Note: Observed HTTP 403 without Datadog AppSec block markers; plain origin/proxy 403 responses do not verify AAP automated blocking.${NC}" >&2
    fi
    echo "" >&2
    echo "Troubleshooting checklist:" >&2
    echo "  1. Rule created? Run: ./assets/aap-blocking/create-rule.sh" >&2
    echo "  2. Client IP header extracted? Confirm DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for in deploy/app.yaml" >&2
    echo "  3. Signal created but no denylist entry? Check rule has block_ip action aligned with its case, and IP is not passlisted" >&2
    echo "  4. Denylist entry exists but no 403? Confirm Remote Configuration is enabled for BOTH the org and the API key, and tracer remote_config_enabled is true" >&2
    echo "  5. Denylist full? Default org capacity is 2,500 entries per type" >&2
    echo "" >&2
    echo "Verification links:" >&2
    echo "  Signals:  ${SIGNALS_URL}" >&2
    echo "  Denylist: ${DENYLIST_URL}" >&2
    echo "  Traces:   ${TRACES_URL}" >&2
    exit 1
fi

printf '%b\n' "${GREEN}✓ Automated IP blocking verified! Attacker ${ATTACKER_IP} blocked (HTTP 403) while benign ${BENIGN_IP} allowed (HTTP 200).${NC}"
echo ""
printf '%b\n' "${BLUE}Datadog Verification Links:${NC}"
echo "  1. Security Signals (purpose:aab-e2e-test):"
echo "     ${SIGNALS_URL}"
echo "  2. Denylist / Attacker Unblock (look for 'modified by Automated Protection'):"
echo "     ${UNBLOCK_URL}"
echo "     ${DENYLIST_URL}"
echo "  3. Blocked Traces (@appsec.blocked:true):"
echo "     ${TRACES_URL}"
echo ""

# ----------------------------------------------------------------------------
# Cleanup: best-effort denylist removal if DD_API_KEY + DD_APP_KEY are set
# ----------------------------------------------------------------------------
cleanup_denylist() {
    local expire_epoch payload response http_status
    expire_epoch="$(date +%s)"
    payload=$(cat <<EOF
{
  "data": {
    "type": "ip_with_expiration",
    "meta": {
      "rule_data": "blocked_ips"
    },
    "attributes": {
      "value": "${ATTACKER_IP}",
      "expiration": ${expire_epoch}
    }
  }
}
EOF
)
    response="$(curl -sS -X POST "https://api.${DD_SITE}/api/unstable/remote_config/products/asm/data" \
        -H "DD-API-KEY: ${DD_API_KEY}" \
        -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
        -H "Content-Type: application/json" \
        -d "$payload" \
        -w "\nHTTP_STATUS:%{http_code}" || echo "HTTP_STATUS:000")"

    http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
    if [ "$http_status" -ge 200 ] && [ "$http_status" -lt 300 ]; then
        printf '%b\n' "${GREEN}✓ Best-effort denylist cleanup succeeded for ${ATTACKER_IP} (HTTP ${http_status}).${NC}"
        return 0
    fi

    printf '%b\n' "${YELLOW}Note: Best-effort denylist API cleanup returned HTTP ${http_status} (non-fatal).${NC}"
    return 1
}

if [ "$NO_CLEANUP" = "true" ]; then
    printf '%b\n' "${YELLOW}Skipping denylist cleanup (--no-cleanup). IP ${ATTACKER_IP} will expire automatically in 15-20 minutes (rounded to the next 5-minute boundary).${NC}"
    echo "Manual unblock link: ${UNBLOCK_URL}"
elif [ -n "${DD_API_KEY:-}" ] && [ -n "${DD_APP_KEY:-}" ]; then
    printf '%b\n' "${BLUE}[Cleanup] Attempting best-effort denylist cleanup for ${ATTACKER_IP}...${NC}"
    if ! cleanup_denylist; then
        echo "  Manual unblock link: ${UNBLOCK_URL}"
        echo "  Automatic expiry: 15-20 minutes (rule duration 900s rounded up to the next 5-minute boundary)."
    fi
else
    printf '%b\n' "${YELLOW}[Cleanup] DD_API_KEY/DD_APP_KEY not set — skipping API denylist cleanup.${NC}"
    echo "  Manual unblock link: ${UNBLOCK_URL}"
    echo "  Automatic expiry: 15-20 minutes (rule duration 900s rounded up to the next 5-minute boundary)."
fi

echo ""
echo "To remove the custom detection rule when finished:"
echo "  ./assets/aap-blocking/delete-rule.sh"
