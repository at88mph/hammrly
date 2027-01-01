# Kueue accounting (Hammrly)

Concurrent **quota** is enforced by **Kueue** (ClusterQueue `nominalQuota`, cohort borrow, preemption). **Billing** is recorded in PostgreSQL (`usage_intervals`) and does not block admission.

## Topology (accounting routing mode)

Set `HAMMRLY_KUEUE_ROUTING_MODE=accounting` on the orchestrator.

| Scope | Kueue |
|--------|--------|
| Tenant | **Cohort** (cluster config / provisioner) |
| Solo user | **ClusterQueue** `cq-<tenant>-u-<user>` + **LocalQueue** `lq-<tenant>-u-<user>-<interactive\|batch>` |
| Team project | **ClusterQueue** `cq-<tenant>-p-<project>` + matching LocalQueue |

Legacy deploys keep `HAMMRLY_KUEUE_ROUTING_MODE=legacy` (per-`workload.kind` LocalQueue only).

## Sample installation: “Science Users” tenant

This section is a **platform-admin** recipe. End users submit jobs with their normal JWT and optional `project_id`; they do **not** configure Kueue or cohorts.

### What users see vs what the cluster has

| Layer | Who cares | What it is |
|--------|-----------|------------|
| **`tenant_id` in JWT** | Users (as org/community) | e.g. `science-users` — same value Hammrly puts on `hammrly.io/tenant-id`. Often matches IdP group or community name. |
| **`project_id` on submit** | Users (teams) | Team workspace id from Hammrly (`GET /v1/projects`), e.g. `lsst-prep`. Omit for a **personal** workspace (orchestrator creates `personal-<hash>`). |
| **`user_id` in JWT** | Users | Their subject; Hammrly labels Jobs with `hammrly.io/user-id`. |
| **Kueue Cohort** | Platform / cluster ops only | **Not exposed in the API.** Groups ClusterQueues that may **borrow** each other's spare concurrent capacity. Usually **one cohort per Hammrly tenant** (all Science Users CQs in one cohort). |
| **ClusterQueue** | Platform only | **Concurrent quota bucket** for one solo user or one team project. Hammrly picks the CQ from tenant + user + effective project (see below). |
| **LocalQueue** | Platform only (name appears on Job label) | Namespace-scoped **router**: every Job gets `kueue.x-k8s.io/queue-name=<LocalQueue>`. Users rarely read this; admins use it for routing and quota sync. |

Users experience quota as “my job is **running** or **pending**,” optionally via portal/query once quota sync is on. They do **not** need to know the cohort name `science-users-cohort`.

### Hammrly → Kueue mapping (accounting mode)

Assume `HAMMRLY_KUEUE_ROUTING_MODE=accounting` and workload namespace `hammrly-workloads` (your Helm `k8sWorkloadNamespace`).

| Hammrly identity | Effective `project_id` | Backing **ClusterQueue** | **LocalQueue** (interactive) | **LocalQueue** (batch / `headless`) |
|------------------|------------------------|--------------------------|------------------------------|-------------------------------------|
| Tenant `science-users`, user `alice@univ.edu`, no `project_id` | `personal-<hash>` | `cq-science-users-u-alice-univ-edu` * | `lq-science-users-u-alice-univ-edu-interactive` | `lq-science-users-u-alice-univ-edu-batch` |
| Same tenant, user `bob`, team project `lsst-prep` | `lsst-prep` | `cq-science-users-p-lsst-prep` | `lq-science-users-p-lsst-prep-interactive` | `lq-science-users-p-lsst-prep-batch` |

\*Long or special `user_id` / `tenant_id` / `project_id` values are **normalized** (`safe_kueue_segment`: lowercase, safe chars, hash if too long). Always read the label on a test Job after deploy rather than guessing the segment.

**Mental model:** In Hammrly, **tenant ≈ cohort membership**; **solo user ≈ one ClusterQueue**; **team project ≈ one ClusterQueue** shared by members; **LocalQueue ≈ per-user or per-project submit lane** (interactive vs batch) in the shared workload namespace.

### Example Kueue objects (GitOps)

**1. Cohort** — one per tenant community (Science Users). Cluster-scoped; not created by Hammrly in `labels_only` mode.

```yaml
apiVersion: kueue.x-k8s.io/v1beta1
kind: Cohort
metadata:
  name: science-users-cohort
spec: {}
```

Point orchestrator provisioning at this name when using `full` mode:

```yaml
# helm orchestrator.session.kueue (values)
routingMode: accounting
provisioningMode: labels_only   # or full if orchestrator may create CQs
tenantCohortName: science-users-cohort
```

**2. ClusterQueue — solo user Alice** (concurrent cap for her personal workspace)

```yaml
apiVersion: kueue.x-k8s.io/v1beta1
kind: ClusterQueue
metadata:
  name: cq-science-users-u-alice-univ-edu   # match first real Job’s backing CQ after a test submit
spec:
  cohort: science-users-cohort
  namespaceSelector: {}
  resourceGroups:
    - coveredResources: ["cpu", "memory"]
      flavors:
        - name: default
          resources:
            - name: cpu
              nominalQuota: 32
            - name: memory
              nominalQuota: 64Gi
  # borrowingLimit: ...   # optional; cohort FairShare / borrow policy
```

**3. ClusterQueue — team project `lsst-prep`**

```yaml
apiVersion: kueue.x-k8s.io/v1beta1
kind: ClusterQueue
metadata:
  name: cq-science-users-p-lsst-prep
spec:
  cohort: science-users-cohort
  namespaceSelector: {}
  resourceGroups:
    - coveredResources: ["cpu", "memory", "nvidia.com/gpu"]
      flavors:
        - name: default
          resources:
            - name: cpu
              nominalQuota: 128
            - name: memory
              nominalQuota: 256Gi
            - name: nvidia.com/gpu
              nominalQuota: 4
```

**4. LocalQueues** — in the **same namespace** where Hammrly creates Jobs (`hammrly-workloads`). Each references its ClusterQueue.

```yaml
apiVersion: kueue.x-k8s.io/v1beta1
kind: LocalQueue
metadata:
  name: lq-science-users-u-alice-univ-edu-interactive
  namespace: hammrly-workloads
spec:
  clusterQueue: cq-science-users-u-alice-univ-edu
---
apiVersion: kueue.x-k8s.io/v1beta1
kind: LocalQueue
metadata:
  name: lq-science-users-u-alice-univ-edu-batch
  namespace: hammrly-workloads
spec:
  clusterQueue: cq-science-users-u-alice-univ-edu
```

Repeat the LocalQueue pair for each team project (`lq-science-users-p-lsst-prep-interactive` / `-batch`).

**5. Hammrly `projects` row (team only)** — personal projects are created on first submit; seed teams in Postgres if you want `project_id: lsst-prep` accepted before submit:

```sql
INSERT INTO projects (project_id, tenant_id, name, flags)
VALUES ('lsst-prep', 'science-users', 'LSST prep', '{}'::jsonb);
```

### Minimal rollout on a dev cluster

1. Run orchestrator migrations; deploy gateway, orchestrator, query (legacy routing is fine initially).
2. Apply **Cohort** + **ClusterQueues** + **LocalQueues** for one test user and one test project (names from a dry-run submit or the table above).
3. Set `routingMode: accounting`; submit as Alice (no `project_id`) and as Bob with `"project_id": "lsst-prep"`.
4. `kubectl get job -n hammrly-workloads -o yaml` → confirm `kueue.x-k8s.io/queue-name` and `hammrly.io/project-id`.
5. Optional: `quotaSyncEnabled: true` → `GET /v1/quota/clusterqueue/cq-science-users-u-alice-univ-edu`.

Platform-wide **ResourceFlavor** / node labels must match your three-node pool (CPU-only dev clusters can omit GPU from CQ `coveredResources`).

## Phase 1 acceptance tests (deployed cluster)

Automated checks live in the gateway integration suite. They submit a **single-item headless campaign** (`POST /v2/campaigns`), read routing from Query, wait for **`status: succeeded`**, and optionally verify **JobSet** labels in Kubernetes.

**Prerequisites**

| Requirement | Notes |
|-------------|--------|
| Orchestrator | `HAMMRLY_KUEUE_ROUTING_MODE=accounting`, K8s submit, JobSet controller, job watch |
| Kueue | Cohort + ClusterQueues + LocalQueues matching Hammrly names for your test tenant/user/project |
| Query | New image exposing `cluster_queue_name` on `GET /v1/jobs/{job_id}` |
| Team project | Seed `projects` row for `HAMMRLY_INTEGRATION_PROJECT` when running the team case |

**Run** (from laptop or CI with network access to gateway/query):

```bash
cd services/gateway
pip install -e ".[dev]"

export HAMMRLY_INTEGRATION=1
export HAMMRLY_INTEGRATION_PHASE1=1
export HAMMRLY_GATEWAY_URL='https://your-gateway'
export HAMMRLY_QUERY_URL='https://your-query'
export HAMMRLY_JWT_DEV_HMAC_SECRET='your-dev-secret-at-least-32-chars-long!!'

# Align with JWT tenant / Helm accounting routing
export HAMMRLY_INTEGRATION_TENANT='science-users'
export HAMMRLY_INTEGRATION_SUB='you@example.com'

# Team case: project_id must exist in Postgres for this tenant
export HAMMRLY_INTEGRATION_PROJECT='lsst-prep'

# Optional: headless image pullable by worker nodes
export HAMMRLY_HEADLESS_IMAGE='busybox:1.36'
export HAMMRLY_INTEGRATION_TIMEOUT_SEC=600

# Optional: assert JobSet labels via kubeconfig (API server reachable from test runner)
export HAMMRLY_INTEGRATION_K8S_VERIFY=1
export HAMMRLY_INTEGRATION_WORKLOAD_NAMESPACE='hammrly-workloads'

python3 -m pytest tests/integration/test_phase1_accounting_headless.py -v -m phase1
```

**What passes**

1. **Personal** — no `project_id` on submit → `queue_name` `lq-<tenant>-u-<user>-batch`, `project_id` `personal-…`, `cluster_queue_name` `cq-<tenant>-u-<user>`.
2. **Team** — `project_id` set → `lq-<tenant>-p-<project>-batch` and `cq-<tenant>-p-<project>`.
3. Headless workload completes (`succeeded`).

Failure on `queue_name` mismatch usually means orchestrator is still on **`legacy`** routing or Kueue objects were not created for those names.

## Provisioning

`HAMMRLY_KUEUE_PROVISIONING_MODE`:

| Mode | Hammrly creates |
|------|------------------|
| `labels_only` (default) | Nothing; platform supplies CQs/LQs |
| `localqueue_only` | LocalQueue in workload namespace |
| `full` | ClusterQueue + LocalQueue (needs cluster RBAC or Kyverno) |

See plan notes on **Kyverno generate** and **Kueue-only ClusterRole** for restricted clusters.

## Projects

- **Team project:** client sends `project_id` on submit → gateway places it on the job/campaign envelope as `project_id`; orchestrator validates and persists `client_requested_project_id` when the client chose a team project.
- **Personal:** omit `project_id` → orchestrator creates `personal-<hash>` per `(tenant_id, user_id)`.
- Kubernetes labels: `hammrly.io/tenant-id`, `hammrly.io/project-id`, `hammrly.io/user-id`.

## Quota visibility

Enable `HAMMRLY_KUEUE_QUOTA_SYNC_ENABLED=true` (requires K8s submit + Redis). Query API:

- `GET /v1/quota/localqueue/{name}`
- `GET /v1/quota/clusterqueue/{name}`

## Billing

Orchestrator opens `usage_intervals` when submission status becomes `running`, closes on terminal status. Query:

- `GET /v1/me/usage?from=&to=` (RFC 3339)

## Optional per-user namespace

`HAMMRLY_K8S_DEDICATED_NAMESPACE_PER_USER=true` — Phase 4 isolation; team campaigns stay in the shared workload namespace by default.

## Contributed capacity

Team projects may define a **secondary ClusterQueue** (naming pattern `cq-<tenant>-p-<project>-contrib`) bound to node flavors donated by that project. Hammrly routes interactive/batch LocalQueues to the primary project CQ by default; platform config can point specific LocalQueues or flavors at the contrib CQ. Jobs still carry `hammrly.io/project-id` and tenant labels for observability.

## Cluster integration checklist

Before enabling `HAMMRLY_KUEUE_ROUTING_MODE=accounting` in production:

1. **Resource flavors** — ClusterQueue `flavors` match node pools (cpu/gpu) used by Hammrly `workload` resources.
2. **Cohort** — Tenant cohort exists; each user/project CQ has `nominalQuota` and optional `borrowingLimit` per policy.
3. **Suspended over-quota** — Submit a Job when the backing CQ is full; Job stays **suspended** until Kueue admits (no Hammrly-side reject).
4. **Borrow** — With spare capacity in the cohort, a full CQ can admit via borrow within `borrowingLimit`.
5. **Preemption** — Higher `workload.priority` maps to `kueue.x-k8s.io/priority-class` on Jobs; verify cluster Kueue preemption policy.
6. **RBAC** — Orchestrator can read/watch `localqueues` and `clusterqueues` when quota sync or provisioning is on (`helm/orchestrator` `kueueRbac.createClusterRole`).
7. **Redis + query** — `HAMMRLY_KUEUE_QUOTA_SYNC_ENABLED=true` and query service `HAMMRLY_REDIS_URL` for `/v1/quota/*` hints.
8. **Migrations** — Run orchestrator Alembic through `0008_billing_usage` before billing APIs.

Helm knobs (orchestrator `session.kueue`): `routingMode`, `provisioningMode`, `tenantCohortName`, `quotaSyncEnabled`, `quotaSyncIntervalSec`.