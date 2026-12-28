################################################################################
# Scheduled detonation of the ec2-imds-s3-recon scenario
#
# The ECS (terraform/ecs-ec2) and EKS (deploy/cronjob-peirates-detonator.yaml)
# stacks each have a scheduled detonator; this is the bare-EC2 equivalent.
# The scenario (scenarios/ec2-imds-s3-recon/detonate.sh) runs ON the instance
# over SSM: it steals the instance's IMDS credentials, runs recon, and attempts
# an S3 listing that is denied by design - firing the runtime "Lateral movement
# attack chain" (whoami + outbound :22 + shadow search + IMDS) and the default
# Cloud SIEM rule "An EC2 instance attempted to enumerate S3 bucket"
# (8b7-d38-74d) on the CloudTrail side.
#
# The detonation runs as a State Manager association: the SSM agent on the
# instance executes the document on the schedule below. Command documents need
# no association IAM role (only Automation documents do), and the agent already
# has AmazonSSMManagedInstanceCore attached.

variable "enable_scheduled_detonation" {
  description = "Create the SSM-scheduled detonation of the ec2-imds-s3-recon scenario on the instance. Opt-in, like enable_cadr_rules in the EKS stack."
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
  description = "Schedule expression for the detonation. Odd hours on the hour, staggered from the ECS detonation (even hours, SSM associations only accept on-the-hour crons) and the EKS peirates detonator (:30 every 2h), so the three signal streams stay distinct."
  type        = string
  default     = "cron(0 0 1/2 1/1 * ? *)"
}

resource "aws_ssm_document" "scenario_detonator" {
  count         = var.enable_scheduled_detonation ? 1 : 0
  name          = "${local.name}-scenario-detonator"
  document_type = "Command"

  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Detonate the ec2-imds-s3-recon scenario on this host (IMDS credential theft -> recon -> denied S3 listing)."
    mainSteps = [
      {
        action = "aws:runShellScript"
        name   = "DetonateEc2ImdsS3Recon"
        inputs = {
          timeoutSeconds = "600"
          runCommand = [
            "set -eu",
            "curl -fsSL \"https://raw.githubusercontent.com/DataDog/datadog-security-playground/${var.detonation_ref}/scenarios/ec2-imds-s3-recon/detonate.sh\" -o /tmp/ec2-imds-s3-recon-detonate.sh",
            "bash /tmp/ec2-imds-s3-recon-detonate.sh",
            "rm -f /tmp/ec2-imds-s3-recon-detonate.sh",
          ]
        }
      }
    ]
  })
}

resource "aws_ssm_association" "scenario_detonator" {
  count               = var.enable_scheduled_detonation ? 1 : 0
  name                = aws_ssm_document.scenario_detonator[0].name
  association_name    = "${local.name}-scenario-detonator"
  schedule_expression = var.detonation_schedule

  targets {
    key    = "InstanceIds"
    values = [aws_instance.playground.id]
  }
}
