# AAP Automated IP Blocking Detection Rule

This directory contains the custom Datadog App and API Protection (AAP) detection rule and lifecycle scripts used by both the Lima/Kubernetes scenario (`scenarios/aap-automated-blocking/`) and the AppSec Dogfooding Lab (`appsec/` → **Protection → Automated IP Blocking**).

## ⚠️ Dedicated Test Org Only

- **Use a dedicated test/sandbox Datadog org only — NEVER run against `org2` or production orgs.**
- Automated IP blocking writes entries to your organization's **org-wide denylist** (default capacity: **2,500 entries per type**).
- The rule uses a short **15-minute** (`900` seconds) block duration (never `0` / permanent). Attacker IPs use `11.51.100.0/24` as synthetic `X-Forwarded-For` test traffic in a dedicated test org (chosen inside `11.0.0.0/8` to match `random_public_ipv4()` in `appsec/`, because AAP safeguards all RFC 5737 documentation ranges and refuses to block them); benign IPs stay in RFC 5737 TEST-NET-3 (`203.0.113.0/24`).

## Prerequisites

Export these environment variables targeting your dedicated test org:

```bash
export DD_SITE=datadoghq.com
export DD_API_KEY=<your test org API key>
export DD_APP_KEY=<your test org application key>
export DD_TEST_ORG_ID=<your test org public_id>
```

Required `DD_APP_KEY` scopes:
- `security_monitoring_rules_read` (used by `create-rule.sh` and `delete-rule.sh` for idempotent lookup)
- `security_monitoring_rules_write` (used to create, update, and delete the rule)

Additional org requirements for automated blocking to take effect:
- **App and API Protection (AAP)** enabled for the org
- **Remote Configuration** enabled for both the **organization** and the **API key** used by the Datadog Agent

## Rule Configuration (`backend-rule.json`)

- **Name**: `[AAB test] Playground automated IP blocking`
- **Tag**: `purpose:aab-e2e-test`
- **Query**: `service:(playground-app OR appsec-dogfooding-api-*) @appsec.category:attack_attempt @appsec.type:security_scanner @http.client_ip:11.51.100.*` (scoped to `11.51.100.0/24` synthetic `X-Forwarded-For` test traffic in a dedicated test org — chosen inside `11.0.0.0/8` to match `random_public_ipv4()` in `appsec/`, because AAP safeguards RFC 5737 documentation ranges and refuses to block them)
- **Grouping**: `@http.client_ip`
- **Trigger**: `a > 5` within a 60-second evaluation window
- **Action**: `block_ip` with `duration: 900` (15 minutes; Datadog rounds expiration up to the next 5-minute boundary, so effective expiry is 15–20 minutes)
- **Case/Action Alignment**: Single case with an explicit `actions` array so `cases` and `block_ip` actions stay aligned (mismatched case/action definitions produce signals without writing denylist entries).

## Usage

### Create or Update the Rule (Idempotent)

```bash
./assets/aap-blocking/create-rule.sh
```

Before mutating anything, both `create-rule.sh` and `delete-rule.sh` query `GET /api/v2/current_user` and fail closed unless the authenticated `relationships.org` entry matches `DD_TEST_ORG_ID` (or `--test-org-id <public_id>`) and is not a shared/production org such as `org2`. `create-rule.sh` also validates `backend-rule.json` (`11.51.100.*` attacker IP scope and exact `900`s block duration). If a rule with the same name or tag `purpose:aab-e2e-test` already exists, `create-rule.sh` updates it in place via `PUT /api/v2/security_monitoring/rules/<id>`. To leave an existing rule untouched:

```bash
./assets/aap-blocking/create-rule.sh --skip-if-exists
```

### Delete the Rule (Cleanup)

```bash
./assets/aap-blocking/delete-rule.sh
```

Or delete a specific rule ID directly:

```bash
./assets/aap-blocking/delete-rule.sh --rule-id <rule-id>
```

`delete-rule.sh` exits `0` cleanly if the rule is already absent.
