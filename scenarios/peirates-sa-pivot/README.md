# peirates-sa-pivot

Use a disposable cluster with disposable worker nodes. Cleanup can remove a
whole node crontab, including jobs that predate the run. Tearing down the
cluster and its workers discards any permissions and host changes left behind.

Executes the workload-to-node privilege-escalation chain with the real
[peirates](https://github.com/inguardians/peirates) tool, assuming the attacker
already has code execution in the `langflow-vulnerable` pod (e.g. via the
[langflow-rce](../langflow-rce/) scenario):

1. Over-grants the workload SA (`playground:default`) with pod
   `get/list/create/delete` + `pods/exec` permissions (`manifest.yaml`)
2. Stages the official peirates release binary into the pod
3. `list-secrets` — denied (secrets permissions are never granted)
4. Denied-endpoint spray — the pod's own SA token reads a spread of resource
   endpoints it has no permissions for (secrets, configmaps, deployments,
   roles, nodes, …). Past ~10 distinct denied endpoints per user in 5 minutes
   this trips the default Cloud SIEM rule "A Kubernetes user attempted to
   perform a high number of actions that were denied", whose signal carries
   `usr.extra.authentication.kubernetes.io/pod-uid` — the pod UID — the
   cross-product correlation key that bumps this pod's Workload Protection
   signals (offensive tool execution, lateral movement chain). Custom rules
   do not qualify as correlation evidence, which is why the spray targets the
   default rule's distinct-endpoint threshold.
5. Outbound connect to port 22 on a node — together with the peirates exec
   (and under the same kubectl-exec session correlation key) this fires the
   `reconnaissance_and_access` lateral movement correlation
   (`offensive_k8s_tool` + `ssh_outbound_connection`)
6. `attack-pod-hostpath-mount` — the SA creates a hostPath pod mounting the
   node root, appends a reverse-shell cron line to the host `/etc/crontab`,
   deletes the pod
7. A second hostPath pod (via peirates' embedded kubectl, running as a different
   SA — `playground-sa` — so the audit events show the workload SA creating a
   pod with another identity) writes a marker file (`/etc/PWNED-BY-PEIRATES`)
   into the host's `/etc`
8. Checks for host artifacts on every node. At the start of cleanup the runner
   revokes the workload grant, then attempts to remove the remaining artifacts.
   Ctrl+C and exceptions also trigger RBAC revocation. The runner refuses to
   reuse an existing Role or RoleBinding and deletes only objects owned by this run.

The cron entry targets the node's loopback interface. A running cron service
can execute it.

## Run

```bash
python3 scenarios/peirates-sa-pivot/detonate.py --wait    # step-by-step
python3 scenarios/peirates-sa-pivot/detonate.py            # auto-run
python3 scenarios/peirates-sa-pivot/detonate.py --dry-run  # print commands only
```

Prerequisites: `kubectl` configured for the playground cluster, the
`langflow-vulnerable` deployment running in the `playground` namespace, and
internet access to download the peirates release.

Flags: `-w/--wait`, `-s/--silent`, `-n/--namespace` (only `playground` is supported),
`--dry-run`. Shared helpers: [`scripts/k8s_tool.py`](../../scripts/k8s_tool.py).

The runner stops before reading or deleting a debugger pod if its name cannot
be matched to the creation response or another debugger appears concurrently.
Run the offline checks with `python3 -m unittest discover -s scenarios/peirates-sa-pivot`.

## After an interrupted run

If you are discarding the playground immediately, tear down the cluster and its
worker nodes. If the runner is killed outright or the API is unreachable during
revocation, check for a remaining grant when connectivity returns. Set
`PLAYGROUND_CONTEXT` to the kubeconfig context for the interrupted playground.

```bash
kubectl --context "${PLAYGROUND_CONTEXT:?set PLAYGROUND_CONTEXT}" -n playground get rolebinding langflow-sa-pod-creator --show-managed-fields -o yaml
```

Confirm this is the scenario's binding: it refers to the Role
`langflow-sa-pod-creator` and its only subject is the `default` ServiceAccount in
`playground`. Its managed fields identify the creating run as `playground-<run ID>`.
If it belongs to a different run or workload, leave it in place.

```bash
kubectl --context "${PLAYGROUND_CONTEXT:?set PLAYGROUND_CONTEXT}" -n playground delete rolebinding langflow-sa-pod-creator --ignore-not-found
kubectl --context "${PLAYGROUND_CONTEXT:?set PLAYGROUND_CONTEXT}" -n playground get rolebinding langflow-sa-pod-creator --ignore-not-found -o name
```

A successful, empty final lookup confirms the binding is gone. An unbound Role
grants no access. Before rerunning, remove a leftover scenario Role only after
confirming its field manager matches the interrupted run. Pods and worker files
can still exist until teardown.
