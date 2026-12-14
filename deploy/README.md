# Deployment Manifests

This directory contains Kubernetes manifests for the Datadog Security Playground.

## Terraform Deployment (Recommended)

All manifests can be automatically deployed via Terraform (alongside with the agent and everything that is needed). See `terraform/eks/` for the configuration.

## Manual Deployment

```bash
kubectl apply -f deploy/namespace.yaml -f deploy/app.yaml

# Verify
kubectl get pods -n playground
```

## Scheduled Detonations

### Hourly RCE-malware detonation

`cronjob-scenario-detonator.yaml` detonates the `rce-malware` scenario every hour to generate a recurring signal stream. It is self-contained (it runs the app in its own pod and attacks it via `/inject`):

```bash
kubectl apply -f deploy/cronjob-scenario-detonator.yaml
```

### Scheduled peirates detonation (every 2 hours)

`cronjob-peirates-detonator.yaml` detonates the `peirates-sa-pivot` scenario every 2 hours (staggered from the ECS detonation, which runs on the hour — SSM associations only accept on-the-hour crons). Unlike the RCE-malware detonator it drives the attack through `kubectl` (exec-ing into the running langflow-vulnerable pod, granting/revoking the run-owned workload RBAC, spawning kubectl-debug pods), so it needs the `scenario-detonator` service account — apply the RBAC manifest first:

```bash
kubectl apply -f deploy/rbac-scenario-detonator.yaml \
                  -f deploy/cronjob-peirates-detonator.yaml

# Follow the next detonation
kubectl get cronjobs -n playground
kubectl logs -n playground job/peirates-detonator-<timestamp>
```

The schedule is staggered from the ECS daily detonation (see `terraform/ecs-ec2/scheduled-detonation.tf`) so the EKS and ECS signal streams stay distinguishable.

> ⚠️ The `scenario-detonator` SA can create privileged RBAC in the namespace (it must, to stage the scenario's Role/RoleBinding grant). It is attack surface in its own right — keep it in the playground namespace.

> ℹ️ The detonator image must contain `scenarios/peirates-sa-pivot/` — it ships with the app image built from main, but `datadog/datadog-security-playground:latest` only moves on releases. After merging scenario changes, cut a release (or dispatch `publish-image`) so `:latest` picks them up.
