# Copyright (c) HashiCorp, Inc.
# SPDX-License-Identifier: MPL-2.0

variable "region" {
  description = "AWS region"
  type        = string
  default     = "eu-west-3"
}

variable "playground_namespace" {
  description = "Namespace for the playground apps"
  type        = string
  default     = "playground"
}

variable "datadog_namespace" {
  description = "Namespace for the Datadog agent"
  type        = string
  default     = "datadog"
}

variable "service_account_name" {
  description = "Service account name"
  type        = string
  default     = "playground-sa"
}

variable "pod_identity_role_name" {
  description = "Name of the IAM role used by the EKS pod identity association"
  type        = string
  default     = "eks-pod-identity-playground"
}

variable "datadog_api_key" {
  description = "Datadog API key for agent authentication"
  type        = string
  sensitive   = true
}

variable "datadog_site" {
  description = "Datadog site (e.g., datadoghq.com, datadoghq.eu, us3.datadoghq.com)"
  type        = string
  default     = "datadoghq.com"
}

variable "datadog_forwarder_version" {
  description = "Datadog Forwarder (Lambda) version deployed by the CloudFormation template, used by both the CloudTrail and the EKS-audit forwarders"
  type        = string
  default     = "5.4.16"
}

variable "datadog_app_key" {
  description = "Datadog application key used to manage or remove the optional CADR rules (permissions listed in the README)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "tags" {
  description = "Tags added to every AWS resource Terraform creates"
  type        = map(string)
  default     = {}
}

variable "enable_cloudtrail" {
  description = "Collect AWS CloudTrail logs into Datadog (multi-region trail + S3 + Datadog Forwarder Lambda) so Cloud SIEM can raise signals from the langflow-rce scenario; set false to skip it"
  type        = bool
  default     = true
  nullable    = false
}

variable "enable_eks_audit_logs_to_datadog" {
  description = "Forward the EKS control-plane audit log (/aws/eks/<cluster>/cluster) to Datadog through the Datadog Forwarder, so the out-of-the-box Kubernetes audit detections (exec into pod, RBAC changes, ...) and the audit side of two-plane pod-UID correlation work. Creates the Forwarder even when enable_cloudtrail is false"
  type        = bool
  default     = true
  nullable    = false
}

variable "enable_cadr_rules" {
  description = "Create the [CADR] IMDSv2 tracking agent policy and rule and the [CADR] Cryptomining attack chain detected backend rule, for agents older than 7.84 whose default rules don't cover these detections"
  type        = bool
  default     = false
  nullable    = false
}

variable "cluster_endpoint_public_access_cidrs" {
  description = "CIDR blocks allowed to reach the public EKS API endpoint"
  type        = list(string)
  default     = ["0.0.0.0/0"]
  nullable    = false

  validation {
    condition     = length(var.cluster_endpoint_public_access_cidrs) > 0
    error_message = "cluster_endpoint_public_access_cidrs can't be empty: EKS would open the endpoint to 0.0.0.0/0."
  }
}

variable "access_entries" {
  description = "Extra EKS access entries, in the terraform-aws-modules/eks access_entries format, for example to give another IAM principal access to the cluster"
  type        = any
  default     = {}
}

variable "exclude_zone_ids" {
  description = "Availability zone IDs never used for the cluster, for example use1-az3, which EKS doesn't support"
  type        = list(string)
  default     = []
}

variable "datadog_helm_chart_version" {
  description = "Version of the datadog Helm chart; null installs the latest"
  type        = string
  default     = null
}

variable "extra_agent_values" {
  description = "Helm values (YAML strings) applied after the shared values and EKS Agent 7.85.0 image defaults, for example to override the agent image"
  type        = list(string)
  default     = []
}

variable "playground_image" {
  description = "Image of the playground-app container; null keeps the image set in deploy/app.yaml"
  type        = string
  default     = null
}

variable "langflow_image" {
  description = "Image of the langflow-vulnerable container; null keeps the image set in deploy/langflow-vulnerable.yaml"
  type        = string
  default     = null
}

variable "langflow_service" {
  description = "Service exposing langflow-vulnerable on port 7860; null creates none"
  type = object({
    type          = optional(string, "ClusterIP")
    source_ranges = optional(list(string), [])
    annotations   = optional(map(string), {})
  })
  default = null

  validation {
    condition     = var.langflow_service == null ? true : contains(["ClusterIP", "NodePort", "LoadBalancer"], var.langflow_service.type)
    error_message = "langflow_service.type must be ClusterIP, NodePort, or LoadBalancer."
  }

  validation {
    condition     = var.langflow_service == null ? true : var.langflow_service.type == "LoadBalancer" || length(var.langflow_service.source_ranges) == 0
    error_message = "langflow_service.source_ranges only applies when langflow_service.type is LoadBalancer."
  }

  validation {
    condition = var.langflow_service == null ? true : (
      var.langflow_service.type != "LoadBalancer" || (
        length(var.langflow_service.source_ranges) > 0 &&
        alltrue([for r in var.langflow_service.source_ranges : try(tonumber(regex("^[0-9.]+/([0-9]+)$", r)[0]) >= 16, false)])
      )
    )
    error_message = "A LoadBalancer langflow_service needs source_ranges, each an IPv4 CIDR block no broader than /16: langflow-vulnerable is exploitable (CVE-2025-3248)."
  }
}

variable "playground_app_service" {
  description = "Service exposing playground-app on port 5000; null creates none"
  type = object({
    type          = optional(string, "ClusterIP")
    source_ranges = optional(list(string), [])
    annotations   = optional(map(string), {})
  })
  default = null

  validation {
    condition     = var.playground_app_service == null ? true : contains(["ClusterIP", "NodePort", "LoadBalancer"], var.playground_app_service.type)
    error_message = "playground_app_service.type must be ClusterIP, NodePort, or LoadBalancer."
  }

  validation {
    condition     = var.playground_app_service == null ? true : var.playground_app_service.type == "LoadBalancer" || length(var.playground_app_service.source_ranges) == 0
    error_message = "playground_app_service.source_ranges only applies when playground_app_service.type is LoadBalancer."
  }

  validation {
    condition = var.playground_app_service == null ? true : (
      var.playground_app_service.type != "LoadBalancer" || (
        length(var.playground_app_service.source_ranges) > 0 &&
        alltrue([for r in var.playground_app_service.source_ranges : try(tonumber(regex("^[0-9.]+/([0-9]+)$", r)[0]) >= 16, false)])
      )
    )
    error_message = "A LoadBalancer playground_app_service needs source_ranges, each an IPv4 CIDR block no broader than /16: playground-app is exploitable by design (command injection, SSRF, and file inclusion)."
  }
}
