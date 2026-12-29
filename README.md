# Datadog Security Playground

A comprehensive educational security simulation environment designed to demonstrate web application attack methodologies and showcase Datadog's Security capabilities. This playground provides hands-on experience with real-world attack scenarios in a controlled, safe environment.

## ⚠️ Important Disclaimer

**This is an educational simulation environment!**

- All attack scenarios use **harmless demo binaries** and simulated payloads
- Designed purely for security awareness and educational purposes
- Use only in isolated, controlled environments
- No real malware or actual damage is caused

## 🛠️ Prerequisites

### Required Tools
- **AWS account** for the recommended Terraform EKS path, or a **Kubernetes cluster** for manual deployment
- **kubectl**: [Installation Guide](https://kubernetes.io/docs/tasks/tools/)
- **Helm Charts**: [Installation Guide](https://helm.sh/docs/intro/install/)

### Infrastructure Options

Recommended and most maintained:

1. **Amazon EKS using Terraform** - See [Terraform EKS Setup](#terraform-eks-setup-recommended)

Alternatives:

2. **Your existing Kubernetes cluster** - Follow [Manual Kubernetes Deployment](#manual-kubernetes-deployment)
3. **Amazon ECS on EC2 using Terraform** - See [ECS setup](terraform/ecs-ec2/README.md)
4. **Azure AKS using Terraform** - See [Terraform AKS Setup](#terraform-aks-setup)
5. **Local Lima VM** - See [LIMA.md](LIMA.md)
6. **Local Minikube cluster** - For developers, see [DEVELOPER.md](DEVELOPER.md)

## 🌍 Configuration

Set these environment variables **once** before running any setup steps — they're referenced throughout this guide and by the correlation rule script. `DD_SITE` controls which Datadog data center your agent ships telemetry to; change it if you're not on US1. See [Datadog site documentation](https://docs.datadoghq.com/getting_started/site/#access-the-datadog-site) for the full list of valid values.

```bash
export DD_SITE=datadoghq.com                  # your Datadog site
export DD_API_KEY=<your API key>              # https://app.datadoghq.com/organization-settings/api-keys
export DD_APP_KEY=<your application key>      # needed for scenario 1 (rce-malware) and the Terraform Datadog rules; requires security_monitoring_rules_write and security_monitoring_cws_agent_rules_write scopes
```

## ☁️ Terraform EKS Setup (Recommended)

The recommended and most maintained path is Terraform-managed Amazon EKS with the playground application and Datadog Agent pre-configured.

### Prerequisites
- AWS credentials configured or passed as environment variables
- Terraform installed (>= 1.0)
- Datadog API key

### Deployment

Due to Terraform provider initialization requirements, deployment must be done in **two stages**:

#### Stage 1: Create the EKS Cluster and VPC

```bash
cd terraform/eks
terraform init
terraform apply -var="datadog_api_key=$DD_API_KEY" \
    -target=module.vpc \
    -target=module.eks
```

This creates:
- VPC with public and private subnets
- EKS cluster with managed node groups
- Required IAM roles and policies

#### Stage 2: Deploy Kubernetes Resources

Once the cluster is created, deploy the Kubernetes resources:

```bash
terraform apply -var="datadog_api_key=$DD_API_KEY" -var="datadog_app_key=$DD_APP_KEY"
```

This deploys:
- Kubernetes namespaces (`playground` and `datadog`)
- Service accounts and secrets
- Datadog Agent via Helm
- Playground application
- Datadog rules, only with `-var="enable_cadr_rules=true"` for agents older than 7.84: `imds_v2_tracking` agent rule and `[CADR] Cryptomining attack chain detected` backend rule (see [terraform/eks/README.md](terraform/eks/README.md#datadog-resources))

### Access the Cluster

Update your kubeconfig to access the cluster:

```bash
aws eks --region $(terraform output -raw region) update-kubeconfig \
    --name $(terraform output -raw cluster_name)
```

For more details, see [terraform/eks/README.md](terraform/eks/README.md).

### Cleanup

To destroy the EKS cluster and all associated AWS resources:

```bash
cd terraform/eks
terraform destroy -var="datadog_api_key=$DD_API_KEY" -var="datadog_app_key=$DD_APP_KEY"
```

This removes the EKS cluster, VPC, IAM roles, and all Kubernetes resources deployed by Terraform.

## 🚀 Manual Kubernetes Deployment

### Step 1: Deploy Datadog Agent

1. **Set up API Secret:**
   ```bash
   export DATADOG_API_SECRET_NAME=datadog-api-secret
   ```

2. **Create Datadog API Key Secret:**
   ```bash
   kubectl create secret generic $DATADOG_API_SECRET_NAME --from-literal api-key="$DD_API_KEY"
   ```

3. **Install Datadog Agent:**
   ```bash
   helm repo add datadog https://helm.datadoghq.com
   helm repo update
   helm install datadog-agent \
     --set datadog.apiKeyExistingSecret=$DATADOG_API_SECRET_NAME \
     --set datadog.site=$DD_SITE \
     -f deploy/datadog-agent.yaml \
     datadog/datadog
   ```

4. **Verify Datadog Agent Deployment:**
   ```bash
   kubectl get pods
   ```
   
   Expected output:
   ```
   NAME                                           READY   STATUS    RESTARTS   AGE
   datadog-agent-cluster-agent-7697f8cf97-mrsrg   1/1     Running   0          2m8s
   datadog-agent-rzxs2                            4/4     Running   0          2m8s
   ```

### Step 2: Deploy Vulnerable Application

1. **Deploy the Application:**
   ```bash
   kubectl apply -f deploy/namespace.yaml -f deploy/app.yaml
   ```

2. **Wait for Application to be Ready:**
   ```bash
   kubectl get pods -n playground
   ```
   
   Expected output:
   ```
   NAME                                           READY   STATUS              RESTARTS   AGE
   playground-app-deployment-87b8d4b88-2hmzx      1/1     Running             0          1m30s
   ```

### Cleanup

To remove the playground from your cluster:

1. **Delete the Application:**
   ```bash
   kubectl delete -f deploy/app.yaml -f deploy/namespace.yaml
   ```

2. **Uninstall the Datadog Agent:**
   ```bash
   helm uninstall datadog-agent
   ```

3. **Delete the API Key Secret:**
   ```bash
   kubectl delete secret $DATADOG_API_SECRET_NAME
   ```

## ☁️ Terraform AKS Setup

If you prefer Azure, you can use Terraform to create an AKS cluster with the playground application and Datadog Agent pre-configured.

### Prerequisites
- Azure CLI installed and authenticated (`az login`)
- An active Azure subscription
- Terraform installed (>= 1.0)
- Datadog API key

### Deployment

Due to Terraform provider initialization requirements, deployment must be done in **two stages**:

#### Stage 1: Create the AKS Cluster and Networking

```bash
cd terraform/aks
terraform init
terraform apply -var="datadog_api_key=YOUR_API_KEY_HERE" \
    -target=azurerm_resource_group.playground \
    -target=azurerm_virtual_network.playground \
    -target=azurerm_subnet.aks \
    -target=azurerm_user_assigned_identity.playground \
    -target=azurerm_kubernetes_cluster.playground \
    -target=azurerm_kubernetes_cluster_node_pool.user \
    -target=azurerm_federated_identity_credential.playground
```

This creates:
- Azure Resource Group and Virtual Network
- AKS cluster with system and user node pools
- User-assigned managed identity with Workload Identity federation

#### Stage 2: Deploy Kubernetes Resources

```bash
terraform apply -var="datadog_api_key=YOUR_API_KEY_HERE"
```

This deploys:
- Kubernetes namespaces (`playground` and `datadog`)
- Service accounts with Azure Workload Identity annotations
- Datadog Agent via Helm
- Playground application

### Access the Cluster

```bash
az aks get-credentials \
    --resource-group $(terraform output -raw resource_group_name) \
    --name $(terraform output -raw cluster_name)
```

For more details, see [AKS.md](AKS.md).

### Cleanup

To destroy the AKS cluster and all associated Azure resources:

```bash
cd terraform/aks
terraform destroy -var="datadog_api_key=YOUR_API_KEY_HERE"
```

## 🎯 Available Attack Scenarios

Navigate to the `scenarios/` folder to explore available attack scenarios. Each scenario includes detailed documentation and step-by-step instructions.

### Current Scenarios

#### 1. Full chain RCE to malware download, persistence and cryptomining
- **Location**: `scenarios/rce-malware/`
- **Description**: Simulates a command injection attack that deploys a payload containing a cryptominer via file download and achieve persistence. The aim is to showcase a complete compromise and generate a signal describing the full attack.
- **Attack Vector**: Command injection vulnerability
- **Impact**: Malware execution, establishing persistence, cryptocurrency mining
- **Detection**: Workload Protection signals for backdoor execution, network behavior, file modifications, and persistence mechanisms
- **Prerequisites**: Before running this scenario, you must first create the correlation detection rule in Datadog by running `assets/correlation/create-rule.sh` with `DD_API_KEY`, `DD_APP_KEY`, and `DD_SITE` exported (all three are covered by the [Configuration](#-configuration) section). The `DD_APP_KEY` must have the `security_monitoring_rules_write` scope.

**How to Run:**
```bash
# Execute the attack simulation from within the playground-app pod
kubectl exec -it -n playground deploy/playground-app -- /scenarios/rce-malware/detonate.sh --wait
```

#### 2. Langflow CVE-2025-3248 RCE -> Malware + Cloud Credential Theft
- **Location**: `scenarios/langflow-rce/`
- **Description**: The real-exploit alternative to scenario 1. Runs from the attacker machine against the `langflow-vulnerable` pod, exploiting CVE-2025-3248 (unauthenticated RCE via `POST /api/v1/validate/code` in Langflow < 1.3.0). It then chains the same `rce-malware` and `cloud-access` payloads through the exploit: a simulated cryptominer with persistence, AWS credential theft via IMDS, and an attempted EC2 pivot. Includes a recon phase (nmap / httpx / nuclei) that runs when the tools are installed.
- **Attack Vector**: CVE-2025-3248 (unauthenticated RCE) in an exposed Langflow service
- **Impact**: Remote code execution, malware execution, persistence, cloud credential theft, attempted lateral movement
- **Detection**: AppSec signal for the CVE-2025-3248 exploit attempt, plus the same Workload Protection signals as scenarios 1 and 3 (cryptominer, mining-pool DNS, persistence, IMDS access)
- **Prerequisites**: `python3` + the `requests` package on the attacker machine, and a port-forward to the langflow pod (`kubectl port-forward -n playground deployment/langflow-vulnerable 7860:7860`). Recon tools (`nmap`, `httpx`, `nuclei`) are optional.

**How to Run:**
```bash
# Port-forward the vulnerable langflow pod to the attacker machine
kubectl port-forward -n playground deployment/langflow-vulnerable 7860:7860

# Run the exploit chain from the repo root (attacker machine)
./scenarios/langflow-rce/detonate.sh --wait
# Or against an explicit target:
./scenarios/langflow-rce/detonate.sh --target http://localhost:7860 --wait
```

#### 3. Cloud Access - AWS Credential Theft and Resource Abuse
- **Location**: `scenarios/cloud-access/`
- **Description**: Simulates cloud credential theft and resource abuse by retrieving AWS credentials from the Instance Metadata Service (IMDS) and attempting to launch expensive EC2 instances across multiple regions. This demonstrates how attackers pivot from workload compromise to cloud infrastructure abuse.
- **Attack Vector**: IMDS credential theft, unauthorized EC2 instance launches
- **Impact**: Cloud credential theft, unauthorized resource provisioning, financial abuse
- **Detection**: CloudTrail events for unauthorized EC2 RunInstances calls, IMDS access patterns

**How to Run:**
```bash
# Execute the attack simulation from within the playground-app pod
kubectl exec -it -n playground deploy/playground-app -- /scenarios/cloud-access/detonate.sh --wait
```

#### 3b. ECS EC2 - RCE → Task Credential Theft → Attempted EC2 Launch (Task-ID Correlation)
- **Location**: `scenarios/ecs-ec2-cloud-access/`
- **Description**: The ECS-on-EC2 variant of the cloud-access chain, driven from the attacker's machine through an SSM port-forward. Steals AWS credentials from both IMDS (instance profile) and the ECS task credential endpoint (task role), then attempts EC2 instance launches across 8 regions with the stolen task-role credentials. All attempts fail by design (deny-all task role + invalid AMI), but every CloudTrail event is attributed to the ECS task ID (task credentials use the task ID as the role session name), which is the correlation this scenario demonstrates.
- **Attack Vector**: RCE via the /inject shim, IMDS and ECS credential endpoint theft, unauthorized EC2 instance launches
- **Impact**: Task-attributable cloud credential theft, attempted resource provisioning
- **Detection**: CloudTrail RunInstances events attributed to the task ID, Workload Protection correlation signals (Cryptomining attack chain, high)
- **Technical Features**: Task-ID correlation in CloudTrail, cgroup correlation keys, severity tuning (high without critical)

**How to Run:**
```bash
# Port-forward the app first (see the scenario README), then:
./scenarios/ecs-ec2-cloud-access/detonate.sh --endpoint http://localhost:5000
```

#### 3c. Cloud Access - Azure Managed Identity Token Theft and Resource Abuse
- **Location**: `scenarios/cloud-access-azure/`
- **Description**: Simulates cloud credential theft and resource abuse on AKS by retrieving an Azure managed identity OAuth2 token from the Instance Metadata Service (IMDS) and attempting to create expensive VMs across multiple Azure regions. This demonstrates how attackers pivot from workload compromise to Azure infrastructure abuse.
- **Attack Vector**: Azure IMDS token theft, unauthorized VM create calls via ARM API
- **Impact**: Cloud credential theft, unauthorized resource provisioning, financial abuse
- **Detection**: Azure Activity Log events for unauthorized `Microsoft.Compute/virtualMachines/write` calls, IMDS access patterns in Datadog Workload Protection

**How to Run:**
```bash
# Execute the attack simulation from within the playground-app pod
kubectl exec -it -n playground deploy/playground-app -- /scenarios/cloud-access-azure/detonate.sh --wait
```

#### 4. BPFDoor Network Backdoor Attack
- **Location**: `scenarios/bpfdoor/`
- **Description**: Simulates a command injection attack that deploys a persistent BPFDoor network backdoor
- **Attack Vector**: Command injection vulnerability
- **Impact**: Covert network communication channels, process masquerading, persistence, system compromise
- **Detection**: Workload Protection signals for backdoor execution, network behavior, file modifications, and persistence mechanisms
- **Technical Features**: Process camouflage (haldrund), BPF packet filtering, raw socket communication, magic signature detection

**How to Run:**
```bash
# Execute the attack simulation from within the playground-app pod
kubectl exec -it -n playground deploy/playground-app -- /scenarios/bpfdoor/detonate.sh --wait
```

#### 5. Essential Linux Binary Modified - Findings Generator
- **Location**: `scenarios/findings-generator/`
- **Description**: Essential system binaries in containers are executable files that perform operating system functions and administrative tasks. These binaries typically reside in protected system directories such as `/bin`, `/sbin`, `/usr/bin`, and `/usr/sbin`. In containerized environments, these binaries are part of the container image layers and should be immutable during runtime. 
- **Attack Vector**: File system modifications to critical binaries
- **Impact**: Demonstrates detection of unauthorized changes to system binaries including download third party binaries, permission changes, ownership modifications, file renames, deletions, and timestamp tampering
- **Detection**: Workload Protection findings for Essential Linux binary modified in container (PCI DSS 11.5 compliance)
- **Operations**: chmod, chown, link, rename, open/modify, unlink, and utimes operations

**How to Run:**
```bash
# Execute all file operations (recommended)
kubectl exec -it -n playground deploy/playground-app -- /scenarios/findings-generator/detonate.sh

# Or run a specific operation
kubectl exec -it -n playground deploy/playground-app -- /scenarios/findings-generator/detonate.sh [chmod|chown|link|rename|open|unlink|utimes]
```

#### 6. Shai-Hulud npm Supply Chain Worm
- **Location**: `scenarios/shai-hulud/`
- **Description**: Simulates the Shai-Hulud npm worm. Installing a compromised package runs a preinstall dropper that steals npm, GitHub, and cloud credentials, scans for secrets, exfiltrates them, plants a GitHub Actions workflow, and republishes itself
- **Attack Vector**: Compromised npm dependency (install-time lifecycle script)
- **Impact**: Credential theft, secret exfiltration, CI persistence, worm propagation through the victim's packages
- **Detection**: Workload Protection Supply chain secret exfiltration signal, with every event attributed to the package name, version, and integrity hash (Agent 7.87+)
- **Technical Features**: Preinstall dropper, stub TruffleHog scan, AWS IMDS credential theft, double-base64 exfiltration, workflow persistence, dry-run republish. Fake credentials only

**How to Run:**
```bash
kubectl exec -it -n playground deploy/playground-app -- /scenarios/shai-hulud/detonate.sh --wait
```

## 🎯 Atomic test organization

[Atomic Red Team](https://atomicredteam.io/) often contains multiple tests for the same ATT&CK technique. For example, the test identifier T1136.001-1 refers to the first test for MITRE ATT&CK technique T1136.001 (Create Account: Local Account). This test creates an account on a Linux system. The second test, T1136.001-2, creates an account on a MacOS system.

### Test against real-world threats

**Deploy Atomic Red Team Image:**
   ```bash
   kubectl apply -f deploy/redteam.yaml
   ```

**How to Run:**
```
kubectl exec -it <playground-app-pod-name> -- pwsh
Invoke-AtomicTest T1105-27 -ShowDetails
Invoke-AtomicTest T1105-27 -GetPrereqs # Download packages or payloads
Invoke-AtomicTest T1105-27
```

The following atomics are recommended as a starting point. They emulate techniques that were observed in real attacks targeting cloud workloads.

| Atomic ID | Atomic Name | Datadog Rule |Source|
|-----------|-------------|--------------|------|
|T1105-27|[Linux Download File and Run](https://atomicredteam.io/command-and-control/T1105/#atomic-test-27---linux-download-file-and-run)|[Executable bit added to new file](https://docs.datadoghq.com/security/default_rules/executable_bit_added/)|[Source](https://blog.talosintelligence.com/teamtnt-targeting-aws-alibaba-2/)|
|T1046-2|[Port Scan Nmap](https://atomicredteam.io/discovery/T1046/#atomic-test-2---port-scan-nmap)|[Network scanning utility executed](https://docs.datadoghq.com/security/default_rules/common_net_intrusion_util/)|[Source](https://blog.talosintelligence.com/teamtnt-targeting-aws-alibaba-2/)|
|T1574.006-1|[Shared Library Injection via /etc/ld.so.preload](https://atomicredteam.io/defense-evasion/T1574.006/#atomic-test-1---shared-library-injection-via-etcldsopreload)|[Suspected dynamic linker hijacking attempt](https://docs.datadoghq.com/security/default_rules/suspected_dynamic_linker_hijacking/)|[Source](https://unit42.paloaltonetworks.com/hildegard-malware-teamtnt/)|
|T1053.003-2|[Cron - Add script to all cron subfolders](https://atomicredteam.io/privilege-escalation/T1053.003/#atomic-test-2---cron---add-script-to-all-cron-subfolders)|[Cron job modified](https://docs.datadoghq.com/security/default_rules/cron_at_job_injection/)|[Source](https://blog.talosintelligence.com/rocke-champion-of-monero-miners/)
|T1070.003-1|[Clear Bash history (rm)](https://atomicredteam.io/defense-evasion/T1070.003/#atomic-test-1---clear-bash-history-(rm))|[Shell command history modified](https://docs.datadoghq.com/security/default_rules/shell_history_tamper/)|[Source](https://unit42.paloaltonetworks.com/hildegard-malware-teamtnt/)|

For a full list of Datadog's runtime detections, visit the [Out-of-the-box (OOTB) rules](https://docs.datadoghq.com/security/default_rules/?category=cat-csm-threats) page. MITRE ATT&CK tactic and technique information is provided for every rule.

### Techniques not relevant to production workloads

The MITRE ATT&CK [Linux Matrix](https://attack.mitre.org/matrices/enterprise/linux/) contains techniques for Linux hosts with a variety of purposes. Testing the techniques located in [notrelevant.md](notrelevant.md) is not recommended, because they are focused on Linux workstations or are unlikely to be detected using operating system events.

[Visualize with ATT&CK Navigator](https://mitre-attack.github.io/attack-navigator//#layerURL=https%3A%2F%2Fraw%2Egithubusercontent%2Ecom%2FDataDog%2Fworkload-security-evaluator%2Fmain%2Fnotrelevant_layer%2Ejson).

## 📊 Monitoring and Detection

### Datadog Workload Protection App

After running any attack scenario:

1. **Access Datadog Workload Protection App** in your Datadog dashboard
2. **Review Security Signals** generated by the attack simulation
3. **Analyze Attack Timeline** to understand the attack progression
4. **Examine Detection Rules** that triggered alerts

## 🔧 Developer Resources

For local development, building binaries, and contributing to this project, see [DEVELOPER.md](DEVELOPER.md).
