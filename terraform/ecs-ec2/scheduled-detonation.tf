################################################################################
# Daily scheduled detonation of the ecs-ec2-cloud-access scenario
#
# The k8s playground has scenario-detonator CronJobs (deploy/); this is the
# ECS-on-EC2 equivalent. The app task publishes hostPort 5000 on the container
# instance, so a script running on the instance can drive the scenario through
# the /inject shim at http://localhost:5000 - the same commands the README's
# SSM port-forward flow sends from the attacker's machine, minus the tunnel.
#
# The detonation runs as a State Manager association: the SSM agent on the
# container instance executes the document once a day. Command documents need
# no association IAM role (only Automation documents do), and the agent
# already has AmazonSSMManagedInstanceCore attached.

variable "enable_scheduled_detonation" {
  description = "Create the daily scenario-detonator SSM document and association on the container instance. Opt-in, like enable_cadr_rules in the EKS stack."
  type        = bool
  default     = false
  nullable    = false
}

variable "detonation_ref" {
  description = "Git ref the detonate script is downloaded from. Pin it to a commit SHA for reproducible detonations; defaults to main."
  type        = string
  default     = "main"
}

variable "detonation_schedule" {
  description = "Schedule expression for the detonation. Every 2 hours on the hour, staggered from the EKS peirates detonator (same cadence at :30, in deploy/cronjob-peirates-detonator.yaml) so the signal streams stay distinct. Note: SSM associations only accept a restricted cron subset - on-the-hour hours and day-of-week/day-of-month forms."
  type        = string
  default     = "cron(0 0 0/2 1/1 * ? *)"
}

resource "aws_ssm_document" "scenario_detonator" {
  count         = var.enable_scheduled_detonation ? 1 : 0
  name          = "${local.cluster_name}-scenario-detonator"
  document_type = "Command"

  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Detonate the ecs-ec2-cloud-access scenario against the local playground app task."
    mainSteps = [
      {
        action = "aws:runShellScript"
        name   = "DetonateEcsEc2CloudAccess"
        inputs = {
          timeoutSeconds = "900"
          runCommand = [
            "set -eu",
            "curl -fsSL \"https://raw.githubusercontent.com/DataDog/datadog-security-playground/${var.detonation_ref}/scenarios/ecs-ec2-cloud-access/detonate.sh\" -o /tmp/ecs-ec2-cloud-access-detonate.sh",
            "# Pin the payload downloads to the same commit as the script - the host has no git checkout, so detonate.sh would otherwise fall back to main",
            "ECS_INJECT_ENDPOINT=http://localhost:5000 GIT_SHA=${var.detonation_ref} bash /tmp/ecs-ec2-cloud-access-detonate.sh",
            "rm -f /tmp/ecs-ec2-cloud-access-detonate.sh",
          ]
        }
      }
    ]
  })
}

resource "aws_ssm_association" "scenario_detonator" {
  count               = var.enable_scheduled_detonation ? 1 : 0
  name                = aws_ssm_document.scenario_detonator[0].name
  association_name    = "${local.cluster_name}-scenario-detonator"
  schedule_expression = var.detonation_schedule

  targets {
    key    = "InstanceIds"
    values = [aws_instance.ecs.id]
  }
}

# Preserve resources created before the enable_scheduled_detonation toggle
# existed, so enabling the variable adopts them instead of replacing them.
moved {
  from = aws_ssm_document.scenario_detonator
  to   = aws_ssm_document.scenario_detonator[0]
}

moved {
  from = aws_ssm_association.scenario_detonator
  to   = aws_ssm_association.scenario_detonator[0]
}
