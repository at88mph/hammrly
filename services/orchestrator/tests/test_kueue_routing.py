from __future__ import annotations

import unittest

from hammrly_orchestrator.config import Settings
from hammrly_orchestrator.k8s.kueue_routing import (
    cluster_queue_name_for_envelope,
    resolve_kueue_local_queue,
)
from hammrly_orchestrator.projects import personal_project_id


class TestKueueRouting(unittest.TestCase):
    def _settings(self, **kwargs: object) -> Settings:
        base = {"database_url": "postgresql+psycopg2://u:p@localhost/db"}
        base.update(kwargs)
        return Settings(**base)  # type: ignore[arg-type]

    def _env(self, *, personal: bool = True, team: str | None = None) -> dict:
        tenant, user = "acme", "alice"
        if team:
            pid = team
            flags = {"personal": False}
        else:
            pid = personal_project_id(tenant, user)
            flags = {"personal": personal}
        return {
            "tenant_id": tenant,
            "user_id": user,
            "project_id": pid,
            "_project_flags": flags,
            "workload": {"kind": "notebook"},
        }

    def test_legacy_mode_uses_kind_queue(self) -> None:
        s = self._settings(kueue_routing_mode="legacy", kueue_local_queue_default="shared-q")
        env = self._env()
        self.assertEqual(resolve_kueue_local_queue(s, env), "shared-q")

    def test_accounting_personal_local_queue(self) -> None:
        s = self._settings(kueue_routing_mode="accounting")
        env = self._env()
        lq = resolve_kueue_local_queue(s, env)
        self.assertTrue(lq.startswith("lq-acme-u-"))
        self.assertTrue(lq.endswith("-interactive"))

    def test_accounting_team_local_queue(self) -> None:
        s = self._settings(kueue_routing_mode="accounting")
        env = self._env(team="proj-ops")
        lq = resolve_kueue_local_queue(s, env)
        self.assertIn("lq-acme-p-", lq)

    def test_cluster_queue_personal(self) -> None:
        s = self._settings()
        cq = cluster_queue_name_for_envelope(s, self._env())
        self.assertTrue(cq.startswith("cq-acme-u-"))


if __name__ == "__main__":
    unittest.main()