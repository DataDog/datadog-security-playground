# ec2-imds-s3-recon

Detonates on the bare EC2 host (`terraform/ec2`): an operator session over
**SSM** pivots to the instance's **IMDS credentials**, runs host/identity
recon, and attempts an **S3** listing with the stolen instance-profile
credentials. The S3 call is denied by design — the point is the CloudTrail
record, not the data.

## Chain

| Step | Runtime (Workload Protection) | CloudTrail (Cloud SIEM) |
|---|---|---|
| `whoami`, `hostname` | `exec_whoami_v2` (system enumeration) | — |
| `nc github.com 22` | `ssh_outbound_connection` (remote access) | — |
| `find /etc -name "*shadow*"` | `find_credentials` (credential discovery) | — |
| IMDSv2 credential theft | `aws_imds` (credential harvesting); the agent stamps the resolved access key ID | — |
| `sts get-caller-identity` | — | identity recon with the stolen creds |
| `aws s3 ls` (denied) | — | **"An EC2 instance attempted to enumerate S3 bucket"** (`8b7-d38-74d`, default rule, LOW) — `userIdentity.session_name:i-*`, `ListBuckets`, `AccessDenied` |
| `ec2 run-instances` ×8 regions (denied) | — | **"Attempt to create Xlarge EC2 instances in multiple AWS regions"** (`9se-vfn-l2f`, default rule, **HIGH**) — the qualifying cross-product counterpart: the runtime chain carries the agent-stamped stolen access keys (`evt.variables.host_aws_access_key_ids`), joined with the CloudTrail `userIdentity.accessKeyId` via the `HOST_AWS_ACCESS_KEY_IDS` keyspace |

The runtime legs correlate into the **Lateral movement attack chain**
(`def-000-1m2`): an interactive SSM session (PTY) triggers the HIGH
`credential_based_lateral_movement_interactive` case; the scheduled SSM
RunCommand path triggers at least the medium
`credential_based_lateral_movement` case. The chain signal carries the
agent-stamped stolen access key IDs, so the CloudTrail-side Xlarge-EC2
signal (HIGH, default) bumps it via the cross-product correlation — the same
join the ECS cloud-access scenario gets via `ecs_task_id`.

Note: the S3 enumeration signal itself fires LOW, and only default rules at
medium+ qualify as cross-product evidence — which is why the EC2 spray step
provides the correlating counterpart while the S3 step provides the
S3-involving signal.

## Run

Deployed by the SSM association in `terraform/ec2/scheduled-detonation.tf`
(opt-in via `enable_scheduled_detonation`). Manually:

```bash
aws ssm send-command --region <region> --document-name AWS-RunShellScript \
    --targets "Key=InstanceIds,Values=<instance-id>" \
    --parameters 'commands="curl -fsSL https://raw.githubusercontent.com/DataDog/datadog-security-playground/main/scenarios/ec2-imds-s3-recon/detonate.sh | bash"'
```
