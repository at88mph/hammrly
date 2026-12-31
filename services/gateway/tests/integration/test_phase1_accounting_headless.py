"""Phase 1 acceptance: headless campaign routing (accounting LocalQueue / ClusterQueue).

Requires orchestrator HAMMRLY_KUEUE_ROUTING_MODE=accounting, K8s submit + JobSet + job watch,
and matching Kueue LocalQueues / ClusterQueues in the workload namespace.
"""
from __future__ import annotations

import logging

import pytest

from tests.integration.support import (
    assert_phase1_routing_on_job,
    expected_accounting_local_queue,
    integration_token,
    poll_campaign_first_job_id,
    poll_job_until_succeeded,
    submit_headless_campaign,
    verify_jobset_kueue_labels,
)

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.integration, pytest.mark.phase1]


def _token(settings, *, sub: str | None = None) -> str:
    return integration_token(settings, sub=sub or settings.integration_sub)


@pytest.mark.parametrize("use_team_project", [False, True], ids=["personal", "team"])
def test_phase1_headless_campaign_routing_and_success(
    integration_client,
    integration_settings,
    use_team_project: bool,
) -> None:
    """Submit headless campaign; assert DB routing fields; wait for succeeded."""
    team_project_id = integration_settings.project_id if use_team_project else None

    token = _token(integration_settings)
    created = submit_headless_campaign(
        integration_client,
        integration_settings,
        token,
        project_id=team_project_id,
    )
    campaign_id = created["campaign_id"]
    logger.info("campaign_id=%s team_project=%s", campaign_id, team_project_id)

    job_id = poll_campaign_first_job_id(
        integration_client,
        integration_settings,
        campaign_id,
        token,
    )
    detail = poll_job_until_succeeded(
        integration_client,
        integration_settings,
        job_id,
        token,
    )
    assert_phase1_routing_on_job(
        detail,
        integration_settings,
        team_project_id=team_project_id,
        user_sub=integration_settings.integration_sub,
    )

    if integration_settings.verify_k8s_labels:
        expected_lq = expected_accounting_local_queue(
            tenant_id=integration_settings.tenant_id,
            user_id=integration_settings.integration_sub,
            team_project_id=team_project_id,
            batch=True,
        )
        verify_jobset_kueue_labels(
            integration_settings,
            campaign_id=campaign_id,
            expected_local_queue=expected_lq,
            expected_project_id=str(detail["project_id"]),
        )