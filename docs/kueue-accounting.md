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

## Provisioning

`HAMMRLY_KUEUE_PROVISIONING_MODE`:

| Mode | Hammrly creates |
|------|------------------|
| `labels_only` (default) | Nothing; platform supplies CQs/LQs |
| `localqueue_only` | LocalQueue in workload namespace |
| `full` | ClusterQueue + LocalQueue (needs cluster RBAC or Kyverno) |

See plan notes on **Kyverno generate** and **Kueue-only ClusterRole** for restricted clusters.

## Projects

- **Team project:** client sends `project_id` on submit → stored as `client_requested_project_id` on the envelope.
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