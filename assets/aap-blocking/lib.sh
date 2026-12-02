#!/usr/bin/env bash
# Shared helpers for assets/aap-blocking/{create-rule.sh,delete-rule.sh}.

RULE_TAG="purpose:aab-e2e-test"
# Attacker IPs use 11.51.100.0/24 for synthetic X-Forwarded-For test traffic
# in a dedicated test org (inside 11.0.0.0/8 to match random_public_ipv4()
# in appsec/, because AAP safeguards RFC 5737 documentation ranges).
# Benign IPs stay in RFC 5737 TEST-NET-3 (203.0.113.0/24).
readonly AAP_ATTACKER_IP_PREFIX="11.51.100"
readonly AAP_BENIGN_IP_PREFIX="203.0.113"
DD_AUTH_HEADERS=()

is_supported_dd_site() {
    case "$1" in
        datadoghq.com|us3.datadoghq.com|us5.datadoghq.com|datadoghq.eu|ap1.datadoghq.com|ap2.datadoghq.com|ddog-gov.com|datad0g.com)
            return 0
            ;;
        *)
            return 1
            ;;
    esac
}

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

    if ! is_supported_dd_site "$DD_SITE"; then
        echo "Error: DD_SITE '${DD_SITE}' is not a supported Datadog site." >&2
        echo "Supported sites: datadoghq.com, us3.datadoghq.com, us5.datadoghq.com, datadoghq.eu, ap1.datadoghq.com, ap2.datadoghq.com, ddog-gov.com, datad0g.com" >&2
        exit 1
    fi

    if [ -n "${DD_API_BASE_URL:-}" ]; then
        if ! [[ "$DD_API_BASE_URL" =~ ^http://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]+)?(/.*)?$ ]]; then
            echo "Error: DD_API_BASE_URL is restricted to loopback URLs (http://127.0.0.1, http://localhost, http://[::1]) for local testing." >&2
            exit 1
        fi
        # Keep the loopback test seam credential-free: never forward API/App keys.
        DD_AUTH_HEADERS=()
    else
        DD_API_BASE_URL="https://api.${DD_SITE}"
        DD_AUTH_HEADERS=(
            -H "DD-API-KEY: ${DD_API_KEY}"
            -H "DD-APPLICATION-KEY: ${DD_APP_KEY}"
        )
    fi

    DD_API_BASE_URL="${DD_API_BASE_URL%/}"
    RULES_API_BASE="${DD_API_BASE_URL}/api/v2/security_monitoring/rules"
}

validate_rule_payload() {
    local rule_file="$1"
    local ip_scope="@http.client_ip:${AAP_ATTACKER_IP_PREFIX}.*"
    if ! jq -e --arg ip_scope "$ip_scope" '
        (.queries | type == "array" and length > 0) and
        ([.queries[] | (.query | type == "string" and contains($ip_scope))] | all) and
        (.cases | type == "array" and length > 0) and
        ([.cases[] |
          (.actions | type == "array" and length > 0) and
          any(.actions[]; .type == "block_ip") and
          ([.actions[] | select(.type == "block_ip") | (.options.duration | type == "number" and . == 900)] | all)
        ] | all)
    ' "$rule_file" >/dev/null; then
        echo "Error: ${rule_file} failed validation: every query must scope ${ip_scope}, and every case must define block_ip actions with duration == 900." >&2
        exit 1
    fi
}

verify_test_org() {
    local expected_org_id="${1:-}"
    if [ -z "$expected_org_id" ]; then
        echo "Error: Target test org public ID is required." >&2
        echo "Export DD_TEST_ORG_ID=<your-test-org-public-id> or pass --test-org-id <public_id>." >&2
        echo "Refusing to mutate rules without an explicit allowlisted test org ID." >&2
        return 1
    fi

    local user_url="${DD_API_BASE_URL}/api/v2/current_user"
    local response http_status body org_id matched_org attr_public_id org_name effective_id lower_name

    response="$(curl -sS -G "$user_url" \
        ${DD_AUTH_HEADERS[@]+"${DD_AUTH_HEADERS[@]}"} \
        -w "\nHTTP_STATUS:%{http_code}" || printf '\nHTTP_STATUS:000')"

    http_status="$(printf '%s\n' "$response" | sed -n 's/^HTTP_STATUS://p' | tail -n 1)"
    body="$(printf '%s\n' "$response" | sed '/^HTTP_STATUS:/d')"

    if ! [[ "$http_status" =~ ^[0-9]{3}$ ]] || [ "$http_status" -lt 200 ] || [ "$http_status" -ge 300 ]; then
        echo "Error: Could not verify target Datadog org via GET /api/v2/current_user (HTTP ${http_status:-000})." >&2
        echo "Failing closed: refusing to mutate rules without verifying authenticated org matches DD_TEST_ORG_ID." >&2
        return 1
    fi

    org_id="$(printf '%s' "$body" | jq -r '.data.relationships.org.data.id // empty' 2>/dev/null || true)"
    if [ -z "$org_id" ]; then
        echo "Error: GET /api/v2/current_user did not return data.relationships.org.data.id; failing closed." >&2
        return 1
    fi

    matched_org="$(printf '%s' "$body" | jq -c --arg oid "$org_id" '
        ([(.included // [])[] | select(.type == "orgs" and .id == $oid)] | first) // empty
    ' 2>/dev/null || true)"
    if [ -z "$matched_org" ]; then
        echo "Error: GET /api/v2/current_user did not include a matching org entry for id '${org_id}'; failing closed." >&2
        return 1
    fi

    attr_public_id="$(printf '%s' "$matched_org" | jq -r '.attributes.public_id // empty' 2>/dev/null || true)"
    org_name="$(printf '%s' "$matched_org" | jq -r '.attributes.name // empty' 2>/dev/null || true)"

    if [ -z "$(printf '%s' "$org_name" | tr -d '[:space:]')" ]; then
        echo "Error: GET /api/v2/current_user returned an empty org name for id '${org_id}'; failing closed." >&2
        return 1
    fi

    effective_id="${attr_public_id:-$org_id}"

    lower_name="$(printf '%s' "$org_name" | tr '[:upper:]' '[:lower:]')"
    if [[ "$lower_name" =~ (^|[^a-z0-9])(org2|org-2|production|prod)([^a-z0-9]|$) ]] || \
       [[ "$lower_name" == "datadog" ]] || \
       [[ "$lower_name" == "datadog inc" ]] || \
       [[ "$lower_name" == "datadog inc." ]]; then
        echo "Error: Refusing to run against shared/production org '${org_name}' (org: ${effective_id})." >&2
        echo "AAP automated IP blocking must only be configured in a dedicated test/sandbox org." >&2
        return 1
    fi

    if [ "$org_id" != "$expected_org_id" ] && [ "$effective_id" != "$expected_org_id" ]; then
        echo "Error: Authenticated org '${effective_id}' (id: '${org_id}', name: '${org_name:-<unnamed>}') does not match expected DD_TEST_ORG_ID '${expected_org_id}'." >&2
        echo "Failing closed: refusing to mutate rules in an unexpected org." >&2
        return 1
    fi

    echo "Target Datadog org verified: ${org_name:-<unnamed>} (org: ${effective_id}, site: ${DD_SITE})"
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
            ${DD_AUTH_HEADERS[@]+"${DD_AUTH_HEADERS[@]}"} \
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
