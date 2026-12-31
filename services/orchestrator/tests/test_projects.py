from __future__ import annotations

import unittest

from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, func
from sqlalchemy.orm import sessionmaker

from hammrly_orchestrator.persistence.models import Project
from hammrly_orchestrator.projects import (
    ensure_personal_project,
    personal_project_id,
    resolve_effective_project_id,
    validate_team_project,
)


class TestProjects(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine("sqlite:///:memory:")
        metadata = MetaData()
        Table(
            "projects",
            metadata,
            Column("project_id", String(256), primary_key=True),
            Column("tenant_id", String(256), nullable=False),
            Column("name", String(253), nullable=False),
            Column("flags", JSON, nullable=False, default=dict),
            Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
            Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        )
        metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)

    def test_personal_project_lazy_create(self) -> None:
        with self.Session() as session:
            p = ensure_personal_project(session, tenant_id="t1", user_id="u1")
            session.commit()
            self.assertTrue(p.flags.get("personal"))
            self.assertEqual(p.project_id, personal_project_id("t1", "u1"))

    def test_resolve_without_client_uses_personal(self) -> None:
        with self.Session() as session:
            eff, client = resolve_effective_project_id(
                session, tenant_id="t1", user_id="u1", client_project_id=None
            )
            session.commit()
            self.assertIsNone(client)
            self.assertEqual(eff, personal_project_id("t1", "u1"))

    def test_team_project_must_exist(self) -> None:
        with self.Session() as session:
            session.add(
                Project(
                    project_id="team-a",
                    tenant_id="t1",
                    name="Team A",
                    flags={},
                )
            )
            session.commit()
            eff, client = resolve_effective_project_id(
                session, tenant_id="t1", user_id="u1", client_project_id="team-a"
            )
            self.assertEqual(eff, "team-a")
            self.assertEqual(client, "team-a")

    def test_team_wrong_tenant_rejected(self) -> None:
        with self.Session() as session:
            session.add(
                Project(project_id="team-a", tenant_id="other", name="Team A", flags={})
            )
            session.commit()
            with self.assertRaises(ValueError):
                validate_team_project(session, tenant_id="t1", project_id="team-a")


if __name__ == "__main__":
    unittest.main()