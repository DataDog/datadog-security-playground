# Copyright (c) HashiCorp, Inc.
# SPDX-License-Identifier: MPL-2.0

# Kubernetes resources that depend on the AKS cluster being created first

# Create Kubernetes namespace for the playground
resource "kubernetes_namespace" "playground" {
  metadata {
    name = var.playground_namespace
  }
}

# Create Kubernetes namespace for the Datadog agent
resource "kubernetes_namespace" "datadog" {
  metadata {
    name = var.datadog_namespace
  }
}

# Create Kubernetes service account with Azure Workload Identity annotation
resource "kubernetes_service_account" "playground" {
  metadata {
    name      = var.service_account_name
    namespace = kubernetes_namespace.playground.metadata[0].name
    annotations = {
      "azure.workload.identity/client-id" = azurerm_user_assigned_identity.playground.client_id
    }
    labels = {
      "azure.workload.identity/use" = "true"
    }
  }
}

# Create service account token
resource "kubernetes_secret" "playground_token" {
  depends_on = [kubernetes_service_account.playground]

  metadata {
    name      = "${var.service_account_name}-token"
    namespace = kubernetes_namespace.playground.metadata[0].name
    annotations = {
      "kubernetes.io/service-account.name" = var.service_account_name
    }
  }
  type = "kubernetes.io/service-account-token"
}

# Create Ubuntu pod for testing
resource "kubernetes_pod" "playground" {
  depends_on = [kubernetes_service_account.playground]

  metadata {
    name      = "ubuntu-test-pod"
    namespace = kubernetes_namespace.playground.metadata[0].name
    labels = {
      "azure.workload.identity/use" = "true"
    }
  }

  spec {
    service_account_name = var.service_account_name

    container {
      name    = "ubuntu"
      image   = "ubuntu:22.04"
      command = ["sleep", "36000"]

      resources {
        requests = {
          cpu    = "100m"
          memory = "128Mi"
        }
      }
    }

    restart_policy = "Never"
  }
}

# Create Kubernetes secret for Datadog API key
resource "kubernetes_secret" "datadog_api_key" {
  depends_on = [kubernetes_namespace.datadog]

  metadata {
    name      = "datadog-api-secret"
    namespace = kubernetes_namespace.datadog.metadata[0].name
  }

  data = {
    api-key = var.datadog_api_key
  }

  type = "Opaque"
}

# Deploy Datadog Agent using Helm
resource "helm_release" "datadog_agent" {
  depends_on = [kubernetes_secret.datadog_api_key]

  name       = "datadog-agent"
  repository = "https://helm.datadoghq.com"
  chart      = "datadog"
  namespace  = kubernetes_namespace.datadog.metadata[0].name

  set {
    name  = "datadog.apiKeyExistingSecret"
    value = kubernetes_secret.datadog_api_key.metadata[0].name
  }
  set {
    name  = "datadog.site"
    value = var.datadog_site
  }
  set {
    name  = "datadog.clusterName"
    value = var.datadog_cluster_name
  }

  values = [
    file("${path.module}/../../deploy/datadog-agent.yaml"),
    yamlencode({
      datadog = {
        env = local.datadog_agent_env
      }
      # Use the same stable Agent as the EKS module, not the shared dev build.
      agents = {
        image = {
          repository    = "gcr.io/datadoghq/agent"
          tag           = "7.85.0"
          doNotCheckTag = false
        }
      }
      clusterAgent = {
        image = {
          repository = "gcr.io/datadoghq/cluster-agent"
          tag        = "7.85.0"
        }
      }
    }),
  ]
}

locals {
  # On AKS the Agent discovers the cluster name from Azure metadata, and
  # datadog.clusterName alone does not override it, so DD_CLUSTER_NAME is set
  # too. Helm replaces lists, so this is the whole shared list with that entry
  # swapped by name.
  datadog_agent_env = concat(
    [
      for e in yamldecode(file("${path.module}/../../deploy/datadog-agent.yaml")).datadog.env :
      e if e.name != "DD_CLUSTER_NAME"
    ],
    [{ name = "DD_CLUSTER_NAME", value = var.datadog_cluster_name }],
  )

  playground_app = yamldecode(file("${path.module}/../../deploy/app.yaml"))
}

# Deploy the playground app from the shared manifest, running as the Workload
# Identity service account. The label makes the AKS webhook inject
# AZURE_CLIENT_ID, AZURE_TENANT_ID and AZURE_FEDERATED_TOKEN_FILE.
resource "kubernetes_manifest" "playground_app" {
  depends_on = [
    kubernetes_service_account.playground,
    helm_release.datadog_agent,
    azurerm_federated_identity_credential.playground,
  ]

  manifest = merge(local.playground_app, {
    metadata = merge(local.playground_app.metadata, {
      namespace = kubernetes_namespace.playground.metadata[0].name
    })
    spec = merge(local.playground_app.spec, {
      template = merge(local.playground_app.spec.template, {
        metadata = merge(local.playground_app.spec.template.metadata, {
          labels = merge(local.playground_app.spec.template.metadata.labels, {
            "azure.workload.identity/use" = "true"
          })
        })
        spec = merge(local.playground_app.spec.template.spec, {
          serviceAccountName = var.service_account_name
        })
      })
    })
  })
}
