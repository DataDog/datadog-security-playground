#!/usr/bin/env bash
# Shared helpers for assets/aap-blocking/{create-rule.sh,delete-rule.sh}.

RULE_TAG="purpose:aab-e2e-test"

require_common_env() {
    local cmd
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

    DD_API_BASE_URL="${DD_API_BASE_URL:-https://api.${DD_SITE}}"
    DD_API_BASE_URL="${DD_API_BASE_URL%/}"
    RULES_API_BASE="${DD_API_BASE_URL}/api/v2/security_monitoring/rules"
}

validate_rule_payload() {
    local rule_file="$1"
    if ! jq -e '
        (.queries | type == "array" and length > 0) and
        ([.queries[] | (.query | type == "string" and contains("@http.client_ip:198.51.100.*"))] | all) and
        (.cases | type == "array" and length > 0) and
        ([.cases[] |
          (.actions | type == "array" and length > 0) and
          any(.actions[]; .type == "block_ip") and
          ([.actions[] | select(.type == "block_ip") | (.options.duration | type == "number" and . == 900)] | all)
        ] | all)
    ' "$rule_file" >/dev/null; then
        echo "Error: ${rule_file} failed validation: every query must scope @http.client_ip:198.51.100.*, and every case must define block_ip actions with duration == 900." >&2
        exit 1
    fi
}

verify_test_org() {
    local allow_unverified="${1:-false}"
    local org_url="${DD_API_BASE_URL}/api/v1/org"
    local response http_status body org_entries

    response="$(curl -sS -G "$org_url" \
        -H "DD-API-KEY: ${DD_API_KEY}" \
        -H "DD-APPLICATION-KEY: ${DD_APP_KEY}" \
        -w "\nHTTP_STATUS:%{http_code}" || printf '\nHTTP_STATUS:000')"

    http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
    body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

    if ! [[ "$http_status" =~ ^[0-9]{3}$ ]] || [ "$http_status" -lt 200 ] || [ "$http_status" -ge 300 ]; then
        if [ "$allow_unverified" = "true" ]; then
            echo "Warning: Could not verify target org via GET /api/v1/org (HTTP ${http_status:-000}); continuing due to --allow-unverified-org." >&2
            return 0
        fi
        echo "Error: Could not verify target Datadog org via GET /api/v1/org (HTTP ${http_status:-000})." >&2
        echo "Refusing to mutate rules without verifying this is a dedicated test org (never org2/prod)." >&2
        echo "Ensure DD_APP_KEY can read org metadata, or pass --allow-unverified-org only if you have independently confirmed the target org." >&2
        return 1
    fi

    org_entries="$(printf '%s' "$body" | jq -r '
        if (.orgs | type == "array" and length > 0) then
            .orgs[] | "\(.name // "")\t\(.public_id // "")"
        elif (.org | type == "object") then
            "\(.org.name // "")\t\(.org.public_id // "")"
        else
            empty
        end
    ' 2>/dev/null || true)"

    if [ -z "$org_entries" ]; then
        if [ "$allow_unverified" = "true" ]; then
            echo "Warning: GET /api/v1/org returned no org metadata; continuing due to --allow-unverified-org." >&2
            return 0
        fi
        echo "Error: GET /api/v1/org returned no recognizable org metadata; refusing to mutate rules." >&2
        return 1
    fi

    local org_name public_id lower_name
    while IFS=$'\t' read -r org_name public_id; do
        [ -z "$org_name" ] && [ -z "$public_id" ] && continue
        echo "Target Datadog org: ${org_name:-<unnamed>} (public_id: ${public_id:-unknown}, site: ${DD_SITE})"
        lower_name="$(printf '%s' "$org_name" | tr '[:upper:]' '[:lower:]')"
        if [[ "$lower_name" =~ (^|[^a-z0-9])(org2|org-2|production|prod)([^a-z0-9]|$) ]] || \
           [[ "$lower_name" == "datadog" ]] || \
           [[ "$lower_name" == "datadog inc" ]] || \
           [[ "$lower_name" == "datadog inc." ]]; then
            echo "Error: Refusing to run against shared/production org '${org_name}' (public_id: ${public_id:-unknown})." >&2
            echo "AAP automated IP blocking must only be configured in a dedicated test/sandbox org." >&2
            return 1
        fi
    done <<EOF
$org_entries
EOF
    return 0
}

find_matching_rule_ids() {
    local rule_name="$1"
    local scope_hint_extra="${2:-}"
    local page=0
    local page_size="${DD_RULES_PAGE_SIZE:-100}"
    local raw_ids=""

    while true; do
        local response http_status body page_ids count
        response="$(curl -sS -G "$RULES_API_BASE" \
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
            echo "Hint: DD_APP_KEY must include the 'security_monitoring_rules_read' scope alongside 'security_monitoring_rules_write'${scope_hint_extra}." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 2
        fi

        if [ "$http_status" -lt 200 ] || [ "$http_status" -ge 300 ]; then
            echo "Error: Failed to list security monitoring rules (HTTP ${http_status})." >&2
            printf '%s\n' "$body" | jq '.' 2>/dev/null >&2 || printf '%s\n' "$body" >&2
            return 1
        fi

        page_ids="$(printf '%s' "$body" | jq -r --arg name "$rule_name" --arg tag "$RULE_TAG" '
            (.data // [])
            | map(select(
                ($name != "" and .name == $name) or
                ((.tags // []) | index($tag) != null)
              ))
            | .[].id
        ')"

        if [ -n "$page_ids" ]; then
            if [ -n "$raw_ids" ]; then
                raw_ids="${raw_ids}
${page_ids}"
            else
                raw_ids="$page_ids"
            fi
        fi

        count="$(printf '%s' "$body" | jq '(.data // []) | length')"
        if [ "$count" -lt "$page_size" ] || [ "$count" -eq 0 ]; then
            break
        fi

        page=$((page + 1))
    done

    if [ -n "$raw_ids" ]; then
        printf '%b\n' "$raw_ids" | awk 'NF && !seen[$0]++'
    fi
}
