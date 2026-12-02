# AAP Automated IP Blocking

## Abstract

This scenario validates Datadog App and API Protection (AAP) **Automated Attacker Blocking** end to end against `playground-app` running in Lima/Colima or Kubernetes:

1. **Phase 1 (Trigger)**: Sends security scanner traffic (`User-Agent: dd-test-scanner-log`) with a synthetic `X-Forwarded-For` attacker IP in `11.51.100.0/24` (chosen inside `11.0.0.0/8` to match `random_public_ipv4()` in `appsec/`, because AAP safeguards RFC 5737 documentation ranges and refuses to block them).
2. **Phase 2 (Verify)**: Polls with clean requests (no scanner UA) until the attacker IP receives `HTTP 403` while an independent RFC 5737 benign IP (`203.0.113.0/24`) continues receiving `HTTP 200`.
3. **Links & Cleanup**: Prints Datadog verification links and performs best-effort denylist cleanup when `DD_API_KEY` and `DD_APP_KEY` are set.

## ⚠️ Dedicated Test Org Only

- **NEVER run this scenario against `org2` or production Datadog orgs.**
- Automated IP blocking writes entries to the org-wide denylist (default capacity: **2,500 entries per type**).
- The script strictly enforces `11.51.100.1-254` for synthetic `X-Forwarded-For` attacker test traffic in a dedicated test org (chosen inside `11.0.0.0/8` to match `random_public_ipv4()` in `appsec/`, since AAP safeguards RFC 5737 ranges) and RFC 5737 TEST-NET-3 (`203.0.113.1-254`) for the benign IP, and the rule uses a short 15-minute (`900`s) duration.

## Prerequisites

1. A dedicated test org with **App and API Protection (AAP)** enabled and **Remote Configuration** enabled for **both the org and the API key**.
2. `deploy/app.yaml` deployed with `DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for` and `DD_REMOTE_CONFIG_POLL_INTERVAL_SECONDS=5`, and the Datadog Agent deployed with `DD_REMOTE_CONFIGURATION_REFRESH_INTERVAL=5s`.
3. Create the custom AAP blocking rule:
   ```bash
   export DD_SITE=datadoghq.com
   export DD_API_KEY=<test org API key>
   export DD_APP_KEY=<test org App key with security_monitoring_rules_read + security_monitoring_rules_write>
   export DD_TEST_ORG_ID=<test org public_id>
   ./assets/aap-blocking/create-rule.sh
   ```
4. Port-forward `playground-app`:
   ```bash
   kubectl port-forward -n playground deployments/playground-app 5000:5000
   ```

## How to Run

```bash
./scenarios/aap-automated-blocking/detonate.sh
```

### Options

| Flag | Description |
|------|-------------|
| `-t, --target URL` | Target URL (default: `http://localhost:5000`) |
| `--attacker-ip IP` | Attacker IP in `11.51.100.1-254` (default: random) |
| `--benign-ip IP` | Benign IP in `203.0.113.1-254` (default: random) |
| `--attempts N` | Phase 1 scanner requests (default: `20`) |
| `--interval SECONDS` | Phase 2 poll interval (default: `10`) |
| `--timeout SECONDS` | Phase 2 max wait (default: `600`) |
| `--no-cleanup` | Skip best-effort denylist cleanup via API |

## Verification

1. **Security Signals**: Search `purpose:aab-e2e-test` in Datadog Security Signals.
2. **Denylist**: Open the printed attacker/denylist URL and verify the entry shows **modified by Automated Protection**.
3. **Blocked Traces**: Search `@appsec.blocked:true` in AAP Traces.

## Troubleshooting

| Symptom | Likely Cause & Fix |
|---------|--------------------|
| Traces show pod/node IP instead of `11.51.100.x` (or benign IP gets blocked too) | `DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for` is missing or not applied on `playground-app`. Re-apply `deploy/app.yaml` and restart the pod. |
| Security signal fires, but no denylist entry is created | Rule is missing a `block_ip` action, has a case/action mismatch, or the IP is in a passlist. Re-run `./assets/aap-blocking/create-rule.sh`. |
| IP appears in the denylist, but requests still return `HTTP 200` | Remote Configuration is disabled for the org or the API key, or tracer telemetry shows `remote_config_enabled: False`. Enable Remote Config on both the org and API key and restart the agent/pod. |
| Denylist updates rejected or capacity warning | Org-wide denylist reached the default 2,500-entry capacity per type. Remove stale entries from the denylist. |

## Cleanup

- If `DD_API_KEY` and `DD_APP_KEY` are exported, `detonate.sh` performs best-effort denylist cleanup automatically. Otherwise, use the printed unblock link or wait **15–20 minutes** for automatic expiration (900s rounded up to the next 5-minute boundary).
- Remove the custom detection rule when done:
  ```bash
  ./assets/aap-blocking/delete-rule.sh
  ```
