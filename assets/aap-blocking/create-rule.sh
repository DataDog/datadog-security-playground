#!/usr/bin/env bash

set -euo pipefail

SKIP_IF_EXISTS=false
RULE_TAG="purpose:aab-e2e-test"

show_help() {
    cat <<EOF
Usage: $0 [OPTIONS]

Create or update the Datadog AAP automated IP blocking detection rule from
backend-rule.json. Idempotent: updates an existing matching rule in place
unless --skip-if-exists is provided.

OPTIONS:
  --skip-if-exists   Do not update if a matching rule already exists (exit 0)
  -h, --help         Show this help message

REQUIRED ENVIRONMENT VARIABLES:
  DD_API_KEY         Datadog API key (dedicated test org only; NEVER org2)
  DD_APP_KEY         Datadog Application key with security_monitoring_rules_read
                     and security_monitoring_rules_write scopes
  DD_SITE            Datadog site (e.g. datadoghq.com, datadoghq.eu)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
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

for cmd in curl jq; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "Error: Required command '$cmd' is not installed." >&2
        exit 1
    fi
done

if [ -z "${DD_API_KEY:-}" ]; then
    echo "Error: DD_API_KEY environment variable is not set." >&2
    exit 1
fi

if [ -z "${DD_APP_KEY:-}" ]; then
    echo "Error: DD_APP_KEY environment variable is not set." >&2
    exit 1
fi

if [ -z "${DD_SITE:-}" ]; then
    echo "Error: DD_SITE environment variable is not set." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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

# Local schema safety check before calling Datadog API
if ! jq -e '
    (.cases | type == "array" and length > 0) and
    ([.cases[] | (.actions | type == "array" and length > 0) and
      any(.actions[]; .type == "block_ip" and (.options.duration | type == "number" and . > 0))
    ] | all)
' "$RULE_FILE" >/dev/null; then
    echo "Error: $RULE_FILE failed validation: every case must define a block_ip action with numeric duration > 0 (never permanent)." >&2
    exit 1
fi

RULE_NAME="$(jq -r '.name' "$RULE_FILE")"
API_BASE="https://api.${DD_SITE}/api/v2/security_monitoring/rules"

find_existing_rule_id() {
    local page=0
    local page_size=100

    while true; do
        local response http_status body match_id count
        response="$(curl -sS -G "$API_BASE" \
            --data-urlencode "query=type:application_security" \
            --data-urlencode "page[size]=${page_size}" \
            --data-urlencode "page[number]=${page}" \
            -H "DD-API-KEY: ${DD_API_KEY}" \
            -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
            -w "\nHTTP_STATUS:%{http_code}")"

        http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
        body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

        if [ "$http_status" -eq 403 ]; then
            echo "Error: Listing security monitoring rules returned HTTP 403." >&2
            echo "Hint: DD_APP_KEY must include the 'security_monitoring_rules_read' scope alongside 'security_monitoring_rules_write'." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 2
        fi

        if [ "$http_status" -lt 200 ] || [ "$http_status" -ge 300 ]; then
            echo "Error: Failed to list security monitoring rules (HTTP ${http_status})." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 1
        fi

        match_id="$(printf '%s' "$body" | jq -r --arg name "$RULE_NAME" --arg tag "$RULE_TAG" '
            (.data // [])
            | map(select(.name == $name or ((.tags // []) | index($tag) != null)))
            | .[0].id // empty
        ')"

        if [ -n "$match_id" ]; then
            printf '%s\n' "$match_id"
            return 0
        fi

        count="$(printf '%s' "$body" | jq '(.data // []) | length')"
        if [ "$count" -lt "$page_size" ]; then
            return 0
        fi

        page=$((page + 1))
    done
}

echo "Checking for existing rule matching name '${RULE_NAME}' or tag '${RULE_TAG}'..."
EXISTING_ID="$(find_existing_rule_id)"

if [ -n "$EXISTING_ID" ]; then
    if [ "$SKIP_IF_EXISTS" = "true" ]; then
        echo "✓ Matching rule already exists (id: ${EXISTING_ID}); skipping update (--skip-if-exists)."
        exit 0
    fi

    echo "Updating existing detection rule (id: ${EXISTING_ID}) from ${RULE_FILE}..."
    update_payload="$(jq 'del(.type)' "$RULE_FILE")"
    response="$(curl -sS -X PUT "${API_BASE}/${EXISTING_ID}" \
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
response="$(curl -sS -X POST "$API_BASE" \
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
