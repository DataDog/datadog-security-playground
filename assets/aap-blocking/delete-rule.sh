#!/usr/bin/env bash

set -euo pipefail

RULE_ID=""
RULE_TAG="purpose:aab-e2e-test"

show_help() {
    cat <<EOF
Usage: $0 [--rule-id <id> | <id>]

Delete the Datadog AAP automated IP blocking detection rule created by
create-rule.sh. If no rule ID is provided, looks up rules matching the rule
name in backend-rule.json or tag 'purpose:aab-e2e-test' and deletes them.
Exits 0 cleanly if no matching rule exists.

OPTIONS:
  --rule-id ID   Delete a specific security monitoring rule ID directly
  -h, --help     Show this help message

REQUIRED ENVIRONMENT VARIABLES:
  DD_API_KEY     Datadog API key
  DD_APP_KEY     Datadog Application key with security_monitoring_rules_read
                 and security_monitoring_rules_write scopes
  DD_SITE        Datadog site (e.g. datadoghq.com, datadoghq.eu)
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --rule-id)
            if [ $# -lt 2 ] || [ -z "$2" ]; then
                echo "Error: --rule-id requires a value." >&2
                exit 1
            fi
            RULE_ID="$2"
            shift 2
            ;;
        -h|--help)
            show_help
            exit 0
            ;;
        -*)
            echo "Error: Unknown option: $1" >&2
            show_help >&2
            exit 1
            ;;
        *)
            if [ -n "$RULE_ID" ]; then
                echo "Error: Multiple rule IDs specified." >&2
                exit 1
            fi
            RULE_ID="$1"
            shift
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
API_BASE="https://api.${DD_SITE}/api/v2/security_monitoring/rules"

delete_single_rule() {
    local id="$1"
    local response http_status body

    response="$(curl -sS -X DELETE "${API_BASE}/${id}" \
        -H "DD-API-KEY: ${DD_API_KEY}" \
        -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
        -w "\nHTTP_STATUS:%{http_code}")"

    http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
    body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

    if [ "$http_status" -eq 200 ] || [ "$http_status" -eq 204 ]; then
        echo "✓ Deleted detection rule (id: ${id})."
        return 0
    elif [ "$http_status" -eq 404 ]; then
        echo "✓ Detection rule (id: ${id}) is already absent (HTTP 404)."
        return 0
    else
        echo "✗ Failed to delete detection rule (id: ${id}, HTTP ${http_status})." >&2
        if [ "$http_status" -eq 403 ]; then
            echo "Hint: Verify DD_APP_KEY has the 'security_monitoring_rules_write' scope." >&2
        fi
        printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
        return 1
    fi
}

find_matching_rule_ids() {
    local rule_name="$1"
    local page=0
    local page_size=100

    while true; do
        local response http_status body count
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
            echo "Hint: DD_APP_KEY must include the 'security_monitoring_rules_read' scope alongside 'security_monitoring_rules_write', or pass --rule-id <id>." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 2
        fi

        if [ "$http_status" -lt 200 ] || [ "$http_status" -ge 300 ]; then
            echo "Error: Failed to list security monitoring rules (HTTP ${http_status})." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 1
        fi

        printf '%s' "$body" | jq -r --arg name "$rule_name" --arg tag "$RULE_TAG" '
            (.data // [])
            | map(select(.name == $name or ((.tags // []) | index($tag) != null)))
            | .[].id
        '

        count="$(printf '%s' "$body" | jq '(.data // []) | length')"
        if [ "$count" -lt "$page_size" ]; then
            return 0
        fi

        page=$((page + 1))
    done
}

if [ -n "$RULE_ID" ]; then
    delete_single_rule "$RULE_ID"
    exit 0
fi

RULE_NAME=""
if [ -f "$RULE_FILE" ]; then
    RULE_NAME="$(jq -r '.name // empty' "$RULE_FILE")"
fi

echo "Looking up rules matching name '${RULE_NAME}' or tag '${RULE_TAG}' on ${DD_SITE}..."
MATCHING_IDS="$(find_matching_rule_ids "$RULE_NAME" | awk '!seen[$0]++')"

if [ -z "$MATCHING_IDS" ]; then
    echo "✓ No matching AAP automated IP blocking rules found — nothing to delete."
    exit 0
fi

while IFS= read -r id; do
    [ -z "$id" ] && continue
    delete_single_rule "$id"
done <<EOF
$MATCHING_IDS
EOF
