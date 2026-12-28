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

#### Testing scenario changes before a release

Scenario changes only reach the scheduled detonations when the app image is
rebuilt — `datadog/datadog-security-playground:latest` moves on releases, not
on merges. To test a branch end-to-end, build the image from the branch and
push it to the playground ECR repo, then point the CronJob at it:

```bash
SHA=$(git rev-parse HEAD)   # the branch to test, checked out locally
TAG=042128958095.dkr.ecr.us-west-1.amazonaws.com/security-playground/detonator:peirates-test

# On any docker-capable host with ECR push access. The ECS container instance
# works (it has docker but no AWS CLI — fetch the ECR login token on a machine
# that has one and pipe it over):
mkdir spg && cd spg
curl -fsSL "https://github.com/DataDog/datadog-security-playground/archive/${SHA}.tar.gz" \
    | tar xz --strip-components=1
docker build -f app/Dockerfile --build-arg GIT_SHA="${SHA}" -t "${TAG}" .
aws ecr get-login-password --region us-west-1 \
    | docker login --username AWS --password-stdin 042128958095.dkr.ecr.us-west-1.amazonaws.com
docker push "${TAG}"

# Point the live CronJob at the test image. imagePullPolicy: Always means the
# next scheduled run pulls the new push — no rollout needed. To patch:
kubectl -n playground patch cronjob peirates-detonator --type merge \
    -p "{\"spec\":{\"jobTemplate\":{\"spec\":{\"template\":{\"spec\":{\"containers\":[{\"name\":\"scenario-detonator\",\"image\":\"${TAG}\"}]}}}}}}"
```

The cluster currently runs this ECR test image (`detonator:peirates-test`,
built from the PR branch) because `datadog/datadog-security-playground:latest`
predates the peirates scenario. Once a release ships `:latest` with the
scenario, revert the live CronJob to the manifest's public image.
