"""Pure feedback contract checks; not database or authorization proof."""
from dataclasses import replace
from uuid import UUID

import pytest

from ai_karen_engine.core.runtime.response_feedback_contract import (
    MAX_REVISION, FeedbackConflict, FeedbackMutation,
)

TENANT, OWNER, THREAD, MESSAGE, KEY = (str(UUID(int=i)) for i in range(1, 6))


def request(**changes):
    return replace(FeedbackMutation(THREAD, MESSAGE, KEY, 0, "helpful"), **changes)


@pytest.mark.parametrize("rating", ["helpful", "not_helpful", None])
def test_supported_rating_values(rating):
    assert request(rating=rating).rating == rating


@pytest.mark.parametrize("changes", [
    {"rating": True}, {"rating": "positive"}, {"rating": []},
    {"expected_revision": True}, {"expected_revision": -1},
    {"expected_revision": MAX_REVISION}, {"expected_revision": 1.0},
    {"conversation_id": "invalid"}, {"assistant_message_id": None},
    {"idempotency_key": "invalid"},
])
def test_invalid_requests_fail_closed(changes):
    with pytest.raises(ValueError):
        request(**changes)


def test_digest_binds_scope_target_operation_and_revision():
    original = request()
    digest = original.request_digest(tenant_id=TENANT, user_id=OWNER)
    assert len(digest) == 64
    assert request().request_digest(tenant_id=TENANT, user_id=OWNER) == digest
    for changed in (
        request(rating=None), request(rating="not_helpful"),
        request(expected_revision=1), request(conversation_id=KEY),
        request(assistant_message_id=KEY), request(idempotency_key=MESSAGE),
    ):
        assert changed.request_digest(tenant_id=TENANT, user_id=OWNER) != digest
    assert original.request_digest(tenant_id=OWNER, user_id=OWNER) != digest
    assert original.request_digest(tenant_id=TENANT, user_id=TENANT) != digest


def test_clear_preserves_revision_and_stale_recreation_fails():
    revision = request().next_revision(0)
    revision = request(expected_revision=revision, rating=None).next_revision(revision)
    assert revision == 2
    with pytest.raises(FeedbackConflict):
        request().next_revision(revision)


@pytest.mark.parametrize("current", [True, -1, 1, MAX_REVISION, None])
def test_conflicting_authoritative_revision_rejected(current):
    with pytest.raises(FeedbackConflict):
        request().next_revision(current)
