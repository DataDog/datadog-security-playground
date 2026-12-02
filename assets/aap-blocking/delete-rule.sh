#!/usr/bin/env bash

set -euo pipefail

RULE_ID=""
TEST_ORG_ID="${DD_TEST_ORG_ID:-}"

show_help() {
    cat <<EOF
Usage: $0 [--test-org-id <public_id>] [--rule-id <id> | <id>]

Delete the Datadog AAP automated IP blocking detection rule created by
create-rule.sh. If no rule ID is provided, looks up rules matching the rule
name in backend-rule.json or tag 'purpose:aab-e2e-test' and deletes them.
Exits 0 cleanly if no matching rule exists.

OPTIONS:
  --test-org-id PUBLIC_ID  Expected Datadog test org public_id (defaults to DD_TEST_ORG_ID)
  --rule-id ID             Delete a specific security monitoring rule ID directly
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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

require_common_env
verify_test_org "$TEST_ORG_ID"

RULE_FILE="$SCRIPT_DIR/backend-rule.json"

delete_single_rule() {
    local id="$1"
    local response http_status body

    response="$(curl -sS -X DELETE "${RULES_API_BASE}/${id}" \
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

if [ -n "$RULE_ID" ]; then
    delete_single_rule "$RULE_ID"
    exit 0
fi

RULE_NAME=""
if [ -f "$RULE_FILE" ]; then
    RULE_NAME="$(jq -r '.name // empty' "$RULE_FILE")"
fi

echo "Looking up rules matching name '${RULE_NAME}' or tag '${RULE_TAG}' on ${DD_SITE}..."
MATCHING_IDS="$(find_matching_rule_ids "$RULE_NAME" ", or pass --rule-id <id>")"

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
