#!/usr/bin/env bash

set -euo pipefail

SKIP_IF_EXISTS=false
TEST_ORG_ID="${DD_TEST_ORG_ID:-}"

show_help() {
    cat <<EOF
Usage: $0 [OPTIONS]

Create or update the Datadog AAP automated IP blocking detection rule from
backend-rule.json. Idempotent: updates an existing matching rule in place
unless --skip-if-exists is provided.

OPTIONS:
  --test-org-id PUBLIC_ID  Expected Datadog test org public_id (defaults to DD_TEST_ORG_ID)
  --skip-if-exists         Do not update if a matching rule already exists (exit 0)
  -h, --help               Show this help message

REQUIRED ENVIRONMENT VARIABLES:
  DD_API_KEY               Datadog API key (dedicated test org only; NEVER org2)
  DD_APP_KEY               Datadog Application key with security_monitoring_rules_read
                           and security_monitoring_rules_write scopes
  DD_SITE                  Datadog site (e.g. datadoghq.com, datadoghq.eu)
  DD_TEST_ORG_ID           Expected test org public_id (verified via GET /api/v1/org;
                           can also be passed via --test-org-id)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --test-org-id)
            if [ $# -lt 2 ] || [ -z "$2" ]; then
                echo "Error: --test-org-id requires a value." >&2
                exit 1
            fi
            TEST_ORG_ID="$2"
            shift 2
            ;;
        --skip-if-exists)
            SKIP_IF_EXISTS=true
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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

require_common_env

RULE_FILE="$SCRIPT_DIR/backend-rule.json"
if [ ! -f "$RULE_FILE" ]; then
    echo "Error: backend-rule.json not found at $RULE_FILE" >&2
    exit 1
fi

echo "============================================================================"
echo "WARNING: Dedicated test org only — NEVER run this against org2 or production."
echo "AAP automated IP blocking writes to the org-wide denylist (default capacity:"
echo "2,500 entries per type). Target site: ${DD_SITE}"
echo "============================================================================"

validate_rule_payload "$RULE_FILE"
verify_test_org "$TEST_ORG_ID"

RULE_NAME="$(jq -r '.name' "$RULE_FILE")"

echo "Checking for existing rule matching name '${RULE_NAME}' or tag '${RULE_TAG}'..."
EXISTING_ID="$(find_matching_rule_ids "$RULE_NAME" | head -n 1)"

if [ -n "$EXISTING_ID" ]; then
    if [ "$SKIP_IF_EXISTS" = "true" ]; then
        echo "✓ Matching rule already exists (id: ${EXISTING_ID}); skipping update (--skip-if-exists)."
        exit 0
    fi

    echo "Updating existing detection rule (id: ${EXISTING_ID}) from ${RULE_FILE}..."
    update_payload="$(jq 'del(.type)' "$RULE_FILE")"
    response="$(curl -sS -X PUT "${RULES_API_BASE}/${EXISTING_ID}" \
        -H "DD-API-KEY: ${DD_API_KEY}" \
        -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
        -H "Content-Type: application/json" \
        -d "$update_payload" \
        -w "\nHTTP_STATUS:%{http_code}")"

    http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
    response_body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

    if [ "$http_status" -ge 200 ] && [ "$http_status" -lt 300 ]; then
        rule_id="$(printf '%s' "$response_body" | jq -r '.id // empty' 2>/dev/null || true)"
        echo "✓ Detection rule updated successfully (id: ${rule_id:-$EXISTING_ID})."
        printf '%s\n' "$response_body" | jq '{id, name, isEnabled, tags, cases}' 2>/dev/null || printf '%s\n' "$response_body"
        exit 0
    else
        echo "✗ Failed to update detection rule (HTTP ${http_status})." >&2
        if [ "$http_status" -eq 403 ]; then
            echo "Hint: Verify DD_APP_KEY has the 'security_monitoring_rules_write' scope." >&2
        fi
        printf '%s\n' "$response_body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$response_body" >&2
        exit 1
    fi
fi

echo "Creating detection rule from ${RULE_FILE}..."
response="$(curl -sS -X POST "$RULES_API_BASE" \
    -H "DD-API-KEY: ${DD_API_KEY}" \
    -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
    -H "Content-Type: application/json" \
    -d @"$RULE_FILE" \
    -w "\nHTTP_STATUS:%{http_code}")"

http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
response_body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

if [ "$http_status" -eq 200 ] || [ "$http_status" -eq 201 ]; then
    rule_id="$(printf '%s' "$response_body" | jq -r '.id // empty' 2>/dev/null || true)"
    echo "✓ Detection rule created successfully (id: ${rule_id:-unknown})."
    printf '%s\n' "$response_body" | jq '{id, name, isEnabled, tags, cases}' 2>/dev/null || printf '%s\n' "$response_body"
else
    echo "✗ Failed to create detection rule (HTTP ${http_status})." >&2
    if [ "$http_status" -eq 403 ]; then
        echo "Hint: Verify DD_APP_KEY has the 'security_monitoring_rules_write' scope." >&2
    fi
    printf '%s\n' "$response_body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$response_body" >&2
    exit 1
fi
