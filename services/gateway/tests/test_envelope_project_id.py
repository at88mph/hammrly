"""Gateway envelope project_id matches job-submission contract."""
from __future__ import annotations

from uuid import UUID

from hammrly_gateway.config import Settings
from hammrly_gateway.envelope import build_envelope
from hammrly_gateway.jwt_auth import Principal
from hammrly_gateway.validation import validate_envelope


def test_build_envelope_maps_http_project_id_to_schema_project_id() -> None:
    settings = Settings()
    principal = Principal(
        user_id="integration-user",
        raw_claims={},
        tenant_from_token="science-users",
    )
    submission_id = UUID("660e8400-e29b-41d4-a716-446655440001")
    job_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    envelope = build_envelope(
        settings=settings,
        principal=principal,
        tenant_id="science-users",
        project_id="integration-tests",
        workload={
            "kind": "notebook",
            "name": "nb",
            "image": "jupyter/minimal-notebook:latest",
            "resources": {"cpu": "100m"},
        },
        correlation=None,
        submission_id=submission_id,
        job_id=job_id,
    )
    assert envelope.get("project_id") == "integration-tests"
    assert "client_requested_project_id" not in envelope
    validate_envelope(envelope, schema_path=settings.contract_schema_path)