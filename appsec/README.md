# AppSec Dogfooding Lab

This lab is designed to test specific features of Datadog App and API Protection in a reproducible way across various setups:

```mermaid
flowchart LR
    U((👤 User))
    DD[(Datadog Backend)]

    subgraph DC["docker compose"]
        TG[Traffic Generator]
        API[Test API]
        AGENT[Datadog Agent]
    end

    style DC fill:none,stroke:#666,stroke-dasharray: 5 5

    U -- "localhost:8080" --> TG
    TG -- "send requests" --> API
    API -- "APM/AppSec (:8126)" --> AGENT
    AGENT -- "Forward" --> DD
```

## Prerequisites

Required tools:
- Docker: [installation instructions](https://docs.docker.com/get-started/get-docker/)
- uv: [installation instructions](https://docs.astral.sh/uv/getting-started/installation/)

## Quick Start

From this `appsec/` directory:

### 1. Set environment variables

Get a Datadog API Key for your organization [here](https://app.datadoghq.com/organization-settings/api-keys).

```bash
export DD_API_KEY="<your_datadog_api_key>"
export DD_SITE="datadoghq.com"   # optional, defaults to datadoghq.com
export DD_ENV="local"            # optional, default to $USER
```

### 2. Start the lab

```bash
uv run start-stack
```

When prompted, choose an implementation of the test API:
- python/fastapi
- go/gin

### 3. Open the UI

The traffic generator should automatically open in your browser otherwise navigate to: [http://localhost:8080](http://localhost:8080/dogfooding)

Then:
1. Expand a scenario.
2. Click `Run scenario`.
3. Review step-by-step execution results.
4. Use the Datadog result link card to inspect findings in Datadog.

## Protection → Automated IP Blocking Scenario

The **Protection → Automated IP Blocking (/health)** scenario verifies Datadog AAP Automated Attacker Blocking end to end using synthetic `X-Forwarded-For` test traffic from `11.51.100.0/24` in a dedicated test org (chosen inside `11.0.0.0/8` to match `random_public_ipv4()`, because AAP safeguards RFC 5737 documentation ranges and refuses to block them) and a benign IP in RFC 5737 TEST-NET-3 (`203.0.113.0/24`).

> **⚠️ Dedicated test org only — NEVER run against `org2` or production orgs.** Automated IP blocking writes to the org-wide denylist (2,500-entry default capacity per type).

### Additional Prerequisites

1. Enable **App and API Protection (AAP)** and **Remote Configuration** on both the **test org** and the **API key**.
2. From this `appsec/` directory, create the custom AAP blocking rule (requires `DD_APP_KEY` with `security_monitoring_rules_read` and `security_monitoring_rules_write` scopes, plus `DD_TEST_ORG_ID` set to your test org's `public_id`):
   ```bash
   export DD_APP_KEY="<your_test_org_app_key>"
   export DD_TEST_ORG_ID="<your_test_org_public_id>"
   ../assets/aap-blocking/create-rule.sh
   ```
3. `appsec/docker-compose.yml` already configures `DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for`, `DD_REMOTE_CONFIGURATION_ENABLED=true`, and 5-second Remote Configuration polling.
4. Click **Run** on **Protection → Automated IP Blocking (/health)** in the UI. The polling step runs asynchronously (typical wait: 1–3 minutes) and marks the step green once the attacker IP receives HTTP `403` while the benign IP receives HTTP `200`.
5. If `DD_API_KEY` and `DD_APP_KEY` are exported when starting the stack, the scenario performs best-effort denylist cleanup automatically; otherwise use the **Unblock IP** link or wait 15–20 minutes for automatic expiry.
6. From this `appsec/` directory, remove the custom detection rule when finished:
   ```bash
   ../assets/aap-blocking/delete-rule.sh
   ```

## Stop the Lab

Press `Ctrl+C` in the terminal where `uv run start-stack` is running.

## Developer Documentation

See `DEVELOPER.md` for architecture details, scenario authoring, and API documentation workflow.
