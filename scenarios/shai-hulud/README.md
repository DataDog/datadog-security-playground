# Shai-Hulud Simulation - npm Supply Chain Worm

## Abstract

This educational security simulation reproduces the host-level behavior of the **Shai-Hulud npm worm** (1.0, September 2025; 2.0, November 2025), a self-replicating supply chain attack. A developer or CI job installs a compromised dependency. The package's install script then steals credentials, exfiltrates them, plants persistence in the victim's repositories, and republishes itself into the victim's own packages.

The simulation shows how Datadog Workload Protection detects each stage from runtime behavior, correlates them into one supply chain signal, and attributes every event to the package that caused it.

**⚠️ Important**: This is a harmless simulation. It reads only fake credentials baked into the image, runs a stub in place of TruffleHog, posts fake data to `example.com`, and stops propagation at `npm publish --dry-run` against a closed local port. The 2.0 destructive fallback (wiping `$HOME` when no tokens are found) is not simulated.

## Attack Scenario Details

### Initial Access
Installing `@playground-sim/shai-hulud-demo` runs its `preinstall` hook (`node setup_bun.js`), like Shai-Hulud 2.0. The payload runs as soon as the package is installed, before anything imports it.

### Attack Flow

| Stage | Real worm | Simulation |
|---|---|---|
| 0. Dropper | `setup_bun.js` installs Bun and runs `bun_environment.js` | `setup_bun.js` writes `bun_environment.js` into `node_modules` and runs it with node |
| 1. Recon | Harvests `GITHUB_TOKEN`, `NPM_TOKEN`, `AWS_*` from the environment | Same, from fake env vars |
| 2. Credential files | Reads `.npmrc`, GitHub, AWS, GCP, SSH, and Docker credentials | `find ~ -name .npmrc`, then reads the fake credential files |
| 3. Secret scanning | Downloads and runs `trufflehog filesystem ~ --json` | Runs a stub `trufflehog` script |
| 4. Cloud metadata | Queries AWS/GCP/Azure instance metadata | `curl` to AWS IMDS `security-credentials` (times out off-cloud) |
| 5. Exfiltration | 1.0: POST to webhook.site; 2.0: double-base64 `data.json` in a public GitHub repo | `curl -d @data.json` (double base64) to `example.com` |
| 6. Persistence | Writes `.github/workflows/shai-hulud-workflow.yml` / a self-hosted runner workflow | Writes the workflow file into the victim project |
| 7. Propagation | `npm whoami`, then trojanizes and republishes the maintainer's packages | `npm whoami` and `npm publish --dry-run` to `127.0.0.1:9` |

### Expected Detections

| Stage | Workload Protection agent rules |
|---|---|
| 0 | `hash_node_modules_package_install` (content pack, hashes the dropped payload) |
| 2 | `find_credentials`, `bulk_credential_harvesting` |
| 3 | `trufflehog_executed`, `new_binary_execution_in_container_v2` |
| 4 | `aws_imds`, `net_util_in_container_v3` |
| 5 | `net_util_exfiltration_v2` |
| 6 | `ci_workflow_write_package_install` |
| 7 | `package_publish_from_package_install` |

These events share one package-install correlation key and produce the **Supply chain secret exfiltration** signal: high for credential access and exfiltration, critical once the persistence and propagation stages join it. With Agent 7.87+, every event from the install script down carries `postinstall_package_name`, `postinstall_package_version`, and `postinstall_package_integrity`, so the signal names the exact package, version, and tarball hash.

## Usage

1. Run the attack simulation: `kubectl exec -it -n playground deploy/playground-app -- /scenarios/shai-hulud/detonate.sh --wait`
2. Monitor detection in Datadog Workload Protection App

## Security Notice

This simulation uses **harmless demo code** and should only be run in isolated, educational environments. The "stolen" credentials are fake values baked into the image, no data leaves the host except a fake POST to `example.com`, and nothing is published to any registry.
